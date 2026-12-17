"""Start the server: `python run.py [--host H] [--port P]` (from the backend/ directory)."""
from __future__ import annotations

import argparse

from app.config import settings

if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description="Agent Orchestrator — serwer")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    parser.add_argument("--reload", action="store_true", help="autoreload (developersko)")
    args = parser.parse_args()

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )
