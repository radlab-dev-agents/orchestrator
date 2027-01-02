"""Backup: the whole configuration as one JSON file — export and import.

`GET  /api/transfer/export`   builds the document (optionally only some
                               sections, optionally without secret values);
`GET  /api/transfer/sections` sizes of every section (the UI's checkboxes);
`POST /api/transfer/import`   merges a document back in (the logic lives in
                               `services/transfer.py`).
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...services import notifications, transfer
from ...services.transfer import TransferError
from .common import _log
from .schemas import TransferImportIn

router = APIRouter()


@router.get("/transfer/sections")
async def transfer_sections():
    """How many entities of each kind exist — the export form lists them."""
    async with session_scope() as db:
        return await transfer.section_counts(db)


@router.get("/transfer/export")
async def transfer_export(only: str = "", include_secrets: bool = True):
    selected = [name.strip() for name in only.split(",") if name.strip()]
    async with session_scope() as db:
        try:
            document = await transfer.build_export(db, only=selected or None,
                                                   include_secrets=include_secrets)
        except TransferError as exc:
            raise HTTPException(400, str(exc)) from exc
        _log(db, "transfer.exported", "transfer", "",
             {"sections": list(document["sections"]),
              "include_secrets": bool(include_secrets)})
        await db.flush()
    return document


@router.post("/transfer/import")
async def transfer_import(body: TransferImportIn):
    async with session_scope() as db:
        try:
            report = await transfer.apply_import(
                db, body.document, only=body.only or None, on_match=body.on_match)
        except TransferError as exc:
            raise HTTPException(400, str(exc)) from exc
        _log(db, "transfer.imported", "transfer", "", report["total"])
        await db.flush()
        await notifications.load(db)            # the channels may have come with the file
    return report
