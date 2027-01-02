"""[[KEY]] values of a run: what a flow needs, and no run while one is missing."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import chains as chains_routes
from app.api.routes import flows as flows_routes
from app.api.routes import triggers as triggers_routes
from app.api.routes.schemas import FlowRunIn, PlanRunIn, RunFormIn, SessionIn, TurnIn
from app.flows import plans as plans_mod
from app.models import FlowChain, FlowRun, NodeRun, Trigger, Turn
from app.services import run_check
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401

VARS = {"input_vars": True}


def _step(key: str, agent: str, prompt: str = "do it", **values) -> dict:
    node = {"key": key, "kind": "agent", "agent_id": agent, "prompt": prompt, "label": key.upper()}
    if values:
        node["capabilities"] = {"vars": values}
    return node


def _sent(turn: Turn) -> str:
    """The prompt the engine got (the command in the turn's log)."""
    argv = json.loads(Path(turn.log_path).read_text(encoding="utf-8").splitlines()[0])["cmd"]
    return argv[argv.index("--prompt") + 1]


async def _turns() -> dict[str, Turn]:
    async with db_mod.session_scope() as s:
        rows = (await s.execute(sa.select(NodeRun.node_key, Turn)
                                .join(Turn, Turn.id == NodeRun.turn_id))).all()
    return dict(rows)


async def _refused(call) -> str:
    with pytest.raises(HTTPException) as caught:
        await call
    assert caught.value.status_code == 400
    return caught.value.detail


async def _runs() -> list[FlowRun]:
    async with db_mod.session_scope() as s:
        return list((await s.execute(sa.select(FlowRun).order_by(FlowRun.created_at))
                     ).scalars().all())


def test_a_run_does_not_start_while_a_key_has_no_value(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        reviewer = await make_agent(app_env, "Reviewer", capabilities=VARS,
                                    system_prompt="Review [[PR]] in [[język]].")
        plain = await make_agent(app_env, "Plain")
        flow_id = await make_flow("review", {"nodes": [
            _step("a", reviewer, "Look at [[PR]] on [[BRANCH]]", PR="12"),
            _step("b", plain, "keeps [[WHAT]] as written"),
        ], "edges": [{"from": "a", "to": "b"}]})
        form = await flows_routes.flow_run_form(flow_id)
        refused = await _refused(flows_routes.run_flow(flow_id, FlowRunIn()))
        nothing = await _runs()
        step = f"{flow_id}:a"
        run = await flows_routes.run_flow(flow_id, FlowRunIn(
            vars={step: {"BRANCH": "main", "język": "Polish", "PR": "77"}}))
        seen = await wait_for_runs([run["id"]])
        return form, refused, nothing, seen, await _turns(), (await _runs())[0]

    form, refused, nothing, seen, turns, run = run_app(monkeypatch, scenario)
    assert form["steps"] == [{"step": form["steps"][0]["step"], "flow": "", "node": "A",
                              "agent": "Reviewer", "emoji": "🤖", "keys": [
        {"key": "PR", "value": "12", "typed": None, "inputs": [], "missing": False},
        {"key": "BRANCH", "value": "", "typed": None, "inputs": [], "missing": True},
        {"key": "język", "value": "", "typed": None, "inputs": [], "missing": True}]}]
    assert refused == ("Missing [[KEY]] values — step «A» (agent Reviewer): [[BRANCH]], "
                       "[[język]]")
    assert nothing == []
    assert seen["final"] == ["succeeded"]
    sent = _sent(turns["a"])
    assert "# Role and rules\nReview 77 in Polish." in sent       # the agent's own prompt too
    assert "Look at 77 on main" in sent
    assert "[[WHAT]]" in _sent(turns["b"])                        # no "[[KEY]] variables"
    assert run.context["vars"] == {form["steps"][0]["step"]:
                                   {"BRANCH": "main", "język": "Polish", "PR": "77"}}


def test_values_from_inputs_count_when_they_are_not_empty(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "R", capabilities=VARS)
        flow_id = await make_flow("f", {"nodes": [
            _step("a", agent, "[[PR]]", PR="{{ inputs.pr }}"),
            _step("b", agent, "[[TEXT]]", TEXT="{{ nodes.a.text }}{{ inputs.pr }}"),
        ], "edges": [{"from": "a", "to": "b"}]})
        refused = [await _refused(flows_routes.run_flow(flow_id, FlowRunIn(inputs=inputs)))
                   for inputs in ({}, {"pr": "  "})]
        # emptied in the Run window: the step's value no longer applies
        cleared = await _refused(flows_routes.run_flow(flow_id, FlowRunIn(
            inputs={"pr": "7"}, vars={f"{flow_id}:a": {"PR": ""}})))
        run = await flows_routes.run_flow(flow_id, FlowRunIn(inputs={"pr": "7"}))
        seen = await wait_for_runs([run["id"]])
        return refused, cleared, seen, await _turns()

    refused, cleared, seen, turns = run_app(monkeypatch, scenario)
    assert refused == ["Missing [[KEY]] values — step «A» (agent R): [[PR]]"] * 2
    assert cleared.endswith("step «A» (agent R): [[PR]]")
    assert seen["final"] == ["succeeded"]
    assert "# Task\n7" in _sent(turns["a"])


def test_a_value_a_step_builds_from_outputs_is_checked_when_it_starts(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "R", capabilities=VARS)
        flow_id = await make_flow("f", {"nodes": [
            {"key": "s", "kind": "script", "command": "true"},
            _step("a", agent, "[[TEXT]]", TEXT="{{ nodes.s.text }}"),
        ], "edges": [{"from": "s", "to": "a"}]})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        seen = await wait_for_runs([run["id"]])
        async with db_mod.session_scope() as s:
            node = (await s.execute(sa.select(NodeRun).where(NodeRun.node_key == "a"))
                    ).scalar_one()
        return seen, node.error

    seen, error = run_app(monkeypatch, scenario)
    assert seen["final"] == ["failed"]
    assert error == "unbound prompt variable(s): [[TEXT]]"


def test_the_keys_of_sub_flows_are_checked_and_typed_values_reach_them(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "R", capabilities=VARS)
        inner = await make_flow("inner", {"nodes": [
            _step("x", agent, "[[WHO]] and [[ARG]]", ARG="{{ inputs.arg }}")], "edges": []})
        outer = await make_flow("outer", {"nodes": [
            {"key": "sub", "kind": "subflow", "flow_id": inner,
             "inputs": {"arg": "{{ inputs.a }}"}}], "edges": []})
        refused = await _refused(flows_routes.run_flow(outer, FlowRunIn()))
        form = await flows_routes.flow_run_form(outer)
        # the window asks again with what it holds, and gets the answer START would give
        filled = await flows_routes.flow_run_form(outer, RunFormIn(
            inputs={"a": "deep"}, vars={f"{inner}:x": {"WHO": "you"}}))
        run = await flows_routes.run_flow(outer, FlowRunIn(
            inputs={"a": "deep"}, vars={f"{inner}:x": {"WHO": "you"}}))
        seen = await wait_for_runs([run["id"]])
        return refused, form, filled, seen, await _turns()

    refused, form, filled, seen, turns = run_app(monkeypatch, scenario)
    assert refused == "Missing [[KEY]] values — «inner» → step «X» (agent R): [[WHO]], [[ARG]]"
    assert [(s["flow"], s["node"]) for s in form["steps"]] == [("inner", "X")]
    assert [k["missing"] for k in form["steps"][0]["keys"]] == [True, True]
    assert [(k["missing"], k["typed"]) for k in filled["steps"][0]["keys"]] == [
        (False, "you"), (False, None)]
    assert seen["final"] == ["succeeded"]
    assert "you and deep" in _sent(turns["x"])


def test_a_triggered_run_missing_values_fails_at_once(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "R", capabilities=VARS)
        flow_id = await make_flow("needs", {"nodes": [_step("a", agent, "[[PR]]")], "edges": []})
        after = await make_flow("after", {"nodes": [
            {"key": "s", "kind": "script", "command": "echo after"}], "edges": []})
        async with db_mod.session_scope() as s:
            cron = Trigger(flow_id=flow_id, kind="cron", name="nightly", schedule="* * * * *")
            follow = Trigger(flow_id=after, kind="flow_run", name="then",
                             source_flow_id=flow_id, source_outcome="failed")
            s.add_all([cron, follow])
        result = await triggers_routes.fire_now(cron.id)
        for _ in range(200):
            runs = await _runs()
            if len(runs) == 2 and runs[1].status == "succeeded":
                break
            await asyncio.sleep(0.05)
        async with db_mod.session_scope() as s:
            last = (await s.get(Trigger, cron.id)).last_flow_run_id
        return result, runs, last, await _turns()

    result, runs, last, turns = run_app(monkeypatch, scenario)
    first, then = runs
    assert first.status == "failed" and first.finished_at is not None
    assert first.error == "Run not started. Missing [[KEY]] values — step «A» (agent R): [[PR]]"
    assert result["ok"] is False and result["status"] == "failed"
    assert result["error"] == first.error and result["flow_run_id"] == first.id == last
    assert then.status == "succeeded"             # "after it failed" still follows
    assert turns == {}


def test_a_plan_is_checked_before_and_at_each_step(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        monkeypatch.setattr(chains_routes.plans, "supervisor", plans_mod.PlanSupervisor())
        monkeypatch.setattr(plans_mod, "flow_supervisor", supervisor)
        agent = await make_agent(app_env, "R", capabilities=VARS)
        first = await make_flow("one", {"nodes": [_step("a", agent, "[[PR]]")], "edges": []})
        second = await make_flow("two", {"nodes": [
            _step("b", agent, "[[PREV]]", PREV="{{ inputs.upstream.result.nodes.nope.text }}")],
            "edges": []})
        async with db_mod.session_scope() as s:
            chain = FlowChain(name="line", steps=[{"flow_id": first}, {"flow_id": second}])
            s.add(chain)
            await s.flush()
            chain_id = chain.id
        form = await chains_routes.chain_run_form(chain_id)
        refused = await _refused(chains_routes.run_chain(chain_id, PlanRunIn()))
        started = await chains_routes.run_chain(chain_id, PlanRunIn(
            vars={f"{first}:a": {"PR": "5"}}))
        for _ in range(600):
            plan = await chains_routes.get_plan_run(started["plan_run_id"])
            if plan["status"] in ("succeeded", "failed", "cancelled"):
                break
            await asyncio.sleep(0.05)
        await plans_mod.supervisor.stop()
        return form, refused, plan

    form, refused, plan = run_app(monkeypatch, scenario)
    assert [(s["flow"], s["node"]) for s in form["steps"]] == [("one", "A"), ("two", "B")]
    assert form["steps"][1]["keys"][0]["missing"] is False       # known only later
    assert refused == "Missing [[KEY]] values — «one»: step «A» (agent R): [[PR]]"
    assert plan["status"] == "failed"
    assert list(plan["vars"].values()) == [{"PR": "5"}]          # "Run again" resends them
    assert [step["status"] for step in plan["steps"]] == ["succeeded", "failed"]
    assert plan["steps"][1]["error"].startswith("Run not started. Missing [[KEY]] values")


def test_a_chat_binds_the_keys_of_the_agents_own_prompts(app_env, monkeypatch):
    from app.api.routes import sessions as sessions_routes

    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "R", capabilities=VARS, skill_prompt="Team [[TEAM]].")
        session = await sessions_routes.create_session(SessionIn(agent_id=agent, title="t"))
        refused = await _refused(sessions_routes.create_turn(session["id"], TurnIn(prompt="hi")))
        async with db_mod.session_scope() as s:
            from app.models import ChatSession
            (await s.get(ChatSession, session["id"])).vars = {"TEAM": "blue"}
        made = await sessions_routes.create_turn(session["id"], TurnIn(prompt="hi"))
        for _ in range(600):
            async with db_mod.session_scope() as s:
                turn = await s.get(Turn, made["id"])
            if turn.status in ("succeeded", "failed"):
                return refused, turn
            await asyncio.sleep(0.05)

    refused, turn = run_app(monkeypatch, scenario)
    assert "[[TEAM]]" in refused
    assert turn.status == "succeeded"
    assert "# Additional context\nTeam blue." in _sent(turn)


def test_the_values_of_a_run_window_are_bounded():
    typed = {"f:a": {"K": "x" * 9000}, "f:b": {}, "f:c": "nope"}
    cleaned = run_check.clean_vars(typed)
    assert list(cleaned) == ["f:a"] and len(cleaned["f:a"]["K"]) == 4000


# --------------------------------------------------------------------------- #
#  Inputs left empty: no refusal, but nobody should be surprised by the gap
# --------------------------------------------------------------------------- #
def test_an_input_left_empty_is_named_before_the_start_and_on_the_run(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Planner")
        flow_id = await make_flow("f", {"nodes": [
            _step("plan", agent, "Turn {{ inputs.summary }} into a plan for {{inputs.branch}}."),
            _step("review", agent, "Check {{ nodes.plan.text }} against {{ inputs.summary }}"),
        ], "edges": [{"from": "plan", "to": "review"}]})
        forms = [(await flows_routes.flow_run_form(flow_id, RunFormIn(inputs=inputs)))
                 ["empty_inputs"] for inputs in
                 ({}, {"summary": "  ", "branch": "main"}, {"summary": "x", "branch": "main"})]
        run = await flows_routes.run_flow(flow_id, FlowRunIn(inputs={"branch": "main"}))
        await wait_for_runs([run["id"]])
        return forms, (await flows_routes.get_flow_run(run["id"]))["empty_inputs"]

    forms, on_run = run_app(monkeypatch, scenario)
    summary = {"name": "summary", "steps": ["PLAN", "REVIEW"]}
    assert forms == [[summary, {"name": "branch", "steps": ["PLAN"]}], [summary], []]
    assert on_run == [summary]


@pytest.mark.parametrize(("template", "inputs", "names"), [
    ("{{ inputs.x }}", {}, ["x"]),
    ("{{ inputs['x'] | upper }}", {"x": None}, ["x"]),
    ("{{ inputs.x or 'main' }}", {}, []),                       # a fallback
    ("{{ inputs.x | default('main') }}", {}, []),
    ("{% if inputs.x %}On {{ inputs.x }}{% endif %}", {}, []),  # the text asks about it
    ("{{ nodes.a.text }}{{ inputs.x }}", {}, ["x"]),
    ("{{ inputs.x }}", {"x": 0}, []),
    ("{{ inputs.x.y }}", {"x": {"z": 1}}, []),
    ("see inputs.x and {{ broken", {}, []),
])
def test_what_counts_as_a_gap(template, inputs, names):
    assert run_check._gaps(template, inputs) == names


def test_a_plan_names_the_flow_and_leaves_out_what_it_fills_in(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "A")
        one = await make_flow("one", {"nodes": [_step("a", agent, "{{ inputs.x }}")], "edges": []})
        two = await make_flow("two", {"nodes": [
            _step("b", agent, "{{ inputs.x }} {{ inputs.upstream.text }}")], "edges": []})
        async with db_mod.session_scope() as s:
            chain = FlowChain(name="c", steps=[{"flow_id": one}, {"flow_id": two}])
            s.add(chain)
            await s.flush()
            chain_id = chain.id
        return (await chains_routes.chain_run_form(chain_id, RunFormIn()))["empty_inputs"]

    assert run_app(monkeypatch, scenario) == [{"name": "x", "steps": ["one → A", "two → B"]}]
