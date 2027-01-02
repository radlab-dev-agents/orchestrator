"""The Helper on a stopped merge: it is told what both sides were for, it answers conflict
by conflict, and a file is never cut (a long one used to come back without its second half)."""
from __future__ import annotations

import asyncio
import json
import subprocess
from contextlib import asynccontextmanager

import pytest
from app.api.routes import flows as flows_mod
from app.api.routes.schemas import MergeHelpIn
from app.db import Base
from app.models import Flow, FlowRun, NodeRun
from app.services import helper, merge_help
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

FILLER = [f"line_{i} = {i}" for i in range(4000)]


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@local", *args], cwd=cwd,
                   check=args[0] != "merge", capture_output=True)


@pytest.fixture()
def repo(tmp_path):
    """Two conflicts far into a long file."""
    root = tmp_path / "repo"
    root.mkdir()

    def write(first, second):
        lines = [*FILLER[:3000], *first, *FILLER[3000:3500], *second, *FILLER[3500:]]
        (root / "app.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    git("init", "-q", "-b", "main", cwd=root)
    write(["state = {}"], ["size = 1"])
    git("add", "-A", cwd=root)
    git("commit", "-qm", "base", cwd=root)
    git("checkout", "-qb", "agent", cwd=root)
    write(["state = {}", "repairs = {}"], ["size = 3"])
    git("commit", "-qam", "remember repairs", cwd=root)
    git("checkout", "-q", "main", cwd=root)
    write(["state = {}", "fills = set()"], ["size = 2"])
    git("commit", "-qam", "count fills", cwd=root)
    git("merge", "-q", "agent", cwd=root)
    return root


@pytest.fixture()
def db(tmp_path, monkeypatch, repo):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 't.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as s:
            yield s
            await s.commit()

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with scope() as s:
            flow = Flow(name="Upgrade", description="Better drafts", files=[], graph={"nodes": [
                {"key": "a", "kind": "agent", "label": "Fill", "prompt": "Count the fills"},
                {"key": "b", "kind": "agent", "label": "Repair", "prompt": "Keep repairs apart"},
                {"key": "c", "kind": "agent", "label": "Docs", "prompt": "Write the docs"}], "edges": []})
            s.add(flow)
            await s.flush()
            run = FlowRun(flow_id=flow.id, status="running", inputs={"task": "Drafts in parts"}, context={})
            s.add(run)
            await s.flush()
            files = {"handover": {"files": ["app.py"]}}
            s.add(NodeRun(flow_run_id=run.id, node_key="a", status="succeeded",
                          outputs={"text": "Added fills.", **files}))
            s.add(NodeRun(flow_run_id=run.id, node_key="c", status="succeeded",
                          outputs={"text": "Wrote docs.", "handover": {"files": ["README.md"]}}))
            node = NodeRun(flow_run_id=run.id, node_key="b", status="waiting", outputs={
                "text": "Added repairs.", "merge_conflict": {"base_root": str(repo), "files": ["app.py"]}})
            s.add(node)
            await s.flush()
            return run.id, node.id
    ids = asyncio.run(prepare())
    monkeypatch.setattr(flows_mod, "session_scope", scope)
    yield ids
    asyncio.run(engine.dispose())


def ask(monkeypatch, ids, what, reply, **body):
    """Events of one request, and what the model was sent."""
    sent = []

    async def stream(provider, model, messages, effort=""):
        sent.append(messages)
        for i in range(0, len(reply), 7):
            yield {"type": "text", "text": reply[i:i + 7]}

    async def resolve(*_):
        return None, "m"
    monkeypatch.setattr(helper, "stream_chat_events", stream)
    monkeypatch.setattr(helper, "_resolve", resolve)

    async def run():
        response = await flows_mod.help_with_node_merge_conflict(*ids, what, MergeHelpIn(path="app.py", **body))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator]
    return asyncio.run(run()), sent


TWO = """=== CONFLICT 1 ===
DECISION: merge
WHY: Both keep their own state.
RESULT:
fills = set()
repairs = {}
=== END 1 ===
=== CONFLICT 2 ===
DECISION: ask
WHY: Size 2 or size 3?
=== END 2 ===
"""


def test_every_conflict_is_answered_on_its_own_with_the_purpose_of_both_sides(db, monkeypatch):
    events, sent = ask(monkeypatch, db, "propose", TWO, instruction="keep both")
    hunks = [e for e in events if e["type"] == "hunk"]
    assert hunks[0] == {"type": "hunk", "index": 0, "lines": ["fills = set()", "repairs = {}"],
                        "ask": False, "why": "Both keep their own state."}
    assert hunks[1]["ask"] and hunks[1]["lines"] is None and hunks[1]["why"] == "Size 2 or size 3?"
    assert events[-1] == {"type": "done"}
    text = sent[0][1]["content"]
    for told in ("keep both", "Drafts in parts", "Better drafts", "Count the fills", "Added fills.",
                 "Keep repairs apart", "Added repairs.", "remember repairs", "count fills",
                 "--- OURS ---\nfills = set()", "--- THEIRS ---\nrepairs = {}", "--- BASE ---\nsize = 1"):
        assert told in text, told
    assert "Write the docs" not in text, "a step that did not touch the file says nothing about it"
    ours, theirs = text.split("Purpose of THEIRS")
    assert "Count the fills" in ours and "Keep repairs apart" in theirs
    assert len(text) < 9000, "the rest of a long file is not sent"


def test_only_the_open_ones_are_asked_about(db, monkeypatch):
    events, sent = ask(monkeypatch, db, "propose", TWO, hunks=[1])
    assert [e["index"] for e in events if e["type"] == "hunk"] == [1]
    assert "=== CONFLICT 1 ===" not in sent[0][1]["content"]


def test_a_cut_answer_is_no_answer(db, monkeypatch):
    events, _ = ask(monkeypatch, db, "propose", TWO[:TWO.index("repairs")])
    hunks = [e for e in events if e["type"] == "hunk"]
    assert [h["lines"] for h in hunks] == [None, None] and all(h["ask"] for h in hunks)


def test_a_conflict_too_long_is_left_to_the_human(db, monkeypatch):
    monkeypatch.setattr(merge_help, "MAX_CONFLICT", 10)
    events, sent = ask(monkeypatch, db, "propose", TWO)
    assert sent == [] and all("too long" in e["why"] for e in events if e["type"] == "hunk")


def test_explain_streams_markdown_about_the_same_material(db, monkeypatch):
    events, sent = ask(monkeypatch, db, "explain", "## Why\nSame place.")
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "## Why\nSame place."
    assert "Keep repairs apart" in sent[0][1]["content"]


def test_read_answers():
    def one(body):
        return merge_help.read_answers(f"Sure!\n=== CONFLICT 3 ===\n{body}=== END 3 ===")[3]
    assert one("DECISION: merge\nWHY: x\nRESULT:\n    a\n\n  b\n")["lines"] == ["    a", "", "  b"]
    assert one("DECISION: merge\nWHY: gone\nRESULT:\n")["lines"] == []
    assert one("DECISION: merge\nWHY: x\nRESULT:\n```js\na\n```\n")["lines"] == ["a"]
    assert one("DECISION: merge\nWHY: x\nRESULT:\n<<<<<<< HEAD\na\n")["ask"]
    assert one("DECISION: merge\nWHY: x\nRESULT:\nTitle\n==========\n")["lines"] == ["Title", "=========="]
