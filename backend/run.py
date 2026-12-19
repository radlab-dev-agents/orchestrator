"""Start the server: `python run.py [--host H] [--port P]` (from the backend/ directory)."""
from __future__ import annotations

import argparse

from app.config import settings

# A worker streams batches of engine events; a single event can carry a huge
# tool result (the engine output is read with no line limit). uvicorn's default
# 16 MiB per WebSocket message would drop the connection mid-turn (close 1009).
WS_MAX_SIZE = 64 * 1024 * 1024

if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description="Agent Orchestrator — server")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    parser.add_argument("--reload", action="store_true", help="autoreload (for development)")
    args = parser.parse_args()

    if args.reload:
        # An agent that edits a file in backend/ restarts the whole app — and every
        # turn in flight dies as "interrupted (application shutdown)" while its CLI
        # keeps running detached. Autoreload is for touching the UI, not for
        # letting agents work in this repository.
        print("! --reload is on: every change in backend/*.py restarts the app and "
              "interrupts the turns that are running", flush=True)

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
        ws_max_size=WS_MAX_SIZE,
        # Safety net for the shutdown phase: if a background task or a stubborn
        # connection hangs, uvicorn force-closes after 10 s instead of waiting
        # for Ctrl+C forever. (Does not cover the lifespan phase.)
        timeout_graceful_shutdown=10,
    )
