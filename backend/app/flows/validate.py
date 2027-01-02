"""Deterministic draft/flow validation — the pure core shared by the server.

The chat UI mirrors these checks in `static/js/views/draft-validate.js` so a
draft card can show blocking errors before anything is saved; this module is
the source of truth for what `POST /flow-draft/apply` (and the read-only
`POST /flow-draft/validate`) refuse.

Two tiers, matching the plan in `plans/draft-flow-improvement.md` §4.3:

* **blocking** (`validate_graph_structure` / `validate_draft`) — schema,
  references that can be decided from the graph alone, and the graph rules
  from `order.py` (conditional cycles, decision cases, `max_iterations`).
  A save with blocking problems is refused.
* **warnings** (`lint_graph`) — quality lints that never block: duplicate or
  over-long labels, a consumed result without `output_schema`, a decision
  without a `default` edge, orphaned nodes, a cycle node without
  `max_iterations`.

Database-backed reference checks (does this agent/command/flow exist, does it
belong to another project) stay in `api/routes/flows.py`, which layers them on
top of `validate_graph_structure`.
"""
from __future__ import annotations

import math
import re

from ..engines.base import EFFORT_LEVELS, clean_effort
from .order import (
    conditional_cycle_problems,
    decision_problems,
    max_iterations_problems,
    rivals_problems,
    sccs,
    until_problems,
)
from .templates import referenced_nodes

# "Repeat for each": how many items a step takes when it does not say, and at most.
DEFAULT_ITEMS, MOST_ITEMS = 100, 1000

KNOWN_KINDS = {"agent", "script", "approval", "subflow", "decision", "foreach", "pull_request",
               "note"}

# A label longer than this many words will not fit the 210px canvas card.
_MAX_LABEL_WORDS = 5


def _nodes(graph: dict | None) -> list[dict]:
    return [n for n in ((graph or {}).get("nodes") or []) if isinstance(n, dict)]


def _edges(graph: dict | None) -> list[dict]:
    return [e for e in ((graph or {}).get("edges") or []) if isinstance(e, dict)]


def item_limit_problems(key: str, node: dict) -> list[str]:
    most = node.get("max_items")
    if most is None or (type(most) is int and 1 <= most <= MOST_ITEMS):
        return []
    return [f"node '{key}': max_items must be between 1 and {MOST_ITEMS}"]


def dropped_items(raw_nodes: list | None, raw_edges: list | None) -> list[str]:
    """What normalisation would silently drop — reported, never hidden.

    `_graph()` drops nodes without a key and edges to unknown keys; a draft
    that the model believed complete must not shrink without a message.
    """
    dropped: list[str] = []
    keys: set[str] = set()
    for index, node in enumerate(raw_nodes or []):
        if not isinstance(node, dict) or not str(node.get("key") or "").strip():
            dropped.append(f"node #{index + 1} has no key — dropped")
        else:
            keys.add(str(node["key"]).strip())
    for edge in raw_edges or []:
        if not isinstance(edge, dict):
            dropped.append(f"edge {edge!r} is not an object — dropped")
            continue
        src, dst = edge.get("from") or edge.get("source"), edge.get("to") or edge.get("target")
        if src not in keys or dst not in keys:
            dropped.append(f"edge {src} -> {dst}: unknown node — dropped")
        elif src == dst:
            dropped.append(f"edge {src} -> {dst}: self-loop — dropped")
    return dropped


def validate_graph_structure(graph: dict | None) -> list[str]:
    """Blocking problems decidable from the graph alone (no database).

    `graph` is the *normalised* shape (`_graph()` output): keys present,
    `kind` defaulted, edges already filtered. Draft-level checks that allow
    `agent_key`/`command_key` live in `validate_draft`.
    """
    problems: list[str] = []
    seen: set[str] = set()
    for node in _nodes(graph):
        key = str(node.get("key") or "")
        if key in seen:
            problems.append(f"duplicate node key '{key}'")
        seen.add(key)
        kind = node.get("kind") or "agent"
        if kind not in KNOWN_KINDS:
            problems.append(f"node '{key}': unknown kind '{kind}'")
        if kind == "agent":
            if not node.get("agent_id"):
                problems.append(f"node '{key}': no agent assigned")
            if not str(node.get("prompt") or "").strip():
                problems.append(f"node '{key}': empty prompt template")
        elif kind == "script":
            if not node.get("command_id") and not str(node.get("command") or "").strip():
                problems.append(f"node '{key}': no command")
        elif kind in ("subflow", "foreach") and not node.get("flow_id"):
            problems.append(f"node '{key}': no sub-flow selected")
        if kind == "foreach":
            mp = node.get("max_parallel", 1)
            if not isinstance(mp, int) or isinstance(mp, bool) or not 1 <= mp <= 10:
                problems.append(f"node '{key}': max_parallel must be between 1 and 10")
            problems.extend(item_limit_problems(key, node))
            if node.get("items") is None:
                problems.append(f"node '{key}': no items expression")
    for edge in _edges(graph):
        src, dst = edge.get("from"), edge.get("to")
        if src not in seen or dst not in seen:
            problems.append(f"edge {src} -> {dst}: unknown node")
        elif src == dst:
            problems.append(f"edge {src} -> {dst}: self-loop")
    problems.extend(conditional_cycle_problems(graph))
    problems.extend(decision_problems(graph))
    problems.extend(max_iterations_problems(graph))
    problems.extend(until_problems(graph))
    problems.extend(rivals_problems(graph))
    return problems


def validate_draft(draft: dict | None) -> dict[str, list[str]]:
    """Blocking errors + quality warnings for a raw draft JSON.

    Unlike `validate_graph_structure` this accepts the draft's own reference
    forms: `agent_key`/`command_key` into `definitions`, and nodes that
    reference catalog ids by `agent_id`/`command_id`/`flow_id`.
    """
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(draft, dict) or not isinstance(draft.get("nodes"), list) \
            or not draft["nodes"]:
        return {"errors": ["draft has no nodes"], "warnings": warnings}
    defs = draft.get("definitions") or {}
    agent_keys = {str(a.get("key")) for a in defs.get("agents") or [] if isinstance(a, dict)}
    command_keys = {str(c.get("key")) for c in defs.get("commands") or [] if isinstance(c, dict)}
    keys: set[str] = set()
    for index, node in enumerate(draft["nodes"]):
        if not isinstance(node, dict) or not str(node.get("key") or "").strip():
            errors.append(f"node #{index + 1} has no key")
            continue
        key = str(node["key"]).strip()
        if key in keys:
            errors.append(f"duplicate node key '{key}'")
        keys.add(key)
        kind = node.get("kind") or "agent"
        if kind not in KNOWN_KINDS:
            errors.append(f"node '{key}': unknown kind '{kind}'")
        if kind == "agent":
            if node.get("agent_key"):
                if str(node["agent_key"]) not in agent_keys:
                    errors.append(
                        f"node '{key}': unknown agent_key {node['agent_key']!r} "
                        "(no such agent in definitions)")
            elif not node.get("agent_id"):
                errors.append(f"node '{key}': no agent assigned")
            if not str(node.get("prompt") or "").strip():
                errors.append(f"node '{key}': empty prompt template")
        elif kind == "script":
            if node.get("command_key"):
                if str(node["command_key"]) not in command_keys:
                    errors.append(
                        f"node '{key}': unknown command_key {node['command_key']!r} "
                        "(no such command in definitions)")
            elif not node.get("command_id") and not str(node.get("command") or "").strip():
                errors.append(f"node '{key}': no command")
        elif kind in ("subflow", "foreach") and not node.get("flow_id"):
            errors.append(f"node '{key}': no sub-flow selected")
        if kind == "foreach":
            mp = node.get("max_parallel", 1)
            if not isinstance(mp, int) or isinstance(mp, bool) or not 1 <= mp <= 10:
                errors.append(f"node '{key}': max_parallel must be between 1 and 10")
            errors.extend(item_limit_problems(key, node))
            if node.get("items") is None:
                errors.append(f"node '{key}': no items expression")
        if kind == "decision":
            cases = node.get("cases")
            if not isinstance(cases, list) or not cases:
                errors.append(f"decision node '{key}': no cases")
    for edge in draft.get("edges") or []:
        if not isinstance(edge, dict):
            errors.append(f"edge {edge!r} is not an object")
            continue
        src, dst = edge.get("from"), edge.get("to")
        if src not in keys or dst not in keys:
            errors.append(f"edge {src} -> {dst}: unknown node")
        elif src == dst:
            errors.append(f"edge {src} -> {dst}: self-loop")
    # Graph rules, on the normalised shape so order.py sees the same input as
    # the save path does.
    normalised = {"nodes": [{**n, "kind": n.get("kind") or "agent"} for n in draft["nodes"]
                            if isinstance(n, dict) and str(n.get("key") or "").strip()],
                  "edges": [e for e in (draft.get("edges") or []) if isinstance(e, dict)]}
    errors.extend(conditional_cycle_problems(normalised))
    errors.extend(decision_problems(normalised))
    errors.extend(max_iterations_problems(normalised))
    errors.extend(until_problems(normalised))
    errors.extend(rivals_problems(normalised))
    warnings.extend(lint_graph(draft))
    return {"errors": errors, "warnings": warnings}


# Canvas geometry shared with the draft card / editor: a node card is
# 210x78 px, so two placed nodes closer than that overlap on screen.
NODE_CARD_W, NODE_CARD_H = 210, 78
_MAX_COORD = 100_000
_EDGE_PORTS = {"top", "right", "bottom", "left"}


def layout_problems(raw_nodes: list | None, raw_edges: list | None) -> list[str]:
    """Blocking problems in the *explicit* canvas geometry of a draft.

    Only positions/ports the draft actually carries are judged — a draft
    without positions is auto-laid-out by the editor, so absence is not a
    problem. A position that is malformed (half a pair, non-numeric,
    non-finite or absurdly far away), two placed cards overlapping, or a
    port outside the four canvas sides is degenerate: the apply path
    refuses it instead of storing a layout nobody can read.
    """
    problems: list[str] = []
    placed: list[tuple[str, float, float]] = []
    for node in raw_nodes or []:
        if not isinstance(node, dict):
            continue
        key = str(node.get("key") or "").strip()
        pos = node.get("position")
        if isinstance(pos, dict):
            if "x" not in pos or "y" not in pos:
                problems.append(f"node '{key}': position needs both x and y")
                continue
            x, y = pos["x"], pos["y"]
        elif "x" in node or "y" in node:
            if "x" not in node or "y" not in node:
                problems.append(f"node '{key}': position needs both x and y")
                continue
            x, y = node["x"], node["y"]
        else:
            continue  # unplaced: the editor lays it out
        if (not isinstance(x, (int, float)) or isinstance(x, bool)
                or not isinstance(y, (int, float)) or isinstance(y, bool)
                or not math.isfinite(x) or not math.isfinite(y)):
            problems.append(f"node '{key}': position must be finite numbers")
            continue
        if abs(x) > _MAX_COORD or abs(y) > _MAX_COORD:
            problems.append(f"node '{key}': position is outside the canvas")
            continue
        placed.append((key, float(x), float(y)))
    for i, (key_a, x_a, y_a) in enumerate(placed):
        for key_b, x_b, y_b in placed[i + 1:]:
            if abs(x_a - x_b) < NODE_CARD_W and abs(y_a - y_b) < NODE_CARD_H:
                problems.append(
                    f"nodes '{key_a}' and '{key_b}' overlap at "
                    f"({x_a:g}, {y_a:g}) / ({x_b:g}, {y_b:g}) — "
                    "place cards at least 210px apart horizontally or 78px vertically")
    for edge in raw_edges or []:
        if not isinstance(edge, dict):
            continue
        src = edge.get("from") or edge.get("source") or "?"
        dst = edge.get("to") or edge.get("target") or "?"
        for field in ("from_port", "to_port"):
            if field in edge and edge[field] not in _EDGE_PORTS:
                problems.append(
                    f"edge {src} -> {dst}: {field} {edge[field]!r} is not one of "
                    "top, right, bottom, left")
    return problems


def lint_graph(graph: dict | None) -> list[str]:
    """Quality warnings (never blocking). Works on raw drafts and saved graphs."""
    warnings: list[str] = []
    nodes = _nodes(graph)
    if not nodes:
        return warnings
    by_key = {str(n.get("key")): n for n in nodes if str(n.get("key") or "").strip()}
    labels: dict[str, str] = {}
    for key, node in by_key.items():
        label = str(node.get("label") or key).strip()
        if len(label.split()) > _MAX_LABEL_WORDS:
            warnings.append(
                f"node '{key}': label '{label}' has more than {_MAX_LABEL_WORDS} words "
                "— shorten it to a verb + object so it fits the card")
        if label.lower() in labels:
            warnings.append(f"nodes '{labels[label.lower()]}' and '{key}' share the "
                            "label '" + label + "'")
        labels.setdefault(label.lower(), key)
    # A consumed result needs a declared shape on the producer.
    consumed: set[str] = set()
    for node in nodes:
        for field in ("prompt", "command"):
            for ref in referenced_nodes(str(node.get(field) or "")):
                consumed.add(ref)
    for key in sorted(consumed):
        producer = by_key.get(key)
        if producer and (producer.get("kind") or "agent") == "agent" \
                and not producer.get("output_schema"):
            warnings.append(
                f"node '{key}': its result is consumed by another node but it "
                "declares no output_schema")
    # A decision without a `default` edge leaves unmatched outputs unrouted.
    edges = _edges(graph)
    for key, node in by_key.items():
        if node.get("kind") == "decision" and not any(
                e.get("from") == key and (e.get("condition") or "") == "default"
                for e in edges):
            warnings.append(
                f"decision node '{key}': no 'default' outgoing edge — "
                "unmatched outputs have nowhere to go")
    # Work that failed is not handed on: `always` lets the next step go on without it.
    for edge in edges:
        source, target = by_key.get(str(edge.get("from"))), by_key.get(str(edge.get("to")))
        if source and target and (source.get("kind") or "agent") == "agent" \
                and not source.get("output_schema") and target.get("kind") != "note" \
                and str(edge.get("condition") or "always").strip() == "always":
            warnings.append(
                f"edge {edge['from']} -> {edge['to']}: goes on even when '{edge['from']}' "
                "fails, without its work — use 'on_success'")
    # A level nobody knows would be dropped without a word.
    agents = ((graph.get("definitions") or {}).get("agents") or [])
    for what, things in (("node", nodes), ("agent", agents)):
        for thing in things:
            level = thing.get("effort") if isinstance(thing, dict) else None
            if level and level != "__agent__" and not clean_effort(level):
                warnings.append(f"{what} '{thing.get('key')}': unknown effort '{level}' — use one "
                                f"of {', '.join(EFFORT_LEVELS)}")
    # Orphans: a runnable node with no edge at all in a multi-node graph.
    if len(by_key) > 1:
        linked = {str(e.get("from")) for e in edges} | {str(e.get("to")) for e in edges}
        for key, node in by_key.items():
            if (node.get("kind") or "agent") != "note" and key not in linked:
                warnings.append(f"node '{key}': no edges — unreachable from the rest "
                                "of the flow")
    # Cycle members without a bound may loop far longer than intended.
    for comp in sccs(graph):
        if len(comp) < 2:
            continue
        for key in sorted(comp):
            if by_key.get(key, {}).get("max_iterations") is None:
                warnings.append(
                    f"node '{key}': in a cycle without max_iterations — set a bound "
                    "so the loop is guaranteed to stop")
    # Declared inputs that prompts use but the draft never declares.
    declared = {str(i.get("name") if isinstance(i, dict) else i)
                for i in (graph.get("inputs") or [])}
    if declared:
        used: set[str] = set()
        for node in nodes:
            for field in ("prompt", "command"):
                used.update(re.findall(r"\{\{\s*inputs\.([\w]+)", str(node.get(field) or "")))
        for name in sorted(used - declared):
            warnings.append(f"input '{name}' is used in a prompt but not declared "
                            "in the draft's inputs")
    return warnings
