"""Import/export of the configuration as a single JSON file ("Backup").

What travels in the file — the **definitions**, not the history:

  * `projects`  — registered repositories,
  * `runners`   — remote machines (name, host, concurrency + the **secret hash**),
  * `env_sets`  — environment variable sets (optionally with plain values),
  * `agents`    — agent definitions (project, machine and env-set links included),
  * `commands`  — the predefined command library (machine link included),
  * `flows`     — flow definitions (the graph is copied verbatim),
  * `node_groups` — the group library: reusable pieces of a flow graph,
  * `triggers`  — cron / webhook / flow_run triggers (secret hash included),
  * `flow_chains` — the lines of flows drawn in **Planned**: the flows in order, each
    with the trigger that starts it (both references remapped, like everything else),
  * `model_providers` — the LLM endpoints provider chats talk to (the API key
    travels only with secret values on, and a key-less import never wipes one),
  * `chat_prompts` — the Draft-flow prompt library (matched by name + scope),
  * `settings` — the Settings-page key/value rows (concurrency limits, the
    provider request timeout, …).

The files attached to agents, flow steps and groups travel along too, base64 in a
top-level `files` list (not a section, so older versions still read the file).

Chat history, turns, runs and events are NOT exported — this is a configuration
backup, not a database dump.

Matching on import, in this order: the same `id` → the natural key (`slug` for
agents, `name` for everything else) → insert. Every reference (agent → project /
machine / env set, command → machine, flow node → agent / command, trigger →
flow) is remapped through the old → new id map, so importing into an instance
that already knows some of these entities **merges** instead of duplicating.

Machine and webhook secrets travel as hashes: the worker keeps its own secret
file and outside callers keep their own secret, so both keep working after an
import — the orchestrator only needs the hash to verify them.
"""
from __future__ import annotations

import copy
import re

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from ..engines.base import clean_effort
from ..engines.registry import engine_names
from ..models import (
    Agent,
    AgentEnvSet,
    AppSetting,
    ChatPrompt,
    CommandDef,
    EntityTag,
    EnvSet,
    EnvVar,
    Flow,
    FlowChain,
    GroupTemplate,
    ModelProvider,
    Project,
    Runner,
    Tag,
    Trigger,
    new_id,
    utcnow,
)
from . import agent_files, notifications, run_settings, this_computer, versions
from .secretbox import decrypt, encrypt, preview, seal
from .triggers import CronError, normalize_zone, parse_cron

FORMAT = "agent-orchestrator.transfer"
FORMAT_VERSION = 1
APP_VERSION = "0.1.0"          # keep in step with GET /api/system

# Import order = dependency order: references resolve against earlier sections.
# `tags` comes first (assignments point at tag ids), `entity_tags` last (it
# points at the entities of every section above, so all of them must be in).
SECTIONS = ("tags", "projects", "runners", "env_sets", "agents", "commands", "flows",
            "node_groups", "triggers", "flow_chains",
            "model_providers", "chat_prompts", "settings", "entity_tags")

# The Agent columns that are part of a definition (not id / slug / timestamps /
# workspace — those stay local: a slug is a stable identifier, workspaces are
# per-instance runtime state).
AGENT_FIELDS = (
    "name", "description", "emoji", "color", "engine", "model", "effort", "system_prompt",
    "skill_prompt", "working_dir", "permission_preset", "engine_opts",
    "approval_bridge", "isolate_worktree", "max_turns", "max_budget_usd",
    "turn_timeout_s", "concurrency_limit", "is_archived", "capabilities", "files",
)

_VAR_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class TransferError(ValueError):
    """A bad document or option — the route answers 400 with its message."""


# --------------------------------------------------------------------------- #
#  Export
# --------------------------------------------------------------------------- #
async def build_export(db: AsyncSession, only: list[str] | None = None,
                       include_secrets: bool = True) -> dict:
    wanted = _wanted_sections(only)
    builders = {
        "tags": _export_tags,
        "projects": _export_projects,
        "runners": _export_runners,
        "env_sets": lambda d: _export_env_sets(d, include_secrets),
        "agents": _export_agents,
        "commands": _export_commands,
        "flows": _export_flows,
        "node_groups": _export_node_groups,
        "triggers": _export_triggers,
        "flow_chains": _export_flow_chains,
        "model_providers": lambda d: _export_model_providers(d, include_secrets),
        "chat_prompts": _export_chat_prompts,
        "settings": lambda d: _export_settings(d, include_secrets),
        "entity_tags": lambda d: _export_entity_tags(d, wanted),
    }
    sections: dict[str, list] = {}
    for name in SECTIONS:
        if name in wanted:
            sections[name] = await builders[name](db)
    document = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "exported_at": utcnow().isoformat(),
        "app_version": APP_VERSION,
        "options": {"include_secrets": bool(include_secrets)},
        "sections": sections,
    }
    refs = [ref for item in sections.get("agents") or []
            for ref in agent_files.clean_refs(item.get("files"))]
    for flow in sections.get("flows") or []:
        refs += agent_files.flow_files(flow.get("files"),
                                       (flow.get("graph") or {}).get("nodes"))[0]
    for trigger in sections.get("triggers") or []:
        refs += agent_files.clean_refs(trigger["settings"].get("files"))
    for group in sections.get("node_groups") or []:
        refs += agent_files.node_refs(group.get("nodes"))
    if refs:
        document["files"] = agent_files.export_contents(refs)
    return document


def _wanted_sections(only: list[str] | None) -> list[str]:
    if not only:
        return list(SECTIONS)
    unknown = [name for name in only if name not in SECTIONS]
    if unknown:
        raise TransferError(f"unknown section(s): {', '.join(unknown)}")
    sel = set(only)
    wanted = [name for name in SECTIONS if name in sel]
    # Tag assignments follow the entities: selecting any taggable config
    # section brings the assignments of those entities along, so projects,
    # agents, machines … travel together with their tags. Selecting
    # `entity_tags` alone (without the entities) means nothing, so it is
    # dropped in that case.
    taggable = {"projects", "runners", "agents", "commands", "flows",
                "node_groups", "flow_chains", "model_providers", "chat_prompts"}
    if "entity_tags" in sel:
        if not (sel & taggable):
            wanted = [name for name in wanted if name != "entity_tags"]
    elif sel & taggable:
        wanted.append("entity_tags")
    return wanted


async def _export_projects(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(sa.select(Project).order_by(Project.created_at))).scalars().all()
    return [_rows(item, "id", "name", "root_path", "description", "website",
                  "repos", "extra_paths", "default_cwd") for item in rows]


async def _export_runners(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(sa.select(Runner).order_by(Runner.created_at))).scalars().all()
    return [_rows(item, "id", "name", "host", "max_concurrency",
                  "secret_hash", "secret_hint") for item in rows]


async def _export_env_sets(db: AsyncSession, include_secrets: bool) -> list[dict]:
    sets = (await db.execute(sa.select(EnvSet).order_by(EnvSet.name))).scalars().all()
    out = []
    for env_set in sets:
        variables = (await db.execute(
            sa.select(EnvVar).where(EnvVar.env_set_id == env_set.id)
            .order_by(EnvVar.key))).scalars().all()
        entries = []
        for var in variables:
            entry = {"key": var.key, "is_secret": var.is_secret}
            if include_secrets:
                try:
                    entry["value"] = decrypt(var.value_enc)
                except ValueError:
                    pass            # unreadable on this instance — travels without a value
            entries.append(entry)
        out.append(_rows(env_set, "id", "name", "description") | {"vars": entries})
    return out


async def _export_agents(db: AsyncSession) -> list[dict]:
    agents = (await db.execute(sa.select(Agent).order_by(Agent.created_at))).scalars().all()
    links = (await db.execute(sa.select(AgentEnvSet).order_by(AgentEnvSet.position))).scalars().all()
    by_agent: dict[str, list[str]] = {}
    for link in links:
        by_agent.setdefault(link.agent_id, []).append(link.env_set_id)
    out = []
    for agent in agents:
        item = _rows(agent, "id", "slug", *AGENT_FIELDS, "project_id", "runner_id")
        item["env_set_ids"] = by_agent.get(agent.id, [])
        out.append(item)
    return out


async def _export_commands(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(sa.select(CommandDef).order_by(CommandDef.created_at))).scalars().all()
    return [_rows(item, "id", "name", "description", "command", "timeout_s",
                  "runner_id", "project_id") for item in rows]


async def _export_flows(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(sa.select(Flow).order_by(Flow.created_at))).scalars().all()
    return [_rows(item, "id", "name", "description", "project_id", "graph", "files",
                  "target_branch", "max_cost_usd")
            for item in rows]


async def _export_node_groups(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(
        sa.select(GroupTemplate).order_by(GroupTemplate.name))).scalars().all()
    return [{"id": t.id, "name": t.name, "description": t.description,
             "project_id": t.project_id,
             "nodes": copy.deepcopy(t.nodes or []),
             "edges": copy.deepcopy(t.edges or [])} for t in rows]


async def _export_triggers(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(sa.select(Trigger).order_by(Trigger.created_at))).scalars().all()
    return [_rows(item, "id", "flow_id", "kind", "name", "schedule", "timezone",
                  "source_flow_id", "source_outcome", "isolate",
                  "secret_hash", "secret_hint", "enabled", "inputs")
            | {"settings": await run_settings.read(db, "trigger", item.id)} for item in rows]


async def _export_flow_chains(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(sa.select(FlowChain).order_by(FlowChain.created_at))).scalars().all()
    return [_rows(item, "id", "name", "description", "steps", "enabled", "project_id")
            | {"settings": await run_settings.read(db, "plan", item.id)} for item in rows]


async def _export_model_providers(db: AsyncSession, include_secrets: bool) -> list[dict]:
    rows = (await db.execute(
        sa.select(ModelProvider).order_by(ModelProvider.created_at))).scalars().all()
    out = []
    for item in rows:
        entry = _rows(item, "id", "name", "kind", "base_url", "api_key",
                      "default_model", "timeout_s")
        if not include_secrets:
            entry["api_key"] = ""      # the key travels only with secret values on
        else:
            try:                        # the database holds a sealed token; the
                entry["api_key"] = decrypt(item.api_key or "")   # file holds the key
            except ValueError:
                entry["api_key"] = ""  # unreadable on this instance — travels without one
        out.append(entry)
    return out


async def _export_chat_prompts(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(
        sa.select(ChatPrompt).order_by(ChatPrompt.position,
                                       ChatPrompt.created_at))).scalars().all()
    return [_rows(item, "id", "name", "description", "body", "position",
                  "project_id") for item in rows]


async def _export_settings(db: AsyncSession, include_secrets: bool) -> list[dict]:
    # one item per stored key (concurrency limits, the provider timeout, …);
    # values are JSON already, so the file carries them verbatim
    rows = (await db.execute(
        sa.select(AppSetting).where(AppSetting.key != this_computer.KEY)
        .order_by(AppSetting.key))).scalars().all()
    address = _readable_address if include_secrets else lambda _channel, _name: ""
    return [{"key": row.key, "value": _addresses(row.key, row.value, address)} for row in rows]


def _addresses(key: str, value, convert):
    """A copy of a setting; the secrets of the notification channels (an address holds a topic or
    a webhook key, `secret` a token) go through `convert(channel, name)`: readable in the file,
    encrypted in the database, because another computer has another key."""
    value = copy.deepcopy(value)
    if key == notifications.KEY and isinstance(value, dict):
        # the setting itself had one address before there were channels
        for channel in (value, *(value.get("channels") or [])):
            if isinstance(channel, dict):
                channel.update({name: convert(channel, name)
                                for name in ("url", "secret") if name in channel})
    return value


def _readable_address(channel: dict, name: str) -> str:
    try:
        return decrypt(channel.get(name) or "")
    except ValueError:
        return ""                       # unreadable on this instance — travels without one


def _stored_address(here):
    """For an import: encrypt what the file has; what it left out keeps what is `here`."""
    here = here if isinstance(here, dict) else {}
    known = {c.get("id"): c for c in here.get("channels") or [] if isinstance(c, dict)}

    def convert(channel: dict, name: str) -> str:
        if name == "secret" and channel.get("url"):     # the token here is for the address here
            return seal(channel.get(name) or "")
        return seal(channel.get(name) or "") or known.get(channel.get("id"), here).get(name) or ""
    return convert


async def _export_tags(db: AsyncSession) -> list[dict]:
    """Every tag definition — global, colored labels shared by all entities.

    Carried before the entities: the `entity_tags` assignments below reference
    these ids, and the import matches tags by name so a rename in one instance
    still lands on the same tag in another.
    """
    rows = (await db.execute(sa.select(Tag).order_by(Tag.name))).scalars().all()
    return [{"id": t.id, "name": t.name, "color": t.color} for t in rows]


async def _export_entity_tags(db: AsyncSession, wanted: list[str]) -> list[dict]:
    """Tag assignments, one per (entity, tag) — only for entities in the backup.

    Only the entities of the selected sections come along, so a partial export
    (e.g. agents only) carries the tags of its agents, not of every tagged
    entity in the database.
    """
    # Section name -> the public entity type its rows carry.
    section_to_entity = {
        "projects": "project", "runners": "machine", "agents": "agent",
        "commands": "command", "flows": "flow", "node_groups": "group",
        "flow_chains": "plan", "model_providers": "provider",
        "chat_prompts": "prompt",
    }
    wanted_types = {section_to_entity[name] for name in wanted if name in section_to_entity}
    rows = (await db.execute(
        sa.select(EntityTag).where(EntityTag.entity_type.in_(sorted(wanted_types)))
        .order_by(EntityTag.entity_type, EntityTag.entity_id, EntityTag.tag_id)
    )).scalars().all()
    return [{"entity_type": r.entity_type, "entity_id": r.entity_id,
             "tag_id": r.tag_id} for r in rows]


def _rows(obj, *fields: str) -> dict:
    return {name: _plain(getattr(obj, name, None)) for name in fields}


def _plain(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


# --------------------------------------------------------------------------- #
#  Import
# --------------------------------------------------------------------------- #
async def apply_import(db: AsyncSession, document: dict, only: list[str] | None = None,
                       on_match: str = "update") -> dict:
    """Imports a document from `build_export`. Returns a per-section report.

    `on_match` decides what happens when an entity already exists locally:
    `update` overwrites its fields with the file's, `skip` leaves it as is.
    In both cases the reference map still points at the matched row, so later
    sections attach to it instead of creating twins.
    """
    if on_match not in ("update", "skip"):
        raise TransferError("on_match must be 'update' or 'skip'")
    sections = _document_sections(document)
    wanted = _wanted_sections(only) if only else \
        [name for name in SECTIONS if name in sections]

    id_map: dict[str, dict[str, str]] = {name: {} for name in SECTIONS}
    report: dict = {
        "ok": True,
        "imported_at": utcnow().isoformat(),
        "source": {"exported_at": document.get("exported_at"),
                   "app_version": document.get("app_version"),
                   "format_version": document.get("version")},
        "sections": {},
        "total": {"created": 0, "updated": 0, "skipped": 0, "failed": 0},
    }
    if document.get("files") and {"agents", "flows", "node_groups"} & set(wanted):
        report["files"] = agent_files.restore(document["files"])
    for name in wanted:
        stats = {"created": 0, "updated": 0, "skipped": 0, "failed": 0, "errors": []}
        for item in sections.get(name) or []:
            if name == "entity_tags":
                label = f"{item.get('entity_type')}:{item.get('entity_id')} → {item.get('tag_id')}"
            else:
                label = str(item.get("name") or item.get("id") or "?")
            try:
                outcome, row_id = await _IMPORTERS[name](db, item, on_match, id_map)
            except Exception as exc:  # noqa: BLE001 — one bad item must not kill the import
                stats["failed"] += 1
                stats["errors"].append(f"{label}: {exc}")
                continue
            stats[outcome] += 1
            old_id = str(item.get("id") or "")
            if old_id and row_id:
                id_map[name][old_id] = row_id
            await db.flush()
        report["sections"][name] = stats
        for key in report["total"]:
            report["total"][key] += stats[key]
    return report


def _document_sections(document) -> dict:
    if not isinstance(document, dict):
        raise TransferError("the file is not a JSON object")
    if document.get("format") != FORMAT:
        raise TransferError(
            f"not a transfer file (format: {document.get('format')!r}, "
            f"expected {FORMAT!r})")
    try:
        version = int(document.get("version", FORMAT_VERSION))
    except (TypeError, ValueError):
        raise TransferError("the file has a broken format version") from None
    if version > FORMAT_VERSION:
        raise TransferError(
            f"the file was exported by a newer version (format v{version}, "
            f"this app understands v{FORMAT_VERSION})")
    sections = document.get("sections")
    if not isinstance(sections, dict):
        raise TransferError("the file has no 'sections' object")
    unknown = [name for name in sections if name not in SECTIONS]
    if unknown:
        raise TransferError(f"the file carries unknown section(s): {', '.join(unknown)}")
    return sections


# --- matching ----------------------------------------------------------------
async def _find(db: AsyncSession, model, item: dict, key: str = "name"):
    """The row this item is: by `id` first, then by the natural key."""
    old_id = str(item.get("id") or "")
    if old_id:
        row = await db.get(model, old_id)
        if row is not None:
            return row
    natural = str(item.get(key) or "").strip()
    if natural:
        row = (await db.execute(
            sa.select(model).where(getattr(model, key) == natural))).scalars().first()
        if row is not None:
            return row
    return None


def _remap(id_map: dict, section: str, ref: str | None) -> str | None:
    if not ref:
        return None
    return id_map.get(section, {}).get(ref, ref)


async def _ref(db: AsyncSession, id_map: dict, section: str, model, ref: str | None):
    """A reference resolved through the id map — None when it dangles anywhere."""
    mapped = _remap(id_map, section, ref)
    if not mapped:
        return None
    return mapped if await db.get(model, mapped) else None


def _text(item: dict, field: str, default: str = "") -> str:
    value = item.get(field)
    return str(value) if value is not None else default


def _number(item: dict, field: str, default: int) -> int:
    value = item.get(field)
    return default if value is None else int(value)


# --- per-section importers ----------------------------------------------------
async def _import_projects(db, item, on_match, id_map):
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a project needs a name")
    data = {"name": name, "root_path": _text(item, "root_path"),
            "description": _text(item, "description"),
            "website": _text(item, "website"),
            # Files from before the project layer simply lack these keys.
            "repos": item.get("repos") or [],
            "extra_paths": item.get("extra_paths") or [],
            "default_cwd": _text(item, "default_cwd")}
    row = await _find(db, Project, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        return "updated", row.id
    project = Project(id=item.get("id") or new_id(), **data)
    db.add(project)
    await db.flush()
    return "created", project.id


async def _import_runners(db, item, on_match, id_map):
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a machine needs a name")
    data = {"name": name, "host": _text(item, "host"),
            "max_concurrency": max(1, _number(item, "max_concurrency", 1))}
    row = await _find(db, Runner, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        # The hash belongs to the secret the worker already holds — we only
        # fill it in when the local row has none of its own.
        if _text(item, "secret_hash") and not row.secret_hash:
            row.secret_hash = _text(item, "secret_hash")
            row.secret_hint = _text(item, "secret_hint")
        return "updated", row.id
    machine = Runner(id=item.get("id") or new_id(), **data,
                     secret_hash=_text(item, "secret_hash"),
                     secret_hint=_text(item, "secret_hint"))
    db.add(machine)
    await db.flush()
    return "created", machine.id


async def _import_env_sets(db, item, on_match, id_map):
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a set needs a name")
    variables = item.get("vars") or []
    row = await _find(db, EnvSet, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        row.name = name
        row.description = _text(item, "description")
        await _apply_vars(db, row.id, variables)
        return "updated", row.id
    env_set = EnvSet(id=item.get("id") or new_id(), name=name,
                     description=_text(item, "description"))
    db.add(env_set)
    await db.flush()
    await _apply_vars(db, env_set.id, variables)
    return "created", env_set.id


async def _apply_vars(db, set_id: str, variables: list[dict]) -> None:
    """The file decides the membership; a variable without a value keeps the
    one already stored (a secret need not travel in the export file)."""
    existing = {var.key: var for var in (await db.execute(
        sa.select(EnvVar).where(EnvVar.env_set_id == set_id))).scalars().all()}
    seen: set[str] = set()
    for entry in variables:
        key = _text(entry, "key").strip()
        if not _VAR_KEY_RE.fullmatch(key):
            raise TransferError(f"bad variable name: {key!r}")
        seen.add(key)
        value = _text(entry, "value")
        var = existing.get(key)
        if var is None:
            var = EnvVar(env_set_id=set_id, key=key)
            db.add(var)
        var.is_secret = bool(entry.get("is_secret", True))
        if value:
            var.value_enc = encrypt(value)
            var.preview = preview(value)
    for key, var in existing.items():
        if key not in seen:
            await db.delete(var)


async def _import_agents(db, item, on_match, id_map):
    engine = _text(item, "engine", "claude")
    if engine not in engine_names():
        raise TransferError(f"unknown engine: {engine}")
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("an agent needs a name")
    data = {
        "name": name,
        "description": _text(item, "description"),
        "emoji": _text(item, "emoji", "🤖"),
        "color": _text(item, "color", "#6366f1"),
        "engine": engine,
        "model": _text(item, "model"),
        "effort": clean_effort(item.get("effort")),
        "system_prompt": _text(item, "system_prompt"),
        "skill_prompt": _text(item, "skill_prompt"),
        "working_dir": _text(item, "working_dir"),
        "permission_preset": _text(item, "permission_preset", "safe-edit"),
        "engine_opts": item.get("engine_opts") or {},
        "approval_bridge": bool(item.get("approval_bridge", False)),
        "isolate_worktree": bool(item.get("isolate_worktree", True)),
        "max_turns": max(0, _number(item, "max_turns", 40)),
        "max_budget_usd": item.get("max_budget_usd"),
        "turn_timeout_s": _number(item, "turn_timeout_s", 1800),
        "concurrency_limit": max(1, _number(item, "concurrency_limit", 1)),
        "is_archived": bool(item.get("is_archived", False)),
        # absent in backups from before the capabilities existed → switched off
        "capabilities": item.get("capabilities") or {},
    }
    if "files" in item:      # absent in older backups → the agent keeps its own
        data["files"] = agent_files.clean_refs(item["files"])
    project_id = await _ref(db, id_map, "projects", Project, item.get("project_id"))
    runner_id = await _ref(db, id_map, "runners", Runner, item.get("runner_id"))
    env_ids = [mapped for mapped in
               (_remap(id_map, "env_sets", ref) for ref in item.get("env_set_ids") or [])
               if mapped and await db.get(EnvSet, mapped)]

    row = await _find(db, Agent, item, key="slug")
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        row.project_id = project_id
        row.runner_id = runner_id
        await _apply_agent_env_sets(db, row.id, env_ids)
        await versions.record_version(db, "agent", row.id,
                                      await versions.agent_payload(db, row),
                                      source="import")
        return "updated", row.id
    # The slug stays a local identifier: on create we take the file's one when
    # it is free, otherwise we derive it from the name (with a counter until free).
    slug = _text(item, "slug").strip() or _slugify(name)
    base = _slugify(name)
    suffix = 0
    while await _slug_taken(db, slug):
        suffix += 1
        slug = f"{base}-{suffix}"
    agent = Agent(id=item.get("id") or new_id(), slug=slug,
                  project_id=project_id, runner_id=runner_id, **data)
    db.add(agent)
    await db.flush()
    await _apply_agent_env_sets(db, agent.id, env_ids)
    await versions.record_version(db, "agent", agent.id,
                                  await versions.agent_payload(db, agent),
                                  source="import")
    return "created", agent.id


async def _apply_agent_env_sets(db, agent_id: str, env_ids: list[str]) -> None:
    await db.execute(sa.delete(AgentEnvSet).where(AgentEnvSet.agent_id == agent_id))
    for position, env_id in enumerate(env_ids):
        db.add(AgentEnvSet(agent_id=agent_id, env_set_id=env_id, position=position))


async def _slug_taken(db, slug: str) -> bool:
    return (await db.execute(
        sa.select(Agent).where(Agent.slug == slug))).scalars().first() is not None


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50] or "agent"


async def _import_commands(db, item, on_match, id_map):
    name = _text(item, "name").strip()
    command = _text(item, "command")
    if not name:
        raise TransferError("a command needs a name")
    if not command.strip():
        raise TransferError(f"command {name!r} has no text")
    data = {"name": name, "description": _text(item, "description"),
            "command": command,
            "timeout_s": min(86400, max(1, _number(item, "timeout_s", 900)))}
    project_id = await _ref(db, id_map, "projects", Project, item.get("project_id"))
    row = await _find(db, CommandDef, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        row.runner_id = await _ref(db, id_map, "runners", Runner, item.get("runner_id"))
        row.project_id = project_id
        return "updated", row.id
    row = CommandDef(id=item.get("id") or new_id(),
                     runner_id=await _ref(db, id_map, "runners", Runner,
                                          item.get("runner_id")),
                     project_id=project_id, **data)
    db.add(row)
    await db.flush()
    return "created", row.id


async def _import_flows(db, item, on_match, id_map):
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a flow needs a name")
    data = {"name": name, "description": _text(item, "description"),
            "project_id": await _ref(db, id_map, "projects", Project,
                                     item.get("project_id")),
            "graph": _remap_graph(item.get("graph"), id_map)}
    # Older backups pinned files to single steps: they become the flow's.
    files, nodes = agent_files.flow_files(item.get("files"), data["graph"]["nodes"])
    if "files" in item or files:     # absent in older backups → the flow keeps its own
        data["files"] = files
    if "target_branch" in item:      # absent in older backups → keep the flow's own
        data["target_branch"] = _text(item, "target_branch")[:200]
    if "max_cost_usd" in item:
        limit = item["max_cost_usd"]
        data["max_cost_usd"] = float(limit) if isinstance(limit, (int, float)) \
            and not isinstance(limit, bool) and limit >= 0 else None
    data["graph"]["nodes"] = nodes
    row = await _find(db, Flow, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        await versions.record_version(db, "flow", row.id,
                                      versions.flow_payload(row), source="import")
        return "updated", row.id
    flow = Flow(id=item.get("id") or new_id(), **data)
    db.add(flow)
    await db.flush()
    await versions.record_version(db, "flow", flow.id,
                                  versions.flow_payload(flow), source="import")
    return "created", flow.id


def _remap_nodes(nodes, id_map: dict) -> list:
    """A copy of the nodes, pointing them at the imported agents/commands."""
    out = copy.deepcopy(nodes) if isinstance(nodes, list) else []
    agents = id_map.get("agents", {})
    commands = id_map.get("commands", {})
    for node in out:
        if isinstance(node, dict):
            if node.get("agent_id"):
                node["agent_id"] = agents.get(node["agent_id"], node["agent_id"])
            if isinstance(node.get("rivals"), list):
                node["rivals"] = [agents.get(r, r) if isinstance(r, str) else r
                                  for r in node["rivals"]]
            if node.get("command_id"):
                node["command_id"] = commands.get(node["command_id"], node["command_id"])
    return out


def _remap_graph(graph, id_map: dict) -> dict:
    """Copies the graph, pointing its nodes at the imported agents/commands."""
    graph = copy.deepcopy(graph) if isinstance(graph, dict) else {}
    graph["nodes"] = _remap_nodes(graph.get("nodes"), id_map)
    graph.setdefault("edges", [])
    return graph


async def _import_node_groups(db, item, on_match, id_map):
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a group needs a name")
    data = {"name": name, "description": _text(item, "description"),
            "nodes": _remap_nodes(item.get("nodes"), id_map),
            "edges": copy.deepcopy(item.get("edges") or []),
            # NULL (global group) when the file predates the project layer.
            "project_id": await _ref(db, id_map, "projects", Project,
                                     item.get("project_id"))}
    row = await _find(db, GroupTemplate, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        return "updated", row.id
    template = GroupTemplate(id=item.get("id") or new_id(), **data)
    db.add(template)
    await db.flush()
    return "created", template.id


async def _import_block(db, trigger_id: str, item: dict, id_map: dict) -> None:
    """The rest of what a trigger sets; absent in older backups = it keeps its own."""
    if not isinstance(item.get("settings"), dict):
        return
    block = run_settings.clean_block(item["settings"])
    flows = id_map.get("flows", {})
    typed = {}
    for step, values in block["vars"].items():          # named "<flow id>:<step>"
        flow_id, _, key = step.partition(":")
        typed[f"{flows.get(flow_id, flow_id)}:{key}"] = values
    await run_settings.write(db, "trigger", trigger_id, {
        "safe_copy": block["safe_copy"], "vars": typed, "files": block["files"]})


async def _import_triggers(db, item, on_match, id_map):
    kind = _text(item, "kind", "cron")
    if kind not in ("cron", "webhook", "flow_run"):
        raise TransferError(f"unknown trigger kind: {kind}")
    schedule = _text(item, "schedule")
    zone = ""
    if kind == "cron":
        try:
            parse_cron(schedule)
            zone = normalize_zone(_text(item, "timezone"))
        except CronError as exc:
            raise TransferError(f"bad cron expression: {exc}") from exc
        except ValueError as exc:
            raise TransferError(str(exc)) from exc
    flow_id = await _ref(db, id_map, "flows", Flow, item.get("flow_id"))
    if not flow_id:
        raise TransferError("the flow this trigger belongs to is missing")
    # A `flow_run` trigger waits for ANOTHER flow — the same remap as the trigger's own
    # flow, so a chain survives a move to another installation.
    source_flow_id = None
    if kind == "flow_run":
        source_flow_id = await _ref(db, id_map, "flows", Flow, item.get("source_flow_id"))
    data = {"flow_id": flow_id, "kind": kind, "name": _text(item, "name"),
            "schedule": schedule if kind == "cron" else "",
            "timezone": zone,
            "source_flow_id": source_flow_id,
            "source_outcome": (_text(item, "source_outcome", "any") or "any")
            if kind == "flow_run" else "any",
            "secret_hash": _text(item, "secret_hash"),
            "secret_hint": _text(item, "secret_hint"),
            "enabled": bool(item.get("enabled", True)),
            "isolate": bool(item.get("isolate", False)),
            "inputs": item.get("inputs") or {}}
    row = await _find(db, Trigger, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        await _import_block(db, row.id, item, id_map)
        return "updated", row.id
    trigger = Trigger(id=item.get("id") or new_id(), **data)
    db.add(trigger)
    await db.flush()
    await _import_block(db, trigger.id, item, id_map)
    return "created", trigger.id


async def _import_flow_chains(db, item, on_match, id_map):
    """A chain of flows — its steps point at flows AND triggers, both remapped.

    A step whose flow or trigger does not resolve (a file from an installation that
    did not carry it) simply drops out of the chain; a chain left without a flow is
    not imported at all — there is nothing to draw.
    """
    name = _text(item, "name").strip() or "Chain"
    steps: list[dict] = []
    for step in item.get("steps") or []:
        if not isinstance(step, dict):
            continue
        flow_id = await _ref(db, id_map, "flows", Flow, step.get("flow_id"))
        if not flow_id:
            continue
        trigger_id = await _ref(db, id_map, "triggers", Trigger, step.get("trigger_id"))
        steps.append({"flow_id": flow_id, "trigger_id": trigger_id,
                      "from_port": step.get("from_port"), "to_port": step.get("to_port"),
                      "position": step.get("position")})
    if not steps:
        raise TransferError("a chain needs at least one flow")
    project_id = await _ref(db, id_map, "projects", Project, item.get("project_id"))
    if not project_id:
        # A file from before the project layer: the chain belongs to the project
        # of its first flow (plans always live inside a project now).
        first = await db.get(Flow, steps[0]["flow_id"])
        project_id = first.project_id if first else None
    data = {"name": name, "description": _text(item, "description"),
            "steps": steps, "enabled": bool(item.get("enabled", True)),
            "project_id": project_id}
    shared = item.get("settings")               # absent in older backups
    one_copy = {"one_copy": bool(shared.get("one_copy"))} if isinstance(shared, dict) else None
    row = await _find(db, FlowChain, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        if one_copy is not None:
            await run_settings.write(db, "plan", row.id, one_copy)
        return "updated", row.id
    chain = FlowChain(id=item.get("id") or new_id(), **data)
    db.add(chain)
    await db.flush()
    if one_copy is not None:
        await run_settings.write(db, "plan", chain.id, one_copy)
    return "created", chain.id


async def _import_model_providers(db, item, on_match, id_map):
    kind = _text(item, "kind", "ollama")
    if kind not in ("ollama", "openai"):
        raise TransferError(f"unknown provider kind: {kind}")
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a provider needs a name")
    try:
        timeout_s = float(item.get("timeout_s") or 0)
    except (TypeError, ValueError):
        timeout_s = 0.0
    data = {"name": name, "kind": kind, "base_url": _text(item, "base_url"),
            "default_model": _text(item, "default_model"),
            "timeout_s": max(0.0, timeout_s)}
    api_key = _text(item, "api_key")
    row = await _find(db, ModelProvider, item)
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        if api_key:       # a secret-less export keeps the key stored locally
            row.api_key = seal(api_key)
        return "updated", row.id
    provider = ModelProvider(id=item.get("id") or new_id(), api_key=seal(api_key), **data)
    db.add(provider)
    await db.flush()
    return "created", provider.id


async def _import_chat_prompts(db, item, on_match, id_map):
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a prompt needs a name")
    project_id = await _ref(db, id_map, "projects", Project, item.get("project_id"))
    data = {"name": name, "description": _text(item, "description"),
            "body": _text(item, "body"),
            "position": _number(item, "position", 0),
            "project_id": project_id}
    # prompts are scoped: the same name can live globally and per project,
    # so the natural key is name + scope, not the name alone
    row = None
    old_id = str(item.get("id") or "")
    if old_id:
        row = await db.get(ChatPrompt, old_id)
    if row is None:
        stmt = sa.select(ChatPrompt).where(ChatPrompt.name == name)
        stmt = stmt.where(ChatPrompt.project_id == project_id) if project_id \
            else stmt.where(ChatPrompt.project_id.is_(None))
        row = (await db.execute(stmt)).scalars().first()
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        for key, value in data.items():
            setattr(row, key, value)
        return "updated", row.id
    prompt = ChatPrompt(id=item.get("id") or new_id(), **data)
    db.add(prompt)
    await db.flush()
    return "created", prompt.id


async def _import_settings(db, item, on_match, id_map):
    key = _text(item, "key").strip()
    if not key:
        raise TransferError("a setting needs a key")
    if key == this_computer.KEY:            # folders and permissions of another computer
        return "skipped", key
    row = await db.get(AppSetting, key)
    if row is not None:
        if on_match == "skip":
            return "skipped", key
        row.value = _addresses(key, item.get("value"), _stored_address(row.value))
        return "updated", key
    db.add(AppSetting(key=key, value=_addresses(key, item.get("value"), _stored_address(None))))
    await db.flush()
    return "created", key


async def _import_tags(db, item, on_match, id_map):
    """A tag definition — matched by name (case-insensitive), so a tag renamed
    in the source still lands on the same tag in the target."""
    name = _text(item, "name").strip()
    if not name:
        raise TransferError("a tag needs a name")
    color = _text(item, "color")
    if not color.startswith("#") or len(color) != 7:
        color = "#6366f1"
    old_id = str(item.get("id") or "")
    row = None
    if old_id:
        row = await db.get(Tag, old_id)
    if row is None:
        row = (await db.execute(
            sa.select(Tag).where(sa.func.lower(Tag.name) == name.lower()))).scalars().first()
    if row is not None:
        if on_match == "skip":
            return "skipped", row.id
        row.name = name
        row.color = color
        return "updated", row.id
    tag = Tag(id=old_id or new_id(), name=name, color=color)
    db.add(tag)
    await db.flush()
    return "created", tag.id


async def _import_entity_tags(db, item, on_match, id_map):
    """One tag assignment, remapped to the imported entity and tag ids.

    Both endpoints are looked up through the id map: the entity must have been
    imported (or already existed) and the tag must exist. Anything that dangles
    is skipped — a backup that references an entity the target does not have
    simply drops that assignment rather than failing the whole import.
    """
    entity_type = _text(item, "entity_type")
    entity_id = _text(item, "entity_id")
    tag_id = _text(item, "tag_id")
    if not entity_type or not entity_id or not tag_id:
        raise TransferError("a tag assignment needs entity_type, entity_id and tag_id")
    if entity_type not in _ENTITY_TYPE_TO_SECTION:
        # Sessions, chats and runs are history — not carried by the backup.
        raise TransferError(f"unknown taggable entity type: {entity_type}")
    # Map the public entity type to the section whose id_map holds its rows.
    section = _entity_type_section(entity_type)
    new_entity_id = _remap(id_map, section, entity_id) if section else entity_id
    new_tag_id = _remap(id_map, "tags", tag_id)
    if not new_entity_id or not new_tag_id:
        return "skipped", ""
    # Only keep the assignment when both sides resolved to a real row.
    if section and not await db.get(_ENTITY_MODEL[entity_type], new_entity_id):
        return "skipped", ""
    if not await db.get(Tag, new_tag_id):
        return "skipped", ""
    exists = (await db.execute(sa.select(EntityTag).where(
        EntityTag.entity_type == entity_type,
        EntityTag.entity_id == new_entity_id,
        EntityTag.tag_id == new_tag_id))).scalars().first()
    if exists:
        return "skipped", ""
    db.add(EntityTag(entity_type=entity_type, entity_id=new_entity_id, tag_id=new_tag_id))
    await db.flush()
    return "created", ""


# section name -> the public entity type its rows carry (for tag remapping)
_ENTITY_TYPE_TO_SECTION = {
    "project": "projects", "machine": "runners", "agent": "agents",
    "command": "commands", "flow": "flows", "group": "node_groups",
    "plan": "flow_chains", "provider": "model_providers", "prompt": "chat_prompts",
}
_ENTITY_MODEL = {
    "project": Project, "machine": Runner, "agent": Agent, "command": CommandDef,
    "flow": Flow, "group": GroupTemplate, "plan": FlowChain,
    "provider": ModelProvider, "prompt": ChatPrompt,
}


def _entity_type_section(entity_type: str) -> str | None:
    return _ENTITY_TYPE_TO_SECTION.get(entity_type)


_IMPORTERS = {
    "tags": _import_tags,
    "projects": _import_projects,
    "runners": _import_runners,
    "env_sets": _import_env_sets,
    "agents": _import_agents,
    "commands": _import_commands,
    "flows": _import_flows,
    "node_groups": _import_node_groups,
    "triggers": _import_triggers,
    "flow_chains": _import_flow_chains,
    "model_providers": _import_model_providers,
    "chat_prompts": _import_chat_prompts,
    "settings": _import_settings,
    "entity_tags": _import_entity_tags,
}


# --------------------------------------------------------------------------- #
#  Counts (the export form lists the sections with their sizes)
# --------------------------------------------------------------------------- #
async def section_counts(db: AsyncSession) -> dict[str, int]:
    models = {"tags": Tag, "projects": Project, "runners": Runner, "env_sets": EnvSet,
              "agents": Agent, "commands": CommandDef, "flows": Flow, "triggers": Trigger,
              "flow_chains": FlowChain, "model_providers": ModelProvider,
              "chat_prompts": ChatPrompt, "settings": AppSetting}
    out: dict[str, int] = {}
    for name, model in models.items():
        query = sa.select(sa.func.count()).select_from(model)
        if model is AppSetting:
            query = query.where(AppSetting.key != this_computer.KEY)
        out[name] = (await db.execute(query)).scalar_one()
    return out
