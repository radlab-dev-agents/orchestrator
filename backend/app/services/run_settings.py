"""How the runs of one thing are started: on what copy they work, what they get, what they tell.

Two places hold it, the closer one wins field by field:

* **the flow** — "Safe copy and merging" in its settings (`graph["safe_copy"]` and its
  `target_branch`), its files and its notification rule;
* **the trigger** — a block of a plan *is* the trigger that starts its flow, so what is set on
  the block is kept with it: `Trigger.inputs`, its notification rule, and here the rest.

It holds however the flow is started from there: by the plan, on a schedule, by a webhook or
after another flow. A plan freezes the blocks when it starts (`PlanRun.context["blocks"]`).
"""
from __future__ import annotations

import sqlalchemy as sa

from ..models import Flow, RunSettings, Trigger
from . import notify_rules, run_check
from .agent_files import clean_refs

SWITCHES = ("isolate", "isolate_agents", "merge_on_finish")


# --------------------------------------------------------------------------- #
#  Safe copy and merging
# --------------------------------------------------------------------------- #
def clean_copy(raw: dict | None) -> dict:
    """Only what is said: a switch left out, like an empty branch, means "as the flow"."""
    raw = raw if isinstance(raw, dict) else {}
    out: dict = {name: raw[name] for name in SWITCHES if isinstance(raw.get(name), bool)}
    branch = raw.get("target_branch")
    if isinstance(branch, str) and branch.strip():
        out["target_branch"] = branch.strip()[:200]
    return out


def flow_switches(raw: dict | None) -> dict:
    """The switches as a flow stores them: only the ones that are on."""
    return {name: True for name, on in clean_copy(raw).items() if on is True}


def copy_for(flow: Flow, own: dict | None = None) -> dict:
    """What holds for a run of `flow` when its start says `own`. An own copy for every agent
    and a merge at the end both need a copy of the run, so they imply it."""
    said = {**dict.fromkeys(SWITCHES, False), "target_branch": (flow.target_branch or "").strip(),
            **clean_copy((flow.graph or {}).get("safe_copy")), **clean_copy(own)}
    said["isolate"] = said["isolate"] or said["isolate_agents"] or said["merge_on_finish"]
    return said


def copy_context(copy: dict) -> dict:
    """The same as the `context` of a run."""
    return {"isolate": copy["isolate"],
            **{name: True for name in ("isolate_agents", "merge_on_finish") if copy[name]},
            **({"target_branch": copy["target_branch"]} if copy["target_branch"] else {})}


def merge_problem(copy: dict) -> str:
    """Why this run could not merge by itself, or ""."""
    return ("the result is to be merged when the run succeeds, but no branch is set — set one "
            "under “Safe copy and merging”"
            if copy["merge_on_finish"] and not copy["target_branch"] else "")


# --------------------------------------------------------------------------- #
#  Stored settings
# --------------------------------------------------------------------------- #
async def read(db, kind: str, entity_id: str | None) -> dict:
    row = await db.get(RunSettings, (kind, entity_id)) if entity_id else None
    return dict(row.settings or {}) if row else {}


async def write(db, kind: str, entity_id: str, settings: dict) -> None:
    """Replaces them; nothing to say is no row."""
    wanted = {name: value for name, value in settings.items() if value}
    row = await db.get(RunSettings, (kind, entity_id))
    if row is None and wanted:
        db.add(RunSettings(entity_type=kind, entity_id=entity_id, settings=wanted))
    elif row is not None and wanted:
        row.settings = wanted
    elif row is not None:
        await db.delete(row)
    await db.flush()


def clean_block(raw: dict | None) -> dict:
    """What a block says, in one shape, so that two can be compared."""
    raw = raw or {}
    return {"inputs": dict(raw.get("inputs") or {}), "safe_copy": clean_copy(raw.get("safe_copy")),
            "vars": run_check.clean_vars(raw.get("vars")), "files": clean_refs(raw.get("files")),
            "notify": notify_rules.clean(raw.get("notify"))}


async def block_of(db, trigger: Trigger | None) -> dict:
    if trigger is None:
        return clean_block(None)
    stored = await read(db, "trigger", trigger.id)
    if trigger.isolate:                     # the older switch of a trigger: only ever "yes"
        stored["safe_copy"] = {"isolate": True, **(stored.get("safe_copy") or {})}
    return clean_block({**stored, "inputs": trigger.inputs,
                        "notify": await notify_rules.rule_of(db, "trigger", trigger.id)})


async def set_block(db, trigger: Trigger, block: dict) -> None:
    block = clean_block(block)
    trigger.inputs = block["inputs"]
    trigger.isolate = block["safe_copy"].get("isolate") is True
    await write(db, "trigger", trigger.id,
                {name: block[name] for name in ("safe_copy", "vars", "files")})
    await notify_rules.set_rule(db, "trigger", trigger.id, block["notify"])


async def forget_trigger(db, trigger_id: str) -> None:
    await write(db, "trigger", trigger_id, {})
    await notify_rules.set_rule(db, "trigger", trigger_id, None)


async def block_files(db) -> list[dict]:
    """The stored files the blocks name (see `agent_files.referenced`)."""
    rows = (await db.execute(sa.select(RunSettings.settings).where(
        RunSettings.entity_type == "trigger",
        RunSettings.entity_id.in_(sa.select(Trigger.id))))).scalars()
    return [ref for settings in rows for ref in clean_refs((settings or {}).get("files"))]
