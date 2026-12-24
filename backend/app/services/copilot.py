"""Copilot: a bare model (provider chat machinery) helping while you work.

The user picks one provider + model in Settings; every copilot feature —
rewriting instructions, explanations, summaries, flow-node prompts, flow
drafts — is a short one-shot completion through the same streaming plumbing
provider chats use (`stream_chat_events`), just without a stored conversation.
Everything is display/help only: nothing here writes to sessions, chats or
flows except what the user explicitly applies in the UI.
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

from ..models import AppSetting, ModelProvider
from . import flow_draft
from .model_providers import EFFORTS, stream_chat_events

KEY = "copilot"

_BASE = ("You are Copilot, a built-in assistant inside Agent Orchestrator. "
         "Be concise and concrete. Answer in the language of the user's "
         "input unless the task says otherwise.")

# One instruction per feature kind (the system suffix); the user message
# carries only the data for this call.
INSTRUCTIONS = {
    "rewrite": (
        "Rewrite the user's instruction so an autonomous coding agent can "
        "execute it without asking follow-up questions: clear goal, keep all "
        "context, facts and constraints, add concrete steps and acceptance "
        "criteria only where the original implies them. Output ONLY the "
        "rewritten instruction — no preamble, no commentary."),
    "expand": (
        "Expand the user's terse request into a complete task brief in "
        "Markdown with the sections Goal, Context, Steps and Acceptance "
        "criteria. Infer only obvious details and mark guesses with "
        "[assumption]. Output ONLY the brief."),
    "translate": (
        "Translate the text: if it is mostly Polish, translate to English; "
        "otherwise translate to Polish. Preserve formatting, code, names and "
        "identifiers. Output ONLY the translation."),
    "explain": (
        "Explain this agent turn to the developer who asked for it: what was "
        "done, what the result means, anything surprising or risky. Plain "
        "language, no fluff. Short Markdown is fine."),
    "tasks": (
        "Extract the concrete next steps from this exchange as a checklist. "
        "Output ONLY lines starting with '- ' (at most 7), each a short "
        "imperative step the developer could ask for next. No commentary."),
    "summarize": (
        "Summarize this coding-agent conversation into a compact brief a "
        "fresh agent could continue from: the goal, decisions made, what is "
        "done, what remains, key files and commands. Markdown, at most "
        "~300 words."),
    "node_prompt": (
        "Write the prompt for one step of a flow. Produce a complete, "
        "self-contained prompt for the agent executing this step: state the "
        "goal, the inputs it may use (referenced as {{ inputs.name }} or "
        "{{ nodes.<key>.output... }} when the context suggests them) and a "
        "clear done-criterion. Output ONLY the prompt text."),
    "node_review": (
        "Review this flow-step prompt: name its strengths, risks and anything "
        "missing (above all a verifiable done-criterion). Then output the "
        "improved prompt between <<IMPROVED>> and <<END>> markers."),
    "draft_flow": (
        "You design flows for Agent Orchestrator. Reply with ONLY one JSON "
        "object (no code fences, no commentary) shaped: "
        '{"name": str, "description": str, '
        '"nodes": [{"key": str, "kind": "agent"|"script"|"approval", '
        '"label": str, "agent_key": str (exact catalog agent NAME) or '
        '"command_key": str (exact catalog command NAME), "prompt": str, '
        '"message": str (approval nodes)}], '
        '"edges": [{"from": str, "to": str, "condition": '
        '"always"|"on_success"|"on_failure"}], '
        '"definitions": {"agents": [{"key","name","engine"?,"prompt"?}], '
        '"commands": [{"key","name","command"}], "maps": []}}. '
        "Use catalog entries by their *_key names whenever they fit; put "
        "only genuinely new agents/commands into definitions. Prefer 2-6 "
        "nodes. Keys are short snake_case."),
    "name": (
        "Suggest ONE short name (at most 6 words, no quotes, no trailing "
        "period) for the thing described. Output ONLY the name."),
    "description": (
        "Write a short description (2-4 sentences, plain text) of the flow "
        "described by its name and steps: what it does and when to run it. "
        "Output ONLY the description."),
    "title": (
        "Suggest ONE short chat title (at most 8 words, no quotes) for this "
        "exchange. Output ONLY the title."),
    "next": (
        "Suggest up to 3 concrete follow-up messages the developer could "
        "send next. Output ONLY lines starting with '- ', each a "
        "ready-to-send short instruction. No commentary."),
    "error_help": (
        "This agent turn failed. Output exactly:\n"
        "EXPLANATION:\n"
        "<2-3 sentences: the likely cause, in plain language>\n"
        "FIXED_PROMPT:\n"
        "<the original instruction rewritten so the failure is avoided>"),
    "add_step": (
        "You add ONE step to a flow in Agent Orchestrator. The user "
        "describes what the step should do; you pick the agent or command "
        "for it from the catalog (reference it by exact NAME via agent_key "
        "/ command_key), or propose a new definition only when nothing in "
        "the catalog fits. Reply with ONLY one JSON object (no fences): "
        '{"kind": "agent"|"script", "label": short step label, '
        '"agent_key": exact catalog agent name or null, '
        '"command_key": exact catalog command name or null, '
        '"prompt": the step instruction for the agent (goal, inputs as '
        "{{ inputs.x }} when relevant, a verifiable done criterion; empty "
        'for script steps), "definition": null or '
        '{"type": "agent", "name": str, "engine": one catalog engine, '
        '"system_prompt": str, "description": str} or '
        '{"type": "command", "name": str, "command": str, '
        '"timeout_s": int, "description": str}}. '
        "Prefer catalog entries over definitions."),
}


class CopilotNotConfigured(Exception):
    """No usable copilot provider/model in Settings (route answers 409)."""


class CopilotBadRequest(Exception):
    """Unknown kind or missing input for a kind (route answers 400)."""


# Every copilot feature has its own Settings toggle; absent keys default
# to on (the toggles only bite once the user switches something off).
FEATURE_KEYS = (
    "rewrite", "expand", "translate",
    "explain", "tasks", "summarize",
    "auto_titles", "explain_errors", "suggest_next",
    "draft_flow", "add_step", "node_prompt", "node_review",
    "names", "description",
)


async def get_settings(db) -> dict:
    """The saved copilot choices, normalized: every feature toggle defaults
    to on once a provider+model is picked (keys absent = on)."""
    row = await db.get(AppSetting, KEY)
    v = (row.value or {}) if row else {}
    settings = {
        "provider_id": v.get("provider_id") or None,
        "model": v.get("model") or "",
        "system_prompt": v.get("system_prompt") or "",
        "effort": v.get("effort") or "",
    }
    for key in FEATURE_KEYS:
        settings[key] = v.get(key) is not False
    return settings


async def set_settings(db, values: dict) -> dict:
    row = await db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={})
        db.add(row)
    row.value = dict(values)
    await db.flush()
    return await get_settings(db)


def validate_effort(effort: str) -> None:
    if effort and effort not in EFFORTS:
        raise CopilotBadRequest(f"unknown effort level: {effort!r}")


async def _resolve(db, settings: dict):
    """(detached provider view, model) or CopilotNotConfigured."""
    if not settings["provider_id"]:
        raise CopilotNotConfigured(
            "Copilot is not configured — pick a provider and model in "
            "Settings → Copilot first")
    provider = await db.get(ModelProvider, settings["provider_id"])
    if provider is None:
        raise CopilotNotConfigured(
            "The copilot provider no longer exists — pick another in "
            "Settings → Copilot")
    if not settings["model"]:
        raise CopilotNotConfigured(
            "Copilot has no model — choose one in Settings → Copilot")
    view = SimpleNamespace(
        id=provider.id, kind=provider.kind, name=provider.name,
        base_url=provider.base_url, api_key=provider.api_key,
        timeout_s=provider.timeout_s, default_model=provider.default_model)
    return view, settings["model"]


def _need(data: dict, *fields: str) -> None:
    for field in fields:
        if not str(data.get(field) or "").strip():
            raise CopilotBadRequest(f"missing required input: {field}")


def _user_text(kind: str, data: dict) -> str:
    if kind in ("rewrite", "expand", "translate", "summarize"):
        _need(data, "text")
        return str(data["text"])
    if kind in ("explain", "tasks"):
        _need(data, "prompt")
        parts = [f"Instruction:\n{data['prompt']}"]
        if data.get("answer"):
            parts.append(f"\nAnswer:\n{data['answer']}")
        if kind == "explain":
            parts.append(f"\nStatus: {data.get('status') or 'succeeded'}")
            if data.get("error"):
                parts.append(f"Error: {data['error']}")
        return "\n".join(parts)
    if kind in ("title", "next", "error_help"):
        _need(data, "prompt")
        parts = [f"Instruction:\n{data['prompt']}"]
        if data.get("answer"):
            parts.append(f"\nAnswer:\n{data['answer']}")
        if data.get("error"):
            parts.append(f"\nError: {data['error']}")
        return "\n".join(parts)
    if kind == "node_prompt":
        _need(data, "intent")
        ctx = {k: data[k] for k in ("intent", "agent", "label", "upstream",
                                    "downstream") if data.get(k)}
        return json.dumps(ctx, ensure_ascii=False)
    if kind == "node_review":
        _need(data, "prompt")
        ctx = {k: data[k] for k in ("prompt", "agent", "label") if data.get(k)}
        return json.dumps(ctx, ensure_ascii=False)
    if kind in ("name", "description"):
        _need(data, "text")
        return str(data["text"])
    raise CopilotBadRequest(f"unknown copilot kind: {kind!r}")


async def build_messages(db, kind: str, data: dict, settings: dict) -> list[dict]:
    if kind not in INSTRUCTIONS:
        raise CopilotBadRequest(f"unknown copilot kind: {kind!r}")
    system = _BASE
    if settings["system_prompt"].strip():
        system += f"\n\n{settings['system_prompt'].strip()}"
    system += f"\n\n{INSTRUCTIONS[kind]}"
    if kind in ("draft_flow", "add_step"):
        _need(data, "goal" if kind == "draft_flow" else "text")
        scope = data.get("scope") or "global"
        if scope not in ("global", "project"):
            raise CopilotBadRequest("scope must be 'project' or 'global'")
        project_id = data.get("project_id") or None
        if scope == "project" and not project_id:
            raise CopilotBadRequest("project_id is required for a project draft")
        cat = await flow_draft.catalog(db, scope=scope, project_id=project_id)
        if kind == "add_step":
            agents = [{"name": a["name"], "engine": a["engine"],
                       "description": a.get("description") or ""}
                      for a in cat.get("agents") or []]
            commands = [{"name": c["name"],
                         "command": (c.get("command") or "")[:160],
                         "description": c.get("description") or ""}
                        for c in cat.get("commands") or []]
            payload = {"agents": agents, "commands": commands,
                       "engines": cat.get("engines") or []}
            nodes = data.get("nodes") or []
            user = (f"What the new step should do:\n{data['text']}\n\n"
                    f"Existing steps in this flow:\n"
                    f"{json.dumps(nodes, ensure_ascii=False)[:2000]}\n\n"
                    f"Catalog (reference by exact NAME):\n"
                    f"{json.dumps(payload, ensure_ascii=False)}")
        else:
            slim = {k: [{"id": r["id"], "name": r["name"]} for r in cat.get(k) or []]
                    for k in ("agents", "commands", "flows")}
            user = (f"Goal:\n{data['goal']}\n\nCatalog (reference agents/commands "
                    f"by their NAME via agent_key/command_key):\n"
                    f"{json.dumps(slim, ensure_ascii=False)}")
    else:
        user = _user_text(kind, data)
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


async def stream_events(db, kind: str, data: dict):
    """Yield one copilot call's events in the SSE wire shape the frontend
    understands: the provider stream's `text` becomes `delta`."""
    settings = await get_settings(db)
    provider, model = await _resolve(db, settings)
    messages = await build_messages(db, kind, data, settings)
    async for event in stream_chat_events(provider, model, messages,
                                          effort=settings["effort"]):
        if event["type"] == "text":
            yield {"type": "delta", "text": event["text"]}
        else:
            yield event


async def complete_text(db, kind: str, data: dict) -> str:
    """One copilot call, collected (thinking deltas dropped)."""
    parts: list[str] = []
    async for event in stream_events(db, kind, data):
        if event["type"] == "delta":
            parts.append(event["text"])
    return "".join(parts).strip()


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip().strip("\"'“”")
        if line:
            return line
    return ""


def _list_items(text: str) -> list[str]:
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^[-•*]\s*(.+)$", line)
        if m:
            items.append(m.group(1).strip())
    return items


def parse_result(kind: str, text: str) -> dict:
    """Shape a collected reply for the structured (complete) kinds."""
    if kind == "title":
        return {"title": _first_line(text)[:200]}
    if kind == "name":
        return {"name": _first_line(text)[:120]}
    if kind == "description":
        return {"description": text.strip()[:1000]}
    if kind == "add_step":
        step = None
        try:
            cleaned = text.replace("```json", "").replace("```", "").strip()
            step = json.loads(cleaned[cleaned.index("{"):cleaned.rindex("}") + 1])
        except (ValueError, json.JSONDecodeError):
            step = None
        return {"step": step, "text": text}
    if kind == "next":
        items = _list_items(text)
        if not items:
            items = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return {"items": items[:3]}
    if kind == "error_help":
        m = re.search(r"EXPLANATION:\s*(.*?)\s*FIXED_PROMPT:\s*(.*)",
                      text, re.S)
        if m:
            return {"explanation": m.group(1).strip(),
                    "fixed_prompt": m.group(2).strip()}
        return {"explanation": text.strip(), "fixed_prompt": ""}
    return {"text": text}
