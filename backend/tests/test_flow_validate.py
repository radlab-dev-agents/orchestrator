"""The pure draft validation core (`app.flows.validate`) — L0/L2/L5.

Database-backed reference checks live in the route tests (`test_flow_draft.py`);
this module pins the rules that decide what the card blocks on before a save.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.flows.validate import (
    dropped_items,
    lint_graph,
    validate_draft,
    validate_graph_structure,
)


def agent(key, **extra):
    return {"key": key, "kind": "agent", "label": extra.pop("label", key),
            "agent_id": "a1", "prompt": "do it", **extra}


def test_a_valid_chain_passes():
    result = validate_draft({"nodes": [agent("scan"), agent("report")],
                             "edges": [{"from": "scan", "to": "report"}]})
    assert result["errors"] == []


def test_missing_agent_and_empty_prompt_are_blocking():
    result = validate_draft({"nodes": [{"key": "x", "kind": "agent", "label": "X"}],
                             "edges": []})
    assert any("no agent assigned" in e for e in result["errors"])
    assert any("empty prompt" in e for e in result["errors"])


def test_unknown_agent_key_and_command_key_are_blocking():
    result = validate_draft({
        "nodes": [{"key": "x", "kind": "agent", "label": "X", "agent_key": "ghost",
                   "prompt": "p"},
                  {"key": "y", "kind": "script", "label": "Y", "command_key": "ghost"}],
        "edges": []})
    assert any("unknown agent_key" in e for e in result["errors"])
    assert any("unknown command_key" in e for e in result["errors"])


def test_definitions_keys_resolve():
    result = validate_draft({
        "nodes": [{"key": "x", "kind": "agent", "label": "X", "agent_key": "new",
                   "prompt": "p"}],
        "edges": [],
        "definitions": {"agents": [{"key": "new", "name": "New", "engine": "demo"}]}})
    assert result["errors"] == []


def test_unknown_kind_and_duplicate_key_are_blocking():
    result = validate_draft({"nodes": [agent("x"), agent("x"),
                                       {"key": "y", "kind": "teleport", "label": "Y"}],
                             "edges": []})
    assert any("duplicate node key" in e for e in result["errors"])
    assert any("unknown kind" in e for e in result["errors"])


def test_unconditional_cycle_is_blocking_conditional_one_is_not():
    nodes = [agent("fix"), agent("test")]
    bad = validate_draft({"nodes": nodes,
                          "edges": [{"from": "fix", "to": "test"},
                                    {"from": "test", "to": "fix"}]})
    assert any("no conditional edge" in e for e in bad["errors"])
    ok = validate_draft({"nodes": [agent("fix", max_iterations=5),
                                   agent("test", max_iterations=5)],
                         "edges": [{"from": "fix", "to": "test"},
                                   {"from": "test", "to": "fix",
                                    "condition": "nodes.fix.output.ok == false"}]})
    assert ok["errors"] == []


def test_decision_without_cases_and_bad_edge_condition_are_blocking():
    result = validate_draft({
        "nodes": [agent("scan"),
                  {"key": "gate", "kind": "decision", "label": "Gate"}],
        "edges": [{"from": "scan", "to": "gate"},
                  {"from": "gate", "to": "scan", "condition": "nope"}]})
    assert any("no cases" in e for e in result["errors"])
    assert any("not a case label" in e for e in result["errors"])


def test_invalid_condition_expressions_are_blocking():
    # L3: a case `when` that does not parse, and a plain edge condition
    # touching a private name — the JS card mirrors both checks.
    result = validate_draft({
        "nodes": [agent("scan"),
                  {"key": "gate", "kind": "decision", "label": "Gate",
                   "cases": [{"label": "clean", "when": "nodes.scan.output.ok === 0"}]},
                  agent("report")],
        "edges": [{"from": "scan", "to": "gate"},
                  {"from": "gate", "to": "report", "condition": "clean"},
                  {"from": "scan", "to": "report", "condition": "_secret == 1"}]})
    assert any("case 'clean': invalid condition" in e for e in result["errors"])
    assert any("edge scan -> report: invalid condition '_secret == 1'" in e
               for e in result["errors"])


def test_foreach_bounds_are_blocking():
    result = validate_draft({"nodes": [{"key": "each", "kind": "foreach", "label": "Each",
                                        "flow_id": "f", "max_parallel": 99}], "edges": []})
    assert any("max_parallel" in e for e in result["errors"])
    assert any("no items expression" in e for e in result["errors"])


def test_engine_fields_join_rivals_isolate_effort_are_exposed():
    result = validate_draft({"nodes": [
        agent("plan", effort="high"),
        agent("code", effort="__agent__", rivals=["a-alt"], isolate=True, join="any"),
        {"key": "test", "kind": "script", "label": "Run tests", "command": "pytest",
         "join": "any", "effort": ""}],
        "edges": [{"from": "plan", "to": "code", "condition": "on_success"},
                  {"from": "code", "to": "test", "condition": "on_success"}]})
    assert result["errors"] == []


def test_bad_engine_fields_are_blocking():
    result = validate_draft({"nodes": [agent("x", join="some", isolate="yes",
                                              effort="ultra")], "edges": []})
    assert any("join" in e for e in result["errors"])
    assert any("isolate" in e for e in result["errors"])
    assert any("effort" in e for e in result["errors"])
    assert validate_graph_structure({"nodes": [
        {"key": "x", "kind": "agent", "label": "X", "agent_id": "a1",
         "prompt": "p", "join": "some", "isolate": 1, "effort": "ultra"}],
        "edges": []}) != []


def test_definitions_have_item_schemas_enforced():
    base = {"nodes": [{"key": "x", "kind": "agent", "label": "X", "agent_key": "new",
                       "prompt": "p"}], "edges": []}
    bad_agent = validate_draft({**base, "definitions": {
        "agents": [{"key": "new", "name": "New"}]}})
    assert any("engine" in e for e in bad_agent["errors"])
    bad_command = validate_draft({**base, "definitions": {
        "commands": [{"key": "c", "name": "C", "timeout_s": 0}]}})
    assert any("command" in e for e in bad_command["errors"])
    bad_map = validate_draft({**base, "definitions": {
        "maps": [{"key": "bad key", "entries": {"A": 3}}]}})
    assert any("maps" in e for e in bad_map["errors"])
    duplicate = validate_draft({**base, "definitions": {
        "agents": [{"key": "new", "name": "One", "engine": "demo"},
                   {"key": "new", "name": "Two", "engine": "demo"}]}})
    assert any("duplicate key" in e for e in duplicate["errors"])
    ok = validate_draft({**base, "definitions": {
        "agents": [{"key": "new", "name": "New", "engine": "demo", "max_turns": 10,
                    "files": [{"path": "notes.md", "content": "hi"}],
                    "env_sets": [{"name": "Keys", "vars": [{"key": "TOKEN"}]}]}],
        "commands": [{"key": "c", "name": "C", "command": "run"}],
        "maps": [{"key": "files", "entries": {"STATUS": "status.md"}}]}})
    assert ok["errors"] == []


def test_lint_flags_long_labels_duplicates_and_missing_output_schema():
    warnings = lint_graph({"nodes": [
        agent("a", label="Scan all the ports very carefully"),
        agent("b", label="Scan all the ports very carefully",
              prompt="Use {{ nodes.a.output.findings }}"),
    ], "edges": [{"from": "a", "to": "b"}]})
    assert any("more than 5 words" in w for w in warnings)
    assert any("share the label" in w for w in warnings)
    assert any("no output_schema" in w for w in warnings)


def test_lint_flags_decision_without_default_and_orphans():
    warnings = lint_graph({"nodes": [
        agent("scan"),
        {"key": "gate", "kind": "decision", "label": "Gate",
         "cases": [{"label": "ok", "when": "true"}]},
        agent("lonely"),
    ], "edges": [{"from": "scan", "to": "gate"}]})
    assert any("'default' outgoing edge" in w for w in warnings)
    assert any("unreachable" in w for w in warnings)


def test_lint_flags_undeclared_inputs_even_when_none_are_declared():
    graph = {"inputs": [{"name": "target"}],
             "nodes": [agent("a", prompt="Scan {{ inputs.target }} and {{ inputs.extra }}")],
             "edges": []}
    assert any("not declared" in w for w in lint_graph(graph))
    # No `inputs` key at all: every input a prompt uses is undeclared.
    bare = lint_graph({"nodes": graph["nodes"], "edges": []})
    assert any("input 'extra' is used" in w for w in bare)
    assert any("input 'target' is used" in w for w in bare)


def _gate_draft(cases, scan_schema=None):
    scan = agent("scan")
    if scan_schema is not None:
        scan["output_schema"] = scan_schema
    return {"nodes": [scan,
                      {"key": "gate", "kind": "decision", "label": "Gate",
                       "cases": cases},
                      agent("report")],
            "edges": [{"from": "scan", "to": "gate"},
                      {"from": "gate", "to": "report", "condition": "clean"},
                      {"from": "gate", "to": "report", "condition": "default"}]}


def test_decision_when_is_checked_against_output_schema():
    schema = {"type": "object",
              "properties": {"critical": {"type": "integer"},
                             "ok": {"type": "boolean"}}}
    ok = validate_draft(_gate_draft(
        [{"label": "clean", "when": "nodes.scan.output.critical == 0"}],
        scan_schema=schema))
    assert ok["errors"] == []
    undeclared = validate_draft(_gate_draft(
        [{"label": "clean", "when": "nodes.scan.output.mystery == 0"}],
        scan_schema=schema))
    assert any("field 'mystery' is not declared" in e
               for e in undeclared["errors"])
    mistyped = validate_draft(_gate_draft(
        [{"label": "clean", "when": "nodes.scan.output.critical == 'high'"}],
        scan_schema=schema))
    assert any("declared as integer but compared to a string" in e
               for e in mistyped["errors"])
    unknown = validate_draft(_gate_draft(
        [{"label": "clean", "when": "nodes.ghost.output.critical == 0"}],
        scan_schema=schema))
    assert any("references unknown node 'ghost'" in e for e in unknown["errors"])
    # No schema on the producer: nothing decidable — the lint warning covers it.
    schemaless = validate_draft(_gate_draft(
        [{"label": "clean", "when": "nodes.scan.output.anything == 0"}]))
    assert schemaless["errors"] == []


def test_groups_are_checked_against_the_nodes():
    result = validate_draft({
        "nodes": [agent("a"), agent("b")], "edges": [{"from": "a", "to": "b"}],
        "groups": [{"id": "g1", "name": "G", "nodes": ["a", "ghost"]},
                   {"id": "g1", "name": "G2", "nodes": ["b", "a"]},
                   {"id": "empty", "name": "Empty", "nodes": []}]})
    assert any("group 'g1': unknown node 'ghost'" in e for e in result["errors"])
    assert any("duplicate group id 'g1'" in e for e in result["errors"])
    assert any("more than one group" in e for e in result["errors"])
    assert any("group 'empty': has no nodes" in e for e in result["errors"])
    assert validate_draft({
        "nodes": [agent("a"), agent("b")], "edges": [{"from": "a", "to": "b"}],
        "groups": [{"id": "g1", "name": "G", "nodes": ["a", "b"]}]})["errors"] == []


def test_dropped_items_reports_missing_keys_and_bad_edges():
    dropped = dropped_items([{"key": "a"}, {"kind": "agent"}],
                            [{"from": "a", "to": "ghost"}, {"from": "a", "to": "a"}])
    assert dropped == ["node #2 has no key — dropped",
                       "edge a -> ghost: unknown node — dropped",
                       "edge a -> a: self-loop — dropped"]


def test_validate_graph_structure_covers_the_save_shape():
    problems = validate_graph_structure({
        "nodes": [{"key": "x", "kind": "script", "label": "X"}],
        "edges": [{"from": "x", "to": "ghost"}]})
    assert any("no command" in p for p in problems)
    assert any("unknown node" in p for p in problems)


def test_lint_flags_work_handed_on_by_an_always_edge():
    """A step that fails hands nothing on, so `always` after it checks or commits old work."""
    nodes = [agent("impl"), agent("scan", output_schema={"type": "object"}), agent("end"),
             {"key": "n", "kind": "note", "label": "N"}]

    def flagged(*edges):
        return [w for w in lint_graph({"nodes": nodes, "edges": [
            {"from": a, "to": b, "condition": c} for a, b, c in edges]}) if "goes on even" in w]

    assert len(flagged(("impl", "end", "always"), ("impl", "scan", ""))) == 2
    assert flagged(("impl", "end", "on_success"), ("impl", "end", "on_failure"),
                   ("scan", "end", "always"), ("impl", "n", "always")) == []
