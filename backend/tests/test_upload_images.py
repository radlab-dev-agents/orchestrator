"""Screenshot attachments: image magic-bytes validation, the staged-preview
endpoint, empty-prompt turns and orphan staging cleanup (plan
`plans/chat-screenshot-attachments.md`, phases 3-4).

Route-level tests against a throwaway database with stub runner/bus, like
`test_agent_capabilities.py`.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.datastructures import Headers, UploadFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import SessionIn, TurnIn
from app.config import settings
from app.db import Base
from app.models import Agent
from app.services import capabilities as caps_mod


class FakeRunner:
    def __init__(self):
        self.enqueued: list[str] = []

    async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
        self.enqueued.append(turn_id)
        return turn_id


class FakeBus:
    async def publish(self, topic: str, payload: dict) -> None:
        pass


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'img.db'}")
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
    monkeypatch.setattr(sessions_mod, "runner", FakeRunner())
    monkeypatch.setattr(sessions_mod, "bus", FakeBus())
    monkeypatch.setattr(caps_mod, "session_scope", scope)

    previous_data_dir = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    (tmp_path / "data" / "uploads").mkdir(parents=True, exist_ok=True)

    yield factory
    object.__setattr__(settings, "data_dir", previous_data_dir)
    asyncio.run(engine.dispose())


def _agent(factory, capabilities=None):
    async def scenario():
        async with factory() as s:
            agent = Agent(name="Img", slug=f"img-{uuid4().hex[:10]}", engine="demo",
                          capabilities=capabilities or {})
            s.add(agent)
            await s.commit()
            return agent.id
    return asyncio.run(scenario())


def _session(factory, agent_id):
    async def scenario():
        return await sessions_mod.create_session(
            SessionIn(agent_id=agent_id, title="img"))
    return asyncio.run(scenario())["id"]


def _upload(session_id, name="shot.png", payload=b"", content_type="image/png"):
    async def scenario():
        return await sessions_mod.upload_attachment(
            session_id,
            UploadFile(file=BytesIO(payload), filename=name,
                       headers=Headers({"content-type": content_type})))
    return asyncio.run(scenario())


PNG = b"\x89PNG\r\n\x1a\n" + b"fake png bytes"
JPEG = b"\xff\xd8\xff\xe0" + b"fake jpeg bytes"
GIF = b"GIF89a" + b"fake gif bytes"
WEBP = b"RIFF\x12\x00\x00\x00WEBP" + b"fake webp bytes"
TEXT = b"this is plain text, not an image"


@pytest.mark.parametrize(("name", "payload", "content_type"), [
    ("shot.png", PNG, "image/png"),
    ("shot.jpg", JPEG, "image/jpeg"),
    ("shot.jpeg", JPEG, "image/jpeg"),
    ("anim.gif", GIF, "image/gif"),
    ("shot.webp", WEBP, "image/webp"),
    ("shot.png", PNG, "application/octet-stream"),   # extension alone is enough
])
def test_valid_images_upload(env, name, payload, content_type):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    staged = _upload(session_id, name=name, payload=payload, content_type=content_type)
    assert staged["name"] == name
    assert (caps_mod.upload_root() / session_id / staged["id"]).is_file()


@pytest.mark.parametrize(("name", "payload", "content_type"), [
    ("fake.png", TEXT, "image/png"),                 # text magic in a .png
    ("fake.jpg", PNG, "image/jpeg"),                 # PNG bytes named .jpg
    ("fake.webp", TEXT, "image/webp"),
    ("shot.png", b"", "image/png"),                  # empty file
    ("shot.png", PNG, "image/svg+xml"),              # declared SVG, PNG bytes
])
def test_image_with_wrong_magic_bytes_is_refused(env, name, payload, content_type):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    with pytest.raises(HTTPException) as exc:
        _upload(session_id, name=name, payload=payload, content_type=content_type)
    assert exc.value.status_code == 400
    assert not list((caps_mod.upload_root() / session_id).glob("*"))


def test_svg_upload_is_refused(env):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    with pytest.raises(HTTPException) as exc:
        _upload(session_id, name="vector.svg",
                payload=b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>',
                content_type="image/svg+xml")
    assert exc.value.status_code == 400
    assert "SVG" in str(exc.value.detail)


def test_non_image_upload_keeps_working(env):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    staged = _upload(session_id, name="notes.txt", payload=b"hello",
                     content_type="text/plain")
    assert staged["name"] == "notes.txt"


def test_staged_raw_serves_images_only(env):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    png = _upload(session_id, name="shot.png", payload=PNG)
    response = asyncio.run(sessions_mod.staged_upload_raw(session_id, png["id"]))
    assert response.media_type == "image/png"
    assert Path(response.path).is_file()

    text = _upload(session_id, name="notes.txt", payload=b"hello",
                   content_type="text/plain")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(sessions_mod.staged_upload_raw(session_id, text["id"]))
    assert exc.value.status_code == 415


def test_staged_raw_refuses_traversal_and_missing(env):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    for bad in ("../secret", "..\\secret", "abc", "0123456789-../x",
                "0123456789-no-such-file.png"):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(sessions_mod.staged_upload_raw(session_id, bad))
        assert exc.value.status_code == 404, bad
    with pytest.raises(HTTPException) as exc:
        asyncio.run(sessions_mod.staged_upload_raw("no-such-session",
                                                   "0123456789-x.png"))
    assert exc.value.status_code == 404


def test_empty_prompt_with_attachment_gets_a_default(env):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    staged = _upload(session_id, name="shot.png", payload=PNG)

    async def scenario():
        return await sessions_mod.create_turn(
            session_id, TurnIn(prompt="", attachment_ids=[staged["id"]]))
    turn = asyncio.run(scenario())
    assert "Please look at the attached file(s)." in turn["prompt"]
    assert "[attachment] shot.png" in turn["prompt"]
    assert turn["artifacts"][0]["meta"]["is_image"] is True
    assert turn["artifacts"][0]["path"].endswith(staged["id"])


def test_empty_prompt_without_attachments_is_refused(env):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(sessions_mod.create_turn(session_id, TurnIn(prompt="   ")))
    assert exc.value.status_code == 400


def test_deliver_attachments_copies_a_screenshot(env, tmp_path):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": "shots"}}))
    staged = _upload(session_id, name="screenshot-20261225-120000.png", payload=PNG)
    turn = asyncio.run(sessions_mod.create_turn(
        session_id, TurnIn(prompt="what is this?", attachment_ids=[staged["id"]])))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    prompt = asyncio.run(caps_mod.deliver_attachments(
        turn["id"], str(workspace), turn["prompt"]))
    assert (workspace / "shots" / "screenshot-20261225-120000.png").read_bytes() == PNG
    assert "[attachment] shots/screenshot-20261225-120000.png" in prompt


def _age(path: Path, seconds: float = 25 * 3600):
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_purge_orphan_uploads_keeps_referenced_and_fresh(env):
    factory = env
    session_id = _session(factory, _agent(factory, {"ingest": {"folder": ""}}))
    orphan = _upload(session_id, name="orphan.png", payload=PNG)
    fresh = _upload(session_id, name="fresh.png", payload=PNG)
    claimed = _upload(session_id, name="claimed.png", payload=PNG)
    asyncio.run(sessions_mod.create_turn(
        session_id, TurnIn(prompt="look", attachment_ids=[claimed["id"]])))
    root = caps_mod.upload_root() / session_id
    _age(root / orphan["id"])
    _age(root / claimed["id"])
    assert asyncio.run(caps_mod.purge_orphan_uploads()) == 1
    assert not (root / orphan["id"]).exists()
    assert (root / fresh["id"]).is_file()
    assert (root / claimed["id"]).is_file()
