"""Resolving environment variables for an agent run.

Order (later overrides earlier):
  1. the process base environment — **scrubbed** of the orchestrator's own configuration,
  2. env sets attached to the agent (in attachment order),
  3. overrides passed when the turn is created (e.g. by a remote runner).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AgentEnvSet, EnvSet, EnvVar
from .secretbox import decrypt

# What we never leak into agent processes: our own configuration and infrastructure
# secrets. The agent needs neither APP_TOKEN nor a database connection string.
BLOCKED_PREFIXES = ("SYQENZA_", "ORCH_", "APP_TOKEN", "DATABASE_URL", "UVICORN_", "PLAYWRIGHT_")
BLOCKED_KEYS = {"DATA_DIR", "APP_HOST", "APP_PORT", "ALLOW_YOLO", "DEMO_ENGINE"}


def scrub_base_env(base: dict[str, str]) -> dict[str, str]:
    clean = {}
    for key, value in base.items():
        if key in BLOCKED_KEYS or any(key.startswith(p) for p in BLOCKED_PREFIXES):
            continue
        clean[key] = value
    return clean


@dataclass
class EnvResolution:
    values: dict[str, str]
    sources: list[dict]          # for auditing: the set + keys (no values)
    unreadable: list[str] = field(default_factory=list)   # "KEY (set)", left out of `values`

    @property
    def keys(self) -> list[str]:
        return sorted(self.values)

    @property
    def problem(self) -> str:
        """What to tell the user when the agent starts without some of its variables."""
        if not self.unreadable:
            return ""
        return (f"The agent runs without {', '.join(self.unreadable)}: saved with another "
                "encryption key, so it cannot be read. Enter the value again in Settings → "
                "Environments, or bring back the previous SYQENZA_SECRET_KEY or data/secret.key.")


async def resolve_agent_env(db: AsyncSession, agent_id: str,
                            base: dict[str, str] | None = None) -> EnvResolution:
    """Builds the complete set of variables for the agent process."""
    values: dict[str, str] = {}
    sources: list[dict] = []
    unreadable: list[str] = []

    links = (await db.execute(
        sa.select(AgentEnvSet).where(AgentEnvSet.agent_id == agent_id)
        .order_by(AgentEnvSet.position))).scalars().all()

    for link in links:
        env_set = await db.get(EnvSet, link.env_set_id)
        if env_set is None:
            continue
        variables = (await db.execute(
            sa.select(EnvVar).where(EnvVar.env_set_id == env_set.id)
            .order_by(EnvVar.key))).scalars().all()
        keys = []
        for variable in variables:
            if not variable.key:
                continue
            try:
                values[variable.key] = decrypt(variable.value_enc)
                keys.append(variable.key)
            except ValueError:
                # cannot decrypt — never send garbage to the process, and say so
                unreadable.append(f"{variable.key} ({env_set.name})")
        sources.append({"env_set": env_set.name, "keys": keys})

    if base:
        for key, value in base.items():
            values[key] = value
    # a later set, or the caller, may have given the same variable in a readable form
    unreadable = [name for name in unreadable if name.split(" (", 1)[0] not in values]
    return EnvResolution(values=values, sources=sources, unreadable=unreadable)


async def agent_env_summary(db: AsyncSession, agent_id: str) -> list[dict]:
    """What is attached to the agent — for the UI (set names and keys, no values)."""
    links = (await db.execute(
        sa.select(AgentEnvSet).where(AgentEnvSet.agent_id == agent_id)
        .order_by(AgentEnvSet.position))).scalars().all()
    out = []
    for link in links:
        env_set = await db.get(EnvSet, link.env_set_id)
        if env_set is None:
            continue
        keys = list((await db.execute(
            sa.select(EnvVar.key).where(EnvVar.env_set_id == env_set.id)
            .order_by(EnvVar.key))).scalars().all())
        out.append({"id": env_set.id, "name": env_set.name, "keys": keys,
                    "position": link.position})
    return out


def merge(parts: Iterable[dict[str, str]]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for part in parts:
        merged.update(part)
    return merged
