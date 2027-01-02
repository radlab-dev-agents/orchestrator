"""Draft-flow mode for chat sessions: the catalog + contract at queue time.

When the user toggles "Draft flow" in a session composer, the turn carries
`flow_builder` (and the chosen target `draft_scope`); `create_turn` appends
the section built here after `prepare_prompt` — like the capability sections,
the catalog text never goes through the flow template render. The agent then
answers with a prose plan and one ```flow-draft``` JSON block built only from
catalog ids; the chat UI renders that block as a card and saves it through the
usual `POST /api/flows` validation.

The catalog follows the **target** scope, never the session's. A global draft
sees global members only — even from a project session — so the flow stays
reusable in any project (it runs wherever the caller points it), with
everything project-specific arriving as run inputs (`{{ inputs.* }}`). A
project draft sees the project's members plus the globals, and may be
tailored to the repository the session works in. (A global *flow* may legally
hold one project's agents — the save validation only refuses a mix — but the
draft catalog is deliberately stricter: a reusable flow must not silently
belong to whichever project it was drafted in.)
"""
from __future__ import annotations

import json

import sqlalchemy as sa

from ..engines.base import EFFORT_LEVELS, PERMISSION_PRESETS
from ..engines.registry import engine_names
from ..flows.validate import (
    KNOWN_KINDS,
    conditional_cycle_problems,
    decision_problems,
    max_iterations_problems,
)
from ..models import Agent, CommandDef, EntityMark, EnvSet, EnvVar, Flow, Project, Runner, SharedMap
from ..runners.hub import hub

MAX_CATALOG_ITEMS = 80        # per kind; the section rides in every draft turn
_MAX_DESCRIPTION = 200
_MAX_COMMAND = 400
# Drafts over this many nodes go two-phase: a skeleton-only first turn
# (nodes, edges, inputs, groups), server validation, then a fill turn that
# adds prompts and definitions without touching the shape.
TWO_PHASE_THRESHOLD = 7
SKELETON_NODE_THRESHOLD = TWO_PHASE_THRESHOLD
DRAFT_PHASES = ("full", "skeleton", "fill")


def needs_two_phase(node_count: int) -> bool:
    """A draft with more than `TWO_PHASE_THRESHOLD` nodes is drafted in two phases."""
    return node_count > TWO_PHASE_THRESHOLD


# Compact JSON Schema for the ```flow-draft block — the field names are the
# contract; the prose rules below say what the values must mean.
FLOW_DRAFT_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["name", "scope", "nodes", "edges"],
    "properties": {
        "name": {"type": "string"},
        "description": {"type": "string"},
        "scope": {"enum": ["global", "project"]},
        "target_branch": {"type": "string"}, "max_cost_usd": {"type": "number", "minimum": 0},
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
                "max_parallel": {"type": "integer", "minimum": 1, "maximum": 10},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 1000},
                "cases": {"type": "array", "items": {
                    "type": "object", "required": ["label", "when"],
                    "properties": {"label": {"type": "string"}, "when": {"type": "string"}}}},
                "max_iterations": {"type": "integer"},
                "until": {"type": "string"}, "until_tries": {"type": "integer"},
                "effort": {"enum": list(EFFORT_LEVELS)},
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
            "agents": {"type": "array", "items": {
                "type": "object", "required": ["key", "name", "engine"],
                "properties": {
                    **{name: {"type": "string"} for name in (
                        "key", "name", "description", "engine", "model", "system_prompt",
                        "skill_prompt", "working_dir", "permission_preset", "runner_id")},
                    "effort": {"enum": list(EFFORT_LEVELS)},
                    "env_set_ids": {"type": "array", "items": {"type": "string"}},
                    "map_keys": {"type": "array", "items": {"type": "string"}},
                    "isolate_worktree": {"type": "boolean"},
                    "approval_bridge": {"type": "boolean"},
                    "max_turns": {"type": "integer", "minimum": 0},
                    "turn_timeout_s": {"type": "integer", "minimum": 30},
                    "max_budget_usd": {"type": "number"}}}},
            "commands": {"type": "array"},
            "maps": {"type": "array"}}},
    },
}

# The skeleton phase's schema: same block, no prompts, no output schemas,
# no definitions — structure only.
SKELETON_SCHEMA: dict = {
    **FLOW_DRAFT_SCHEMA,
    "properties": {
        **FLOW_DRAFT_SCHEMA["properties"],
        "nodes": {"type": "array", "items": {
            "type": "object", "required": ["key", "kind", "label"],
            "additionalProperties": False,
            "properties": {
                "key": {"type": "string"}, "kind": {"enum": sorted(KNOWN_KINDS)},
                "label": {"type": "string"},
                "agent_id": {"type": "string"}, "command_id": {"type": "string"},
                "flow_id": {"type": "string"}, "items": {"type": "string"},
                "max_parallel": {"type": "integer", "minimum": 1, "maximum": 10},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 1000},
                "cases": {"type": "array", "items": {
                    "type": "object", "required": ["label", "when"],
                    "properties": {"label": {"type": "string"}, "when": {"type": "string"}}}},
                "max_iterations": {"type": "integer"},
                "until": {"type": "string"}, "until_tries": {"type": "integer"},
                "position": {"type": "object",
                             "properties": {"x": {"type": "number"}, "y": {"type": "number"}}},
            }}},
    },
}
SKELETON_SCHEMA.pop("definitions", None)
SKELETON_SCHEMA["properties"].pop("definitions", None)

# Few-shot examples, taken from tests/fixtures/drafts/ (decision-gate,
# repair-loop, parallel-4, fan-out). Shape only: the ids (a-*, c-*, flow-*)
# are placeholders — the reply must use catalog ids or its own definitions.
_FEWSHOTS: list[tuple[str, dict]] = [
    ("decision-gate", {
        "name": "Scan and gate",
        "description": "A decision routes on the scan output, with a default edge.",
        "scope": "global",
        "inputs": [{"name": "target", "description": "What to scan"}],
        "nodes": [
            {"key": "scan", "kind": "agent", "label": "Scan target", "agent_id": "a-scan",
             "prompt": "Scan {{ inputs.target }} and count critical findings.",
             "output_schema": {"type": "object", "properties": {"critical": {"type": "integer"}}}},
            {"key": "gate", "kind": "decision", "label": "Route by findings",
             "cases": [
                 {"label": "clean", "when": "nodes.scan.output.critical == 0"},
                 {"label": "fix", "when": "nodes.scan.output.critical > 0"}]},
            {"key": "report", "kind": "agent", "label": "Write report", "agent_id": "a-report",
             "prompt": "Write a clean report for {{ inputs.target }}."},
            {"key": "repair", "kind": "agent", "label": "Repair findings", "agent_id": "a-fix",
             "prompt": "Repair the findings for {{ inputs.target }}."},
        ],
        "edges": [
            {"from": "scan", "to": "gate", "condition": "always"},
            {"from": "gate", "to": "report", "condition": "clean"},
            {"from": "gate", "to": "repair", "condition": "fix"},
            {"from": "gate", "to": "report", "condition": "default"},
        ],
    }),
    ("repair-loop", {
        "name": "Fix until tests pass",
        "description": "Repair loop: fix -> re-test -> decision -> back to fix, all bounded.",
        "scope": "global",
        "inputs": [{"name": "change", "description": "Change under test"}],
        "nodes": [
            {"key": "fix", "kind": "agent", "label": "Fix failures", "agent_id": "a-fix",
             "prompt": "Fix the failing tests for {{ inputs.change }}.", "max_iterations": 5},
            {"key": "retest", "kind": "script", "label": "Re-run tests", "command_id": "c-test",
             "command": "run-tests", "max_iterations": 5},
            {"key": "gate", "kind": "decision", "label": "Tests green?",
             "cases": [
                 {"label": "green", "when": "nodes.retest.output.failed == 0"},
                 {"label": "red", "when": "nodes.retest.output.failed > 0"}],
             "max_iterations": 5},
            {"key": "ship", "kind": "agent", "label": "Ship change", "agent_id": "a-ship",
             "prompt": "Ship {{ inputs.change }}."},
        ],
        "edges": [
            {"from": "fix", "to": "retest", "condition": "on_success"},
            {"from": "retest", "to": "gate", "condition": "always"},
            {"from": "gate", "to": "fix", "condition": "red"},
            {"from": "gate", "to": "ship", "condition": "green"},
            {"from": "gate", "to": "ship", "condition": "default"},
        ],
    }),
    ("parallel-4", {
        "name": "Parallel scanners",
        "description": "Four independent branches fan out from one step and merge into one.",
        "scope": "global",
        "inputs": [{"name": "repo", "description": "Repository to audit"}],
        "nodes": [
            {"key": "fetch_tree", "kind": "script", "label": "Fetch tree", "command_id": "c-fetch",
             "command": "fetch {{ inputs.repo }}"},
            {"key": "scan_secrets", "kind": "agent", "label": "Scan secrets", "agent_id": "a-sec",
             "prompt": "Scan {{ inputs.repo }} for secrets.",
             "output_schema": {"type": "object", "properties": {"findings": {"type": "array"}}}},
            {"key": "scan_deps", "kind": "agent", "label": "Scan dependencies", "agent_id": "a-dep",
             "prompt": "Scan {{ inputs.repo }} dependencies.",
             "output_schema": {"type": "object", "properties": {"findings": {"type": "array"}}}},
            {"key": "scan_config", "kind": "agent", "label": "Scan config", "agent_id": "a-cfg",
             "prompt": "Scan {{ inputs.repo }} config.",
             "output_schema": {"type": "object", "properties": {"findings": {"type": "array"}}}},
            {"key": "scan_tests", "kind": "agent", "label": "Scan tests", "agent_id": "a-tst",
             "prompt": "Scan {{ inputs.repo }} tests.",
             "output_schema": {"type": "object", "properties": {"findings": {"type": "array"}}}},
            {"key": "merge_findings", "kind": "agent", "label": "Merge findings", "agent_id": "a-merge",
             "prompt": "Merge findings from {{ nodes.scan_secrets.output.findings }}, "
                       "{{ nodes.scan_deps.output.findings }}, "
                       "{{ nodes.scan_config.output.findings }} and "
                       "{{ nodes.scan_tests.output.findings }}."},
        ],
        "edges": [
            {"from": "fetch_tree", "to": "scan_secrets", "condition": "always"},
            {"from": "fetch_tree", "to": "scan_deps", "condition": "always"},
            {"from": "fetch_tree", "to": "scan_config", "condition": "always"},
            {"from": "fetch_tree", "to": "scan_tests", "condition": "always"},
            {"from": "scan_secrets", "to": "merge_findings", "condition": "always"},
            {"from": "scan_deps", "to": "merge_findings", "condition": "always"},
            {"from": "scan_config", "to": "merge_findings", "condition": "always"},
            {"from": "scan_tests", "to": "merge_findings", "condition": "always"},
        ],
    }),
    ("fan-out", {
        "name": "Per-file coverage",
        "description": "Fan-out: the same per-file flow once per item, then summarise.",
        "scope": "global",
        "inputs": [{"name": "items", "description": "Files to process"}],
        "nodes": [
            {"key": "collect", "kind": "script", "label": "Collect items", "command_id": "c-list",
             "command": "list-files"},
            {"key": "each", "kind": "foreach", "label": "Process each", "flow_id": "flow-per-item",
             "items": "{{ inputs.items }}", "max_parallel": 3},
            {"key": "summarise", "kind": "agent", "label": "Summarise results", "agent_id": "a-sum",
             "prompt": "Summarise the per-item results."},
        ],
        "edges": [
            {"from": "collect", "to": "each", "condition": "always"},
            {"from": "each", "to": "summarise", "condition": "always"},
        ],
    }),
]

_SKELETON_NODE_FIELDS = (
    "key", "kind", "label", "agent_id", "command_id", "flow_id", "items",
    "max_parallel", "max_items", "cases", "max_iterations", "until",
    "until_tries", "position",
)


# An input is asked for when the flow starts. A step that needs something this very
# conversation worked out would then run without it, as nobody knows to paste it there.
_INPUTS_RULE = (
    "- An input is ONLY for what the user gives anew at every run (a ticket, an address, "
    "a file), and its description says what to type. What is already known here — the "
    "findings, the plan, the decisions of this conversation, the branch — is never an "
    "input: the steps cannot see this conversation, so write it out in the prompts of "
    "the steps that need it. No such thing to ask for = no inputs."
)


# What the user says about how a step works has a field of its own; said only in a prompt
# it changes nothing.
_SETTINGS_RULES = (
    "- Every setting the user names goes into its FIELD, never only into a prompt or the "
    "assumptions: effort, model, permission_preset, max_turns (0 = no limit), max_budget_usd, "
    "turn_timeout_s and runner_id on an agent definition; effort, join (\"any\" = go on after "
    "the first branch), isolate (true = its own copy, false = the run's) and timeout_s on a "
    "node; rivals (up to 3 more catalog agent ids that do the same task, the best answer is "
    "kept) on an agent node; target_branch and max_cost_usd (the budget of one run) at the top "
    "level of the draft. Leave out what the user did not name.",
    "- Env sets named after the engine or the agent (\"Claude envs\" for engine claude) are "
    "attached to a new agent by themselves. Put other existing sets in env_set_ids when the "
    "user names them or the work needs them; never describe an existing set again in env_sets.",
)


def _effort_rule(cat: dict) -> list[str]:
    level = cat.get("effort") or ""
    return [f"- The user picked effort \"{level}\" for the whole flow; it is set without "
            "you. Write effort only where the user asks for another level."] if level else [
            "- Effort levels: " + ", ".join(EFFORT_LEVELS) + ". For a catalog agent put it on "
            "the node: the agent itself is not changed."]


def _target_attrs(scope: str, project_id: str | None, effort: str = "") -> str:
    """What the draft is for, as the card in the chat reads it back from the prompt."""
    return (f' target="{scope}"'
            + (f' project-id="{project_id}"' if scope == "project" and project_id else "")
            + (f' effort="{effort}"' if effort else ""))


def _skeleton_of(draft: dict) -> dict:
    """The skeleton phase's view of a draft: shape only, no prompts/definitions."""
    return {
        "name": draft.get("name"), "description": draft.get("description"),
        "scope": draft.get("scope"), "inputs": draft.get("inputs") or [],
        "nodes": [{k: n[k] for k in _SKELETON_NODE_FIELDS if k in n}
                  for n in draft.get("nodes") or []],
        "edges": draft.get("edges") or [],
        **({"groups": draft["groups"]} if draft.get("groups") else {}),
    }


def _short(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _in_scope(column, scope: str, project_id: str | None):
    if scope == "global":
        return column.is_(None)
    return sa.or_(column.is_(None), column == project_id)


def shown(model, entity_type: str):
    """Not archived — what was put away is not offered to a draft."""
    return ~sa.exists().where(EntityMark.entity_type == entity_type, EntityMark.entity_id == model.id,
                              EntityMark.archived_at.is_not(None))


async def catalog(db, *, scope: str, project_id: str | None = None) -> dict:
    """The members a draft of this target scope may use, by kind.

    `global` = the global library only; `project` = that project's members
    plus the globals. Archived ones never appear.
    """
    scope = "project" if scope == "project" else "global"
    if scope == "project" and not project_id:
        raise ValueError("a project draft needs a project — use the session's "
                         "project or the global library")
    # One extra row per kind tells whether the cap cut the listing short, so
    # the prompt can say the catalog is incomplete instead of letting the
    # model invent a definition for a member that already exists.
    truncated: dict[str, bool] = {}

    def _capped(rows, kind: str):
        truncated[kind] = len(rows) > MAX_CATALOG_ITEMS
        return rows[:MAX_CATALOG_ITEMS]

    agents = _capped((await db.execute(
        sa.select(Agent)
        .where(Agent.is_archived.is_(False), _in_scope(Agent.project_id, scope, project_id))
        .order_by(Agent.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "agents")
    commands = _capped((await db.execute(
        sa.select(CommandDef)
        .where(_in_scope(CommandDef.project_id, scope, project_id), shown(CommandDef, "command"))
        .order_by(CommandDef.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "commands")
    flows = _capped((await db.execute(
        sa.select(Flow)
        .where(_in_scope(Flow.project_id, scope, project_id), shown(Flow, "flow"))
        .order_by(Flow.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "flows")
    # Revoked machines are not catalog material: their secret is destroyed
    # and they cannot connect until they get a new one (the Machines tab shelves them apart,
    # and the agent/command forms never offer them). Offline machines stay
    # listed — a draft may legitimately target a machine that comes back —
    # but with their status attached so the model prefers online ones.
    runners = _capped((await db.execute(
        sa.select(Runner).where(Runner.revoked_at.is_(None), shown(Runner, "machine"))
        .order_by(Runner.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "runners")
    live_runners = hub.snapshot()
    env_sets = _capped((await db.execute(
        sa.select(EnvSet).where(shown(EnvSet, "env")).order_by(EnvSet.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "env_sets")
    env_keys: dict[str, list[str]] = {}
    if env_sets:
        for var in (await db.execute(
                sa.select(EnvVar)
                .where(EnvVar.env_set_id.in_([s.id for s in env_sets]))
                .order_by(EnvVar.key))).scalars().all():
            env_keys.setdefault(var.env_set_id, []).append(var.key)
    maps = _capped((await db.execute(
        sa.select(SharedMap)
        .where(_in_scope(SharedMap.project_id, scope, project_id))
        .order_by(SharedMap.key)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "maps")
    return {
        "scope": scope,
        "project_id": project_id if scope == "project" else None,
        "truncated": truncated,
        "maps": [{"id": m.id, "key": m.key, "path": m.path,
                  "entries": m.entries or {}, "project_id": m.project_id}
                 for m in maps],
        "agents": [{
            "id": a.id, "name": a.name, "description": _short(a.description, _MAX_DESCRIPTION),
            "engine": a.engine, "model": a.model or "", "effort": a.effort or "",
            "capabilities": sorted((a.capabilities or {}).keys()),
            "runner_id": a.runner_id,
            "project_id": a.project_id,
        } for a in agents],
        "commands": [{
            "id": c.id, "name": c.name, "description": _short(c.description, _MAX_DESCRIPTION),
            "command": _short(c.command, _MAX_COMMAND), "project_id": c.project_id,
            "timeout_s": c.timeout_s, "runner_id": c.runner_id,
        } for c in commands],
        "flows": [{"id": f.id, "name": f.name, "project_id": f.project_id,
                   "description": _short(f.description, _MAX_DESCRIPTION)}
                  for f in flows],
        "engines": sorted(engine_names()),
        "runners": [{
            "id": r.id, "name": r.name,
            "status": "online" if r.id in live_runners else "offline",
            "online": r.id in live_runners,
            "engines": ((live_runners.get(r.id) or {}).get("capabilities")
                        or r.capabilities or {}).get("engines") or [],
            "platform": ((live_runners.get(r.id) or {}).get("capabilities")
                         or r.capabilities or {}).get("platform", ""),
        } for r in runners if r.status != "revoked"],
        "env_sets": [{"id": s.id, "name": s.name, "vars": env_keys.get(s.id, [])}
                     for s in env_sets],
        "permission_presets": sorted(PERMISSION_PRESETS),
    }


def _agent_line(agent: dict) -> str:
    engine = agent["engine"] + (f"/{agent['model']}" if agent["model"] else "")
    line = f"- `{agent['id']}` — {agent['name']} ({engine})"
    if agent["description"]:
        line += f" — {agent['description']}"
    if agent["capabilities"]:
        line += f" [capabilities: {', '.join(agent['capabilities'])}]"
    return line


def _command_line(command: dict) -> str:
    line = f"- `{command['id']}` — {command['name']}"
    if command["description"]:
        line += f" — {command['description']}"
    if command["command"]:
        line += f" — runs: `{command['command']}`"
    return line


def _full_catalog_section(cat: dict) -> str:
    """The prompt section for a one-phase draft turn: rules first, then the catalog."""
    scope = cat["scope"]
    if scope == "global":
        scope_policy = (
            "This draft becomes a GLOBAL flow, reusable in any project. Do not base it "
            "on the current repository or working directory, even if this session has "
            "one: no project-specific paths, file names, hosts or stacks may be "
            "hardcoded in node prompts. Everything project-specific must arrive as a "
            "run input (`{{ inputs.<name> }}`)"
        )
    else:
        scope_policy = (
            "This draft becomes a flow of this project. You may inspect the working "
            "directory/repository to tailor the steps (real files, test scripts), but "
            "every agent and command you use must come from the catalog below"
        )
    truncated_kinds = [kind for kind, cut in (cat.get("truncated") or {}).items() if cut]
    lines = [
        f'<flow-draft{_target_attrs(scope, cat["project_id"], cat.get("effort") or "")}>',
        "Draft-flow mode is on: this turn's ONLY deliverable is a finished flow "
        "draft drawn in your reply, built from the catalog below. A reply without "
        "the complete block is a failed turn: do not ask clarifying questions, do "
        "not promise the draft later, and do not write it to a file instead.",
        scope_policy + ".",
        *([
            f"NOTE: the catalog below is TRUNCATED at {MAX_CATALOG_ITEMS} entries "
            f"per kind ({', '.join(truncated_kinds)} may have more members than "
            "listed). Propose a definition under \"definitions\" only for a real "
            "gap — a member beyond the cut may already exist, and the save will "
            "reuse it by name instead of creating a duplicate."
        ] if truncated_kinds else []),
        "",
        "Reply shape: ONE short plan line — \"Plan: <shape> — step1 -> step2 -> "
        "step3\" with the steps numbered and the shape named (see the shape tree "
        "below) — then exactly one fenced block tagged `flow-draft` holding the "
        "complete JSON draft (every time — never a diff against an earlier "
        "draft), then at most 2-3 sentences of assumptions, justifying the "
        "chosen shape. Example shape (copy the structure, fill your content):",
        "",
        "```flow-draft",
        '{"name": "...", "description": "...", "scope": "' + scope + '",',
        ' "inputs": [{"name": "target", "description": "What to scan"}],',
        ' "nodes": [{"key": "scan_ports", "kind": "agent", "label": "Scan ports", '
        '"agent_key": "scanner", "prompt": "Scan {{ inputs.target }}", '
        '"output_schema": {"type": "object", "properties": {"findings": '
        '{"type": "array"}}}}, '
        '{"key": "probe_target", "kind": "script", "label": "Probe target", '
        '"command": "curl -I {{ inputs.target }}"}],',
        ' "edges": [{"from": "scan_ports", "to": "probe_target", '
        '"condition": "on_success"}],',
        ' "definitions": {"agents": [{"key": "scanner", "name": "Scanner", '
        '"engine": "claude", "map_keys": ["files"]}], "commands": [],',
        '  "maps": [{"key": "files", "path": "maps/files.md", '
        '"entries": {"STATUS": "status.md"}}]}}',
        "```",
        "",
        "JSON Schema for the block (compact — these field names are the contract):",
        json.dumps(FLOW_DRAFT_SCHEMA, separators=(",", ":")),
        "",
        "Few-shot examples — shape only (ids are placeholders, never copy them):",
        *[
            line
            for name, example in _FEWSHOTS
            for line in (f"Example: {name}", "```flow-draft",
                         json.dumps(example, separators=(",", ":")), "```", "")
        ],
        "Pick the shape first — the plan line names it, the JSON follows it:",
        "- chain: steps depend on each other one after another; every step "
        "edges to the next.",
        "- branching: independent subtasks run in parallel — NO edge between "
        "them; a later step that needs several branches waits on all of them.",
        "- decision: an earlier node's output picks the route — a \"decision\" "
        "node with exhaustive cases + a \"default\" edge (below).",
        "- fix until it passes: ONE agent node with \"until\": \"<shell command, "
        "e.g. the tests>\" and optional \"until_tries\" (1-20, default 5) — the "
        "agent gets the output back and tries again while the command fails. Prefer "
        "it over a drawn loop when one agent both works and repairs.",
        "- repair loop: a conditional way back through a decision "
        "(fix -> re-test -> decision -> back to fix); every node in the loop "
        "carries \"max_iterations\".",
        "- fan-out: the same sub-flow once per list item — a \"foreach\" node.",
        "- note: context for a human only, never a runnable step.",
        "Do not default to a chain when the work is independent or routed by "
        "data — name the real shape and draw it.",
        "",
        "Rules for the JSON:",
        "- Use ONLY ids copied from the catalog below, or keys from your own "
        "\"definitions\" block; never invent an id. Propose a definition only for a "
        "real gap (a missing agent, command or shared map) — say so in the assumptions "
        "after the block.",
        '- Node kinds: "agent" (agent_id + a concrete prompt template), "script" '
        "(command_id, or an explicit command), \"approval\" (message), \"subflow\" "
        "(flow_id), \"decision\" (cases [{label, when}] — routes by an earlier node's "
        "output), \"foreach\" (flow_id + items expression + optional max_parallel "
        "1-10 and max_items, 100 when absent — runs the sub-flow once per item), \"pull_request\" (pushes the "
        "branch of the run and opens a pull request; message = its title, empty = "
        "from the task; put an approval before it), \"note\" (note text; annotation "
        "only, never executed, no edges needed). One node = one responsibility; "
        "prompts name the exact work. A bad split merges two jobs into one step; "
        "a good split gives each step one verifiable outcome.",
        "- Labels: 2-5 words, verb + object (\"Scan ports\", \"Fix failures\"); "
        "the key is snake_case verb_object (\"scan_ports\"); the label is not "
        "the key. Keep labels inside the 210px card — no truncation in the "
        "preview.",
        "- Agent prompt structure, every time: goal -> inputs it may use "
        "(`{{ inputs.* }}`, `{{ nodes.<key>.output.* }}`) -> a verifiable "
        "done-criterion -> output format. Declare the draft's run data up "
        "front in top-level \"inputs\" ([{name, description}]) — every "
        "`{{ inputs.* }}` used in a prompt must be declared there.",
        _INPUTS_RULE,
        "- Templates: run data as `{{ inputs.<name> }}`; an earlier node's result "
        "as `{{ nodes.<key>.output.<field> }}`. `output_schema` is REQUIRED on "
        "an agent node whenever a later node consumes its result — the consumer "
        "names fields the schema must declare.",
        '- Edges are {"from": key, "to": key, "condition": ...} with condition one of '
        '"always", "on_success", "on_failure" — set it explicitly on every edge.',
        "- After an agent step that changes files the edge is \"on_success\": when that "
        "step fails its work is not handed on, and \"always\" would let the next step "
        "check, commit or publish without it. \"always\" is for steps whose failure "
        "does not matter to the next one.",
        "- Branching: a \"decision\" node routes by output — {\"key\": \"gate\", \"kind\": "
        "\"decision\", \"cases\": [{\"label\": \"clean\", \"when\": \"nodes.scan.output.critical "
        "== 0\"}, {\"label\": \"fix\", \"when\": \"nodes.scan.output.critical > 0\"}]}. Its "
        "outgoing edges carry \"condition\": \"clean\" / \"fix\" (or \"default\" when no "
        "case matches) and every decision needs a \"default\" edge. `when` may only "
        "test fields declared in the predecessor's output_schema. Plain edges may "
        "also carry a custom condition expression over nodes.<key>.output / inputs "
        "instead of always/on_success/on_failure.",
        "- \"approval\" gates destructive, external or costly steps before they "
        "run; \"decision\" only routes on data. Never use an approval where a "
        "decision belongs, or a decision to ask a human.",
        "- The graph is a DAG by default: number steps in your plan line (1..N); "
        "edges go from lower to higher numbers. A cycle is allowed ONLY through a "
        "conditional edge or a decision branch, and every node in the cycle needs "
        "\"max_iterations\" (default 10) so the loop is guaranteed to stop.",
        "- Group related steps with top-level \"groups\" ([{id, name, nodes: "
        "[keys]}]) when the flow has several themes — the card and the editor "
        "draw them as frames.",
        "More shapes, same rules (structure only):",
        '- decision: scan -> gate(decision: clean/fix) -> clean: report; fix: '
        "repair -> gate (the repair loop, max_iterations on scan/gate/repair).",
        '- parallel branches: fetch -> [lint, test] (no edge lint<->test) -> merge '
        "waits on both.",
        '- fan-out: collect -> each(foreach, flow_id of the per-item flow, '
        '"items": "{{ inputs.items }}") -> summarise.',
        f"Drafts with more than {TWO_PHASE_THRESHOLD} nodes are drafted in two "
        "phases instead: a skeleton-only first turn (nodes, edges, inputs, "
        "groups — no prompts, no definitions), server validation, then a fill "
        "turn that adds the prompts and definitions to the validated skeleton.",
        "Self-check before sending: every edge endpoint is an existing node key; "
        "every cycle passes a conditional/decision edge and its nodes have "
        "max_iterations; every agent step has agent_id from the catalog or "
        "agent_key from definitions and a non-empty prompt; every script step has "
        "command_id/command_key or an inline command; every decision has cases "
        "and a \"default\" edge; every consumed result has an output_schema on "
        "its producer; every `{{ inputs.* }}` is declared in \"inputs\" and is "
        "something only the user can give at the start; labels "
        "are 2-5 words.",
        f'- "scope" must be exactly "{scope}". Node positions are optional.',
        "",
        "Available agents (use these ids):",
        *([_agent_line(a) for a in cat["agents"]] or ["- (none defined yet)"]),
        "",
        "Available commands (use these ids):",
        *([_command_line(c) for c in cat["commands"]] or ["- (none defined yet)"]),
        "",
        "Existing flows you may call as sub-flows:",
        *([f"- `{f['id']}` — {f['name']}" for f in cat["flows"]] or ["- (none)"]),
        "",
        "Shared maps in the catalog — reference one by listing its key in map_keys "
        "(on the agent definition or the node); do NOT redefine it in definitions.maps:",
        *([f"- `{m['key']}` ({m['path']}): "
           + ", ".join(f"{k} -> {v}" for k, v in sorted((m.get("entries") or {}).items()))
           for m in cat.get("maps") or []] or ["- (none)"]),
        "",
        "Creation options — if the flow needs an agent/command/map that is not in the "
        "catalog, propose it under \"definitions\" instead of substituting a worse fit:",
        f"- Engines for new agents: {', '.join(cat.get('engines') or [])} "
        "(custom requires engine_opts.command)",
        "- Machines for runner_id (revoked machines are never listed — "
        "never invent one; prefer an online machine, use an offline one "
        "only when the user named it, else null = the local machine): "
        + ("; ".join(f"`{r['id']}` — {r['name']} ({r.get('status') or 'offline'})"
                     for r in cat.get("runners") or [])
           or "(none — the local machine)"),
        "- Existing env sets for env_set_ids (values are never shown): "
        + ("; ".join(f"`{s['id']}` — {s['name']} (vars: {', '.join(s['vars']) or 'none'})"
                     for s in cat.get("env_sets") or []) or "(none)"),
        f"- Permission presets: {', '.join(cat.get('permission_presets') or [])} "
        "(autonomous only when the server allows it, else it becomes safe-edit)",
        '- definitions.agents: full agent fields — name, description, engine, model, '
        "effort, system_prompt, skill_prompt, working_dir, permission_preset, "
        "isolate_worktree, max_turns, max_budget_usd, turn_timeout_s, concurrency_limit, "
        "engine_opts, capabilities ({input_vars: true} | {ingest: {folder}} | "
        "{review: {base}} | {output: {schema}}), files [{path, content}] (text maps/"
        "notes the agent receives), env_sets [{name, vars: [{key, value}]}] (new sets), "
        "env_set_ids (existing), runner_id, approval_bridge. The server forces the "
        "draft target scope on every created member.",
        "- definitions.commands: {key, name, description, command, timeout_s, runner_id}",
        "- Shared maps: definitions.maps [{key, path, content, entries {NAME: path}}] — "
        "one map file shared by every agent/node listing its key in map_keys, so file "
        "names and other shared artefacts stay identical across agents. When a step "
        "prompt names files or artefacts that several steps must agree on (status "
        "files, reports, conventions), put them in ONE map (key = logical name, "
        "value = the real path/name) and refer to that key in the step prompts — "
        "never copy literal file names into several prompts, never invent variant "
        "names per step, and never restate the mapping by hand. The server appends "
        "the rendered map to the prompt of every step/agent that lists the key. "
        "definitions.maps is for NEW maps only; a key already in the catalog above "
        "resolves to the stored map.",
        "- If no catalog agent should carry a map, propose a dedicated agent in "
        "definitions.agents whose map_keys hold it (a mapping keeper), instead of "
        "attaching the map to an unrelated agent.",
        *_SETTINGS_RULES,
        *_effort_rule(cat),
        "- Nodes reference creations by agent_key / command_key and catalog members by "
        "agent_id / command_id. Keys are unique within the draft.",
        "",
        "Reminder: the block IS the deliverable. One short \"Plan:\" line, then the "
        "complete ```flow-draft block printed in your reply text (never in a file — "
        "the chat builds the flow from your reply), then at most 2-3 sentences of "
        "assumptions. No clarifying questions, no \"I will draft it next\" promises: "
        "if part of the goal is unclear, choose the reasonable option, note it in "
        "the assumptions, and print the complete block now. A reply without the "
        "block is a failed turn.",
        "</flow-draft>",
    ]
    return "\n".join(lines)


def repair_section(problems: list[str], *, round_no: int = 1, max_rounds: int = 3,
                   scope: str = "", project_id: str | None = None, effort: str = "") -> str:
    """The repair-loop prompt: structured problems back to the model.

    Sent as a follow-up draft turn after a draft fails validation. The model
    must return the complete corrected draft (never a diff), keeping every
    part that was already right.
    """
    listed = "\n".join(f"- {p}" for p in problems) or "- (no details)"
    return (
        f"<flow-draft-repair{_target_attrs(scope, project_id, effort) if scope else ''}>\n"
        f"This is repair round {round_no} of {max_rounds} for the flow draft "
        "above. The draft failed validation with these blocking problems:\n"
        f"{listed}\n"
        "Return the COMPLETE corrected draft in exactly the same shape as "
        "before (one \"Plan:\" line naming the shape, then one ```flow-draft "
        "JSON block, then at most 2-3 sentences of assumptions) — never a "
        "diff, never a partial block. Fix every problem listed; keep every "
        "step, prompt and definition that was already valid.\n"
        "</flow-draft-repair>"
    )


def _skeleton_section(cat: dict) -> str:
    """Phase 1 of a two-phase draft: the shape only.

    Nodes, edges, inputs and groups — no prompts, no output schemas, no
    definitions. The server validates the skeleton before the fill turn.
    """
    scope = cat["scope"]
    lines = [
        f'<flow-draft phase="skeleton"{_target_attrs(scope, cat["project_id"], cat.get("effort") or "")}>',
        "SKELETON PHASE (phase 1 of 2, for drafts with more than "
        f"{TWO_PHASE_THRESHOLD} nodes): this turn's ONLY deliverable is the "
        "shape of the flow — one \"Plan:\" line, then exactly one ```flow-draft "
        "JSON block with name, description, scope, inputs, nodes, edges and "
        "groups, then at most 2-3 sentences of assumptions.",
        "Skeleton nodes carry ONLY: key, kind, label, and the routing fields "
        "(agent_id / command_id / flow_id for catalog members, items and "
        "max_parallel for foreach, cases for decision, max_iterations, until). "
        "Do NOT write prompts, output_schema, message or note text, and do NOT "
        "include a \"definitions\" block — the fill turn adds all of that to "
        "this validated skeleton.",
        "",
        "JSON Schema for the skeleton block:",
        json.dumps(SKELETON_SCHEMA, separators=(",", ":")),
        "",
        "Skeleton examples — shape only (ids are placeholders):",
        *[
            line
            for name, example in _FEWSHOTS
            for line in (f"Example: {name}", "```flow-draft",
                         json.dumps(_skeleton_of(example), separators=(",", ":")), "```", "")
        ],
        "Rules for the skeleton:",
        "- Labels: 2-5 words, verb + object; keys are snake_case verb_object.",
        "- Edges are {\"from\": key, \"to\": key, \"condition\": ...} with "
        "condition one of \"always\", \"on_success\", \"on_failure\" — set it "
        "explicitly on every edge. After an agent step that changes files it is "
        "\"on_success\". A decision's outgoing edges carry a case "
        "label or \"default\", and every decision needs a \"default\" edge.",
        "- The graph is a DAG by default; a cycle is allowed ONLY through a "
        "conditional edge or a decision branch, and every node in the cycle "
        "carries \"max_iterations\".",
        _INPUTS_RULE,
        "- Group related steps with top-level \"groups\" "
        "([{id, name, nodes: [keys]}]) when the flow has several themes.",
        f'- "scope" must be exactly "{scope}". Node positions are optional.',
        "Self-check before sending: every edge endpoint is an existing node "
        "key; every decision has cases and a \"default\" edge; every cycle "
        "passes a conditional/decision edge with max_iterations on its nodes; "
        "no node carries a prompt or output_schema; there is no definitions block.",
        "",
        "Available agents (use these ids):",
        *([_agent_line(a) for a in cat["agents"]] or ["- (none defined yet)"]),
        "",
        "Available commands (use these ids):",
        *([_command_line(c) for c in cat["commands"]] or ["- (none defined yet)"]),
        "",
        "Existing flows you may call as sub-flows:",
        *([f"- `{f['id']}` — {f['name']}" for f in cat["flows"]] or ["- (none)"]),
        "",
        "Reminder: the block IS the deliverable. One short \"Plan:\" line, then "
        "the complete ```flow-draft skeleton block printed in your reply text "
        "(never in a file). No clarifying questions: if part of the goal is "
        "unclear, choose the reasonable option and note it in the assumptions.",
        "</flow-draft>",
    ]
    return "\n".join(lines)


def _fill_section(cat: dict, skeleton: dict | None = None) -> str:
    """Phase 2 of a two-phase draft: fill the validated skeleton.

    The skeleton's keys, kinds, edges, inputs and groups are fixed; this
    turn adds prompts, output schemas, messages and definitions.
    """
    scope = cat["scope"]
    lines = [
        f'<flow-draft phase="fill"{_target_attrs(scope, cat["project_id"], cat.get("effort") or "")}>',
        "FILL PHASE (phase 2 of 2): the skeleton below was server-validated. "
        "Return the COMPLETE draft in the usual shape (one \"Plan:\" line, "
        "then one ```flow-draft JSON block, then at most 2-3 sentences of "
        "assumptions) — keeping every node key, kind, edge, input and group "
        "EXACTLY as in the skeleton. Add only what the skeleton lacks: "
        "prompts and output_schema on agent nodes, command/message/note "
        "text, and a \"definitions\" block for members missing from the "
        "catalog. Never rename a key, drop a node, or move an edge.",
    ]
    if skeleton:
        lines += ["", "Validated skeleton:", "```flow-draft",
                  json.dumps(skeleton, separators=(",", ":")), "```",
                  "", "Now fill it in, using the full contract below:"]
    else:
        lines += ["", "The skeleton is in the previous turn of this conversation. "
                  "Fill it in, using the full contract below:"]
    lines.append(_full_catalog_section(cat))
    return "\n".join(lines)


def catalog_section(cat: dict, phase: str = "full",
                    skeleton: dict | None = None) -> str:
    """The prompt section for one draft turn, by phase.

    `full` is the one-phase contract; `skeleton` is phase 1 (shape only);
    `fill` is phase 2, filling a server-validated `skeleton`.
    """
    if phase == "skeleton":
        return _skeleton_section(cat)
    if phase == "fill":
        return _fill_section(cat, skeleton=skeleton)
    return _full_catalog_section(cat)


def validate_skeleton(draft) -> list[str]:
    """Blocking problems in a skeleton draft (no prompts, no definitions).

    The server runs this between the two phases: structure only — node
    keys/kinds, edge endpoints, decision cases, bounded cycles, groups and
    inputs. Content problems (prompts, definitions) are the fill turn's job.
    """
    if not isinstance(draft, dict):
        return ["skeleton is not an object"]
    problems: list[str] = []
    if "definitions" in draft:
        problems.append("skeleton must not carry a definitions block — "
                        "that is the fill turn's job")
    nodes = draft.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return problems + ["skeleton has no nodes"]
    keys: set[str] = set()
    for index, node in enumerate(nodes):
        if not isinstance(node, dict) or not str(node.get("key") or "").strip():
            problems.append(f"node #{index + 1} has no key")
            continue
        key = str(node["key"]).strip()
        if key in keys:
            problems.append(f"duplicate node key '{key}'")
        keys.add(key)
        kind = node.get("kind") or "agent"
        if kind not in KNOWN_KINDS:
            problems.append(f"node '{key}': unknown kind '{kind}'")
        if "prompt" in node or "output_schema" in node:
            problems.append(f"node '{key}': skeleton nodes carry no prompt or "
                            "output_schema — that is the fill turn's job")
        if kind == "decision":
            if not isinstance(node.get("cases"), list) or not node["cases"]:
                problems.append(f"decision node '{key}': no cases")
        elif kind in ("subflow", "foreach") and not node.get("flow_id"):
            problems.append(f"node '{key}': no sub-flow selected")
    for edge in draft.get("edges") or []:
        if not isinstance(edge, dict):
            problems.append(f"edge {edge!r} is not an object")
            continue
        src, dst = edge.get("from"), edge.get("to")
        if src not in keys or dst not in keys:
            problems.append(f"edge {src} -> {dst}: unknown node")
        elif src == dst:
            problems.append(f"edge {src} -> {dst}: self-loop")
    inputs = draft.get("inputs") or []
    if not isinstance(inputs, list) or any(
            not isinstance(i, dict) or not str(i.get("name") or "").strip()
            for i in inputs):
        problems.append("inputs must be a list of {name, description} objects")
    for group in draft.get("groups") or []:
        if not isinstance(group, dict):
            problems.append(f"group {group!r} is not an object")
            continue
        for member in group.get("nodes") or []:
            if member not in keys:
                problems.append(f"group '{group.get('id', '?')}': unknown node '{member}'")
    normalised = {"nodes": [{**n, "kind": n.get("kind") or "agent"}
                            for n in nodes if isinstance(n, dict)
                            and str(n.get("key") or "").strip()],
                  "edges": [e for e in (draft.get("edges") or [])
                            if isinstance(e, dict)]}
    problems.extend(conditional_cycle_problems(normalised))
    problems.extend(decision_problems(normalised))
    problems.extend(max_iterations_problems(normalised))
    return problems


async def section_for_session(db, session, scope: str,
                              project_id: str | None = None,
                              phase: str = "full",
                              skeleton: dict | None = None, effort: str = "") -> str:
    """The section for one queued turn.

    The target project is the caller's choice (`project_id`, from the composer
    dropdown — any project, also from a global chat) or, when omitted, the
    session's own project. `phase` picks the draft contract: "full"
    (one-phase), "skeleton" (phase 1) or "fill" (phase 2, with the
    server-validated `skeleton`).
    """
    if phase not in DRAFT_PHASES:
        raise ValueError(f"unknown draft phase: {phase!r}")
    scope = "project" if scope == "project" else "global"
    target_pid = None
    if scope == "project":
        target_pid = project_id or session.project_id
        if not target_pid:
            raise ValueError("a project draft needs a target project — pick one "
                             "in the Draft flow dropdown")
        if await db.get(Project, target_pid) is None:
            raise ValueError("the draft target project does not exist")
    cat = await catalog(db, scope=scope, project_id=target_pid) | {"effort": effort}
    return catalog_section(cat, phase=phase, skeleton=skeleton)
