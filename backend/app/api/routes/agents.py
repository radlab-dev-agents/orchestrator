"""Agents: definitions, env-set attachment, smoke test."""
from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from ...db import session_scope
from ...engines.registry import engine_names
from ...models import Agent, AgentEnvSet, ChatSession, EnvSet, Project, Runner, Turn, utcnow
from ...runner import runner
from ...services.envs import agent_env_summary
from .common import _log, _rows, _slugify
from .schemas import AgentIn

router = APIRouter()


# --------------------------------------------------------------------------- #
#  Agents
# --------------------------------------------------------------------------- #
@router.get("/agents")
async def list_agents(project_id: str | None = None):
    """`project_id` — a project id = the global library plus that project's own
    agents; the literal `global` = only agents without a project; absent = every
    agent (the old behaviour). An agent bound to a project is visible only in
    its context, a global one everywhere — same rule as sessions."""
    async with session_scope() as db:
        stmt = sa.select(Agent).order_by(Agent.created_at)
        if project_id == "global":
            stmt = stmt.where(Agent.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(sa.or_(Agent.project_id.is_(None),
                                     Agent.project_id == project_id))
        agents = (await db.execute(stmt)).scalars().all()
        counts = dict((await db.execute(
            sa.select(ChatSession.agent_id, sa.func.count())
            .group_by(ChatSession.agent_id))).all())
        by_agent: dict[str, list[dict]] = {}
        rows = (await db.execute(
            sa.select(AgentEnvSet.agent_id, EnvSet.id, EnvSet.name, AgentEnvSet.position)
            .join(EnvSet, EnvSet.id == AgentEnvSet.env_set_id)
            .order_by(AgentEnvSet.position))).all()
        for agent_id, env_id, name, position in rows:
            by_agent.setdefault(agent_id, []).append(
                {"id": env_id, "name": name, "position": position})
        out = []
        for agent in agents:
            item = _rows(agent)
            item["sessions"] = counts.get(agent.id, 0)
            item["env_sets"] = by_agent.get(agent.id, [])
            out.append(item)
        return out


@router.post("/agents")
async def create_agent(body: AgentIn):
    if body.engine not in engine_names():
        raise HTTPException(400, f"unknown engine: {body.engine}")
    async with session_scope() as db:
        slug = _slugify(body.name)
        taken = (await db.execute(sa.select(Agent).where(Agent.slug == slug))).scalars().first()
        if taken:
            slug = f"{slug}-{int(utcnow().timestamp()) % 10000}"
        payload = body.model_dump()
        env_ids = payload.pop("env_set_ids", [])
        if payload.get("project_id") and await db.get(Project, payload["project_id"]) is None:
            raise HTTPException(422, "the project does not exist")
        if payload.get("runner_id") and await db.get(Runner, payload["runner_id"]) is None:
            raise HTTPException(400, "the selected machine does not exist")
        agent = Agent(**payload, slug=slug)
        db.add(agent)
        await db.flush()
        await _apply_env_sets(db, agent.id, env_ids)
        _log(db, "agent.created", "agent", agent.id, {"engine": agent.engine})
        await db.flush()
        return _rows(agent)


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        item = _rows(agent)
        item["env_sets"] = await agent_env_summary(db, agent.id)
        return item


@router.patch("/agents/{agent_id}")
async def update_agent(agent_id: str, body: AgentIn):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        # `exclude_unset`: PATCH sends only what the form changed. With the full
        # model dump a client that omitted `isolate_worktree` silently reset it to
        # the schema default (True) — an agent "switched off worktrees" started
        # creating them again after any partial update.
        payload = body.model_dump(exclude_unset=True)
        env_ids = payload.pop("env_set_ids", None)
        if payload.get("project_id") and await db.get(Project, payload["project_id"]) is None:
            raise HTTPException(422, "the project does not exist")
        if payload.get("runner_id") and await db.get(Runner, payload["runner_id"]) is None:
            raise HTTPException(400, "the selected machine does not exist")
        for key, value in payload.items():
            setattr(agent, key, value)
        if env_ids is not None:
            await _apply_env_sets(db, agent.id, env_ids)
        _log(db, "agent.updated", "agent", agent.id)
        await db.flush()
        return _rows(agent)


@router.delete("/agents/{agent_id}")
async def archive_agent(agent_id: str):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        agent.is_archived = True
        _log(db, "agent.archived", "agent", agent.id)
        return {"ok": True}


@router.post("/agents/{agent_id}/smoke")
async def smoke_test(agent_id: str):
    """Smoke test: a single turn checking whether the CLI answers at all."""
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        session = ChatSession(agent_id=agent.id, project_id=agent.project_id,
                              title="smoke-test", isolate_worktree=False,
                              working_dir=agent.working_dir or "")
        db.add(session)
        await db.flush()
        turn = Turn(session_id=session.id, seq=1, status="queued",
                    prompt="Answer in one sentence: what is your version and model? "
                           "Do not change any files.")
        db.add(turn)
        await db.flush()
        ids = (session.id, turn.id)
    await runner.enqueue_turn(ids[1], priority=10)
    return {"session_id": ids[0], "turn_id": ids[1]}


async def _apply_env_sets(db: AsyncSession, agent_id: str, env_ids: list[str]) -> None:
    """Sets the attached env sets (order = order in the list)."""
    await db.execute(sa.delete(AgentEnvSet).where(AgentEnvSet.agent_id == agent_id))
    for position, env_id in enumerate(env_ids):
        if not env_id:
            continue
        if await db.get(EnvSet, env_id) is None:
            continue
        db.add(AgentEnvSet(agent_id=agent_id, env_set_id=env_id, position=position))
