"""What one flow step leaves for the next — and work that went to the wrong folder.

A step of a run with its own git copy hands its work on through that copy. Two things are
written down for it: which files the step changed there (the next step is told), and
whether the project's main folder changed while the agent worked. An agent that wrote
there by mistake looks like a success with nothing in it, and the next step starts without
the work; so such a step has to stop, not pass.

The main folder belongs to the user, who may edit it during a run. A change there counts
against the agent only when the turn's own events point at it, or when the engine reports
no events to tell from. Nothing is ever moved or undone here.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa

from ..config import settings
from ..flows.order import flow_edges
from ..models import FlowRun, NodeRun, RunEvent, Turn
from . import worktrees

log = logging.getLogger("syqenza.handover")

MAX_FILES = 200                 # kept with a turn
SHOWN_FILES = 40                # named in a prompt
_READS = {"read", "grep", "glob", "ls", "notebookread", "webfetch", "websearch", "todowrite"}
_EDITS = {"edit", "write", "multiedit", "notebookedit"}


@dataclass
class Watch:
    """The main folder and the copy as they were when a turn of a flow step began."""
    turn_id: str
    root: str
    tree: str
    root_before: dict
    tree_before: dict


async def start(scope, turn_id: str, cwd: str) -> Watch | None:
    """None: a chat, or a run that works in the main folder itself."""
    async with scope() as s:
        turn = await s.get(Turn, turn_id)
        row = await s.get(NodeRun, turn.node_run_id) if turn and turn.node_run_id else None
        run = await s.get(FlowRun, row.flow_run_id) if row else None
        ctx = (run.context or {}) if run else {}
    root = ctx.get("base_root") or ""
    if not ctx.get("worktree_path") or not root or Path(root).resolve() == Path(cwd).resolve():
        return None
    try:
        root = await worktrees.repo_root(root) or root
        return Watch(turn_id, root, cwd, await worktrees.snapshot(root), await worktrees.snapshot(cwd))
    except worktrees.GitError as exc:
        log.warning("turn %s: cannot watch where it writes: %s", turn_id, exc)
        return None


def _own_data(root: str, name: str) -> bool:
    """The app's own folders, which may lie inside the project."""
    path = (Path(root) / name).resolve()
    return any(folder == path or folder in path.parents
               for folder in (settings.data_dir.resolve(), settings.worktrees_dir.resolve(),
                              *map(Path, settings.old_worktrees)))


def blame(events: list[tuple[str, dict]], root: str, tree: str,
          changed: list[str]) -> tuple[list[str], list[str]]:
    """Files changed in the main folder that the agent (surely, probably) wrote."""
    roots = {root, str(Path(root).resolve())}
    here = re.compile("|".join(re.escape(r) + r"(?![\w.-])" for r in sorted(roots, key=len)))
    copies = sorted({tree, str(Path(tree).resolve())}, key=len, reverse=True)
    wrote, pointed, tools = set(), False, False
    for kind, payload in events:
        if kind not in ("tool.call", "file.change"):
            continue
        tools = True
        tool = str(payload.get("tool") or "").lower()
        if tool in _READS:
            continue
        text = json.dumps(payload, ensure_ascii=False)
        for copy_ in copies:
            text = text.replace(copy_, "")
        if not here.search(text):
            continue
        pointed = True
        if kind == "file.change" or tool in _EDITS:
            wrote |= {name for name in changed
                      if any(f'"{r}/{name}"' in text for r in roots)}
    return sorted(wrote), changed if pointed or not tools else []


async def finish(scope, watch: Watch) -> dict:
    """`changed`: files of the copy; `strayed` / `maybe_strayed`: of the main folder."""
    try:
        changed = await worktrees.changed_since(watch.tree, watch.tree_before)
        outside = [name for name in await worktrees.changed_since(watch.root, watch.root_before)
                   if not _own_data(watch.root, name)]
    except worktrees.GitError as exc:
        log.warning("turn %s: cannot tell where it wrote: %s", watch.turn_id, exc)
        return {}
    strayed: list[str] = []
    maybe: list[str] = []
    if outside:
        async with scope() as s:
            events = (await s.execute(sa.select(RunEvent.type, RunEvent.payload).where(
                RunEvent.turn_id == watch.turn_id))).all()
        strayed, maybe = blame([(kind, payload or {}) for kind, payload in events],
                               watch.root, watch.tree, outside)
        log.info("turn %s: %s changed meanwhile (%s by the agent, %s possibly)",
                 watch.turn_id, watch.root, len(strayed), len(maybe))
    return {"root": watch.root, "tree": watch.tree, "changed": changed[:MAX_FILES],
            "strayed": strayed[:MAX_FILES], "maybe_strayed": maybe[:MAX_FILES]}


def together(before: dict, now: dict) -> dict:
    """One report of a turn that was cut off by a restart and went on."""
    if not before or not now:
        return now or before
    return now | {part: sorted({*(before.get(part) or []), *(now.get(part) or [])})[:MAX_FILES]
                  for part in ("changed", "strayed", "maybe_strayed")}


async def _reports(s, turn: Turn) -> list[dict]:
    """Of every turn of this try: a step with a check may need several."""
    rows = (await s.execute(sa.select(Turn.output).where(
        Turn.session_id == turn.session_id, Turn.node_run_id == turn.node_run_id,
        Turn.seq <= turn.seq).order_by(Turn.seq))).scalars()
    return [report for output in rows if (report := (output or {}).get("handover"))]


async def misplaced(scope, turn_id: str) -> str:
    """Why this step must not count as done, or "": its work is in the main folder."""
    async with scope() as s:
        turn = await s.get(Turn, turn_id)
        report = ((turn.output or {}).get("handover") or {}) if turn else {}
        empty = not any(r.get("changed") for r in await _reports(s, turn)) if report else False
    files = report.get("strayed") or (report.get("maybe_strayed") if empty else None)
    if not files:
        return ""
    return (f"the agent changed files in the main folder of the project ({report['root']}) instead of "
            f"its separate copy ({report['tree']}), so the next steps would not get this work: "
            f"{_names(files)}. Nothing there was moved or undone. Take over or undo these "
            "changes, then run the step again.")


def _names(files: list[str], limit: int = SHOWN_FILES) -> str:
    more = f" and {len(files) - limit} more" if len(files) > limit else ""
    return ", ".join(files[:limit]) + more


async def changed_by(s, turn: Turn | None) -> list[str]:
    """Files a step changed in the copy it shares with the run."""
    if turn is None:
        return []
    return sorted({name for report in await _reports(s, turn) for name in report.get("changed") or []})


async def remember(scope, flow_run_id: str, node_key: str, **found) -> None:
    """Keep on the step's row what the next steps are told about its work."""
    async with scope() as s:
        row = (await s.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == flow_run_id, NodeRun.node_key == node_key))).scalars().first()
        if row is not None:
            row.outputs = {**(row.outputs or {}), "handover": found}


async def _before(s, flow_run_id: str, graph: dict, node_key: str) -> list[tuple[str, dict]]:
    """The nearest earlier steps that changed something. One that changed nothing (a check,
    a condition) is looked through to what came before it."""
    rows = {r.node_key: r for r in (await s.execute(sa.select(NodeRun).where(
        NodeRun.flow_run_id == flow_run_id))).scalars()}
    labels = {n.get("key"): n.get("label") or n.get("key") for n in graph.get("nodes") or []}
    sources: dict[str, list[str]] = {}
    for edge in flow_edges(graph):
        sources.setdefault(edge.get("to"), []).append(edge.get("from"))
    found, seen, queue = [], {node_key}, list(sources.get(node_key, []))
    while queue:
        key = queue.pop(0)
        if key in seen:
            continue
        seen.add(key)
        row = rows.get(key)
        work = ((row.outputs or {}).get("handover") or {}) if row and row.status == "succeeded" else {}
        if work.get("files") or work.get("ignored"):
            found.append((labels.get(key) or key, work))
        else:
            queue += sources.get(key, [])
    return found


async def prompt_lines(s, flow_run: FlowRun, graph: dict, node_key: str, workdir: str,
                       remote: bool) -> str:
    """Where the step works and what is there already, for the end of its prompt."""
    lines = ["## Where you work",
             "Your working directory is a separate git copy of the project, made for this run"
             + ("." if remote else f":\n{workdir}"),
             "Work only there: use relative paths" + ("." if remote else ", or absolute ones that begin "
                                                     "with exactly that path.")
             + " Other checkouts of this project, its main folder included, are not part of this "
             "step — changes made there do not reach the next steps and stop the run. "
             "Stay on the branch that is checked out."]
    earlier = await _before(s, flow_run.id, graph, node_key)
    if earlier:
        lines.append("The work of the earlier steps is already in your working directory:")
    for label, work in earlier:
        lines.append(f"- {label}: " + (_names(work.get("files") or []) or "no files to commit"))
        lines += [f"  - commit {c['sha']} {c['subject']}" for c in (work.get("commits") or [])[-10:]]
        if work.get("ignored"):
            lines.append("  - left out, because git ignores them: " + _names(work["ignored"], 15))
    return "\n".join(lines)
