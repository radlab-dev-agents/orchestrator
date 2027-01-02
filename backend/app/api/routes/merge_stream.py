"""One answer of the Helper about a stopped merge, for runs, steps and plans alike."""
from __future__ import annotations

import json
from typing import Literal

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from ...services import merge_help
from .schemas import MergeHelpIn

MergeHelp = Literal["propose", "explain"]


def merge_help_stream(scope, what: MergeHelp, body: MergeHelpIn, found) -> StreamingResponse:
    """`found(db)` names the open merge and who it belongs to: ({base_root, …}, {"run": …})."""
    async def events():
        try:
            async with scope() as db:
                conflict, owner = await found(db)
                why = await merge_help.purpose(db, body.path, **owner)
                answer = (merge_help.explain(db, conflict, body.path, why, body.instruction)
                          if what == "explain" else
                          merge_help.resolve(db, conflict, body.path, why, body.instruction, body.hunks))
                async for event in answer:
                    yield event
        except HTTPException as exc:
            yield {"type": "error", "message": str(exc.detail)}
        except Exception as exc:  # noqa: BLE001 — the window shows it, the stream is already open
            yield {"type": "error", "message": str(exc) or type(exc).__name__}
        else:
            yield {"type": "done"}

    async def lines():
        async for event in events():
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(lines(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
