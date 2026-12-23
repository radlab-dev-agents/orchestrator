"""Directory preparation shared by agent and run uploads."""
from __future__ import annotations

import asyncio
from pathlib import Path

# A network mount can briefly report a missing parent even after mkdir(parents=True).
# Wait asynchronously so other requests and uploads can continue in the meantime.
_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8)


async def ensure_upload_directory(directory: Path) -> None:
    """Recreate missing parents, allowing briefly unavailable storage to recover.

    Retry only ENOENT and only before reserving a file or reading its contents.
    Permission errors, full disks and other storage failures propagate immediately.
    """
    for delay in _RETRY_DELAYS:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            return
        except FileNotFoundError:
            await asyncio.sleep(delay)
    directory.mkdir(parents=True, exist_ok=True)


def upload_error_detail(exc: OSError) -> str:
    if isinstance(exc, FileNotFoundError):
        return (
            "Server upload storage is unavailable. Check DATA_DIR and make sure "
            "its directory or network drive is mounted and writable."
        )
    return (
        "Could not save uploaded file. Check server storage permissions "
        "and available disk space."
    )
