"""Env library tests: encryption, masking, ordering and base env scrubbing."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes.envs import list_env_sets
from app.services import secretbox
from app.services.envs import BLOCKED_KEYS, merge, scrub_base_env
from app_harness import app_env_fixture, make_agent, run_app  # noqa: F401


def test_encrypt_decrypt_roundtrip():
    secret = "sk-live-abcdef1234567890"
    stored = secretbox.encrypt(secret)
    assert stored.startswith("enc:v1:")
    assert secret not in stored            # the database holds no plain value
    assert secretbox.decrypt(stored) == secret


def test_encrypt_is_not_deterministic():
    """Fernet salts every write — two ciphertexts of the same value differ."""
    assert secretbox.encrypt("same value") != secretbox.encrypt("same value")


def test_preview_never_reveals_value():
    assert secretbox.preview("super-secret-pass").endswith("ass")
    assert "super" not in secretbox.preview("super-secret-pass")
    assert secretbox.preview("ab") == "••"


def test_decrypt_wrong_key_raises():
    """A key different from the one used on write = a clear error, not silent garbage."""
    from cryptography.fernet import Fernet

    stored = "enc:v1:" + Fernet(Fernet.generate_key()).encrypt(b"anything").decode()
    with pytest.raises(ValueError):
        secretbox.decrypt(stored)


def test_plaintext_legacy_value_passes_through():
    assert secretbox.decrypt("legacy-value-without-prefix") == "legacy-value-without-prefix"


def test_scrub_removes_orchestrator_config():
    base = {
        "PATH": "/usr/bin",
        "HOME": "/home/you",
        "APP_TOKEN": "secret-app-token",
        "DATABASE_URL": "postgresql://x",
        "SYQENZA_SECRET_KEY": "key",
        "DATA_DIR": "/tmp/data",
        "ANTHROPIC_API_KEY": "sk-ant-xxx",
    }
    clean = scrub_base_env(base)
    assert clean["ANTHROPIC_API_KEY"] == "sk-ant-xxx"     # not our business — it stays
    assert clean["PATH"] == "/usr/bin"
    for blocked in ("APP_TOKEN", "DATABASE_URL", "SYQENZA_SECRET_KEY", "DATA_DIR"):
        assert blocked not in clean
    assert not any(key in clean for key in BLOCKED_KEYS)


def test_merge_order_later_wins():
    merged = merge([{"A": "1", "B": "1"}, {"B": "2"}, {"C": "3"}])
    assert merged == {"A": "1", "B": "2", "C": "3"}


def test_resolve_agent_env_order_and_secrets(tmp_path):
    """An isolated database in tmp_path — the service gets its own session, not the global one."""
    from app.db import Base
    from app.models import Agent, AgentEnvSet, EnvSet, EnvVar
    from app.services.envs import resolve_agent_env
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path/'env.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            agent = Agent(name="T", slug="t", engine="demo")
            db.add(agent)
            await db.flush()
            first, second = EnvSet(name="first"), EnvSet(name="second")
            db.add_all([first, second])
            await db.flush()
            db.add_all([
                EnvVar(env_set_id=first.id, key="SHARED", value_enc=secretbox.encrypt("z1"),
                       preview="••••z1", is_secret=True),
                EnvVar(env_set_id=first.id, key="ONLY_FIRST", value_enc=secretbox.encrypt("a"),
                       is_secret=True),
                EnvVar(env_set_id=second.id, key="SHARED", value_enc=secretbox.encrypt("z2"),
                       is_secret=True),
                AgentEnvSet(agent_id=agent.id, env_set_id=first.id, position=0),
                AgentEnvSet(agent_id=agent.id, env_set_id=second.id, position=1),
            ])
            await db.flush()
            resolution = await resolve_agent_env(db, agent.id)
        await engine.dispose()
        return resolution

    resolution = asyncio.run(scenario())
    assert resolution.values["SHARED"] == "z2"      # the later set wins
    assert resolution.values["ONLY_FIRST"] == "a"
    assert resolution.keys == ["ONLY_FIRST", "SHARED"]
    assert [s["env_set"] for s in resolution.sources] == ["first", "second"]


def test_a_value_written_with_an_older_key_is_still_read(monkeypatch, tmp_path):
    """The app was renamed, and ORCH_SECRET_KEY of an existing .env with it."""
    from app.config import settings
    from cryptography.fernet import Fernet

    old = Fernet(secretbox._derive("the old key"))
    stored = "enc:v1:" + old.encrypt(b"sk-1").decode()
    in_file = Fernet.generate_key()
    filed = "enc:v1:" + Fernet(in_file).encrypt(b"sk-2").decode()
    monkeypatch.setitem(settings.__dict__, "data_dir", tmp_path)
    monkeypatch.setattr(secretbox, "_fernet", Fernet(Fernet.generate_key()))
    monkeypatch.delenv("ORCH_SECRET_KEY", raising=False)
    for value in (stored, filed):
        with pytest.raises(ValueError):
            secretbox.decrypt(value)
    monkeypatch.setenv("ORCH_SECRET_KEY", "the old key")
    (tmp_path / "secret.key").write_bytes(in_file)
    assert (secretbox.decrypt(stored), secretbox.decrypt(filed)) == ("sk-1", "sk-2")
    assert "ORCH_SECRET_KEY" not in scrub_base_env({"ORCH_SECRET_KEY": "the old key"})


def test_old_names_of_settings_still_work(monkeypatch):
    from app.config import Settings

    for name in ("SECRET_KEY", "PUBLIC_URL"):
        monkeypatch.delenv(f"SYQENZA_{name}", raising=False)
        monkeypatch.setenv(f"ORCH_{name}", "old")
    assert (Settings().secret_key, Settings().public_url) == ("old", "old")
    monkeypatch.setenv("SYQENZA_SECRET_KEY", "new")
    assert Settings().secret_key == "new"


def test_the_agent_gets_its_variables_and_the_chat_names_the_lost_ones(
        app_env, monkeypatch):
    from app import db as db_mod
    from app.models import Agent, AgentEnvSet, ChatSession, EnvSet, EnvVar, RunEvent, Turn
    from cryptography.fernet import Fernet

    seen: dict = {}
    from app.engines.demo import DemoEngine
    real = DemoEngine.build_env

    def build_env(self, req):
        seen.update(real(self, req))
        return seen
    monkeypatch.setattr(DemoEngine, "build_env", build_env)

    async def scenario(queue, _supervisor):
        agent_id = await make_agent(app_env, "A")
        foreign = "enc:v1:" + Fernet(Fernet.generate_key()).encrypt(b"x").decode()
        async with db_mod.session_scope() as s:
            agent = await s.get(Agent, agent_id)
            env = EnvSet(name="Codex envs")
            s.add(env)
            await s.flush()
            s.add_all([EnvVar(env_set_id=env.id, key="GOOD_KEY", value_enc=secretbox.encrypt("v")),
                       EnvVar(env_set_id=env.id, key="LOST_KEY", value_enc=foreign),
                       AgentEnvSet(agent_id=agent_id, env_set_id=env.id, position=0)])
            chat = ChatSession(agent_id=agent_id, title="c", project_id=agent.project_id)
            s.add(chat)
            await s.flush()
            turn = Turn(session_id=chat.id, seq=1, prompt="hi", status="queued")
            s.add(turn)
            await s.flush()
            turn_id = turn.id
        await queue.enqueue_turn(turn_id)
        for _ in range(400):
            async with db_mod.session_scope() as s:
                if (await s.get(Turn, turn_id)).status in ("succeeded", "failed"):
                    break
            await asyncio.sleep(0.05)
        assert seen["GOOD_KEY"] == "v" and "LOST_KEY" not in seen
        async with db_mod.session_scope() as s:
            events = (await s.execute(sa.select(RunEvent).where(
                RunEvent.turn_id == turn_id))).scalars().all()
        told = [e.payload["message"] for e in events if e.type == "info"
                and "LOST_KEY (Codex envs)" in (e.payload.get("message") or "")]
        assert len(told) == 1 and "GOOD_KEY" not in told[0]
        shown = {v["key"]: v["readable"] for v in (await list_env_sets())[0]["vars"]}
        assert shown == {"GOOD_KEY": True, "LOST_KEY": False}

    run_app(monkeypatch, scenario)
