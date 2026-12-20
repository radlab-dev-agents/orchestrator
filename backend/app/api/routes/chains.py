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

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import Flow, FlowChain, FlowRun, Trigger, new_id
from ...services.triggers import OUTCOMES, CronError, new_secret, parse_cron
from .common import _log
from .planned import _chain_row, _chain_steps, _planned_payload
from .schemas import ChainStepIn, FlowChainIn, FlowChainPatchIn
from .triggers import _check_source

router = APIRouter()

_PORTS = ("top", "right", "bottom", "left")
_KINDS = ("cron", "webhook", "flow_run")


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
        if step.kind == "cron":
            try:
                parse_cron(step.schedule)
            except CronError as exc:
                raise HTTPException(400, f"bad cron expression: {exc}") from exc
        cleaned.append(step.model_copy(update={
            "flow_id": flow_id,
            "trigger_id": (step.trigger_id or "").strip() or None,
            "name": step.name.strip()[:120],
            "schedule": step.schedule.strip() if step.kind == "cron" else "",
            "source_outcome": outcome,
        }))
    return cleaned


def _steps_of(steps: list[ChainStepIn]) -> list[dict]:
    """`[{flow_id, trigger_id, from_port, to_port}]` — the references a chain stores and
    nothing more: the flow of the step, the trigger that starts it and the canvas sides
    its two arrows pass through (geometry only, exactly like a flow edge)."""
    return [{"flow_id": step.flow_id, "trigger_id": step.trigger_id,
             "from_port": step.from_port, "to_port": step.to_port} for step in steps]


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
    return _chain_row(chain, await _chain_steps(db, chain.steps or []))


async def _chains_out(db) -> list[dict]:
    rows = (await db.execute(sa.select(FlowChain).order_by(FlowChain.created_at))).scalars().all()
    out: list[dict] = []
    for row in rows:
        out.append(_chain_row(row, await _chain_steps(db, row.steps or [])))
    return out


# --------------------------------------------------------------------------- #
#  The endpoints
# --------------------------------------------------------------------------- #
@router.get("/flow-chains")
async def list_chains():
    async with session_scope() as db:
        return await _chains_out(db)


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
        chain = FlowChain(id=new_id(), name=body.name.strip()[:160] or "Chain",
                          enabled=body.enabled)
        db.add(chain)
        await db.flush()
        await _write_steps(db, chain, steps, await _flow_names(db))
        _log(db, "chain.created", "chain", chain.id,
             {"name": chain.name, "steps": len(steps)})
        await db.flush()
        return await _chain_out(db, chain)


@router.patch("/flow-chains/{chain_id}")
async def update_chain(chain_id: str, body: FlowChainPatchIn):
    """The name, the switch, or the steps — whatever the canvas sent (a rename sends the name)."""
    async with session_scope() as db:
        chain = await db.get(FlowChain, chain_id)
        if chain is None:
            raise HTTPException(404, "chain does not exist")
        if body.name:
            chain.name = body.name.strip()[:160] or chain.name
        if body.enabled is not None:
            chain.enabled = body.enabled
        if body.steps is not None:
            if not body.steps:
                raise HTTPException(400, "a chain needs at least one flow")
            await _write_steps(db, chain, _clean_steps(body.steps), await _flow_names(db))
        _log(db, "chain.updated", "chain", chain_id)
        await db.flush()
        return await _chain_out(db, chain)


@router.delete("/flow-chains/{chain_id}")
async def delete_chain(chain_id: str):
    """The drawing goes; the triggers it started stay — they are the schedule now."""
    async with session_scope() as db:
        chain = await db.get(FlowChain, chain_id)
        if chain is None:
            raise HTTPException(404, "chain does not exist")
        await db.delete(chain)
        _log(db, "chain.deleted", "chain", chain_id)
    return {"ok": True}


# --------------------------------------------------------------------------- #
#  Writing the steps: every arrow ends in a trigger
# --------------------------------------------------------------------------- #
async def _write_steps(db, chain: FlowChain, steps: list[ChainStepIn],
                       names: dict[str, str]) -> list[dict]:
    """Resolve every step into a trigger and store the references on the chain.

    A step that names a trigger keeps it (it has to start the flow of its step) and
    takes what the arrow says onto it; a step that brings its own kind starts on a new
    trigger — a cron, a webhook, or nothing to wait for; an arrow that carries no kind
    of its own is a `flow_run` trigger watching the flow before it, waiting for the
    outcome the arrow says.
    """
    resolved: list[ChainStepIn] = []
    source_id: str | None = None
    for position, step in enumerate(steps):
        if await db.get(Flow, step.flow_id) is None:
            raise HTTPException(404, f"the flow “{names.get(step.flow_id, step.flow_id)}” "
                                     f"does not exist")
        if step.trigger_id:
            trigger_id = await _kept_trigger(db, step, source_id, names)
        elif position == 0:
            trigger_id = await _made_trigger(db, chain, step, names, position)
        else:
            trigger_id = await _made_trigger(db, chain, step, names, position,
                                             source_flow_id=source_id)
        resolved.append(step.model_copy(update={"trigger_id": trigger_id}))
        source_id = step.flow_id
    chain.steps = _steps_of(resolved)
    return chain.steps


async def _kept_trigger(db, step: ChainStepIn, source_flow_id: str | None,
                        names: dict[str, str]) -> str:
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
        return trigger.id

    was = _suggested_name(names, step.flow_id, trigger.kind, trigger.source_flow_id)
    kind = step.kind                      # checked against `_KINDS` in `_clean_steps`
    outcome = (step.source_outcome or "any") if kind == "flow_run" else "any"
    trigger.kind = kind
    trigger.schedule = step.schedule if kind == "cron" else ""
    trigger.source_outcome = outcome
    # A `flow_run` watches the flow before it — checked the way the Triggers modal
    # checks it (never itself, a known outcome). A cron and a webhook watch nothing.
    trigger.source_flow_id = (_check_source(step.flow_id, source_flow_id, outcome)
                              if kind == "flow_run" and source_flow_id else None)
    if kind == "webhook" and not trigger.secret_hash:
        _secret, trigger.secret_hash, trigger.secret_hint = new_secret()
    # A name the chain wrote for itself follows the arrow; a name of its own stays.
    if trigger.name == was:
        trigger.name = _suggested_name(names, step.flow_id, kind, trigger.source_flow_id)
    return trigger.id


async def _made_trigger(db, chain: FlowChain, step: ChainStepIn, names: dict[str, str],
                        position: int, source_flow_id: str | None = None) -> str:
    """A trigger the chain creates for its step.

    A step starts on the kind it names: a cron, a webhook, or nothing at all — a flow
    you run by hand. An arrow that names no kind is a `flow_run` trigger: the flow
    after it runs when a run of the flow before it finishes with the outcome the arrow
    carries.
    """
    # What the step says; an arrow that says nothing is a `flow_run`.
    kind = step.kind if step.kind in ("cron", "webhook") else "flow_run"
    # A `flow_run` arrow watches the flow before it — checked the way a trigger from
    # the Triggers modal is (never itself, a known outcome); a cron or a webhook watches
    # nothing, whatever the line before it.
    watched = (_check_source(step.flow_id, source_flow_id, step.source_outcome or "any")
               if kind == "flow_run" and source_flow_id else None)
    secret_hash, secret_hint = "", ""
    if kind == "webhook":
        _secret, secret_hash, secret_hint = new_secret()
    name = step.name or _suggested_name(names, step.flow_id, kind, watched)
    trigger = Trigger(
        id=new_id(), flow_id=step.flow_id, kind=kind, name=name,
        schedule=step.schedule if kind == "cron" else "",
        source_flow_id=watched,
        source_outcome=(step.source_outcome or "any") if kind == "flow_run" else "any",
        secret_hash=secret_hash, secret_hint=secret_hint,
        enabled=True if step.enabled is None else step.enabled,
        inputs=step.inputs or {}, isolate=bool(step.isolate))
    db.add(trigger)
    await db.flush()
    _log(db, "trigger.created", "trigger", trigger.id,
         {"kind": kind, "flow": step.flow_id, "chain": chain.id, "position": position})
    return trigger.id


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
async def list_planned_runs():
    """Everything **Planned** draws, in one read: every trigger (the list), the chains
    (the lines drawn over them) and the flows that take part in either (the graph).

    Kept here rather than in `planned.py` because the two are drawn together — the
    nodes are the flows of the chains plus every flow a trigger touches, the edges the
    arrows of the chains (each labelled with the trigger that starts the target) and
    the `flow_run` triggers no chain names.
    """
    async with session_scope() as db:
        flows = {flow.id: flow
                 for flow in (await db.execute(sa.select(Flow))).scalars().all()}
        triggers = (await db.execute(sa.select(Trigger))).scalars().all()
        runs = (await db.execute(sa.select(FlowRun))).scalars().all()
        chains = (await db.execute(
            sa.select(FlowChain).order_by(FlowChain.created_at))).scalars().all()
        return await _planned_payload(db, flows, triggers, runs, chains)


__all__ = [
    "create_chain",
    "delete_chain",
    "get_chain",
    "list_chains",
    "list_planned_runs",
    "update_chain",
]