"""Files attached permanently to an agent, or to a whole flow.

They are picked from disk in the agent form or in the flow editor and stored once
under `data/agent-files/att-<id>/`. An agent's or a flow keeps only references:
`{"batch", "path", "size"}`. Several may name the same stored file (duplicated
agents and flows), so a file is removed only once nothing names it any more
(`purge_unused`). Only agents with "Attachments" receive files.

* **Agent files** are copied to `<working directory>/agent-files/<id>/…` before
  every chat turn and flow step of the agent, named in the prompt, and removed
  again when the turn ends (unless another running turn there still uses them).
  The folder ignores itself in git.
* **Flow files** are delivered like the files of a run — see `run_files.py`.

Remote machines get neither (the bytes stay on this computer).
"""
from __future__ import annotations

import base64
import contextlib
import logging
import os
import re
import shutil
import threading
import time
from collections import Counter
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from ..config import settings
from ..models import Agent, Flow, GroupTemplate
from . import versions
from .capabilities import (
    MAX_ATTACHMENTS,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_DEPTH,
    CapabilityError,
    ensure_upload_directory,
    free_name,
    keep_out_of_git,
    safe_name,
    safe_upload_path,
    takes_files,
)

log = logging.getLogger("syqenza.agent_files")

FOLDER = "agent-files"             # inside the working directory
UNUSED_KEEP_S = 7 * 86400          # an editor left open keeps its uploads this long
_BATCH = re.compile(r"att-[0-9a-f]{10}")
_copies: Counter = Counter()       # copied file -> running turns that use it
_copy_lock = threading.Lock()      # copying and removing must not interleave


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


def source(ref: dict) -> Path:
    """The stored file of a reference; AgentFilesError when it is gone."""
    source = _stored(ref)
    if not source.is_file():
        raise AgentFilesError("the stored file is gone — attach it again")
    return source


async def stage(batch: str, upload, path: str = "") -> dict:
    """Store one uploaded file. `path` is its place inside a picked folder
    ("docs/api/a.md"); the files of one pick share a `batch`."""
    target: Path | None = None
    created = False
    try:
        if not _BATCH.fullmatch(batch or ""):
            raise AgentFilesError("unknown file upload")
        directory = settings.agent_files_dir / batch
        await ensure_upload_directory(directory)
        if sum(1 for item in directory.rglob("*") if item.is_file()) >= MAX_ATTACHMENTS:
            raise AgentFilesError(f"at most {MAX_ATTACHMENTS} files at once")
        if path:
            try:
                parts = safe_upload_path(path)
            except CapabilityError as exc:
                raise AgentFilesError(str(exc)) from None
        else:
            parts = [safe_name(Path(upload.filename or "attachment").name)]
        if parts == [".gitignore"]:      # the folder of the copies has one of its own
            parts = ["gitignore"]
        folder = directory.joinpath(*parts[:-1])
        await ensure_upload_directory(folder)
        name = free_name(folder, parts[-1])
        target_path = folder / name
        target = target_path
        target_path.touch()               # reserves the name before reading the upload
        created = True
        size = 0
        with target_path.open("wb") as handle:
            while chunk := await upload.read(1 << 16):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise OverflowError("the file is larger than 20 MB")
                handle.write(chunk)
        return {"batch": batch, "path": "/".join([*parts[:-1], name]), "size": size}
    except BaseException:
        if created and target is not None:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
        raise


# --------------------------------------------------------------------------- #
#  Delivery into a working directory
# --------------------------------------------------------------------------- #
def agent_refs(agent: Agent | None) -> list[dict]:
    """The files of an agent's turns — none without "Attachments"."""
    return clean_refs(agent.files) if takes_files(agent) else []


def copy_file(origin: Path, target: Path) -> None:
    """Parallel steps never see half a file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.{uuid4().hex[:6]}.part")
    shutil.copyfile(origin, partial)
    os.replace(partial, target)


def deliver(refs: list[dict], cwd: str) -> tuple[list[tuple[str, str]], list[str], list[Path]]:
    """Copy the files into `cwd`. Returns (path, folder) pairs for
    `attachment_hints`, notes about what could not be delivered, and the copies
    to `release` when the turn ends."""
    files: list[tuple[str, str]] = []
    notes: list[str] = []
    copies: list[Path] = []
    root = Path(cwd).expanduser().resolve()
    with _copy_lock:
        for ref in _unique(refs):
            inside = f"{FOLDER}/{ref['batch'][4:]}"
            try:
                stored = source(ref)
                base = (root / inside).resolve()
                target = (base / ref["path"]).resolve()
                if root not in base.parents or base not in target.parents:
                    raise AgentFilesError("the folder leaves the working directory")
                base.mkdir(parents=True, exist_ok=True)
                keep_out_of_git(base)
                if not target.exists():
                    copy_file(stored, target)
            except (OSError, AgentFilesError) as exc:
                log.warning("attached file %s not delivered to %s: %s", ref["path"], cwd, exc)
                notes.append(f"[attachment not delivered: {ref['path']} — {exc}]")
                continue
            _copies[target] += 1
            copies.append(target)
            top = ref["path"].split("/")[0]
            files.append((f"{inside}/{ref['path']}",
                          f"{inside}/{top}" if "/" in ref["path"] else ""))
    return files, notes, copies


def release(copies: list[Path]) -> None:
    """Remove the copies of a finished turn that no other running turn uses,
    and the folders that leaves empty."""
    with _copy_lock:
        for target in copies:
            _copies[target] -= 1
            if _copies[target] > 0:
                continue
            del _copies[target]
            with contextlib.suppress(OSError):
                target.unlink(missing_ok=True)
                _prune(target.parent)


def _prune(folder: Path) -> None:
    """Remove `folder` and its parents, up to `agent-files/`, once they are empty."""
    while FOLDER in folder.parts:
        left = {item.name for item in folder.iterdir()}
        if left == {".gitignore"} and folder.parent.name == FOLDER:
            (folder / ".gitignore").unlink()
        elif left:
            return
        folder.rmdir()
        if folder.name == FOLDER:
            return
        folder = folder.parent


# --------------------------------------------------------------------------- #
#  Housekeeping and Backup
# --------------------------------------------------------------------------- #
def node_refs(nodes) -> list[dict]:
    """Every file reference of a list of flow nodes (saved groups, older flows)."""
    return [ref for node in nodes or [] if isinstance(node, dict)
            for ref in clean_refs(node.get("files"))]


def flow_files(files, nodes) -> tuple[list[dict], list]:
    """A flow's files and its nodes, with files pinned to single steps moved to
    the flow: (the flow's references, the nodes without them)."""
    nodes = list(nodes or [])
    refs = clean_refs([*(files or []), *node_refs(nodes)])
    return refs, [{key: value for key, value in node.items() if key != "files"}
                  if isinstance(node, dict) else node for node in nodes]


async def lift_step_files(db) -> int:
    """Move files pinned to the steps of stored flows to the flows."""
    moved = 0
    for flow in (await db.execute(sa.select(Flow))).scalars():
        nodes = (flow.graph or {}).get("nodes") or []
        if not any(isinstance(node, dict) and "files" in node for node in nodes):
            continue
        flow.files, nodes = flow_files(flow.files, nodes)
        flow.graph = {**flow.graph, "nodes": nodes}
        moved += 1
        await versions.record_version(db, "flow", flow.id,
                                      versions.flow_payload(flow), label="files lift")
    return moved


async def referenced(db) -> set[str]:
    """The batches some agent, flow, block of a plan or saved group still names."""
    from . import run_settings  # local: it reads the references with this module

    refs: list[dict] = []
    for files in (await db.execute(sa.select(Agent.files))).scalars():
        refs += clean_refs(files)
    for files, graph in (await db.execute(sa.select(Flow.files, Flow.graph))).all():
        refs += clean_refs(files) + node_refs((graph or {}).get("nodes"))
    for nodes in (await db.execute(sa.select(GroupTemplate.nodes))).scalars():
        refs += node_refs(nodes)
    refs += await run_settings.block_files(db)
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
            data = source(ref).read_bytes()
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
