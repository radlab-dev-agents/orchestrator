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
  * all agent nodes of one flow run work in THE SAME working tree — otherwise the
    reviewing agent would not see what the coding agent changed.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import uuid
from typing import Any

import sqlalchemy as sa

from ..config import settings
from ..db import session_scope
from ..models import Agent, ChatSession, CommandDef, Flow, FlowRun, NodeRun, Project, Turn, utcnow
from ..realtime import bus
from ..sanitize import clean, clean_text
from ..services import worktrees
from .order import NOT_RUNNABLE, downstream_of, incoming_edges, is_runnable
from .templates import TemplateRenderError, build_context, evaluate_condition, render

log = logging.getLogger("orchestrator.flows")

TERMINAL = {"succeeded", "failed", "skipped", "cancelled"}
# Kinds that get no node run at all — a note is only drawn (same set as order.py).
WILDCARD_KINDS = NOT_RUNNABLE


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
    return value


class FlowSupervisor:
    """Keeps one asyncio task per active flow run."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task] = {}
        # (flow_run_id, node_key) -> task. The key (not just a set) is what makes a
        # rerun possible: "cancel THAT node and nothing else" needs to find it.
        self._node_tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._stopping = False

    async def start(self) -> None:
        async with session_scope() as s:
            active = (await s.execute(sa.select(FlowRun).where(
                FlowRun.status.in_(("pending", "running"))))).scalars().all()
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
            return
        task = asyncio.create_task(self._run(flow_run_id), name=f"flow-{flow_run_id}")
        self._tasks[flow_run_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(flow_run_id, None))

    # ------------------------------------------------------------------ main loop
    async def _run(self, flow_run_id: str) -> None:
        try:
            await self._prepare(flow_run_id)
            while not self._stopping:
                async with session_scope() as s:
                    flow_run = await s.get(FlowRun, flow_run_id)
                    if flow_run is None:
                        return
                    if flow_run.status not in ("pending", "running"):
                        return
                    flow = await s.get(Flow, flow_run.flow_id)
                    graph = (flow.graph or {}) if flow else {}
                    nodes = {n["key"]: n for n in graph.get("nodes", []) if n.get("key")}
                    edges = graph.get("edges", []) or []
                    runs = (await s.execute(sa.select(NodeRun).where(
                        NodeRun.flow_run_id == flow_run_id))).scalars().all()
                    states = {r.node_key: _state(r) for r in runs}

                busy = any(st["status"] in ("pending", "running", "waiting")
                           for st in states.values())
                # 1) schedule newly ready nodes
                started_any = await self._start_ready(flow_run_id, nodes, edges, states)

                if not busy and not started_any:
                    # 2) close the run
                    await self._finish(flow_run_id, states)
                    return
                await asyncio.sleep(0.6)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("flow_run %s crashed", flow_run_id)
            await self._fail(flow_run_id, f"{type(exc).__name__}: {exc}")

    async def _prepare(self, flow_run_id: str) -> None:
        """Creates node_run records and (optionally) one shared worktree for the flow."""
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            if flow_run is None:
                return
            flow = await s.get(Flow, flow_run.flow_id)
            graph = (flow.graph or {}) if flow else {}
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
                isolate = bool(ctx.get("isolate", False))
                if project and isolate and await worktrees.is_git_repo(project.root_path):
                    try:
                        wt = await worktrees.create_worktree(
                            project.root_path, flow_run_id, prefix="flow")
                        ctx["worktree_path"] = wt.path
                        ctx["worktree_branch"] = wt.branch
                        ctx["base_root"] = project.root_path
                    except worktrees.GitError as exc:
                        ctx["worktree_error"] = str(exc)
                if project:
                    ctx.setdefault("base_root", project.root_path)
            flow_run.context = ctx
            await s.flush()

    async def _start_ready(self, flow_run_id: str, nodes: dict[str, dict],
                           edges: list[dict], states: dict[str, dict]) -> bool:
        started = False
        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            if flow_run is None:
                return False
            context = build_context(flow_run.inputs or {}, states,
                                    {"id": flow_run.id, "status": flow_run.status})
            for key, state in states.items():
                if state["status"] != "pending":
                    continue
                node = nodes.get(key)
                if node is None:
                    continue
                incoming = incoming_edges(nodes, edges, key)
                ready, skip, error = _readiness(incoming, states, context,
                                                str(node.get("join") or "all"))
                if error:
                    node_run = await _get_node_run(s, flow_run_id, key)
                    if node_run:
                        node_run.status = "failed"
                        node_run.error = error
                        node_run.finished_at = utcnow()
                    started = True
                    continue
                if skip:
                    node_run = await _get_node_run(s, flow_run_id, key)
                    if node_run:
                        node_run.status = "skipped"
                        node_run.finished_at = utcnow()
                        node_run.outputs = {"reason": "no incoming edge was selected"}
                    started = True
                    continue
                if not ready:
                    continue
                node_run = await _get_node_run(s, flow_run_id, key)
                if node_run is None:
                    continue
                node_run.attempt += 1
                node = dict(node)
                node["_context"] = context
                node["_flow_run_id"] = flow_run_id
                node["_node_run_id"] = node_run.id
                if node.get("kind") == "approval":
                    node_run.status = "waiting"
                    node_run.started_at = utcnow()
                    started = True
                    await bus.publish(f"flow:{flow_run_id}", {
                        "kind": "node.waiting", "node": key, "message": node.get("message", "")})
                    continue
                node_run.status = "running"
                node_run.started_at = utcnow()
                task = asyncio.create_task(self._run_node(node))
                slot = (flow_run_id, key)
                self._node_tasks[slot] = task
                task.add_done_callback(lambda _t, s=slot: self._node_tasks.pop(s, None))
                started = True
        return started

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
            else:
                await self._set_node(node_run_id, flow_run_id, "succeeded",
                                     outputs={"text": f"skipped unknown node kind: {kind}"})
        except Exception as exc:
            log.exception("node %s crashed", key)
            await self._set_node(node_run_id, flow_run_id, "failed",
                                 error=f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ nodes
    async def _run_agent_node(self, node: dict) -> None:
        from ..runner import runner  # local import: avoids a cycle

        flow_run_id = node["_flow_run_id"]
        node_run_id = node["_node_run_id"]
        context = node["_context"]
        try:
            # render(..., strict=False): a missing variable does not kill the node —
            # typos in node keys are caught by graph validation (referenced_nodes).
            prompt = render(node.get("prompt") or "", context, strict=False)
        except TemplateRenderError as exc:
            await self._set_node(node_run_id, flow_run_id, "failed", error=str(exc))
            return

        async with session_scope() as s:
            flow_run = await s.get(FlowRun, flow_run_id)
            agent = await s.get(Agent, node.get("agent_id") or "")
            if agent is None:
                await self._set_node(node_run_id, flow_run_id, "failed",
                                     error="node has no agent assigned")
                return
            if (agent.project_id and flow_run.project_id
                    and agent.project_id != flow_run.project_id):
                # the agent is bound to another project — never run it here
                await self._set_node(node_run_id, flow_run_id, "failed",
                                     error="the agent belongs to another project")
                return
            ctx = flow_run.context or {}
            workdir = ctx.get("worktree_path") or ctx.get("base_root") or ""
            session = ChatSession(
                agent_id=agent.id,
                project_id=flow_run.project_id,
                workspace_id=None,
                title=f"flow {flow_run_id[:8]} / {node['key']}",
                origin="flow",
                isolate_worktree=False,           # we share the worktree of the whole flow
                working_dir=workdir,
            )
            s.add(session)
            await s.flush()
            last = (await s.execute(sa.select(Turn.seq).where(
                Turn.session_id == session.id).order_by(Turn.seq.desc()).limit(1))).scalar()
            schema = node.get("output_schema")
            turn = Turn(session_id=session.id, seq=(last or 0) + 1, prompt=prompt,
                        status="queued", node_run_id=node_run_id,
                        effort=turn_effort(node),
                        output_schema=schema if isinstance(schema, dict) else None)
            s.add(turn)
            await s.flush()
            turn_id, session_id = turn.id, session.id
            node_run = await s.get(NodeRun, node_run_id)
            if node_run:
                node_run.session_id = session_id
                node_run.turn_id = turn_id
                node_run.outputs = {**(node_run.outputs or {}), "prompt": prompt[:20000]}
        await bus.publish(f"flow:{flow_run_id}", {
            "kind": "node.turn", "node": node["key"], "turn_id": turn_id})
        await runner.enqueue_turn(turn_id, priority=50)

        # wait for the terminal turn state (restart-safe: we read it from the database)
        status = await self._await_turn(turn_id)
        async with session_scope() as s:
            turn = await s.get(Turn, turn_id)
            outputs = {"text": (turn.result_text if turn else "")[:20000],
                       "structured": ((turn.output or {}).get("structured") if turn else None)}
            node_run = await s.get(NodeRun, node_run_id)
            if node_run:
                node_run.outputs = {**(node_run.outputs or {}), **outputs}
            final = {"succeeded": "succeeded", "cancelled": "cancelled"}.get(status, "failed")
        await self._set_node(node_run_id, flow_run_id, final,
                             error="" if final == "succeeded" else f"turn: {status}")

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
        cwd = ctx.get("worktree_path") or ctx.get("base_root") or str(settings.data_dir)
        try:
            command, timeout_s, runner_id = resolve_script(node, definition, context)
        except ValueError as exc:      # also TemplateRenderError — a broken template
            await self._set_node(node_run_id, flow_run_id, "failed", error=str(exc))
            return
        result = await run_script(command, cwd=cwd, timeout_s=timeout_s,
                                  runner_id=runner_id,
                                  project_root=ctx.get("base_root") or "")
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

    async def _set_node(self, node_run_id: str, flow_run_id: str, status: str,
                        outputs: dict | None = None, error: str = "") -> None:
        async with session_scope() as s:
            node_run = await s.get(NodeRun, node_run_id)
            if node_run is None:
                return
            node_run.status = status
            node_run.finished_at = utcnow()
            node_run.error = clean_text(error or "", 4000)
            if outputs:
                # Script output is raw shell text — U+0000 in it would break the
                # JSONB column exactly like it broke `run_events` (see sanitize.py).
                node_run.outputs = clean({**(node_run.outputs or {}), **outputs})
        await bus.publish(f"flow:{flow_run_id}", {
            "kind": "node.finished", "node_run_id": node_run_id, "status": status})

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
                stat = await worktrees.diff_stat(wt)
                patch = await worktrees.diff_patch(wt)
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
        async with session_scope() as s:
            fr = await s.get(FlowRun, flow_run_id)
            if fr:
                ctx = dict(fr.context or {})
                ctx["result"] = result
                fr.context = ctx
        await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.finished",
                                                 "status": status, "result": result})
        await bus.publish("global", {"kind": "flow.finished", "flow_run_id": flow_run_id,
                                     "status": status})
        log.info("flow_run %s finished: %s", flow_run_id, status)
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
                     runner_id: str | None = None, project_root: str = "") -> dict:
    """Runs one shell command — locally, or on a remote machine when the command's
    definition says so. Both paths return the same shape, so the caller never
    cares where the work happened: {status, text, exit_code, error, runner_name?}.
    """
    if runner_id:
        return await _run_remote_script(runner_id, command, cwd=cwd,
                                        project_root=project_root, timeout_s=timeout_s)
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
                             project_root: str, timeout_s: float) -> dict:
    """Dispatches a `script` job to a remote worker (`run-worker.sh`).

    The worker runs the shell command on its machine and sends the output back;
    paths travel as server paths — the worker maps them with its own `--path-map`.
    """
    from ..runners.hub import hub  # local import: avoids a cycle at module load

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

    payload = {"kind": "script", "turn_id": f"script-{uuid.uuid4().hex[:24]}",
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


def _state(node_run: NodeRun) -> dict[str, Any]:
    return {"status": node_run.status, "outputs": node_run.outputs or {},
            "error": node_run.error, "node_run_id": node_run.id,
            "attempt": node_run.attempt, "kind": node_run.kind}


def _readiness(incoming: list[dict], states: dict[str, dict],
               context: dict, join: str = "all") -> tuple[bool, bool, str]:
    """Can the node run / must it be skipped / is there an error.

    `join` describes what a node with multiple inputs waits for:
      * "all" (default) — the terminal state of ALL branches (classic join),
      * "any" — the first settled branch is enough; the rest may still be running
        (useful for racing two approaches or a fast fallback route).
    """
    if not incoming:
        return True, False, ""
    taken_any = False
    all_terminal = True
    for edge in incoming:
        src = states.get(edge.get("from"))
        if src is None:
            continue
        if src["status"] not in TERMINAL:
            all_terminal = False
            continue
        condition = (edge.get("condition") or "always").strip()
        if condition == "on_success":
            ok = src["status"] == "succeeded"
        elif condition == "on_failure":
            ok = src["status"] in ("failed", "cancelled")
        else:
            try:
                ok = evaluate_condition(condition, context)
            except ValueError as exc:
                return False, False, str(exc)
        if ok:
            taken_any = True
    if not all_terminal:
        if join == "any" and taken_any:
            return True, False, ""
        return False, False, ""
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


async def apply_rerun(flow_run_id: str, node_key: str) -> dict[str, Any]:
    """Run a flow run again **from** `node_key` — that node and everything below it.

    The nodes above the chosen one keep their outputs and are not touched: a mistake
    in step 3 does not cost steps 1-2. Everything that (directly or not) depends on
    the chosen node is reset to `pending` and runs again with the same upstream
    results — the engine does the rest, exactly as in a fresh run.

    Safe on a finished, failed, cancelled or still running run: the nodes of the
    rerun set are stopped first (their tasks *and* their turns), then their rows are
    cleared.
    """
    from ..runner import runner  # local import: avoids a cycle at module load

    async with session_scope() as s:
        flow_run = await s.get(FlowRun, flow_run_id)
        if flow_run is None:
            raise RerunError("run does not exist")
        flow = await s.get(Flow, flow_run.flow_id)
        graph = (flow.graph if flow else {}) or {}
        nodes = {n["key"]: n for n in graph.get("nodes", []) if n.get("key")}
        node = nodes.get(node_key)
        if node is None:
            raise RerunError(f"the flow has no node '{node_key}'")
        if not is_runnable(node.get("kind")):
            raise RerunError(f"node '{node_key}' is a {node.get('kind')} — nothing to run")
        targets = downstream_of(graph, node_key)
        runs = {r.node_key: r for r in (await s.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == flow_run_id))).scalars().all()}
        active_turns = [runs[key].turn_id for key in targets
                        if key in runs and runs[key].turn_id
                        and runs[key].status in ("pending", "running", "waiting")]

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
            node_run.status = "pending"
            node_run.outputs = {}
            node_run.error = ""
            node_run.started_at = None
            node_run.finished_at = None
            node_run.turn_id = None
            node_run.session_id = None
        flow_run.status = "running"
        flow_run.finished_at = None
        flow_run.error = ""
    supervisor.launch(flow_run_id)
    await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.rerun", "node": node_key,
                                             "nodes": targets})
    log.info("flow_run %s: rerun from %s (%s nodes)", flow_run_id, node_key, len(targets))
    return {"ok": True, "node": node_key, "rerun": targets,
            "cancelled_nodes": cancelled_nodes, "cancelled_turns": len(active_turns)}


supervisor = FlowSupervisor()
