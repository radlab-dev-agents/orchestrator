"""Triggers: cron schedules and webhooks that start a flow run.

Two entry points:
  * `/api/flows/{id}/triggers` … — CRUD, protected by APP_TOKEN like the rest of /api;
  * `POST /hooks/{trigger_id}`   — the outside world (GitHub, cron daemons, Zapier…),
    authenticated with the trigger's own secret (`X-Trigger-Secret` header or
    `?secret=`), NOT with APP_TOKEN — hence the path lives outside /api. Only a
    webhook trigger answers there; `POST /api/triggers/{id}/secret` replaces its secret.
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Request

from ...db import session_scope
from ...models import Flow, FlowChain, Trigger, utcnow
from ...services import run_settings
from ...services import triggers as svc
from ...services.triggers import CronError, normalize_zone, parse_cron
from .common import _log, _rows
from .schemas import TriggerIn, TriggerUpdateIn

router = APIRouter()          # CRUD — mounted under /api
hook_router = APIRouter()     # the hook itself — mounted at the root (see __init__)

_KINDS = ("cron", "webhook", "flow_run")
_OUTCOMES = ("any", "succeeded", "failed")


def _out(row: Trigger, names: dict[str, str] | None = None) -> dict:
    item = _rows(row)
    item.pop("secret_hash", None)          # never leave the hash in a response
    item["has_secret"] = bool(row.secret_hash)
    if row.kind == "flow_run":
        # what the UI needs to say «when the run of Plan finishes» instead of an id
        item["source_flow_name"] = (names or {}).get(row.source_flow_id or "", "")
        item["source_outcome"] = row.source_outcome or "any"
    return item


async def _flow_names(db) -> dict[str, str]:
    rows = (await db.execute(sa.select(Flow.id, Flow.name))).all()
    return dict(rows)


def _check_zone(name: str) -> str:
    """An IANA zone name, or "" for the computer's own local time."""
    try:
        return normalize_zone(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _check_source(flow_id: str, source_flow_id: str | None, outcome: str) -> str:
    """A `flow_run` trigger watches another flow — never itself, always a real one.

    Returns the flow it watches.
    """
    if outcome not in _OUTCOMES:
        raise HTTPException(400, f"outcome must be one of {', '.join(_OUTCOMES)}")
    if source_flow_id == flow_id:
        raise HTTPException(400, "a flow cannot be triggered by its own run")
    return source_flow_id


def _check_new_source(flow_id: str, source_flow_id: str | None, outcome: str) -> str:
    """The same, for a trigger being created: it has to name a flow to watch as well."""
    if not source_flow_id:
        raise HTTPException(400, "pick the flow whose finished run starts this one")
    return _check_source(flow_id, source_flow_id, outcome)


async def _check_no_cycle(db, flow_id: str, source_flow_id: str | None,
                          ignore_trigger_id: str | None = None) -> None:
    """Two flows waiting for each other would run forever — refuse the arrow.

    Checked against the triggers already stored (`services.triggers.would_cycle`), so it
    also catches a loop closed through a flow in the middle: A → B exists, now B → C and
    C → A is refused. Both entry points (this modal and the Planned canvas) go through
    the same rule.
    """
    path = await svc.would_cycle(db, flow_id, source_flow_id,
                                 ignore_trigger_id=ignore_trigger_id)
    if path is None:
        return
    names = await _flow_names(db)
    line = " → ".join(names.get(flow, flow[:8]) for flow in path)
    raise HTTPException(
        400, f"that arrow would close a loop ({line} → {names.get(path[0], path[0][:8])}) — "
             f"flows would start each other forever")


@router.get("/flows/{flow_id}/triggers")
async def list_triggers(flow_id: str):
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(Trigger).where(Trigger.flow_id == flow_id)
            .order_by(Trigger.created_at))).scalars().all()
        names = await _flow_names(db) if any(r.kind == "flow_run" for r in rows) else {}
        held = await svc.held_triggers(db) if rows else {}
        # `plan_off`: the switched-off plans that keep a trigger from firing by itself
        return [{**_out(r, names), "plan_off": held.get(r.id, [])} for r in rows]


@router.post("/flows/{flow_id}/triggers")
async def create_trigger(flow_id: str, body: TriggerIn):
    if body.kind not in _KINDS:
        raise HTTPException(400, f"kind must be one of {', '.join(_KINDS)}")
    if body.kind == "cron":
        try:
            parse_cron(body.schedule)
        except CronError as exc:
            raise HTTPException(400, f"bad cron expression: {exc}") from exc
    zone = _check_zone(body.timezone) if body.kind == "cron" else ""
    secret = ""
    secret_hash = ""
    hint = ""
    if body.kind == "webhook":
        secret, secret_hash, hint = svc.new_secret()
    source_flow_id = None
    if body.kind == "flow_run":
        source_flow_id = _check_new_source(flow_id, body.source_flow_id, body.source_outcome)
    async with session_scope() as db:
        if await db.get(Flow, flow_id) is None:
            raise HTTPException(404, "flow does not exist")
        if source_flow_id and await db.get(Flow, source_flow_id) is None:
            raise HTTPException(404, "the flow you want to wait for does not exist")
        await _check_no_cycle(db, flow_id, source_flow_id)
        row = Trigger(flow_id=flow_id, kind=body.kind, name=body.name,
                      schedule=body.schedule if body.kind == "cron" else "",
                      timezone=zone,
                      source_flow_id=source_flow_id,
                      source_outcome=(body.source_outcome if body.kind == "flow_run"
                                      else "any"),
                      secret_hash=secret_hash, secret_hint=hint,
                      enabled=body.enabled, inputs=body.inputs, isolate=body.isolate)
        db.add(row)
        await db.flush()
        if body.safe_copy:
            own = run_settings.clean_copy(body.safe_copy.model_dump())
            row.isolate = own.get("isolate") is True
            await run_settings.write(db, "trigger", row.id, {"safe_copy": own})
        _log(db, "trigger.created", "trigger", row.id,
             {"kind": body.kind, "flow": flow_id})
        await db.flush()
        item = _out(row, await _flow_names(db))
    if secret:
        item["secret"] = secret      # shown ONLY now — we never store it in plain text
        item["hook_path"] = f"/hooks/{item['id']}"
    return item


@router.patch("/triggers/{trigger_id}")
async def update_trigger(trigger_id: str, body: TriggerUpdateIn):
    async with session_scope() as db:
        row = await db.get(Trigger, trigger_id)
        if row is None:
            raise HTTPException(404, "trigger does not exist")
        if body.schedule is not None:
            if row.kind != "cron":
                raise HTTPException(400, "only a cron trigger has a schedule")
            try:
                parse_cron(body.schedule)
            except CronError as exc:
                raise HTTPException(400, f"bad cron expression: {exc}") from exc
            row.schedule = body.schedule
        if body.timezone is not None:
            if row.kind != "cron":
                raise HTTPException(400, "only a cron trigger has a timezone")
            row.timezone = _check_zone(body.timezone)
        if body.name is not None:
            row.name = body.name
        if body.enabled is not None:
            row.enabled = body.enabled
        if body.inputs is not None:
            row.inputs = body.inputs
        if body.isolate is not None:
            row.isolate = body.isolate
            stored = await run_settings.read(db, "trigger", row.id)
            if stored.get("safe_copy"):
                await run_settings.write(db, "trigger", row.id, {
                    **stored, "safe_copy": {**stored["safe_copy"], "isolate": body.isolate}})
        if body.source_flow_id is not None or body.source_outcome is not None:
            if row.kind != "flow_run":
                raise HTTPException(400, "only a flow_run trigger watches another flow")
            source = body.source_flow_id or row.source_flow_id
            outcome = body.source_outcome or row.source_outcome or "any"
            source = _check_new_source(row.flow_id, source, outcome)
            if await db.get(Flow, source) is None:
                raise HTTPException(404, "the flow you want to wait for does not exist")
            await _check_no_cycle(db, row.flow_id, source, ignore_trigger_id=row.id)
            row.source_flow_id = source
            row.source_outcome = outcome
        _log(db, "trigger.updated", "trigger", trigger_id)
        await db.flush()
        return _out(row, await _flow_names(db))


@router.delete("/triggers/{trigger_id}")
async def delete_trigger(trigger_id: str):
    async with session_scope() as db:
        row = await db.get(Trigger, trigger_id)
        if row is None:
            raise HTTPException(404, "trigger does not exist")
        # Clear any dangling trigger_id references on plans so they stay valid and
        # editable after a trigger is deleted from Planned -> Triggers.
        chains = (await db.execute(sa.select(FlowChain))).scalars().all()
        for chain in chains:
            steps = chain.steps or []
            if any(isinstance(step, dict) and step.get("trigger_id") == trigger_id
                   for step in steps):
                chain.steps = [
                    {**step, "trigger_id": None}
                    if isinstance(step, dict) and step.get("trigger_id") == trigger_id
                    else step
                    for step in steps
                ]
        await db.delete(row)
        await run_settings.forget_trigger(db, trigger_id)
        _log(db, "trigger.deleted", "trigger", trigger_id)
    return {"ok": True}


@router.post("/triggers/{trigger_id}/secret")
async def rotate_secret(trigger_id: str):
    """A new secret for a webhook — the previous one stops working at once.

    The URL stays. Like at creation, the plaintext is in this answer and nowhere else.
    """
    async with session_scope() as db:
        row = await db.get(Trigger, trigger_id)
        if row is None:
            raise HTTPException(404, "trigger does not exist")
        if row.kind != "webhook":
            raise HTTPException(400, "only a webhook trigger has a secret")
        secret, row.secret_hash, row.secret_hint = svc.new_secret()
        _log(db, "trigger.secret_rotated", "trigger", trigger_id)
        await db.flush()
        item = _out(row)
    item["secret"] = secret
    item["hook_path"] = f"/hooks/{item['id']}"
    return item


@router.get("/triggers/{trigger_id}/firings")
async def list_firings(trigger_id: str):
    """When it started a run, could not, or missed its time — the newest first."""
    async with session_scope() as db:
        if await db.get(Trigger, trigger_id) is None:
            raise HTTPException(404, "trigger does not exist")
        return await svc.firings(db, trigger_id)


@router.post("/triggers/{trigger_id}/fire")
async def fire_now(trigger_id: str):
    """Manual fire from the UI (authenticated like the rest of /api)."""
    try:
        result = await svc.fire(trigger_id, source="manual")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # a run refused for missing [[KEY]] values exists, failed
    return {"ok": result.get("status") != "failed", **result}


# --------------------------------------------------------------------------- #
#  The hook itself — outside /api, authenticated by the trigger secret
# --------------------------------------------------------------------------- #
@hook_router.post("/hooks/{trigger_id}")
async def hook(trigger_id: str, request: Request):
    provided = (request.headers.get("x-trigger-secret")
                or request.query_params.get("secret") or "")
    if not provided:
        raise HTTPException(401, "missing trigger secret (X-Trigger-Secret header)")
    async with session_scope() as db:
        row = await db.get(Trigger, trigger_id)
    # The kind is checked too: a trigger turned into a cron or an arrow is no longer a
    # hook, whatever an older version or an import left in its secret columns.
    if row is None or row.kind != "webhook" or not row.secret_hash:
        raise HTTPException(404, "trigger does not exist")
    if not row.enabled:
        raise HTTPException(409, "trigger is disabled")
    if not svc.verify_secret(provided, row.secret_hash):
        raise HTTPException(401, "bad trigger secret")
    async with session_scope() as db:      # after the secret: a stranger learns nothing
        plans = (await svc.held_triggers(db)).get(trigger_id)
    if plans:
        raise HTTPException(409, f"switched off with its plan “{'”, “'.join(plans)}”")
    payload: dict = {}
    raw = await request.body()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            pass            # non-JSON bodies are fine — the hook still fires
    try:
        result = await svc.fire(trigger_id, inputs={"payload": payload}, source="hook")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": result.get("status") != "failed", **result,
            "fired_at": utcnow().isoformat()}
