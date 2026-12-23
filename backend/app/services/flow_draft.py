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

from ..models import Agent, CommandDef, Flow, Project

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
    return {
        "scope": scope,
        "project_id": project_id if scope == "project" else None,
        "agents": [{
            "id": a.id, "name": a.name, "description": _short(a.description, _MAX_DESCRIPTION),
            "engine": a.engine, "model": a.model or "",
            "capabilities": sorted((a.capabilities or {}).keys()),
            "project_id": a.project_id,
        } for a in agents],
        "commands": [{
            "id": c.id, "name": c.name, "description": _short(c.description, _MAX_DESCRIPTION),
            "command": _short(c.command, _MAX_COMMAND), "project_id": c.project_id,
        } for c in commands],
        "flows": [{"id": f.id, "name": f.name, "project_id": f.project_id} for f in flows],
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
        "Draft-flow mode is on: the user wants a finished flow definition out of this "
        "conversation, built from the catalog below.",
        scope_policy + ".",
        "",
        "Reply with your plan in prose first, then exactly one fenced block tagged "
        "`flow-draft` holding the complete JSON draft (every time — never a diff "
        "against an earlier draft):",
        "",
        '{"name": "...", "description": "...", "scope": "' + scope + '", '
        '"nodes": [...], "edges": [...]}',
        "",
        "Rules for the JSON:",
        "- Use ONLY ids copied from the catalog below; never invent an id. If a needed "
        "capability is missing, say so in the prose and substitute a script or "
        "approval node instead.",
        '- Node kinds: "agent" (agent_id + a concrete prompt template), "script" '
        "(command_id, or an explicit command), \"approval\" (message), \"subflow\" "
        "(flow_id). One node = one responsibility; prompts name the exact work.",
        "- Templates: run data as `{{ inputs.<name> }}`; an earlier node's result as "
        "`{{ nodes.<key>.output.<field> }}`. Give an agent node an `output_schema` "
        "whenever a later node consumes its result.",
        '- Edges are {"from": key, "to": key, "condition": ...} with condition one of '
        '"always", "on_success", "on_failure" — set it explicitly on every edge.',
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
        "Reminder: prose plan first, then ONE ```flow-draft block with the complete "
        "draft. Print the draft in your reply — do not create or edit files for it; "
        "the chat builds the flow from your reply text. If the goal is clear enough, "
        "draft it now instead of asking clarifying questions, and note your "
        "assumptions in the prose.",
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
