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

import sqlalchemy as sa

from ..engines.base import PERMISSION_PRESETS
from ..engines.registry import engine_names
from ..models import Agent, CommandDef, EnvSet, EnvVar, Flow, Project, Runner, SharedMap
from ..runners.hub import hub

MAX_CATALOG_ITEMS = 80        # per kind; the section rides in every draft turn
_MAX_DESCRIPTION = 200
_MAX_COMMAND = 400


def _short(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _in_scope(column, scope: str, project_id: str | None):
    if scope == "global":
        return column.is_(None)
    return sa.or_(column.is_(None), column == project_id)


async def catalog(db, *, scope: str, project_id: str | None = None) -> dict:
    """The members a draft of this target scope may use, by kind.

    `global` = the global library only; `project` = that project's members
    plus the globals. Archived agents never appear.
    """
    scope = "project" if scope == "project" else "global"
    if scope == "project" and not project_id:
        raise ValueError("a project draft needs a project — use the session's "
                         "project or the global library")
    agents = (await db.execute(
        sa.select(Agent)
        .where(Agent.is_archived.is_(False), _in_scope(Agent.project_id, scope, project_id))
        .order_by(Agent.name)
        .limit(MAX_CATALOG_ITEMS))).scalars().all()
    commands = (await db.execute(
        sa.select(CommandDef)
        .where(_in_scope(CommandDef.project_id, scope, project_id))
        .order_by(CommandDef.name)
        .limit(MAX_CATALOG_ITEMS))).scalars().all()
    flows = (await db.execute(
        sa.select(Flow)
        .where(_in_scope(Flow.project_id, scope, project_id))
        .order_by(Flow.name)
        .limit(MAX_CATALOG_ITEMS))).scalars().all()
    # Revoked machines are not catalog material: their secret is destroyed
    # and they can never connect again (the Machines tab shelves them apart,
    # and the agent/command forms never offer them). Offline machines stay
    # listed — a draft may legitimately target a machine that comes back —
    # but with their status attached so the model prefers online ones.
    runners = (await db.execute(
        sa.select(Runner).where(Runner.revoked_at.is_(None))
        .order_by(Runner.name)
        .limit(MAX_CATALOG_ITEMS))).scalars().all()
    live_runners = hub.snapshot()
    env_sets = (await db.execute(
        sa.select(EnvSet).order_by(EnvSet.name)
        .limit(MAX_CATALOG_ITEMS))).scalars().all()
    env_keys: dict[str, list[str]] = {}
    if env_sets:
        for var in (await db.execute(
                sa.select(EnvVar)
                .where(EnvVar.env_set_id.in_([s.id for s in env_sets]))
                .order_by(EnvVar.key))).scalars().all():
            env_keys.setdefault(var.env_set_id, []).append(var.key)
    maps = (await db.execute(
        sa.select(SharedMap)
        .where(_in_scope(SharedMap.project_id, scope, project_id))
        .order_by(SharedMap.key)
        .limit(MAX_CATALOG_ITEMS))).scalars().all()
    return {
        "scope": scope,
        "project_id": project_id if scope == "project" else None,
        "maps": [{"id": m.id, "key": m.key, "path": m.path,
                  "entries": m.entries or {}, "project_id": m.project_id}
                 for m in maps],
        "agents": [{
            "id": a.id, "name": a.name, "description": _short(a.description, _MAX_DESCRIPTION),
            "engine": a.engine, "model": a.model or "",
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


def catalog_section(cat: dict) -> str:
    """The prompt section for one draft turn: rules first, then the catalog."""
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
    lines = [
        f'<flow-draft target="{scope}"'
        + (f' project-id="{cat["project_id"]}"' if scope == "project" and cat["project_id"] else "")
        + ">",
        "Draft-flow mode is on: this turn's ONLY deliverable is a finished flow "
        "draft drawn in your reply, built from the catalog below. A reply without "
        "the complete block is a failed turn: do not ask clarifying questions, do "
        "not promise the draft later, and do not write it to a file instead.",
        scope_policy + ".",
        "",
        "Reply shape: ONE short plan line — \"Plan: step1 -> step2 -> step3\" with "
        "the steps numbered — then exactly one fenced block tagged `flow-draft` "
        "holding the complete JSON draft (every time — never a diff against an "
        "earlier draft), then at most 2-3 sentences of assumptions. Example shape "
        "(copy the structure, fill your content):",
        "",
        "```flow-draft",
        '{"name": "...", "description": "...", "scope": "' + scope + '",',
        ' "nodes": [{"key": "s1", "kind": "agent", "label": "Scan", '
        '"agent_key": "scanner", "prompt": "Scan {{ inputs.target }}"}, '
        '{"key": "s2", "kind": "script", "label": "Probe", '
        '"command": "curl -I {{ inputs.target }}"}],',
        ' "edges": [{"from": "s1", "to": "s2", "condition": "on_success"}],',
        ' "definitions": {"agents": [{"key": "scanner", "name": "Scanner", '
        '"engine": "claude", "map_keys": ["files"]}], "commands": [],',
        '  "maps": [{"key": "files", "path": "maps/files.md", '
        '"entries": {"STATUS": "status.md"}}]}}',
        "```",
        "",
        "Rules for the JSON:",
        "- Use ONLY ids copied from the catalog below, or keys from your own "
        "\"definitions\" block; never invent an id. Propose a definition only for a "
        "real gap (a missing agent, command or shared map) — say so in the assumptions "
        "after the block.",
        '- Node kinds: "agent" (agent_id + a concrete prompt template), "script" '
        "(command_id, or an explicit command), \"approval\" (message), \"subflow\" "
        "(flow_id), \"decision\" (cases [{label, when}] — routes by an earlier node's "
        "output). One node = one responsibility; prompts name the exact work.",
        "- Templates: run data as `{{ inputs.<name> }}`; an earlier node's result as "
        "`{{ nodes.<key>.output.<field> }}`. Give an agent node an `output_schema` "
        "whenever a later node consumes its result.",
        '- Edges are {"from": key, "to": key, "condition": ...} with condition one of '
        '"always", "on_success", "on_failure" — set it explicitly on every edge.',
        "- Branching: a \"decision\" node routes by output — {\"key\": \"gate\", \"kind\": "
        "\"decision\", \"cases\": [{\"label\": \"clean\", \"when\": \"nodes.scan.output.critical "
        "== 0\"}, {\"label\": \"fix\", \"when\": \"nodes.scan.output.critical > 0\"}]}. Its "
        "outgoing edges carry \"condition\": \"clean\" / \"fix\" (or \"default\" when no "
        "case matches). Plain edges may also carry a custom condition expression "
        "over nodes.<key>.output / inputs instead of always/on_success/on_failure.",
        "- The graph is a DAG by default: number steps in your plan line (1..N); "
        "edges go from lower to higher numbers. A cycle is allowed ONLY through a "
        "conditional edge or a decision branch (fix -> re-test -> decision -> back "
        "to fix), and every node in the cycle needs \"max_iterations\" (default 10) "
        "so the loop is guaranteed to stop.",
        "Self-check before sending: every edge endpoint is an existing node key; "
        "every cycle passes a conditional/decision edge and its nodes have "
        "max_iterations; every agent step has agent_id from the catalog or "
        "agent_key from definitions; every script step has command_id/command_key "
        "or an inline command; prompts are non-empty.",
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


async def section_for_session(db, session, scope: str,
                              project_id: str | None = None) -> str:
    """The section for one queued turn.

    The target project is the caller's choice (`project_id`, from the composer
    dropdown — any project, also from a global chat) or, when omitted, the
    session's own project.
    """
    scope = "project" if scope == "project" else "global"
    target_pid = None
    if scope == "project":
        target_pid = project_id or session.project_id
        if not target_pid:
            raise ValueError("a project draft needs a target project — pick one "
                             "in the Draft flow dropdown")
        if await db.get(Project, target_pid) is None:
            raise ValueError("the draft target project does not exist")
    cat = await catalog(db, scope=scope, project_id=target_pid)
    return catalog_section(cat)
