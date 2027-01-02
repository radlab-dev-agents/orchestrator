"""Safe copy and merging of a flow, and what a block of a plan sets for its flow."""
from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.main import app
from app.models import Flow, FlowRun, NotifyRule, PlanRun, RunSettings, Trigger
from app.services import agent_files, run_settings, transfer, triggers
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401


@contextlib.asynccontextmanager
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def script(command: str, key: str = "one") -> dict:
    return {"nodes": [{"key": key, "kind": "script", "label": key, "command": command}], "edges": []}


def repo(path: Path) -> Path:
    (path / "README.md").write_text("x\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"],
                 ["config", "user.name", "t"], ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    return path


async def ok(answer) -> dict:
    assert answer.status_code < 300, answer.text
    return answer.json()


async def over(run_id: str, model=FlowRun):
    async with asyncio.timeout(60):
        while True:
            async with db_mod.session_scope() as s:
                row = await s.get(model, run_id)
            if row.status in ("succeeded", "failed", "cancelled"):
                return row
            await asyncio.sleep(0.05)


async def plan_of(http, *steps: dict, **fields) -> dict:
    return await ok(await http.post("/api/flow-chains", json={
        "name": "Plan", "steps": list(steps), **fields}))


async def runs_of_plan(http, chain_id: str, **body) -> tuple[PlanRun, list[FlowRun]]:
    started = await ok(await http.post(f"/api/flow-chains/{chain_id}/run", json=body))
    plan = await over(started["plan_run_id"], PlanRun)
    steps = (await ok(await http.get(f"/api/plan-runs/{plan.id}")))["steps"]
    async with db_mod.session_scope() as s:
        return plan, [await s.get(FlowRun, x["flow_run_id"]) for x in steps if x["flow_run_id"]]


def scenario_with(monkeypatch, app_env, work):
    async def scenario(*_):
        await make_agent(app_env, "A")
        async with client() as http:
            await work(http)
    run_app(monkeypatch, scenario)


# ------------------------------------------------------------------ the flow
def test_own_copies_and_a_merge_need_a_copy_of_the_run():
    flow = Flow(name="F", target_branch="dev", graph={"safe_copy": {"merge_on_finish": True}})
    assert run_settings.copy_for(flow) == {"isolate": True, "isolate_agents": False,
                                           "merge_on_finish": True, "target_branch": "dev"}
    assert run_settings.copy_for(flow, {"merge_on_finish": False})["isolate"] is False
    assert run_settings.copy_for(flow, {"target_branch": " "})["target_branch"] == "dev"


def test_a_run_and_a_trigger_start_as_the_flow_says(app_env, monkeypatch):
    async def work(http):
        flow = await make_flow("F", script("true"))
        body = {"name": "F", **script("true"), "target_branch": "dev"}
        saved = await ok(await http.patch(f"/api/flows/{flow}", json={
            **body, "safe_copy": {"isolate": True, "isolate_agents": False}}))
        assert saved["graph"]["safe_copy"] == {"isolate": True}
        saved = await ok(await http.patch(f"/api/flows/{flow}", json=body))     # left out = kept
        assert saved["graph"]["safe_copy"] == {"isolate": True}

        async def context(**said):
            return (await ok(await http.post(f"/api/flows/{flow}/runs", json=said)))["context"]
        assert await context() == {"isolate": True, "target_branch": "dev"}
        assert await context(isolate=False, merge_on_finish=False) == {
            "isolate": False, "target_branch": "dev"}

        async def fired(**said):
            trigger = await ok(await http.post(f"/api/flows/{flow}/triggers", json={
                "kind": "webhook", **said}))
            run = await over((await triggers.fire(trigger["id"]))["flow_run_id"])
            return {k: run.context.get(k) for k in ("isolate", "merge_on_finish", "target_branch")}
        assert await fired() == {"isolate": True, "merge_on_finish": None, "target_branch": "dev"}
        assert await fired(safe_copy={"isolate": False}) == {
            "isolate": False, "merge_on_finish": None, "target_branch": "dev"}
        assert await fired(safe_copy={"merge_on_finish": True, "target_branch": "x"}) == {
            "isolate": True, "merge_on_finish": True, "target_branch": "x"}

        copied = await ok(await http.post(f"/api/flows/{flow}/duplicate"))
        assert copied["graph"]["safe_copy"] == {"isolate": True} and copied["target_branch"] == "dev"

    scenario_with(monkeypatch, app_env, work)


# ------------------------------------------------------------------ the blocks of a plan
def test_each_flow_of_a_plan_works_as_its_block_says(app_env, monkeypatch):
    project = repo(app_env / "project")

    async def work(http):
        first = await make_flow("First", script("echo {{ inputs.word }}; echo one > made.txt"),
                                target_branch="main", files=[])
        second = await make_flow("Second", script("cat made.txt"), target_branch="main")
        chain = await plan_of(
            http, {"flow_id": first, "settings": {"inputs": {"word": "hi"},
                                                  "safe_copy": {"merge_on_finish": True}}},
            {"flow_id": second, "source_outcome": "succeeded",
             "settings": {"safe_copy": {"isolate": True}}})
        assert chain["steps"][0]["settings"]["safe_copy"] == {"merge_on_finish": True}
        plan, (one, two) = await runs_of_plan(http, chain["id"])
        assert plan.status == "succeeded", plan.error
        assert one.inputs == {"word": "hi"} and one.context["merged_into"] == "main"
        # the second one began on a copy of its own, after the first had merged
        assert two.context["worktree_path"] != one.context["worktree_path"]
        assert (Path(two.context["worktree_path"]) / "made.txt").exists()
        assert (project / "made.txt").exists()

        # one copy for the whole plan: the blocks do not make or merge any
        await ok(await http.patch(f"/api/flow-chains/{chain['id']}", json={"one_copy": True}))
        plan, (one, two) = await runs_of_plan(http, chain["id"])
        assert plan.isolated and one.context["worktree_path"] == two.context["worktree_path"]
        assert "merge_on_finish" not in one.context
        plan, _ = await runs_of_plan(http, chain["id"], isolate=False)       # this run only
        assert plan.isolated is False

    scenario_with(monkeypatch, app_env, work)


def test_a_result_that_was_not_merged_is_said_at_the_step(app_env, monkeypatch):
    project = repo(app_env / "project")

    async def work(http):
        flow = await make_flow("First", script("echo one > made.txt"), target_branch="main")
        chain = await plan_of(http, {"flow_id": flow, "settings": {
            "safe_copy": {"merge_on_finish": True}}})
        (project / "README.md").write_text("changed\n", encoding="utf-8")     # not committed
        subprocess.run(["git", "-C", str(project), "checkout", "-qb", "other"], check=True)  # noqa: ASYNC221
        plan, _ = await runs_of_plan(http, chain["id"])
        steps = (await ok(await http.get(f"/api/plan-runs/{plan.id}")))["steps"]
        assert plan.status == "succeeded" and steps[0]["error"].startswith("Not merged: ")

    scenario_with(monkeypatch, app_env, work)


def test_a_plan_that_could_not_merge_does_not_start(app_env, monkeypatch):
    async def work(http):
        flow = await make_flow("First", script("true"))
        chain = await plan_of(http, {"flow_id": flow, "settings": {
            "safe_copy": {"merge_on_finish": True}}})
        answer = await http.post(f"/api/flow-chains/{chain['id']}/run", json={})
        assert answer.status_code == 400 and "no branch is set" in answer.text

    scenario_with(monkeypatch, app_env, work)


def test_a_block_holds_when_its_flow_starts_by_itself_and_is_frozen_in_a_plan(app_env, monkeypatch):
    async def work(http):
        ref = {"batch": "att-0123456789", "path": "a.md", "size": 1}
        flow = await make_flow("First", script("sleep 0.5"))
        second = await make_flow("Second", script("true"))
        mine = {"inputs": {"n": 1}, "vars": {f"{flow}:one": {"PR": "7"}}, "files": [ref],
                "safe_copy": {"target_branch": "x"}, "notify": {"start": True}}
        chain = await plan_of(http, {"flow_id": flow, "settings": mine},
                              {"flow_id": second, "settings": {"inputs": {"n": 2}}})
        assert chain["steps"][0]["settings"] == mine
        run = await over((await triggers.fire(chain["steps"][0]["trigger_id"]))["flow_run_id"])
        assert (run.inputs, run.context["vars"], run.context["block_files"],
                run.context["target_branch"]) == ({"n": 1}, mine["vars"], [ref], "x")
        async with db_mod.session_scope() as s:
            assert "att-0123456789" in await agent_files.referenced(s)

        started = await ok(await http.post(f"/api/flow-chains/{chain['id']}/run", json={
            "vars": {f"{flow}:one": {"OTHER": "9"}}}))
        steps = [{**{k: step[k] for k in ("flow_id", "trigger_id")}, "settings": {}}
                 for step in chain["steps"]]
        emptied = await ok(await http.patch(f"/api/flow-chains/{chain['id']}", json={"steps": steps}))
        assert not any(emptied["steps"][0]["settings"].values())
        plan = await over(started["plan_run_id"], PlanRun)
        async with db_mod.session_scope() as s:
            runs = (await s.execute(sa.select(FlowRun).where(
                FlowRun.context["plan_run_id"].as_string() == plan.id))).scalars().all()
            assert sorted(r.inputs["n"] for r in runs) == [1, 2]
            one = next(r for r in runs if r.flow_id == flow)
            assert one.context["vars"] == {f"{flow}:one": {"PR": "7", "OTHER": "9"}}
            assert (await s.execute(sa.select(RunSettings))).scalars().all() == []
            assert (await s.execute(sa.select(NotifyRule))).scalars().all() == []

    scenario_with(monkeypatch, app_env, work)


def test_plans_share_a_trigger_until_their_blocks_differ(app_env, monkeypatch):
    async def work(http):
        flows = [await make_flow(n, script("true")) for n in ("First", "Second")]

        async def save(chain, settings):
            steps = [{"flow_id": x["flow_id"], "trigger_id": x["trigger_id"], "kind": "flow_run"}
                     for x in chain["steps"]]
            steps[1]["settings"] = settings
            return await ok(await http.patch(f"/api/flow-chains/{chain['id']}", json={"steps": steps}))

        def second(chain):
            return chain["steps"][1]["trigger_id"]

        a, b = [await plan_of(http, *({"flow_id": i} for i in flows)) for _ in range(2)]
        assert second(a) == second(b)
        b = await save(b, {"inputs": {"for": "b"}})
        assert second(a) != second(b)
        a = await ok(await http.get(f"/api/flow-chains/{a['id']}"))
        assert a["steps"][1]["settings"]["inputs"] == {}
        c = await plan_of(http, {"flow_id": flows[0]}, {"flow_id": flows[1]})    # sets nothing
        assert second(c) == second(a)
        b = await save(b, {})                          # the same again: one start, not two
        assert second(a) == second(b)
        async with db_mod.session_scope() as s:
            assert len((await s.execute(sa.select(Trigger).where(
                Trigger.flow_id == flows[1]))).scalars().all()) == 1

    scenario_with(monkeypatch, app_env, work)


def test_the_panel_of_a_block_gets_what_holds_above_it(app_env, monkeypatch):
    async def work(http):
        flow = await make_flow("First", script("true"))
        chain = await plan_of(http, {"flow_id": flow})
        await ok(await http.put(f"/api/notify-rules/flow/{flow}", json={"start": True}))
        await ok(await http.put(f"/api/notify-rules/plan/{chain['id']}", json={
            "end": "never", "step_end": "always"}))
        form = await ok(await http.post("/api/flow-chains/block-form", json={
            "flow_id": flow, "chain_id": chain["id"]}))
        rule = form["notify"]["inherited"]
        assert (rule["start"], rule["end"], rule["step_end"]) == (True, "always", "always")
        assert form["notify"]["alone"]["step_end"] == "never"

    scenario_with(monkeypatch, app_env, work)


def test_a_backup_brings_the_blocks_back(app_env, monkeypatch):
    async def work(http):
        flow = await make_flow("First", script("true"))
        mine = {"safe_copy": {"isolate": False}, "vars": {f"{flow}:one": {"PR": "7"}}}
        chain = await plan_of(http, {"flow_id": flow, "settings": mine}, one_copy=True)
        async with db_mod.session_scope() as s:
            document = await transfer.build_export(s, ["flows", "triggers", "flow_chains"])
        document = json.loads(json.dumps(document))
        await ok(await http.delete(f"/api/flow-chains/{chain['id']}"))
        async with db_mod.session_scope() as s:
            assert (await s.execute(sa.select(RunSettings))).scalars().all() == []
        async with db_mod.session_scope() as s:
            await transfer.apply_import(s, document)
        back = await ok(await http.get(f"/api/flow-chains/{chain['id']}"))
        assert back["one_copy"] and {k: back["steps"][0]["settings"][k] for k in mine} == mine

    scenario_with(monkeypatch, app_env, work)


# ------------------------------------------------------------------ the page
JS = """
import { readFileSync } from 'node:fs';
import { copyFor, copyGap, copySaid, copyWords } from './js/safe-copy.js';
import { planGaps, ownParts } from './js/block-settings.js';
const { call, args } = JSON.parse(readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify({ copyFor, copyGap, copySaid, copyWords, planGaps, ownParts }[call](...args) ?? null));
"""


@pytest.fixture(scope="module")
def js(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("blocks")
    shutil.copytree(Path(__file__).resolve().parent.parent / "app" / "static" / "js", workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(JS, encoding="utf-8")
    return lambda call, *args: json.loads(subprocess.run(
        ["node", "harness.mjs"], cwd=workdir, text=True, capture_output=True, check=True,
        input=json.dumps({"call": call, "args": args})).stdout)


@pytest.mark.parametrize("own", [{}, {"isolate": False}, {"merge_on_finish": False},
                                 {"isolate_agents": True, "target_branch": "x"}])
def test_the_page_and_the_server_agree_on_the_copy(js, own):
    graph = {"safe_copy": {"merge_on_finish": True}}
    assert js("copyFor", {"target_branch": "dev", "graph": graph}, own) == run_settings.copy_for(
        Flow(name="F", target_branch="dev", graph=graph), own)


def test_the_page_says_only_what_differs_and_what_the_next_flow_would_miss(js):
    above = js("copyFor", {"target_branch": "dev"})
    assert js("copySaid", {**above, "target_branch": ""}, above) == {}
    assert js("copySaid", {**above, "isolate": True}, above) == {"isolate": True}
    flows = {"a": {"name": "A", "target_branch": "dev"}, "b": {"name": "B", "target_branch": "docs"}}

    def gaps(a: dict, b: dict) -> list:
        return js("planGaps", [{"flow_id": "a", "settings": {"safe_copy": a}},
                               {"flow_id": "b", "settings": {"safe_copy": b}}], flows)
    assert gaps({}, {}) == []
    assert "until you merge" in gaps({"isolate": True}, {})[0]["text"]
    assert "project folder" in gaps({}, {"isolate": True})[0]["text"]
    assert "starts from docs" in gaps({"merge_on_finish": True}, {"isolate": True})[0]["text"]
    assert gaps({"merge_on_finish": True}, {"isolate": True, "target_branch": "dev"}) == []
