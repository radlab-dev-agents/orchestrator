"""Copilot endpoints: settings + one-shot model help (see services/copilot).

`/copilot/stream` (SSE, same wire shape as provider chats) backs the live
features — composer rewrites, explanations, node prompts, flow drafts.
`/copilot/complete` collects one short reply for the structured background
features (session titles, next-step chips, failed-turn help).
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from ...config import settings
from ...db import session_scope
from ...engines.base import clean_effort
from ...engines.registry import engine_names
from ...models import (
    Agent,
    AgentEnvSet,
    CommandDef,
    EnvSet,
    Flow,
    ModelProvider,
    Project,
    Runner,
    SharedMap,
    utcnow,
)
from ...runners.hub import hub
from ...services import copilot, versions
from ...services.model_providers import ProviderError
from .common import _log, _rows, _slugify
from .schemas import CopilotApplyStepIn, CopilotCompleteIn, CopilotSettingsIn

router = APIRouter()


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@router.get("/copilot/settings")
async def get_copilot_settings():
    async with session_scope() as db:
        return await copilot.get_settings(db)


@router.patch("/copilot/settings")
async def save_copilot_settings(body: CopilotSettingsIn):
    """The copilot provider/model/effort + automation toggles (Settings page).
    A dangling provider is rejected here; a deleted one later answers 409
    on use, which the UI surfaces as a toast."""
    values = body.model_dump()
    if values["effort"] and values["effort"] not in copilot.EFFORTS:
        raise HTTPException(422, f"unknown effort level: {values['effort']!r}")
    async with session_scope() as db:
        if values["provider_id"] and \
                await db.get(ModelProvider, values["provider_id"]) is None:
            raise HTTPException(404, "the copilot provider does not exist")
        saved = await copilot.set_settings(db, values)
        _log(db, "copilot_settings.changed", "settings", "copilot",
             {"provider_id": saved["provider_id"], "model": saved["model"]})
    return saved


@router.post("/copilot/stream")
async def copilot_stream(body: CopilotCompleteIn):
    data = body.model_dump()

    async def gen():
        try:
            async with session_scope() as db:
                async for event in copilot.stream_events(db, body.kind, data):
                    yield _sse(event)
        except copilot.CopilotNotConfigured as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return
        except copilot.CopilotBadRequest as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return
        except ProviderError as exc:
            yield _sse({"type": "error", "message": str(exc)})
            return
        yield _sse({"type": "done"})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@router.post("/copilot/complete")
async def copilot_complete(body: CopilotCompleteIn):
    try:
        async with session_scope() as db:
            text = await copilot.complete_text(db, body.kind, body.model_dump())
    except copilot.CopilotNotConfigured as exc:
        raise HTTPException(409, str(exc)) from exc
    except copilot.CopilotBadRequest as exc:
        raise HTTPException(400, str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(502, str(exc)) from exc
    if body.kind == "add_step":
        # Re-normalize against the real catalog so name references resolve to
        # IDs (and unknown nodes in decision cases warn) before the UI sees it.
        raw = copilot.parse_step_json(text)
        if raw is not None:
            async with session_scope() as db:
                cat = await copilot.flow_draft.catalog(
                    db, scope=body.scope,
                    project_id=body.project_id if body.scope == "project"
                    else None)
            step = copilot.normalize_step_proposal(
                raw, catalog=cat, nodes=body.nodes,
                kind_hint=body.kind_hint, preference=body.preference,
                project_id=body.project_id if body.scope == "project" else None,
                current_flow_id=body.current_flow_id)
            return {"step": step, "text": text}
    return copilot.parse_result(body.kind, text)


async def _find_by_name(db, model, name: str, target_pid: str | None,
                        exclude_archived: bool = False):
    """Scope-precedence lookup by exact name: the target project's own
    member first, then the global one (the flow-draft apply rule)."""
    stmt = sa.select(model).where(model.name == name)
    if exclude_archived:
        stmt = stmt.where(model.is_archived.is_(False))
    rows = (await db.execute(stmt)).scalars().all()
    if target_pid:
        for row in rows:
            if row.project_id == target_pid:
                return row
    for row in rows:
        if row.project_id is None:
            return row
    return None


def _check_existing_scope(row, target_pid: str | None, warnings: list,
                          label: str) -> None:
    if target_pid and row.project_id \
            and row.project_id != target_pid:
        raise HTTPException(400, f"the {label} '{row.name}' belongs to "
                                 "another project")
    if not target_pid and row.project_id:
        warnings.append(
            f"{label} '{row.name}' belongs to a project — a global flow "
            "can use it only when every project member it uses shares "
            "that project")


async def _apply_runner(db, runner_id: str | None, warnings: list) -> str | None:
    """The machine a new definition may point at — never a revoked one.

    A revoked (or deleted) machine downgrades to the local machine with a
    warning rather than failing the confirmed step; an offline machine is
    kept with a warning, matching the agent/command forms, which offer
    offline machines but never revoked ones."""
    if not runner_id:
        return None
    row = await db.get(Runner, runner_id)
    if row is None or row.revoked_at is not None or row.status == "revoked":
        warnings.append(f"runner '{runner_id}' is revoked or no longer "
                        "exists — using this machine instead")
        return None
    if runner_id not in hub.snapshot():
        warnings.append(f"machine '{row.name}' is offline — the definition "
                        "points at it and will run there once it reconnects")
    return runner_id


def _map_section(rec) -> str:
    """The rendered section of one stored shared map (flow-draft apply's shape)."""
    lines = [f'Shared map "{rec.key}" ({rec.path}):']
    if rec.entries:
        lines += [f"- {name} -> {dest}"
                  for name, dest in sorted((rec.entries or {}).items())]
    else:
        lines.append(f"See the attached file {rec.path}.")
    return "\n".join(lines)


async def _find_map(db, key: str, target_pid: str | None):
    rows = (await db.execute(
        sa.select(SharedMap).where(SharedMap.key == key))).scalars().all()
    if target_pid:
        for row in rows:
            if row.project_id == target_pid:
                return row
    for row in rows:
        if row.project_id is None:
            return row
    return None


@router.post("/copilot/add-step/apply")
async def copilot_apply_step(body: CopilotApplyStepIn):
    """Resolve/create the definition behind a previewed step, in one
    transaction. The canvas only places the node afterwards, so a refused
    proposal never leaves an orphan agent/command behind. Only safe
    definition fields are created here (no files/env values — those stay
    with the Agents tab / flow-draft apply, which design them deliberately)."""
    if body.scope not in ("project", "global"):
        raise HTTPException(400, "scope must be 'project' or 'global'")
    async with session_scope() as db:
        target_pid = None
        if body.scope == "project":
            if not body.project_id:
                raise HTTPException(400, "project_id is required for a "
                                         "project step")
            target_pid = body.project_id
            if await db.get(Project, target_pid) is None:
                raise HTTPException(422, "the project does not exist")
        cat = await copilot.flow_draft.catalog(
            db, scope=body.scope, project_id=target_pid)
        step = copilot.normalize_step_proposal(
            body.step, catalog=cat, nodes=body.nodes,
            project_id=target_pid, current_flow_id=body.current_flow_id)
        if step is None:
            raise HTTPException(400, "the proposal is not a readable step")
        if step["action"] == "clarification_needed":
            raise HTTPException(422, step.get("question")
                                or "the step needs one more detail first")
        warnings: list[str] = list(step.get("warnings") or [])
        created = reused = False
        agent_out = command_out = None
        kind = step["kind"]

        if kind == "agent":
            if step.get("mode") == "new_definition":
                defn = step["definition"]
                existing = await _find_by_name(
                    db, Agent, defn["name"], target_pid, exclude_archived=True)
                if existing is not None:
                    step["agent_id"] = existing.id
                    step["mode"] = "existing"
                    reused = True
                    agent_out = _rows(existing)
                    warnings.append(f"agent '{existing.name}' already "
                                    "exists — it was reused, not duplicated")
                else:
                    if defn["engine"] not in engine_names():
                        raise HTTPException(400, f"unknown engine: "
                                                 f"{defn['engine']}")
                    if defn["engine"] == "custom" and not str(
                            (defn.get("engine_opts") or {}).get("command")
                            or "").strip():
                        raise HTTPException(422, "the custom engine needs "
                                                 "a command")
                    defn["runner_id"] = await _apply_runner(
                        db, defn.get("runner_id"), warnings)
                    preset = defn["permission_preset"]
                    if preset == "autonomous" and not settings.allow_yolo:
                        preset = "safe-edit"
                        warnings.append("preset 'autonomous' needs "
                                        "ALLOW_YOLO — created as 'safe-edit'")
                    slug = _slugify(defn["name"])
                    if (await db.execute(sa.select(Agent).where(
                            Agent.slug == slug))).scalars().first():
                        slug = f"{slug}-{int(utcnow().timestamp()) % 10000}"
                    # Existing shared maps ride along like in flow-draft
                    # apply: the rendered section in the skill prompt and
                    # the staged file attached (which turns on ingest).
                    skill = defn.get("skill_prompt") or ""
                    caps = dict(defn.get("capabilities") or {})
                    refs: list[dict] = []
                    for mk in defn.get("map_keys") or []:
                        rec = await _find_map(db, mk, target_pid)
                        if rec is None:
                            warnings.append(f"shared map '{mk}' was not "
                                            "found — it was skipped")
                            continue
                        section = _map_section(rec)
                        if section not in skill:
                            skill = (skill.rstrip() + "\n\n" + section) \
                                if skill.strip() else section
                        ref = rec.file_ref or {}
                        if isinstance(ref, dict) and ref.get("batch") \
                                and ref.get("path") and ref not in refs:
                            refs.append(ref)
                    if refs and not caps.get("ingest"):
                        caps["ingest"] = {"folder": ""}
                    agent = Agent(
                        name=defn["name"], slug=slug,
                        description=defn["description"],
                        emoji=defn.get("emoji") or "🤖",
                        color=defn.get("color") or "#6366f1",
                        engine=defn["engine"], model=defn.get("model") or "",
                        effort=clean_effort(defn.get("effort") or ""),
                        system_prompt=defn.get("system_prompt") or "",
                        skill_prompt=skill,
                        files=refs,
                        project_id=target_pid,
                        working_dir=defn.get("working_dir") or "",
                        permission_preset=preset,
                        isolate_worktree=bool(defn.get("isolate_worktree", True)),
                        max_turns=int(defn.get("max_turns") or 40),
                        max_budget_usd=defn.get("max_budget_usd"),
                        turn_timeout_s=int(defn.get("turn_timeout_s") or 1800),
                        concurrency_limit=int(defn.get("concurrency_limit") or 1),
                        engine_opts=defn.get("engine_opts") or {},
                        runner_id=defn.get("runner_id"),
                        approval_bridge=bool(defn.get("approval_bridge")),
                        capabilities=caps,
                    )
                    db.add(agent)
                    await db.flush()
                    for position, eid in enumerate(defn.get("env_set_ids") or []):
                        if await db.get(EnvSet, eid) is None:
                            warnings.append(f"env set '{eid}' does not "
                                            "exist — it was skipped")
                            continue
                        db.add(AgentEnvSet(agent_id=agent.id, env_set_id=eid,
                                           position=position))
                    await db.flush()
                    _log(db, "agent.created", "agent", agent.id,
                         {"engine": agent.engine, "via": "copilot-add-step"})
                    await versions.record_version(
                        db, "agent", agent.id,
                        await versions.agent_payload(db, agent),
                        source="create")
                    step["agent_id"] = agent.id
                    agent_out = _rows(agent)
                    created = True
            else:
                if not step.get("agent_id"):
                    raise HTTPException(400, "pick an agent for this step "
                                             "or create a new specialized one")
                row = await db.get(Agent, step["agent_id"])
                if row is None or row.is_archived:
                    raise HTTPException(400, "the chosen agent does not exist")
                _check_existing_scope(row, target_pid, warnings, "agent")
                step["agent_id"] = row.id
                agent_out = _rows(row)
        elif kind == "script":
            if step.get("mode") == "new_definition":
                defn = step["definition"]
                if not str(defn.get("command") or "").strip():
                    raise HTTPException(400, "the new command has no "
                                             "command text")
                existing = await _find_by_name(
                    db, CommandDef, defn["name"], target_pid)
                if existing is not None:
                    step["command_id"] = existing.id
                    step["mode"] = "existing"
                    reused = True
                    command_out = _rows(existing)
                    warnings.append(f"command '{existing.name}' already "
                                    "exists — it was reused, not duplicated")
                else:
                    defn["runner_id"] = await _apply_runner(
                        db, defn.get("runner_id"), warnings)
                    row = CommandDef(
                        name=defn["name"], description=defn["description"],
                        command=defn["command"],
                        timeout_s=int(defn.get("timeout_s") or 900),
                        runner_id=defn.get("runner_id"),
                        project_id=target_pid)
                    db.add(row)
                    await db.flush()
                    _log(db, "command.created", "command", row.id,
                         {"name": row.name, "via": "copilot-add-step"})
                    step["command_id"] = row.id
                    command_out = _rows(row)
                    created = True
            elif step.get("mode") == "inline":
                if not str(step.get("inline_command") or "").strip():
                    raise HTTPException(400, "the inline command is empty")
            else:
                if not step.get("command_id"):
                    raise HTTPException(400, "pick a command for this step, "
                                             "write an inline one, or create "
                                             "a definition")
                row = await db.get(CommandDef, step["command_id"])
                if row is None:
                    raise HTTPException(400, "the chosen command does not exist")
                _check_existing_scope(row, target_pid, warnings, "command")
                step["command_id"] = row.id
                command_out = _rows(row)
        elif kind in ("subflow", "foreach"):
            if not step.get("flow_id"):
                raise HTTPException(400, "pick a flow for this step")
            row = await db.get(Flow, step["flow_id"])
            if row is None:
                raise HTTPException(400, "the chosen flow does not exist")
            if body.current_flow_id and row.id == body.current_flow_id:
                raise HTTPException(400, "a flow cannot call itself")
            if kind == "foreach" and not step.get("items"):
                raise HTTPException(400, "the fan-out needs an items "
                                         "expression (e.g. {{ inputs.items }})")
        elif kind == "decision":
            if not step.get("cases"):
                raise HTTPException(400, "the decision needs at least one case")
        elif kind == "approval":
            if not str(step.get("message") or "").strip():
                raise HTTPException(400, "the approval needs a message")
        elif kind == "note" and not str(step.get("note") or "").strip():
            raise HTTPException(400, "the note needs text")

        step["warnings"] = warnings
        return {"step": step, "kind": kind, "created": created,
                "reused": reused, "warnings": warnings,
                "agent": agent_out, "command": command_out}
