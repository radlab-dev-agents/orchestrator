"""Tests for templates, conditions and the node readiness logic."""
from __future__ import annotations

import pytest
from app.flows.engine import _readiness
from app.flows.templates import TemplateRenderError, build_context, evaluate_condition, render


def node_states(**kwargs):
    """Shortcut: node_states(plan='succeeded') -> a dict of node states."""
    out = {}
    for key, status in kwargs.items():
        out[key] = {"status": status, "outputs": {"structured": {"verdict": "changes"},
                                                  "text": f"text {key}"}}
    return out


def test_render_reads_previous_node_output():
    ctx = build_context({"task": "add tests"}, node_states(plan="succeeded"), {"id": "r1"})
    text = render("Task: {{ inputs.task }}. Plan: {{ nodes.plan.output.verdict }}", ctx)
    assert text == "Task: add tests. Plan: changes"


def test_render_fails_loudly_on_typo():
    ctx = build_context({}, node_states(plan="succeeded"), {})
    with pytest.raises(TemplateRenderError):
        render("{{ nodes.plna.output.verdict }}", ctx)


def test_condition_shortcuts():
    ctx = build_context({}, {}, {})
    assert evaluate_condition("always", ctx) is True
    assert evaluate_condition("", ctx) is True
    assert evaluate_condition("never", ctx) is False


def test_condition_expression():
    ctx = build_context({}, node_states(review="succeeded"), {})
    assert evaluate_condition("nodes.review.output.verdict == 'changes'", ctx) is True
    assert evaluate_condition("nodes.review.output.verdict == 'ok'", ctx) is False


def test_condition_accepts_true_false_literals():
    ctx = build_context({}, node_states(a="succeeded"), {})
    ctx["nodes"]["a"]["output"]["passed"] = True
    assert evaluate_condition("nodes.a.output.passed == true", ctx) is True
    assert evaluate_condition("nodes.a.output.passed == True", ctx) is True
    assert evaluate_condition("nodes.a.output.passed == false", ctx) is False


def test_condition_has_no_builtins():
    ctx = build_context({}, {}, {})
    with pytest.raises(ValueError):
        evaluate_condition("__import__('os').system('echo hi')", ctx)


def test_readiness_waits_for_all_predecessors():
    states = node_states(a="succeeded", b="running")
    ready, skip, error = _readiness(
        [{"from": "a", "to": "c", "condition": "always"},
         {"from": "b", "to": "c", "condition": "always"}],
        states, build_context({}, states, {}))
    assert (ready, skip, error) == (False, False, "")


def test_readiness_join_all_requires_every_on_success_predecessor():
    states = node_states(a="succeeded", b="failed")
    ready, skip, _ = _readiness(
        [{"from": "a", "to": "c", "condition": "on_success"},
         {"from": "b", "to": "c", "condition": "on_success"}],
        states, build_context({}, states, {}))
    assert ready is False and skip is True


def test_readiness_join_any_starts_on_first_taken_edge():
    states = node_states(a="succeeded", b="failed")
    ready, skip, _ = _readiness(
        [{"from": "a", "to": "c", "condition": "on_success"},
         {"from": "b", "to": "c", "condition": "on_success"}],
        states, build_context({}, states, {}), join="any")
    assert ready is True and skip is False


def test_readiness_skips_when_no_edge_taken():
    states = node_states(a="failed")
    ready, skip, _ = _readiness([{"from": "a", "to": "c", "condition": "on_success"}],
                               states, build_context({}, states, {}))
    assert ready is False and skip is True


def test_first_node_is_ready():
    ready, skip, _ = _readiness([], {}, {})
    assert ready is True and skip is False
