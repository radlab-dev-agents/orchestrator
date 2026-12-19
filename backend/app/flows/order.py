"""In which order a flow run executes its nodes — and what a rerun has to redo.

Two questions, one place:

* `execution_order(graph)` — the keys in the order a fresh run reaches them. A node
  runs after everything it depends on, so this is a topological order; inside one
  "wave" the graph's own order decides, which keeps the list stable between calls
  (the run view shows step numbers — they must not shuffle on every refresh).
* `downstream_of(graph, key)` — the node itself plus everything reachable from it:
  exactly the set that has to run again when the rerun starts at `key`.

Every edge counts as a dependency, conditions included: before a run we cannot know
which branch a condition will drop, so a node that *may* depend on another one is
scheduled after it.
"""
from __future__ import annotations

from typing import Any

# Drawn on the canvas, never executed — no node run, nothing to rerun.
NOT_RUNNABLE = {"note"}


def _nodes(graph: dict | None) -> list[dict]:
    return [n for n in ((graph or {}).get("nodes") or []) if n.get("key")]


def _edges(graph: dict | None) -> list[dict]:
    return [e for e in ((graph or {}).get("edges") or []) if e]


def is_runnable(kind: str | None) -> bool:
    return (kind or "agent") not in NOT_RUNNABLE


def _levels(keys: list[str], edges: list[dict]) -> dict[str, int]:
    """Longest path from a source. Tolerant of cycles (a simulated loop is legal in a
    flow), which simply cannot deepen the level any more."""
    predecessors: dict[str, list[str]] = {key: [] for key in keys}
    for edge in edges:
        source, target = edge.get("from"), edge.get("to")
        if source in predecessors and target in predecessors:
            predecessors[target].append(source)

    levels: dict[str, int] = {}
    visiting: set[str] = set()

    def walk(key: str) -> int:
        if key in levels:
            return levels[key]
        if key in visiting:                 # cycle — break it here, the order stays total
            return 0
        visiting.add(key)
        levels[key] = max((walk(source) + 1 for source in predecessors[key]), default=0)
        visiting.discard(key)
        return levels[key]

    for key in keys:
        walk(key)
    return levels


def execution_order(graph: dict | None) -> list[str]:
    """Node keys in the order the run will execute them (stable, cycle-tolerant).

    Notes are left out: they are annotations on the canvas, not steps — numbering
    them would put gaps in the step numbers the run view shows.
    """
    nodes = _nodes(graph)
    keys = [node["key"] for node in nodes]
    if not keys:
        return []
    levels = _levels(keys, _edges(graph))       # levels need every node, notes included
    position = {key: index for index, key in enumerate(keys)}
    kinds = {node["key"]: node.get("kind") for node in nodes}
    ordered = sorted(keys, key=lambda key: (levels[key], position[key]))
    return [key for key in ordered if is_runnable(kinds.get(key))]


def steps(graph: dict | None) -> dict[str, int]:
    """1-based step number of every node, e.g. {'plan': 1, 'code': 2}."""
    return {key: index + 1 for index, key in enumerate(execution_order(graph))}


def downstream_of(graph: dict | None, key: str) -> list[str]:
    """`key` and every node that (directly or not) depends on it, in execution order.

    This is the rerun plan: the nodes above keep their outputs, everything from `key`
    onwards runs again — and nothing else.
    """
    order = execution_order(graph)
    if key not in order:
        return []
    # Walk every node, notes included — a note between two steps must not break the
    # path that connects them; it is only dropped from the answer.
    keys = [node["key"] for node in _nodes(graph)]
    successors: dict[str, list[str]] = {node_key: [] for node_key in keys}
    for edge in _edges(graph):
        source, target = edge.get("from"), edge.get("to")
        if source in successors and target in successors:
            successors[source].append(target)

    seen: set[str] = set()
    stack = [key]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(successors.get(current, ()))
    return [node_key for node_key in order if node_key in seen]


def rerun_plan(graph: dict | None, key: str) -> dict[str, Any]:
    """Everything the UI wants to show before starting a rerun."""
    nodes = {node["key"]: node for node in _nodes(graph)}
    node = nodes.get(key)
    if node is None:
        raise KeyError(key)
    if not is_runnable(node.get("kind")):
        raise ValueError(f"node '{key}' is a {node.get('kind')} — it has nothing to run")
    targets = downstream_of(graph, key)
    return {"node": key, "label": node.get("label") or key,
            "rerun": targets, "steps": {k: steps(graph)[k] for k in targets}}
