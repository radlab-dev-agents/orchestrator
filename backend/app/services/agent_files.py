"""Files attached permanently to an agent, or to one step of a flow.

They are picked from disk in the agent form or in the flow editor and stored once
under `data/agent-files/att-<id>/`. Before every turn that uses them they are copied
to `<working directory>/agent-files/<id>/…` — a folder that ignores itself in git, so
they never show up in a diff and a merge cannot commit them — and the prompt names
them. An agent's files reach every chat and flow step of the agent, a step's files
only that step. A copy that is already there is left alone. Remote machines get
neither (the bytes stay on this computer).

An agent or a flow node keeps only references: `{"batch", "path", "size"}`. Several
may name the same stored file (duplicated agents, copied nodes, saved groups), so a
file is removed only once nothing names it any more (`purge_unused`).
"""
from __future__ import annotations

import base64
import contextlib
import logging
import os
import re
import shutil
import time
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from ..config import settings
from ..models import Agent, Flow, GroupTemplate
from . import run_files
from .capabilities import (
    MAX_ATTACHMENTS,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_DEPTH,
    CapabilityError,
    free_name,
    safe_name,
    safe_upload_path,
)

log = logging.getLogger("orchestrator.agent_files")

FOLDER = "agent-files"             # inside the working directory
UNUSED_KEEP_S = 7 * 86400          # an editor left open keeps its uploads this long
_BATCH = re.compile(r"att-[0-9a-f]{10}")


class AgentFilesError(ValueError):
    """The file cannot be taken or used — the API answers 400."""


def _safe_path(path: str) -> bool:
    """Is this a relative path as `stage` makes them?"""
    parts = path.split("/")
    return len(parts) <= MAX_UPLOAD_DEPTH and "\\" not in path and not any(
        part in ("", ".", "..", ".git") or len(part) > 200 or any(ord(c) < 32 for c in part)
        for part in parts)


def _unique(value) -> list[dict]:
    """The well-formed references of a list, each once."""
    out: dict[tuple[str, str], dict] = {}
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        batch, path, size = item.get("batch"), item.get("path"), item.get("size")
        if (isinstance(batch, str) and _BATCH.fullmatch(batch)
                and isinstance(path, str) and _safe_path(path)):
            out.setdefault((batch, path), {
                "batch": batch, "path": path,
                "size": size if isinstance(size, int) and size >= 0 else 0})
    return list(out.values())


def clean_refs(value) -> list[dict]:
    """The references as kept on an agent or a node; anything malformed is dropped."""
    return _unique(value)[:MAX_ATTACHMENTS]


def _stored(ref: dict) -> Path:
    """Where the bytes of a (cleaned) reference are, whether or not they exist."""
    base = (settings.agent_files_dir / ref["batch"]).resolve()
    target = (base / ref["path"]).resolve()
    if base not in target.parents:
        raise AgentFilesError("the file is outside its folder")
    return target


def _source(ref: dict) -> Path:
    source = _stored(ref)
    if not source.is_file():
        raise AgentFilesError("the stored file is gone — attach it again")
    return source


async def stage(batch: str, upload, path: str = "") -> dict:
    """Store one uploaded file. `path` is its place inside a picked folder
    ("docs/api/a.md"); the files of one pick share a `batch`."""
    if not _BATCH.fullmatch(batch or ""):
        raise AgentFilesError("unknown file upload")
    directory = settings.agent_files_dir / batch
    directory.mkdir(parents=True, exist_ok=True)
    if sum(1 for item in directory.rglob("*") if item.is_file()) >= MAX_ATTACHMENTS:
        raise AgentFilesError(f"at most {MAX_ATTACHMENTS} files at once")
    if path:
        try:
            parts = safe_upload_path(path)
        except CapabilityError as exc:
            raise AgentFilesError(str(exc)) from None
    else:
        parts = [safe_name(Path(upload.filename or "attachment").name)]
    if parts == [".gitignore"]:          # the folder of the copies has one of its own
        parts = ["gitignore"]
    folder = directory.joinpath(*parts[:-1])
    folder.mkdir(parents=True, exist_ok=True)
    name = free_name(folder, parts[-1])
    target = folder / name
    target.touch()                       # takes the name before the first await
    size = 0
    with target.open("wb") as handle:
        while chunk := await upload.read(1 << 16):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                handle.close()
                target.unlink(missing_ok=True)
                raise OverflowError("the file is larger than 20 MB")
            handle.write(chunk)
    return {"batch": batch, "path": "/".join([*parts[:-1], name]), "size": size}


# --------------------------------------------------------------------------- #
#  Delivery into a working directory
# --------------------------------------------------------------------------- #
async def refs_for_turn(db, turn, agent: Agent | None) -> list[dict]:
    """The files of a turn: the agent's, then those of its flow step."""
    _, node = await run_files.flow_step(db, turn)
    return _unique([*clean_refs(agent.files if agent else None),
                    *clean_refs((node or {}).get("files"))])


def deliver(refs: list[dict], cwd: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Copy the files into `cwd`. Returns (path, folder) pairs for
    `attachment_hints`, and notes about what could not be delivered."""
    files: list[tuple[str, str]] = []
    notes: list[str] = []
    root = Path(cwd).expanduser().resolve()
    for ref in _unique(refs):
        inside = f"{FOLDER}/{ref['batch'][4:]}"
        try:
            source = _source(ref)
            base = (root / inside).resolve()
            target = (base / ref["path"]).resolve()
            if root not in base.parents or base not in target.parents:
                raise AgentFilesError("the folder leaves the working directory")
            base.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(FileExistsError), \
                    (base / ".gitignore").open("x", encoding="utf-8") as handle:
                handle.write("*\n")
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                partial = target.with_name(f".{target.name}.{uuid4().hex[:6]}.part")
                shutil.copyfile(source, partial)
                os.replace(partial, target)      # parallel steps never see half a file
        except (OSError, AgentFilesError) as exc:
            log.warning("attached file %s not delivered to %s: %s", ref["path"], cwd, exc)
            notes.append(f"[attachment not delivered: {ref['path']} — {exc}]")
            continue
        top = ref["path"].split("/")[0]
        files.append((f"{inside}/{ref['path']}", f"{inside}/{top}" if "/" in ref["path"] else ""))
    return files, notes


# --------------------------------------------------------------------------- #
#  Housekeeping and Backup
# --------------------------------------------------------------------------- #
def node_refs(nodes) -> list[dict]:
    """Every file reference of a list of flow nodes."""
    return [ref for node in nodes or [] if isinstance(node, dict)
            for ref in clean_refs(node.get("files"))]


async def referenced(db) -> set[str]:
    """The batches some agent, flow or saved group still names."""
    refs: list[dict] = []
    for files in (await db.execute(sa.select(Agent.files))).scalars():
        refs += clean_refs(files)
    for graph in (await db.execute(sa.select(Flow.graph))).scalars():
        refs += node_refs((graph or {}).get("nodes"))
    for nodes in (await db.execute(sa.select(GroupTemplate.nodes))).scalars():
        refs += node_refs(nodes)
    return {ref["batch"] for ref in refs}


async def purge_unused(db, older_than_s: float = UNUSED_KEEP_S) -> int:
    """Drop stored files nothing names any more (removed, or a form that was cancelled)."""
    used = await referenced(db)
    removed = 0
    for directory in settings.agent_files_dir.glob("att-*"):
        if (_BATCH.fullmatch(directory.name) and directory.name not in used
                and time.time() - directory.stat().st_mtime > older_than_s):
            shutil.rmtree(directory, ignore_errors=True)
            removed += 1
    return removed


def export_contents(refs: list[dict]) -> list[dict]:
    """The bytes behind these references, for the Backup file."""
    out = []
    for ref in _unique(refs):
        try:
            data = _source(ref).read_bytes()
        except (OSError, AgentFilesError) as exc:
            log.warning("attached file %s left out of the backup: %s", ref["path"], exc)
            continue
        out.append({"batch": ref["batch"], "path": ref["path"],
                    "content": base64.b64encode(data).decode("ascii")})
    return out


def restore(items) -> dict:
    """Write the files of a Backup that are not here yet; existing ones stay."""
    report = {"restored": 0, "kept": 0, "failed": 0}
    for item in items if isinstance(items, list) else []:
        try:
            refs = _unique([item])
            if not refs:
                raise AgentFilesError("a broken file entry")
            target = _stored(refs[0])
            if target.exists():
                report["kept"] += 1
                continue
            data = base64.b64decode(str(item.get("content") or ""), validate=True)
            if len(data) > MAX_UPLOAD_BYTES:
                raise AgentFilesError("the file is larger than 20 MB")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            report["restored"] += 1
        except (OSError, ValueError) as exc:
            log.warning("could not restore an attached file: %s", exc)
            report["failed"] += 1
    return report
