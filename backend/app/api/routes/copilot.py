"""Copilot endpoints: settings + one-shot model help (see services/copilot).

`/copilot/stream` (SSE, same wire shape as provider chats) backs the live
features — composer rewrites, explanations, node prompts, flow drafts.
`/copilot/complete` collects one short reply for the structured background
features (session titles, next-step chips, failed-turn help).
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from ...db import session_scope
from ...models import ModelProvider
from ...services import copilot
from ...services.model_providers import ProviderError
from .common import _log
from .schemas import CopilotCompleteIn, CopilotSettingsIn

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
    return copilot.parse_result(body.kind, text)
