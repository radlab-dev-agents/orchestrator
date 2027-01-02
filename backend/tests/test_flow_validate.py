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
        "definitions": {"agents": [{"key": "new", "name": "New"}]}})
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


def test_lint_flags_undeclared_inputs_only_when_inputs_are_declared():
    graph = {"inputs": [{"name": "target"}],
             "nodes": [agent("a", prompt="Scan {{ inputs.target }} and {{ inputs.extra }}")],
             "edges": []}
    assert any("not declared" in w for w in lint_graph(graph))
    assert not any("not declared" in w for w in lint_graph(
        {"nodes": graph["nodes"], "edges": []}))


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
