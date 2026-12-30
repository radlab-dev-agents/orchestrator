"""Environment variable library (secrets encrypted at rest)."""
from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import AgentEnvSet, EnvSet, EnvVar
from ...services import marks as marks_svc
from ...services.marks import only_archived, with_marks
from ...services.secretbox import decrypt, encrypt, preview
from .common import _log, _rows
from .schemas import EnvSetIn, EnvVarIn

router = APIRouter()


# --------------------------------------------------------------------------- #
#  Environment variable library
# --------------------------------------------------------------------------- #
RESERVED_PREFIXES = ("SYQENZA_",)


def _is_reserved(key: str) -> bool:
    return key.startswith(RESERVED_PREFIXES) or key in {
        "APP_TOKEN", "DATABASE_URL", "DATA_DIR", "APP_HOST", "APP_PORT",
        "ALLOW_YOLO", "DEMO_ENGINE"}


def _var_out(var: EnvVar) -> dict:
    out = {"id": var.id, "key": var.key, "is_secret": var.is_secret,
           "reserved": _is_reserved(var.key),
           "preview": var.preview, "updated_at": var.updated_at.isoformat()
           if var.updated_at else None}
    try:
        value, out["readable"] = decrypt(var.value_enc), True
    except ValueError:                 # saved with another key: agents do not get it
        value, out["readable"] = "", False
    if not var.is_secret:
        out["value"] = value
    return out


@router.get("/env-sets")
async def list_env_sets(archived: bool | None = None):
    async with session_scope() as db:
        sets = (await db.execute(only_archived(
            sa.select(EnvSet).order_by(EnvSet.name), "env", archived))).scalars().all()
        out = []
        for env_set in sets:
            variables = (await db.execute(
                sa.select(EnvVar).where(EnvVar.env_set_id == env_set.id)
                .order_by(EnvVar.key))).scalars().all()
            used = (await db.execute(
                sa.select(sa.func.count()).select_from(AgentEnvSet)
                .where(AgentEnvSet.env_set_id == env_set.id))).scalar_one()
            item = _rows(env_set)
            item["vars"] = [_var_out(v) for v in variables]
            item["agents"] = used
            out.append(item)
        return await with_marks(db, "env", out)


@router.post("/env-sets")
async def create_env_set(body: EnvSetIn):
    async with session_scope() as db:
        exists = (await db.execute(sa.select(EnvSet).where(EnvSet.name == body.name))).scalars().first()
        if exists:
            raise HTTPException(409, "a set with this name already exists")
        env_set = EnvSet(name=body.name.strip(), description=body.description)
        db.add(env_set)
        _log(db, "env_set.created", "env_set", env_set.id, {"name": env_set.name})
        await db.flush()
        return _rows(env_set)


@router.patch("/env-sets/{set_id}")
async def update_env_set(set_id: str, body: EnvSetIn):
    async with session_scope() as db:
        env_set = await db.get(EnvSet, set_id)
        if not env_set:
            raise HTTPException(404, "the set does not exist")
        env_set.name = body.name.strip()
        env_set.description = body.description
        _log(db, "env_set.updated", "env_set", env_set.id)
        await db.flush()
        return _rows(env_set)


@router.delete("/env-sets/{set_id}")
async def delete_env_set(set_id: str):
    async with session_scope() as db:
        env_set = await db.get(EnvSet, set_id)
        if not env_set:
            raise HTTPException(404, "the set does not exist")
        await db.execute(sa.delete(AgentEnvSet).where(AgentEnvSet.env_set_id == set_id))
        await marks_svc.forget(db, "env", [set_id])
        await db.delete(env_set)
        _log(db, "env_set.deleted", "env_set", set_id)
        return {"ok": True}


@router.post("/env-sets/{set_id}/vars")
async def upsert_env_var(set_id: str, body: EnvVarIn):
    """Adds or overrides a variable (the key is unique within a set)."""
    import re
    key = body.key.strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        raise HTTPException(400, "a variable name may contain only letters, digits and _")
    async with session_scope() as db:
        env_set = await db.get(EnvSet, set_id)
        if not env_set:
            raise HTTPException(404, "the set does not exist")
        var = (await db.execute(sa.select(EnvVar).where(
            EnvVar.env_set_id == set_id, EnvVar.key == key))).scalars().first()
        value = body.value
        if value == "" and var is not None:
            value = None  # empty field = keep the current value (it cannot be read back)
        if var is None:
            if not value:
                raise HTTPException(400, "provide a value")
            var = EnvVar(env_set_id=set_id, key=key)
            db.add(var)
        if value is not None:
            var.value_enc = encrypt(value)
            var.preview = preview(value)
        var.is_secret = body.is_secret
        _log(db, "env_var.saved", "env_set", set_id, {"key": key})
        await db.flush()
        return _var_out(var)


@router.delete("/env-vars/{var_id}")
async def delete_env_var(var_id: str):
    async with session_scope() as db:
        var = await db.get(EnvVar, var_id)
        if not var:
            raise HTTPException(404, "variable does not exist")
        await db.delete(var)
        _log(db, "env_var.deleted", "env_var", var_id, {"key": var.key})
        return {"ok": True}
