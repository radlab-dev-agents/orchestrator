"""Before a run starts: the [[KEY]] values its steps need, and the ones missing.

A step of an agent with "[[KEY]] variables" needs a value for every [[KEY]] in its
prompt and in the agent's own prompts. The value is set on the step, or typed in the
Run window for that one run (kept as `context["vars"][<step id>]`, inherited by
sub-flows). A value such as `{{ inputs.pr }}` that renders to nothing counts as
missing; one built from step outputs can only be checked when the step starts.

An `{{ inputs.<name> }}` left empty does not stop a run (a flow may mean it to be
optional), but the step then gets a gap in its task: `empty_inputs` names them, so that
the Run window asks and the page of the run says so.
"""
from __future__ import annotations

import re

import sqlalchemy as sa

from ..flows.order import step_agents
from ..flows.templates import TemplateRenderError, free_names, render
from ..models import Agent, CommandDef, Flow
from . import run_files
from .agent_files import clean_refs
from .capabilities import MAX_VAR_VALUE, MAX_VARS, REVIEW_KEYS, extract_keys, role_prompts

MAX_STEPS = 200             # steps a Run window sends values for
_INPUT_NAME = re.compile(r"""\binputs\s*(?:\.\s*(\w+)|\[\s*['"]([^'"]+)['"]\s*\])""")


_PRINTED = re.compile(r"\{\{.*?\}\}", re.DOTALL)
_TAG = re.compile(r"\{%.*?%\}", re.DOTALL)


def step_id(flow_id: str, node_key: str) -> str:
    return f"{flow_id}:{node_key}"


def clean_vars(typed: dict | None) -> dict[str, dict[str, str]]:
    """The Run window's values, `{step id: {KEY: value}}`, bounded."""
    out: dict[str, dict[str, str]] = {}
    for step, values in list((typed or {}).items())[:MAX_STEPS]:
        if isinstance(values, dict) and values:
            out[str(step)[:200]] = {str(key)[:200]: str(value)[:MAX_VAR_VALUE]
                                    for key, value in list(values.items())[:MAX_VARS]}
    return out


def input_names(template: str) -> list[str]:
    """The inputs a template reads by name."""
    names = [dotted or quoted for dotted, quoted in _INPUT_NAME.findall(template or "")]
    return [name for name in dict.fromkeys(names) if name not in ("get", "items", "keys")]


def _known(template: str, inputs: dict, unknown: set[str]) -> tuple[bool, str]:
    """(can it be told before the run?, what it renders to)."""
    if "{{" not in template and "{%" not in template:
        return True, template
    try:
        if free_names(template) - {"inputs"} or unknown & set(input_names(template)):
            return False, ""
        return True, render(template, {"inputs": inputs}, strict=False)
    except TemplateRenderError:
        return True, ""


def _gaps(template: object, inputs: dict) -> list[str]:
    """The inputs that leave a gap in this text. Not one with a fallback
    (`{{ inputs.x or "main" }}`), nor one the text asks about (`{% if inputs.x %}`)."""
    text = str(template or "")
    asked = set(input_names(" ".join(_TAG.findall(text))))
    inputs = {name: value for name, value in inputs.items() if value is not None}
    out: list[str] = []
    for printed in _PRINTED.findall(text):
        known, value = _known(printed, inputs, set())
        if known and not value.strip():
            out += [name for name in input_names(printed)
                    if name not in asked and not str(inputs.get(name) or "").strip()]
    return out


async def empty_inputs(db, graph: dict | None, inputs: dict | None = None) -> list[dict]:
    """`[{name, steps}]`: the inputs without a value, and the steps that print them.

    `upstream` is left out: a plan fills it in, nobody types it."""
    nodes = [n for n in (graph or {}).get("nodes") or [] if isinstance(n, dict)]
    ids = {n["command_id"] for n in nodes if n.get("command_id")}
    commands = {c.id: c.command for c in (await db.execute(
        sa.select(CommandDef).where(CommandDef.id.in_(ids)))).scalars()} if ids else {}
    found: dict[str, list[str]] = {}
    for node in nodes:
        kind, texts = node.get("kind") or "agent", []
        if kind == "agent":
            texts = [node.get("prompt")]
        elif kind == "script" and node.get("command_id"):      # an inline one is run as typed
            texts = [commands.get(node["command_id"]) or node.get("command")]
        elif kind in ("subflow", "foreach"):
            items = node.get("items") if kind == "foreach" else ""
            if isinstance(items, str) and items.strip():
                texts = [items if "{{" in items else "{{ " + items + " }}"]
            texts += [v for v in (node.get("inputs") or {}).values() if isinstance(v, str)]
        for name in dict.fromkeys(name for text in texts for name in _gaps(text, inputs or {})):
            if name != "upstream":
                found.setdefault(name, []).append(node.get("label") or node.get("key") or "")
    return [{"name": name, "steps": steps} for name, steps in found.items()]


def _child_inputs(node: dict, inputs: dict, unknown: set[str]) -> tuple[dict, set[str]]:
    """What a sub-flow step will pass on: the known values, and the names of the rest."""
    known: dict = {}
    later: set[str] = set()
    for name, value in (node.get("inputs") or {}).items():
        if isinstance(value, str):
            ok, rendered = _known(value, inputs, unknown)
            if not ok:
                later.add(name)
                continue
            value = rendered
        known[name] = value
    return known, later


async def steps(db, flow: Flow, inputs: dict | None = None, typed: dict | None = None,
                unknown: set[str] | None = None, path: tuple[str, ...] = (),
                preset: dict | None = None) -> list[dict]:
    """The agent steps (sub-flows included) that need [[KEY]] values, with the state
    of each key: the step's `value`, what was `typed`, the `inputs` it reads, and
    whether it is `missing`. `preset` are values of a block of a plan, in the same shape as
    `typed`: they stand in for the step's own."""
    from ..flows.engine import MAX_SUBFLOW_DEPTH  # local: the engine imports this module

    if flow.id in path or len(path) > MAX_SUBFLOW_DEPTH:
        return []
    inputs, typed, unknown, preset = inputs or {}, typed or {}, unknown or set(), preset or {}
    found: list[dict] = []
    for node in (flow.graph or {}).get("nodes") or []:
        kind = node.get("kind") or "agent"
        if kind in ("subflow", "foreach"):
            target = await db.get(Flow, str(node.get("flow_id") or ""))
            if target is not None:
                child, later = _child_inputs(node, inputs, unknown)
                found += await steps(db, target, child, typed, later, (*path, flow.id), preset)
            continue
        if kind != "agent":
            continue
        agent, names = None, []
        for agent_id in step_agents(node):           # several agents may do the same step
            each = await db.get(Agent, agent_id)
            caps = (each.capabilities or {}) if each is not None else {}
            if not caps.get("input_vars"):
                continue
            texts = [node.get("prompt") or "", *role_prompts(each).values()]
            auto = REVIEW_KEYS if caps.get("review") else ()
            agent = agent or each
            names += [key for key in extract_keys("\n".join(texts))
                      if key not in auto and key not in names]
        if not names:
            continue
        step = step_id(flow.id, node["key"])
        own = {**((node.get("capabilities") or {}).get("vars") or {}), **(preset.get(step) or {})}
        given = typed.get(step) or {}
        keys = []
        for key in names:
            effective = str(given[key] if key in given else own.get(key, ""))
            ok, rendered = _known(effective, inputs, unknown)
            keys.append({"key": key, "value": str(own.get(key, "")),
                         "typed": given.get(key), "inputs": input_names(effective),
                         "missing": not effective.strip() or (ok and not rendered.strip())})
        found.append({"step": step, "flow": flow.name if path else "",
                      "node": node.get("label") or node["key"], "agent": agent.name,
                      "emoji": agent.emoji, "keys": keys})
    return found


async def form(db, flows: list[tuple[Flow, dict]], inputs: dict | None = None,
               typed: dict | None = None, first: bool = True) -> dict:
    """What a Run window shows for these flows — a plan's: its steps in order, each
    with what its block sets (`run_settings.block_of`; a flow alone has {}). `first` is
    False for a flow that comes after another one. `inputs` and `typed` are what the
    window holds so far; keys are marked missing as START would refuse them."""
    out: dict = {"steps": [], "files": [], "takes_files": False, "empty_inputs": []}
    by_step: dict[str, dict] = {}
    for index, (flow, block) in enumerate(flows):
        own = block.get("inputs") or {}
        for entry in await steps(db, flow, {**own, **(inputs or {})}, typed,
                                 unknown={"upstream"} if index or not first else set(),
                                 preset=block.get("vars")):
            if len(flows) > 1:
                entry["flow"] = " → ".join(filter(None, [flow.name, entry["flow"]]))
            first = by_step.setdefault(entry["step"], entry)
            if first is entry:
                out["steps"].append(entry)
            else:                           # the same flow twice in a plan
                for key, again in zip(first["keys"], entry["keys"], strict=True):
                    key["missing"] = key["missing"] or again["missing"]
        for gap in await empty_inputs(db, flow.graph, {**own, **(inputs or {})}):
            steps_of = [f"{flow.name} → {step}" if len(flows) > 1 else step
                        for step in gap["steps"]]
            same = next((g for g in out["empty_inputs"] if g["name"] == gap["name"]), None)
            if same is None:
                out["empty_inputs"].append({"name": gap["name"], "steps": steps_of})
            else:
                same["steps"] = list(dict.fromkeys([*same["steps"], *steps_of]))
        found = await run_files.survey(db, flow.graph)
        out["takes_files"] = out["takes_files"] or found["ingest"]
        out["files"] += [ref["path"] for ref in [*clean_refs(flow.files),
                                                 *clean_refs(block.get("files"))]] + found["files"]
    out["files"] = list(dict.fromkeys(out["files"]))
    return out


def describe_missing(found: list[dict]) -> str:
    """"step «Review» (agent Reviewer): [[PR]], [[BRANCH]]; …" — "" when nothing is."""
    parts = []
    for entry in found:
        keys = [f"[[{item['key']}]]" for item in entry["keys"] if item["missing"]]
        if keys:
            where = f"«{entry['flow']}» → " if entry["flow"] else ""
            parts.append(f"{where}step «{entry['node']}» (agent {entry['agent']}): "
                         f"{', '.join(keys)}")
    return "; ".join(dict.fromkeys(parts))


async def refusal(db, flow: Flow, inputs: dict | None = None, typed: dict | None = None,
                  unknown: set[str] | None = None) -> str:
    """Why a run of `flow` must not start, or ""."""
    missing = describe_missing(await steps(db, flow, inputs, typed, unknown))
    return f"Missing [[KEY]] values — {missing}" if missing else ""
