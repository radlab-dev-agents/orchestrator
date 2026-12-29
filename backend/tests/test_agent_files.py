"""Files attached to an agent or to a flow."""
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
from app.api.routes import turn_files as turn_files_routes
from app.api.routes.schemas import AgentFilesIn, AgentIn, FlowIn, FlowRunIn, SessionIn, TurnIn
from app.config import settings
from app.models import Agent, Flow, GroupTemplate, NodeRun, Project, RunEvent, Runner, Turn
from app.services import agent_files, transfer, worktrees
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401

BATCH = "att-0123456789"
OTHER = "att-abcdef0123"
RULES = "[attachment] agent-files/0123456789/rules.md"
INGEST = {"ingest": {"folder": ""}}          # the "Attachments" capability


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
    assert FlowIn(name="f", files=refs[:-2]).files == [good]
    other = _ref(path="c.md")
    files, nodes = agent_files.flow_files([other], [
        {"key": "n", "kind": "agent", "files": refs}, {"key": "m", "kind": "agent", "files": []}])
    assert files == [other, good]                     # step files become the flow's
    assert nodes == [{"key": "n", "kind": "agent"}, {"key": "m", "kind": "agent"}]
    assert "files" not in flows_routes._graph([{"key": "n", "files": refs}], [])["nodes"][0]


def test_saving_a_flow_keeps_its_files(app_env, monkeypatch):
    a, b, c = _ref(path="a.md"), _ref(path="b.md"), _ref(path="c.md")

    async def scenario():
        node = {"key": "n", "kind": "agent", "files": [b]}
        made = await flows_routes.create_flow(FlowIn(name="f", files=[a], nodes=[node],
                                                     project_id=project))
        kept = await flows_routes.update_flow(made["id"], FlowIn(name="f2", nodes=[]))
        changed = await flows_routes.update_flow(made["id"], FlowIn(name="f2", files=[c]))
        copy = await flows_routes.duplicate_flow(made["id"])
        return made, kept, changed, copy

    project = ""

    async def with_project(*_):
        nonlocal project
        await make_agent(app_env, "A")
        async with db_mod.session_scope() as s:
            project = (await s.execute(sa.select(Project.id))).scalar_one()
        return await scenario()

    made, kept, changed, copy = run_app(monkeypatch, with_project)
    assert made["files"] == [a, b] and "files" not in made["graph"]["nodes"][0]
    assert kept["files"] == [a, b]                   # a save that names no files
    assert changed["files"] == [c] and copy["files"] == [c]


def test_the_flow_editor_attaches_and_detaches_in_place(app_env, monkeypatch):
    a, b = _ref(path="a.md"), _ref(path="b.md")

    async def scenario():
        await db_mod.init_db()
        with pytest.raises(HTTPException) as refused:
            await agents_routes.create_agent(AgentIn(name="A", engine="demo", files=[a]))
        assert refused.value.status_code == 400 and "Attachments" in refused.value.detail
        made = await agents_routes.create_agent(AgentIn(name="A", engine="demo", files=[a],
                                                        capabilities=INGEST))
        added = await agents_routes.update_agent_files(
            made["id"], AgentFilesIn(add=[a, b, {"batch": "x"}]))
        removed = await agents_routes.update_agent_files(made["id"], AgentFilesIn(remove=[a]))
        copy = await agents_routes.duplicate_agent(made["id"])
        renamed = await agents_routes.update_agent(made["id"], AgentIn(name="B", engine="demo"))
        # without "Attachments" the files stay, nothing new comes, saves still work
        off = await agents_routes.update_agent(made["id"], AgentIn(
            name="B", engine="demo", capabilities={}, files=[b]))
        for attempt in (agents_routes.update_agent_files(made["id"], AgentFilesIn(add=[a])),
                        agents_routes.update_agent(made["id"], AgentIn(
                            name="B", engine="demo", files=[b, a]))):
            with pytest.raises(HTTPException) as caught:
                await attempt
            assert caught.value.status_code == 400
        await agents_routes.update_agent_files(made["id"], AgentFilesIn(remove=[b]))
        await agents_routes.update_agent(made["id"], AgentIn(name="B", engine="demo",
                                                             capabilities=INGEST, files=[b]))
        assert off["files"] == [b]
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

    files, notes, copies = agent_files.deliver([spec, nested], str(cwd))
    assert notes == []
    assert files == [("agent-files/0123456789/spec.md", ""),
                     ("agent-files/0123456789/docs/a.md", "agent-files/0123456789/docs")]
    copy = cwd / "agent-files/0123456789/spec.md"
    assert copy.read_bytes() == b"the spec"
    assert (cwd / "agent-files/0123456789/.gitignore").read_text() == "*\n"

    copy.write_text("changed")                      # a copy that is there is left alone
    again = agent_files.deliver([spec], str(cwd))[2]  # a second turn in the same directory
    assert copy.read_text() == "changed"

    agent_files.release(copies)                     # the first turn ends
    assert copy.is_file()                           # … the second still uses it
    assert not (cwd / "agent-files/0123456789/docs").exists()
    agent_files.release(again)
    assert not (cwd / "agent-files").exists()       # nothing left behind

    (settings.agent_files_dir / BATCH / "spec.md").unlink()
    files, notes, copies = agent_files.deliver([spec], str(cwd))
    assert files == [] and copies == []
    assert notes[0].startswith("[attachment not delivered: spec.md")


def test_release_keeps_what_the_agent_made_beside_the_copies(app_env, tmp_path):
    spec = _stage("spec.md")
    cwd = tmp_path / "work"
    cwd.mkdir()
    copies = agent_files.deliver([spec], str(cwd))[2]
    (cwd / "agent-files/0123456789/notes.txt").write_text("mine")
    agent_files.release(copies)
    assert sorted(p.name for p in (cwd / "agent-files/0123456789").iterdir()) == [
        ".gitignore", "notes.txt"]


def test_delivery_never_follows_a_link_out_of_the_directory(app_env, tmp_path):
    spec = _stage("spec.md")
    cwd, outside = tmp_path / "work", tmp_path / "outside"
    cwd.mkdir()
    outside.mkdir()
    (cwd / "agent-files").symlink_to(outside)

    files, notes, _ = agent_files.deliver([spec], str(cwd))
    assert files == []
    assert "leaves the working directory" in notes[0]
    assert list(outside.iterdir()) == []


def test_every_chat_turn_of_the_agent_gets_its_files(app_env, monkeypatch):
    rules = _stage("rules.md", b"be kind")

    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Writer", files=[rules], capabilities=INGEST)
        session = await sessions_routes.create_session(SessionIn(agent_id=agent, title="t"))
        turns = [await _say(session["id"], text) for text in ("hello", "again")]
        link = "agent-files/0123456789/rules.md"
        found = await turn_files_routes.resolve_turn_files(
            turns[0].id, turn_files_routes.PathsIn(paths=[link, "rules.md", "nope.md"]))
        shown = await turn_files_routes.view_turn_file(
            turns[0].id, found["found"][link][0]["path"])
        folder = await turn_files_routes.view_turn_file(
            turns[0].id, str(Path(shown["path"]).parent))
        raw = await turn_files_routes.download_turn_file(turns[0].id, shown["path"])
        # without "Attachments" the files stay with the agent but are not sent
        async with db_mod.session_scope() as s:
            (await s.get(Agent, agent)).capabilities = {}
        plain = await _say(session["id"], "no files")
        return turns, await _infos(turns[0].id), found["found"], shown, folder, raw, plain

    turns, infos, found, shown, folder, raw, plain = run_app(monkeypatch, scenario)
    assert [t.status for t in turns] == ["succeeded", "succeeded"]
    assert [t.prompt for t in turns] == ["hello", "again"]       # what was typed stays
    for turn in turns:
        assert RULES in _prompt_sent(turn)
    assert not (app_env / "project/agent-files").exists()        # gone with the turn
    assert {"message": "Attached files: agent-files/0123456789/rules.md",
            "attached": ["agent-files/0123456789/rules.md"]} in infos
    # … and the links of the transcript show the stored originals
    link = app_env / "project/agent-files/0123456789/rules.md"
    assert [m["path"] for m in found["rules.md"]] == [str(link)]
    assert "nope.md" not in found
    assert (shown["path"], shown["content"]) == (str(link), "be kind")
    assert [e["name"] for e in folder["entries"]] == ["rules.md"]
    assert Path(raw.path).read_bytes() == b"be kind"
    assert RULES not in _prompt_sent(plain)


def test_a_step_gets_its_agents_files_and_the_flows(app_env, monkeypatch):
    shared = _stage("rules.md")
    data = _stage("data.csv", batch=OTHER)
    gone = _ref("att-9999999999", "lost.md")

    async def scenario(queue, supervisor):
        coder = await make_agent(app_env, "Coder", files=[shared], capabilities=INGEST)
        plain = await make_agent(app_env, "Plain", files=[shared])
        inner = await make_flow("inner", {"nodes": [
            {"key": "c", "kind": "agent", "agent_id": coder, "prompt": "third"}], "edges": []})
        flow_id = await make_flow("f", {"nodes": [
            {"key": "a", "kind": "agent", "agent_id": coder, "prompt": "first"},
            {"key": "b", "kind": "agent", "agent_id": plain, "prompt": "second"},
            {"key": "s", "kind": "subflow", "flow_id": inner},
        ], "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "s"}]}, files=[data, gone])
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        seen = await wait_for_runs([run["id"]])
        async with db_mod.session_scope() as s:
            rows = (await s.execute(sa.select(NodeRun.node_key, Turn)
                                    .join(Turn, Turn.id == NodeRun.turn_id))).all()
        turns = dict(rows)
        return seen, turns, await _infos(turns["a"].id)

    seen, turns, infos = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    prompts = {key: _prompt_sent(turn) for key, turn in turns.items()}
    flow_file = "[attachment] uploads/abcdef0123/data.csv"
    assert flow_file in prompts["a"] and RULES in prompts["a"]
    assert flow_file not in prompts["b"] and RULES not in prompts["b"]   # no "Attachments"
    assert flow_file in prompts["c"]                  # a sub-flow step gets the caller's
    assert "[attachment not delivered: lost.md" in prompts["a"]
    project = app_env / "project"
    assert (project / "uploads/abcdef0123/data.csv").is_file()      # flow files stay
    assert not (project / "agent-files").exists()
    attached = next(info["attached"] for info in infos if "attached" in info)
    assert attached == ["agent-files/0123456789/rules.md", "uploads/abcdef0123/data.csv"]


def test_a_worktree_diff_and_merge_never_carry_the_files(app_env, monkeypatch):
    repo = app_env / "project"
    for command in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                                     "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", *command], cwd=repo, check=True)
    rules = _stage("rules.md")
    data = _stage("data.csv", batch=OTHER)

    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Coder", files=[rules], isolate_worktree=True,
                                 capabilities=INGEST)
        flow_id = await make_flow("f", {"nodes": [
            {"key": "a", "kind": "agent", "agent_id": agent, "prompt": "go"}], "edges": []},
            files=[data])
        run = await flows_routes.run_flow(flow_id, FlowRunIn(isolate=True))
        await wait_for_runs([run["id"]])
        async with db_mod.session_scope() as s:
            turn = (await s.execute(sa.select(Turn))).scalar_one()
        assert turn.status == "succeeded" and turn.working_dir
        worktree = Path(turn.worktree_path or turn.working_dir)
        delivered = (worktree / "uploads/abcdef0123/data.csv").is_file()
        sha = await worktrees.commit_all(str(worktree), "keep")
        shown = await asyncio.to_thread(
            subprocess.run, ["git", "show", "--name-only", "--format=", sha], cwd=worktree,
            capture_output=True, text=True, check=True)
        flow_run = await flows_routes.get_flow_run(run["id"])
        return delivered, worktree, flow_run, _prompt_sent(turn), shown.stdout.split()

    delivered, worktree, flow_run, prompt, names = run_app(monkeypatch, scenario)
    assert worktree != repo and delivered and RULES in prompt
    assert names == ["orch-demo-report.md"]           # the engine's own work, not the files
    stat = flow_run["flow_run"]["context"]["diff_stat"]     # the diff of the whole run
    assert "orch-demo-report.md" in stat and "data.csv" not in stat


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
        agent = await make_agent(app_env, "Far", files=[rules], runner_id=machine_id,
                                 capabilities=INGEST)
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
        await make_flow("f", {"nodes": [{"key": "a", "kind": "agent", "agent_id": agent}],
                              "edges": []}, files=[data])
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
            flow_files = (await s.execute(sa.select(Flow.files))).scalar_one()
        # an older backup pins the file to a step: the flow takes it
        flow = document["sections"]["flows"][0]
        flow["graph"]["nodes"][0]["files"] = flow.pop("files")
        async with db_mod.session_scope() as s:
            await s.execute(sa.delete(Flow))
            await transfer.apply_import(s, document)
        async with db_mod.session_scope() as s:
            old = (await s.execute(sa.select(Flow))).scalar_one()
        return report, again, files, flow_files, (old.files, old.graph["nodes"][0])

    report, again, files, flow_files, (old_files, old_node) = run_app(
        monkeypatch, lambda *_: scenario())
    assert report["files"] == {"restored": 2, "kept": 0, "failed": 0}
    assert again["files"] == {"restored": 0, "kept": 2, "failed": 0}
    assert files == [rules] and flow_files == [data]
    assert old_files == [data] and "files" not in old_node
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
        await make_flow("f", {"nodes": [], "edges": []}, files=[_ref(OTHER)])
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


def test_step_files_move_to_their_flows_at_startup(app_env, monkeypatch):
    data = _stage("d.csv")

    async def scenario():
        await db_mod.init_db()
        await make_flow("old", {"nodes": [{"key": "a", "kind": "agent", "files": [data]},
                                          {"key": "b", "kind": "agent", "files": [data]}],
                                "edges": []})
        async with db_mod.session_scope() as s:
            moved = await agent_files.lift_step_files(s)
        async with db_mod.session_scope() as s:
            flow = (await s.execute(sa.select(Flow))).scalar_one()
            again = await agent_files.lift_step_files(s)
        await db_mod.engine.dispose()
        return moved, again, flow

    moved, again, flow = asyncio.run(scenario())
    assert (moved, again) == (1, 0)
    assert flow.files == [data]
    assert flow.graph["nodes"] == [{"key": "a", "kind": "agent"}, {"key": "b", "kind": "agent"}]
