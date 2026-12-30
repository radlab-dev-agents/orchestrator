"""Agents: definitions, env-set attachment, smoke test."""
from __future__ import annotations

import asyncio
import copy
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from ...db import session_scope
from ...engines.registry import engine_names
from ...flows.order import step_agents
from ...models import Agent, AgentEnvSet, Approval, ChatSession, EnvSet, Flow, Project, Runner, Turn, utcnow
from ...runner import runner
from ...services import agent_files, versions
from ...services import tags as tag_svc
from ...services.capabilities import MAX_ATTACHMENTS, takes_files
from ...services.envs import agent_env_summary
from ...services.marks import only_archived, with_marks
from .common import _log, _rows, _slugify, copy_name, require_writable
from .schemas import AgentFilesIn, AgentIn, ProjectMoveIn
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()
_files_lock = asyncio.Lock()     # two uploads finishing at once must not drop one
NO_ATTACHMENTS = "turn on \"Attachments\" for this agent before attaching files to it"


def _new_files(refs: list, have: list | None) -> list[dict]:
    """The references the agent does not have yet."""
    known = {(ref["batch"], ref["path"]) for ref in agent_files.clean_refs(have)}
    return [ref for ref in agent_files.clean_refs(refs)
            if (ref["batch"], ref["path"]) not in known]


# --------------------------------------------------------------------------- #
#  Agents
# --------------------------------------------------------------------------- #
@router.get("/agents")
async def list_agents(project_id: str | None = None, strict: bool = False,
                      tag_ids: list[str] | None = Query(default=None),
                      archived: bool | None = None):
    # A direct coroutine call sees the Query default, not None.
    if not isinstance(tag_ids, list):
        tag_ids = None
    """`project_id` — a project id = the global library plus that project's own
    agents; the literal `global` = only agents without a project; absent = every
    agent (the old behaviour). An agent bound to a project is visible only in
    its context, a global one everywhere — same rule as sessions.

    `strict` is the list tabs' view of the same scope: a project lists only its
    own agents (no global mixing), and no `project_id` means global only. The
    editor, which needs project + global together, keeps the loose form."""
    async with session_scope() as db:
        stmt = sa.select(Agent).order_by(Agent.created_at)
        if strict:
            if project_id and project_id != "global":
                stmt = stmt.where(Agent.project_id == project_id)
            else:
                stmt = stmt.where(Agent.project_id.is_(None))
        elif project_id == "global":
            stmt = stmt.where(Agent.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(sa.or_(Agent.project_id.is_(None),
                                     Agent.project_id == project_id))
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "agent", tag_ids)
        stmt = only_archived(stmt, "agent", archived)
        agents = (await db.execute(stmt)).scalars().all()
        by_tags = await tag_svc.tags_by_entity(db, "agent", [a.id for a in agents])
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
        tags_by_id = await embed_many(db, "agent", [agent.id for agent in agents])
        out = []
        for agent in agents:
            item = _rows(agent)
            item["sessions"] = counts.get(agent.id, 0)
            item["env_sets"] = by_agent.get(agent.id, [])
            item["tags"] = by_tags.get(agent.id, [])
            item["tags"] = tags_by_id.get(agent.id, [])
            out.append(item)
        return await with_marks(db, "agent", out)


@router.post("/agents")
async def create_agent(body: AgentIn):
    if body.engine not in engine_names():
        raise HTTPException(400, f"unknown engine: {body.engine}")
    if body.engine == "custom" and not str(
            (body.engine_opts or {}).get("command") or "").strip():
        raise HTTPException(422, "the custom engine needs a command — "
                                "fill \"Command\" in the agent form")
    async with session_scope() as db:
        slug = _slugify(body.name)
        taken = (await db.execute(sa.select(Agent).where(Agent.slug == slug))).scalars().first()
        if taken:
            slug = f"{slug}-{int(utcnow().timestamp()) % 10000}"
        payload = body.model_dump()
        env_ids = payload.pop("env_set_ids", [])
        tag_ids = payload.pop("tag_ids", None)
        if payload.get("project_id") and await db.get(Project, payload["project_id"]) is None:
            raise HTTPException(422, "the project does not exist")
        if payload.get("runner_id") and await db.get(Runner, payload["runner_id"]) is None:
            raise HTTPException(400, "the selected machine does not exist")
        if tag_ids is not None:
            await tag_svc.require_tags_exist(db, tag_ids)   # 404 before any insert
            await require_tag_ids(db, tag_ids)
        agent = Agent(**payload, slug=slug)
        if agent.files and not takes_files(agent):
            raise HTTPException(400, NO_ATTACHMENTS)
        db.add(agent)
        await db.flush()
        if tag_ids is not None:
            await tag_svc.set_entity_tags(db, "agent", agent.id, tag_ids)
        await _apply_env_sets(db, agent.id, env_ids)
        if tag_ids is not None:
            await set_entity_tags(db, "agent", agent.id, tag_ids)
        _log(db, "agent.created", "agent", agent.id, {"engine": agent.engine})
        await db.flush()
        await versions.record_version(
            db, "agent", agent.id, await versions.agent_payload(db, agent), source="create")
        return (await with_marks(db, "agent", [await tag_svc.with_tags(
            db, _rows(agent), "agent", agent.id)]))[0]
        return await embed_tags(db, _rows(agent), "agent", agent.id)


@router.post("/agents/{agent_id}/duplicate")
async def duplicate_agent(agent_id: str):
    """A copy of the definition with its env sets — chats and history stay behind."""
    async with session_scope() as db:
        source = await db.get(Agent, agent_id)
        if not source:
            raise HTTPException(404, "agent does not exist")
        await require_writable(db, "agent", agent_id)
        taken = set((await db.execute(sa.select(Agent.name))).scalars().all())
        name = copy_name(source.name, taken, 120)
        slugs = set((await db.execute(sa.select(Agent.slug))).scalars().all())
        base = slug = _slugify(name)
        number = 2
        while slug in slugs:
            slug, number = f"{base}-{number}", number + 1
        skip = ("id", "name", "slug", "is_archived", "created_at", "updated_at")
        fields = {column.name: copy.deepcopy(getattr(source, column.name))
                  for column in Agent.__table__.columns if column.name not in skip}
        agent = Agent(**fields, name=name, slug=slug)
        db.add(agent)
        await db.flush()
        env_ids = (await db.execute(sa.select(AgentEnvSet.env_set_id)
                                    .where(AgentEnvSet.agent_id == source.id)
                                    .order_by(AgentEnvSet.position))).scalars().all()
        await _apply_env_sets(db, agent.id, list(env_ids))
        _log(db, "agent.duplicated", "agent", agent.id, {"from": source.id})
        await db.flush()
        await versions.record_version(
            db, "agent", agent.id, await versions.agent_payload(db, agent),
            source="create", label="duplicate")
        return (await with_marks(db, "agent", [await tag_svc.with_tags(
            db, _rows(agent), "agent", agent.id)]))[0]


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        item = _rows(agent)
        item["env_sets"] = await agent_env_summary(db, agent.id)
        return (await with_marks(db, "agent", [await tag_svc.with_tags(
            db, item, "agent", agent.id)]))[0]
        return await embed_tags(db, item, "agent", agent.id)


@router.patch("/agents/{agent_id}")
async def update_agent(agent_id: str, body: AgentIn):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        await require_writable(db, "agent", agent_id)
        # `exclude_unset`: PATCH sends only what the form changed. With the full
        # model dump a client that omitted `isolate_worktree` silently reset it to
        # the schema default (True) — an agent "switched off worktrees" started
        # creating them again after any partial update.
        payload = body.model_dump(exclude_unset=True)
        env_ids = payload.pop("env_set_ids", None)
        tag_ids = payload.pop("tag_ids", None)
        if payload.get("project_id") and await db.get(Project, payload["project_id"]) is None:
            raise HTTPException(422, "the project does not exist")
        if payload.get("runner_id") and await db.get(Runner, payload["runner_id"]) is None:
            raise HTTPException(400, "the selected machine does not exist")
        if tag_ids is not None:
            await tag_svc.require_tags_exist(db, tag_ids)   # 404 before any mutation
            await require_tag_ids(db, tag_ids)
        added = _new_files(payload.get("files") or [], agent.files)
        for key, value in payload.items():
            setattr(agent, key, value)
        if added and not takes_files(agent):     # keeping what it has is fine
            raise HTTPException(400, NO_ATTACHMENTS)
        if env_ids is not None:
            await _apply_env_sets(db, agent.id, env_ids)
        if tag_ids is not None:
            await tag_svc.set_entity_tags(db, "agent", agent.id, tag_ids)
        if agent.engine == "custom" and not str(
                (agent.engine_opts or {}).get("command") or "").strip():
            raise HTTPException(422, "the custom engine needs a command — "
                                    "fill \"Command\" in the agent form")
        _log(db, "agent.updated", "agent", agent.id)
        await db.flush()
        # A tag-only PATCH never changes the payload, so record_version's
        # hash check keeps it from burning a DefinitionVersion.
        await versions.record_version(
            db, "agent", agent.id, await versions.agent_payload(db, agent))
        return (await with_marks(db, "agent", [await tag_svc.with_tags(
            db, _rows(agent), "agent", agent.id)]))[0]
        if tag_ids is not None:
            await set_entity_tags(db, "agent", agent.id, tag_ids)
        # A tag-only PATCH leaves the definition payload unchanged, so
        # record_version dedupes it away instead of burning a version.
        await versions.record_version(
            db, "agent", agent.id, await versions.agent_payload(db, agent))
        return await embed_tags(db, _rows(agent), "agent", agent.id)


@router.patch("/agents/{agent_id}/project")
async def move_agent(agent_id: str, body: ProjectMoveIn):
    """Move an agent to another project (or to Global with a null project) —
    the bulk-selection action; the definition itself is untouched."""
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        await require_writable(db, "agent", agent_id)
        if body.project_id and await db.get(Project, body.project_id) is None:
            raise HTTPException(422, "the project does not exist")
        agent.project_id = body.project_id or None
        _log(db, "agent.moved", "agent", agent.id, {"project_id": agent.project_id})
        await db.flush()
        await versions.record_version(
            db, "agent", agent.id, await versions.agent_payload(db, agent))
        return (await with_marks(db, "agent", [await tag_svc.with_tags(
            db, _rows(agent), "agent", agent.id)]))[0]


@router.patch("/agents/{agent_id}/files")
async def update_agent_files(agent_id: str, body: AgentFilesIn):
    """Attach or detach files in place — the flow editor edits an agent's files
    without the rest of its definition."""
    async with _files_lock, session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        await require_writable(db, "agent", agent_id)
        gone = {(ref["batch"], ref["path"]) for ref in agent_files.clean_refs(body.remove)}
        kept = [ref for ref in agent_files.clean_refs(agent.files)
                if (ref["batch"], ref["path"]) not in gone]
        have = {(ref["batch"], ref["path"]) for ref in kept}
        new = [ref for ref in agent_files.clean_refs(body.add)
               if (ref["batch"], ref["path"]) not in have]
        if new and not takes_files(agent):
            raise HTTPException(400, NO_ATTACHMENTS)
        if len(kept) + len(new) > MAX_ATTACHMENTS:
            raise HTTPException(400, f"an agent takes at most {MAX_ATTACHMENTS} files")
        agent.files = kept + new
        _log(db, "agent.files", "agent", agent.id, {"added": len(new), "removed": len(gone)})
        await db.flush()
        await versions.record_version(
            db, "agent", agent.id, await versions.agent_payload(db, agent), label="files")
        return {"files": agent.files}


@router.post("/agents/{agent_id}/unarchive")
async def unarchive_agent(agent_id: str):
    """Bring an archived agent back to the active list — the inverse of the
    plain DELETE archive. Idempotent: an active agent stays active."""
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        agent.is_archived = False
        _log(db, "agent.unarchived", "agent", agent.id)
    return {"ok": True, "is_archived": False}


@router.delete("/agents/{agent_id}")
async def delete_agent(agent_id: str, permanent: bool = False):
    """Archive (the default) or permanently remove the agent.

    `?permanent=true` deletes the definition together with its chat history —
    sessions, turns and events follow the row through the database's cascades
    (approvals carry no foreign key and are cleared by hand). Refused while a
    flow still points at the agent: a dangling `agent_id` would break the graph
    at run time, the same rule a predefined command follows on delete.
    """
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        await require_writable(db, "agent", agent_id)
        if not permanent:
            agent.is_archived = True
            _log(db, "agent.archived", "agent", agent.id)
            return {"ok": True, "archived": True}
        used_by = await _flow_usage(db, agent.id)
        if used_by:
            raise HTTPException(
                409, f"this agent is used by {used_by} flow node(s) — "
                     f"remove it from those graphs first")
        turn_ids = sa.select(Turn.id).where(Turn.session_id.in_(
            sa.select(ChatSession.id).where(ChatSession.agent_id == agent.id)))
        await db.execute(sa.delete(Approval).where(Approval.turn_id.in_(turn_ids)))
        sessions = (await db.execute(
            sa.select(sa.func.count()).select_from(ChatSession)
            .where(ChatSession.agent_id == agent.id))).scalar() or 0
        # A permanent delete drops only this agent's assignments (archiving
        # above keeps them); the tags and other entities' assignments stay.
        await tag_svc.delete_entity_tags(db, "agent", agent.id)
        # The agent's own assignments and those of its cascading sessions go
        # with it; the tags themselves stay.
        session_ids = (await db.execute(sa.select(ChatSession.id).where(
            ChatSession.agent_id == agent.id))).scalars().all()
        await purge_entity_tags(db, "agent", agent.id)
        for session_id in session_ids:
            await purge_entity_tags(db, "session", session_id)
        await db.delete(agent)   # cascades: sessions → turns → run_events, env sets
        _log(db, "agent.deleted", "agent", agent.id, {"sessions": sessions})
        await db.flush()
        return {"ok": True, "sessions_deleted": sessions}


async def _flow_usage(db: AsyncSession, agent_id: str) -> int:
    """How many flow nodes reference the agent (scans the stored graphs)."""
    flows = (await db.execute(sa.select(Flow))).scalars().all()
    return sum(1 for flow in flows
               for node in (flow.graph or {}).get("nodes", [])
               if agent_id in step_agents(node))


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
