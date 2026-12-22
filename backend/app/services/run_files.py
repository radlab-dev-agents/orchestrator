"""Files handed to a flow or plan run from its Run window.

They are staged once under `data/uploads/run-<id>/` and copied into every working
directory the run uses — into a folder of their own, so nothing there is ever
overwritten and every path is known before the first step starts:

    <folder>/<id>/<name>     folder: the agent's attachments folder, else "uploads"

A file picked for one input field always lands in `uploads/<id>/` — the field
holds that path. Files added for the run as a whole are also named in the prompts:
of the agents with "Attachments" when the flow has any, else of every agent.
Remote machines get neither (the bytes stay on this computer).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import time
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from ..models import Agent, Flow, FlowRun, NodeRun, PlanRun
from .capabilities import (
    MAX_ATTACHMENTS,
    MAX_UPLOAD_BYTES,
    CapabilityError,
    attachment_hints,
    free_name,
    safe_folder,
    safe_name,
    safe_upload_path,
    upload_root,
)

log = logging.getLogger("orchestrator.run_files")

DEFAULT_FOLDER = "uploads"
_BATCH = re.compile(r"run-[0-9a-f]{10}")
_names: dict[tuple[str, str, str], str] = {}     # (batch, pick, directory) -> name used


class RunFilesError(ValueError):
    """The files cannot be taken or used — the API answers 400."""


def check_batch(batch: str) -> str:
    """A batch id is made by the Run window: "run-" and ten hex digits."""
    if not _BATCH.fullmatch(batch or ""):
        raise RunFilesError("unknown file upload")
    return batch


def label(batch: str) -> str:
    """The folder name the files get in a working directory."""
    return check_batch(batch)[4:]


def _files_dir(batch: str) -> Path:
    return upload_root() / check_batch(batch) / "files"


async def stage(batch: str, upload, path: str, pick: str) -> dict:
    """Keep one uploaded file. `path` is its place inside a picked directory
    ("src/app.py"), `pick` tells the files of one directory pick apart."""
    files = _files_dir(batch)
    files.mkdir(parents=True, exist_ok=True)
    if sum(1 for item in files.rglob("*") if item.is_file()) >= MAX_ATTACHMENTS:
        raise RunFilesError(f"at most {MAX_ATTACHMENTS} files per run")
    original = safe_name(Path(upload.filename or "attachment").name)
    if path:
        try:
            parts = safe_upload_path(path)
        except CapabilityError as exc:
            raise RunFilesError(str(exc)) from None
    else:
        parts = [original]
    if len(parts) > 1:                  # one directory pick keeps one name
        key = (batch, pick, parts[0])
        if key not in _names:
            top = free_name(files, parts[0], is_dir=True)
            (files / top).mkdir()
            _names[key] = top
        parts[0] = _names[key]
    directory = files.joinpath(*parts[:-1])
    directory.mkdir(parents=True, exist_ok=True)
    name = free_name(directory, parts[-1])
    target = directory / name
    target.touch()                      # takes the name before the first await
    size = 0
    with target.open("wb") as handle:
        while chunk := await upload.read(1 << 16):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                handle.close()
                target.unlink(missing_ok=True)
                raise OverflowError("the file is larger than 20 MB")
            handle.write(chunk)
    ident = "/".join([*parts[:-1], name])
    return {"batch": batch, "id": ident, "name": name, "size": size,
            "path": f"{DEFAULT_FOLDER}/{label(batch)}/{ident}"}


def _source(batch: str, ident: str) -> Path:
    files = _files_dir(batch).resolve()
    source = (files / ident).resolve()
    if files not in source.parents or not source.is_file():
        raise RunFilesError(f"the uploaded file is gone: {ident[:200]} — add it again")
    return source


def select(files: dict | None) -> dict | None:
    """Validate a run request's `{batch, attach, for_fields}`; None when it names no file."""
    if not files:
        return None
    attach = list(dict.fromkeys(files.get("attach") or []))
    fields = list(dict.fromkeys(files.get("for_fields") or []))
    if not attach and not fields:
        return None
    batch = check_batch(files.get("batch") or "")
    if len(set(attach) | set(fields)) > MAX_ATTACHMENTS:
        raise RunFilesError(f"at most {MAX_ATTACHMENTS} files per run")
    for ident in {*attach, *fields}:
        _source(batch, str(ident))
    return {"batch": batch, "attach": attach, "fields": fields}


def discard(batch: str) -> None:
    for key in [key for key in _names if key[0] == batch]:
        _names.pop(key)
    shutil.rmtree(upload_root() / check_batch(batch), ignore_errors=True)


async def in_use(db, batch: str) -> bool:
    """Does any run still name this batch? (Plan steps and sub-flows share it.)"""
    for model in (FlowRun, PlanRun):
        for context in (await db.execute(sa.select(model.context))).scalars():
            if ((context or {}).get("files") or {}).get("batch") == batch:
                return True
    return False


async def purge_abandoned(db, older_than_s: float = 86400) -> int:
    """Drop uploads no run names — a Run window closed by closing the browser."""
    removed = 0
    for directory in upload_root().glob("run-*"):
        if (_BATCH.fullmatch(directory.name)
                and time.time() - directory.stat().st_mtime > older_than_s
                and not await in_use(db, directory.name)):
            discard(directory.name)
            removed += 1
    return removed


# --------------------------------------------------------------------------- #
#  Who gets what
# --------------------------------------------------------------------------- #
async def survey(db, graph: dict | None, seen: set[str] | None = None) -> dict:
    """What a flow (its sub-flows included) offers the files: is there a step on
    this computer at all, and does any agent take attachments."""
    found = {"local": False, "ingest": False, "remote_agents": []}
    seen = set() if seen is None else seen
    for node in (graph or {}).get("nodes") or []:
        kind = node.get("kind", "agent")
        if kind == "agent":
            agent = await db.get(Agent, node.get("agent_id") or "")
            if agent is None:
                continue
            if agent.runner_id:
                found["remote_agents"].append(agent.name)
            else:
                found["local"] = True
                found["ingest"] = found["ingest"] or bool((agent.capabilities or {}).get("ingest"))
        elif kind == "script":
            found["local"] = True               # worst case a remote one — it just misses them
        elif kind in ("subflow", "foreach"):
            flow_id = str(node.get("flow_id") or "")
            if flow_id and flow_id not in seen:
                seen.add(flow_id)
                flow = await db.get(Flow, flow_id)
                inner = await survey(db, flow.graph if flow else {}, seen)
                found["local"] = found["local"] or inner["local"]
                found["ingest"] = found["ingest"] or inner["ingest"]
                found["remote_agents"] += inner["remote_agents"]
    return found


async def for_run(db, files: dict | None, graph: dict | None) -> dict | None:
    """The `context["files"]` of a new run of `graph`."""
    chosen = select(files)
    if chosen is None:
        return None
    found = await survey(db, graph)
    if not found["local"]:
        raise RunFilesError("every step of this flow runs on a remote machine — "
                            "uploaded files cannot reach it")
    return chosen | {"ingest_only": found["ingest"]}


async def for_plan(db, files: dict | None, steps: list | None) -> dict | None:
    """The uploads of a plan run — each step later adds what its own flow takes."""
    chosen = select(files)
    if chosen is None:
        return None
    for step in steps or []:
        flow = await db.get(Flow, str((step or {}).get("flow_id") or ""))
        if flow is not None and (await survey(db, flow.graph))["local"]:
            return chosen
    raise RunFilesError("every step of this plan runs on a remote machine — "
                        "uploaded files cannot reach it")


async def for_step(db, files: dict, graph: dict | None) -> dict:
    return {**files, "ingest_only": (await survey(db, graph))["ingest"]}


def agent_folder(agent: Agent | None, node: dict | None) -> str | None:
    """The attachments folder of an agent step, or None when it takes none."""
    ingest = (agent.capabilities or {}).get("ingest") if agent is not None else None
    if not ingest:
        return None
    override = ((node or {}).get("capabilities") or {}).get("ingest")
    folder = override.get("folder") if isinstance(override, dict) else ""
    return folder or (ingest.get("folder") if isinstance(ingest, dict) else "") or ""


def _destinations(run_files: dict, agent: Agent | None, node: dict | None) -> list[tuple[str, list]]:
    """(folder inside the working directory, files that go there) for one step."""
    base = label(run_files["batch"])
    out = []
    if run_files.get("fields"):
        out.append((f"{DEFAULT_FOLDER}/{base}", run_files["fields"]))
    attach = run_files.get("attach") or []
    folder = agent_folder(agent, node)
    if attach and (agent is None or folder is not None or not run_files.get("ingest_only")):
        folder = safe_folder(folder or "") or DEFAULT_FOLDER
        out.append((str(Path(folder) / base), attach))
    return out


def prompt_lines(run_files: dict | None, agent: Agent, node: dict) -> list[str]:
    """The `[attachment] …` lines of an agent step (the files added for the whole run)."""
    if not run_files or agent.runner_id:
        return []
    for folder, idents in _destinations({**run_files, "fields": []}, agent, node):
        return attachment_hints([
            (f"{folder}/{ident}", f"{folder}/{ident.split('/')[0]}" if "/" in ident else "")
            for ident in idents])
    return []


def deliver(run_files: dict, cwd: str, agent: Agent | None = None,
            node: dict | None = None) -> list[str]:
    """Copy the run's files for one step into `cwd`. Already there = left alone
    (an earlier step may have changed it). Returns notes about what could not be."""
    notes: list[str] = []
    root = Path(cwd).expanduser().resolve()
    for folder, idents in _destinations(run_files, agent, node):
        for ident in idents:
            try:
                source = _source(run_files["batch"], ident)
                target = (root / folder / ident).resolve()
                if root not in target.parents:
                    raise RunFilesError(f"the folder leaves the working directory: {folder}")
                if target.exists():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                partial = target.with_name(f".{target.name}.{uuid4().hex[:6]}.part")
                shutil.copyfile(source, partial)
                os.replace(partial, target)          # parallel steps never see half a file
            except (OSError, RunFilesError) as exc:
                log.warning("run file %s not delivered to %s: %s", ident, cwd, exc)
                notes.append(f"[attachment not delivered: {ident} — {exc}]")
    return notes


async def flow_step(db, turn) -> tuple[FlowRun | None, dict | None]:
    """The flow run of a queued turn and its node — (None, None) for a chat turn."""
    if not turn.node_run_id:
        return None, None
    node_run = await db.get(NodeRun, turn.node_run_id)
    flow_run = await db.get(FlowRun, node_run.flow_run_id) if node_run else None
    if flow_run is None:
        return None, None
    flow = await db.get(Flow, flow_run.flow_id)
    node = next((n for n in ((flow.graph or {}) if flow else {}).get("nodes") or []
                 if n.get("key") == node_run.node_key), None)
    return flow_run, node


async def deliver_turn(db, turn, agent: Agent, cwd: str) -> list[str]:
    """`deliver` for a queued turn of a flow node; nothing for a chat turn."""
    flow_run, node = await flow_step(db, turn)
    run_files = (flow_run.context or {}).get("files") if flow_run else None
    if not run_files:
        return []
    return deliver(run_files, cwd, agent, node)
