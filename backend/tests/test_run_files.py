"""Files handed to a flow or plan run from its Run window."""
from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import chains as chains_routes
from app.api.routes import flows as flows_routes
from app.api.routes import run_files as run_files_routes
from app.api.routes.schemas import FlowRunIn, PlanRunIn, RunFilesIn
from app.config import settings
from app.flows import plans as plans_mod
from app.models import FlowChain, FlowRun, NodeRun, Runner, Turn
from app.services import run_files
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401

BATCH = "run-0123456789"


class _Upload:
    def __init__(self, name: str, data: bytes = b"hello") -> None:
        self.filename = name
        self._data = io.BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._data.read(size)


def _stage(name: str, data: bytes = b"hello", *, path: str = "", pick: str = "p1",
           batch: str = BATCH) -> dict:
    return asyncio.run(run_files.stage(batch, _Upload(name, data), path, pick))


def _files(batch: str = BATCH) -> list[str]:
    root = settings.uploads_dir / batch / "files"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


# --------------------------------------------------------------------------- #
#  Staging
# --------------------------------------------------------------------------- #
def test_files_and_directories_are_staged_without_overwriting(app_env):
    first = _stage("notes.txt", b"one")
    second = _stage("notes.txt", b"two")
    a = _stage("a.py", path="proj/src/a.py")
    b = _stage("b.py", path="proj/b.py")
    again = _stage("a.py", path="proj/src/a.py", pick="p2")     # the folder picked again

    assert (first["id"], second["id"]) == ("notes.txt", "notes-1.txt")
    assert (a["id"], b["id"], again["id"]) == ("proj/src/a.py", "proj/b.py", "proj-1/src/a.py")
    assert first["path"] == "uploads/0123456789/notes.txt"
    assert _files() == ["notes-1.txt", "notes.txt", "proj-1/src/a.py", "proj/b.py",
                        "proj/src/a.py"]


@pytest.mark.parametrize("path", ["proj/../../x", "proj/.git/config", "/etc/passwd"])
def test_unsafe_paths_are_refused(app_env, path):
    with pytest.raises(run_files.RunFilesError):
        _stage("x", path=path)


def test_a_too_large_file_is_refused(app_env, monkeypatch):
    monkeypatch.setattr(run_files, "MAX_UPLOAD_BYTES", 3)
    with pytest.raises(OverflowError):
        _stage("big.bin", b"123456")
    assert _files() == []


def test_the_upload_route_answers_400_for_a_made_up_batch(app_env):
    async def scenario():
        await run_files_routes.upload_run_file(batch="../x", file=_Upload("a"), path="", pick="")

    with pytest.raises(HTTPException) as caught:
        asyncio.run(scenario())
    assert caught.value.status_code == 400


def test_a_request_may_only_name_files_of_its_batch(app_env):
    _stage("a.txt")
    assert run_files.select({"batch": BATCH, "attach": [], "for_fields": []}) is None
    assert run_files.select({"batch": BATCH, "attach": ["a.txt"]})["attach"] == ["a.txt"]
    for ident in ("missing.txt", "../../../app.db"):
        with pytest.raises(run_files.RunFilesError):
            run_files.select({"batch": BATCH, "attach": [ident]})


# --------------------------------------------------------------------------- #
#  Who gets what
# --------------------------------------------------------------------------- #
def _agent(folder: str | None = None, runner_id: str | None = None):
    caps = {} if folder is None else {"ingest": {"folder": folder}}
    return SimpleNamespace(capabilities=caps, runner_id=runner_id)


def test_only_agents_with_attachments_get_the_files(app_env):
    files = {"batch": BATCH, "attach": ["a.txt"], "fields": ["b.txt"]}
    flow = [{"batch": "att-abcdef0123", "path": "docs/c.md"}]
    assert run_files.prompt_lines(files, flow, _agent("inbox"), {}) == [
        "[attachment] inbox/0123456789/a.txt",
        "[attachment] inbox/abcdef0123/docs/ (directory, 1 file)"]
    node = {"capabilities": {"ingest": {"folder": "data"}}}
    assert run_files.prompt_lines(files, [], _agent("inbox"), node) == [
        "[attachment] data/0123456789/a.txt"]
    assert run_files.prompt_lines(files, flow, _agent(""), {})[0] == (
        "[attachment] uploads/0123456789/a.txt")
    assert run_files.prompt_lines(files, flow, _agent(runner_id="m1"), {}) == []
    assert run_files.items(files, flow, _agent(), {}) == []       # no "Attachments"
    assert [i.ident for i in run_files.items(files, flow, None, {})] == [  # a script step
        "b.txt", "a.txt", "docs/c.md"]


def test_delivery_never_overwrites_and_stays_inside(app_env, tmp_path):
    _stage("a.txt", b"new")
    work = tmp_path / "work"
    (work / "uploads" / "0123456789").mkdir(parents=True)
    (work / "uploads" / "0123456789" / "a.txt").write_text("changed by a step")
    files = {"batch": BATCH, "attach": ["a.txt"], "fields": ["a.txt"]}
    assert run_files.copy_in(run_files.items(files, [], None, {}), str(work)) == ([], [])
    assert (work / "uploads" / "0123456789" / "a.txt").read_text() == "changed by a step"
    assert (work / "uploads" / "0123456789" / ".gitignore").read_text() == "*\n"
    with pytest.raises(ValueError):
        run_files.items(files, [], _agent("../outside"), {})


# --------------------------------------------------------------------------- #
#  Real runs
# --------------------------------------------------------------------------- #
async def _turns() -> list[tuple[str, str, str]]:
    async with db_mod.session_scope() as s:
        rows = (await s.execute(sa.select(NodeRun.node_key, Turn.prompt, Turn.working_dir)
                                .join(Turn, Turn.id == NodeRun.turn_id)
                                .order_by(NodeRun.node_key))).all()
    return [tuple(row) for row in rows]


def test_a_flow_run_gets_its_files_in_the_working_directory_and_the_prompts(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Reader", capabilities={"ingest": {"folder": ""}})
        flow_id = await make_flow("read", {"nodes": [
            {"key": "a1", "kind": "agent", "agent_id": agent,
             "prompt": "read {{ inputs.spec }}"},
            {"key": "s", "kind": "script", "command": "find uploads -type f ! -name .gitignore | sort"},
        ], "edges": [{"from": "a1", "to": "s"}]})
        spec = await run_files.stage(BATCH, _Upload("spec.md", b"spec"), "", "p")
        code = await run_files.stage(BATCH, _Upload("m.py", b"code"), "lib/m.py", "p")
        run = await flows_routes.run_flow(flow_id, FlowRunIn(
            inputs={"spec": spec["path"]},
            files=RunFilesIn(batch=BATCH, attach=[code["id"]], for_fields=[spec["id"]])))
        seen = await wait_for_runs([run["id"]])
        turns = await _turns()
        async with db_mod.session_scope() as s:
            script = (await s.execute(sa.select(NodeRun).where(NodeRun.node_key == "s"))
                      ).scalars().one()
            listing = (script.outputs or {}).get("text", "")
        await flows_routes.delete_flow_run(run["id"])
        return seen, turns, listing

    seen, turns, listing = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    (key, prompt, cwd), = turns
    assert key == "a1" and cwd == str(app_env / "project")
    assert prompt.startswith("read uploads/0123456789/spec.md")
    assert "[attachment] uploads/0123456789/lib/ (directory, 1 file)" in prompt
    assert (app_env / "project" / "uploads" / "0123456789" / "lib" / "m.py").read_bytes() == b"code"
    assert listing.split() == ["uploads/0123456789/lib/m.py", "uploads/0123456789/spec.md"]
    assert not (settings.uploads_dir / BATCH).exists()          # gone with its only run


def test_every_step_of_a_plan_gets_the_files(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        monkeypatch.setattr(chains_routes.plans, "supervisor", plans_mod.PlanSupervisor())
        monkeypatch.setattr(plans_mod, "flow_supervisor", supervisor)
        agent = await make_agent(app_env, "Reader", capabilities={"ingest": {"folder": ""}})
        step = {"nodes": [{"key": "a", "kind": "agent", "agent_id": agent, "prompt": "go"}],
                "edges": []}
        first, second = await make_flow("one", step), await make_flow("two", step)
        async with db_mod.session_scope() as s:
            chain = FlowChain(name="line", steps=[{"flow_id": first}, {"flow_id": second}])
            s.add(chain)
            await s.flush()
            chain_id = chain.id
        data = await run_files.stage(BATCH, _Upload("d.csv", b"1,2"), "", "p")
        started = await chains_routes.run_chain(chain_id, PlanRunIn(
            files=RunFilesIn(batch=BATCH, attach=[data["id"]])))
        for _ in range(600):
            plan = await chains_routes.get_plan_run(started["plan_run_id"])
            if plan["status"] in ("succeeded", "failed", "cancelled"):
                break
            await asyncio.sleep(0.05)
        async with db_mod.session_scope() as s:
            prompts = (await s.execute(sa.select(Turn.prompt))).scalars().all()
            contexts = (await s.execute(sa.select(FlowRun.context))).scalars().all()
        await plans_mod.supervisor.stop()
        return plan["status"], prompts, contexts

    status, prompts, contexts = run_app(monkeypatch, scenario)
    assert status == "succeeded"
    assert len(prompts) == 2
    assert all("[attachment] uploads/0123456789/d.csv" in prompt for prompt in prompts)
    assert all(context["files"]["batch"] == BATCH for context in contexts)


def test_a_flow_of_remote_agents_only_takes_no_files(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as s:
            machine = Runner(name="box", secret_hash="x", secret_hint="x")
            s.add(machine)
            await s.flush()
            machine_id = machine.id
        agent = await make_agent(app_env, "Far", runner_id=machine_id)
        flow_id = await make_flow("far", {"nodes": [
            {"key": "a", "kind": "agent", "agent_id": agent, "prompt": "go"}], "edges": []})
        await run_files.stage(BATCH, _Upload("a.txt"), "", "p")
        with pytest.raises(HTTPException) as caught:
            await flows_routes.run_flow(flow_id, FlowRunIn(
                files=RunFilesIn(batch=BATCH, attach=["a.txt"])))
        return caught.value

    error = run_app(monkeypatch, scenario)
    assert error.status_code == 400 and "remote machine" in error.detail


def test_a_flow_without_attachments_takes_no_files(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Plain")
        flow_id = await make_flow("plain", {"nodes": [
            {"key": "a", "kind": "agent", "agent_id": agent, "prompt": "go"}], "edges": []})
        await run_files.stage(BATCH, _Upload("a.txt"), "", "p")
        with pytest.raises(HTTPException) as caught:
            await flows_routes.run_flow(flow_id, FlowRunIn(
                files=RunFilesIn(batch=BATCH, attach=["a.txt"])))
        return caught.value, await flows_routes.flow_run_form(flow_id)

    error, form = run_app(monkeypatch, scenario)
    assert error.status_code == 400 and '"Attachments"' in error.detail
    assert form == {"steps": [], "files": [], "takes_files": False, "empty_inputs": []}


def test_abandoned_uploads_are_purged(app_env):
    async def scenario():
        await db_mod.init_db()
        async with db_mod.session_scope() as s:
            kept = await run_files.purge_abandoned(s)
            removed = await run_files.purge_abandoned(s, older_than_s=-1)
        await db_mod.engine.dispose()
        return kept, removed

    _stage("a.txt")
    assert asyncio.run(scenario()) == (0, 1)
    assert not (settings.uploads_dir / BATCH).exists()
