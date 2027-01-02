"""Flow engine: runs a DAG with durable state in the database.

Semantics (deliberately minimal, yet sufficient):
  * a node is ready when ALL of its incoming nodes are in a terminal state
    and at least one incoming edge was "selected" (condition true);
  * if no edge was selected -> the node is skipped;
  * an edge that touches a note is an annotation, not a transition: it is drawn on
    the canvas (dashed, no arrow) but it is invisible here — a note never passes the
    flow on, and an edge *from* a note never makes its target wait for anything;
  * the state of every node lives in the database, so an app restart resumes the flow
    from the first unfinished node;
  * agent nodes of one flow run work in THE SAME working tree — otherwise the
    reviewing agent would not see what the coding agent changed. An isolated
    node (run-level `isolate_agents` or a per-node setting) gets a worktree of
    its own forked from the run's HEAD, and is merged back into the run's tree
    before the node counts as succeeded, so downstream still sees the change.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import copy
import json
import logging
import os
import signal
import time
import uuid
from typing import Any

import sqlalchemy as sa

from ..config import settings
from ..db import session_scope
from ..engines.base import clean_effort
from ..models import (
    Agent,
    ChatSession,
    CommandDef,
    Flow,
    FlowRun,
    Job,
    NodeRun,
    Project,
    Turn,
    utcnow,
)
from ..realtime import bus
from ..sanitize import clean, clean_text
from ..services import (
    commit_msg,
    handover,
    notify_rules,
    pull_requests,
    run_check,
    run_files,
    versions,
    worktrees,
)
from ..services.capabilities import prepare_prompt
from ..services.decide_links import link_for
from ..services.limits import get_limits
from ..services.notifications import notify_soon
from .order import NOT_RUNNABLE, downstream_of, incoming_edges, is_runnable, sccs, step_agents
from .templates import TemplateRenderError, build_context, evaluate_condition, render
from .validate import DEFAULT_ITEMS

log = logging.getLogger("syqenza.flows")

TERMINAL = {"succeeded", "failed", "skipped", "cancelled"}
ACTIVE = {"pending", "running", "waiting"}
# Conditional cycles: a node may run again when a predecessor produced a newer
# execution (see _apply_loop_demands). Per-node executions are capped so a loop
# whose exit condition never turns true stops instead of spinning forever; the
# run-wide cap bounds the total work of a pathological graph.
DEFAULT_MAX_ITERATIONS = 10
MAX_TOTAL_EXECUTIONS = 500
# Kinds that get no node run at all — a note is only drawn (same set as order.py).
WILDCARD_KINDS = NOT_RUNNABLE
# How deep sub-flow calls may nest (a sub-flow inside a sub-flow …). The cap is
# enforced when a child run is spawned, so a graph that slips past validation
# still cannot recurse into the ground.
MAX_SUBFLOW_DEPTH = 3
DEFAULT_TRIES = 5                  # answers of a step that repeats until its check passes


def next_try_prompt(command: str, result: dict) -> str:
    """What the agent is told when the check after its answer did not pass."""
    how = result.get("error") or f"exit code {result.get('exit_code')}"
    output = (result.get("text") or "").strip()[-8000:] or "(it printed nothing)"
    return (f"The check after your work did not pass ({how}):\n\n"
            f"$ {command}\n\n{output}\n\n"
            "Find the cause and fix it. Do not weaken or remove what the check verifies. "
            "The same check runs again when you finish.")


def render_mapping(mapping: dict, context: dict[str, Any]) -> dict:
    """Render every string leaf of a node's `inputs` mapping (D3).

    `templates.render` is string-only; a sub-flow's inputs are a JSON object
    whose values may be templates (`{"order": "{{ nodes.a.output.id }}"}`).
    Non-string leaves (numbers, booleans, lists) pass through untouched.
    """
    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return render(value, context, strict=False)
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value
    return {k: walk(v) for k, v in mapping.items()}


def turn_effort(node: dict) -> str | None:
    """The effort pinned on the node's turn, or None — follow the agent definition.

    A node's `effort` is the editor's choice (`views/effort.js`): absent or
    `"__agent__"` follows the agent, a level pins it on the node, and `""` pins the
    CLI default over the agent's level. The pinned value travels on the Turn so the
    runner and the remote worker honour it without re-reading the graph.
    """
    value = node.get("effort")
    if not isinstance(value, str) or value == "__agent__":
        return None
    if not value:
        return ""
    # a level no CLI knows (a hand-written or imported graph) pins nothing
    return clean_effort(value) or None


def node_isolated(node: dict, ctx: dict) -> bool:
    """Does this agent node get its own worktree? An explicit node setting
    (True/False, from the canvas) wins; otherwise the run's `isolate_agents`."""
    if node.get("isolate") is True:
        return True
    if node.get("isolate") is False:
        return False
    return bool(ctx.get("isolate_agents", False))


class FlowSupervisor:
    """Keeps one asyncio task per active flow run."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task] = {}
        # (flow_run_id, node_key) -> task. The key (not just a set) is what makes a
        # rerun possible: "cancel THAT node and nothing else" needs to find it.
        self._node_tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._stopping = False
        # One lock per run worktree: parallel agent nodes finishing at the same time
        # must merge into it one at a time (child runs share the one of their parent).
        # Several agents of one step report into the same row (see `_run_duel`).
        self._row_lock = asyncio.Lock()
        self._integration_locks: dict[str, asyncio.Lock] = {}
        # One merge lock per repository: two finished runs must not merge
        # into the same target branch at the same time.
        self._merge_locks: dict[str, asyncio.Lock] = {}
        self._admission = asyncio.Lock()
        self._waiting: list[str] = []      # runs being let in, oldest first
        self._relaunch: set[str] = set()   # asked for while the loop was still alive
        self._started_at: float | None = None      # when the app came up, for what it resumes

    def going_down(self) -> None:
        """On the stop signal: from here on a step that fails was cut off (`_set_node`)."""
        self._stopping = True

    def just_started(self, seconds: float = 60) -> bool:
        return self._started_at is not None and time.monotonic() - self._started_at < seconds

    async def start(self) -> None:
        self._started_at = time.monotonic()
        async with session_scope() as s:
            active = (await s.execute(sa.select(FlowRun).where(
                FlowRun.status.in_(("pending", "running")))
                .order_by(FlowRun.created_at))).scalars().all()
            ids = [fr.id for fr in active]
        for flow_run_id in ids:
            log.info("wznawiam flow_run %s", flow_run_id)
            self.launch(flow_run_id)

    async def stop(self) -> None:
        self._stopping = True
        tasks = [*self._tasks.values(), *self._node_tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def cancel_nodes(self, flow_run_id: str, keys) -> list[str]:
        """Stop the node tasks of a run — used by a rerun before it resets their rows.

        Without this the old attempt would keep writing to the rows the new attempt
        has just cleared (it waits for its turn, then sets the status and outputs).
        """
        wanted = set(keys)
        victims = [(key, task) for (run_id, key), task in self._node_tasks.items()
                   if run_id == flow_run_id and key in wanted and not task.done()]
        for _, task in victims:
            task.cancel()
        if victims:
            await asyncio.gather(*(task for _, task in victims), return_exceptions=True)
        return [key for key, _ in victims]

    def launch(self, flow_run_id: str) -> None:
        if flow_run_id in self._tasks and not self._tasks[flow_run_id].done():
            # it may be on its way out (cancel, finish) — look again when it is gone
            self._relaunch.add(flow_run_id)
            return
        task = asyncio.create_task(self._run(flow_run_id), name=f"flow-{flow_run_id}")
        self._tasks[flow_run_id] = task
        task.add_done_callback(lambda done: self._ended(flow_run_id, done))

    def is_busy(self, flow_run_id: str) -> bool:
        """Is anything still being done for this run? It has its final status a moment before
        its result is stored and its changes are merged."""
        task = self._tasks.get(flow_run_id)
        return task is not None and not task.done()

    def _ended(self, flow_run_id: str, task: asyncio.Task) -> None:
        if self._tasks.get(flow_run_id) is task:
            del self._tasks[flow_run_id]
        asked = flow_run_id in self._relaunch
        self._relaunch.discard(flow_run_id)
        if asked and not self._stopping:
            self.launch(flow_run_id)       # returns at once if nothing is left to do

    # ------------------------------------------------------------------ main loop
    async def _run(self, flow_run_id: str) -> None:
        try:
            if not await self._admit(flow_run_id):
                return
            await self._prepare(flow_run_id)
            while not self._stopping:
                async with session_scope() as s:
                    flow_run = await s.get(FlowRun, flow_run_id)
                    if flow_run is None:
                        return
                    if flow_run.status not in ("pending", "running"):
                        if flow_run.status == "cancelled":
                            # A user cancel takes the whole tree down: the child
                            # runs this run spawned would otherwise keep going.
                            # (A shutdown never lands here — `stop()` cancels this
                            # task first, so children are left to resume later.)
                            try:
                                await self._cancel_tree(flow_run_id)
                            except Exception:
                                log.exception("cancel tree failed for %s", flow_run_id)
                            await _drop_waiting_scripts(s, flow_run_id)
                        return
                    flow = await s.get(Flow, flow_run.flow_id)
                    # The launched graph, not today's edit of it: a run whose
                    # definitions were fixed at creation never changes shape.
                    graph = await versions.graph_for_run(s, flow_run, flow)
                    nodes = {n["key"]: n for n in graph.get("nodes", []) if n.get("key")}
                    edges = graph.get("edges", []) or []
                    runs = (await s.execute(sa.select(NodeRun).where(
                        NodeRun.flow_run_id == flow_run_id))).scalars().all()
                    states = {r.node_key: _state(r) for r in runs}
                    queued = flow_run.status == "pending"

                if queued:      # a rerun put the run back in line while this loop lived
                    if await self._admit(flow_run_id):
                        await self._prepare(flow_run_id)
                    continue

                # 1) a loop whose steps have all ended may demand another round. First, so
                # that a loop seen below with nothing left to do really is over.
                if await self._apply_loop_demands(flow_run_id, nodes, edges, states):
                    continue
                busy = any(st["status"] in ACTIVE for st in states.values())
                # 2) schedule newly ready nodes
                started_any = await self._start_ready(flow_run_id, nodes, edges, states)

                if not busy and not started_any:
                    # 3) close the run
                    await self._finish(flow_run_id, states)
                    return
                await asyncio.sleep(0.6)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("flow_run %s crashed", flow_run_id)
            await self._fail(flow_run_id, f"{type(exc).__name__}: {exc}")

    async def _admit(self, flow_run_id: str) -> bool:
        """Hold a new run as `pending` while the limit of running flows is reached.

        Sub-flows never wait: their parent holds a place and waits for them. Runs
        are let in oldest first. False = cancelled, deleted or already finished.
        """
        self._waiting.append(flow_run_id)
        try:
            while not self._stopping:
                async with self._admission, session_scope() as s:
                    run = await s.get(FlowRun, flow_run_id)
                    if run is None or run.status not in ("pending", "running"):
                        return False               # nothing to drive
                    if run.status == "running" or run.parent_run_id:
                        return True
                    limit = (await get_limits(s)).max_flows
                    if not limit:
                        return True
                    if self._waiting[0] == flow_run_id and await _running_flows(s) < limit:
                        run.status = "running"             # counted from now on
                        run.started_at = utcnow()          # the wait is not run time
                        return True
                await asyncio.sleep(0.6)
            return False
        finally:
            self._waiting.remove(flow_run_id)

    async def waiting_reason(self, db, run: FlowRun) -> str:
        """Why a `pending` run has not started ("" = it is about to)."""
        if run.status != "pending" or run.parent_run_id:
            return ""
        limit = (await get_limits(db)).max_flows
        running = await _running_flows(db) if limit else 0
        if not limit or running < limit:
            return ""
        return (f"the limit of running flows is reached ({running} of {limit}) — "
                "this run starts when another one finishes")

    async def _prepare(self, flow_run_id: str) -> None:
        """Creates node_run records and (optionally) one shared worktree for the flow."""
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            if flow_run is None:
                return
            flow = await s.get(Flow, flow_run.flow_id)
            graph = await versions.graph_for_run(s, flow_run, flow)
            nodes = [n for n in graph.get("nodes", []) if n.get("key")]
            existing = {r.node_key for r in (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == flow_run_id))).scalars().all()}
            for node in nodes:
                if node["key"] in existing or node.get("kind") in WILDCARD_KINDS:
                    continue
                s.add(NodeRun(flow_run_id=flow_run_id, node_key=node["key"],
                              kind=node.get("kind", "agent"), status="pending"))
            if flow_run.status == "pending":
                flow_run.status = "running"
            if flow_run.started_at is None:
                flow_run.started_at = utcnow()

            # Flow without a project: fall back to the project of the first agent in the graph,
            # otherwise the agents would have nowhere to work.
            if not flow_run.project_id:
                for node in nodes:
                    if node.get("kind") == "agent" and node.get("agent_id"):
                        agent = await s.get(Agent, node["agent_id"])
                        if agent and agent.project_id:
                            flow_run.project_id = agent.project_id
                            break

            # shared working tree for the whole run
            ctx = dict(flow_run.context or {})
            if not ctx.get("worktree_path") and flow_run.project_id:
                project = await s.get(Project, flow_run.project_id)
                # A run worktree is needed when the run asks for one, when any
                # agent node is isolated, or when the run isolates its agents.
                isolate = bool(ctx.get("isolate", False)) or bool(ctx.get("isolate_agents", False)) \
                    or any(n.get("kind") == "agent" and (n.get("isolate") is True or n.get("rivals"))
                           for n in nodes)
                if project and isolate and await worktrees.is_git_repo(project.root_path):
                    # The run forks from its target branch (default: current HEAD)
                    # and merges back into the same branch — never silently into
                    # whatever happens to be checked out.
                    target = (ctx.get("target_branch") or "").strip()
                    base_ref = target or "HEAD"
                    base_commit = None
                    prep_error = ""
                    if target:
                        # A target that does not exist yet is created from
                        # HEAD (as a manual merge does) instead of degrading
                        # the run to the shared checkout.
                        try:
                            await worktrees.ensure_target_branch(
                                project.root_path, target, base_ref="HEAD")
                            base_commit = await worktrees.resolve_ref(
                                project.root_path, base_ref)
                        except worktrees.GitError as exc:
                            prep_error = str(exc)
                    if target and not base_commit:
                        ctx["worktree_error"] = prep_error or f"no such branch: {target}"
                    else:
                        try:
                            wt = await worktrees.create_worktree(
                                project.root_path, flow_run_id, prefix="flow",
                                base_ref=base_ref)
                            ctx["worktree_path"] = wt.path
                            ctx["worktree_branch"] = wt.branch
                            ctx["base_root"] = project.root_path
                            # Where the copy began: what the run changed is counted from
                            # here, also when a step has committed on the way.
                            ctx["fork_commit"] = await worktrees.resolve_ref(wt.path, "HEAD")
                            if target:
                                ctx["target_branch"] = target
                                ctx["base_commit"] = base_commit
                        except worktrees.GitError as exc:
                            ctx["worktree_error"] = str(exc)
                if project:
                    ctx.setdefault("base_root", project.root_path)
            if not flow_run.project_id and settings.global_workdir \
                    and not ctx.get("worktree_path"):
                # Project-less (global) run: the configured default working
                # directory is the run's base — agent nodes work there and
                # script nodes stop falling back to a per-run scratch dir.
                ctx.setdefault("base_root", settings.global_workdir)
            flow_run.context = ctx
            await s.flush()

    async def _start_ready(self, flow_run_id: str, nodes: dict[str, dict],
                           edges: list[dict], states: dict[str, dict]) -> bool:
        started = False
        waiting: list[tuple[str, dict]] = []       # steps that now ask a human
        broken: list[NodeRun] = []                 # steps that failed without having started
        to_run: list[dict] = []                    # steps that get a task of their own
        groups = _cycle_groups(nodes, edges)
        entries = _cycle_entries(nodes, edges, groups)
        now = utcnow()      # one stamp for all: steps started together saw no result of each other
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            if flow_run is None:
                return False
            context = build_context(flow_run.inputs or {}, states,
                                    {"id": flow_run.id, "status": flow_run.status})
            for key, state in states.items():
                node = nodes.get(key)
                if node is None:
                    continue
                # Restart recovery for the two kinds that own a child run: the
                # node row still says "running" but the task died with the old
                # process — reattach to the child instead of waiting forever.
                if (state["status"] == "running"
                        and node.get("kind") in ("subflow", "foreach")
                        and (flow_run_id, key) not in self._node_tasks):
                    node = dict(node)
                    node["_context"] = context
                    node["_flow_run_id"] = flow_run_id
                    node["_node_run_id"] = state["node_run_id"]
                    node["_reattach"] = True
                    to_run.append(node)
                    started = True
                    continue
                # The same for an agent whose answer still has to be checked or merged.
                if (state["status"] == "running" and node.get("kind") == "agent"
                        and (state["outputs"] or {}).get("held")
                        and (flow_run_id, key) not in self._node_tasks):
                    row = await s.get(NodeRun, state["node_run_id"], populate_existing=True)
                    if row is None or row.status != "running":
                        continue
                    if (row.outputs or {}).get("duel"):
                        self._watch(flow_run_id, key, self._follow_duel(row.id, flow_run_id))
                    elif row.turn_id:
                        self.follow(flow_run_id, key, row.id, row.turn_id)
                    continue
                # A step that was at work when the app went down, with nothing to take up again:
                # a script, a pull request, an agent that had not got its task yet.
                if state["status"] == "running" and (flow_run_id, key) not in self._node_tasks:
                    row = await s.get(NodeRun, state["node_run_id"], populate_existing=True)
                    if row is not None and row.status == "running" and not row.turn_id \
                            and not (row.outputs or {}).get("duel"):
                        log.info("flow_run %s: %s starts again after a restart", flow_run_id, key)
                        row.status = "pending"
                        row.started_at = None
                        row.attempt = max(0, row.attempt - 1)
                        started = True
                    continue
                if state["status"] != "pending":
                    continue
                incoming = incoming_edges(nodes, edges, key)
                ignore = _cycle_ignore(key, states, entries)
                ready, skip, error = _readiness(incoming, states, context,
                                                str(node.get("join") or "all"), ignore,
                                                _open_loops(key, incoming, states, groups))
                if error:
                    node_run = await _get_node_run(s, flow_run_id, key)
                    if node_run:
                        node_run.status = "failed"
                        node_run.error = error
                        node_run.finished_at = now
                        broken.append(node_run)
                    started = True
                    continue
                if skip:
                    node_run = await _get_node_run(s, flow_run_id, key)
                    if node_run:
                        node_run.status = "skipped"
                        node_run.finished_at = now
                        node_run.outputs = {"reason": "no incoming edge was selected"}
                    started = True
                    continue
                if not ready:
                    continue
                node_run = await _get_node_run(s, flow_run_id, key)
                if node_run is None or node_run.status != "pending":    # left out just now
                    continue
                node_run.attempt += 1
                node = dict(node)
                node["_context"] = context
                node["_flow_run_id"] = flow_run_id
                node["_node_run_id"] = node_run.id
                node["_attempt"] = node_run.attempt
                if node.get("kind") == "approval":
                    node_run.status = "waiting"
                    node_run.started_at = now
                    started = True
                    await bus.publish(f"flow:{flow_run_id}", {
                        "kind": "node.waiting", "node": key, "message": node.get("message", "")})
                    waiting.append((node_run.id, node))
                    continue
                node_run.status = "running"
                node_run.started_at = now
                to_run.append(node)
                started = True
            # The first steps of a run: now it really starts. Told once, so a restart of the
            # app is silent; `apply_rerun` asks for it again with False.
            first = False
            if to_run or waiting:
                told = (flow_run.context or {}).get("start_told")
                if not told:
                    flow_run.context = {**(flow_run.context or {}), "start_told": True}
                    first = told is False or all(
                        st["status"] == "pending" for st in states.values())
        if first:
            notify_rules.run_started(flow_run_id)
        for node_run in broken:
            notify_rules.step_ended(flow_run_id, node_run)
        for node in to_run:
            if "_attempt" in node:                 # not one taken up again after a restart
                notify_rules.step_started(flow_run_id, node, node["_attempt"])
        # Past the commit: a quick step may end before "running" is saved, and that save
        # would then overwrite its result — the run would wait for the step forever.
        for node in to_run:
            slot = (flow_run_id, node["key"])
            task = asyncio.create_task(self._run_node(node))
            self._node_tasks[slot] = task
            task.add_done_callback(lambda _t, s=slot: self._node_tasks.pop(s, None))
        # Past the commit too: whoever opens the link must find the step already waiting.
        for node_run_id, node in waiting:
            await self._ask_human(flow_run_id, node_run_id, node.get("label") or node["key"],
                                  node.get("message") or "", link_for("gate", node_run_id),
                                  node=node, buttons=[
                                      {"label": "Approve", "decision": "yes"},
                                      {"label": "Reject", "decision": "no"}])
        return started

    @staticmethod
    async def _ask_human(flow_run_id: str, node_run_id: str, label: str, message: str,
                         link: str, *, node: dict | None = None,
                         buttons: list[dict] | None = None) -> None:
        async with session_scope() as s:
            run = await s.get(FlowRun, flow_run_id)
            flow = await s.get(Flow, run.flow_id) if run else None
        notify_soon("approval.pending", f"{flow.name if flow else 'Flow'}: {label}",
                    {"flow_run_id": flow_run_id, "flow_id": flow.id if flow else None,
                     "node_run_id": node_run_id, "message": message[:300]}, link,
                    channels=await notify_rules.decision_channels(flow_run_id=flow_run_id, node=node),
                    app_link=f"{settings.base_url}/#/runs/{flow_run_id}", buttons=buttons)

    async def _run_node(self, node: dict) -> None:
        flow_run_id = node["_flow_run_id"]
        node_run_id = node["_node_run_id"]
        key = node["key"]
        kind = node.get("kind", "agent")
        try:
            await bus.publish(f"flow:{flow_run_id}", {"kind": "node.started", "node": key})
            if kind == "agent":
                await self._run_agent_node(node)
            elif kind == "script":
                await self._run_script_node(node)
            elif kind == "subflow":
                await self._run_subflow_node(node)
            elif kind == "foreach":
                await self._run_foreach_node(node)
            elif kind == "decision":
                await self._run_decision_node(node)
            elif kind == "pull_request":
                await self._run_pull_request_node(node)
            else:
                await self._set_node(node_run_id, flow_run_id, "succeeded",
                                     outputs={"text": f"skipped unknown node kind: {kind}"})
        except Exception as exc:
            log.exception("node %s crashed", key)
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ nodes
    async def _run_pull_request_node(self, node: dict) -> None:
        """Push the branch of the run and open a pull request for it."""
        title = render(node.get("message") or "", node.get("_context") or {}, strict=False)
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, node["_flow_run_id"])
            tree = ((flow_run.context or {}).get("worktree_path") or "") if flow_run else ""
        lock = self._integration_locks.setdefault(tree, asyncio.Lock())
        try:
            async with lock:            # it commits what the run has: no merge meanwhile
                done = await pull_requests.create(session_scope, node["_flow_run_id"], title=title,
                                                  draft=bool(node.get("draft")))
        except worktrees.GitError as exc:
            await self._set_node(node["_node_run_id"], node["_flow_run_id"], "failed",
                                 error=str(exc))
            return
        text = done["url"] or f"The branch {done['branch']} is on {done['remote']}."
        if not done["created"] and done["url"]:
            text = f"The branch is pushed. Open the pull request here: {text}"
        if done["note"]:
            text += f"\n\n({done['note']})"
        await self._set_node(node["_node_run_id"], node["_flow_run_id"], "succeeded",
                             outputs={"text": text, "structured": done})

    async def _run_decision_node(self, node: dict) -> None:
        """Pick the first matching case (in order) — the verdict routes the edges.

        No agent, no turn: the cases are condition expressions over the same
        context the edges see. No match -> verdict None; a "default" edge (if
        one exists) is the one taken then (see _readiness).
        """
        flow_run_id = node["_flow_run_id"]
        node_run_id = node["_node_run_id"]
        context = node.get("_context") or {}
        verdict = None
        for index, case in enumerate(node.get("cases") or []):
            if not isinstance(case, dict):
                continue
            try:
                matched = evaluate_condition(str(case.get("when") or "false"), context)
            except ValueError as exc:
                await self._set_node(node_run_id, flow_run_id, "failed", error=str(exc))
                return
            if matched:
                verdict = str(case.get("label") or f"case{index + 1}")
                break
        await self._set_node(node_run_id, flow_run_id, "succeeded", outputs={
            "verdict": verdict, "structured": {"verdict": verdict},
            "text": verdict or ""})

    async def _agent_of_step(self, s, flow_run: FlowRun, agent_id: str) -> tuple[Any, str | None]:
        """(agent, version id) as the run was launched with; ValueError says why not."""
        agent = await s.get(Agent, agent_id or "")
        if agent is None:
            raise ValueError("node has no agent assigned")
        # The definition this run was launched with: prompts and capabilities
        # bind from the snapshot, never the live agent.
        agent, version_id = await versions.agent_for_run(s, flow_run, agent)
        if agent is None:
            raise ValueError("node has no agent assigned")
        if agent.project_id and flow_run.project_id and agent.project_id != flow_run.project_id:
            # the agent is bound to another project — never run it here
            raise ValueError("the agent belongs to another project")
        return agent, version_id

    @staticmethod
    async def _own_copy(ctx: dict, node_run_id: str, tag: str) -> tuple[Any, str]:
        """(worktree, base commit): a worktree of the step's own, forked from the run's
        current HEAD. No run worktree (not a git repo, creation failed) is a hard error —
        silently sharing the directory would defeat the isolation."""
        run_wt = ctx.get("worktree_path") or ""
        base = await worktrees.resolve_ref(run_wt, "HEAD") if run_wt else None
        if not run_wt or not base:
            raise ValueError("isolated node needs a run worktree, but the run has "
                             f"none ({ctx.get('worktree_error') or 'not a git repository'})")
        repo = ctx.get("base_root") or run_wt

        def place(name: str) -> dict:
            return {"branch": f"node/{node_run_id}-{name}",
                    "dest": settings.worktrees_dir / f"node-{node_run_id[:8]}-{name}"}
        try:
            # A step run again counts its tries from the start: never on top of a copy whose
            # work did not get into the run.
            name, again = tag, 1
            while await worktrees.holds_unmerged_work(repo, base=base, **place(name)):
                again += 1
                name = f"r{again}-{tag}"
            return await worktrees.create_worktree(
                repo, node_run_id, base_ref=base, prefix="node", **place(name)), base
        except worktrees.GitError as exc:
            raise ValueError(f"could not create the node's worktree: {exc}") from exc

    async def _commit_run_tree(self, flow_run_id: str, run_wt: str) -> None:
        """Commit what steps without a copy of their own left in the run's worktree, so a
        copy made from it has that work and a merge into it can start. The caller holds
        the lock of the worktree."""
        if (await worktrees.is_clean(run_wt))[0] or await worktrees.merge_in_progress(run_wt):
            return
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            flow = await s.get(Flow, flow_run.flow_id) if flow_run and flow_run.flow_id else None
            project = await s.get(Project, flow_run.project_id) \
                if flow_run and flow_run.project_id else None
            message, author = await commit_msg.build_worktree_commit(
                s, repo=((flow_run.context or {}).get("base_root") if flow_run else "") or run_wt,
                project=project, worktree=run_wt, flow_name=flow.name if flow else "",
                node_label=f"run {flow_run_id[:8]}", node_key="run", run_id=flow_run_id)
        await worktrees.commit_all(run_wt, message, author=author)

    async def _ready_to_copy(self, flow_run_id: str) -> None:
        """Before a step gets its own copy: everything done so far is committed."""
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            run_wt = ((flow_run.context or {}).get("worktree_path") or "") if flow_run else ""
        if not run_wt or not os.path.isdir(run_wt):
            return                      # `_own_copy` says what is wrong
        async with self._integration_locks.setdefault(run_wt, asyncio.Lock()):
            try:
                await self._commit_run_tree(flow_run_id, run_wt)
            except worktrees.GitError as exc:
                raise ValueError("the work of the earlier steps could not be committed, so this "
                                 f"step would not see it: {exc}") from exc

    async def _open_answer(self, s, flow_run: FlowRun, node: dict, agent, version_id: str | None,
                           workdir: str, copy_) -> Turn:
        """The chat of a step and its first message, not queued yet. A broken template or
        capability raises ValueError (TemplateRenderError / CapabilityError)."""
        ctx = flow_run.context or {}
        context = node["_context"]
        session = ChatSession(
            agent_id=agent.id,
            project_id=flow_run.project_id,
            workspace_id=None,
            title=f"flow {flow_run.id[:8]} / {node['key']}",
            origin="flow",
            isolate_worktree=False,           # the runner just uses `working_dir`
            working_dir=workdir,
        )
        # Queue time — the same rules as POST /api/sessions/{id}/turns,
        # with the node's capability fields as per-run overrides: review
        # diff, [[KEY]] binding, then render(..., strict=False) — a missing
        # variable does not kill the node (typos in node keys are caught by
        # graph validation) — and the sections appended last.
        overrides = node.get("capabilities")
        overrides = dict(overrides) if isinstance(overrides, dict) else {}
        # [[KEY]] values typed in the Run window, for this run only.
        typed = (ctx.get("vars") or {}).get(run_check.step_id(flow_run.flow_id, node["key"]))
        if typed:
            overrides["vars"] = {**(overrides.get("vars") or {}), **typed}
        prepared = await prepare_prompt(
            s, session, agent, node.get("prompt") or "",
            overrides=overrides,
            node_schema=node.get("output_schema"),
            render_fn=lambda text: render(text, context, strict=False),
            empty_is_missing=True)
        attached = run_files.prompt_lines(
            ctx.get("files"), await run_files.flow_refs(s, flow_run), agent, node)
        prompt = prepared.prompt
        if attached:
            prompt = prompt.rstrip() + "\n\n" + "\n".join(attached)
        if ctx.get("worktree_path"):
            graph = await versions.graph_for_run(s, flow_run, await s.get(Flow, flow_run.flow_id))
            prompt = prompt.rstrip() + "\n\n" + await handover.prompt_lines(
                s, flow_run, graph or {}, node["key"], workdir, bool(agent.runner_id))
        s.add(session)
        await s.flush()
        turn = Turn(session_id=session.id, seq=1, prompt=prompt,
                    status="queued", node_run_id=node["_node_run_id"],
                    effort=turn_effort(node), agent_version_id=version_id,
                    output_schema=prepared.schema, role_prompts=prepared.role)
        if copy_ is not None:
            # Remembered on the turn so `_follow_turn` can integrate the
            # node's worktree even after a restart or a chat retry.
            turn.worktree_path = copy_.path
            turn.worktree_branch = copy_.branch
            turn.output = {"base_root": ctx.get("worktree_path") or ""}
        s.add(turn)
        await s.flush()
        return turn

    async def _run_agent_node(self, node: dict) -> None:
        from ..runner import runner  # local import: avoids a cycle

        flow_run_id = node["_flow_run_id"]
        node_run_id = node["_node_run_id"]
        if node.get("rivals"):
            await self._run_duel(node)
            return
        try:
            async with session_scope() as s:
                flow_run = await s.get(FlowRun, flow_run_id)
                own_copy = node_isolated(node, flow_run.context or {})
            if own_copy:
                await self._ready_to_copy(flow_run_id)
            async with session_scope() as s:
                flow_run = await s.get(FlowRun, flow_run_id)
                agent, version_id = await self._agent_of_step(s, flow_run, node.get("agent_id"))
                ctx = flow_run.context or {}
                workdir = ctx.get("worktree_path") or ctx.get("base_root") or ""
                agent_wt = None
                if own_copy:
                    # The node gets a worktree of its own; `_follow_turn` merges it back
                    # into the run's worktree before the node counts as succeeded.
                    row = await s.get(NodeRun, node_run_id)
                    agent_wt, _ = await self._own_copy(ctx, node_run_id,
                                                       str(row.attempt if row else 1))
                    workdir = agent_wt.path
                turn = await self._open_answer(s, flow_run, node, agent, version_id,
                                               workdir, agent_wt)
                turn_id = turn.id
                node_run = await s.get(NodeRun, node_run_id)
                if node_run:
                    node_run.session_id = turn.session_id
                    node_run.turn_id = turn_id
                    # in a run with its own worktree: until it is clear the work is there
                    held = bool(ctx.get("worktree_path")) or bool((node.get("until") or "").strip())
                    node_run.outputs = {**(node_run.outputs or {}), "prompt": turn.prompt[:20000],
                                        **({"held": True} if held else {})}
        except ValueError as exc:      # also a broken template or capability
            await self._set_node(node_run_id, flow_run_id, "failed", error=str(exc))
            return
        await bus.publish(f"flow:{flow_run_id}", {
            "kind": "node.turn", "node": node["key"], "turn_id": turn_id})
        await runner.enqueue_turn(turn_id, priority=50)
        await self._follow_turn(node_run_id, flow_run_id, turn_id)

    # ------------------------------------------------ one step, several agents
    async def _run_duel(self, node: dict) -> None:
        """The same step by several agents, each on its own copy and in its own chat.

        The row keeps no `turn_id` until one is chosen, so no single answer settles it;
        the state of each lives in `outputs["duel"]["entries"]`, which is also what a
        restart picks up from.
        """
        flow_run_id, node_run_id = node["_flow_run_id"], node["_node_run_id"]
        copies: list[str] = []
        ctx: dict = {}
        try:
            await self._ready_to_copy(flow_run_id)
            async with session_scope() as s:
                flow_run = await s.get(FlowRun, flow_run_id)
                row = await s.get(NodeRun, node_run_id)
                ctx = flow_run.context or {}
                entries, base, prompt = [], "", ""
                for index, agent_id in enumerate(step_agents(node)):
                    agent, version_id = await self._agent_of_step(s, flow_run, agent_id)
                    own, base = await self._own_copy(ctx, node_run_id, f"{row.attempt}-{index + 1}")
                    copies.append(own.path)
                    turn = await self._open_answer(s, flow_run, node, agent, version_id,
                                                   own.path, own)
                    self._queue(s, turn.id)
                    prompt = prompt or turn.prompt
                    entries.append({"agent_id": agent.id, "name": agent.name,
                                    "emoji": agent.emoji, "turn_id": turn.id,
                                    "session_id": turn.session_id, "path": own.path,
                                    "branch": own.branch, "status": "running"})
                row.turn_id = row.session_id = None
                row.outputs = {"held": True, "prompt": prompt[:20000],
                               "duel": {"base": base, "entries": entries}}
        except ValueError as exc:
            for path in copies:                # nothing worked in them yet
                with contextlib.suppress(Exception):
                    await worktrees.remove_worktree(ctx.get("base_root") or path, path)
            await self._set_node(node_run_id, flow_run_id, "failed", error=str(exc))
            return
        await bus.publish(f"flow:{flow_run_id}", {"kind": "node.turn", "node": node["key"]})
        await self._follow_duel(node_run_id, flow_run_id)

    @staticmethod
    def _queue(s, turn_id: str) -> None:
        """In the transaction that saves the turn: an app stopped in between would leave
        a message that nothing ever sends."""
        s.add(Job(kind="turn", ref_id=turn_id, priority=50, state="queued"))

    async def _entry(self, node_run_id: str, slot: int, **changes) -> dict:
        """One agent's state in a duel, after writing `changes` to it."""
        async with self._row_lock, session_scope() as s:
            row = await s.get(NodeRun, node_run_id)
            outputs = copy.deepcopy(row.outputs or {}) if row else {}
            entries = (outputs.get("duel") or {}).get("entries") or []
            if slot >= len(entries):
                return {"status": "failed"}          # the step was run again meanwhile
            if changes:
                entries[slot].update(changes)
                row.outputs = clean(outputs)
            return entries[slot]

    async def _follow_rival(self, node_run_id: str, flow_run_id: str, slot: int) -> None:
        """One agent of a duel until its answer passed the check, or it dropped out."""
        entry = await self._entry(node_run_id, slot)
        while entry["status"] == "running":
            status = await self._await_turn(entry["turn_id"])
            if status != "succeeded":
                verdict, why = "failed", f"the agent ended with: {status}"
            elif why := await handover.misplaced(session_scope, entry["turn_id"]):
                verdict = "failed"
            else:
                verdict, why = await self._check_answer(
                    node_run_id, flow_run_id, entry["turn_id"], slot)
            if verdict == "stale":
                return
            if verdict == "again":
                entry = await self._entry(node_run_id, slot)
                continue
            changes = {"status": "ok" if verdict == "ok" else "failed", "error": why}
            async with session_scope() as s:
                row = await s.get(NodeRun, node_run_id)
                turn = await s.get(Turn, entry["turn_id"])
                base = ((row.outputs or {}).get("duel") or {}).get("base") if row else ""
                changes["text"] = ((turn.result_text or "") if turn else "")[:20000]
            # Committed on its branch now: the choice is made on what is really there, and
            # the answers that lose stay on their branches after the copies are removed.
            try:
                message, author = await self._step_commit(
                    flow_run_id, (row.node_key if row else "") or "",
                    entry["path"], agent_name=entry.get("name") or "",
                    summary=changes.get("text") or "")
                await worktrees.commit_all(entry["path"], message, author=author)
                await worktrees.keep_on_branch(entry["path"], entry["branch"])
                changes["diff_stat"] = await worktrees.diff_stat(entry["path"], base or "HEAD")
            except worktrees.GitError as exc:       # its work would be lost if it was chosen
                changes.update(status="failed", error=changes["error"] or str(exc))
            entry = await self._entry(node_run_id, slot, **changes)
            await bus.publish(f"flow:{flow_run_id}", {"kind": "node.answer", "node_run_id": node_run_id})

    async def _follow_duel(self, node_run_id: str, flow_run_id: str) -> None:
        async with session_scope() as s:
            row = await s.get(NodeRun, node_run_id)
            duel = ((row.outputs or {}).get("duel") or {}) if row else {}
            key = row.node_key if row else ""
        if duel.get("winner") is None:
            await asyncio.gather(*(self._follow_rival(node_run_id, flow_run_id, slot)
                                   for slot in range(len(duel.get("entries") or []))))
            async with self._row_lock, session_scope() as s:
                row = await s.get(NodeRun, node_run_id)
                duel = copy.deepcopy((row.outputs or {}).get("duel") or {}) if row else {}
                entries = duel.get("entries") or []
                good = [n for n, entry in enumerate(entries) if entry["status"] == "ok"]
                if not entries or row.status != "running" \
                        or any(e["status"] == "running" for e in entries):
                    return                           # stopped, or run again from here
                if len(good) == 1:
                    row.outputs = {**row.outputs, "duel": {**duel, "winner": good[0]}}
                elif good:
                    row.status = "waiting"
            if not good:
                await self._set_node(node_run_id, flow_run_id, "failed", error="; ".join(
                    f"{e['name']}: {e.get('error') or 'failed'}" for e in entries))
                return
            if len(good) > 1:
                await bus.publish(f"flow:{flow_run_id}", {
                    "kind": "node.waiting", "node": key, "message": "choose an answer"})
                await self._ask_human(flow_run_id, node_run_id, key,
                                      f"{len(good)} answers are ready — choose the best one.",
                                      f"{settings.base_url}/#/runs/{flow_run_id}")
                return
        await self._take_winner(node_run_id, flow_run_id)

    def settle_duel(self, flow_run_id: str, node_key: str, node_run_id: str) -> None:
        """Go on with the answer a human chose (`duel.winner` is saved already)."""
        self._watch(flow_run_id, node_key, self._take_winner(node_run_id, flow_run_id))

    async def _take_winner(self, node_run_id: str, flow_run_id: str) -> None:
        async with session_scope() as s:
            row = await s.get(NodeRun, node_run_id)
            flow_run = await s.get(FlowRun, flow_run_id)
            duel = ((row.outputs or {}).get("duel") or {}) if row else {}
            if duel.get("winner") is None or flow_run is None:
                return
            entry = duel["entries"][duel["winner"]]
            losers = [e for e in duel["entries"] if e is not entry]
            turn = await s.get(Turn, entry["turn_id"])
            row.turn_id, row.session_id = entry["turn_id"], entry["session_id"]
            row.outputs = clean({
                **row.outputs, "text": (turn.result_text if turn else "")[:20000],
                "structured": (turn.output or {}).get("structured") if turn else None,
                **({"until": entry["until"]} if entry.get("until") else {})})
            ctx = flow_run.context or {}
            run_wt, base_root, key = ctx.get("worktree_path"), ctx.get("base_root"), row.node_key
        await self._merge_and_finish(node_run_id, flow_run_id, key, entry["path"],
                                     entry["branch"], run_wt, base_root)
        for loser in losers:
            with contextlib.suppress(Exception):     # its work stays on its branch
                await worktrees.remove_worktree(base_root or run_wt, loser["path"])

    async def retry_pending_integrations(self, flow_run_id: str) -> None:
        """Re-attempt nodes parked as `pending_merge` after a manual merge.

        When two parallel nodes conflict, the first merge stays open for a
        human and the second never started. Once the first conflict is
        completed or aborted, retry the pending ones against the now-clean
        run worktree.
        """
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            base_root = (flow_run.context or {}).get("base_root") if flow_run else None
            rows = (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == flow_run_id,
                NodeRun.status == "waiting"))).scalars().all()
            pending = []
            for row in rows:
                marker = (row.outputs or {}).get("merge_conflict") or {}
                if marker.get("pending_merge") and marker.get("agent_path") \
                        and marker.get("agent_branch") and marker.get("base_root"):
                    pending.append((row.id, row.node_key, marker))
        for node_run_id, node_key, marker in pending:
            status, error, files = await self._integrate_agent(
                flow_run_id, node_key, marker["agent_path"],
                marker["agent_branch"], marker["base_root"], base_root)
            async with session_scope() as s:
                node_run = await s.get(NodeRun, node_run_id)
                if node_run is None or node_run.status != "waiting":
                    continue
                outputs = dict(node_run.outputs or {})
                if status == "ok":
                    outputs.pop("merge_conflict", None)
                    node_run.outputs = clean(outputs)
                    node_run.status = "succeeded"
                    node_run.error = ""
                    if node_run.finished_at is None:
                        node_run.finished_at = utcnow()
                elif status in ("conflict", "pending"):
                    outputs["merge_conflict"] = {
                        **marker, "files": list(files or []),
                        "pending_merge": status == "pending"}
                    node_run.outputs = clean(outputs)
                    node_run.error = clean_text(error or "merge conflict", 4000)
                else:
                    outputs.pop("merge_conflict", None)
                    node_run.outputs = clean(outputs)
                    node_run.status = "failed"
                    node_run.error = clean_text(f"integration failed: {error}", 4000)
                    if node_run.finished_at is None:
                        node_run.finished_at = utcnow()
            await bus.publish(f"flow:{flow_run_id}", {
                "kind": "node.finished" if status in ("ok", "error")
                else "node.waiting", "node_run_id": node_run_id,
                "status": "succeeded" if status == "ok"
                else "failed" if status == "error" else "waiting"})
            if status in ("ok", "error"):
                notify_rules.step_ended(flow_run_id, node_run)

    def follow(self, flow_run_id: str, node_key: str, node_run_id: str,
               turn_id: str) -> None:
        """Watch a node's turn that was queued again (the chat's "Retry").

        `_finalize` reports a turn that ran, but not one stopped while still
        queued — without a watcher the node would stay `running` for good.
        """
        self._watch(flow_run_id, node_key, self._follow_turn(node_run_id, flow_run_id, turn_id))

    def _watch(self, flow_run_id: str, node_key: str, work) -> None:
        """One task per step: the loop of the run and a click may both want to start it."""
        slot = (flow_run_id, node_key)
        running = self._node_tasks.get(slot)
        if running is not None and not running.done():
            work.close()
            return
        task = asyncio.create_task(work)
        self._node_tasks[slot] = task
        task.add_done_callback(lambda t: self._node_tasks.get(slot) is t
                               and self._node_tasks.pop(slot))

    async def _check_answer(self, node_run_id: str, flow_run_id: str, turn_id: str,
                            slot: int | None = None) -> tuple[str, str]:
        """Run the check of a step that repeats until it passes (`until`).

        Returns ("ok", "") when there is no check or it passed, ("again", <id of the next
        turn>) when the agent got the output back to fix it, ("failed", why) when the
        tries are used up. The next try is another message in the same chat, so the
        agent knows what it did before. An own copy is checked before it is merged.
        `slot` is the agent's place in a duel: its tries are counted there.
        """
        def mine(outputs: dict) -> dict:
            if slot is None:
                return outputs
            entries = (outputs.get("duel") or {}).get("entries") or []
            return entries[slot] if slot < len(entries) else {}

        async with session_scope() as s:
            node_run = await s.get(NodeRun, node_run_id)
            flow_run = await s.get(FlowRun, flow_run_id)
            turn = await s.get(Turn, turn_id)
            if node_run is None or flow_run is None or turn is None:
                return "ok", ""
            graph = await versions.graph_for_run(
                s, flow_run, await s.get(Flow, flow_run.flow_id))
            node = next((n for n in (graph or {}).get("nodes") or []
                         if n.get("key") == node_run.node_key), {})
            command = (node.get("until") or "").strip()
            if not command:
                return "ok", ""
            session = await s.get(ChatSession, turn.session_id)
            agent = await s.get(Agent, session.agent_id) if session else None
            tries = int((mine(node_run.outputs or {}).get("until") or {}).get("tries") or 0) + 1
            limit = node.get("until_tries") or DEFAULT_TRIES
            cwd = turn.worktree_path or (session.working_dir if session else "")
            runner_id = agent.runner_id if agent else None
            base_root = (flow_run.context or {}).get("base_root") or ""
        if not cwd:
            return "failed", "the check has no directory to run in"
        result = await run_script(
            command, cwd=cwd, timeout_s=float(node.get("timeout_s") or 900),
            runner_id=runner_id, project_root=base_root,
            job_id=f"script-{node_run_id}-{uuid.uuid4().hex[:6]}")
        passed = result.get("status") == "succeeded"
        again = not passed and tries < limit
        next_id = ""
        async with self._row_lock, session_scope() as s:
            node_run = await s.get(NodeRun, node_run_id)
            turn = await s.get(Turn, turn_id)
            outputs = copy.deepcopy(node_run.outputs or {}) if node_run else {}
            part = mine(outputs)
            current = part.get("turn_id") if slot is not None else \
                node_run.turn_id if node_run else None
            if turn is None or current != turn_id:
                return "stale", ""                    # run again from here in the meantime
            part["until"] = {
                "command": command, "tries": tries, "limit": limit, "passed": passed,
                "text": (result.get("text") or "")[-8000:], "error": result.get("error") or ""}
            if again:
                last = (await s.execute(sa.select(sa.func.max(Turn.seq)).where(
                    Turn.session_id == turn.session_id))).scalar() or 0
                follow_up = Turn(
                    session_id=turn.session_id, seq=last + 1, status="queued",
                    prompt=clean_text(next_try_prompt(command, result), 20000),
                    node_run_id=node_run_id, effort=turn.effort,
                    agent_version_id=turn.agent_version_id, output_schema=turn.output_schema,
                    role_prompts=turn.role_prompts, worktree_path=turn.worktree_path,
                    worktree_branch=turn.worktree_branch, branch_id=turn.branch_id,
                    output={k: v for k, v in (turn.output or {}).items() if k == "base_root"})
                s.add(follow_up)
                await s.flush()
                next_id = follow_up.id
                self._queue(s, next_id)
                if slot is None:
                    node_run.turn_id = next_id
                else:
                    part["turn_id"] = next_id
            node_run.outputs = clean(outputs)
        if again:
            await bus.publish(f"flow:{flow_run_id}", {
                "kind": "node.turn", "node": node["key"], "turn_id": next_id})
            return "again", next_id
        if passed:
            return "ok", ""
        return "failed", (f"`{command}` still fails after {tries} "
                          f"{'try' if tries == 1 else 'tries'}: {result.get('error') or 'failed'}")

    async def _follow_turn(self, node_run_id: str, flow_run_id: str, turn_id: str) -> None:
        # wait for the terminal turn state (restart-safe: we read it from the database)
        while True:
            status = await self._await_turn(turn_id)
            if status != "succeeded":
                break
            if misplaced := await handover.misplaced(session_scope, turn_id):
                await self._set_node(node_run_id, flow_run_id, "failed", error=misplaced)
                return
            verdict, detail = await self._check_answer(node_run_id, flow_run_id, turn_id)
            if verdict == "stale":
                return
            if verdict == "failed":
                await self._set_node(node_run_id, flow_run_id, "failed", error=detail)
                return
            if verdict == "ok":
                break
            turn_id = detail
        async with session_scope() as s:
            turn = await s.get(Turn, turn_id)
            flow_run = await s.get(FlowRun, flow_run_id)
            outputs = {"text": (turn.result_text if turn else "")[:20000],
                       "structured": ((turn.output or {}).get("structured") if turn else None)}
            node_run = await s.get(NodeRun, node_run_id)
            if node_run:
                if changed := await handover.changed_by(s, turn):
                    outputs["handover"] = {"files": changed}
                node_run.outputs = {**(node_run.outputs or {}), **outputs}
            final = {"succeeded": "succeeded", "cancelled": "cancelled"}.get(status, "failed")
            agent_path = turn.worktree_path if turn else None
            agent_branch = turn.worktree_branch if turn else None
            node_key = node_run.node_key if node_run else ""
            run_wt = (flow_run.context or {}).get("worktree_path") if flow_run else None
            base_root = (flow_run.context or {}).get("base_root") if flow_run else None
        # An isolated node's worktree is integrated into the run's worktree
        # before the node counts as succeeded, so downstream nodes see the
        # changes — in the run's tree, not in the node's private one.
        if final == "succeeded" and agent_path and agent_branch \
                and agent_branch != "(detached)" and run_wt:
            await self._merge_and_finish(node_run_id, flow_run_id, node_key, agent_path,
                                         agent_branch, run_wt, base_root)
            return
        await self._set_node(node_run_id, flow_run_id, final,
                             error="" if final == "succeeded" else f"turn: {status}")

    async def _merge_and_finish(self, node_run_id: str, flow_run_id: str, node_key: str,
                                agent_path: str, agent_branch: str, run_wt: str,
                                base_root: str | None) -> None:
        """The step's own copy goes into the run's worktree, and the step is done."""
        int_status, int_error, files = await self._integrate_agent(
            flow_run_id, node_key, agent_path, agent_branch, run_wt, base_root)
        if int_status in ("conflict", "pending"):
            # The agent's work is done but cannot be merged automatically:
            # park the node in `waiting` (like an approval) so a human can
            # resolve the merge at node level; the agent worktree is kept.
            await self._park_node_for_merge(
                node_run_id, flow_run_id, node_key, agent_path, agent_branch,
                run_wt, int_error, files, pending=int_status == "pending")
            return
        await self._set_node(node_run_id, flow_run_id,
                             "succeeded" if int_status == "ok" else "failed",
                             error="" if int_status == "ok" else f"integration failed: {int_error}")

    async def _park_node_for_merge(self, node_run_id: str, flow_run_id: str,
                                   node_key: str, agent_path: str,
                                   agent_branch: str, run_wt: str, error: str,
                                   files: list[str], *, pending: bool) -> None:
        """Park an integrated-but-unmergeable node in `waiting`.

        Direct write (like the approval path in `_start_ready`): `_set_node`
        would stamp `finished_at`, which must stay empty while the node waits
        for a human. `turn_id`/`session_id` are kept so a later re-follow
        still finds the turn.
        """
        async with session_scope() as s:
            node_run = await s.get(NodeRun, node_run_id)
            if node_run is None:
                return
            node_run.status = "waiting"
            node_run.finished_at = None
            node_run.error = clean_text(error or "merge conflict", 4000)
            node_run.outputs = clean({**(node_run.outputs or {}), "merge_conflict": {
                "agent_path": agent_path, "agent_branch": agent_branch,
                "base_root": run_wt, "files": list(files or []),
                "pending_merge": pending, "node_key": node_key}})
        await bus.publish(f"flow:{flow_run_id}", {
            "kind": "node.waiting", "node": node_key,
            "message": "merge conflict — manual resolution required"})
        await self._ask_human(flow_run_id, node_run_id, node_key,
                              "The changes of this step clash with the run — choose what stays.",
                              f"{settings.base_url}/#/runs/{flow_run_id}")

    async def _step_commit(self, flow_run_id: str, node_key: str,
                           agent_path: str, agent_name: str = "",
                           summary: str = "") -> tuple[str, tuple[str, str]]:
        """(commit message, author) for one agent step's work.

        Template first; the AI subject only when the helper opt-in is on.
        Never raises — a broken lookup falls back to a plain message.
        """
        flow_name, node_label, project, prompt = "", node_key, None, ""
        try:
            async with session_scope() as s:
                flow_run = await s.get(FlowRun, flow_run_id)
                flow = await s.get(Flow, flow_run.flow_id) if flow_run and flow_run.flow_id else None
                flow_name = flow.name if flow else ""
                project = await s.get(Project, flow_run.project_id) if flow_run and flow_run.project_id else None
                row = (await s.execute(sa.select(NodeRun).where(
                    NodeRun.flow_run_id == flow_run_id,
                    NodeRun.node_key == node_key))).scalars().first()
                turn = await s.get(Turn, row.turn_id) if row is not None and row.turn_id else None
                if row is not None:
                    prompt = str((row.outputs or {}).get("prompt")
                                 or (turn.prompt if turn else ""))[:2000]
                    if not summary:
                        summary = str((row.outputs or {}).get("text")
                                      or (turn.result_text if turn else ""))
                graph = await versions.graph_for_run(s, flow_run, flow) if flow_run else None
                for n in (graph or {}).get("nodes") or []:
                    if n.get("key") == node_key:
                        node_label = n.get("label") or node_key
                        break
                if not agent_name and turn is not None:
                    session = await s.get(ChatSession, turn.session_id)
                    if session is not None and session.agent_id:
                        agent = await s.get(Agent, session.agent_id)
                        agent_name = agent.name if agent else ""
                repo = (flow_run.context or {}).get("base_root") or agent_path if flow_run else agent_path
                author = await worktrees.resolve_author(repo, project)
                files = await worktrees.changed_files(agent_path)
                message = await commit_msg.build_step_message(
                    s, project=project, flow_name=flow_name,
                    node_label=node_label, node_key=node_key,
                    agent_name=agent_name, files=files, summary=summary,
                    run_id=flow_run_id, prompt=prompt)
                return message, author
        except Exception as exc:  # noqa: BLE001 — commit must go on
            log.warning("step commit message fallback: %s", exc)
        return (commit_msg.step_message(flow_name=flow_name or "flow",
                                        node_label=node_label, node_key=node_key,
                                        agent_name=agent_name,
                                        summary=summary, run_id=flow_run_id),
                worktrees.SYQENZA_IDENTITY)

    async def _integrate_agent(self, flow_run_id: str, node_key: str,
                               agent_path: str, agent_branch: str,
                               run_wt: str, base_root: str | None
                               ) -> tuple[str, str, list[str]]:
        """Commit the node's work and merge it into the run's worktree.

        Serialized per run (parallel nodes merge one at a time). Returns
        `(status, error, files)` with status in `ok` / `conflict` / `error` /
        `pending`: `conflict` means the merge is open in the run worktree and
        awaits a human resolver, `pending` means another node's merge is
        already open there so this one has not started yet. On `ok` the node
        worktree is removed (its branch is kept, so a re-follow can still
        verify the ancestor relation); on any other outcome it is kept.
        """
        lock = self._integration_locks.setdefault(run_wt, asyncio.Lock())
        async with lock:
            if not os.path.isdir(agent_path):
                if await worktrees.branch_is_ancestor(agent_branch, run_wt):
                    return "ok", "", []  # already integrated, worktree removed
                return ("error",
                        f"agent worktree missing and branch not integrated: {agent_path}",
                        [])
            if await worktrees.merge_in_progress(run_wt):
                return "pending", "another merge is in progress in the run worktree", []
            # Commit BEFORE the ancestor check: agents do not commit, so the
            # branch tip usually still equals the base and an early ancestor
            # check would skip the integration entirely.
            try:
                if left := await worktrees.conflicted_files(agent_path):
                    raise worktrees.GitError(
                        f"the agent left a merge with conflicts in {agent_path}: {', '.join(left[:10])}")
                step_message, author = await self._step_commit(
                    flow_run_id, node_key, agent_path)
                await worktrees.commit_all(agent_path, step_message, author=author)
                await worktrees.keep_on_branch(agent_path, agent_branch)
                await self._note_handover(flow_run_id, node_key, agent_path, run_wt)
            except worktrees.GitError as exc:
                return "error", str(exc), []
            if await worktrees.branch_is_ancestor(agent_branch, run_wt):
                with contextlib.suppress(Exception):
                    await worktrees.remove_worktree(base_root or run_wt, agent_path)
                return "ok", "", []
            try:
                merge_text = commit_msg.merge_message(
                    flow_name="", run_id=flow_run_id, branch=agent_branch,
                    target="run")
                await self._commit_run_tree(flow_run_id, run_wt)
                await worktrees.merge_into_worktree(
                    run_wt, agent_branch, merge_text,
                    keep_conflict=True, author=author)
            except worktrees.MergeConflict as exc:
                return "conflict", str(exc), list(exc.files)
            except worktrees.GitError as exc:
                return "error", str(exc), []
            if not await worktrees.branch_is_ancestor(agent_branch, run_wt):
                return ("error", f"the branch {agent_branch} did not get into the run; the work is "
                                 f"still in {agent_path}", [])
            with contextlib.suppress(Exception):
                await worktrees.remove_worktree(base_root or run_wt, agent_path)
            return "ok", "", []

    @staticmethod
    async def _note_handover(flow_run_id: str, node_key: str, agent_path: str, run_wt: str) -> None:
        """Write down the step's commits and files for the prompts of the next steps."""
        head = await worktrees.resolve_ref(run_wt, "HEAD")
        _, base, _ = await worktrees._git("merge-base", head or "HEAD", "HEAD",
                                          cwd=agent_path, check=False)
        commits, files = await worktrees.commits_since(agent_path, base.strip() or "HEAD")
        ignored = await worktrees.ignored_files(agent_path)
        if files or ignored:            # nothing new: merged already, keep what was noted then
            with contextlib.suppress(sa.exc.SQLAlchemyError):
                await handover.remember(session_scope, flow_run_id, node_key, commits=commits[-20:],
                                        files=files[:handover.MAX_FILES],
                                        ignored=ignored[:50])

    async def _run_script_node(self, node: dict) -> None:
        flow_run_id = node["_flow_run_id"]
        node_run_id = node["_node_run_id"]
        context = node.get("_context") or {}
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            ctx = (flow_run.context or {}) if flow_run else {}
            definition = None
            if node.get("command_id"):
                definition = await s.get(CommandDef, node["command_id"])
                if definition is None:
                    await self._set_node(
                        node_run_id, flow_run_id, "failed",
                        error="the referenced predefined command no longer exists")
                    return
        cwd = ctx.get("worktree_path") or ctx.get("base_root")
        if not cwd:
            # A run without a project (a global flow) gets its own empty directory —
            # never the orchestrator's data directory, where the database lives.
            scratch = settings.data_dir / "scratch" / flow_run_id
            scratch.mkdir(parents=True, exist_ok=True)
            cwd = str(scratch)
        try:
            command, timeout_s, runner_id = resolve_script(node, definition, context)
        except ValueError as exc:      # also TemplateRenderError — a broken template
            await self._set_node(node_run_id, flow_run_id, "failed", error=str(exc))
            return
        if not runner_id:
            async with session_scope() as s:
                refs = await run_files.flow_refs(s, await s.get(FlowRun, flow_run_id))
            step_files = run_files.items(ctx.get("files"), refs, None, node)
            if step_files:
                await asyncio.to_thread(run_files.copy_in, step_files, cwd)
        result = await run_script(command, cwd=cwd, timeout_s=timeout_s,
                                  runner_id=runner_id,
                                  project_root=ctx.get("base_root") or "",
                                  job_id=f"script-{node_run_id}-{uuid.uuid4().hex[:6]}")
        ok = result.get("status") == "succeeded"
        structured: dict[str, Any] = {"exit_code": result.get("exit_code")}
        structured["runner"] = (result.get("runner_name") or "remote") if runner_id \
            else "local"
        await self._set_node(
            node_run_id, flow_run_id, "succeeded" if ok else "failed",
            outputs={"text": (result.get("text") or "")[-20000:],
                     "structured": structured},
            error="" if ok else (result.get("error") or "script failed"))

    # ----------------------------------------------------------------- helpers
    # ------------------------------------------------------- sub-flow / fan-out
    async def _cancel_tree(self, flow_run_id: str) -> None:
        """User cancel: take down every child run this run spawned, recursively.

        Marked cancelled in the database (so every awaiter wakes up on its own)
        and their turns are cancelled through the runner. A shutdown never calls
        this — children of a stopped process must survive to resume it.
        """
        if self._stopping:
            return
        queue = [flow_run_id]
        child_ids: list[str] = []
        while queue:
            parent = queue.pop()
            async with session_scope() as s:
                kids = (await s.execute(sa.select(FlowRun).where(
                    FlowRun.parent_run_id == parent))).scalars().all()
                for kid in kids:
                    if kid.status not in TERMINAL:
                        kid.status = "cancelled"
                        kid.finished_at = utcnow()
                    child_ids.append(kid.id)
                    queue.append(kid.id)
        from ..runner import runner  # local import: avoids a cycle
        for run_id in child_ids:
            async with session_scope() as s:
                turns = (await s.execute(sa.select(Turn).join(
                    NodeRun, NodeRun.id == Turn.node_run_id).where(
                    NodeRun.flow_run_id == run_id,
                    Turn.status.in_(("queued", "running",
                                     "waiting_approval"))))).scalars().all()
            for turn in turns:
                with contextlib.suppress(Exception):
                    await runner.request_cancel(turn.id)

    async def _subflow_depth(self, run_id: str) -> int:
        """How many sub-flow ancestors this run has (a top-level run is 0)."""
        depth, cursor = 0, run_id
        while depth <= MAX_SUBFLOW_DEPTH + 1:
            async with session_scope() as s:
                run = await s.get(FlowRun, cursor)
                parent = run.parent_run_id if run else None
            if not parent:
                return depth
            depth += 1
            cursor = parent
        return depth

    async def _spawn_child_run(self, parent_run_id: str, node_key: str,
                               flow_id: str, inputs: dict) -> str:
        """Create the child FlowRun for a sub-flow / fan-out node.

        The child inherits the parent's worktree context (all nodes of one tree
        share the working copy — otherwise downstream agents would not see the
        changes) and its `parent_run_id`/`parent_node_id` point back, which is
        what restart recovery and the user cancel tree walk over.
        """
        async with session_scope() as s:
            parent = await s.get(FlowRun, parent_run_id)
            if parent is None:
                raise RuntimeError("the parent run disappeared")
            target = await s.get(Flow, flow_id)
            if target is None:
                raise RuntimeError(f"the sub-flow {flow_id} does not exist")
            pctx = parent.context or {}
            child_ctx = {k: pctx[k] for k in
                         ("worktree_path", "worktree_branch", "base_root",
                          "base_commit", "fork_commit", "files", "vars", "isolate", "isolate_agents",
                          "target_branch")
                         if k in pctx}
            project_id = parent.project_id
            if not project_id:
                # a global flow run without a project: a sub-flow that has one works there
                caller = await s.get(Flow, parent.flow_id)
                if caller is not None and not caller.project_id:
                    project_id = target.project_id
            child = FlowRun(flow_id=flow_id, project_id=project_id,
                            status="running", inputs=inputs or {},
                            context=child_ctx, started_at=utcnow(),
                            parent_run_id=parent_run_id,
                            parent_node_id=node_key)
            s.add(child)
            await s.flush()
            await versions.stamp_run(s, child)
            return child.id

    async def _drop_stale_children(self, parent_run_id: str, node_key: str,
                                   keep_ids: set[str]) -> None:
        """Stop child runs of a *previous* attempt (a rerun leaves them behind)."""
        async with session_scope() as s:
            kids = (await s.execute(sa.select(FlowRun).where(
                FlowRun.parent_run_id == parent_run_id,
                FlowRun.parent_node_id == node_key))).scalars().all()
            stale = [k for k in kids
                     if k.id not in keep_ids and k.status not in TERMINAL]
            for kid in stale:
                kid.status = "cancelled"
                kid.finished_at = utcnow()
            turn_ids: list[str] = []
            for kid in stale:
                turns = (await s.execute(sa.select(Turn).join(
                    NodeRun, NodeRun.id == Turn.node_run_id).where(
                    NodeRun.flow_run_id == kid.id,
                    Turn.status.in_(("queued", "running",
                                     "waiting_approval"))))).scalars().all()
                turn_ids += [t.id for t in turns]
        if turn_ids:
            from ..runner import runner  # local import: avoids a cycle
            for turn_id in turn_ids:
                with contextlib.suppress(Exception):
                    await runner.request_cancel(turn_id)

    async def _await_flow_run(self, child_id: str) -> tuple[str, dict]:
        """Wait for a child FlowRun the way `_await_turn` waits for a turn.

        Returns `(status, payload)` — never raises, so the caller decides whether
        a cancelled child means "node cancelled" and a failed one "node failed".
        """
        while True:
            async with session_scope() as s:
                child = await s.get(FlowRun, child_id)
                if child is None:
                    return "failed", {"error": "the sub-flow run disappeared"}
                status = child.status
                if status in TERMINAL:
                    result = (child.context or {}).get("result") or {}
                    if not isinstance(result, dict):
                        result = {"value": result}
                    return status, {**result, "error": child.error or ""}
            await asyncio.sleep(0.8)

    async def _ensure_child_loop(self, child_id: str, status: str) -> None:
        """Make sure the child run's own supervisor loop is alive (reattach)."""
        if status in TERMINAL:
            return
        task = self._tasks.get(child_id)
        if task is None or task.done():
            self.launch(child_id)

    @staticmethod
    def _node_outcome(status: str, payload: dict, label: str) -> tuple[str, str, dict]:
        """Map a child run's fate onto the node row: (status, error, outputs)."""
        outputs = {**payload}
        if status == "succeeded":
            return "succeeded", "", outputs
        if status == "cancelled":
            return "cancelled", f"{label} was cancelled", outputs
        return "failed", payload.get("error") or f"{label} {status}", outputs

    async def _run_subflow_node(self, node: dict) -> None:
        """Run another flow as this node and wait for it (restart-safe)."""
        flow_run_id = node["_flow_run_id"]
        node_run_id = node["_node_run_id"]
        key = node["key"]
        reattach = bool(node.get("_reattach"))
        flow_id = str(node.get("flow_id") or "")
        if not flow_id:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error="sub-flow node has no flow selected")
            return
        if await self._subflow_depth(flow_run_id) >= MAX_SUBFLOW_DEPTH:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=f"sub-flow nesting deeper than "
                                       f"{MAX_SUBFLOW_DEPTH}")
            return
        raw_inputs = node.get("inputs") or {}
        if not isinstance(raw_inputs, dict):
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error="sub-flow inputs must be a mapping")
            return
        try:
            inputs = render_mapping(raw_inputs, node["_context"])
        except TemplateRenderError as exc:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=str(exc))
            return

        async with session_scope() as s:
            node_run = await s.get(NodeRun, node_run_id)
            recorded = ((node_run.outputs or {}).get("child_run_id")
                        if node_run else None)
        child_id = str(recorded or "") if reattach else ""
        await self._drop_stale_children(flow_run_id, key,
                                        {child_id} if child_id else set())
        if not child_id:
            child_id = await self._spawn_child_run(flow_run_id, key, flow_id,
                                                   inputs)
            async with session_scope() as s:
                node_run = await s.get(NodeRun, node_run_id)
                if node_run:
                    node_run.outputs = {**(node_run.outputs or {}),
                                        "child_run_id": child_id}
        async with session_scope() as s:
            child = await s.get(FlowRun, child_id)
        if child is None:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error="the sub-flow run disappeared")
            return
        await self._ensure_child_loop(child_id, child.status)
        status, payload = await self._await_flow_run(child_id)
        final, error, outputs = self._node_outcome(status, payload, "sub-flow")
        await self._set_node(node_run_id, flow_run_id, final,
                             outputs={"child_run_id": child_id,
                                      "text": f"sub-flow {status}",
                                      "structured": outputs},
                             error=error)

    def _foreach_items(self, node: dict, context: dict) -> list:
        """The list a fan-out node iterates over (literal or `{{ … }}` expr)."""
        raw = node.get("items")
        if isinstance(raw, list):
            return raw
        expr = str(raw or "").strip()
        if not expr:
            raise ValueError("no items expression")
        template = expr if "{{" in expr else "{{ " + expr + " }}"
        rendered = render(template, context, strict=False)
        try:
            value = json.loads(rendered)
        except ValueError:
            # Jinja prints Python literals (`['a', 'b']`), not JSON — accept
            # both; `literal_eval` only evaluates literals, never code.
            try:
                value = ast.literal_eval(rendered)
            except (ValueError, SyntaxError):
                raise ValueError(
                    f"items expression did not produce a list: "
                    f"{rendered[:120]}") from None
        if not isinstance(value, list):
            raise ValueError("items expression must produce a list")
        return value

    async def _run_foreach_node(self, node: dict) -> None:
        """Fan a sub-flow out over a list — one child run per item (D3)."""
        flow_run_id = node["_flow_run_id"]
        node_run_id = node["_node_run_id"]
        key = node["key"]
        reattach = bool(node.get("_reattach"))
        flow_id = str(node.get("flow_id") or "")
        if not flow_id:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error="fan-out node has no flow selected")
            return
        if await self._subflow_depth(flow_run_id) >= MAX_SUBFLOW_DEPTH:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=f"sub-flow nesting deeper than "
                                       f"{MAX_SUBFLOW_DEPTH}")
            return
        try:
            items = self._foreach_items(node, node["_context"])
        except (TemplateRenderError, ValueError) as exc:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=str(exc))
            return
        try:
            raw_inputs = node.get("inputs") or {}
            if not isinstance(raw_inputs, dict):
                raise ValueError("fan-out inputs must be a mapping")
        except ValueError as exc:
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=str(exc))
            return
        try:
            max_parallel = int(node.get("max_parallel") or 1)
        except (TypeError, ValueError):
            max_parallel = 1
        max_parallel = max(1, min(max_parallel, 10))

        async with session_scope() as s:
            node_run = await s.get(NodeRun, node_run_id)
            recorded = ((node_run.outputs or {}).get("children")
                        if node_run else None) or []
        recorded = [c for c in recorded if isinstance(c, dict)]
        recorded_ids = {c.get("id") for c in recorded if c.get("id")}
        await self._drop_stale_children(flow_run_id, key,
                                        recorded_ids if reattach else set())
        by_index = {c.get("index"): c.get("id") for c in recorded
                    if c.get("id")}
        most = node.get("max_items") or DEFAULT_ITEMS
        if len(items) > most and not by_index:       # one that has begun is seen through
            await self._set_node(
                node_run_id, flow_run_id, "failed",
                error=f"The list has {len(items)} items and this step takes at most {most}, "
                      f"so nothing was started. Raise “Most items” in the step if you mean it.")
            return
        sem = asyncio.Semaphore(max_parallel)

        async def ensure_child(index: int, item: object) -> str:
            existing = by_index.get(index)
            if existing:
                return existing
            inputs = render_mapping(raw_inputs,
                                    {**node["_context"], "item": item,
                                     "index": index})
            child_id = await self._spawn_child_run(flow_run_id, key,
                                                   flow_id, inputs)
            async with session_scope() as s:
                nr = await s.get(NodeRun, node_run_id)
                if nr:
                    kids = (nr.outputs or {}).get("children") or []
                    if not any(c.get("id") == child_id for c in kids):
                        nr.outputs = {**(nr.outputs or {}),
                                      "children": [*kids,
                                                   {"id": child_id,
                                                    "index": index}]}
            self.launch(child_id)
            return child_id

        async def run_one(index: int, child_id: str | None,
                          item: object = None) -> tuple[int, str, str, dict]:
            # The semaphore covers spawn *and* the whole child run — that is
            # what makes `max_parallel` mean "children running at once".
            async with sem:
                if child_id is None:
                    child_id = await ensure_child(index, item)
                async with session_scope() as s:
                    child = await s.get(FlowRun, child_id)
                if child is None:
                    return (index, child_id or "", "failed",
                            {"error": "child run disappeared"})
                await self._ensure_child_loop(child_id, child.status)
                status, payload = await self._await_flow_run(child_id)
                return index, child_id, status, payload

        try:
            # Children recorded for indexes the items expression no longer
            # produces (the expression changed between restarts) are still
            # awaited — a node must never finish while a child runs.
            extra_ids = [cid for idx, cid in by_index.items()
                         if idx not in range(len(items)) and cid]
            outcomes = await asyncio.gather(
                *[run_one(i, None, item) for i, item in enumerate(items)],
                *[run_one(-1, cid) for cid in extra_ids])
        except Exception as exc:  # noqa: BLE001 — a spawn/render failure fails the node
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=f"{type(exc).__name__}: {exc}")
            return

        statuses = [st for _, _, st, _ in outcomes]
        results = [{"index": i, "flow_run_id": cid, "status": st, **payload}
                   for i, cid, st, payload in outcomes]
        ok = sum(1 for st in statuses if st == "succeeded")
        structured = {"count": len(statuses), "ok": ok == len(statuses)
                      and bool(statuses), "results": results}
        text = f"{ok}/{len(statuses)} children succeeded"
        if any(st == "cancelled" for st in statuses):
            final, error = "cancelled", "a fan-out child was cancelled"
        elif any(st != "succeeded" for st in statuses):
            final = "failed"
            error = "; ".join(str(p.get("error") or f"child {st}")
                              for _, _, st, p in outcomes
                              if st != "succeeded")[:4000]
        else:
            final, error = "succeeded", ""
        await self._set_node(node_run_id, flow_run_id, final,
                             outputs={"text": text, "structured": structured},
                             error=error)

    async def _await_turn(self, turn_id: str, timeout: float | None = None) -> str:
        waited = 0.0
        while True:
            await asyncio.sleep(0.8)
            waited += 0.8
            async with session_scope() as s:
                turn = await s.get(Turn, turn_id)
                if turn is None:
                    return "failed"
                if turn.status in ("succeeded", "failed", "cancelled", "timeout"):
                    return turn.status
            if timeout and waited > timeout:
                return "timeout"

    async def _apply_loop_demands(self, flow_run_id: str, nodes: dict[str, dict],
                                   edges: list[dict], states: dict[str, dict]) -> bool:
        """Conditional cycles: reset settled nodes whose inputs changed.

        A node that already ran (or was skipped) goes around again when a
        predecessor was STARTED again after this node started, and its
        incoming edges are taken again on the newest outputs. The same
        NodeRun row is reused (attempt counts the executions; outputs are
        cleared so nothing stale leaks into the next round). Bounded by the
        node's max_iterations and a run-wide execution cap. Returns True when
        anything changed — the run is not finished.
        """
        groups = _cycle_groups(nodes, edges)
        quiet = _settled(states, states)
        if not groups or not (quiet or any(_settled(g, states) for g in groups.values())):
            return False
        total = sum(int(st.get("attempt") or 0) for st in states.values())
        if total > MAX_TOTAL_EXECUTIONS:
            if not quiet:                   # no further round; what works now may end
                return False
            await self._fail(
                flow_run_id,
                f"execution limit ({MAX_TOTAL_EXECUTIONS} node executions) exceeded — "
                "a conditional loop did not converge")
            return True
        changed = False
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            if flow_run is None:
                return False
            context = build_context(flow_run.inputs or {}, states,
                                    {"id": flow_run.id, "status": flow_run.status})
            entries = _cycle_entries(nodes, edges, groups)
            # A settled node may be reset only when a cycle member (re-)ran
            # upstream of it: cycle members themselves, plus everything
            # downstream of a cycle (a `finish` node skipped on an earlier
            # round must be reconsidered when the cycle exits). In a graph
            # without cycles nothing is affected — a linear predecessor that
            # merely finished after its successor started (the second
            # `finished_at` write racing the next poll) must never restart
            # an already settled node.
            #
            # A loop goes around as soon as its own steps have ended, whatever the rest
            # of the run is doing. Steps after a loop wait for its end (`_open_loops`),
            # so they are looked at only when the whole run is quiet.
            affected = set(groups)
            frontier = list(affected)
            while frontier:
                src = frontier.pop()
                for edge in edges:
                    if edge.get("from") == src and edge.get("to") not in affected:
                        affected.add(edge["to"])
                        frontier.append(edge["to"])
            for key, state in states.items():
                if state["status"] not in TERMINAL or state["status"] == "cancelled":
                    continue
                node = nodes.get(key)
                if node is None:
                    continue
                if key not in affected:
                    continue
                if not (quiet if key not in groups else _settled(groups[key], states)):
                    continue
                if {"loop_exhausted", "left_out"} & set(state.get("outputs") or {}):
                    continue
                incoming = incoming_edges(nodes, edges, key)
                if not incoming:
                    continue
                marker = state.get("started_at") or state.get("finished_at")
                # A new round is demanded only by a NEWER predecessor whose edge
                # is actually taken now — an older taken edge (the cycle entry)
                # must not re-trigger the node once the loop has exited.
                # What counts is when the predecessor started: a skipped one never
                # did (its `finished_at` is only the moment it was passed over), and
                # one that merely ended late belongs to the round this node already had.
                # Started together (the same stamp) means this node had to go
                # ahead without that result, so it does count.
                ran = int(state.get("attempt") or 0) > 0
                raced = ran and str(node.get("join") or "all") == "any"
                newer_taken = False
                for edge in incoming:
                    src = states.get(edge.get("from"))
                    if src is None or src.get("finished_at") is None:
                        continue
                    if (src.get("outputs") or {}).get("loop_exhausted"):
                        continue
                    if src.get("started_at") is None:
                        continue
                    if marker is not None and src["started_at"] < marker:
                        continue
                    # join=any went ahead without this branch: its first result,
                    # however late, is the race lost and not another round.
                    if (raced and int(src.get("attempt") or 0) <= 1
                            and edge.get("from") not in groups.get(key, ())):
                        continue
                    try:
                        if _edge_taken(edge, src, context):
                            newer_taken = True
                            break
                    except ValueError:
                        continue
                if not newer_taken:
                    continue
                ignore = _cycle_ignore(key, states, entries)
                ready, skip, _error = _readiness(
                    incoming, states, context, str(node.get("join") or "all"), ignore)
                if not ready or skip:
                    continue
                row = await s.get(NodeRun, state["node_run_id"])
                if row is None or row.status != state["status"]:    # run again by hand just now
                    continue
                cap = node.get("max_iterations")
                cap = cap if isinstance(cap, int) and not isinstance(cap, bool) \
                    else DEFAULT_MAX_ITERATIONS
                if int(state.get("attempt") or 0) >= cap:
                    row.status = "failed"
                    row.outputs = {"loop_exhausted": True,
                                   "structured": {"loop_exhausted": True}, "text": ""}
                    row.error = (f"max_iterations ({cap}) exceeded — the conditional "
                                 "loop did not converge")
                    row.finished_at = utcnow()
                    await s.flush()
                    await bus.publish(f"flow:{flow_run_id}", {
                        "kind": "node.finished", "node_run_id": row.id, "status": "failed"})
                    notify_rules.step_ended(flow_run_id, row)
                    changed = True
                    continue
                row.status = "pending"
                row.started_at = None
                row.finished_at = None
                row.error = ""
                row.outputs = {}
                row.session_id = None
                row.turn_id = None
                changed = True
            await s.flush()
        return changed

    async def _set_node(self, node_run_id: str, flow_run_id: str, status: str,
                        outputs: dict | None = None, error: str = "") -> None:
        if status == "failed" and self._stopping \
                and asyncio.current_task() in self._node_tasks.values():
            # Killed with the app, most likely. Left as running, it starts again with it.
            raise asyncio.CancelledError
        async with session_scope() as s:
            node_run = await s.get(NodeRun, node_run_id)
            if node_run is None:
                return
            node_run.status = status
            # First write wins: `runner._finalize` stamps `finished_at` when the
            # turn ends; re-stamping here (up to a poll later) would push it
            # after a successor's `started_at` and look like a new round.
            if node_run.finished_at is None:
                node_run.finished_at = utcnow()
            node_run.error = clean_text(error or "", 4000)
            if outputs:
                # Script output is raw shell text — U+0000 in it would break the
                # JSONB column exactly like it broke `run_events` (see sanitize.py).
                node_run.outputs = clean({**(node_run.outputs or {}), **outputs})
        await bus.publish(f"flow:{flow_run_id}", {
            "kind": "node.finished", "node_run_id": node_run_id, "status": status})
        notify_rules.step_ended(flow_run_id, node_run)

    async def _finish(self, flow_run_id: str, states: dict[str, dict]) -> None:
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            if flow_run is None:
                return
            runs = (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == flow_run_id))).scalars().all()
            failed = [r.node_key for r in runs if r.status in ("failed", "cancelled")]
            flow_run.status = "failed" if failed else "succeeded"
            flow_run.finished_at = utcnow()
            flow_run.error = f"failed nodes: {', '.join(failed)}" if failed else ""
            ctx = dict(flow_run.context or {})
            flow_run.context = ctx
            result = {
                "nodes": {r.node_key: {"status": r.status,
                                       "structured": (r.outputs or {}).get("structured"),
                                       "text": (r.outputs or {}).get("text", "")[:4000]}
                          for r in runs},
                "status": flow_run.status,
            }
            status = flow_run.status
            wt = ctx.get("worktree_path")
            flow_run.status = status
        # diff of the whole flow
        if wt:
            with contextlib.suppress(Exception):
                base = ctx.get("fork_commit") or "HEAD"
                stat = await worktrees.diff_stat(wt, base)
                patch = await worktrees.diff_patch(wt, base)
                patch_path = settings.artifacts_dir / f"flow-{flow_run_id}.patch"
                if patch.strip():
                    patch_path.write_text(patch, encoding="utf-8")
                async with session_scope() as s:
                    fr = await s.get(FlowRun, flow_run_id)
                    if fr:
                        ctx = dict(fr.context or {})
                        ctx["diff_stat"] = stat
                        ctx["diff_patch_path"] = str(patch_path) if patch.strip() else None
                        fr.context = ctx
                        # A succeeded run whose worktree still holds an
                        # unmerged diff waits for a manual merge.
                        fr.git_status = ("ready-to-merge"
                                         if status == "succeeded" and patch.strip()
                                         else "not-merged")
        # Auto-merge runs only for a succeeded run that asked for it; the
        # outcome lands in the context, the run's status stays `succeeded`.
        if status == "succeeded" and ctx.get("merge_on_finish"):
            await self._auto_merge(flow_run_id, ctx)
        async with session_scope() as s:
            fr = await s.get(FlowRun, flow_run_id)
            if fr:
                ctx = dict(fr.context or {})
                ctx["result"] = result
                fr.context = ctx
        await self._announce(flow_run_id, status, result)

    async def _auto_merge(self, flow_run_id: str, ctx: dict) -> None:
        """Merge a succeeded run's worktree into its target branch.

        Gated, never forced: the run needs a worktree and a target branch, the
        repository must be on that branch and clean, and the target tip must
        not have moved since the run forked (no silent rebase). Any refusal is
        recorded as `merge_error` in the context and the worktree is kept —
        the manual merge stays available.
        """
        async def record(git_status: str | None = None, **fields: object) -> None:
            async with session_scope() as s:
                fr = await s.get(FlowRun, flow_run_id)
                if fr:
                    if git_status is not None:
                        fr.git_status = git_status
                    fr.context = {**(fr.context or {}), **fields}

        wt = ctx.get("worktree_path") or ""
        branch = ctx.get("worktree_branch") or ""
        base_root = ctx.get("base_root") or ""
        target = (ctx.get("target_branch") or "").strip()
        if not wt or not branch or branch == "(detached)" or not base_root or not target:
            await record(merge_error="auto-merge needs an isolated run with a "
                                     "target branch")
            return
        lock = self._merge_locks.setdefault(base_root, asyncio.Lock())
        async with lock:
            tip = await worktrees.resolve_ref(base_root, target)
            if ctx.get("base_commit") and tip != ctx.get("base_commit"):
                await record(merge_error=f"target branch '{target}' moved since "
                                         "the run started — merge by hand")
                return
            async with session_scope() as s:
                _fr = await s.get(FlowRun, flow_run_id)
                _flow = await s.get(Flow, _fr.flow_id) if _fr and _fr.flow_id else None
                _project = await s.get(Project, _fr.project_id) if _fr and _fr.project_id else None
                _flow_name = _flow.name if _flow else ""
                _step_text, _author = await commit_msg.build_worktree_commit(
                    s, repo=base_root, project=_project, worktree=wt,
                    flow_name=_flow_name, node_label=f"run {flow_run_id[:8]}",
                    node_key="run", run_id=flow_run_id)
            try:
                await worktrees.commit_all(wt, _step_text, author=_author)
                await worktrees.merge_branch(
                    base_root, branch,
                    commit_msg.merge_message(flow_name=_flow_name,
                                             run_id=flow_run_id, branch=branch,
                                             target=target),
                    target_branch=target, author=_author)
            except worktrees.GitError as exc:
                await record(merge_error=str(exc))
                return
            await record(git_status="merged", merged=True, merged_into=target)

    async def refuse(self, flow_run_id: str) -> None:
        """A run that was created already failed (missing values): the same
        events, notification and follow-ups as for any run that failed."""
        await self._announce(flow_run_id, "failed", {"nodes": {}, "status": "failed"})

    async def _announce(self, flow_run_id: str, status: str, result: dict) -> None:
        """Tell everyone a run ended: the run view, notifications, chained flows."""
        await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.finished",
                                                 "status": status, "result": result})
        await bus.publish("global", {"kind": "flow.finished", "flow_run_id": flow_run_id,
                                     "status": status})
        log.info("flow_run %s finished: %s", flow_run_id, status)
        notify_rules.run_ended(flow_run_id)
        # Flows chained to this one: a `flow_run` trigger watching this flow starts its
        # own run now. A failure here must never make a finished run look unfinished.
        with contextlib.suppress(Exception):
            async with session_scope() as s:
                fr = await s.get(FlowRun, flow_run_id)
                watched = fr.flow_id if fr else ""
            if watched:
                from ..services.triggers import fire_flow_run_triggers  # local: cycle
                started = await fire_flow_run_triggers(watched, status, flow_run_id)
                if started:
                    log.info("flow_run %s: %s dependent flow run(s) started",
                             flow_run_id, len(started))

    async def _fail(self, flow_run_id: str, error: str) -> None:
        async with session_scope() as s:
            fr = await s.get(FlowRun, flow_run_id)
            if fr:
                fr.status = "failed"
                fr.error = error[:4000]
                fr.finished_at = utcnow()
        await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.failed", "error": error})
        notify_rules.run_ended(flow_run_id)


# --------------------------------------------------------------------------- #
#  Script nodes: one code path, two machines
# --------------------------------------------------------------------------- #
def resolve_script(node: dict, definition: CommandDef | None,
                   context: dict) -> tuple[str, float, str | None]:
    """The effective (command, timeout, machine) of a script node.

    A node that points at a predefined command takes EVERYTHING from the
    definition — the text, the timeout and the machine (`runner_id`) — and only
    then are the flow's templates rendered into the text. An inline command
    keeps the old behaviour: exactly as written, on this machine, with the
    node's own timeout.

    Raises ValueError (also for a broken template) when there is nothing to run.
    """
    if definition is not None:
        command = render(definition.command or "", context, strict=False)
        timeout_s = float(definition.timeout_s or 900)
        runner_id = definition.runner_id
    else:
        command = (node.get("command") or "").strip()
        timeout_s = float(node.get("timeout_s") or 900)
        runner_id = None
    if not command.strip():
        raise ValueError("no command")
    return command, timeout_s, runner_id


async def run_script(command: str, *, cwd: str, timeout_s: float,
                     runner_id: str | None = None, project_root: str = "",
                     job_id: str = "") -> dict:
    """Runs one shell command — locally, or on a remote machine when the command's
    definition says so. Both paths return the same shape, so the caller never
    cares where the work happened: {status, text, exit_code, error, runner_name?}.
    """
    if runner_id:
        return await _run_remote_script(runner_id, command, cwd=cwd,
                                        project_root=project_root, timeout_s=timeout_s,
                                        job_id=job_id)
    return await _run_local_script(command, cwd=cwd, timeout_s=timeout_s)


async def _run_local_script(command: str, *, cwd: str, timeout_s: float) -> dict:
    proc = await asyncio.create_subprocess_shell(
        command, cwd=cwd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return {"status": "failed", "text": "", "exit_code": None,
                "error": "script timeout"}
    except asyncio.CancelledError:
        # The flow run was cancelled (or the whole app stopped): the shell command
        # lives in its own session, so nobody else would ever stop it.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        raise
    if (proc.returncode or 0) < 0:         # the signal that stops the app may have come here first
        await asyncio.sleep(1)
    text = (out or b"").decode("utf-8", "replace")[-20000:]
    ok = (proc.returncode or 0) == 0
    return {"status": "succeeded" if ok else "failed", "text": text,
            "exit_code": proc.returncode,
            "error": "" if ok else f"exit code {proc.returncode}"}


def supports_script_jobs(conn: Any) -> bool:
    """Can the connected worker run `script` jobs? (worker >= 1.1 — older ones
    only know engine turns and would fail with a confusing KeyError)."""
    raw = str((getattr(conn, "capabilities", None) or {}).get("version") or "0")
    try:
        parts = [int(p) for p in raw.split(".")[:2]]
    except ValueError:
        return False
    while len(parts) < 2:
        parts.append(0)
    return tuple(parts) >= (1, 1)


async def _run_remote_script(runner_id: str, command: str, *, cwd: str,
                             project_root: str, timeout_s: float,
                             job_id: str = "") -> dict:
    """Dispatches a `script` job to a remote worker (`run-worker.sh`).

    The worker runs the shell command on its machine and sends the output back;
    paths travel as server paths — the worker maps them with its own `--path-map`.
    """
    from ..runners.hub import hub  # local import: avoids a cycle at module load

    while hub.get(runner_id) is None and supervisor.just_started():  # noqa: ASYNC110
        await asyncio.sleep(1)             # the machines are only connecting again
    conn = hub.get(runner_id)
    if conn is None:
        return {"status": "failed", "text": "", "exit_code": None,
                "error": ("The remote machine is offline. Start `./run-worker.sh` on it "
                          "and check the address and client secret in the Machines tab.")}
    if not supports_script_jobs(conn):
        return {"status": "failed", "text": "", "exit_code": None,
                "error": ("The worker on that machine is too old for script jobs — "
                          "update it (git pull) and restart run-worker.sh "
                          "(worker >= 1.1).")}

    async def _no_events(_event: dict) -> None:
        return None                    # scripts stream no events; the result carries it

    payload = {"kind": "script", "turn_id": job_id or f"script-{uuid.uuid4().hex[:24]}",
               "command": command, "cwd": cwd, "project_root": project_root,
               "timeout_s": timeout_s}
    try:
        result = await hub.dispatch(runner_id, payload, _no_events, timeout_s + 30)
    except TimeoutError:
        return {"status": "failed", "text": "", "exit_code": None,
                "error": "script timeout"}
    except RuntimeError as exc:        # offline, busy, dropped connection
        return {"status": "failed", "text": "", "exit_code": None, "error": str(exc)}
    status = result.get("status") or "failed"
    if status not in ("succeeded", "failed", "cancelled"):
        status = "failed"
    return {"status": status, "text": (result.get("text") or "")[-20000:],
            "exit_code": result.get("exit_code"),
            "error": (result.get("error") or "")[:2000],
            "runner_name": result.get("runner_name") or ""}


async def _running_flows(db) -> int:
    """Top-level flow runs in progress (sub-flows are part of their parent)."""
    return await db.scalar(sa.select(sa.func.count()).select_from(FlowRun).where(
        FlowRun.status == "running", FlowRun.parent_run_id.is_(None))) or 0


async def _drop_waiting_scripts(db, flow_run_id: str) -> None:
    """A cancelled run must not send the scripts still waiting for a busy machine."""
    from ..runners.hub import hub  # local import: avoids a cycle at module load

    for node_run_id in (await db.execute(sa.select(NodeRun.id).where(
            NodeRun.flow_run_id == flow_run_id, NodeRun.kind == "script"))).scalars():
        hub.abort_waiting(f"script-{node_run_id}")


def _state(node_run: NodeRun) -> dict[str, Any]:
    return {"status": node_run.status, "outputs": node_run.outputs or {},
            "error": node_run.error, "node_run_id": node_run.id,
            "attempt": node_run.attempt, "kind": node_run.kind,
            "started_at": node_run.started_at, "finished_at": node_run.finished_at}


def _cycle_groups(nodes: dict[str, dict], edges: list[dict]) -> dict[str, set[str]]:
    graph = {"nodes": list(nodes.values()), "edges": edges}
    return {key: comp for comp in sccs(graph) if len(comp) > 1 for key in comp}


def _cycle_entries(nodes: dict[str, dict], edges: list[dict],
                   groups: dict[str, set[str]]) -> dict[str, frozenset[str]]:
    """Which in-cycle predecessors a cycle member must not wait for the first time.

    Walks each cycle once on paper: a step goes when everything before it went.
    When nothing can go, the walk has met the way back, and one step is let in
    without its missing predecessors: rather one entered from outside, rather one
    where only a verdict or a condition is missing (that is what a way back looks
    like), then the first in graph order. Waiting only for steps that went earlier
    in this walk can never deadlock, and a step with an arrow from outside still
    waits for the in-cycle steps that really come before it.
    """
    order = {key: index for index, key in enumerate(nodes)}
    entries: dict[str, frozenset[str]] = {}
    for comp in {id(comp): comp for comp in groups.values()}.values():
        incoming = {key: incoming_edges(nodes, edges, key) for key in comp}
        went: set[str] = set()

        def missing(key: str, incoming=incoming, comp=comp, went=went) -> list[dict]:
            return [e for e in incoming[key] if e.get("from") in comp and e.get("from") not in went]

        def rank(key: str, incoming=incoming, comp=comp, missing=missing) -> tuple:
            plain = any((nodes[e["from"]].get("kind") != "decision")
                        and (e.get("condition") or "always").strip() in ("always", "on_success")
                        for e in missing(key))
            return (all(e.get("from") in comp for e in incoming[key]), plain, order[key])

        while left := sorted(comp - went, key=order.__getitem__):
            free = [key for key in left if not missing(key)]
            if free:
                went.update(free)
                continue
            reached = [key for key in left if len(missing(key)) < len(incoming[key])]
            key = min(reached, key=rank) if reached else left[0]
            entries[key] = frozenset(e["from"] for e in missing(key))
            went.add(key)
    return entries


def _settled(keys, states: dict[str, dict]) -> bool:
    """None of these steps is waiting for its turn, working or asking a human."""
    return not any((states.get(key) or {}).get("status") in ACTIVE for key in keys)


def _open_loops(key: str, incoming: list[dict], states: dict[str, dict],
                groups: dict[str, set[str]]) -> frozenset[str]:
    """The predecessors of `key` in a loop that still goes around, `key` being outside it.

    What such a step says now is the word of one round: "failed" here usually means that
    a repair is next. Nothing leaves the loop before it is over, or the steps after it
    would be passed over, or start without its work."""
    return frozenset(
        source for source in (edge.get("from") for edge in incoming)
        if source in groups and key not in groups[source]
        and not _settled(groups[source], states))


def _cycle_ignore(key: str, states: dict[str, dict],
                  entries: dict[str, frozenset[str]]) -> frozenset[str]:
    """The way back into a cycle must not hold the FIRST execution of its entry.
    Once the node has run (attempt >= 1), every predecessor counts again.
    A way back that was skipped never ran either: an entry passed over together with
    its loop must still get in when the step before the loop succeeds later."""
    if int((states.get(key) or {}).get("attempt") or 0) > 0:
        return frozenset()
    return frozenset(
        source for source in entries.get(key, ())
        if (states.get(source) or {}).get("status") in ("pending", "skipped")
        and int((states.get(source) or {}).get("attempt") or 0) == 0)


def _edge_taken(edge: dict, src: dict, context: dict) -> bool:
    """Is this (settled) predecessor's edge selected for the next node?

    A skipped step never ran, so nothing leads out of it, not even `always`. A
    decision that failed has no verdict; that is not the same as "no case matched",
    so its `default` edge is not taken either.
    """
    if src.get("status") == "skipped":
        return False
    condition = (edge.get("condition") or "always").strip()
    if src.get("kind") == "decision":
        if src.get("status") != "succeeded":
            return False
        verdict = (src.get("outputs") or {}).get("verdict")
        return verdict == condition or (condition == "default" and verdict is None)
    if condition == "on_success":
        return src["status"] == "succeeded"
    if condition == "on_failure":
        return src["status"] in ("failed", "cancelled")
    return evaluate_condition(condition, context)


def _readiness(incoming: list[dict], states: dict[str, dict],
               context: dict, join: str = "all",
               ignore_from: frozenset[str] = frozenset(),
               unfinished: frozenset[str] = frozenset()) -> tuple[bool, bool, str]:
    """Can the node run / must it be skipped / is there an error.

    `join` describes what a node with multiple inputs waits for:
      * "all" (default) — the terminal state of ALL branches (classic join),
      * "any" — the first settled branch is enough; the rest may still be running
        (useful for racing two approaches or a fast fallback route).

    `unfinished` are the sources that ended but may still run again (`_open_loops`).
    """
    incoming = [e for e in incoming if e.get("from") not in ignore_from]
    if not incoming:
        return True, False, ""
    taken_any = False
    taken_other = False
    all_terminal = True
    on_success_total = 0
    on_success_ok = 0
    for edge in incoming:
        src = states.get(edge.get("from"))
        if src is None:
            continue
        if src["status"] not in TERMINAL or edge.get("from") in unfinished:
            all_terminal = False
            continue
        try:
            ok = _edge_taken(edge, src, context)
        except ValueError as exc:
            return False, False, str(exc)
        if ok:
            taken_any = True
            if (edge.get("condition") or "always").strip() != "on_success":
                taken_other = True
        if (edge.get("condition") or "always").strip() == "on_success":
            on_success_total += 1
            if src["status"] == "succeeded":
                on_success_ok += 1
    if not all_terminal:
        if join == "any" and taken_any:
            return True, False, ""
        return False, False, ""
    if join != "any" and on_success_total and on_success_ok < on_success_total:
        # join=all: every on_success predecessor must have succeeded; a
        # failed one means partial state — only a non-on_success edge
        # (e.g. on_failure) may still take the node.
        return (taken_other, not taken_other, "")
    return (taken_any, not taken_any, "")


async def _get_node_run(s, flow_run_id: str, key: str) -> NodeRun | None:
    return (await s.execute(sa.select(NodeRun).where(
        NodeRun.flow_run_id == flow_run_id, NodeRun.node_key == key))).scalars().first()


# --------------------------------------------------------------------------- #
#  Rerun from a node
# --------------------------------------------------------------------------- #
class RerunError(ValueError):
    """The rerun cannot be started (bad node, missing run) — the API answers 400."""


async def _terminal_turns(turn_ids: list[str], timeout: float = 12.0) -> None:
    """Wait until the turns we cancelled have settled (best effort).

    A turn writes its final status into its `NodeRun` (`runner._finalize`). If that
    write landed after we cleared the row, the node would come back as `cancelled`
    instead of `pending` and the run would never pick it up again.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    pending = list(turn_ids)
    while pending and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.25)
        async with session_scope() as s:
            rows = (await s.execute(sa.select(Turn).where(Turn.id.in_(pending)))).scalars().all()
            pending = [t.id for t in rows if t.status not in TERMINAL_TURNS]


TERMINAL_TURNS = {"succeeded", "failed", "cancelled", "timeout"}


async def apply_rerun(flow_run_id: str, node_key: str,
                      retry_turn_id: str | None = None) -> dict[str, Any]:
    """Run a flow run again **from** `node_key` — that node and everything below it.

    The nodes above the chosen one keep their outputs and are not touched: a mistake
    in step 3 does not cost steps 1-2. Everything that (directly or not) depends on
    the chosen node is reset to `pending` and runs again with the same upstream
    results — the engine does the rest, exactly as in a fresh run.

    Safe on a finished, failed, cancelled or still running run: the nodes of the
    rerun set are stopped first (their tasks *and* their turns), then their rows are
    cleared.

    `retry_turn_id` is the chat's "Retry" on the node's own turn: the caller queues
    that turn again, so the node keeps it and goes straight to `running` — the run
    waits for it instead of creating a second one.
    """
    from ..runner import runner  # local import: avoids a cycle at module load

    async with session_scope() as s:
        flow_run = await s.get(FlowRun, flow_run_id)
        if flow_run is None:
            raise RerunError("run does not exist")
        flow = await s.get(Flow, flow_run.flow_id)
        graph = await versions.graph_for_run(s, flow_run, flow)
        nodes = {n["key"]: n for n in graph.get("nodes", []) if n.get("key")}
        node = nodes.get(node_key)
        if node is None:
            raise RerunError(f"the flow has no node '{node_key}'")
        if not is_runnable(node.get("kind")):
            raise RerunError(f"node '{node_key}' is a {node.get('kind')} — nothing to run")
        targets = downstream_of(graph, node_key)
        runs = {r.node_key: r for r in (await s.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == flow_run_id))).scalars().all()}
        rows = [runs[key].id for key in targets if key in runs
                and runs[key].status in ("pending", "running", "waiting")]
        # Every turn at work for these steps: a step done by several agents has one each.
        at_work = (await s.execute(sa.select(Turn.id).where(
            Turn.node_run_id.in_(rows),
            Turn.status.in_(("queued", "running", "waiting_approval"))))).scalars()
        active_turns = sorted({*at_work, *(r.turn_id for r in runs.values()
                                           if r.id in rows and r.turn_id)} - {retry_turn_id})

    cancelled_nodes = await supervisor.cancel_nodes(flow_run_id, targets)
    for turn_id in active_turns:
        with contextlib.suppress(Exception):
            await runner.request_cancel(turn_id)
    await _terminal_turns(active_turns)

    async with session_scope() as s:
        flow_run = await s.get(FlowRun, flow_run_id)
        if flow_run is None:                       # deleted while we were stopping things
            raise RerunError("run does not exist")
        for key in targets:
            node_run = await _get_node_run(s, flow_run_id, key)
            if node_run is None:                   # never created (e.g. a node added later)
                node_run = NodeRun(flow_run_id=flow_run_id, node_key=key,
                                   kind=(nodes.get(key) or {}).get("kind", "agent"))
                s.add(node_run)
            held = retry_turn_id and key == node_key and (node_run.outputs or {}).get("held")
            node_run.outputs = {"held": True} if held else {}
            node_run.error = ""
            node_run.finished_at = None
            if retry_turn_id and key == node_key:
                node_run.status = "running"
                node_run.started_at = utcnow()
                node_run.attempt += 1
                continue
            node_run.status = "pending"
            node_run.attempt = 0
            node_run.started_at = None
            node_run.turn_id = None
            node_run.session_id = None
        if flow_run.status != "running":
            # with a limit on running flows a finished run queues up again (a chat
            # "Retry" does not: its turn is queued already and runs on its own)
            limited = (not retry_turn_id and not flow_run.parent_run_id
                       and (await get_limits(s)).max_flows)
            flow_run.status = "pending" if limited else "running"
        flow_run.finished_at = None
        flow_run.error = ""
        if not retry_turn_id:                      # a new start, told like the first one
            flow_run.context = {**(flow_run.context or {}), "start_told": False}
        # The run's duration is measured from this rerun, not from the first
        # launch — otherwise it spans the idle gap between the two attempts.
        flow_run.started_at = utcnow()
        retried = await _get_node_run(s, flow_run_id, node_key) if retry_turn_id else None
        retried_id = retried.id if retried else None
    if retried_id:
        supervisor.follow(flow_run_id, node_key, retried_id, retry_turn_id)
    supervisor.launch(flow_run_id)
    await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.rerun", "node": node_key,
                                             "nodes": targets})
    log.info("flow_run %s: rerun from %s (%s nodes)", flow_run_id, node_key, len(targets))
    return {"ok": True, "node": node_key, "rerun": targets,
            "cancelled_nodes": cancelled_nodes, "cancelled_turns": len(active_turns)}


OPEN = ("pending", "running", "waiting")


async def leave_out(flow_run_id: str, node_key: str) -> dict[str, Any]:
    """Go on, or finish, as if the step were not in the flow: for a step at the end that
    failed or is not wanted after all. Its work stays undone; the run is then judged by the
    other steps, so one that failed only there ends as succeeded and can be merged.

    Running the step again (`apply_rerun`) takes it back in.
    """
    async with session_scope() as s:
        flow_run = await s.get(FlowRun, flow_run_id)
        if flow_run is None:
            raise RerunError("run does not exist")
        graph = await versions.graph_for_run(s, flow_run, await s.get(Flow, flow_run.flow_id))
        runs = {r.node_key: r for r in (await s.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == flow_run_id))).scalars().all()}
        node_run = runs.get(node_key)
        if node_run is None:
            raise RerunError(f"the run has no step '{node_key}'")
        after = [key for key in downstream_of(graph, node_key)
                 if key != node_key and key in runs and runs[key].status in OPEN]
        if after:
            raise RerunError(f"steps after it have not ended yet: {', '.join(after)}")
        # In one statement: the run may be starting this very step.
        done = await s.execute(sa.update(NodeRun).where(
            NodeRun.id == node_run.id, NodeRun.status.in_(("failed", "cancelled", "pending")))
            .values(status="skipped", finished_at=node_run.finished_at or utcnow(), error="",
                    outputs={**(node_run.outputs or {}), "left_out": {"error": node_run.error or ""}})
            .execution_options(synchronize_session=False))
        if not done.rowcount:
            raise RerunError("only a step that failed, was stopped or has not started can be left out")
        others = [r.node_key for r in runs.values() if r.id != node_run.id
                  and r.status in ("failed", "cancelled", *OPEN)]
        finish = flow_run.status in ("failed", "cancelled") and not others
        if finish:
            # The engine closes it like any other run. The time between is not run time.
            if flow_run.started_at and flow_run.finished_at:
                flow_run.started_at = utcnow() - (flow_run.finished_at - flow_run.started_at)
            flow_run.status, flow_run.finished_at, flow_run.error = "running", None, ""
        elif flow_run.error.startswith("failed nodes: "):
            flow_run.error = "failed nodes: " + ", ".join(
                r.node_key for r in runs.values() if r.node_key in others
                and r.status in ("failed", "cancelled"))
    if finish:
        supervisor.launch(flow_run_id)
    await bus.publish(f"flow:{flow_run_id}", {"kind": "node.left_out", "node": node_key})
    return {"ok": True, "node": node_key, "finishes": finish, "others": others}


supervisor = FlowSupervisor()
