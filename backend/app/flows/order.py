"""In which order a flow run executes its nodes — and what a rerun has to redo.

Two questions, one place:

* `execution_order(graph)` — the keys in the order a fresh run reaches them. A node
  runs after everything it depends on, so this is a topological order; inside one
  "wave" the graph's own order decides, which keeps the list stable between calls
  (the run view shows step numbers — they must not shuffle on every refresh).
* `downstream_of(graph, key)` — the node itself plus everything reachable from it:
  exactly the set that has to run again when the rerun starts at `key`.

Every **transition** counts as a dependency, conditions included: before a run we
cannot know which branch a condition will drop, so a node that *may* depend on another
one is scheduled after it. A link touching a note is not a transition — see
`flow_edges`.
"""
from __future__ import annotations

from typing import Any

from .templates import RESERVED_CONDITIONS, validate_condition

# Drawn on the canvas, never executed — no node run, nothing to rerun.
NOT_RUNNABLE = {"note"}


def _nodes(graph: dict | None) -> list[dict]:
    return [n for n in ((graph or {}).get("nodes") or []) if n.get("key")]


def _edges(graph: dict | None) -> list[dict]:
    return [e for e in ((graph or {}).get("edges") or []) if e]


def is_runnable(kind: str | None) -> bool:
    return (kind or "agent") not in NOT_RUNNABLE


def flow_edges(graph: dict | None) -> list[dict]:
    """The edges that actually carry the flow — a link to a note is not one of them.

    A note is a sticky note on the canvas: it never runs, so it can never pass the
    flow on. `agent -> note -> agent` therefore does NOT connect the two agents (draw
    the transition directly if that is what you mean), and an edge hanging off a note
    never makes its other end wait for something that will never finish.

    Everything that walks the graph for scheduling — the execution order, the rerun
    plan, the engine, the cycle check — goes through this function, so there is one
    answer to "what does this flow depend on".
    """
    kinds = {node["key"]: node.get("kind") for node in _nodes(graph)}
    return [edge for edge in _edges(graph)
            if edge.get("from") in kinds and edge.get("to") in kinds
            and is_runnable(kinds[edge["from"]]) and is_runnable(kinds[edge["to"]])
            and edge.get("from") != edge.get("to")]


def incoming_edges(nodes: dict[str, dict], edges: list[dict], key: str) -> list[dict]:
    """The edges that can hold `key` back — transitions from nodes that really run.

    The engine asks this before starting a node: an annotation link (a note on either
    end) is not a dependency, because nothing on the note side ever produces a state.
    Counting it would leave the node waiting for a node run that does not exist, and
    with no edge "selected" it would be skipped — which is what used to happen to an
    agent with a note drawn in front of it.
    """
    return [edge for edge in edges
            if edge.get("to") == key and edge.get("from") in nodes
            and is_runnable(nodes[edge["from"]].get("kind"))]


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
    levels = _levels(keys, flow_edges(graph))   # `keys` keeps the notes, the edges do not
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
    # Only transitions: a note is a sticky note, not a station the flow stops at, so
    # a rerun never walks through one (and never reaches what is drawn behind it).
    keys = [node["key"] for node in _nodes(graph)]
    successors: dict[str, list[str]] = {node_key: [] for node_key in keys}
    for edge in flow_edges(graph):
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


def sccs(graph: dict | None) -> list[set[str]]:
    """Strongly connected components of the transition graph (Kosaraju).

    Only multi-node components are cycles; a component of one node is a node
    that cannot reach itself (self-loops are not transitions — see
    `flow_edges` — so a step can never loop onto itself directly).
    """
    keys = [n["key"] for n in _nodes(graph) if is_runnable(n.get("kind"))]
    key_set = set(keys)
    succ: dict[str, list[str]] = {k: [] for k in keys}
    pred: dict[str, list[str]] = {k: [] for k in keys}
    for edge in flow_edges(graph):
        source, target = edge.get("from"), edge.get("to")
        if source in key_set and target in key_set:
            succ[source].append(target)
            pred[target].append(source)
    visited: set[str] = set()
    finish_order: list[str] = []
    for start in keys:
        if start in visited:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        while stack:
            node, index = stack[-1]
            if index == 0:
                if node in visited:
                    stack.pop()
                    continue
                visited.add(node)
            if index < len(succ[node]):
                stack[-1] = (node, index + 1)
                nxt = succ[node][index]
                if nxt not in visited:
                    stack.append((nxt, 0))
            else:
                finish_order.append(node)
                stack.pop()
    comps: list[set[str]] = []
    assigned: set[str] = set()
    for start in reversed(finish_order):
        if start in assigned:
            continue
        comp: set[str] = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node in comp or node in assigned:
                continue
            comp.add(node)
            stack.extend(pred[node])
        assigned |= comp
        comps.append(comp)
    return comps


def cycle_groups(graph: dict | None) -> dict[str, set[str]]:
    """Key -> its cycle (SCC) for keys that sit on one; empty outside cycles."""
    return {key: comp for comp in sccs(graph) if len(comp) > 1 for key in comp}


def _is_conditional(edge: dict, kinds: dict[str, str]) -> bool:
    if kinds.get(edge.get("from")) == "decision":
        return True
    return (edge.get("condition") or "always").strip() not in ("", "always", "true")


def conditional_cycle_problems(graph: dict | None) -> list[str]:
    """A cycle is legal only through a conditional edge (or a decision node):
    an unconditional cycle would spin until max_iterations on every run."""
    kinds = {n["key"]: n.get("kind") for n in _nodes(graph)}
    problems: list[str] = []
    for comp in sccs(graph):
        if len(comp) < 2:
            continue
        internal = [e for e in flow_edges(graph)
                    if e.get("from") in comp and e.get("to") in comp]
        if internal and not any(_is_conditional(e, kinds) for e in internal):
            problems.append(
                "cycle detected (" + " -> ".join(sorted(comp)) + ") has no conditional "
                "edge — it would loop forever; route the way back through a decision "
                "node or a condition, or break the cycle")
    return problems


def max_iterations_problems(graph: dict | None) -> list[str]:
    """`max_iterations` bounds how often a node in a conditional cycle may run."""
    problems: list[str] = []
    for node in _nodes(graph):
        value = node.get("max_iterations")
        if value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 100:
            problems.append(
                f"node '{node['key']}': max_iterations must be an integer between 1 and 100")
    return problems


MAX_RIVALS = 3


def step_agents(node: dict) -> list[str]:
    """Every agent of a step: its own one and those who try the same (`rivals`)."""
    if (node.get("kind") or "agent") != "agent" or not node.get("agent_id"):
        return []
    rivals = node.get("rivals")
    return [node["agent_id"], *(r for r in rivals if isinstance(r, str) and r)] \
        if isinstance(rivals, list) else [node["agent_id"]]


def undecided(outputs: dict | None) -> bool:
    """Is a step done by several agents waiting for a human to choose one answer?"""
    duel = (outputs or {}).get("duel")
    return bool(duel) and duel.get("winner") is None


def rivals_problems(graph: dict | None) -> list[str]:
    problems: list[str] = []
    for node in _nodes(graph):
        rivals = node.get("rivals")
        if rivals is None:
            continue
        if not isinstance(rivals, list) or len(rivals) > MAX_RIVALS \
                or not all(isinstance(r, str) and r for r in rivals):
            problems.append(f"node '{node['key']}': rivals must be at most {MAX_RIVALS} agents")
        elif rivals and node.get("isolate") is False:
            problems.append(f"node '{node['key']}': several agents need copies of their own, "
                            "so the step cannot work on the copy of the run")
    return problems


def until_problems(graph: dict | None) -> list[str]:
    """`until` — the command an agent step repeats for until it exits with 0."""
    problems: list[str] = []
    for node in _nodes(graph):
        if node.get("until") is not None and not isinstance(node["until"], str):
            problems.append(f"node '{node['key']}': until must be a shell command")
        tries = node.get("until_tries")
        if tries is not None and (not isinstance(tries, int) or isinstance(tries, bool)
                                  or not 1 <= tries <= 20):
            problems.append(f"node '{node['key']}': until_tries must be between 1 and 20")
    return problems


def decision_problems(graph: dict | None) -> list[str]:
    """Decision nodes and condition expressions, wherever they appear."""
    nodes = {n["key"]: n for n in _nodes(graph)}
    kinds = {k: n.get("kind") for k, n in nodes.items()}
    problems: list[str] = []
    labels_by_node: dict[str, set[str]] = {}
    for key, node in nodes.items():
        if node.get("kind") != "decision":
            continue
        cases = node.get("cases") or []
        if not isinstance(cases, list):
            problems.append(f"decision node '{key}': cases must be a list")
            cases = []
        labels: set[str] = set()
        for index, case in enumerate(cases):
            if not isinstance(case, dict):
                problems.append(f"decision node '{key}': case #{index + 1} must be an object")
                continue
            label = str(case.get("label") or f"case{index + 1}").strip()
            if not label or label in RESERVED_CONDITIONS or label == "default":
                problems.append(
                    f"decision node '{key}': case label '{label}' is reserved — pick another")
            if label in labels:
                problems.append(f"decision node '{key}': duplicate case label '{label}'")
            labels.add(label)
            error = validate_condition(case.get("when"))
            if error:
                problems.append(f"decision node '{key}' case '{label}': {error}")
        labels_by_node[key] = labels
    for edge in flow_edges(graph):
        condition = (edge.get("condition") or "").strip()
        source, target = edge.get("from"), edge.get("to")
        if kinds.get(source) == "decision":
            if condition and condition != "default" \
                    and condition not in labels_by_node.get(source, set()):
                problems.append(
                    f"edge {source} -> {target}: condition '{condition}' is not a case "
                    f"label of decision '{source}' (or 'default')")
            continue
        if condition == "default":
            problems.append(
                f"edge {source} -> {target}: 'default' is only for edges leaving a decision node")
            continue
        error = validate_condition(condition)
        if error:
            problems.append(f"edge {source} -> {target}: {error}")
    return problems
