"""Definition versions: snapshots of agents and flows, diff, rollback, and the
versions a flow run was launched with (pinned while the run exists)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import agents as agents_routes
from app.api.routes import flows as flows_routes
from app.api.routes import versions as versions_routes
from app.api.routes.schemas import AgentIn, FlowIn, FlowRerunIn, FlowRunIn
from app.engines.demo import DemoEngine
from app.models import Agent, FlowRun, NodeRun, Project, Turn
from app.services import versions as versions_service
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401


def _node(agent_id: str, prompt: str, key: str = "a", **extra) -> dict:
    node = {"key": key, "kind": "agent", "label": key.upper(), "agent_id": agent_id,
            "prompt": prompt, "position": {"x": 10, "y": 20}}
    node.update(extra)
    return node


# --- semantic payloads: geometry is not a definition -------------------------- #
def test_flow_hash_ignores_positions_and_ports():
    base = {"name": "f", "graph": {"nodes": [_node("x", "p")],
                                   "edges": [{"from": "a", "to": "a"}]},
            "files": []}
    moved = {"name": "f", "graph": {"nodes": [_node("x", "p", position={"x": 999, "y": 1})],
                                    "edges": [{"from": "a", "to": "a",
                                               "from_port": "top", "to_port": "left"}]},
             "files": []}
    edited = {"name": "f", "graph": {"nodes": [_node("x", "p2")],
                                     "edges": [{"from": "a", "to": "a"}]},
              "files": []}
    assert versions_service.payload_hash("flow", base) == versions_service.payload_hash("flow", moved)
    assert versions_service.payload_hash("flow", base) != versions_service.payload_hash("flow", edited)


def test_diff_keys_nodes_and_ignores_geometry():
    before = {"graph": {"nodes": [_node("x", "p1", key="a"), _node("y", "p2", key="b")],
                        "edges": [{"from": "a", "to": "b", "condition": "always"}]}}
    after = {"graph": {"nodes": [_node("x", "p1", key="a", position={"x": 5, "y": 5}),
                                 _node("y", "p2 changed", key="b")],
                       "edges": [{"from": "a", "to": "b", "condition": "on_success",
                                  "from_port": "top"}]}}
    changes = versions_service.diff_payloads("flow", before, after)
    paths = {c["path"] for c in changes}
    assert "graph.nodes[b].prompt" in paths
    assert "graph.edges[a→b].condition" in paths
    assert not any("position" in p or "port" in p for p in paths)


# --- agents: save / no-op / rollback / diff ----------------------------------- #
def test_agent_versions_and_rollback(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A", system_prompt="Alpha prompt")
        flow_id = await make_flow("f", {"nodes": [_node(agent_id, "task")], "edges": []})
        # a run launches with v1 — from now on it is history worth keeping
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        await agents_routes.update_agent(
            agent_id, AgentIn(name="A", engine="demo", system_prompt="Beta prompt"))
        # saving the same definition again creates no version
        await agents_routes.update_agent(
            agent_id, AgentIn(name="A", engine="demo", system_prompt="Beta prompt"))
        listing = await versions_routes.list_agent_versions(agent_id)
        assert [v["version_no"] for v in listing["versions"]] == [2, 1]
        assert listing["versions"][0]["current"] is True
        assert listing["versions"][1]["runs"] >= 1
        v1 = listing["versions"][1]
        detail = await versions_routes.get_agent_version(agent_id, v1["id"])
        assert detail["payload"]["system_prompt"] == "Alpha prompt"

        # diff v1 -> v2 reports the prompt change
        v2 = listing["versions"][0]
        diff = await versions_routes.diff_agent_versions(agent_id, v1["id"], against=v2["id"])
        changes = {(c["path"], c["op"]) for c in diff["changes"]}
        assert ("system_prompt", "changed") in changes

        # rollback applies v1 as a NEW version; v2 stays in the history too
        rolled = await versions_routes.rollback_agent(agent_id, v1["id"])
        assert rolled["system_prompt"] == "Alpha prompt"
        assert rolled["version"]["version_no"] == 3
        assert rolled["version"]["source"] == "rollback"
        listing = await versions_routes.list_agent_versions(agent_id)
        assert [v["version_no"] for v in listing["versions"]] == [3, 2, 1]
        return agent_id

    run_app(monkeypatch, scenario)


# --- flows: geometry-only resave keeps the version ----------------------------- #
def test_flow_geometry_resave_keeps_version(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A")
        made = await flows_routes.create_flow(FlowIn(name="f", nodes=[_node(agent_id, "p1")]))
        flow_id = made["id"]
        # only the canvas position changes -> still v1
        moved = _node(agent_id, "p1", position={"x": 640, "y": 12})
        await flows_routes.update_flow(flow_id, FlowIn(name="f", nodes=[moved]))
        listing = await versions_routes.list_flow_versions(flow_id)
        assert [v["version_no"] for v in listing["versions"]] == [1]
        # the newest payload carries the new layout, though
        detail = await versions_routes.get_flow_version(flow_id, listing["versions"][0]["id"])
        assert detail["payload"]["graph"]["nodes"][0]["position"]["x"] == 640
        # a real change -> v2; v1 is kept — every version stays in the history
        await flows_routes.update_flow(
            flow_id, FlowIn(name="f", nodes=[_node(agent_id, "p2")]))
        listing = await versions_routes.list_flow_versions(flow_id)
        assert [v["version_no"] for v in listing["versions"]] == [2, 1]
        # the earlier version is still there to view and roll back to
        old = await versions_routes.get_flow_version(flow_id, detail["id"])
        assert old["payload"]["graph"]["nodes"][0]["prompt"] == "p1"
        return flow_id

    run_app(monkeypatch, scenario)


# --- a run is pinned to the versions it launched with -------------------------- #
def test_run_pins_launched_definitions(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A", system_prompt="ORIGINAL ROLE")
        flow_id = await make_flow("f", {"nodes": [_node(agent_id, "do the thing")],
                                        "edges": []})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        # edit both definitions after the run
        await agents_routes.update_agent(
            agent_id, AgentIn(name="A", engine="demo", system_prompt="EDITED ROLE"))
        await flows_routes.update_flow(
            flow_id, FlowIn(name="f", nodes=[_node(agent_id, "edited task")]))

        launched = await versions_routes.flow_run_definition(run["id"])
        flow_payload = launched["flow"]["version"]["payload"]
        assert flow_payload["graph"]["nodes"][0]["prompt"] == "do the thing"
        agent_entry = launched["agents"][0]
        assert agent_entry["version"]["payload"]["system_prompt"] == "ORIGINAL ROLE"
        assert agent_entry["current_version"]["payload"]["system_prompt"] == "EDITED ROLE"

        # the run view draws the launched graph, not today's edit
        detail = await flows_routes.get_flow_run(run["id"])
        assert detail["flow"]["graph"]["nodes"][0]["prompt"] == "do the thing"
        return run["id"]

    run_app(monkeypatch, scenario)


# --- an edit landing while a turn waits in the queue does not leak in --------- #
def test_turn_executes_the_pinned_agent_snapshot(app_env, monkeypatch):
    prompts: list[str] = []
    original_build = DemoEngine.build_command

    def capturing(self, req):
        prompts.append(req.prompt)
        return original_build(self, req)

    monkeypatch.setattr(DemoEngine, "build_command", capturing)

    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A", system_prompt="OLD ROLE")
        flow_id = await make_flow("f", {"nodes": [_node(agent_id, "task")], "edges": []})

        gate = asyncio.Event()
        original_execute = queue._execute_turn

        async def gated(turn_id):
            await gate.wait()
            return await original_execute(turn_id)

        queue._execute_turn = gated            # hold the turn in the queue
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        try:
            # wait until the node queued its turn (pinned to v1)
            for _ in range(200):
                async with db_mod.session_scope() as s:
                    pinned = (await s.execute(
                        sa.select(Turn.agent_version_id)
                        .where(Turn.agent_version_id.is_not(None)))).scalars().first()
                if pinned:
                    break
                await asyncio.sleep(0.05)
            assert pinned, "the turn was not pinned to an agent version"
            # the definition changes while the turn waits
            await agents_routes.update_agent(
                agent_id, AgentIn(name="A", engine="demo", system_prompt="NEW ROLE"))
        finally:
            gate.set()
        await wait_for_runs([run["id"]])
        assert prompts and "OLD ROLE" in prompts[0]
        assert "NEW ROLE" not in prompts[0]

    run_app(monkeypatch, scenario)


# --- retention: every version survives, run-launched ones report their runs -- #
def test_every_version_is_kept(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A", system_prompt="p0")
        # a definition created behind the API gets its backfill on first use;
        # record explicitly so the numbers below are deterministic
        async with db_mod.session_scope() as s:
            agent = await s.get(Agent, agent_id)
            await versions_service.ensure_version(s, "agent", agent)

        async def prompt(text):
            await agents_routes.update_agent(
                agent_id, AgentIn(name="A", engine="demo", system_prompt=text))

        # edits that never ran are kept too — the whole history stays put
        await prompt("p1")
        await prompt("p2")
        listing = await versions_routes.list_agent_versions(agent_id)
        assert [v["version_no"] for v in listing["versions"]] == [3, 2, 1]

        # a run pins v3; further edits add v4, v5 — nothing is pruned
        flow_id = await make_flow("f", {"nodes": [_node(agent_id, "task")], "edges": []})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])
        await prompt("p3")
        await prompt("p4")
        listing = await versions_routes.list_agent_versions(agent_id)
        numbers = [v["version_no"] for v in listing["versions"]]
        assert numbers == [5, 4, 3, 2, 1]         # the whole history, newest first
        assert listing["versions"][0]["current"] is True
        launched = next(v for v in listing["versions"] if v["version_no"] == 3)
        assert launched["runs"] >= 1

    run_app(monkeypatch, scenario)


# --- every definition mutator records: transfer import ------------------------- #
def test_imported_definitions_get_versions(app_env, monkeypatch):
    from app.services import transfer

    async def scenario():
        await db_mod.init_db()
        agent_item = {"name": "Imported", "slug": "imported", "engine": "demo",
                      "system_prompt": "from backup"}
        doc = {"format": transfer.FORMAT, "version": 1,
               "sections": {"agents": [agent_item],
                            "flows": [{"name": "Imported flow",
                                       "graph": {"nodes": [], "edges": []}}]}}
        async with db_mod.session_scope() as s:
            report = await transfer.apply_import(s, doc)
            assert report["sections"]["agents"]["created"] == 1
        async with db_mod.session_scope() as s:
            agent_id = (await s.execute(sa.select(Agent.id))).scalar_one()
        listing = await versions_routes.list_agent_versions(agent_id)
        assert [(v["version_no"], v["source"]) for v in listing["versions"]] == [(1, "import")]

        # importing the same agent again changed: a new version, not silent drift;
        # the earlier import stays in the history
        agent_item["system_prompt"] = "from a newer backup"
        async with db_mod.session_scope() as s:
            await transfer.apply_import(s, doc)
        listing = await versions_routes.list_agent_versions(agent_id)
        assert [(v["version_no"], v["source"]) for v in listing["versions"]] == [(2, "import"), (1, "import")]
        detail = await versions_routes.get_agent_version(agent_id, listing["versions"][0]["id"])
        assert detail["payload"]["system_prompt"] == "from a newer backup"

        async with db_mod.session_scope() as s:
            from app.models import Flow
            flow_id = (await s.execute(sa.select(Flow.id))).scalar_one()
        flow_listing = await versions_routes.list_flow_versions(flow_id)
        assert [(v["version_no"], v["source"]) for v in flow_listing["versions"]] == \
            [(1, "import")]
        await db_mod.engine.dispose()

    run_app(monkeypatch, lambda *_: scenario())


# --- a geometry-only resave must not rewrite a run's pinned snapshot ---------- #
def test_geometry_resave_keeps_the_pinned_snapshot(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A")
        async with db_mod.session_scope() as s:
            project = (await s.execute(sa.select(Project.id))).scalar_one()
        made = await flows_routes.create_flow(FlowIn(
            name="f", project_id=project, nodes=[_node(agent_id, "task")]))
        flow_id = made["id"]
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        moved = _node(agent_id, "task", position={"x": 999, "y": 1})
        saved = await flows_routes.update_flow(flow_id, FlowIn(name="f", nodes=[moved]))
        assert saved["graph"]["nodes"][0]["position"]["x"] == 999      # live row moved

        listing = await versions_routes.list_flow_versions(flow_id)
        assert [v["version_no"] for v in listing["versions"]] == [1]  # still one version
        pinned = await versions_routes.get_flow_version(flow_id, listing["versions"][0]["id"])
        assert pinned["payload"]["graph"]["nodes"][0]["position"]["x"] == 10   # snapshot intact

        launched = await versions_routes.flow_run_definition(run["id"])
        graph = launched["flow"]["version"]["payload"]["graph"]
        assert graph["nodes"][0]["position"]["x"] == 10

    run_app(monkeypatch, scenario)


# --- refresh: a finished run re-stamps its agents at the current definitions - #
def test_refresh_restamps_the_stamp_and_is_idempotent(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A", system_prompt="ORIGINAL ROLE")
        flow_id = await make_flow("f", {"nodes": [_node(agent_id, "task")], "edges": []})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        await agents_routes.update_agent(
            agent_id, AgentIn(name="A", engine="demo", system_prompt="EDITED ROLE"))

        launched = await versions_routes.flow_run_definition(run["id"])
        entry = launched["agents"][0]
        assert entry["stale"] is True
        assert entry["version"]["version_no"] == 1
        assert entry["current_version_no"] == 2
        assert entry["current_version"]["payload"]["system_prompt"] == "EDITED ROLE"

        refreshed = await flows_routes.refresh_agent_in_run(run["id"], agent_id)
        assert refreshed["updated"] is True
        assert refreshed["previous_version_id"] == entry["version"]["id"]
        assert refreshed["version"]["version_no"] == 2

        # the stamp moved, so the run reads current again
        launched = await versions_routes.flow_run_definition(run["id"])
        assert launched["agents"][0]["stale"] is False
        # a second refresh is a no-op: same version, nothing new recorded
        again = await flows_routes.refresh_agent_in_run(run["id"], agent_id)
        assert again["updated"] is False
        assert again["version"]["id"] == refreshed["version"]["id"]
        listing = await versions_routes.list_agent_versions(agent_id)
        assert [v["version_no"] for v in listing["versions"]] == [2, 1]
        return agent_id

    run_app(monkeypatch, scenario)


def test_refresh_backfills_a_version_for_a_silent_edit(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A", system_prompt="ORIGINAL ROLE")
        flow_id = await make_flow("f", {"nodes": [_node(agent_id, "task")], "edges": []})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        # the definition changes behind the API's back, so no version was
        # recorded for it yet — the refresh has to backfill one itself
        async with db_mod.session_scope() as s:
            agent = await s.get(Agent, agent_id)
            agent.system_prompt = "EDITED ROLE"

        # nothing stored moved, so the run does not read stale yet
        launched = await versions_routes.flow_run_definition(run["id"])
        assert launched["agents"][0]["stale"] is False
        assert launched["agents"][0]["current_version_no"] == 1

        refreshed = await flows_routes.refresh_agent_in_run(run["id"], agent_id)
        assert refreshed["updated"] is True
        assert refreshed["version"]["version_no"] == 2
        assert refreshed["version"]["source"] == "run-refresh"
        assert refreshed["version"]["label"] == f"run {run['id'][:8]}"
        return agent_id

    run_app(monkeypatch, scenario)


def test_refresh_error_codes(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "A")
        other_id = await make_agent(app_env, "Other")
        flow_id = await make_flow("f", {"nodes": [_node(agent_id, "task")], "edges": []})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        async def status_of(coro):
            try:
                await coro
            except HTTPException as exc:
                return exc.status_code
            return None

        assert await status_of(flows_routes.refresh_agent_in_run("nope", agent_id)) == 404
        assert await status_of(flows_routes.refresh_agent_in_run(run["id"], "nope")) == 404
        # an agent the run never launched with: nothing to refresh
        assert await status_of(flows_routes.refresh_agent_in_run(run["id"], other_id)) == 409
        assert await status_of(flows_routes.refresh_all_agents_in_run("nope")) == 404

        # an archived agent is refused — its payload would refresh silently
        await agents_routes.delete_agent(agent_id)
        assert await status_of(flows_routes.refresh_agent_in_run(run["id"], agent_id)) == 409

        # a still-running run is refused too: refresh only after it is over
        live_id = await make_agent(app_env, "Live")
        async with db_mod.session_scope() as s:
            live = await s.get(Agent, live_id)
            version = await versions_service.ensure_version(s, "agent", live)
            live_run = FlowRun(flow_id=flow_id, status="running",
                               agent_versions={live_id: version.id})
            s.add(live_run)
            await s.flush()
            live_run_id = live_run.id
        assert await status_of(
            flows_routes.refresh_agent_in_run(live_run_id, live_id)) == 409
        assert await status_of(
            flows_routes.refresh_all_agents_in_run(live_run_id)) == 409
        return run["id"]

    run_app(monkeypatch, scenario)


def test_refresh_all_reports_mixed_results(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        stale_id = await make_agent(app_env, "Stale")
        current_id = await make_agent(app_env, "Current")
        missing_id = await make_agent(app_env, "Missing")
        archived_id = await make_agent(app_env, "Archived")
        nodes = [_node(stale_id, "s", key="s"), _node(current_id, "c", key="c"),
                 _node(missing_id, "m", key="m"), _node(archived_id, "a", key="a")]
        flow_id = await make_flow("f", {"nodes": nodes, "edges": []})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        await agents_routes.update_agent(
            stale_id, AgentIn(name="Stale", engine="demo", system_prompt="edited"))
        # the definition vanishes behind the API's back (the stamp must survive)
        async with db_mod.session_scope() as s:
            await s.delete(await s.get(Agent, missing_id))
        await agents_routes.delete_agent(archived_id)     # archived, not deleted

        report = await flows_routes.refresh_all_agents_in_run(run["id"])
        by_agent = {r["agent_id"]: r for r in report["results"]}
        assert by_agent[stale_id]["status"] == "updated"
        assert by_agent[stale_id]["version_id"] != by_agent[stale_id]["previous_version_id"]
        assert by_agent[current_id]["status"] == "current"
        assert by_agent[missing_id]["status"] == "missing"
        assert by_agent[missing_id]["version_id"] == by_agent[missing_id]["previous_version_id"]
        assert by_agent[archived_id]["status"] == "archived"
        assert by_agent[archived_id]["name"] == "Archived"

        # only the stale agent's stamp moved
        async with db_mod.session_scope() as s:
            stamps = (await s.get(FlowRun, run["id"])).agent_versions
        assert stamps[stale_id] == by_agent[stale_id]["version_id"]
        assert stamps[missing_id] == by_agent[missing_id]["previous_version_id"]
        assert stamps[archived_id] == by_agent[archived_id]["previous_version_id"]
        return run["id"]

    run_app(monkeypatch, scenario)


def test_rerun_after_refresh_queues_the_new_pin(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        first_id = await make_agent(app_env, "First", system_prompt="FIRST ROLE")
        second_id = await make_agent(app_env, "Second", system_prompt="OLD ROLE")
        flow_id = await make_flow("f", {
            "nodes": [_node(first_id, "one", key="a"), _node(second_id, "two", key="b")],
            "edges": [{"from": "a", "to": "b", "condition": "always"}]})
        run = await flows_routes.run_flow(flow_id, FlowRunIn())
        await wait_for_runs([run["id"]])

        async def pins():
            async with db_mod.session_scope() as s:
                rows = (await s.execute(sa.select(NodeRun)
                                        .where(NodeRun.flow_run_id == run["id"]))).scalars().all()
                turns = {}
                for row in rows:
                    turn = await s.get(Turn, row.turn_id) if row.turn_id else None
                    turns[row.node_key] = (row.turn_id,
                                           turn.agent_version_id if turn else None)
                run_row = await s.get(FlowRun, run["id"])
                stamps = dict(run_row.agent_versions or {})
            return turns, stamps

        before, stamps_before = await pins()
        assert before["a"][1] and before["b"][1]
        assert stamps_before[second_id] == before["b"][1]

        # the second agent changes; the run is refreshed, not rerun yet
        await agents_routes.update_agent(
            second_id, AgentIn(name="Second", engine="demo", system_prompt="NEW ROLE"))
        refreshed = await flows_routes.refresh_agent_in_run(run["id"], second_id)
        assert refreshed["updated"] is True
        async with db_mod.session_scope() as s:
            agent = await s.get(Agent, second_id)
            run_row = await s.get(FlowRun, run["id"])
            snapshot, pin = await versions_service.agent_for_run(s, run_row, agent)
        assert snapshot.system_prompt == "NEW ROLE"
        assert pin == refreshed["version"]["id"]

        await flows_routes.rerun_flow_run(run["id"], FlowRerunIn(node_key="b"))
        await wait_for_runs([run["id"]])
        after, stamps_after = await pins()
        # the node above the rerun point is untouched; the rerun node got a new
        # turn pinned to the refreshed version
        assert after["a"] == before["a"]
        assert after["b"][0] != before["b"][0]
        assert after["b"][1] == refreshed["version"]["id"]
        assert stamps_after[second_id] == refreshed["version"]["id"]
        # the turn from the first attempt keeps its old pin (history is honest)
        async with db_mod.session_scope() as s:
            old_turn = await s.get(Turn, before["b"][0])
        assert old_turn.agent_version_id == before["b"][1]
        return run["id"]

    run_app(monkeypatch, scenario)
