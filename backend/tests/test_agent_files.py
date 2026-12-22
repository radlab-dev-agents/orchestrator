"""Files attached to an agent or to one step of a flow."""
from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app import runner as runner_mod
from app.api.routes import agent_files as agent_files_routes
from app.api.routes import agents as agents_routes
from app.api.routes import flows as flows_routes
from app.api.routes import sessions as sessions_routes
from app.api.routes.schemas import AgentFilesIn, AgentIn, FlowRunIn, SessionIn, TurnIn
from app.config import settings
from app.models import Agent, Flow, GroupTemplate, NodeRun, RunEvent, Runner, Turn
from app.services import agent_files, transfer, worktrees
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401

BATCH = "att-0123456789"
OTHER = "att-abcdef0123"
RULES = "[attachment] agent-files/0123456789/rules.md"


class _Upload:
    def __init__(self, name: str, data: bytes = b"hello") -> None:
        self.filename = name
        self._data = io.BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._data.read(size)


def _stage(name: str, data: bytes = b"hello", *, path: str = "", batch: str = BATCH) -> dict:
    return asyncio.run(agent_files.stage(batch, _Upload(name, data), path))


def _ref(batch: str = BATCH, path: str = "f") -> dict:
    return {"batch": batch, "path": path, "size": 5}


async def _finished(turn_id: str) -> Turn:
    while True:
        async with db_mod.session_scope() as s:
            turn = await s.get(Turn, turn_id)
            if turn.status in ("succeeded", "failed", "cancelled", "timeout"):
                return turn
        await asyncio.sleep(0.05)


async def _say(session_id: str, text: str) -> Turn:
    made = await sessions_routes.create_turn(session_id, TurnIn(prompt=text))
    return await _finished(made["id"])


def _prompt_sent(turn: Turn) -> str:
    """The prompt the engine got (the command in the turn's log)."""
    argv = json.loads(Path(turn.log_path).read_text(encoding="utf-8").splitlines()[0])["cmd"]
    return argv[argv.index("--prompt") + 1]


async def _infos(turn_id: str) -> list[dict]:
    async with db_mod.session_scope() as s:
        rows = (await s.execute(sa.select(RunEvent.payload).where(
            RunEvent.turn_id == turn_id, RunEvent.type == "info")
            .order_by(RunEvent.seq))).scalars().all()
    return list(rows)


# --------------------------------------------------------------------------- #
#  Storing and references
# --------------------------------------------------------------------------- #
def test_files_and_folders_are_stored_without_overwriting(app_env):
    first = _stage("spec.md", b"one")
    second = _stage("spec.md", b"two")
    nested = _stage("a.md", path="docs/api/a.md")
    ignore = _stage(".gitignore", b"x")          # the copies' folder has its own

    assert first == {"batch": BATCH, "path": "spec.md", "size": 3}
    assert (second["path"], nested["path"], ignore["path"]) == (
        "spec-1.md", "docs/api/a.md", "gitignore")
    root = settings.agent_files_dir / BATCH
    assert sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()) == [
        "docs/api/a.md", "gitignore", "spec-1.md", "spec.md"]


@pytest.mark.parametrize(("batch", "path"), [
    (BATCH, "docs/../../x"), (BATCH, "docs/.git/config"), (BATCH, "/etc/passwd"),
    ("run-0123456789", ""), ("att-../../../xx", ""),
])
def test_unsafe_uploads_are_refused(app_env, batch, path):
    with pytest.raises(agent_files.AgentFilesError):
        _stage("x", path=path, batch=batch)


def test_the_upload_route_refuses_too_much(app_env, monkeypatch):
    monkeypatch.setattr(agent_files, "MAX_UPLOAD_BYTES", 3)

    async def scenario():
        codes = []
        for batch, data in (("nope", b"1"), (BATCH, b"123456")):
            try:
                await agent_files_routes.upload_agent_file(batch, _Upload("big", data), "")
            except HTTPException as exc:
                codes.append(exc.status_code)
        return codes

    assert asyncio.run(scenario()) == [400, 413]
    assert not list((settings.agent_files_dir / BATCH).iterdir())


def test_only_well_formed_references_are_kept(app_env):
    good = _ref(path="a/b.md")
    refs = [good, dict(good), _ref(path="../x"), _ref("att-1"), _ref(path="a\\b"),
            _ref(path=".git/x"), {"batch": BATCH}, "x", None]
    assert agent_files.clean_refs(refs) == [good]
    assert AgentIn(name="A", files=refs[:-2]).files == [good]
    graph = flows_routes._graph([{"key": "n", "kind": "agent", "files": refs},
                                 {"key": "m", "kind": "agent", "files": []}], [])
    assert graph["nodes"][0]["files"] == [good]
    assert "files" not in graph["nodes"][1]


def test_the_flow_editor_attaches_and_detaches_in_place(app_env, monkeypatch):
    a, b = _ref(path="a.md"), _ref(path="b.md")

    async def scenario():
        await db_mod.init_db()
        made = await agents_routes.create_agent(AgentIn(name="A", engine="demo", files=[a]))
        added = await agents_routes.update_agent_files(
            made["id"], AgentFilesIn(add=[a, b, {"batch": "x"}]))
        removed = await agents_routes.update_agent_files(made["id"], AgentFilesIn(remove=[a]))
        copy = await agents_routes.duplicate_agent(made["id"])
        renamed = await agents_routes.update_agent(made["id"], AgentIn(name="B", engine="demo"))
        monkeypatch.setattr(agents_routes, "MAX_ATTACHMENTS", 1)
        with pytest.raises(HTTPException) as full:
            await agents_routes.update_agent_files(made["id"], AgentFilesIn(add=[a]))
        await db_mod.engine.dispose()
        return made, added, removed, copy, renamed, full.value.status_code

    made, added, removed, copy, renamed, full = run_app(monkeypatch, lambda *_: scenario())
    assert made["files"] == [a]
    assert added["files"] == [a, b]
    assert removed["files"] == [b]
    assert copy["files"] == [b]
    assert renamed["files"] == [b]          # a PATCH that names no files keeps them
    assert full == 400


# --------------------------------------------------------------------------- #
#  Delivery
# --------------------------------------------------------------------------- #
def test_delivery_copies_into_a_folder_git_ignores(app_env, tmp_path):
    spec = _stage("spec.md", b"the spec")
    nested = _stage("a.md", path="docs/a.md")
    cwd = tmp_path / "work"
    cwd.mkdir()

    files, notes = agent_files.deliver([spec, nested], str(cwd))
    assert notes == []
    assert files == [("agent-files/0123456789/spec.md", ""),
                     ("agent-files/0123456789/docs/a.md", "agent-files/0123456789/docs")]
    copy = cwd / "agent-files/0123456789/spec.md"
    assert copy.read_bytes() == b"the spec"
    assert (cwd / "agent-files/0123456789/.gitignore").read_text() == "*\n"

    copy.write_text("changed")                      # a copy that is there is left alone
    agent_files.deliver([spec], str(cwd))
    assert copy.read_text() == "changed"

    (settings.agent_files_dir / BATCH / "spec.md").unlink()
    copy.unlink()
    files, notes = agent_files.deliver([spec], str(cwd))
    assert files == []
    assert notes[0].startswith("[attachment not delivered: spec.md")


def test_delivery_never_follows_a_link_out_of_the_directory(app_env, tmp_path):
    spec = _stage("spec.md")
    cwd, outside = tmp_path / "work", tmp_path / "outside"
    cwd.mkdir()
    outside.mkdir()
    (cwd / "agent-files").symlink_to(outside)

    files, notes = agent_files.deliver([spec], str(cwd))
    assert files == []
    assert "leaves the working directory" in notes[0]
    assert list(outside.iterdir()) == []


def test_every_chat_turn_of_the_agent_gets_its_files(app_env, monkeypatch):
    rules = _stage("rules.md", b"be kind")

    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Writer", files=[rules])
        session = await sessions_routes.create_session(SessionIn(agent_id=agent, title="t"))
        turns = [await _say(session["id"], text) for text in ("hello", "again")]
        return turns, await _infos(turns[0].id)

    turns, infos = run_app(monkeypatch, scenario)
    assert [t.status for t in turns] == ["succeeded", "succeeded"]
    assert [t.prompt for t in turns] == ["hello", "again"]       # what was typed stays
    for turn in turns:
        assert RULES in _prompt_sent(turn)
    assert (app_env / "project/agent-files/0123456789/rules.md").read_bytes() == b"be kind"
    assert {"message": "Attached files: agent-files/0123456789/rules.md",
            "attached": ["agent-files/0123456789/rules.md"]} in infos


def test_a_step_gets_its_agents_files_and_its_own(app_env, monkeypatch):
    shared = _stage("rules.md")
    own = _stage("data.csv", batch=OTHER)
    gone = _ref("att-9999999999", "lost.md")

    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Coder", files=[shared])
        flow_id = await make_flow("f", {"nodes": [
            {"key": "a", "kind": "agent", "agent_id": agent, "prompt": "first"},
            {"key": "b", "kind": "agent", "agent_id": agent, "prompt": "second",
             "files": [own, gone]},
        ], "edges": [{"from": "a", "to": "b"}]})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        seen = await wait_for_runs([run["id"]])
        async with db_mod.session_scope() as s:
            rows = (await s.execute(sa.select(NodeRun.node_key, Turn)
                                    .join(Turn, Turn.id == NodeRun.turn_id))).all()
        turns = dict(rows)
        return seen, turns, await _infos(turns["b"].id)

    seen, turns, infos = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    first, second = _prompt_sent(turns["a"]), _prompt_sent(turns["b"])
    data = "[attachment] agent-files/abcdef0123/data.csv"
    assert RULES in first and data not in first
    assert RULES in second and data in second
    assert "[attachment not delivered: lost.md" in second
    assert any(info.get("level") == "warning" and "lost.md" in info["message"]
               for info in infos)


def test_a_worktree_diff_and_merge_never_carry_the_files(app_env, monkeypatch):
    repo = app_env / "project"
    for command in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                                     "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", *command], cwd=repo, check=True)
    rules = _stage("rules.md")

    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Coder", files=[rules], isolate_worktree=True)
        session = await sessions_routes.create_session(
            SessionIn(agent_id=agent, title="t", isolate_worktree=True))
        turn = await _say(session["id"], "go")
        worktree = Path(turn.worktree_path)
        delivered = (worktree / "agent-files/0123456789/rules.md").is_file()
        patch = Path(turn.diff_patch_path).read_text(encoding="utf-8")
        sha = await worktrees.commit_all(str(worktree), "keep")
        shown = await asyncio.to_thread(
            subprocess.run, ["git", "show", "--name-only", "--format=", sha], cwd=worktree,
            capture_output=True, text=True, check=True)
        return delivered, patch, turn.diff_stat, shown.stdout.split()

    delivered, patch, stat, names = run_app(monkeypatch, scenario)
    assert delivered
    assert "+++ b/orch-demo-report.md" in patch      # the engine's own work is there…
    assert "+++ b/agent-files" not in patch and "rules.md\n" not in stat      # …the files are not
    assert names == ["orch-demo-report.md"]


def test_a_remote_agent_runs_without_them_and_says_so(app_env, monkeypatch):
    from app.runners.hub import hub
    monkeypatch.setattr(hub, "is_online", lambda runner_id: True)

    async def dispatch(self, *args, **kwargs):
        return {"status": "succeeded", "text": "done"}

    monkeypatch.setattr(runner_mod.Runner, "_dispatch_with_retry", dispatch)
    rules = _stage("rules.md")

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as s:
            machine = Runner(name="box", secret_hash="x", secret_hint="x")
            s.add(machine)
            await s.flush()
            machine_id = machine.id
        agent = await make_agent(app_env, "Far", files=[rules], runner_id=machine_id)
        session = await sessions_routes.create_session(SessionIn(agent_id=agent, title="t"))
        turn = await _say(session["id"], "go")
        return turn.status, await _infos(turn.id)

    status, infos = run_app(monkeypatch, scenario)
    assert status == "succeeded"
    assert any("not sent to remote machines" in info.get("message", "") for info in infos)
    assert not (app_env / "project/agent-files").exists()


# --------------------------------------------------------------------------- #
#  Backup and housekeeping
# --------------------------------------------------------------------------- #
def test_the_backup_carries_the_files(app_env, monkeypatch):
    rules = _stage("rules.md", b"rules")
    data = _stage("d.csv", b"1,2", batch=OTHER)

    async def scenario():
        agent = await make_agent(app_env, "Coder", files=[rules])
        await make_flow("f", {"nodes": [{"key": "a", "kind": "agent", "agent_id": agent,
                                         "files": [data]}], "edges": []})
        async with db_mod.session_scope() as s:
            document = await transfer.build_export(s)
        shutil.rmtree(settings.agent_files_dir)
        async with db_mod.session_scope() as s:
            await s.execute(sa.delete(Flow))
            await s.execute(sa.delete(Agent))
        async with db_mod.session_scope() as s:
            report = await transfer.apply_import(s, json.loads(json.dumps(document)))
        # a backup from before the files existed leaves the agent's files alone
        for item in document["sections"]["agents"]:
            del item["files"]
        async with db_mod.session_scope() as s:
            again = await transfer.apply_import(s, document)
        async with db_mod.session_scope() as s:
            files = (await s.execute(sa.select(Agent.files))).scalar_one()
        return report, again, files

    report, again, files = run_app(monkeypatch, lambda *_: scenario())
    assert report["files"] == {"restored": 2, "kept": 0, "failed": 0}
    assert again["files"] == {"restored": 0, "kept": 2, "failed": 0}
    assert files == [rules]
    assert (settings.agent_files_dir / OTHER / "d.csv").read_bytes() == b"1,2"


def test_a_backup_cannot_write_outside_the_store(app_env):
    report = agent_files.restore([
        {"batch": BATCH, "path": "../../escape", "content": "aGk="},
        {"batch": "att-../../..", "path": "x", "content": "aGk="},
        {"batch": BATCH, "path": "ok", "content": "not base64!"},
    ])
    assert report == {"restored": 0, "kept": 0, "failed": 3}
    assert not (settings.data_dir / "escape").exists()


def test_only_files_nobody_names_are_removed(app_env, monkeypatch):
    batches = [BATCH, OTHER, "att-1111111111", "att-2222222222", "att-3333333333"]
    for batch in batches:
        _stage("f", batch=batch)

    async def scenario():
        await make_agent(app_env, "A", files=[_ref()])
        await make_flow("f", {"nodes": [{"key": "a", "kind": "agent", "files": [_ref(OTHER)]}],
                              "edges": []})
        async with db_mod.session_scope() as s:
            s.add(GroupTemplate(name="g", edges=[],
                                nodes=[{"key": "x", "files": [_ref("att-1111111111")]}]))
        old = time.time() - 8 * 86400
        for batch in batches[:4]:                       # the fifth was uploaded just now
            os.utime(settings.agent_files_dir / batch, (old, old))
        async with db_mod.session_scope() as s:
            return await agent_files.purge_unused(s)

    assert run_app(monkeypatch, lambda *_: scenario()) == 1
    assert sorted(p.name for p in settings.agent_files_dir.iterdir()) == sorted(
        set(batches) - {"att-2222222222"})
