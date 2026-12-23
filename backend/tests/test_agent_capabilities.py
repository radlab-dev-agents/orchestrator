"""The four agent capabilities (input_vars, ingest, review, output).

Route-level tests against a throwaway database with stub runner/bus, plus the
pure helpers of `services/capabilities.py`. The review tests drive a real git
repository — the diff must be genuine, not mocked.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.datastructures import UploadFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import SessionIn, SessionVarsIn, TurnIn
from app.config import settings
from app.db import Base
from app.models import Agent, Artifact, ChatSession, Turn
from app.services import capabilities as caps_mod


class FakeRunner:
    def __init__(self):
        self.enqueued: list[str] = []

    async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
        self.enqueued.append(turn_id)
        return turn_id


class FakeBus:
    def __init__(self):
        self.published: list[tuple] = []

    async def publish(self, topic: str, payload: dict) -> None:
        self.published.append((topic, payload))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'caps.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(prepare())

    monkeypatch.setattr(sessions_mod, "session_scope", scope)
    runner = FakeRunner()
    monkeypatch.setattr(sessions_mod, "runner", runner)
    monkeypatch.setattr(sessions_mod, "bus", FakeBus())
    # deliver_attachments opens its own scope through the capabilities module.
    monkeypatch.setattr(caps_mod, "session_scope", scope)

    previous_data_dir = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    (tmp_path / "data" / "uploads").mkdir(parents=True, exist_ok=True)

    yield factory, runner

    object.__setattr__(settings, "data_dir", previous_data_dir)
    asyncio.run(engine.dispose())


def _agent(factory, capabilities=None, **kwargs):
    async def scenario():
        async with factory() as s:
            agent = Agent(name=kwargs.pop("name", "Cap"),
                          slug=f"cap-{uuid4().hex[:10]}",
                          engine="demo",
                          capabilities=capabilities or {},
                          **kwargs)
            s.add(agent)
            await s.commit()
            return agent.id
    return asyncio.run(scenario())


def _session(factory, agent_id, **kwargs):
    async def scenario():
        row = await sessions_mod.create_session(
            SessionIn(agent_id=agent_id, title="cap", **kwargs))
        return row["id"]
    return asyncio.run(scenario())


def _git(args, cwd: Path):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _repo(path: Path) -> Path:
    """`main` holds the base commit, a `feature` branch holds the change —
    the shape of a real PR (base and head must diverge for a diff to exist)."""
    path.mkdir(parents=True, exist_ok=True)
    _git(["init", "-b", "main"], path)
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    _git(["add", "."], path)
    _git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "base"], path)
    _git(["checkout", "-b", "feature"], path)
    (path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    _git(["add", "."], path)
    _git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "change"], path)
    return path


# --------------------------------------------------------------------------- #
#  input_vars — the [[KEY]] map
# --------------------------------------------------------------------------- #
def test_prompt_keys_are_unique_and_ordered():
    prompt = "[[B]] then [[A]] and [[B]] again"
    assert caps_mod.extract_keys(prompt) == ["B", "A"]
    assert caps_mod.render_prompt(prompt, {"A": "1", "B": "2"}) == \
        "2 then 1 and 2 again"
    # unbound keys survive as the literal token
    assert caps_mod.render_prompt("[[X]]", {}) == "[[X]]"


def test_missing_keys_respects_server_bindings():
    assert caps_mod.missing_keys("[[PR]] [[HEAD]]", {}, {"HEAD": "abc"}) == ["PR"]
    assert caps_mod.missing_keys("[[PR]]", {"PR": "u"}, {}) == []


def test_unbound_variable_refuses_the_turn(env):
    factory, _ = env
    agent_id = _agent(factory, {"input_vars": True})
    session_id = _session(factory, agent_id)

    async def scenario():
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.create_turn(session_id, TurnIn(prompt="Review [[PR]]"))
        return exc.value
    error = asyncio.run(scenario())
    assert error.status_code == 400
    assert "[[PR]]" in str(error.detail)


def test_variables_bind_and_the_stored_prompt_is_rendered(env):
    factory, _ = env
    agent_id = _agent(factory, {"input_vars": True})
    session_id = _session(factory, agent_id)

    async def scenario():
        saved = await sessions_mod.update_session_vars(
            session_id, SessionVarsIn(vars={"PR": "https://example.test/pr/7"}))
        turn = await sessions_mod.create_turn(
            session_id, TurnIn(prompt="Diff of [[PR]] please"))
        # a full replace: an unrelated key is gone
        replaced = await sessions_mod.update_session_vars(
            session_id, SessionVarsIn(vars={"OTHER": "x"}))
        return saved, turn, replaced
    saved, turn, replaced = asyncio.run(scenario())
    assert saved["vars"] == {"PR": "https://example.test/pr/7"}
    assert turn["prompt"] == "Diff of https://example.test/pr/7 please"
    assert replaced["vars"] == {"OTHER": "x"}


def test_vars_endpoint_rejects_bad_key_names(env):
    factory, _ = env
    agent_id = _agent(factory, {"input_vars": True})
    session_id = _session(factory, agent_id)

    async def scenario():
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.update_session_vars(
                session_id, SessionVarsIn(vars={"bad key!": "v"}))
        return exc.value.status_code
    assert asyncio.run(scenario()) == 422


# --------------------------------------------------------------------------- #
#  review — the diff, computed at queue time
# --------------------------------------------------------------------------- #
def test_review_diff_rides_along_even_without_a_placeholder(env, tmp_path):
    factory, _ = env
    repo = _repo(tmp_path / "repo")
    agent_id = _agent(factory, {"review": {"base": "main"}},
                      working_dir=str(repo))
    session_id = _session(factory, agent_id)

    async def scenario():
        return await sessions_mod.create_turn(
            session_id, TurnIn(prompt="Please review this change"))
    turn = asyncio.run(scenario())
    prompt = turn["prompt"]
    assert '<diff base="' in prompt and "a.txt" in prompt
    assert "two" in prompt, "the committed change must be in the diff"
    assert "Review instructions" in prompt
    assert '"verdict"' in prompt, "the trailing JSON verdict is demanded"


def test_review_binds_placeholders_and_wins_over_user_values(env, tmp_path):
    factory, _ = env
    repo = _repo(tmp_path / "repo")
    agent_id = _agent(factory, {"review": {"base": "main"}},
                      working_dir=str(repo))
    session_id = _session(factory, agent_id)

    async def scenario():
        await sessions_mod.update_session_vars(
            session_id, SessionVarsIn(vars={"DIFF": "user text"}))
        return await sessions_mod.create_turn(
            session_id, TurnIn(prompt="Review [[DIFF]] from [[BASE]]"))
    prompt = asyncio.run(scenario())["prompt"]
    assert "user text" not in prompt, "the server diff wins over a stale value"
    assert "two" in prompt
    assert "[[DIFF]]" not in prompt and "[[BASE]]" not in prompt


def test_review_outside_a_git_repository_is_400(env, tmp_path):
    factory, _ = env
    plain = tmp_path / "plain"
    plain.mkdir()
    agent_id = _agent(factory, {"review": {"base": "main"}},
                      working_dir=str(plain))
    session_id = _session(factory, agent_id)

    async def scenario():
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.create_turn(
                session_id, TurnIn(prompt="review please"))
        return exc.value
    error = asyncio.run(scenario())
    assert error.status_code == 400
    assert "git" in str(error.detail).lower()


# --------------------------------------------------------------------------- #
#  ingest — uploads land in the working directory
# --------------------------------------------------------------------------- #
def _upload(session_id, name="notes.txt", payload=b"hello"):
    async def scenario():
        return await sessions_mod.upload_attachment(
            session_id,
            UploadFile(file=BytesIO(payload), filename=name))
    return asyncio.run(scenario())


def test_upload_then_turn_records_artifact_and_hint(env):
    factory, _ = env
    agent_id = _agent(factory, {"ingest": {"folder": ""}})
    session_id = _session(factory, agent_id)
    staged = _upload(session_id)
    assert staged["name"] == "notes.txt"

    async def scenario():
        return await sessions_mod.create_turn(
            session_id, TurnIn(prompt="read it", attachment_ids=[staged["id"]]))
    turn = asyncio.run(scenario())
    assert "[attachment] notes.txt" in turn["prompt"]
    assert turn["artifacts"][0]["kind"] == "attachment"
    assert turn["artifacts"][0]["meta"]["name"] == "notes.txt"
    # the staged bytes exist where the runner will copy them from
    staged_path = caps_mod.upload_root() / session_id / staged["id"]
    assert staged_path.is_file()


def test_attachments_need_the_ingest_capability(env):
    factory, _ = env
    agent_id = _agent(factory, {})          # no capabilities at all
    session_id = _session(factory, agent_id)
    # The staging endpoint itself refuses: no file is written for an agent
    # without "Attachments", not only the turn that would use it.
    with pytest.raises(HTTPException) as exc:
        _upload(session_id)
    assert exc.value.status_code == 400
    assert "does not accept attachments" in str(exc.value.detail)

    async def scenario():
        # a path-shaped id never reaches the filesystem
        with pytest.raises(HTTPException) as exc2:
            await sessions_mod.create_turn(
                session_id, TurnIn(prompt="x", attachment_ids=["../escape"]))
        return exc2.value.status_code
    assert asyncio.run(scenario()) == 400


def test_invalid_attachment_folder_is_refused(env):
    factory, _ = env
    agent_id = _agent(factory, {"ingest": {"folder": "../evil"}})
    session_id = _session(factory, agent_id)
    staged = _upload(session_id)

    async def scenario():
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.create_turn(
                session_id, TurnIn(prompt="x", attachment_ids=[staged["id"]]))
        return exc.value.status_code
    assert asyncio.run(scenario()) == 422


def test_deliver_attachments_copies_into_the_folder(env, tmp_path):
    factory, _ = env
    agent_id = _agent(factory, {"ingest": {"folder": "docs"}})
    session_id = _session(factory, agent_id)
    staged = _upload(session_id, name="spec.md", payload=b"# spec")
    turn = asyncio.run(sessions_mod.create_turn(
        session_id, TurnIn(prompt="p", attachment_ids=[staged["id"]])))

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    async def scenario():
        return await caps_mod.deliver_attachments(
            turn["id"], str(workspace), turn["prompt"])
    prompt = asyncio.run(scenario())
    delivered = workspace / "docs" / "spec.md"
    assert delivered.is_file() and delivered.read_text() == "# spec"
    assert "[attachment] docs/spec.md" in prompt

    # a folder that would escape the workspace is skipped, not followed
    async def stage_escape():
        async with factory() as s:
            second = Turn(session_id=session_id, seq=2, prompt="p", status="queued")
            s.add(second)
            await s.flush()
            s.add(Artifact(turn_id=second.id, kind="attachment",
                           path=str(caps_mod.upload_root() / session_id / staged["id"]),
                           meta={"name": "spec.md", "folder": "../../etc"}))
            await s.commit()
            return second.id
    second_id = asyncio.run(stage_escape())

    async def scenario2():
        return await caps_mod.deliver_attachments(second_id, str(workspace), "p")
    assert "skipped" in asyncio.run(scenario2())


# --------------------------------------------------------------------------- #
#  output — parse, validate, merge
# --------------------------------------------------------------------------- #
def test_parse_json_block_variants():
    assert caps_mod.parse_json_block('{"a": 1}') == {"a": 1}
    assert caps_mod.parse_json_block('noise {"a": 1} trailing') == {"a": 1}
    assert caps_mod.parse_json_block('```json\n{"b": 2}\n```') == {"b": 2}
    # the last fenced block wins when several appear
    assert caps_mod.parse_json_block('```json\n{"n": 1}\n```\nmore\n```json\n{"n": 2}\n```') \
        == {"n": 2}
    assert caps_mod.parse_json_block("no json here") is None
    assert caps_mod.parse_json_block("") is None


def test_validate_schema_subset():
    schema = {"type": "object", "required": ["name"],
              "properties": {"name": {"type": "string"},
                             "age": {"type": "number"}}}
    assert caps_mod.validate_schema({"name": "Ada", "age": 36}, schema) == []
    errors = caps_mod.validate_schema({"age": "x"}, schema)
    assert any("missing required field: name" in e for e in errors)
    assert any("field age" in e for e in errors)
    # a boolean is not a number, even though bool subclasses int
    assert caps_mod.validate_schema({"name": "A", "age": True}, schema)


def test_finalize_merges_the_extract_into_session_vars(env):
    factory, _ = env
    schema = {"type": "object", "required": ["name"],
              "properties": {"name": {"type": "string"},
                             "age": {"type": "number"}}}
    agent_id = _agent(factory, {"output": {"schema": schema}})
    session_id = _session(factory, agent_id)

    async def scenario():
        async with sessions_mod.session_scope() as s:
            turn = Turn(session_id=session_id, seq=1, prompt="who?",
                        status="succeeded",
                        result_text='The answer is {"name": "Ada", "age": 36}')
            s.add(turn)
            await s.flush()
            session = await s.get(ChatSession, session_id)
            agent = await s.get(Agent, agent_id)
            notes = await caps_mod.finalize_capabilities(s, turn, session, agent)
            await s.commit()
            return turn.id, notes
    turn_id, notes = asyncio.run(scenario())
    assert notes == []

    async def verify():
        async with factory() as s:
            session = await s.get(ChatSession, session_id)
            artifact = (await s.execute(
                Artifact.__table__.select().where(Artifact.turn_id == turn_id)
            )).first()
            return session.vars, artifact
    vars_after, artifact = asyncio.run(verify())
    assert vars_after == {"name": "Ada", "age": "36"}
    assert artifact is not None and artifact.kind == "extract"


def test_finalize_stores_the_review_verdict_and_returns_a_note(env):
    factory, _ = env
    agent_id = _agent(factory, {"review": {"base": "main"}})
    session_id = _session(factory, agent_id)

    async def scenario():
        async with sessions_mod.session_scope() as s:
            turn = Turn(session_id=session_id, seq=1, prompt="review",
                        status="succeeded",
                        result_text='Looks good.\n{"verdict": "approve",'
                                    ' "summary": "clean change", "issues": []}')
            s.add(turn)
            await s.flush()
            session = await s.get(ChatSession, session_id)
            agent = await s.get(Agent, agent_id)
            notes = await caps_mod.finalize_capabilities(s, turn, session, agent)
            await s.commit()
            return turn.id, notes
    turn_id, notes = asyncio.run(scenario())
    assert len(notes) == 1
    assert notes[0]["kind"] == "review.verdict"
    assert notes[0]["data"]["verdict"] == "approve"

    async def verify():
        async with factory() as s:
            return (await s.execute(
                Artifact.__table__.select().where(Artifact.turn_id == turn_id)
            )).first()
    artifact = asyncio.run(verify())
    assert artifact.kind == "review_verdict"
    assert artifact.meta["summary"] == "clean change"


def test_backup_export_carries_capabilities(env):
    """A configuration backup must not silently drop the capability block."""
    from app.services.transfer import build_export

    factory, _ = env
    _agent(factory, {"input_vars": True, "ingest": {"folder": "docs"}})

    async def scenario():
        async with factory() as s:
            return await build_export(s, only=["agents"])
    export = asyncio.run(scenario())
    item = export["sections"]["agents"][0]
    assert item["capabilities"] == {"input_vars": True, "ingest": {"folder": "docs"}}


def test_finalize_is_silent_on_a_failed_turn(env):
    factory, _ = env
    agent_id = _agent(factory, {"review": {"base": "main"},
                                "output": {"schema": {"type": "object"}}})
    session_id = _session(factory, agent_id)

    async def scenario():
        async with sessions_mod.session_scope() as s:
            turn = Turn(session_id=session_id, seq=1, prompt="x",
                        status="failed", result_text='{"verdict": "approve"}')
            s.add(turn)
            await s.flush()
            session = await s.get(ChatSession, session_id)
            agent = await s.get(Agent, agent_id)
            notes = await caps_mod.finalize_capabilities(s, turn, session, agent)
            await s.commit()
            return notes
    assert asyncio.run(scenario()) == []
