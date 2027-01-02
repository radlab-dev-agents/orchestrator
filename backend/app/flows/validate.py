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

import ast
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

# The single source of truth for a ```flow-draft block. The prompt in
# `services/flow_draft.py` prints this schema, `validate_draft` enforces it
# (present fields: types, enums, ranges, item shapes), and the Pydantic
# `Draft*In` models in `api/routes/schemas.py` mirror its definitions.
# Node effort also accepts "" (CLI default) and "__agent__" (follow the
# agent) — the values `_graph()` / the editor store — not just the levels.
FLOW_DRAFT_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["name", "scope", "nodes", "edges"],
    "properties": {
        "name": {"type": "string"},
        "description": {"type": "string"},
        "scope": {"enum": ["global", "project"]},
        "target_branch": {"type": "string"}, "max_cost_usd": {"type": "number", "minimum": 0},
        "files": {"type": "array", "items": {"type": "object"}},
        "inputs": {"type": "array", "items": {
            "type": "object", "required": ["name"],
            "properties": {"name": {"type": "string"}, "description": {"type": "string"}}}},
        "nodes": {"type": "array", "items": {
            "type": "object", "required": ["key", "kind", "label"],
            "properties": {
                "key": {"type": "string"}, "kind": {"enum": sorted(KNOWN_KINDS)},
                "label": {"type": "string"},
                "agent_id": {"type": "string"}, "agent_key": {"type": "string"},
                "prompt": {"type": "string"}, "output_schema": {"type": "object"},
                "command_id": {"type": "string"}, "command_key": {"type": "string"},
                "command": {"type": "string"}, "message": {"type": "string"},
                "note": {"type": "string"},
                "flow_id": {"type": "string"}, "items": {"type": "string"},
                "inputs": {"type": "object"}, "capabilities": {"type": "object"},
                "max_parallel": {"type": "integer", "minimum": 1, "maximum": 10},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 1000},
                "cases": {"type": "array", "items": {
                    "type": "object", "required": ["label", "when"],
                    "properties": {"label": {"type": "string"}, "when": {"type": "string"}}}},
                "max_iterations": {"type": "integer", "minimum": 1, "maximum": 100},
                "until": {"type": "string"}, "until_tries": {"type": "integer", "minimum": 1, "maximum": 20},
                "effort": {"enum": [*EFFORT_LEVELS, "", "__agent__"]},
                "join": {"enum": ["all", "any"]}, "isolate": {"type": "boolean"},
                "rivals": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
                "timeout_s": {"type": "integer", "minimum": 1},
                "map_keys": {"type": "array", "items": {"type": "string"}},
                "position": {"type": "object",
                             "properties": {"x": {"type": "number"}, "y": {"type": "number"}}},
            }}},
        "edges": {"type": "array", "items": {
            "type": "object", "required": ["from", "to", "condition"],
            "properties": {
                "from": {"type": "string"}, "to": {"type": "string"},
                "condition": {"type": "string"},
                "from_port": {"enum": ["top", "right", "bottom", "left"]},
                "to_port": {"enum": ["top", "right", "bottom", "left"]}}}},
        "groups": {"type": "array", "items": {
            "type": "object", "required": ["id", "name", "nodes"],
            "properties": {"id": {"type": "string"}, "name": {"type": "string"},
                           "nodes": {"type": "array", "items": {"type": "string"}}}}},
        "definitions": {"type": "object", "properties": {
            "agents": {"type": "array", "maxItems": 20, "items": {
                "type": "object", "required": ["key", "name", "engine"],
                "properties": {
                    **{name: {"type": "string"} for name in (
                        "key", "name", "description", "engine", "model", "system_prompt",
                        "skill_prompt", "working_dir", "permission_preset", "emoji", "color")},
                    "runner_id": {"type": ["string", "null"]},
                    "effort": {"enum": [*EFFORT_LEVELS, ""]},
                    "env_set_ids": {"type": "array", "items": {"type": "string"}},
                    "map_keys": {"type": "array", "items": {"type": "string"}},
                    "isolate_worktree": {"type": "boolean"},
                    "approval_bridge": {"type": "boolean"},
                    "auto_env": {"type": "boolean"}, "attach_maps": {"type": "boolean"},
                    "max_turns": {"type": "integer", "minimum": 0, "maximum": 10000},
                    "turn_timeout_s": {"type": "integer", "minimum": 30},
                    "max_budget_usd": {"type": ["number", "null"], "minimum": 0},
                    "concurrency_limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "engine_opts": {"type": "object"}, "capabilities": {"type": "object"},
                    "files": {"type": "array", "items": {
                        "type": "object", "required": ["path"],
                        "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 300},
                                       "content": {"type": "string"}}}},
                    "env_sets": {"type": "array", "items": {
                        "type": "object", "required": ["name"],
                        "properties": {"name": {"type": "string"}, "description": {"type": "string"},
                                       "vars": {"type": "array", "items": {
                                           "type": "object", "required": ["key"],
                                           "properties": {"key": {"type": "string"},
                                                          "value": {"type": "string"},
                                                          "is_secret": {"type": "boolean"}}}}}}}}}},
            "commands": {"type": "array", "maxItems": 20, "items": {
                "type": "object", "required": ["key", "name", "command"],
                "properties": {
                    "key": {"type": "string", "minLength": 1, "maxLength": 60},
                    "name": {"type": "string", "minLength": 1, "maxLength": 120},
                    "description": {"type": "string"},
                    "command": {"type": "string", "minLength": 1},
                    "timeout_s": {"type": "integer", "minimum": 1, "maximum": 86400},
                    "runner_id": {"type": ["string", "null"]}}}},
            "maps": {"type": "array", "maxItems": 10, "items": {
                "type": "object", "required": ["key"],
                "properties": {
                    "key": {"type": "string", "minLength": 1, "maxLength": 60,
                            "pattern": r"^[A-Za-z0-9_-]+$"},
                    "path": {"type": "string"}, "content": {"type": "string"},
                    "entries": {"type": "object", "additionalProperties": {"type": "string"}}}}}}},
    },
}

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
        # Engine fields the draft schema exposes: a stored graph must carry
        # only values the engine understands (`_graph` defaults join to "all"
        # and drops unknown efforts, so these only fire on raw graphs).
        if node.get("join") is not None and node.get("join") not in ("all", "any"):
            problems.append(f"node '{key}': join must be 'all' or 'any'")
        if node.get("isolate") is not None and not isinstance(node.get("isolate"), bool):
            problems.append(f"node '{key}': isolate must be a boolean")
        effort = node.get("effort")
        if effort is not None and not (isinstance(effort, str)
                                       and (effort.lower() in EFFORT_LEVELS
                                            or effort in ("", "__agent__"))):
            problems.append(f"node '{key}': unknown effort {effort!r} — use one "
                            f"of {', '.join(EFFORT_LEVELS)}")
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


def _is_schema_type(value: object, kind: str) -> bool:
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "null":
        return value is None
    return True


def _required_enforced(path: str) -> bool:
    """Required fields are enforced inside definitions / inputs / groups /
    decision cases, where a missing field cannot be defaulted safely. The
    draft top level and nodes keep their existing, more forgiving defaults
    (kind defaults to agent, edges may omit a condition, …)."""
    bare = path[len("draft."):] if path.startswith("draft.") else path
    return (bare.startswith("definitions") or bare.startswith("inputs[")
            or bare.startswith("groups[") or ".cases[" in bare)


def _schema_problems(instance: object, schema: dict, path: str = "draft") -> list[str]:
    """A small JSON-Schema checker for the subset `FLOW_DRAFT_SCHEMA` uses.

    No dependency is added for one schema: types, enums, required, ranges,
    lengths, patterns, item shapes and maxItems are enough, and every
    problem names the offending path so the repair loop can quote it.
    """
    problems: list[str] = []
    if not isinstance(schema, dict):
        return problems
    if "enum" in schema:
        # Effort levels are case-insensitive on the way in (clean_effort
        # lowercases), so "High" is a level, not a schema violation.
        if not (path.rsplit(".", 1)[-1] == "effort" and isinstance(instance, str)
                and (instance.lower() in EFFORT_LEVELS or instance in ("", "__agent__"))):
            if not any(instance == option and isinstance(instance, bool) == isinstance(option, bool)
                       for option in schema["enum"]):
                problems.append(f"{path}: must be one of {', '.join(repr(o) for o in schema['enum'])}")
                return problems
    if "type" in schema:
        kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_schema_type(instance, kind) for kind in kinds):
            problems.append(f"{path}: must be a {' or '.join(kinds)}")
            return problems
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            problems.append(f"{path}: must be at least {schema['minLength']} characters long")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            problems.append(f"{path}: must be at most {schema['maxLength']} characters long")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            problems.append(f"{path}: {instance!r} does not match {schema['pattern']}")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            problems.append(f"{path}: must be at least {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            problems.append(f"{path}: must be at most {schema['maximum']}")
    if isinstance(instance, dict):
        if _required_enforced(path):
            for field in schema.get("required") or []:
                if field not in instance:
                    problems.append(f"{path}: missing required field '{field}'")
        for name, subschema in (schema.get("properties") or {}).items():
            if name in instance:
                problems.extend(_schema_problems(instance[name], subschema, f"{path}.{name}"))
        additional = schema.get("additionalProperties")
        if isinstance(additional, dict):
            for name, value in instance.items():
                if name not in (schema.get("properties") or {}):
                    problems.extend(_schema_problems(value, additional, f"{path}.{name}"))
    if isinstance(instance, list):
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            problems.append(f"{path}: at most {schema['maxItems']} items")
        if "minItems" in schema and len(instance) < schema["minItems"]:
            problems.append(f"{path}: at least {schema['minItems']} items")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(instance):
                problems.extend(_schema_problems(item, schema["items"], f"{path}[{index}]"))
    return problems


def _keyed_schema_problems(draft: dict) -> list[str]:
    """Schema problems in node-key terms, without duplicating the checks the
    per-node pass below already owns (kind, foreach bounds)."""
    problems: list[str] = []
    for problem in _schema_problems(draft, FLOW_DRAFT_SCHEMA):
        path, _, detail = problem.partition(": ")
        bare = path[len("draft."):] if path.startswith("draft.") else path
        if re.match(r"^nodes\[\d+\]\.(kind|max_parallel|max_items|max_iterations|"
                    r"until|until_tries|rivals)$", bare):
            continue  # reported by the per-node / order.py pass, in its own wording
        match = re.match(r"^nodes\[(\d+)\]\.(.+)$", bare)
        if match:
            node = (draft.get("nodes") or [])[int(match.group(1))]
            key = str(node.get("key") or "").strip() if isinstance(node, dict) else ""
            field = re.split(r"[.\[]", match.group(2), maxsplit=1)[0]
            problems.append(f"node '{key}': {field} {detail}" if key else problem)
        else:
            problems.append(problem)
    # Definition keys are the draft's own references — a duplicate silently
    # overwrites the first definition on apply.
    defs = draft.get("definitions")
    if isinstance(defs, dict):
        for kind in ("agents", "commands", "maps"):
            seen: set[str] = set()
            for item in defs.get(kind) or []:
                if not isinstance(item, dict) or not str(item.get("key") or "").strip():
                    continue
                key = str(item["key"]).strip()
                if key in seen:
                    problems.append(f"definitions.{kind}: duplicate key '{key}'")
                seen.add(key)
    return problems


# ---- semantic checks on `nodes.<key>.output.<field>` references ----
# `validate_condition` only proves a `when` / edge condition parses. The
# semantic tier below resolves every `nodes.<key>.output.<path>` reference in
# a decision case (and in edge conditions) against the graph: the node must
# exist, and when the producer declares an `output_schema` with `properties`,
# the field path must be declared there and compared against a literal of a
# compatible type. A producer without a schema is left to the lint warning
# (it cannot be decided from the draft). The JS mirror in draft-validate.js
# emits the same messages, so the card and the server block identically.

def _output_chain(node: ast.AST) -> tuple[str, list[str]] | None:
    """`nodes.<key>.output.<field>...` as (key, fields), else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id != "nodes" or not parts:
        return None
    parts.reverse()
    if len(parts) < 2 or parts[1] != "output":
        return None
    return parts[0], parts[2:]


def _literal_kind(value: object) -> str | None:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if value is None:
        return "null"
    return None


def _condition_refs(expression: object) -> list[tuple[str, list[str], str | None]]:
    """(node key, field path, compared literal kind) for every output
    reference in a condition, de-duplicated. Unparseable conditions yield
    nothing — `validate_condition` already reports them."""
    refs: list[tuple[str, list[str], str | None]] = []
    try:
        tree = ast.parse(str(expression or "").strip(), mode="eval")
    except SyntaxError:
        return refs
    compared: set[int] = set()
    for part in ast.walk(tree):
        if not isinstance(part, ast.Compare):
            continue
        operands = [part.left, *part.comparators]
        for index, operand in enumerate(operands):
            chain = _output_chain(operand)
            if not chain:
                continue
            compared.add(id(operand))
            others = operands[:index] + operands[index + 1:]
            literal = next((_literal_kind(o.value) for o in others
                            if isinstance(o, ast.Constant)
                            and _literal_kind(o.value) is not None), None)
            if (chain[0], tuple(chain[1]), literal) not in {
                    (r[0], tuple(r[1]), r[2]) for r in refs}:
                refs.append((*chain, literal))
    for part in ast.walk(tree):
        if id(part) in compared:
            continue
        chain = _output_chain(part)
        # One entry per node+field path: a ref already seen in a comparison
        # keeps the literal it was compared against.
        if chain and (chain[0], tuple(chain[1])) not in {
                (r[0], tuple(r[1])) for r in refs}:
            refs.append((*chain, None))
    return refs


def _schema_field(schema: object, fields: list[str]) -> tuple[bool, str | None]:
    """(declared, leaf type) for a field path under an output_schema.

    Free-form shapes (an object without `properties`, a bare type) cannot be
    decided, so they report declared with no leaf type instead of guessing.
    """
    current = schema
    for segment in fields:
        if isinstance(current, dict) and isinstance(current.get("properties"), dict):
            if segment not in current["properties"]:
                return False, None
            current = current["properties"][segment]
        elif isinstance(current, dict) and current.get("type") == "array" \
                and isinstance(current.get("items"), dict):
            current = current["items"]
            if isinstance(current, dict) and isinstance(current.get("properties"), dict):
                if segment not in current["properties"]:
                    return False, None
                current = current["properties"][segment]
            else:
                return True, None
        else:
            return True, None
    leaf = current.get("type") if isinstance(current, dict) else None
    return True, leaf if isinstance(leaf, str) else None


_LITERAL_COMPATIBLE = {
    "integer": {"integer"}, "number": {"integer", "number"},
    "boolean": {"boolean"}, "string": {"string"},
    "array": {"array"}, "object": {"object"},
}


def _semantic_ref_problems(where: str, expression: object,
                           by_key: dict[str, dict]) -> list[str]:
    problems: list[str] = []
    for key, fields, literal in _condition_refs(expression):
        producer = by_key.get(key)
        if producer is None:
            problems.append(f"{where} references unknown node '{key}'")
            continue
        if not fields:
            continue
        schema = producer.get("output_schema")
        if not isinstance(schema, dict):
            continue  # no declared shape — the lint warning covers it
        declared, leaf_type = _schema_field(schema, fields)
        dotted = ".".join(fields)
        if not declared:
            problems.append(f"{where}: field '{dotted}' is not declared in the "
                            f"output_schema of node '{key}'")
        elif leaf_type and literal and literal not in _LITERAL_COMPATIBLE.get(leaf_type, set()):
            problems.append(f"{where}: field '{dotted}' of node '{key}' is declared "
                            f"as {leaf_type} but compared to a {literal}")
    return problems


def _decision_semantic_problems(draft: dict) -> list[str]:
    """Decision `when` fields and edge-condition references, semantically."""
    problems: list[str] = []
    by_key: dict[str, dict] = {}
    for node in draft.get("nodes") or []:
        if isinstance(node, dict) and str(node.get("key") or "").strip():
            by_key.setdefault(str(node["key"]).strip(), node)
    for node in draft.get("nodes") or []:
        if not isinstance(node, dict) or node.get("kind") != "decision":
            continue
        key = str(node.get("key") or "").strip()
        for index, case in enumerate(node.get("cases") or []):
            if not isinstance(case, dict):
                continue
            label = str(case.get("label") or f"case{index + 1}").strip()
            problems.extend(_semantic_ref_problems(
                f"decision node '{key}' case '{label}'", case.get("when"), by_key))
    for edge in draft.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        source, target = edge.get("from"), edge.get("to")
        if source not in by_key or target not in by_key:
            continue  # unknown endpoints are reported by the edge pass
        if by_key[source].get("kind") == "decision":
            continue  # decision edges name case labels, not expressions
        problems.extend(_semantic_ref_problems(
            f"edge {source} -> {target}", edge.get("condition"), by_key))
    return problems


def _group_problems(draft: dict) -> list[str]:
    """Groups that `_groups()` would silently drop or rewrite on save."""
    problems: list[str] = []
    groups = draft.get("groups")
    if not isinstance(groups, list):
        return problems
    keys = {str(n["key"]).strip() for n in draft.get("nodes") or []
            if isinstance(n, dict) and str(n.get("key") or "").strip()}
    seen_ids: set[str] = set()
    claimed: dict[str, str] = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        display = str(group.get("id") or "").strip() or str(group.get("name") or "").strip() or "?"
        gid = str(group.get("id") or "").strip()
        if gid:
            if gid in seen_ids:
                problems.append(f"duplicate group id '{gid}'")
            seen_ids.add(gid)
        members = group.get("nodes")
        if not isinstance(members, list) or not members:
            problems.append(f"group '{display}': has no nodes")
            continue
        local: set[str] = set()
        for member in members:
            if not isinstance(member, str) or member not in keys:
                problems.append(f"group '{display}': unknown node '{member}'")
            elif member in local:
                problems.append(f"group '{display}': duplicate node '{member}'")
            elif member in claimed:
                problems.append(f"node '{member}' is in more than one group "
                                f"('{claimed[member]}' and '{display}')")
            else:
                local.add(member)
                claimed[member] = display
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
    # The prompt's contract, enforced: types, enums (join, ports, effort),
    # ranges and the definitions item shapes — not just printed in the prompt.
    errors.extend(_keyed_schema_problems(draft))
    defs = draft.get("definitions") if isinstance(draft.get("definitions"), dict) else {}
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
    errors.extend(_decision_semantic_problems(draft))
    errors.extend(_group_problems(draft))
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
    # Inputs that prompts use but the draft never declares — warned even
    # when the draft declares no inputs at all (auto-fix declares them).
    declared = {str(i.get("name") if isinstance(i, dict) else i)
                for i in (graph.get("inputs") or [])}
    used: set[str] = set()
    for node in nodes:
        for field in ("prompt", "command"):
            used.update(re.findall(r"\{\{\s*inputs\.([\w]+)", str(node.get(field) or "")))
    for name in sorted(used - declared):
        warnings.append(f"input '{name}' is used in a prompt but not declared "
                        "in the draft's inputs")
    return warnings
