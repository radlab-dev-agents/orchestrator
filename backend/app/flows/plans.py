"""Plans — a chain of flows, executed as **one run**.

A chain in **Planned** is a *drawing*: flow after flow, each arrow saying what starts
the next one. Until now the drawing only ever became a pile of ordinary triggers, which
works while you want the line to be a *schedule* — but not when you want to say "run this
line now, from the top, and tell me how far it got".

This module is the other half: a **plan run** walks the steps of a chain in order,
starting one flow run at a time and waiting for it to finish. One row to watch, one row
to cancel, one worktree, and the output of the flow that just finished is handed to the
flow that comes next.

The rules, in one place — everything here follows them:

* **Order.** Steps run in the order the chain stores them (`position`), one at a time.
  A step starts only after the previous one reached a final state.
* **Arrows.** The arrow into a step is a condition (`any` / `succeeded` / `failed`, the
  same `source_outcome` the trigger of that step carries). When the previous flow
  finished in a way the arrow does not accept, the plan stops and the remaining steps
  are marked `skipped` — nothing is run behind your back.
* **Inputs.** Every step gets the plan's own `inputs` (what you typed when starting it)
  and, from the second step on, `inputs.upstream` — the finished run of the previous
  flow: its status and its result (`upstream.result.nodes.<key>.structured|text`). A
  step also keeps the `inputs` of its own trigger, so a line that was scheduled before
  still sees what that trigger was configured to pass.
* **Blocks.** What is set on a block (inputs, [[KEY]] values, files, the copy it works on,
  notifications — `services/run_settings.py`) holds for the run of its flow, over what the
  flow itself says. It is frozen when the plan starts.
* **One tree.** With `isolate` the plan gets a single git worktree for the whole line
  and every flow run inside it works in that tree — so the reviewing flow sees what the
  coding flow changed, and the whole plan is one branch to merge (see the plan's
  `/diff` and `/merge`). Without it, every flow works as its block or the flow itself says:
  in the project directory, or on a copy of its own — then the next flow sees its changes
  only once they are merged, which is why a step waits until the run before it has merged.
* **Durable.** Step rows are written when the plan starts (a snapshot: editing the
  chain mid-run changes nothing) and the position lives in the database, so a restart
  of the app resumes the plan where it was — the flow run in flight is resumed by the
  flow engine, the plan only keeps waiting for it.
* **Snapshot.** `position`, `flow_id` and `condition` are frozen per step at start; the
  flow's *name* is copied too, so history still reads well after a rename.

The plan runs are *not* a second scheduler: a chain that should fire on a cron keeps its
triggers, and those triggers still work exactly as before (the flow engine fires them
when a run of the watched flow ends) for as long as the plan is switched on. To keep the two from doubling each other, a flow
run that belongs to a plan run does not fire the triggers of **that plan's own chain** —
see `services/triggers.fire_flow_run_triggers`.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging

import sqlalchemy as sa

from ..db import session_scope
from ..models import (
    Flow,
    FlowChain,
    FlowRun,
    NodeRun,
    PlanRun,
    PlanStepRun,
    Project,
    Trigger,
    Turn,
    utcnow,
)
from ..realtime import bus
from ..services import notify_rules, run_check, run_settings, versions, worktrees
from ..services.triggers import outcome_matches
from .engine import supervisor as flow_supervisor

log = logging.getLogger("syqenza.plans")

# A step, or the whole plan, is finished — nothing will change it again.
STEP_DONE = {"succeeded", "failed", "skipped", "cancelled"}
PLAN_DONE = {"succeeded", "failed", "cancelled"}
STEP_ACTIVE = ("pending", "running")
# How often the executor asks whether the flow it started has finished. The flow engine
# polls its own nodes every 0.6 s, so a tighter loop here would only add queries.
POLL_S = 0.7
# Result text of the previous flow travels into the next one's `inputs.upstream` — cut
# so a chatty flow cannot blow up the next prompt (or the JSON column) by accident.
MAX_UPSTREAM_TEXT = 2000


# --------------------------------------------------------------------------- #
#  Starting: the drawing becomes a snapshot of steps
# --------------------------------------------------------------------------- #
def step_condition(trigger: Trigger | None) -> str:
    """What the arrow into a step accepts: a `flow_run` arrow its outcome, anything else `any`.

    A cron or a webhook arrow says nothing about the flow before it — the step is started
    by its own clock, so inside a plan (which always arrives from the step before) it can
    only mean "carry on".
    """
    if trigger is not None and trigger.kind == "flow_run":
        return trigger.source_outcome or "any"
    return "any"


async def create_plan_run(db, chain: FlowChain, *, inputs: dict | None = None,
                          isolate: bool = False, source: str = "ui",
                          files: dict | None = None, typed: dict | None = None) -> PlanRun:
    """Turns a chain into a plan run (and its step rows) — nothing is launched yet.

    Split out of the route so a test (and a future trigger kind) can prepare a run
    without an asyncio task: `supervisor.launch(plan.id)` is the only remaining step.
    """
    steps = [step for step in (chain.steps or []) if isinstance(step, dict) and step.get("flow_id")]
    flow_ids = {step["flow_id"] for step in steps}
    trigger_ids = {step.get("trigger_id") for step in steps if step.get("trigger_id")}
    flows = ({flow.id: flow for flow in (await db.execute(
        sa.select(Flow).where(Flow.id.in_(flow_ids)))).scalars().all()} if flow_ids else {})
    triggers = ({row.id: row for row in (await db.execute(
        sa.select(Trigger).where(Trigger.id.in_(trigger_ids)))).scalars().all()}
        if trigger_ids else {})

    # The triggers this plan drives itself are frozen here, not looked up on every
    # finished run: a chain edited (or deleted) while the plan is in flight must not
    # change the answer to "which arrows must stay out of the way" (see
    # `services/triggers.plan_owned_triggers`).
    driven = sorted({step["trigger_id"] for step in steps if step.get("trigger_id")})
    plan = PlanRun(chain_id=chain.id, chain_name=chain.name, status="pending",
                   inputs=dict(inputs or {}),
                   context={"origin": source, "driven_triggers": driven,
                            "blocks": [await run_settings.block_of(
                                db, triggers.get(step.get("trigger_id") or "")) for step in steps]}
                   | ({"files": files} if files else {})
                   | ({"vars": typed} if typed else {}),
                   isolated=bool(isolate), total=len(steps), position=0)
    db.add(plan)
    await db.flush()
    for position, step in enumerate(steps):
        trigger = triggers.get(step.get("trigger_id") or "")
        flow = flows.get(step["flow_id"])
        db.add(PlanStepRun(
            plan_run_id=plan.id, position=position, flow_id=step["flow_id"],
            flow_name=flow.name if flow else "", condition=step_condition(trigger),
            trigger_id=trigger.id if trigger else None))
    await db.flush()
    return plan


# --------------------------------------------------------------------------- #
#  The executor
# --------------------------------------------------------------------------- #
class PlanSupervisor:
    """One asyncio task per plan run in flight — and the loop that walks its steps."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task] = {}
        self._stopping = False

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        """Picks up the plans that were running when the process last stopped."""
        async with session_scope() as db:
            rows = (await db.execute(sa.select(PlanRun).where(
                PlanRun.status.in_(("pending", "running"))))).scalars().all()
            ids = [row.id for row in rows]
        for plan_run_id in ids:
            log.info("resuming plan_run %s", plan_run_id[:8])
            self.launch(plan_run_id)

    async def stop(self) -> None:
        self._stopping = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def launch(self, plan_run_id: str) -> None:
        if plan_run_id in self._tasks and not self._tasks[plan_run_id].done():
            return
        task = asyncio.create_task(self._run(plan_run_id), name=f"plan-{plan_run_id}")
        self._tasks[plan_run_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(plan_run_id, None))

    def is_running(self, plan_run_id: str) -> bool:
        task = self._tasks.get(plan_run_id)
        return task is not None and not task.done()

    # ------------------------------------------------------------------ the loop
    async def _run(self, plan_run_id: str) -> None:
        """One action per iteration: open a step, wait for it, or close the plan.

        Written as a state machine over the rows in the database rather than a `for`
        over a list, because that is exactly what makes a restart cheap: whatever the
        state of the steps, the next iteration picks up from it.
        """
        try:
            await self._mark(plan_run_id, "running")
            while not self._stopping:
                plan, steps = await self._load(plan_run_id)
                if plan is None:
                    return
                if plan.status == "cancelled":
                    await self.close(plan_run_id, "cancelled", "the plan was cancelled")
                    return
                index = next((i for i, step in enumerate(steps)
                              if step.status in STEP_ACTIVE), None)
                if index is None:
                    await self._finish(plan_run_id)
                    return
                step = steps[index]
                if step.status == "pending":
                    blocked = _arrow_blocks(steps, index)
                    if blocked:
                        await self._skip_rest(plan_run_id, steps, index, blocked)
                        await self._finish(plan_run_id)
                        return
                    await self._open_step(plan_run_id, step.position)
                    continue
                await self._watch(plan_run_id, step)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a crashed plan must say so, not hang
            log.exception("plan_run %s crashed", plan_run_id)
            await self.close(plan_run_id, "failed", f"{type(exc).__name__}: {exc}")

    async def _load(self, plan_run_id: str) -> tuple[PlanRun | None, list[PlanStepRun]]:
        async with session_scope() as db:
            plan = await db.get(PlanRun, plan_run_id)
            if plan is None:
                return None, []
            steps = (await db.execute(
                sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan_run_id)
                .order_by(PlanStepRun.position))).scalars().all()
            return plan, list(steps)

    async def _mark(self, plan_run_id: str, status: str) -> None:
        async with session_scope() as db:
            plan = await db.get(PlanRun, plan_run_id)
            if plan is None or plan.status in PLAN_DONE:
                return
            plan.status = status
            if plan.started_at is None:
                plan.started_at = utcnow()
        await self._publish(plan_run_id, {"kind": "plan.started", "status": status})

    # ------------------------------------------------------------- one step: start
    async def _open_step(self, plan_run_id: str, position: int) -> None:
        """Creates the flow run of one step and hands it to the flow engine."""
        flow_run_id = problem = ""
        step_view: dict = {}
        async with session_scope() as db:
            plan = await db.get(PlanRun, plan_run_id)
            if plan is None or plan.status == "cancelled":
                return
            steps = list((await db.execute(
                sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan_run_id)
                .order_by(PlanStepRun.position))).scalars().all())
            step = next((item for item in steps if item.position == position), None)
            if step is None:
                return
            flow = await db.get(Flow, step.flow_id)
            if flow is None:
                step.status = "failed"
                step.error = "the flow of this step no longer exists"
                step.finished_at = utcnow()
                await db.flush()
                await self._publish(plan_run_id, {"kind": "step.finished", "position": position,
                                                  "status": "failed"})
                return
            block = await _block(db, plan, step)
            inputs, upstream = await _step_inputs(db, plan, steps, step, block)
            # A global flow has no project of its own: it runs in the plan's.
            project_id = flow.project_id
            if not project_id and plan.chain_id:
                chain = await db.get(FlowChain, plan.chain_id)
                project_id = chain.project_id if chain else None
            tree = await _plan_worktree(db, plan, project_id)
            # One copy for the plan: it owns the tree, a step never makes one.
            own_copy = {"isolate": False} if plan.isolated else run_settings.copy_context(
                run_settings.copy_for(flow, block["safe_copy"]))
            context: dict = {
                **own_copy,
                "plan_run_id": plan.id,
                "plan_name": plan.chain_name,
                "plan_step": {"position": step.position, "total": plan.total,
                              "flow_name": step.flow_name or flow.name},
                "trigger": {"id": None, "kind": "plan",
                            "source": (plan.context or {}).get("origin") or "ui"},
            }
            context.update(tree)
            files = (plan.context or {}).get("files")
            if files:                  # every step of the line gets the plan's uploads
                context["files"] = files
            if block["files"]:
                context["block_files"] = block["files"]
            typed = (plan.context or {}).get("vars") or {}        # for this run, over the block's
            if typed := {key: {**(block["vars"].get(key) or {}), **(typed.get(key) or {})}
                         for key in {**block["vars"], **typed}}:
                context["vars"] = typed
            if upstream is not None:
                context["upstream"] = upstream
            run = FlowRun(flow_id=flow.id, project_id=project_id, status="pending",
                          inputs=inputs, context=context, started_at=utcnow())
            # A step missing [[KEY]] values never starts: its run is failed from the start.
            if problem := await run_check.refusal(db, flow, inputs, context.get("vars")):
                run.status, run.finished_at = "failed", utcnow()
                run.error = f"Run not started. {problem}"
                run.context = {**context, "result": {"nodes": {}, "status": "failed"}}
            db.add(run)
            await db.flush()
            await versions.stamp_run(db, run, flow)
            step.flow_run_id = run.id
            step.status = "running"
            step.started_at = utcnow()
            step.error = ""
            plan.position = position
            plan.status = "running"
            if plan.started_at is None:
                plan.started_at = utcnow()
            flow_run_id = run.id
            step_view = {"position": position, "flow_name": step.flow_name or flow.name,
                         "flow_run_id": run.id, "condition": step.condition}
            await db.flush()
        await self._publish(plan_run_id, {"kind": "step.started", **step_view})
        if problem:
            await flow_supervisor.refuse(flow_run_id)
        else:
            flow_supervisor.launch(flow_run_id)

    # -------------------------------------------------------------- one step: wait
    async def _watch(self, plan_run_id: str, step: PlanStepRun) -> None:
        """Waits for the flow run of a step, then writes its verdict on the step row."""
        flow_run_id = step.flow_run_id or ""
        if not flow_run_id:                     # a step that was never started
            await self._set_step(plan_run_id, step.id, "failed",
                                 "this step has no flow run to wait for")
            return
        while True:
            await asyncio.sleep(POLL_S)
            verdict: tuple[str, str, object] | None = None
            async with session_scope() as db:
                plan = await db.get(PlanRun, plan_run_id)
                if plan is None:
                    return
                if plan.status == "cancelled":
                    verdict = ("cancelled", "", None)
                else:
                    run = await db.get(FlowRun, flow_run_id)
                    if run is None:
                        verdict = ("failed", "the flow run of this step disappeared", None)
                    elif run.status not in STEP_ACTIVE and not flow_supervisor.is_busy(flow_run_id):
                        # the next flow builds on this one: it has to know when that is not there
                        refused = "" if (run.context or {}).get("merged") \
                            else (run.context or {}).get("merge_error")
                        verdict = (run.status, run.error or (f"Not merged: {refused}" if refused
                                                             else ""), run.finished_at)
            if verdict is None:
                continue
            status, error, finished_at = verdict
            if status == "cancelled":
                # cancelled from the outside while this step was running: stop the
                # flow first, then say so — the step must not look finished-but-running
                await cancel_flow_run(flow_run_id)
                await self._set_step(plan_run_id, step.id, "cancelled",
                                     "the plan was cancelled")
                return
            await self._set_step(plan_run_id, step.id, status, error, finished_at)
            return

    async def _set_step(self, plan_run_id: str, step_id: str, status: str, error: str = "",
                        finished_at=None) -> None:
        async with session_scope() as db:
            step = await db.get(PlanStepRun, step_id)
            if step is None or step.status in STEP_DONE:
                return
            step.status = status if status in STEP_DONE else "failed"
            if error:
                step.error = error[:4000]
            step.finished_at = finished_at or utcnow()
            position, flow_name = step.position, step.flow_name
        await self._publish(plan_run_id, {"kind": "step.finished", "position": position,
                                          "status": status, "flow_name": flow_name})

    # ------------------------------------------------------------------- the seams
    async def _skip_rest(self, plan_run_id: str, steps: list[PlanStepRun], index: int,
                         reason: str) -> None:
        """Marks the step that did not get its condition and everything after it."""
        async with session_scope() as db:
            rows = (await db.execute(
                sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan_run_id,
                                             PlanStepRun.position >= index))).scalars().all()
            for row in rows:
                if row.status in STEP_DONE:
                    continue
                row.status = "skipped"
                row.error = reason[:4000]
                row.finished_at = utcnow()
        await self._publish(plan_run_id, {"kind": "plan.stopped", "reason": reason})

    async def _finish(self, plan_run_id: str) -> None:
        """The last step is done — what does the plan as a whole say?

        Failed, when it stopped on a failure or the last flow that ran did not succeed.
        Succeeded, when it got to the end — including the case where a middle flow failed
        and an `on failure` arrow deliberately carried the line on to a recovery flow.
        """
        async with session_scope() as db:
            rows = list((await db.execute(
                sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan_run_id)
                .order_by(PlanStepRun.position))).scalars().all())
            ran = [row for row in rows if row.status in ("succeeded", "failed", "cancelled")]
            last = ran[-1] if ran else None
            if not rows:
                status, error = "failed", "the chain has no flows"
            elif last is not None and last.status in ("failed", "cancelled"):
                status = "failed"
                error = f"“{last.flow_name or 'flow'}” {last.status}"
                if last.error:
                    error += f": {last.error}"
            else:
                status, error = "succeeded", ""
            plan = await db.get(PlanRun, plan_run_id)
            if plan is None or plan.status in PLAN_DONE:
                return
            plan.status = status
            plan.error = error[:4000]
            plan.finished_at = utcnow()
        await self._publish(plan_run_id, {"kind": "plan.finished", "status": status})
        notify_rules.plan_ended(plan_run_id)

    async def close(self, plan_run_id: str, status: str, error: str) -> None:
        """Ends the plan without walking the rest — cancel, crash, nothing to run."""
        async with session_scope() as db:
            plan = await db.get(PlanRun, plan_run_id)
            if plan is None:
                return
            if status == "cancelled":
                rows = (await db.execute(
                    sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan_run_id,
                                                 PlanStepRun.status.in_(STEP_ACTIVE)))).scalars().all()
                for row in rows:
                    row.status = "cancelled"
                    row.error = row.error or error
                    row.finished_at = utcnow()
            plan.status = status
            plan.error = error[:4000]
            plan.finished_at = utcnow()
        await self._publish(plan_run_id, {"kind": f"plan.{status}", "status": status,
                                          "error": error})
        await bus.publish("global", {"kind": "plan.finished", "plan_run_id": plan_run_id,
                                     "status": status})
        notify_rules.plan_ended(plan_run_id)

    async def _publish(self, plan_run_id: str, payload: dict) -> None:
        with contextlib.suppress(Exception):     # a live view is never worth a failure
            await bus.publish(f"plan:{plan_run_id}", payload)


# --------------------------------------------------------------------------- #
#  The pieces around one step
# --------------------------------------------------------------------------- #
def _arrow_blocks(steps: list[PlanStepRun], index: int) -> str | None:
    """Does the arrow between step `index - 1` and step `index` let us through?

    `None` = yes (or there is no arrow — the head of the line). Otherwise the sentence
    that goes on the skipped steps, so the canvas explains itself instead of just
    showing a line that stopped.
    """
    if index <= 0:
        return None
    previous, step = steps[index - 1], steps[index]
    if previous.status in STEP_ACTIVE:
        return None
    if outcome_matches(step.condition, previous.status):
        return None
    return (f"“{previous.flow_name or 'the previous flow'}” finished {previous.status} and the "
            f"arrow into “{step.flow_name or 'the next flow'}” only continues on "
            f"{step.condition}")


def _upstream(step: PlanStepRun, run: FlowRun) -> dict:
    """What the next flow gets to know about the flow that just finished.

    Handed in as `inputs.upstream` (and mirrored in the run context), so a prompt can
    read `{{ inputs.upstream.result.nodes.review.structured.verdict }}` — the same
    `result` shape the run detail shows, only cut down to a sane size.
    """
    result = (run.context or {}).get("result") or {}
    nodes = {}
    for key, node in (result.get("nodes") or {}).items():
        if not isinstance(node, dict):
            continue
        nodes[key] = {"status": node.get("status"),
                      "text": (node.get("text") or "")[:MAX_UPSTREAM_TEXT],
                      "structured": node.get("structured")}
    return {"flow_id": step.flow_id, "flow_name": step.flow_name,
            "flow_run_id": run.id, "status": run.status,
            "result": {"status": result.get("status") or run.status, "nodes": nodes}}


async def _block(db, plan: PlanRun, step: PlanStepRun) -> dict:
    """What was set on the block of a step when the plan started."""
    blocks = (plan.context or {}).get("blocks")
    if blocks and step.position < len(blocks):
        return blocks[step.position]
    return await run_settings.block_of(         # a plan started before blocks were frozen
        db, await db.get(Trigger, step.trigger_id) if step.trigger_id else None)


async def _step_inputs(db, plan: PlanRun, steps: list[PlanStepRun], step: PlanStepRun,
                       block: dict) -> tuple[dict, dict | None]:
    """The inputs of one flow run: the block's, then the plan's, then the upstream's."""
    inputs = {**block["inputs"], **(plan.inputs or {})}
    earlier = [item for item in steps
               if item.position < step.position and item.flow_run_id]
    upstream = None
    if earlier:
        previous = earlier[-1]
        run = await db.get(FlowRun, earlier[-1].flow_run_id)
        if run is not None:
            upstream = _upstream(previous, run)
            inputs["upstream"] = upstream
    return inputs, upstream


async def _plan_worktree(db, plan: PlanRun, project_id: str | None) -> dict:
    """The one worktree of an isolated plan — created on the first step, reused after.

    Passing `worktree_path` into every step's run context is what makes the second flow
    see what the first one changed: the flow engine only creates a tree when the context
    does not already name one.
    """
    ctx = dict(plan.context or {})
    if ctx.get("worktree_path"):
        return {key: ctx[key] for key in ("worktree_path", "worktree_branch", "base_root",
                                          "target_branch", "base_commit", "fork_commit")
                if ctx.get(key)}
    if not plan.isolated:
        return {}
    project = await db.get(Project, project_id) if project_id else None
    if project is None or not await worktrees.is_git_repo(project.root_path):
        return {}
    # The plan forks from its target branch, like a flow run does: the plan's
    # own target, else the first step's flow default. A missing target is
    # created from HEAD instead of silently forking from current HEAD.
    target = (ctx.get("target_branch") or "").strip()
    if not target:
        first = (await db.execute(sa.select(PlanStepRun).where(
            PlanStepRun.plan_run_id == plan.id)
            .order_by(PlanStepRun.position))).scalars().first()
        if first and first.flow_id:
            flow = await db.get(Flow, first.flow_id)
            target = (flow.target_branch or "").strip() if flow else ""
    base_ref = target or "HEAD"
    base_commit = None
    try:
        if target:
            await worktrees.ensure_target_branch(project.root_path, target,
                                                 base_ref="HEAD")
            base_commit = await worktrees.resolve_ref(project.root_path, base_ref)
            if not base_commit:
                raise worktrees.GitError(f"no such branch: {target}")
        tree = await worktrees.create_worktree(project.root_path, plan.id,
                                               prefix="plan", base_ref=base_ref)
    except worktrees.GitError as exc:
        log.warning("plan %s: no worktree (%s)", plan.id[:8], exc)
        ctx["worktree_error"] = str(exc)
        plan.context = ctx
        return {}
    ctx.update({"worktree_path": tree.path, "worktree_branch": tree.branch,
                "base_root": project.root_path,
                "fork_commit": await worktrees.resolve_ref(tree.path, "HEAD")})
    if target:
        ctx["target_branch"] = target
        ctx["base_commit"] = base_commit
    plan.context = ctx
    result = {"worktree_path": tree.path, "worktree_branch": tree.branch,
              "base_root": project.root_path, "fork_commit": ctx["fork_commit"]}
    if target:
        result.update({"target_branch": target, "base_commit": base_commit})
    return result


async def cancel_flow_run(flow_run_id: str) -> int:
    """Stops the flow run a plan is waiting for — the plan's own cancel path.

    The same two steps the REST route takes: flip the status (the flow engine's loop
    stops on the next tick) and ask the runner to stop the turns that are in flight.
    """
    from ..runner import runner  # local import: runner pulls in a lot

    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None or run.status in STEP_DONE:
            return 0
        run.status = "cancelled"
        run.finished_at = utcnow()
        turns = (await db.execute(sa.select(Turn).join(
            NodeRun, NodeRun.id == Turn.node_run_id).where(
            NodeRun.flow_run_id == flow_run_id,
            Turn.status.in_(("queued", "running", "waiting_approval"))))).scalars().all()
        turn_ids = [turn.id for turn in turns]
    for turn_id in turn_ids:
        with contextlib.suppress(Exception):
            await runner.request_cancel(turn_id)
    with contextlib.suppress(Exception):
        await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.cancelled"})
    return len(turn_ids)


# --------------------------------------------------------------------------- #
#  Cancelling a plan
# --------------------------------------------------------------------------- #
async def cancel_plan_run(plan_run_id: str) -> dict:
    """Stops a plan: the flow in flight first, then the rest of the line.

    When the executor is alive it does the bookkeeping itself (it notices the cancelled
    status within a tick and marks the remaining steps); when it is not — the process was
    restarted and the plan is being watched from the UI only — this marks them here, so
    nothing is left saying `running` forever.
    """
    async with session_scope() as db:
        plan = await db.get(PlanRun, plan_run_id)
        if plan is None:
            raise LookupError("plan run does not exist")
        if plan.status in PLAN_DONE:
            return {"ok": True, "status": plan.status}
        plan.status = "cancelled"
        current = (await db.execute(
            sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan_run_id,
                                         PlanStepRun.status == "running"))).scalars().all()
        flow_run_ids = [step.flow_run_id for step in current if step.flow_run_id]
    if not supervisor.is_running(plan_run_id):
        # no executor to notice: mark the rest of the line here and be done with it
        await supervisor.close(plan_run_id, "cancelled", "the plan was cancelled")
        for flow_run_id in flow_run_ids:
            await cancel_flow_run(flow_run_id)
        return {"ok": True, "status": "cancelled"}
    for flow_run_id in flow_run_ids:
        await cancel_flow_run(flow_run_id)
    await bus.publish("global", {"kind": "plan.cancelling", "plan_run_id": plan_run_id})
    return {"ok": True, "status": "cancelled"}


supervisor = PlanSupervisor()

__all__ = [
    "MAX_UPSTREAM_TEXT",
    "PlanSupervisor",
    "cancel_flow_run",
    "cancel_plan_run",
    "create_plan_run",
    "step_condition",
    "supervisor",
]
