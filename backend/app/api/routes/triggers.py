"""Triggers: cron schedules and webhooks that start a flow run.

Two entry points:
  * `/api/flows/{id}/triggers` … — CRUD, protected by APP_TOKEN like the rest of /api;
  * `POST /hooks/{trigger_id}`   — the outside world (GitHub, cron daemons, Zapier…),
    authenticated with the trigger's own secret (`X-Trigger-Secret` header or
    `?secret=`), NOT with APP_TOKEN — hence the path lives outside /api.
"""
from __future__ import annotations

import json

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Request

from ...db import session_scope
from ...models import Flow, Trigger, utcnow
from ...services import triggers as svc
from ...services.triggers import CronError, parse_cron
from .common import _log, _rows
from .schemas import TriggerIn, TriggerUpdateIn

router = APIRouter()          # CRUD — mounted under /api
hook_router = APIRouter()     # the hook itself — mounted at the root (see __init__)

def _out(row: Trigger) -> dict:
    item = _rows(row)
    item.pop("secret_hash", None)          # never leave the hash in a response
    item["has_secret"] = bool(row.secret_hash)
    return item


@router.get("/flows/{flow_id}/triggers")
async def list_triggers(flow_id: str):
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(Trigger).where(Trigger.flow_id == flow_id)
            .order_by(Trigger.created_at))).scalars().all()
        return [_out(r) for r in rows]


@router.post("/flows/{flow_id}/triggers")
async def create_trigger(flow_id: str, body: TriggerIn):
    if body.kind not in ("cron", "webhook"):
        raise HTTPException(400, "kind must be 'cron' or 'webhook'")
    if body.kind == "cron":
        try:
            parse_cron(body.schedule)
        except CronError as exc:
            raise HTTPException(400, f"bad cron expression: {exc}") from exc
    secret = ""
    secret_hash = ""
    hint = ""
    if body.kind == "webhook":
        secret, secret_hash, hint = svc.new_secret()
    async with session_scope() as db:
        if await db.get(Flow, flow_id) is None:
            raise HTTPException(404, "flow does not exist")
        row = Trigger(flow_id=flow_id, kind=body.kind, name=body.name,
                      schedule=body.schedule if body.kind == "cron" else "",
                      secret_hash=secret_hash, secret_hint=hint,
                      enabled=body.enabled, inputs=body.inputs)
        db.add(row)
        _log(db, "trigger.created", "trigger", row.id,
             {"kind": body.kind, "flow": flow_id})
        await db.flush()
        item = _out(row)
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
        if body.name is not None:
            row.name = body.name
        if body.enabled is not None:
            row.enabled = body.enabled
        if body.inputs is not None:
            row.inputs = body.inputs
        _log(db, "trigger.updated", "trigger", trigger_id)
        await db.flush()
        return _out(row)


@router.delete("/triggers/{trigger_id}")
async def delete_trigger(trigger_id: str):
    async with session_scope() as db:
        row = await db.get(Trigger, trigger_id)
        if row is None:
            raise HTTPException(404, "trigger does not exist")
        await db.delete(row)
        _log(db, "trigger.deleted", "trigger", trigger_id)
    return {"ok": True}


@router.post("/triggers/{trigger_id}/fire")
async def fire_now(trigger_id: str):
    """Manual fire from the UI (authenticated like the rest of /api)."""
    try:
        result = await svc.fire(trigger_id, source="manual")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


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
    if row is None or not row.secret_hash:
        raise HTTPException(404, "trigger does not exist")
    if not row.enabled:
        raise HTTPException(409, "trigger is disabled")
    if not svc.verify_secret(provided, row.secret_hash):
        raise HTTPException(401, "bad trigger secret")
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
    return {"ok": True, **result, "fired_at": utcnow().isoformat()}
