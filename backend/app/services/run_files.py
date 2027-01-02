"""Files of a run: handed over in its Run window, or kept with the flow.

Run-window files are staged once under `data/uploads/run-<id>/`; a flow's files
are the ones attached in its editor (see `agent_files.py`). Both are copied into
every working directory the run uses, each pick into a folder of its own that
ignores itself in git — nothing there is overwritten, no merge commits them and
every path is known before the first step starts:

    <folder>/<id>/<name>     folder: the agent's attachments folder, else "uploads"

Only agents with "Attachments" get them (and script steps). A file picked for one
input field lands in `uploads/<id>/` — the field holds that path; the other files
are named in the prompts. The steps of a sub-flow also get the files of the flows
that called it. Remote machines get none (the bytes stay on this computer).
"""
from __future__ import annotations

import logging
import re
import shutil
import time
from pathlib import Path
from typing import NamedTuple

import sqlalchemy as sa

from ..flows.order import step_agents
from ..models import Agent, Flow, FlowRun, NodeRun, PlanRun
from . import agent_files
from .capabilities import (
    MAX_ATTACHMENTS,
    MAX_UPLOAD_BYTES,
    CapabilityError,
    attachment_hints,
    ensure_upload_directory,
    free_name,
    keep_out_of_git,
    safe_folder,
    safe_name,
    safe_upload_path,
    takes_files,
    upload_root,
)

log = logging.getLogger("syqenza.run_files")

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
    target: Path | None = None
    created = False
    try:
        files = _files_dir(batch)
        await ensure_upload_directory(files)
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
        if parts == [".gitignore"]:      # the folder of the copies has one of its own
            parts = ["gitignore"]
        if len(parts) > 1:              # one directory pick keeps one name
            key = (batch, pick, parts[0])
            if key not in _names:
                top = free_name(files, parts[0], is_dir=True)
                (files / top).mkdir()
                _names[key] = top
            parts[0] = _names[key]
        directory = files.joinpath(*parts[:-1])
        await ensure_upload_directory(directory)
        name = free_name(directory, parts[-1])
        target_path = directory / name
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
        ident = "/".join([*parts[:-1], name])
        return {"batch": batch, "id": ident, "name": name, "size": size,
                "path": f"{DEFAULT_FOLDER}/{label(batch)}/{ident}"}
    except BaseException:
        if created and target is not None:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
        raise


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
    found = {"local": False, "ingest": False, "remote_agents": [], "files": []}
    seen = set() if seen is None else seen
    for node in (graph or {}).get("nodes") or []:
        kind = node.get("kind", "agent")
        if kind == "agent":
            for agent_id in step_agents(node):
                agent = await db.get(Agent, agent_id)
                if agent is None:
                    continue
                if agent.runner_id:
                    found["remote_agents"].append(agent.name)
                else:
                    found["local"] = True
                    found["ingest"] = found["ingest"] or takes_files(agent)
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
                found["files"] += inner["files"] + [
                    ref["path"] for ref in agent_files.clean_refs(flow.files if flow else None)]
    return found


NO_TAKERS = ("no agent of this {what} has \"Attachments\" — the files would reach nobody; "
             "turn it on for an agent")
REMOTE_ONLY = ("every step of this {what} runs on a remote machine — "
               "uploaded files cannot reach it")


async def for_run(db, files: dict | None, graph: dict | None) -> dict | None:
    """The `context["files"]` of a new run of `graph`."""
    chosen = select(files)
    if chosen is None:
        return None
    found = await survey(db, graph)
    if not found["local"]:
        raise RunFilesError(REMOTE_ONLY.format(what="flow"))
    if not found["ingest"]:
        raise RunFilesError(NO_TAKERS.format(what="flow"))
    return chosen


async def for_plan(db, files: dict | None, steps: list | None) -> dict | None:
    """The uploads of a plan run — its steps get them where an agent takes files."""
    chosen = select(files)
    if chosen is None:
        return None
    local = False
    for step in steps or []:
        flow = await db.get(Flow, str((step or {}).get("flow_id") or ""))
        if flow is not None:
            found = await survey(db, flow.graph)
            if found["ingest"]:
                return chosen
            local = local or found["local"]
    raise RunFilesError((NO_TAKERS if local else REMOTE_ONLY).format(what="plan"))


def agent_folder(agent: Agent | None, node: dict | None) -> str | None:
    """The attachments folder of an agent step, or None when it takes none."""
    if not takes_files(agent):
        return None
    ingest = agent.capabilities["ingest"]
    override = ((node or {}).get("capabilities") or {}).get("ingest")
    folder = override.get("folder") if isinstance(override, dict) else ""
    return folder or (ingest.get("folder") if isinstance(ingest, dict) else "") or ""


class Item(NamedTuple):
    """One file to copy for one step."""
    folder: str                  # inside the working directory
    ident: str                   # its path inside that folder
    batch: str = ""              # a Run-window upload: its batch …
    ref: dict | None = None      # … or a stored file of the flow
    named: bool = True           # listed in the prompt


def items(run_files: dict | None, refs: list[dict] | None, agent: Agent | None,
          node: dict | None) -> list[Item]:
    """What one step gets: `agent` None is a script step."""
    if agent is not None and agent_folder(agent, node) is None:
        return []
    folder = safe_folder(agent_folder(agent, node) or "") or DEFAULT_FOLDER
    out: list[Item] = []
    if run_files:
        batch = run_files["batch"]
        out += [Item(f"{DEFAULT_FOLDER}/{label(batch)}", ident, batch, named=False)
                for ident in run_files.get("fields") or []]
        out += [Item(str(Path(folder) / label(batch)), ident, batch)
                for ident in run_files.get("attach") or []]
    out += [Item(str(Path(folder) / ref["batch"][4:]), ref["path"], ref=ref)
            for ref in refs or []]
    return out


def prompt_lines(run_files: dict | None, refs: list[dict] | None, agent: Agent,
                 node: dict) -> list[str]:
    """The `[attachment] …` lines of an agent step."""
    if agent.runner_id:
        return []
    return attachment_hints([
        (f"{item.folder}/{item.ident}",
         f"{item.folder}/{item.ident.split('/')[0]}" if "/" in item.ident else "")
        for item in items(run_files, refs, agent, node) if item.named])


def copy_in(step_items: list[Item], cwd: str) -> tuple[list[str], list[str]]:
    """Copy the files of one step into `cwd`. Already there = left alone (an earlier
    step may have changed it). Returns the flow's files that are there now, and
    notes about what could not be copied."""
    present: list[str] = []
    notes: list[str] = []
    root = Path(cwd).expanduser().resolve()
    for item in step_items:
        try:
            source = (agent_files.source(item.ref) if item.ref
                      else _source(item.batch, item.ident))
            base = (root / item.folder).resolve()
            target = (base / item.ident).resolve()
            if root not in base.parents or base not in target.parents:
                raise RunFilesError(f"the folder leaves the working directory: {item.folder}")
            base.mkdir(parents=True, exist_ok=True)
            keep_out_of_git(base)
            if not target.exists():
                agent_files.copy_file(source, target)
        except (OSError, RunFilesError, agent_files.AgentFilesError) as exc:
            log.warning("run file %s not delivered to %s: %s", item.ident, cwd, exc)
            notes.append(f"[attachment not delivered: {item.ident} — {exc}]")
            continue
        if item.ref:
            present.append(f"{item.folder}/{item.ident}")
    return present, notes


async def flow_refs(db, flow_run: FlowRun | None) -> list[dict]:
    """The files of the run's flow, of the block of a plan that started it, and of the flows
    that called it."""
    refs: list[dict] = []
    seen: set[str] = set()
    while flow_run is not None and flow_run.id not in seen:
        seen.add(flow_run.id)
        flow = await db.get(Flow, flow_run.flow_id)
        refs += agent_files.clean_refs(flow.files if flow else None)
        refs += agent_files.clean_refs((flow_run.context or {}).get("block_files"))
        flow_run = (await db.get(FlowRun, flow_run.parent_run_id)
                    if flow_run.parent_run_id else None)
    return agent_files.clean_refs(refs)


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


async def turn_items(db, turn, agent: Agent | None) -> list[Item]:
    """`items` for a queued turn of a flow node; nothing for a chat turn."""
    flow_run, node = await flow_step(db, turn)
    if flow_run is None or agent is None:
        return []
    return items((flow_run.context or {}).get("files"), await flow_refs(db, flow_run),
                 agent, node)
