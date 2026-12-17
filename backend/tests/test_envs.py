"""Env library tests: encryption, masking, ordering and base env scrubbing."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import secretbox  # noqa: E402
from app.services.envs import BLOCKED_KEYS, merge, scrub_base_env  # noqa: E402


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


def test_decrypt_wrong_key_raises(monkeypatch):
    """A key different from the one used on write = a clear error, not silent garbage."""
    from cryptography.fernet import Fernet

    stored = secretbox.encrypt("anything")
    monkeypatch.setattr(secretbox, "_fernet", Fernet(Fernet.generate_key()))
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
        "ORCH_SECRET_KEY": "key",
        "DATA_DIR": "/tmp/data",
        "ANTHROPIC_API_KEY": "sk-ant-xxx",
    }
    clean = scrub_base_env(base)
    assert clean["ANTHROPIC_API_KEY"] == "sk-ant-xxx"     # not our business — it stays
    assert clean["PATH"] == "/usr/bin"
    for blocked in ("APP_TOKEN", "DATABASE_URL", "ORCH_SECRET_KEY", "DATA_DIR"):
        assert blocked not in clean
    assert not any(key in clean for key in BLOCKED_KEYS)


def test_merge_order_later_wins():
    merged = merge([{"A": "1", "B": "1"}, {"B": "2"}, {"C": "3"}])
    assert merged == {"A": "1", "B": "2", "C": "3"}


def test_resolve_agent_env_order_and_secrets(tmp_path):
    """An isolated database in tmp_path — the service gets its own session, not the global one."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db import Base
    from app.models import Agent, AgentEnvSet, EnvSet, EnvVar
    from app.services.envs import resolve_agent_env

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
