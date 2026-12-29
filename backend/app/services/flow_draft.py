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
from ..models import Agent, CommandDef, EntityMark, EnvSet, EnvVar, Flow, Project, Runner, SharedMap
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


def _shown(model, entity_type: str):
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
        .where(_in_scope(CommandDef.project_id, scope, project_id), _shown(CommandDef, "command"))
        .order_by(CommandDef.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "commands")
    flows = _capped((await db.execute(
        sa.select(Flow)
        .where(_in_scope(Flow.project_id, scope, project_id), _shown(Flow, "flow"))
        .order_by(Flow.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "flows")
    # Revoked machines are not catalog material: their secret is destroyed
    # and they cannot connect until they get a new one (the Machines tab shelves them apart,
    # and the agent/command forms never offer them). Offline machines stay
    # listed — a draft may legitimately target a machine that comes back —
    # but with their status attached so the model prefers online ones.
    runners = _capped((await db.execute(
        sa.select(Runner).where(Runner.revoked_at.is_(None), _shown(Runner, "machine"))
        .order_by(Runner.name)
        .limit(MAX_CATALOG_ITEMS + 1))).scalars().all(), "runners")
    live_runners = hub.snapshot()
    env_sets = _capped((await db.execute(
        sa.select(EnvSet).where(_shown(EnvSet, "env")).order_by(EnvSet.name)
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
    truncated_kinds = [kind for kind, cut in (cat.get("truncated") or {}).items() if cut]
    lines = [
        f'<flow-draft target="{scope}"'
        + (f' project-id="{cat["project_id"]}"' if scope == "project" and cat["project_id"] else "")
        + ">",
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
        "- Templates: run data as `{{ inputs.<name> }}`; an earlier node's result "
        "as `{{ nodes.<key>.output.<field> }}`. `output_schema` is REQUIRED on "
        "an agent node whenever a later node consumes its result — the consumer "
        "names fields the schema must declare.",
        '- Edges are {"from": key, "to": key, "condition": ...} with condition one of '
        '"always", "on_success", "on_failure" — set it explicitly on every edge.',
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
        "Self-check before sending: every edge endpoint is an existing node key; "
        "every cycle passes a conditional/decision edge and its nodes have "
        "max_iterations; every agent step has agent_id from the catalog or "
        "agent_key from definitions and a non-empty prompt; every script step has "
        "command_id/command_key or an inline command; every decision has cases "
        "and a \"default\" edge; every consumed result has an output_schema on "
        "its producer; every `{{ inputs.* }}` is declared in \"inputs\"; labels "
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


def repair_section(problems: list[str], *, round_no: int = 1, max_rounds: int = 3) -> str:
    """The repair-loop prompt: structured problems back to the model.

    Sent as a follow-up draft turn after a draft fails validation. The model
    must return the complete corrected draft (never a diff), keeping every
    part that was already right.
    """
    listed = "\n".join(f"- {p}" for p in problems) or "- (no details)"
    return (
        "<flow-draft-repair>\n"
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
