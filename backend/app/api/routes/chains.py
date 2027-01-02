"""Chains of flows — the drawing half of **Planned**.

In Planned you drag flow after flow onto the canvas, give every arrow its trigger
(*after the previous one succeeded*, *on a cron*, *on a webhook*) and name the line. A
chain is a row in `flow_chains`: the flows in order, each with the trigger that starts
its run. Nothing new runs because of it — a step is an ordinary trigger, the same one
the Triggers modal of a flow lists and the same one a cron fires and the engine chains.
The canvas is what writes them: instead of clicking through dialogs you drop the flows,
set the arrows, and the chain stores which flow and which trigger each step points at.
The ports of the drawing travel with the step, so the line is redrawn the way it was drawn.

The routes take no FastAPI dependencies — like the rest of the API they open their own
`session_scope` — so the tests call the coroutines directly.
"""
from __future__ import annotations

import contextlib
from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query

from ...db import session_scope
from ...flows import plans
from ...models import Flow, FlowChain, FlowRun, PlanRun, PlanStepRun, Project, Trigger, new_id
from ...realtime import bus
from ...services import (
    commit_msg,
    helper,
    merge_conflict,
    notify_rules,
    run_check,
    run_files,
    run_settings,
    worktrees,
)
from ...services import tags as tag_svc
from ...services.marks import only_archived, with_marks
from ...services.triggers import OUTCOMES, CronError, new_secret, normalize_zone, parse_cron
from .common import _log, _rows
from .merge_stream import MergeHelp, merge_help_stream
from .notify_rules import channels_out
from .planned import _chain_row, _chain_steps, _planned_payload, shares_copy
from .schemas import (
    BlockFormIn,
    ChainStepIn,
    FlowChainIn,
    FlowChainPatchIn,
    MergeCompleteIn,
    MergeHelpIn,
    MergeResolveFileIn,
    MergeSideIn,
    PlanRunIn,
    RunFormIn,
)
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags
from .triggers import _check_no_cycle, _check_source

router = APIRouter()


async def _require_project(db, body_project: str | None) -> str:
    """A plan (chain) is drawn inside a project — same rule as a flow."""
    project_id = (body_project or "").strip()
    if not project_id:
        raise HTTPException(422, "plans require a project — create the plan "
                                 "inside a project (project_id)")
    if await db.get(Project, project_id) is None:
        raise HTTPException(422, "the project does not exist")
    return project_id

_PORTS = ("top", "right", "bottom", "left")
_KINDS = ("cron", "webhook", "flow_run")
# Where a step may sit on the canvas. The clamp is generous (nobody drags a plan a
# hundred thousand pixels away) but it keeps a hand-written API call from storing
# something the canvas cannot draw.
_COORD = 100_000.0


def _position(raw) -> dict | None:
    """`{x, y}` as the canvas sends it, or `None` when it says nothing usable.

    Geometry only — the same contract as a flow node's `position`: a step that comes
    back where it was drawn, and a step drawn before this existed (or created from the
    New plan dialog) simply has none, so the canvas lays its line out itself.
    """
    if not isinstance(raw, dict):
        return None
    try:
        x = float(raw.get("x"))
        y = float(raw.get("y"))
    except (TypeError, ValueError):
        return None
    clamp = lambda value: round(max(-_COORD, min(_COORD, value)), 1)   # noqa: E731
    return {"x": clamp(x), "y": clamp(y)}


# --------------------------------------------------------------------------- #
#  The steps
# --------------------------------------------------------------------------- #
def _clean_steps(body_steps: list[ChainStepIn]) -> list[ChainStepIn]:
    """A step list as the canvas sends it, checked before anything is written.

    Every step names a flow and the ports its arrows draw through; the trigger of a
    step is either the one it names (`trigger_id`) or the one described here (`kind`
    for the head of the line, `source_outcome` for an arrow). Only the references are
    stored — a trigger is read back on every fetch (its name may have been edited, its
    cron changed), so a chain never goes stale.
    """
    cleaned: list[ChainStepIn] = []
    seen: set[str] = set()
    for step in body_steps:
        flow_id = step.flow_id.strip()
        if not flow_id:
            raise HTTPException(400, "a chain step needs a flow")
        if flow_id in seen:
            raise HTTPException(400, "a flow is in the chain twice — it would wait for itself")
        seen.add(flow_id)
        for value in (step.from_port, step.to_port):
            if value is not None and value not in _PORTS:
                raise HTTPException(400, f"unknown port {value!r}")
        outcome = (step.source_outcome or "any").strip()
        if outcome not in OUTCOMES:
            raise HTTPException(400, f"outcome must be one of {', '.join(OUTCOMES)}")
        if step.kind is not None and step.kind not in _KINDS:
            raise HTTPException(400, f"kind must be one of {', '.join(_KINDS)}")
        zone = ""
        if step.kind == "cron":
            try:
                parse_cron(step.schedule)
                zone = normalize_zone(step.timezone)
            except CronError as exc:
                raise HTTPException(400, f"bad cron expression: {exc}") from exc
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        cleaned.append(step.model_copy(update={
            "flow_id": flow_id,
            "trigger_id": (step.trigger_id or "").strip() or None,
            "name": step.name.strip()[:120],
            "schedule": step.schedule.strip() if step.kind == "cron" else "",
            "timezone": zone if step.kind == "cron" else None,
            "source_outcome": outcome,
            "position": _position(step.position),
        }))
    return cleaned


def _steps_of(steps: list[ChainStepIn]) -> list[dict]:
    """`[{flow_id, trigger_id, from_port, to_port, position}]` — the references a chain
    stores and nothing more: the flow of the step, the trigger that starts it, the canvas
    sides its two arrows pass through and where the step sits (geometry only, exactly
    like the `position` of a flow node)."""
    return [{"flow_id": step.flow_id, "trigger_id": step.trigger_id,
             "from_port": step.from_port, "to_port": step.to_port,
             "position": step.position} for step in steps]


async def _flow_names(db) -> dict[str, str]:
    rows = (await db.execute(sa.select(Flow.id, Flow.name))).all()
    return dict(rows)


# --------------------------------------------------------------------------- #
#  The shape the canvas reads
# --------------------------------------------------------------------------- #
async def _chain_out(db, chain: FlowChain) -> dict:
    """A chain row with its steps resolved — the flow and the trigger of every step.

    (`_chain_steps` does the resolving; a step whose flow or trigger no longer exists
    keeps its place, so a damaged chain can be repaired instead of vanishing.)
    """
    out = _chain_row(chain, await _chain_steps(db, chain.steps or []))
    out["one_copy"] = await shares_copy(db, chain.id)
    return await tag_svc.with_tags(db, out, "plan", chain.id)
    return await embed_tags(db, _chain_row(chain, await _chain_steps(db, chain.steps or [])),
                            "plan", chain.id)


def _with_secrets(out: dict, secrets: dict[str, str]) -> dict:
    """The chain as the canvas reads it, plus the webhook secrets made by this save.

    A secret is shown exactly once — here, in the answer to the request that generated
    it — because only its hash is stored. `webhook_secrets` is a map `trigger_id → the
    plaintext`, so the view can say *which* arrow of the line to call with it.
    """
    if secrets:
        out["webhook_secrets"] = secrets
    return out


async def _chains_out(db, project_id: str | None = None,
                      tag_ids: list[str] | None = None,
                      archived: bool | None = None) -> list[dict]:
    stmt = sa.select(FlowChain).order_by(FlowChain.created_at)
    if project_id:
        stmt = stmt.where(FlowChain.project_id == project_id)
    if tag_ids is not None:
        stmt = await filter_by_tags(db, stmt, "plan", tag_ids)
    stmt = only_archived(stmt, "plan", archived)
    rows = (await db.execute(stmt)).scalars().all()
    tags_by_id = await embed_many(db, "plan", [row.id for row in rows])
    out: list[dict] = []
    for row in rows:
        item = _chain_row(row, await _chain_steps(db, row.steps or []))
        item["tags"] = tags_by_id.get(row.id, [])
        item["one_copy"] = await shares_copy(db, row.id)
        out.append(item)
    return await with_marks(db, "plan", out)


# --------------------------------------------------------------------------- #
#  The endpoints
# --------------------------------------------------------------------------- #
@router.get("/flow-chains")
async def list_chains(project_id: str | None = None,
                      tag_ids: list[str] | None = Query(default=None),
                      archived: bool | None = None):
    # A direct coroutine call sees the Query default, not None.
    if not isinstance(tag_ids, list):
        tag_ids = None
    """Every plan (the cross-project index) or the plans of one project."""
    async with session_scope() as db:
        return await _chains_out(db, project_id, tag_ids, archived)


@router.get("/flow-chains/{chain_id}")
async def get_chain(chain_id: str):
    async with session_scope() as db:
        chain = await db.get(FlowChain, chain_id)
        if chain is None:
            raise HTTPException(404, "chain does not exist")
        return await _chain_out(db, chain)


@router.post("/flow-chains")
async def create_chain(body: FlowChainIn):
    steps = _clean_steps(body.steps)
    if not steps:
        raise HTTPException(400, "a chain needs at least one flow")
    async with session_scope() as db:
        # The flows are checked first — a step pointing at a deleted flow is a
        # 404 no matter what the project says (the old behaviour, kept).
        names = await _flow_names(db)
        missing = next((step for step in steps if step.flow_id not in names), None)
        if missing is not None:
            raise HTTPException(404, f"the flow “{names.get(missing.flow_id, missing.flow_id)}” "
                                     f"does not exist")
        # The project: what the body says, else the project of the line's flows —
        # a plan always lives inside a project either way.
        project_id = (body.project_id or "").strip() or None
        if project_id:
            if await db.get(Project, project_id) is None:
                raise HTTPException(422, "the project does not exist")
        else:
            head = await db.get(Flow, steps[0].flow_id)
            project_id = head.project_id if head else None
            if not project_id:
                raise HTTPException(422, "plans require a project — the flows of this "
                                         "line have no project (project_id)")
        if body.tag_ids is not None:
            await tag_svc.require_tags_exist(db, body.tag_ids)   # 404 before any insert
            await require_tag_ids(db, body.tag_ids)
        chain = FlowChain(id=new_id(), name=body.name.strip()[:160] or "Chain",
                          description=body.description, enabled=body.enabled,
                          project_id=project_id)
        db.add(chain)
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "plan", chain.id, body.tag_ids)
        _, secrets = await _write_steps(db, chain, steps, await _flow_names(db))
        await run_settings.write(db, "plan", chain.id, {"one_copy": body.one_copy})
        if body.tag_ids is not None:
            await tag_svc.set_entity_tags(db, "plan", chain.id, body.tag_ids)
        _log(db, "chain.created", "chain", chain.id,
             {"name": chain.name, "steps": len(steps), "project": project_id})
        await db.flush()
        return _with_secrets(await _chain_out(db, chain), secrets)


def _step_trigger_ids(raw_steps: list | None) -> set[str]:
    """All trigger ids referenced by a chain's stored step list."""
    return {step["trigger_id"] for step in (raw_steps or [])
            if isinstance(step, dict) and step.get("trigger_id")}


async def _referenced_trigger_ids(db, *, exclude_chain_id: str | None = None) -> set[str]:
    """Trigger ids still referenced by any chain (optionally excluding one)."""
    query = sa.select(FlowChain.id, FlowChain.steps)
    if exclude_chain_id is not None:
        query = query.where(FlowChain.id != exclude_chain_id)
    used: set[str] = set()
    for _cid, raw_steps in (await db.execute(query)).all():
        used.update(_step_trigger_ids(raw_steps))
    return used


async def _delete_orphan_triggers(db, trigger_ids: set[str], *,
                                  exclude_chain_id: str | None = None,
                                  reason_chain_id: str = "") -> int:
    """Deletes triggers from `trigger_ids` that no other chain references."""
    if not trigger_ids:
        return 0
    still_used = await _referenced_trigger_ids(db, exclude_chain_id=exclude_chain_id)
    deleted = 0
    for trigger_id in sorted(trigger_ids - still_used):
        trigger = await db.get(Trigger, trigger_id)
        if trigger is None:
            continue
        await db.delete(trigger)
        await run_settings.forget_trigger(db, trigger_id)
        _log(db, "trigger.deleted", "trigger", trigger_id,
             {"chain": reason_chain_id} if reason_chain_id else {})
        deleted += 1
    return deleted


@router.patch("/flow-chains/{chain_id}")
async def update_chain(chain_id: str, body: FlowChainPatchIn):
    """The name, the switch, or the steps — whatever the canvas sent (a rename sends the name)."""
    async with session_scope() as db:
        chain = await db.get(FlowChain, chain_id)
        if chain is None:
            raise HTTPException(404, "chain does not exist")
        if body.tag_ids is not None:
            await tag_svc.require_tags_exist(db, body.tag_ids)   # 404 before any mutation
            await require_tag_ids(db, body.tag_ids)
        if body.name:
            chain.name = body.name.strip()[:160] or chain.name
        if body.description is not None:
            chain.description = body.description
        if body.enabled is not None:
            chain.enabled = body.enabled
        if body.steps is not None:
            if not body.steps:
                raise HTTPException(400, "a chain needs at least one flow")
            old_trigger_ids = _step_trigger_ids(chain.steps)
            new_steps, secrets = await _write_steps(db, chain, _clean_steps(body.steps),
                                                    await _flow_names(db))
            removed_trigger_ids = old_trigger_ids - _step_trigger_ids(new_steps)
            if removed_trigger_ids:
                await _delete_orphan_triggers(db, removed_trigger_ids,
                                              exclude_chain_id=chain_id,
                                              reason_chain_id=chain_id)
        else:
            secrets = {}
        if body.one_copy is not None:
            await run_settings.write(db, "plan", chain.id, {"one_copy": body.one_copy})
        if body.tag_ids is not None:
            await tag_svc.set_entity_tags(db, "plan", chain.id, body.tag_ids)
        _log(db, "chain.updated", "chain", chain_id)
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "plan", chain.id, body.tag_ids)
        return _with_secrets(await _chain_out(db, chain), secrets)


@router.delete("/flow-chains/{chain_id}")
async def delete_chain(chain_id: str):
    """Deletes the plan and its unshared triggers; keeps the history of what it ran.

    Triggers still referenced by another plan stay untouched so deleting one plan
    never breaks another. A plan run that already executed the line keeps its row
    (the steps are a snapshot); only the link to the plan is cut — spelled out here
    instead of left to the foreign key's `ON DELETE SET NULL`, because SQLite
    enforces that only with `PRAGMA foreign_keys=ON` and this must hold on every
    connection.
    """
    async with session_scope() as db:
        chain = await db.get(FlowChain, chain_id)
        if chain is None:
            raise HTTPException(404, "chain does not exist")
        trigger_ids = _step_trigger_ids(chain.steps)
        await db.execute(sa.update(PlanRun).where(PlanRun.chain_id == chain_id)
                         .values(chain_id=None))
        await tag_svc.delete_entity_tags(db, "plan", chain.id)
        await purge_entity_tags(db, "plan", chain_id)
        await db.delete(chain)
        await db.flush()
        deleted_triggers = await _delete_orphan_triggers(
            db, trigger_ids, exclude_chain_id=chain_id, reason_chain_id=chain_id)
        _log(db, "chain.deleted", "chain", chain_id,
             {"deleted_triggers": deleted_triggers})
    return {"ok": True, "deleted_triggers": deleted_triggers}


# --------------------------------------------------------------------------- #
#  Writing the steps: every arrow ends in a trigger
# --------------------------------------------------------------------------- #
async def _write_steps(db, chain: FlowChain, steps: list[ChainStepIn],
                       names: dict[str, str]) -> tuple[list[dict], dict[str, str]]:
    """Resolve every step into a trigger and store the references on the chain.

    A step that names a trigger keeps it (it has to start the flow of its step) and
    takes what the arrow says onto it; a step that brings its own kind starts on a new
    trigger — a cron, a webhook, or nothing to wait for; an arrow that carries no kind
    of its own is a `flow_run` trigger watching the flow before it, waiting for the
    outcome the arrow says.
    """
    resolved: list[ChainStepIn] = []
    source_id: str | None = None
    # The plaintext of every webhook secret this save generated: it is shown once, in
    # the answer, and never stored — like a trigger made in the Triggers modal.
    secrets: dict[str, str] = {}
    for position, step in enumerate(steps):
        if await db.get(Flow, step.flow_id) is None:
            raise HTTPException(404, f"the flow “{names.get(step.flow_id, step.flow_id)}” "
                                     f"does not exist")
        secret = ""
        if step.trigger_id:
            trigger_id, secret = await _kept_trigger(db, step, source_id, names)
        elif position == 0:
            trigger_id, secret = await _made_trigger(db, chain, step, names, position)
        else:
            trigger_id, secret = await _made_trigger(db, chain, step, names, position,
                                                     source_flow_id=source_id)
        if step.settings is not None:
            trigger_id, made = await _with_block(db, chain, trigger_id, step.settings.model_dump())
            secret = made or secret
        resolved.append(step.model_copy(update={"trigger_id": trigger_id}))
        if secret:
            secrets[trigger_id] = secret
        source_id = step.flow_id
    chain.steps = _steps_of(resolved)
    return chain.steps, secrets


async def _kept_trigger(db, step: ChainStepIn, source_flow_id: str | None,
                        names: dict[str, str]) -> tuple[str, str]:
    """The trigger the step names — it has to exist and start the flow of its step.

    The arrow of the canvas *is* that trigger, so what the step says about it lands on
    it: another kind (a cron where "after the previous flow" was), a new schedule,
    another outcome, a line redrawn around a different flow before it. The Triggers
    modal of the flow and the drawing then say the same thing instead of the modal
    quietly disagreeing with the arrow. Its own switch, inputs and worktree stay the
    trigger's — the chain only says what *starts* it.

    A step that describes nothing (`kind` unset — a plain reference, as a backup or an
    older canvas sends) leaves the trigger exactly as it is.
    """
    trigger = await db.get(Trigger, step.trigger_id)
    if trigger is None:
        raise HTTPException(404, "a trigger of the chain does not exist")
    if trigger.flow_id != step.flow_id:
        raise HTTPException(
            409, f"the trigger “{trigger.name or trigger.id[:8]}” starts a different flow — "
                 f"the step and the trigger disagree")
    if step.kind is None:
        return trigger.id, ""

    was = _suggested_name(names, step.flow_id, trigger.kind, trigger.source_flow_id)
    kind = step.kind                      # checked against `_KINDS` in `_clean_steps`
    outcome = (step.source_outcome or "any") if kind == "flow_run" else "any"
    # A `flow_run` watches the flow before it — checked the way the Triggers modal
    # checks it (never itself, a known outcome, no loop closed with the arrows already
    # drawn elsewhere). A cron and a webhook watch nothing.
    watched = (_check_source(step.flow_id, source_flow_id, outcome)
               if kind == "flow_run" and source_flow_id else None)
    await _check_no_cycle(db, step.flow_id, watched, ignore_trigger_id=trigger.id)
    was_hook = trigger.kind == "webhook"
    trigger.kind = kind
    trigger.schedule = step.schedule if kind == "cron" else ""
    if kind == "cron":
        # None = the canvas said nothing about the zone (an older client) — keep it.
        if step.timezone is not None:
            trigger.timezone = step.timezone
    else:
        trigger.timezone = ""
    trigger.source_outcome = outcome
    trigger.source_flow_id = watched
    # A secret lives only as long as its hook: leaving "webhook" revokes it, and a
    # trigger that becomes a webhook (again) always gets a new one.
    secret = ""
    if kind != "webhook":
        trigger.secret_hash, trigger.secret_hint = "", ""
    elif not was_hook or not trigger.secret_hash:
        secret, trigger.secret_hash, trigger.secret_hint = new_secret()
    # A name the chain wrote for itself follows the arrow; a name of its own stays.
    if trigger.name == was:
        trigger.name = _suggested_name(names, step.flow_id, kind, trigger.source_flow_id)
    await db.flush()   # visible to cycle checks of subsequent steps when reordering a line
    return trigger.id, secret


async def _made_trigger(db, chain: FlowChain, step: ChainStepIn, names: dict[str, str],
                        position: int, source_flow_id: str | None = None) -> tuple[str, str]:
    """A trigger the chain creates for its step.

    A step starts on the kind it names: a cron, a webhook, or nothing at all — a flow
    you run by hand. An arrow that names no kind is a `flow_run` trigger: the flow
    after it runs when a run of the flow before it finishes with the outcome the arrow
    carries.

    Making one is idempotent: an arrow already described by an existing trigger
    (the same flow, kind, watched flow, outcome and schedule) reuses that trigger
    instead of piling up a twin. Laying out the same line twice used to make two
    triggers per arrow, and a finished run of flow1 then started two runs of flow2 —
    one per trigger. Sharing is safe: orphan cleanup keeps a trigger any chain still
    names, and `held_triggers` already lets one trigger serve switched-on plans.
    """
    # What the step says; an arrow that says nothing is a `flow_run`.
    kind = step.kind if step.kind in ("cron", "webhook") else "flow_run"
    # A `flow_run` arrow watches the flow before it — checked the way a trigger from
    # the Triggers modal is (never itself, a known outcome); a cron or a webhook watches
    # nothing, whatever the line before it.
    watched = (_check_source(step.flow_id, source_flow_id, step.source_outcome or "any")
               if kind == "flow_run" and source_flow_id else None)
    await _check_no_cycle(db, step.flow_id, watched)
    outcome = (step.source_outcome or "any") if kind == "flow_run" else "any"
    schedule = step.schedule if kind == "cron" else ""
    zone = step.timezone or "" if kind == "cron" else ""
    wanted = step.settings.model_dump() if step.settings is not None else None
    if existing := await _find_trigger(db, step.flow_id, kind, watched, outcome,
                                       schedule, zone, chain_id=chain.id, block=wanted):
        # The arrow is already written — take what the step says explicitly onto it
        # (a name, a switch, inputs, a worktree), and nothing else: a webhook keeps
        # its secret, a switch nobody mentioned stays as it was.
        if step.name:
            existing.name = step.name.strip()[:120]
        if step.enabled is not None:
            existing.enabled = step.enabled
        if step.isolate is not None:
            existing.isolate = bool(step.isolate)
        if step.inputs:
            existing.inputs = dict(step.inputs)
        await db.flush()
        _log(db, "trigger.reused", "trigger", existing.id,
             {"kind": kind, "flow": step.flow_id, "chain": chain.id, "position": position})
        return existing.id, ""
    secret_hash, secret_hint = "", ""
    secret = ""
    if kind == "webhook":
        secret, secret_hash, secret_hint = new_secret()
    name = step.name or _suggested_name(names, step.flow_id, kind, watched)
    trigger = Trigger(
        id=new_id(), flow_id=step.flow_id, kind=kind, name=name,
        schedule=schedule, timezone=zone, source_flow_id=watched,
        source_outcome=outcome,
        secret_hash=secret_hash, secret_hint=secret_hint,
        enabled=True if step.enabled is None else step.enabled,
        inputs=step.inputs or {}, isolate=bool(step.isolate))
    db.add(trigger)
    await db.flush()
    _log(db, "trigger.created", "trigger", trigger.id,
         {"kind": kind, "flow": step.flow_id, "chain": chain.id, "position": position})
    return trigger.id, secret


async def _with_block(db, chain: FlowChain, trigger_id: str, block: dict) -> tuple[str, str]:
    """Puts what is set on a block onto its trigger; answers (trigger, new webhook secret).

    Another plan may use the same trigger. When the two want different things, this one gets a
    trigger of its own — and goes back to sharing once they want the same again, so that the
    flow is not started twice with the same settings.
    """
    trigger = await db.get(Trigger, trigger_id)
    wanted = run_settings.clean_block(block)
    shared = trigger_id in await _referenced_trigger_ids(db, exclude_chain_id=chain.id)
    if await run_settings.block_of(db, trigger) == wanted:
        return trigger_id, ""
    twin = None
    if trigger.kind != "webhook":              # a webhook has an address of its own
        twin = await _find_trigger(
            db, trigger.flow_id, trigger.kind, trigger.source_flow_id, trigger.source_outcome,
            trigger.schedule, trigger.timezone, chain_id=chain.id, block=wanted, equal=True)
    if twin is not None and twin.id != trigger_id and twin.enabled == trigger.enabled:
        return twin.id, ""
    secret = ""
    if shared:
        own = Trigger(id=new_id(), **{name: getattr(trigger, name) for name in (
            "flow_id", "kind", "name", "schedule", "timezone", "source_flow_id",
            "source_outcome", "enabled")})
        if own.kind == "webhook":
            secret, own.secret_hash, own.secret_hint = new_secret()
        db.add(own)
        await db.flush()
        _log(db, "trigger.created", "trigger", own.id,
             {"kind": own.kind, "flow": own.flow_id, "chain": chain.id, "from": trigger_id})
        trigger = own
    await run_settings.set_block(db, trigger, wanted)
    return trigger.id, secret


async def _find_trigger(db, flow_id: str, kind: str, watched: str | None,
                        outcome: str, schedule: str, timezone: str = "", *,
                        chain_id: str | None = None, block: dict | None = None,
                        equal: bool = False) -> Trigger | None:
    """The trigger already saying exactly what this arrow says, if there is one.

    Identity is what makes a trigger fire: the flow it starts, its kind, the flow it
    watches, the outcome it waits for and (for a cron) its schedule and zone. Two
    triggers with the same identity are twins — firing both starts the flow twice for one
    event — so a new arrow takes the one that is there. Configuration (name, switch,
    inputs, worktree) is not identity and is left to the step that names it.

    Only what the blocks of two plans set can keep them apart: a trigger another plan uses is
    taken when it has the same settings (`block`; None = this step sets nothing). With `equal`
    only such a one is, used by another plan or not.
    """
    watched_cond = (Trigger.source_flow_id.is_(None) if watched is None
                    else Trigger.source_flow_id == watched)
    rows = (await db.execute(sa.select(Trigger).where(
        Trigger.flow_id == flow_id, Trigger.kind == kind,
        watched_cond, Trigger.source_outcome == outcome,
        Trigger.schedule == schedule, Trigger.timezone == timezone)
        .order_by(Trigger.created_at))).scalars().all()
    if not rows:
        return None
    wanted = run_settings.clean_block(block)
    elsewhere = await _referenced_trigger_ids(db, exclude_chain_id=chain_id)
    for row in rows:
        if await run_settings.block_of(db, row) == wanted and (not equal or row.id in elsewhere):
            return row
    return None if equal else next((row for row in rows if row.id not in elsewhere), None)


def _suggested_name(names: dict[str, str], flow_id: str, kind: str,
                    source_flow_id: str | None) -> str:
    """A name for a trigger the chain created, so the list never shows a bare id."""
    if kind == "flow_run":
        source = names.get(source_flow_id or "", "a flow")
        return f"after {source}"
    if kind == "cron":
        return f"{names.get(flow_id, 'flow')} — cron"
    if kind == "webhook":
        return f"{names.get(flow_id, 'flow')} — webhook"
    return names.get(flow_id, "flow")


# --------------------------------------------------------------------------- #
#  The whole schedule for the Planned view
# --------------------------------------------------------------------------- #
@router.get("/planned-runs")
async def list_planned_runs(project_id: str | None = None,
                            tag_ids: list[str] | None = Query(default=None),
                            archived: bool | None = None):
    """Everything **Planned** draws, in one read: every trigger (the list), the chains
    (the lines drawn over them) and the flows that take part in either (the graph).

    Kept here rather than in `planned.py` because the two are drawn together — the
    nodes are the flows of the chains plus every flow a trigger touches, the edges the
    arrows of the chains (each labelled with the trigger that starts the target) and
    the `flow_run` triggers no chain names.

    `project_id` narrows the whole payload to one project (the project context in
    the browser); without it the view gets the cross-project index.
    `tag_ids` (repeatable) narrows the plans to those carrying ANY of the tags
    (OR; unknown id -> 404), like the other list endpoints.
    """
    if not isinstance(tag_ids, list):
        tag_ids = None
    async with session_scope() as db:
        flows = {flow.id: flow
                 for flow in (await db.execute(sa.select(Flow))).scalars().all()}
        triggers = list((await db.execute(sa.select(Trigger))).scalars().all())
        runs = list((await db.execute(sa.select(FlowRun))).scalars().all())
        chain_stmt = sa.select(FlowChain).order_by(FlowChain.created_at)
        if tag_ids is not None:
            chain_stmt = await filter_by_tags(db, chain_stmt, "plan", tag_ids)
        chain_stmt = only_archived(chain_stmt, "plan", archived)
        chains = list((await db.execute(chain_stmt)).scalars().all())
        plan_runs = list((await db.execute(
            sa.select(PlanRun).order_by(PlanRun.created_at.desc()).limit(40))).scalars().all())
        if project_id:
            chain_ids = {c.id for c in chains if c.project_id == project_id}
            chains = [c for c in chains if c.id in chain_ids]
            plan_runs = [p for p in plan_runs if p.chain_id in chain_ids]
            # The project's flows, plus the global ones its plans are drawn with.
            drawn = {step.get("flow_id") for chain in chains
                     for step in chain.steps or [] if isinstance(step, dict)}
            flows = {fid: flow for fid, flow in flows.items()
                     if flow.project_id == project_id
                     or (flow.project_id is None and fid in drawn)}
            triggers = [t for t in triggers if t.flow_id in flows]
            runs = [r for r in runs if r.flow_id in flows
                    and (flows[r.flow_id].project_id or r.project_id == project_id)]
        return await _planned_payload(db, flows, triggers, runs, chains, list(plan_runs))


# --------------------------------------------------------------------------- #
#  Plan runs: the drawing, executed top to bottom as one unit
# --------------------------------------------------------------------------- #
async def _plan_out(db, plan: PlanRun) -> dict:
    """A plan run with its steps resolved — what the Planned view draws.

    The step rows are a snapshot: a flow deleted after the plan started keeps its place
    (`missing`), exactly like a step of a chain whose flow is gone.
    """
    steps = (await db.execute(
        sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan.id)
        .order_by(PlanStepRun.position))).scalars().all()
    known = {flow_id for (flow_id,) in (await db.execute(sa.select(Flow.id))).all()}
    ctx = plan.context or {}
    return {
        **_rows(plan, ("id", "chain_id", "chain_name", "status", "error", "inputs",
                       "position", "total", "isolated", "started_at", "finished_at",
                       "created_at", "updated_at")),
        "steps": [{
            **_rows(step, ("position", "flow_id", "flow_name", "status", "condition",
                           "flow_run_id", "error", "started_at", "finished_at")),
            "missing": step.flow_id not in known,
            "trigger_id": step.trigger_id,
        } for step in steps],
        "vars": ctx.get("vars") or {},        # [[KEY]] values typed in its Run window
        "worktree": {key: ctx.get(key) for key in ("worktree_path", "worktree_branch",
                                                   "base_root", "worktree_error")
                     if ctx.get(key)},
    }


async def _plan_flows(db, chain: FlowChain) -> list[tuple[Flow, dict]]:
    """The flows of the chain's steps, in order, each with what its block sets."""
    out = []
    for step in chain.steps or []:
        flow = await db.get(Flow, str((step or {}).get("flow_id") or ""))
        if flow is not None:
            out.append((flow, await run_settings.block_of(
                db, await db.get(Trigger, step.get("trigger_id") or ""))))
    return out


async def _plan_refusal(db, chain: FlowChain, inputs: dict, typed: dict, one_copy: bool) -> str:
    """Why this plan must not start: [[KEY]] values some of its steps miss, or a merge with no
    branch to merge into."""
    missing = []
    for index, (flow, block) in enumerate(await _plan_flows(db, chain)):
        problem = run_settings.merge_problem(run_settings.copy_for(flow, block["safe_copy"]))
        if problem and not one_copy:
            return f"«{flow.name}»: {problem}"
        found = await run_check.steps(db, flow, {**block["inputs"], **inputs}, typed,
                                      unknown={"upstream"} if index else set(),
                                      preset=block["vars"])
        if text := run_check.describe_missing(found):
            missing.append(f"«{flow.name}»: {text}")
    return f"Missing [[KEY]] values — {'; '.join(dict.fromkeys(missing))}" if missing else ""


@router.post("/flow-chains/block-form")
async def block_form(body: BlockFormIn):
    """What the panel of a block shows: the form of a Run window for its flow, and what would
    be told about it when the block says nothing (`inherited`; outside the plan `alone`)."""
    async with session_scope() as db:
        flow = await db.get(Flow, body.flow_id)
        if flow is None:
            raise HTTPException(404, "flow does not exist")
        levels = [notify_rules.notifications.general_rule(),
                  await notify_rules.rule_of(db, "project", flow.project_id),
                  await notify_rules.rule_of(db, "flow", flow.id)]
        plan_rule = await notify_rules.rule_of(db, "plan", body.chain_id)
        return {**await run_check.form(db, [(flow, {})], body.inputs,
                                       run_check.clean_vars(body.vars), first=body.first),
                "notify": {"inherited": notify_rules.in_plan(levels, [plan_rule]),
                           "alone": notify_rules.merge(*levels), "channels": channels_out()}}


@router.post("/flow-chains/{chain_id}/run-form")
async def chain_run_form(chain_id: str, body: RunFormIn | None = None):
    """What the plan's Run window asks for (see the flow's run-form)."""
    body = body or RunFormIn()
    async with session_scope() as db:
        chain = await db.get(FlowChain, chain_id)
        if chain is None:
            raise HTTPException(404, "chain does not exist")
        return await run_check.form(db, await _plan_flows(db, chain), body.inputs,
                                    run_check.clean_vars(body.vars))


@router.post("/flow-chains/{chain_id}/run")
async def run_chain(chain_id: str, body: PlanRunIn | None = None):
    """Run the chain now: flow → flow → …, one after another, as a single unit.

    This is the *manual* half of Planned (the triggers are the scheduled half). The
    chain is snapshotted into step rows and an executor walks them — see
    `flows/plans.py` for the rules. A chain already in flight is not started twice:
    two runs of the same line would fight over the same worktree and the same files.
    """
    payload = body or PlanRunIn()
    async with session_scope() as db:
        chain = await db.get(FlowChain, chain_id)
        if chain is None:
            raise HTTPException(404, "chain does not exist")
        if not chain.steps:
            raise HTTPException(400, "this chain has no flows to run")
        active = (await db.execute(sa.select(PlanRun).where(
            PlanRun.chain_id == chain_id,
            PlanRun.status.in_(("pending", "running"))))).scalars().first()
        if active is not None:
            raise HTTPException(
                409, f"this chain is already running ({active.id[:8]}) — wait for it or "
                     f"cancel it in Planned")
        try:
            files = await run_files.for_plan(
                db, payload.files.model_dump() if payload.files else None, chain.steps)
        except run_files.RunFilesError as exc:
            raise HTTPException(400, str(exc)) from None
        typed = run_check.clean_vars(payload.vars)
        one_copy = payload.isolate if payload.isolate is not None \
            else await shares_copy(db, chain.id)
        if problem := await _plan_refusal(db, chain, payload.inputs, typed, one_copy):
            raise HTTPException(400, problem)
        plan = await plans.create_plan_run(db, chain, inputs=payload.inputs,
                                           isolate=one_copy, source="ui", files=files,
                                           typed=typed)
        if payload.notify:
            await notify_rules.set_rule(db, "plan_run", plan.id, payload.notify.said())
        _log(db, "plan.started", "plan_run", plan.id,
             {"chain": chain.id, "steps": plan.total, "isolated": plan.isolated})
        plan_id, total, name = plan.id, plan.total, chain.name
    plans.supervisor.launch(plan_id)
    with contextlib.suppress(Exception):
        await bus.publish("global", {"kind": "plan.started", "plan_run_id": plan_id,
                                     "chain_id": chain_id})
    return {"ok": True, "plan_run_id": plan_id, "chain": name, "steps": total}


@router.get("/plan-runs")
async def list_plan_runs(chain_id: str | None = None, limit: int = 40):
    """The plans that ran — newest first, optionally only one chain's."""
    limit = max(1, min(int(limit or 40), 200))
    async with session_scope() as db:
        query = sa.select(PlanRun).order_by(PlanRun.created_at.desc()).limit(limit)
        if chain_id:
            query = query.where(PlanRun.chain_id == chain_id)
        rows = (await db.execute(query)).scalars().all()
        return [await _plan_out(db, row) for row in rows]


@router.get("/plan-runs/{plan_run_id}")
async def get_plan_run(plan_run_id: str):
    async with session_scope() as db:
        plan = await db.get(PlanRun, plan_run_id)
        if plan is None:
            raise HTTPException(404, "plan run does not exist")
        return await _plan_out(db, plan)


@router.post("/plan-runs/{plan_run_id}/cancel")
async def cancel_plan_run(plan_run_id: str):
    """Stops the line: the flow in flight is cancelled, the rest never starts."""
    try:
        result = await plans.cancel_plan_run(plan_run_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    async with session_scope() as db:
        _log(db, "plan.cancelled", "plan_run", plan_run_id)
    return result


@router.get("/plan-runs/{plan_run_id}/diff")
async def plan_run_diff(plan_run_id: str):
    """The whole plan's diff — one worktree, so one patch for all of its flows."""
    async with session_scope() as db:
        plan = await db.get(PlanRun, plan_run_id)
        if plan is None:
            raise HTTPException(404, "plan run does not exist")
        ctx = plan.context or {}
        path, branch, base = (ctx.get("worktree_path"), ctx.get("worktree_branch"),
                              ctx.get("base_root"))
    if not path or not Path(path).is_dir():
        return {"stat": "", "patch": "", "worktree": None, "branch": branch}
    fork = ctx.get("fork_commit") or "HEAD"      # steps may have committed on the way
    stat = await worktrees.diff_stat(path, fork)
    patch = await worktrees.diff_patch(path, fork)
    return {"stat": stat, "patch": patch, "worktree": path, "branch": branch,
            "repo": base}


async def _set_step_runs_git_status(db, plan_run_id: str, git_status: str) -> None:
    """A plan's steps share the plan's worktree and branch, so the plan's
    merge outcome is their git status too."""
    step_runs = (await db.execute(sa.select(PlanStepRun).where(
        PlanStepRun.plan_run_id == plan_run_id))).scalars().all()
    for step in step_runs:
        if step.flow_run_id:
            run = await db.get(FlowRun, step.flow_run_id)
            if run is not None:
                run.git_status = git_status


@router.post("/plan-runs/{plan_run_id}/merge")
async def merge_plan_run(plan_run_id: str):
    """Merges the plan's branch into the repository — once, for the whole line."""
    async with session_scope() as db:
        plan = await db.get(PlanRun, plan_run_id)
        if plan is None:
            raise HTTPException(404, "plan run does not exist")
        ctx = plan.context or {}
        path, branch, base = (ctx.get("worktree_path"), ctx.get("worktree_branch"),
                              ctx.get("base_root"))
        # Where the plan merges into: the plan's own target, the first step's
        # flow default, and `main` when neither was ever set.
        target = (ctx.get("target_branch") or "").strip()
        project = None
        if not target:
            first = (await db.execute(sa.select(PlanStepRun).where(
                PlanStepRun.plan_run_id == plan.id)
                .order_by(PlanStepRun.position))).scalars().first()
            if first and first.flow_id:
                flow = await db.get(Flow, first.flow_id)
                target = (flow.target_branch or "").strip() if flow else ""
                if flow and getattr(flow, "project_id", None):
                    project = await db.get(Project, flow.project_id)
        if project is None and ctx.get("project_id"):
            project = await db.get(Project, ctx["project_id"])
        target = target or "main"
    if not branch or branch == "(detached)" or not base:
        raise HTTPException(400, "this plan has no worktree to merge")
    async with session_scope() as db:
        step_text, author = await commit_msg.build_worktree_commit(
            db, repo=base, project=project, worktree=path or "",
            flow_name=plan.chain_name or "plan",
            node_label=f"plan run {plan_run_id[:8]}", node_key="plan",
            run_id=plan_run_id)
        resolver_on = (await helper.get_settings(db)).get("merge_resolver") is not False
    merge_text = commit_msg.merge_message(flow_name=plan.chain_name or "plan",
                                         run_id=plan_run_id, branch=branch,
                                         target=target)
    committed = None
    try:
        if path and Path(path).is_dir():
            committed = await worktrees.commit_all(path, step_text, author=author)
        output = await worktrees.merge_branch(base, branch, merge_text,
                                              target_branch=target, switch=True,
                                              keep_conflict=resolver_on,
                                              author=author)
    except worktrees.MergeConflict as exc:
        async with session_scope() as db:
            row = await db.get(PlanRun, plan_run_id)
            if row:
                row.context = {**(row.context or {}), "merge_conflict": {
                    "target": target, "branch": branch, "base_root": base,
                    "worktree_path": path, "files": exc.files}}
            await _set_step_runs_git_status(db, plan_run_id, "merge-conflict")
        return {"ok": False, "conflict": True, "files": exc.files,
                "target": target, "branch": branch, "repo": base,
                "message": str(exc)}
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        await _set_step_runs_git_status(db, plan_run_id, "merged")
        _log(db, "plan.merged", "plan_run", plan_run_id,
             {"branch": branch, "commit": committed})
    return {"ok": True, "branch": branch, "repo": base, "commit": committed,
            "target": target, "output": output[:2000]}


async def _plan_conflict(db, plan_run_id: str) -> dict:
    plan = await db.get(PlanRun, plan_run_id)
    if plan is None:
        raise HTTPException(404, "plan run does not exist")
    conflict = (plan.context or {}).get("merge_conflict")
    if not conflict or not conflict.get("base_root"):
        raise HTTPException(404, "this plan has no open merge conflict")
    return conflict


@router.get("/plan-runs/{plan_run_id}/merge-conflict")
async def get_plan_merge_conflict(plan_run_id: str):
    async with session_scope() as db:
        conflict = await _plan_conflict(db, plan_run_id)
    return {**conflict,
            **await merge_conflict.conflict_state(conflict["base_root"])}


@router.get("/plan-runs/{plan_run_id}/merge-conflict/diff")
async def get_plan_merge_conflict_file_diff(plan_run_id: str, path: str):
    """Read-only base / ours / theirs / working versions for any file in this merge."""
    async with session_scope() as db:
        conflict = await _plan_conflict(db, plan_run_id)
    try:
        return await merge_conflict.file_diff_versions(conflict["base_root"], path)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/plan-runs/{plan_run_id}/merge-conflict/file")
async def resolve_plan_merge_conflict_file(plan_run_id: str, body: MergeResolveFileIn):
    async with session_scope() as db:
        conflict = await _plan_conflict(db, plan_run_id)
    try:
        remaining = await merge_conflict.write_resolved(
            conflict["base_root"], body.path, body.content)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"remaining": remaining}


@router.post("/plan-runs/{plan_run_id}/merge-conflict/side")
async def resolve_plan_merge_conflict_side(plan_run_id: str, body: MergeSideIn):
    """Take one whole side of a file (binary files, modify/delete conflicts)."""
    async with session_scope() as db:
        conflict = await _plan_conflict(db, plan_run_id)
    try:
        remaining = await merge_conflict.resolve_side(
            conflict["base_root"], body.path, body.side)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"remaining": remaining}


@router.post("/plan-runs/{plan_run_id}/merge-conflict/complete")
async def complete_plan_merge_conflict(plan_run_id: str, body: MergeCompleteIn | None = None):
    async with session_scope() as db:
        conflict = await _plan_conflict(db, plan_run_id)
    try:
        message = (body.message.strip() if body else "") or (
            commit_msg.merge_message(branch=conflict.get("branch", ""),
                                     target=conflict.get("target", "")))
        output = await merge_conflict.complete_merge(conflict["base_root"], message)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        row = await db.get(PlanRun, plan_run_id)
        if row:
            row.context = {**(row.context or {}), "merged": True,
                           "merged_into": conflict.get("target"),
                           "merge_conflict": None}
        await _set_step_runs_git_status(db, plan_run_id, "merged")
    return {"ok": True, "output": output[:2000]}


@router.post("/plan-runs/{plan_run_id}/merge-conflict/abort")
async def abort_plan_merge_conflict(plan_run_id: str):
    async with session_scope() as db:
        conflict = await _plan_conflict(db, plan_run_id)
    await merge_conflict.abort_merge(conflict["base_root"])
    async with session_scope() as db:
        row = await db.get(PlanRun, plan_run_id)
        if row:
            row.context = {**(row.context or {}), "merge_conflict": None}
        await _set_step_runs_git_status(db, plan_run_id, "ready-to-merge")
    return {"ok": True}


@router.post("/plan-runs/{plan_run_id}/merge-conflict/{what}/stream")
async def help_with_plan_merge_conflict(plan_run_id: str, what: MergeHelp, body: MergeHelpIn):
    """The Helper on one conflicted file, as it answers (services/merge_help.py)."""
    async def found(db):
        conflict = await _plan_conflict(db, plan_run_id)
        return conflict, {"plan": await db.get(PlanRun, plan_run_id)}
    return merge_help_stream(session_scope, what, body, found)
