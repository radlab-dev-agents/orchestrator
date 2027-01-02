"""Helper: a bare model (provider chat machinery) helping while you work.

The user picks one provider + model in Settings; every helper feature —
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

from ..flows.templates import RESERVED_CONDITIONS, validate_condition
from ..models import AppSetting, ModelProvider
from . import flow_draft, secretbox
from .model_providers import EFFORTS, stream_chat_events

KEY = "helper"
LEGACY_KEY = "copilot"   # the helper's settings key before the rename

_BASE = ("You are Helper, a built-in helper inside Syqenza. "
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
    "merge_resolve": (
        "A git merge stopped on conflicts in one file. You get what each side "
        "was made FOR (the goal, the tasks, commits) and every conflict: BASE "
        "(before both), OURS, THEIRS and the lines around it. Decide each "
        "conflict by purpose, not by text: the result must do what both sides "
        "were after. Two additions in one place usually both stay; when one "
        "side replaced what the other changed, carry the change over into the "
        "new form. Never drop a side's work silently, never repeat the lines "
        "around the conflict, keep the indentation. What the user wants comes "
        "before everything else. Only when the purposes truly exclude each "
        "other, decide `ask`.\n"
        "Answer for EVERY conflict, with the same number, in exactly this form "
        "and with nothing else:\n"
        "=== CONFLICT 1 ===\n"
        "DECISION: merge (or: ask)\n"
        "WHY: one plain sentence — what stays and why; for `ask`, what has to "
        "be chosen\n"
        "RESULT:\n"
        "the lines that replace this conflict, without markers or fences (left "
        "out for `ask`)\n"
        "=== END 1 ==="),
    "merge_explain": (
        "A git merge stopped on conflicts in one file. Explain it to the "
        "developer who has to decide. You get what each side was made FOR and "
        "every conflict with the lines around it. Short Markdown with three "
        "headings: why it stopped (say whether the two sides really disagree or "
        "only touch the same lines), what each side wanted (by purpose, in terms "
        "of the product and not only of the code), and what you would do, with "
        "the risk to check afterwards. Do not write the merged code."),
    "draft_flow": (
        "You design flows for Syqenza, under the same contract as "
        "the Draft-flow chat mode. Reply with ONLY one JSON object (no code "
        "fences, no commentary) shaped: "
        '{"name": str, "description": str, "scope": "global"|"project", '
        '"target_branch": str, "max_cost_usd": number, '
        '"inputs": [{"name": str, "description": str}], '
        '"nodes": [{"key": str, "kind": "agent"|"script"|"approval"|'
        '"subflow"|"decision"|"foreach"|"pull_request"|"note", "label": str, '
        '"agent_id": str (exact catalog agent ID) or "agent_key": str '
        '(a key in your own definitions.agents), '
        '"command_id": str (exact catalog command ID) or "command_key": str '
        '(a key in your own definitions.commands), "prompt": str, '
        '"message": str (approval nodes), "note": str (note nodes), '
        '"flow_id": str (subflow/foreach), "items": str (foreach), '
        '"max_parallel": int (foreach, 1-10), "max_items": int (foreach), '
        '"cases": [{"label": str, "when": str}] (decision), '
        '"until": str (agent nodes: a shell command such as the tests; while it '
        'fails the agent gets its output and tries again), "until_tries": int, '
        '"max_iterations": int (every node in a cycle), '
        '"output_schema": object (REQUIRED on an agent node whose result '
        'another node consumes), "effort": str (node effort level), '
        '"join": "all"|"any", "isolate": bool, '
        '"rivals": [str] (at most 3 more catalog agent IDs doing the same '
        'task), "timeout_s": int, "map_keys": [str] (shared-map keys)}], '
        '"edges": [{"from": str, "to": str, "condition": '
        '"always"|"on_success"|"on_failure" or a decision case label or '
        '"default"}], '
        '"groups": [{"id": str, "name": str, "nodes": [str]}], '
        '"definitions": {"agents": [DraftAgentIn items — see below], '
        '"commands": [DraftCommandIn items — see below], '
        '"maps": [DraftMapIn items — see below]}}. '
        "definitions.agents items align exactly with DraftAgentIn: "
        '{"key": str, "name": str, "description": str, "emoji": str, '
        '"color": str, "engine": str, "model": str, "effort": str, '
        '"system_prompt": str, "skill_prompt": str, "working_dir": str, '
        '"permission_preset": str, "isolate_worktree": bool, '
        '"max_turns": int, "max_budget_usd": number|null, '
        '"turn_timeout_s": int, "concurrency_limit": int, '
        '"engine_opts": object, "env_set_ids": [str] (existing catalog env '
        'sets), "env_sets": [{"name": str, "vars": [{"key": str, '
        '"value": str}]}], "auto_env": bool, "runner_id": str|null, '
        '"approval_bridge": bool, "capabilities": object, '
        '"files": [{"path": str, "content": str}], "map_keys": [str], '
        '"attach_maps": bool}. Use system_prompt for the agent\'s enduring '
        'role (not this step\'s task); put this step\'s task in the node\'s '
        'prompt. definitions.commands items align with DraftCommandIn: '
        '{"key": str, "name": str, "description": str, "command": str, '
        '"timeout_s": int, "runner_id": str|null}. definitions.maps items '
        'align with DraftMapIn: {"key": str, "path": str, "content": str, '
        '"entries": {str: str}} — new maps only; a key already in the '
        'catalog resolves to the stored map. '
        "Reference catalog members by their exact IDs (agent_id / "
        "command_id / flow_id); use agent_key/command_key only for members "
        "you propose in definitions. The catalog in the user message carries "
        "each member's description, engine/model, capabilities and runner, "
        "so pick by fit, not by name alone. Pick the shape first — chain, "
        "branching (independent steps get NO edge between them), decision "
        "(cases + a 'default' edge), fix until it passes (ONE agent node with "
        "\"until\", never a drawn loop for that), repair loop across several "
        "agents (conditional way back, max_iterations on every loop node), fan-out (foreach), note — and "
        "draw that shape. Labels are 2-5 words, verb + object; keys are "
        "snake_case verb_object. Declare every {{ inputs.* }} in \"inputs\". "
        "pull_request pushes the branch of the run and opens a pull request. "
        "approval gates destructive/external/costly steps; decision only "
        "routes on data. Aim for 2-6 nodes when the goal fits, more only "
        "when the work really needs it."),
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
        "You add ONE step to a flow in Syqenza. The user "
        "describes what the step should do, in Polish or English. Choose "
        "the ONE kind that matches the intent: \"agent\" (an existing "
        "catalog agent, or a NEW specialized agent definition only when "
        "the user explicitly asks for a dedicated/specialist agent or no "
        "catalog agent fits — say why in create_reason), \"script\" (a "
        "deterministic shell operation: a catalog command_id, a new "
        "command definition for a named/reusable command, or an inline "
        "command for a one-off), \"decision\" (routing by an earlier "
        "node's output: cases [{label, when}] — labels are short slugs, "
        "never default/always/on_success/on_failure; when references "
        "only existing node keys), \"approval\" (a human must approve — "
        "NOT a decision), \"note\" (documentation for humans, verbatim "
        "text, never executed), \"subflow\" (run a catalog flow as this "
        "step), \"pull_request\" (push the changes of the run and open a "
        "pull request; message is its title) or \"foreach\" (run a catalog "
        "flow once per item of items, with max_parallel 1-10). If a kind hint is given it is "
        "locked: obey it even if another kind seems plausible. Respect "
        "the preference: \"existing\" never proposes a definition, "
        "\"new\" may propose a specialized agent/command definition, "
        "\"auto\" reuses the catalog first. Reference catalog entries by "
        "their exact ID (agent_id / command_id / flow_id copied from "
        "the catalog below) — never invent an ID. runner_id must be a "
        "catalog runner ID or null (the local machine): revoked machines "
        "are never listed and must never be chosen; pick an ONLINE runner "
        "unless the user explicitly named that machine. For an agent step "
        "write prompt as THIS step's task (goal, {{ inputs.x }} and "
        "{{ nodes.<key>.output... }} from the context, a verifiable done "
        "criterion); a new agent's definition.system_prompt is its "
        "enduring role/specialty WITHOUT this step's inputs, its "
        "definition.name names the specialty and definition.description "
        "says when to use it. If something essential is missing (which "
        "flow, which list, which condition) or agent-vs-script is "
        "genuinely ambiguous, reply action=\"clarification_needed\" with "
        "one question instead of guessing. Reply with ONLY one JSON "
        "object (no fences): "
        '{"action": "create_step"|"clarification_needed", '
        '"kind": "agent"|"script"|"decision"|"approval"|"note"|'
        '"subflow"|"foreach"|"pull_request", "label": str, "confidence": 0..1, '
        '"rationale": str, "question": str|null, '
        '"agent_id": str|null, "command_id": str|null, '
        '"flow_id": str|null, "prompt": str, '
        '"inline_command": str|null, '
        '"definition": null|{"type":"agent","name":str,'
        '"description":str,"engine":one catalog engine,"model":str,'
        '"effort":str,"system_prompt":str,"skill_prompt":str,'
        '"permission_preset":str,"capabilities":obj,'
        '"map_keys":[existing catalog map keys],'
        '"env_set_ids":[existing env set ids]} or '
        '{"type":"command","name":str,"description":str,'
        '"command":str,"timeout_s":int,"runner_id":str|null}, '
        '"cases": [{"label":str,"when":str}], "message": str, '
        '"note": str, "items": str, "max_parallel": int, '
        '"inputs": obj, "output_schema": obj|null, '
        '"until": str|null (agent only: a shell command, e.g. the tests; the agent '
        'gets its output back and tries again until it exits with 0), '
        '"until_tries": int (at most, default 5), '
        '"connect": {"from":[node keys],"to":[node keys],'
        '"condition":str}|null, '
        '"alternatives": [{"kind":str,"agent_id":str|null,'
        '"command_id":str|null,"flow_id":str|null,"why":str}], '
        '"create_reason": str|null, "warnings": [str]}. '
        "Fill only the fields your kind needs; null the rest."),
    "commit_message": (
        "Write ONE git commit message for the change described below. "
        "Output ONLY the message: a subject line (at most 72 characters, "
        "imperative mood, no trailing period) then a blank line and a short "
        "body (what changed and why, at most 5 lines). No code fences, no "
        "preamble, no trailers — Syqenza adds its own trailers. Use the "
        "flow and step names when they help, but the subject must read "
        "like a normal human commit."),
}

# The helper's draft_flow contract is the chat draft contract: the same
# single-source JSON schema (flow_draft.FLOW_DRAFT_SCHEMA, which already
# carries join/rivals/isolate/effort and the definitions item shapes) and
# the same few-shot examples, so a helper draft and a chat draft validate
# identically. Appended here — after the dict — because both live in
# flow_draft; the prose above names the full DraftAgentIn/DraftCommandIn/
# DraftMapIn field set that the compact schema abbreviates.
INSTRUCTIONS["draft_flow"] += (
    "\n\nJSON Schema for the draft (compact — these field names are the "
    "contract):\n"
    + json.dumps(flow_draft.FLOW_DRAFT_SCHEMA, separators=(",", ":"))
    + "\n\nFew-shot examples — shape only (ids are placeholders, never copy "
    "them; use catalog ids or your own definitions):\n"
    + "\n".join(
        f"Example: {name}\n```json\n{json.dumps(example, separators=(',', ':'))}\n```"
        for name, example in getattr(flow_draft, "_FEWSHOTS", []))
    + "\n"
)


# --------------------------------------------------------------------------- #
#  Add-step-by-description: the structured proposal contract.
#
#  The model replies with one JSON object; `normalize_step_proposal` is the
#  single place that turns it into a step the canvas can preview and apply:
#  kind aliases (PL/EN vocabulary included), catalog references resolved to
#  IDs, per-kind shells for empty fields, and warnings instead of the old
#  silent fallbacks (first agent / demo engine / `git status`). It is pure —
#  no DB — so the transactional apply endpoint re-runs it against the real
#  catalog and the route for `/helper/complete` can shape replies with it.
STEP_KINDS = ("agent", "script", "decision", "approval", "note", "subflow",
              "foreach", "pull_request")

STEP_KIND_ALIASES = {
    "command": "script", "cmd": "script", "shell": "script",
    "skrypt": "script", "komenda": "script",
    "condition": "decision", "branch": "decision", "gate": "decision",
    "warunek": "decision", "decyzja": "decision",
    "human": "approval", "approve": "approval", "zatwierdzenie": "approval",
    "comment": "note", "notatka": "note", "komentarz": "note",
    "sub-flow": "subflow", "sub_flow": "subflow", "podflow": "subflow",
    "loop_each": "foreach", "fan_out": "foreach", "fan-out": "foreach",
    "foreach": "foreach", "loop": "foreach",
    "pr": "pull_request", "pull-request": "pull_request", "merge_request": "pull_request",
}

_STEP_LABELS = {"agent": "Agent", "script": "Script", "decision": "Decision",
                "approval": "Approval", "note": "Note",
                "subflow": "Sub-flow", "foreach": "Fan-out",
                "pull_request": "Pull request"}


def parse_step_json(text: str) -> dict | None:
    """The first {...} JSON object in a reply, or None (fences tolerated)."""
    try:
        cleaned = text.replace("```json", "").replace("```", "").strip()
        parsed = json.loads(cleaned[cleaned.index("{"):cleaned.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _s(value: object) -> str:
    return str(value or "").strip()


def _step_int(value: object, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _default_engine(engines: list) -> str:
    names = [str(e) for e in engines or []]
    for preferred in ("claude", "codex", "copilot", "gemini", "opencode",
                      "qwen"):
        if preferred in names:
            return preferred
    for name in names:
        if name not in ("demo", "custom"):
            return name
    return names[0] if names else "claude"


def _resolve_ref(rows: list, ref_id: object, ref_name: object, label: str,
                 warnings: list, project_id: str | None = None) -> str | None:
    """Catalog reference → ID. An exact ID wins; a name (the legacy shape, or
    a name the model put in the *_id field) resolves with the target
    project's own member first, then the global one. An unmatched ID is kept
    with a warning — the apply endpoint verifies it against the DB, so a
    preview pick from the canvas (which may sit outside the model's scoped
    catalog) is never silently dropped here."""
    rows = rows or []
    wanted_id, wanted_name = _s(ref_id), _s(ref_name)
    from_id_field = bool(wanted_id and not wanted_name)
    if wanted_id:
        for row in rows:
            if str(row.get("id") or "") == wanted_id:
                return wanted_id
        wanted_name = wanted_name or wanted_id
    if wanted_name:
        for fold in (False, True):
            hits = [r for r in rows
                    if (str(r.get("name") or "").casefold()
                        if fold else str(r.get("name") or ""))
                    == (wanted_name.casefold() if fold else wanted_name)]
            if hits:
                hits.sort(key=lambda r: (0 if project_id
                                         and r.get("project_id") == project_id
                                         else 1 if not r.get("project_id")
                                         else 2))
                return str(hits[0].get("id") or "") or None
        if from_id_field:
            warnings.append(f"unknown {label} id '{wanted_id}' — the "
                            "preview pick will be verified when the step "
                            "is added")
            return wanted_id
        warnings.append(f"no catalog {label} named '{wanted_name}' — "
                        "pick one in the preview or create a definition")
        return None
    return None


def _clean_runner_id(value: object, catalog: dict | None,
                     warnings: list) -> str | None:
    """A proposed runner_id → a usable machine ID or None (local machine).

    The catalog never lists revoked machines, so an unknown or revoked ID
    here is a model invention (or a machine revoked since the preview):
    drop it to the local machine with a warning instead of assigning a
    definition to a machine that can never run it. An offline machine is
    kept — with a warning — because the user may have named it explicitly
    and it may reconnect; the preview shows that state before confirming."""
    rid = _s(value)
    if not rid:
        return None
    rows = (catalog or {}).get("runners")
    if rows is None:
        return rid                       # no catalog to judge against
    row = next((r for r in rows if _s(r.get("id")) == rid), None)
    if row is None:                      # a name slipped into the id field?
        row = next((r for r in rows
                    if _s(r.get("name")).casefold() == rid.casefold()), None)
    if row is None:
        warnings.append(f"runner '{rid}' is not an available machine "
                        "(revoked machines are never offered) — using the "
                        "local machine instead")
        return None
    status = _s(row.get("status")).lower()
    if status == "revoked":
        warnings.append(f"runner '{row.get('name') or rid}' is revoked — "
                        "using the local machine instead")
        return None
    if status == "offline":
        warnings.append(f"runner '{row.get('name') or rid}' is offline — "
                        "the step will run there only once it reconnects")
    return _s(row.get("id")) or rid


def normalize_step_proposal(raw: object, *, catalog: dict | None = None,
                            nodes: list | None = None,
                            kind_hint: str | None = None,
                            preference: str | None = None,
                            project_id: str | None = None,
                            current_flow_id: str | None = None) -> dict | None:
    """One model reply → the normalized step proposal (or None when unreadable).

    The result always carries kind/label/confidence/warnings; per-kind fields
    follow the canvas node shape (agent_id/prompt, command_id/inline_command/
    definition, cases, message, note, flow_id/items/max_parallel/inputs) so
    the frontend preview and the apply endpoint share one contract."""
    if not isinstance(raw, dict):
        return None
    warnings: list[str] = []
    for item in raw.get("warnings") or []:
        if _s(item):
            warnings.append(_s(item)[:300])
    kind = STEP_KIND_ALIASES.get(_s(raw.get("kind") or raw.get("type")).lower(),
                                 _s(raw.get("kind") or raw.get("type")).lower())
    hint = STEP_KIND_ALIASES.get(_s(kind_hint).lower(), _s(kind_hint).lower())
    if hint in STEP_KINDS and hint != kind:
        if kind in STEP_KINDS:
            warnings.append(f"the requested kind '{hint}' replaced the "
                            f"model's '{kind}'")
        kind = hint
    if kind not in STEP_KINDS:
        if isinstance(raw.get("cases"), list):
            kind = "decision"
        elif _s(raw.get("message")):
            kind = "approval"
        elif _s(raw.get("note") or raw.get("text") or raw.get("content")):
            kind = "note"
        elif raw.get("items") is not None:
            kind = "foreach"
        elif _s(raw.get("flow_id") or raw.get("flow_key") or raw.get("flow_name")):
            kind = "subflow"
        elif _s(raw.get("inline_command") or raw.get("command")) or \
                isinstance(raw.get("command_definition"), dict) or \
                (isinstance(raw.get("definition"), dict)
                 and _s(raw["definition"].get("type")) == "command"):
            kind = "script"
        elif _s(raw.get("agent_id") or raw.get("agent_key")) or \
                isinstance(raw.get("definition"), dict):
            kind = "agent"
        else:
            return None
    pref = _s(preference).lower()
    if pref in ("existing", "reuse", "reuse_only", "catalog"):
        pref = "existing"
    elif pref in ("new", "new_specialized", "create", "specialized"):
        pref = "new"
    else:
        pref = "auto"
    cat = catalog or {}
    node_keys = {_s(n.get("key")) for n in (nodes or []) if isinstance(n, dict)}

    def _warn_dead_runner(label: str, row: dict | None) -> None:
        """An existing definition whose machine is gone (revoked machines
        never reach the catalog's runner list): warn, but keep the pick —
        the preview can still switch to a working definition."""
        rid = _s((row or {}).get("runner_id"))
        runners = cat.get("runners")
        entry = next((r for r in runners or [] if _s(r.get("id")) == rid), None)
        if rid and runners is not None \
                and (entry is None or _s(entry.get("status")) == "revoked"):
            warnings.append(f"{label} '{row.get('name')}' runs on a machine "
                            "that is revoked or unavailable")

    def _row_by_id(rows: list | None, rid: str | None) -> dict | None:
        return next((r for r in rows or [] if _s(r.get("id")) == _s(rid)), None)
    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.0
    step: dict = {
        "action": "clarification_needed"
        if _s(raw.get("action")) == "clarification_needed" else "create_step",
        "kind": kind,
        "label": _s(raw.get("label") or raw.get("name"))[:160]
        or _STEP_LABELS[kind],
        "confidence": confidence,
        "rationale": _s(raw.get("rationale"))[:500],
        "question": _s(raw.get("question"))[:500] or None,
        "warnings": warnings,
        "alternatives": [],
    }
    for alt in raw.get("alternatives") or []:
        if not isinstance(alt, dict):
            continue
        alt_kind = STEP_KIND_ALIASES.get(_s(alt.get("kind")).lower(),
                                         _s(alt.get("kind")).lower())
        if alt_kind not in STEP_KINDS:
            continue
        scratch: list[str] = []
        step["alternatives"].append({
            "kind": alt_kind,
            "agent_id": _resolve_ref(cat.get("agents"), alt.get("agent_id"),
                                     alt.get("agent_key") or alt.get("agent_name"),
                                     "agent", scratch, project_id),
            "command_id": _resolve_ref(cat.get("commands"),
                                       alt.get("command_id"),
                                       alt.get("command_key")
                                       or alt.get("command_name"),
                                       "command", scratch, project_id),
            "flow_id": _resolve_ref(cat.get("flows"), alt.get("flow_id"),
                                    alt.get("flow_key") or alt.get("flow_name"),
                                    "flow", scratch, project_id),
            "why": _s(alt.get("why") or alt.get("rationale"))[:300],
        })
    connect = raw.get("connect") if isinstance(raw.get("connect"), dict) else None
    if connect:
        keep = {}
        for side in ("from", "to"):
            keys = [k for k in (_s(x) for x in connect.get(side) or []) if k]
            if node_keys:
                unknown = [k for k in keys if k not in node_keys]
                if unknown:
                    warnings.append("connect references unknown node(s): "
                                    + ", ".join(unknown))
                keys = [k for k in keys if k in node_keys]
            keep[side] = keys
        keep["condition"] = _s(connect.get("condition")) or "on_success"
        step["connect"] = keep

    if kind == "agent":
        defn = raw.get("definition") if isinstance(raw.get("definition"), dict) \
            else raw.get("agent_definition") \
            if isinstance(raw.get("agent_definition"), dict) else None
        resolved = None
        if pref != "new" or _s(raw.get("agent_id") or raw.get("agent_key")):
            resolved = _resolve_ref(
                cat.get("agents"), raw.get("agent_id"),
                raw.get("agent_key") or raw.get("agent_name"), "agent",
                warnings, project_id)
        step["prompt"] = str(raw.get("prompt") or "").strip()
        if isinstance(raw.get("output_schema"), dict):
            step["output_schema"] = raw["output_schema"]
        if _s(raw.get("until")):
            step["until"] = _s(raw["until"])
            tries = raw.get("until_tries")
            if isinstance(tries, int) and not isinstance(tries, bool) and 1 <= tries <= 20:
                step["until_tries"] = tries
        if defn is not None and _s(defn.get("type")) == "command":
            warnings.append("the definition is a command but the kind is "
                            "agent — it was ignored")
            defn = None
        if defn is not None and resolved and pref != "new":
            warnings.append("a catalog agent matched — the proposed new "
                            "definition was not used")
            defn = None
        if defn is not None and pref == "existing":
            warnings.append("preference 'existing' — the proposed new agent "
                            "was dropped; pick an agent in the preview")
            defn = None
        if defn is not None:
            engines = [str(e) for e in cat.get("engines") or []]
            engine = _s(defn.get("engine")) or _default_engine(engines)
            if engines and engine not in engines:
                warnings.append(f"unknown engine '{engine}' — using "
                                f"'{_default_engine(engines)}' instead")
                engine = _default_engine(engines)
            effort = _s(defn.get("effort"))
            if effort not in EFFORTS:
                warnings.append(f"unknown effort '{effort}' — dropped")
                effort = ""
            presets = [str(p) for p in cat.get("permission_presets") or []]
            preset = _s(defn.get("permission_preset")) or "safe-edit"
            if presets and preset not in presets:
                warnings.append(f"unknown permission preset '{preset}' — "
                                "using 'safe-edit'")
                preset = "safe-edit"
            # Existing-only attachments: env set IDs and shared-map keys the
            # model copied from the catalog (never new values/files — those
            # are designed in the Agents tab / flow-draft apply).
            known_envs = {_s(e.get("id")) for e in cat.get("env_sets") or []}
            env_ids: list[str] = []
            for value in defn.get("env_set_ids") or []:
                env_id = _s(value)
                if env_id and (not known_envs or env_id in known_envs) \
                        and env_id not in env_ids:
                    env_ids.append(env_id)
                elif env_id:
                    warnings.append(f"unknown env set '{env_id}' — dropped")
            known_maps = {_s(m.get("key")) for m in cat.get("maps") or []}
            map_keys: list[str] = []
            for value in defn.get("map_keys") or []:
                map_key = _s(value)
                if map_key and (not known_maps or map_key in known_maps) \
                        and map_key not in map_keys:
                    map_keys.append(map_key)
                elif map_key:
                    warnings.append(f"unknown shared map '{map_key}' — dropped")
            step.update({
                "mode": "new_definition", "agent_id": None,
                "create_reason": _s(raw.get("create_reason"))[:500] or None,
                "definition": {
                    "type": "agent",
                    "name": _s(defn.get("name") or step["label"])[:120]
                    or "Agent",
                    "description": _s(defn.get("description"))[:1000],
                    "emoji": _s(defn.get("emoji"))[:8] or "🤖",
                    "color": _s(defn.get("color"))[:16] or "#6366f1",
                    "engine": engine,
                    "model": _s(defn.get("model"))[:120],
                    "effort": effort,
                    "system_prompt": str(defn.get("system_prompt")
                                         or defn.get("prompt") or "").strip(),
                    "skill_prompt": str(defn.get("skill_prompt") or "").strip(),
                    "permission_preset": preset,
                    "working_dir": _s(defn.get("working_dir"))[:1024],
                    "runner_id": _clean_runner_id(defn.get("runner_id"), cat, warnings),
                    "engine_opts": defn.get("engine_opts")
                    if isinstance(defn.get("engine_opts"), dict) else {},
                    "capabilities": defn.get("capabilities")
                    if isinstance(defn.get("capabilities"), dict) else {},
                    "env_set_ids": env_ids,
                    "map_keys": map_keys,
                    "approval_bridge": bool(defn.get("approval_bridge")),
                    "isolate_worktree": defn.get("isolate_worktree") is not False,
                    "max_turns": _step_int(defn.get("max_turns"), 40, 0, 10000),
                    "turn_timeout_s": _step_int(
                        defn.get("turn_timeout_s"), 1800, 1, 86400),
                    "concurrency_limit": _step_int(
                        defn.get("concurrency_limit"), 1, 1, 100),
                },
            })
            if defn.get("max_budget_usd") is not None:
                try:
                    step["definition"]["max_budget_usd"] = float(
                        defn["max_budget_usd"])
                except (TypeError, ValueError):
                    pass
        else:
            step.update({"mode": "existing", "agent_id": resolved})
            _warn_dead_runner("agent", _row_by_id(cat.get("agents"), resolved))
            if not resolved:
                warnings.append("no agent chosen yet — pick one in the "
                                "preview (nothing was silently substituted)")
        if not step["prompt"]:
            warnings.append("the agent step has no prompt yet — write one "
                            "in the preview")
    elif kind == "script":
        defn = raw.get("command_definition") \
            if isinstance(raw.get("command_definition"), dict) \
            else raw.get("definition") \
            if isinstance(raw.get("definition"), dict) \
            and _s(raw["definition"].get("type")) in ("command", "") \
            else None
        inline = str(raw.get("inline_command") or raw.get("command")
                     or raw.get("command_text") or "").strip()
        resolved = None
        if pref != "new" or _s(raw.get("command_id") or raw.get("command_key")):
            resolved = _resolve_ref(
                cat.get("commands"), raw.get("command_id"),
                raw.get("command_key") or raw.get("command_name"), "command",
                warnings, project_id)
        if isinstance(raw.get("definition"), dict) \
                and _s(raw["definition"].get("type")) == "agent" \
                and not isinstance(raw.get("command_definition"), dict):
            defn = None
        if defn is not None and resolved and pref != "new":
            warnings.append("a catalog command matched — the proposed new "
                            "definition was not used")
            defn = None
        if defn is not None and pref == "existing":
            warnings.append("preference 'existing' — the proposed new "
                            "command was dropped; pick one in the preview")
            defn = None
        if resolved and pref != "new":
            step.update({"mode": "existing", "command_id": resolved,
                         "inline_command": ""})
            _warn_dead_runner("command",
                              _row_by_id(cat.get("commands"), resolved))
        elif defn is not None:
            step.update({
                "mode": "new_definition", "command_id": None,
                "inline_command": "",
                "create_reason": _s(raw.get("create_reason"))[:500] or None,
                "definition": {
                    "type": "command",
                    "name": _s(defn.get("name") or step["label"])[:120]
                    or "Command",
                    "description": _s(defn.get("description"))[:1000],
                    "command": str(defn.get("command") or inline).strip(),
                    "timeout_s": _step_int(defn.get("timeout_s"), 900, 1, 86400),
                    "runner_id": _clean_runner_id(defn.get("runner_id"), cat, warnings),
                },
            })
            if not step["definition"]["command"]:
                warnings.append("the new command has no command text yet")
        elif inline:
            step.update({"mode": "inline", "command_id": None,
                         "inline_command": inline})
        else:
            step.update({"mode": "existing", "command_id": resolved,
                         "inline_command": ""})
            _warn_dead_runner("command",
                              _row_by_id(cat.get("commands"), resolved))
            if not resolved:
                warnings.append("no command chosen yet — pick one, write "
                                "an inline command, or create a definition "
                                "in the preview")
    elif kind == "decision":
        cases = []
        labels: set[str] = set()
        for index, case in enumerate(raw.get("cases") or []):
            if not isinstance(case, dict):
                continue
            label = _s(case.get("label")) or f"case{index + 1}"
            when = _s(case.get("when") or case.get("condition"))
            if label in RESERVED_CONDITIONS or label == "default":
                renamed = f"{label}_case"
                warnings.append(f"decision case label '{label}' is reserved "
                                f"— renamed to '{renamed}'")
                label = renamed
            base, suffix = label, 2
            while label in labels:
                label = f"{base}_{suffix}"
                suffix += 1
                warnings.append(f"duplicate decision case label '{base}' "
                                f"— renamed to '{label}'")
            labels.add(label)
            error = validate_condition(when)
            if error:
                warnings.append(error)
            for ref in re.findall(r"nodes\.([A-Za-z_][A-Za-z0-9_]*)", when):
                if node_keys and ref not in node_keys:
                    warnings.append(f"case '{label}' references unknown "
                                    f"node '{ref}'")
            cases.append({"label": label, "when": when})
        if not cases:
            cases = [{"label": "matches", "when": "true"}]
            warnings.append("no decision cases were proposed — a starter "
                            "case was added; edit it in the preview")
        step["cases"] = cases
    elif kind == "approval":
        step["message"] = str(raw.get("message") or raw.get("prompt")
                              or step["label"]).strip()
        if not _s(raw.get("message")):
            warnings.append("no approval message was proposed — edit it "
                            "in the preview")
    elif kind == "pull_request":
        step["message"] = str(raw.get("message") or "").strip()      # empty = from the task
    elif kind == "note":
        step["note"] = str(raw.get("note") or raw.get("text")
                           or raw.get("content") or "").strip()
        if not step["note"]:
            step["note"] = "A sticky note for humans — it is never executed."
            warnings.append("no note text was proposed — edit it in the "
                            "preview")
    elif kind in ("subflow", "foreach"):
        flow_id = _resolve_ref(cat.get("flows"), raw.get("flow_id"),
                               raw.get("flow_key") or raw.get("flow_name"),
                               "flow", warnings, project_id)
        if flow_id and _s(current_flow_id) and flow_id == _s(current_flow_id):
            warnings.append("a flow cannot call itself — pick another flow "
                            "in the preview")
            flow_id = None
        step["flow_id"] = flow_id
        if isinstance(raw.get("inputs"), dict):
            step["inputs"] = raw["inputs"]
        if kind == "foreach":
            items = raw.get("items")
            step["items"] = items if isinstance(items, list) else _s(items)
            step["max_parallel"] = _step_int(
                raw.get("max_parallel"), 1, 1, 10)
            if not step["items"]:
                warnings.append("no items expression for the fan-out — "
                                "fill it in the preview")
        if not flow_id:
            warnings.append("no flow chosen yet — pick one in the preview")
    if step["confidence"] and kind_hint in (None, "", "auto") \
            and step["confidence"] < 0.35 \
            and step["action"] != "clarification_needed":
        step["action"] = "clarification_needed"
        step["question"] = step["question"] or (
            "This could be a few different steps — describe it a bit more "
            "precisely, or pick the kind above and try again.")
    return step


class HelperNotConfigured(Exception):
    """No usable helper provider/model in Settings (route answers 409)."""


class HelperBadRequest(Exception):
    """Unknown kind or missing input for a kind (route answers 400)."""


# Every helper feature has its own Settings toggle; absent keys default
# to on (the toggles only bite once the user switches something off).
FEATURE_KEYS = (
    "rewrite", "expand", "translate",
    "explain", "tasks", "summarize",
    "auto_titles", "explain_errors", "suggest_next",
    "draft_flow", "add_step", "node_prompt", "node_review",
    "names", "description",
    "merge_resolver", "merge_helper",
    "commit_messages",
)


async def get_settings(db) -> dict:
    """The saved helper choices, normalized: every feature toggle defaults
    to on once a provider+model is picked (keys absent = on). Settings
    saved before the helper was renamed still live under the legacy key
    and are read (and migrated on the next save) from there."""
    row = await db.get(AppSetting, KEY) or await db.get(AppSetting, LEGACY_KEY)
    v = (row.value or {}) if row else {}
    settings = {
        "provider_id": v.get("provider_id") or None,
        "model": v.get("model") or "",
        "system_prompt": v.get("system_prompt") or "",
        "effort": v.get("effort") or "",
    }
    for key in FEATURE_KEYS:
        # Commit messages are opt-in (they cost a model call per step);
        # every other helper feature defaults to on.
        settings[key] = (v.get(key) is True) if key == "commit_messages" \
            else (v.get(key) is not False)
    return settings


async def set_settings(db, values: dict) -> dict:
    row = await db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={})
        db.add(row)
    row.value = dict(values)
    legacy = await db.get(AppSetting, LEGACY_KEY)
    if legacy is not None:
        await db.delete(legacy)   # the migrated settings live under KEY now
    await db.flush()
    return await get_settings(db)


def validate_effort(effort: str) -> None:
    if effort and effort not in EFFORTS:
        raise HelperBadRequest(f"unknown effort level: {effort!r}")


async def _resolve(db, settings: dict):
    """(detached provider view, model) or HelperNotConfigured."""
    if not settings["provider_id"]:
        raise HelperNotConfigured(
            "Helper is not configured — pick a provider and model in "
            "Settings → Helper model first")
    provider = await db.get(ModelProvider, settings["provider_id"])
    if provider is None:
        raise HelperNotConfigured(
            "The helper provider no longer exists — pick another in "
            "Settings → Helper model")
    if not settings["model"]:
        raise HelperNotConfigured(
            "Helper has no model — choose one in Settings → Helper model")
    view = SimpleNamespace(
        id=provider.id, kind=provider.kind, name=provider.name,
        base_url=provider.base_url,
        api_key=secretbox.decrypt(provider.api_key or ""),
        timeout_s=provider.timeout_s, default_model=provider.default_model)
    return view, settings["model"]


def _need(data: dict, *fields: str) -> None:
    for field in fields:
        if not str(data.get(field) or "").strip():
            raise HelperBadRequest(f"missing required input: {field}")


def _user_text(kind: str, data: dict) -> str:
    if kind in ("rewrite", "expand", "translate", "summarize", "merge_resolve", "merge_explain"):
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
    if kind == "commit_message":
        _need(data, "prompt")
        parts = [f"Step prompt:\n{str(data['prompt'])[:2000]}"]
        if data.get("answer"):
            parts.append(f"\nAgent answer (excerpt):\n{str(data['answer'])[:3000]}")
        if data.get("files"):
            parts.append(f"\nChanged files:\n{str(data['files'])[:2000]}")
        if data.get("flow"):
            parts.append(f"\nFlow: {data['flow']}")
        if data.get("node"):
            parts.append(f"Step: {data['node']}")
        return "\n".join(parts)
    raise HelperBadRequest(f"unknown helper kind: {kind!r}")


async def build_messages(db, kind: str, data: dict, settings: dict) -> list[dict]:
    if kind not in INSTRUCTIONS:
        raise HelperBadRequest(f"unknown helper kind: {kind!r}")
    system = _BASE
    if settings["system_prompt"].strip():
        system += f"\n\n{settings['system_prompt'].strip()}"
    system += f"\n\n{INSTRUCTIONS[kind]}"
    if kind in ("draft_flow", "add_step"):
        _need(data, "goal" if kind == "draft_flow" else "text")
        scope = data.get("scope") or "global"
        if scope not in ("global", "project"):
            raise HelperBadRequest("scope must be 'project' or 'global'")
        project_id = data.get("project_id") or None
        if scope == "project" and not project_id:
            raise HelperBadRequest("project_id is required for a project draft")
        cat = await flow_draft.catalog(db, scope=scope, project_id=project_id)
        if kind == "add_step":
            hint = _s(data.get("kind_hint")).lower()
            if hint and hint != "auto" and hint not in STEP_KINDS:
                raise HelperBadRequest(
                    "kind_hint must be a step kind or 'auto'")
            pref = _s(data.get("preference")).lower()
            if pref and pref not in ("auto", "existing", "new"):
                raise HelperBadRequest(
                    "preference must be 'auto', 'existing' or 'new'")
            pref = pref or "auto"
            agents = [{"id": a["id"], "name": a["name"],
                       "engine": a["engine"], "model": a.get("model") or "",
                       "capabilities": a.get("capabilities") or [],
                       "runner_id": a.get("runner_id"),
                       "project_id": a.get("project_id"),
                       "description": a.get("description") or ""}
                      for a in cat.get("agents") or []]
            commands = [{"id": c["id"], "name": c["name"],
                         "command": (c.get("command") or "")[:160],
                         "description": c.get("description") or "",
                         "timeout_s": c.get("timeout_s"),
                         "runner_id": c.get("runner_id"),
                         "project_id": c.get("project_id")}
                        for c in cat.get("commands") or []]
            flows = [{"id": f["id"], "name": f["name"],
                      "description": f.get("description") or "",
                      "project_id": f.get("project_id")}
                     for f in cat.get("flows") or []]
            payload = {"agents": agents, "commands": commands,
                       "flows": flows,
                       "engines": cat.get("engines") or [],
                       "runners": cat.get("runners") or [],
                       "permission_presets":
                           cat.get("permission_presets") or [],
                       "maps": [{"key": m["key"], "path": m["path"],
                                 "entries": m.get("entries") or {}}
                                for m in cat.get("maps") or []],
                       "env_sets": [{"id": s["id"], "name": s["name"],
                                     "vars": s.get("vars") or []}
                                    for s in cat.get("env_sets") or []]}
            slim_nodes = []
            for node in data.get("nodes") or []:
                if not isinstance(node, dict) or not node.get("key"):
                    continue
                schema = node.get("output_schema")
                slim_nodes.append({
                    "key": node["key"], "kind": node.get("kind") or "agent",
                    "label": node.get("label") or node["key"],
                    "agent_id": node.get("agent_id"),
                    "command_id": node.get("command_id"),
                    "flow_id": node.get("flow_id"),
                    "prompt": str(node.get("prompt") or "")[:400],
                    "has_output_schema": bool(schema),
                    "output_schema_keys":
                        sorted(schema)[:10] if isinstance(schema, dict) else [],
                    "cases": [(_s(c.get("label")) if isinstance(c, dict)
                               else _s(c))
                              for c in node.get("cases") or []
                              if _s(c.get("label") if isinstance(c, dict)
                                    else c)],
                })
            slim_edges = [{"from": e.get("from"), "to": e.get("to"),
                           "condition": _s(e.get("condition"))}
                          for e in data.get("edges") or []
                          if isinstance(e, dict) and e.get("from")
                          and e.get("to")][:120]
            flow_ctx = data.get("flow") \
                if isinstance(data.get("flow"), dict) else {}
            ctx = {
                "flow": {"name": _s(flow_ctx.get("name"))[:160],
                         "description": _s(flow_ctx.get("description"))[:400],
                         "inputs": [_s(i) for i in
                                    (flow_ctx.get("inputs") or []) if _s(i)][:30],
                         "current_flow_id": _s(data.get("current_flow_id"))
                         or None},
                "kind_hint": hint or "auto",
                "preference": pref or "auto",
                "insertion": data.get("insertion")
                if isinstance(data.get("insertion"), dict)
                else {"type": "canvas"},
                "nodes": slim_nodes,
                "edges": slim_edges,
            }
            user = (f"What the new step should do:\n{data['text']}\n\n"
                    f"Context (kind hint is a lock when set; insertion "
                    f"says where the step will land):\n"
                    f"{json.dumps(ctx, ensure_ascii=False)[:6000]}\n\n"
                    f"Catalog (reference by exact ID — agent_id / "
                    f"command_id / flow_id):\n"
                    f"{json.dumps(payload, ensure_ascii=False)}")
        else:
            # Parity with the chat draft path: full catalog entries, not
            # id+name. Descriptions and capabilities are how the model picks
            # a fitting member instead of guessing from a name alone — the
            # same fields add_step already sends, plus the runners, engines,
            # permission presets, maps and env sets definitions may use.
            agents = [{"id": a["id"], "name": a["name"],
                       "description": a.get("description") or "",
                       "engine": a.get("engine") or "",
                       "model": a.get("model") or "",
                       "effort": a.get("effort") or "",
                       "capabilities": a.get("capabilities") or [],
                       "runner_id": a.get("runner_id"),
                       "project_id": a.get("project_id")}
                      for a in cat.get("agents") or []]
            commands = [{"id": c["id"], "name": c["name"],
                         "description": c.get("description") or "",
                         "command": c.get("command") or "",
                         "timeout_s": c.get("timeout_s"),
                         "runner_id": c.get("runner_id"),
                         "project_id": c.get("project_id")}
                        for c in cat.get("commands") or []]
            flows = [{"id": f["id"], "name": f["name"],
                      "description": f.get("description") or "",
                      "project_id": f.get("project_id")}
                     for f in cat.get("flows") or []]
            payload = {"agents": agents, "commands": commands,
                       "flows": flows,
                       "engines": cat.get("engines") or [],
                       "runners": cat.get("runners") or [],
                       "permission_presets":
                           cat.get("permission_presets") or [],
                       "maps": [{"key": m["key"], "path": m["path"],
                                 "entries": m.get("entries") or {},
                                 "project_id": m.get("project_id")}
                                for m in cat.get("maps") or []],
                       "env_sets": [{"id": s["id"], "name": s["name"],
                                     "vars": s.get("vars") or []}
                                    for s in cat.get("env_sets") or []]}
            user = (f"Goal:\n{data['goal']}\n\n"
                    f"Scope: {scope}"
                    + (f" (project_id: {project_id})" if project_id else "")
                    + f"\n\nCatalog (reference agents/commands/flows by their "
                      f"exact ID via agent_id/command_id/flow_id; descriptions "
                      f"and capabilities show what each member is for):\n"
                    f"{json.dumps(payload, ensure_ascii=False)}")
            # One repair re-prompt: the UI re-asks after a draft fails local
            # or server validation, carrying the problems and the draft that
            # failed. The model returns the COMPLETE corrected draft, never
            # a diff — same rule as the chat repair loop.
            repair = data.get("repair") if isinstance(data.get("repair"), dict) else {}
            problems = (data.get("repair_problems") or data.get("problems")
                        or repair.get("problems") or [])
            previous_draft = (data.get("previous_draft") or data.get("draft")
                              or repair.get("previous_draft")
                              or repair.get("draft"))
            previous_text = (data.get("previous_text") or data.get("raw_text")
                             or repair.get("previous_text"))
            if problems or isinstance(previous_draft, dict) or previous_text:
                listed = "\n".join(f"- {p}" for p in problems if _s(p)) \
                    or "- (the previous reply was not a readable draft)"
                user += ("\n\nRepair: the previous draft failed validation. "
                         "Return the COMPLETE corrected draft in the same "
                         "shape as before — never a diff, never a partial "
                         "draft. Fix every problem listed; keep every step "
                         "that was already valid.\nProblems:\n" + listed)
                if isinstance(previous_draft, dict):
                    user += ("\nPrevious draft:\n"
                             + json.dumps(previous_draft, ensure_ascii=False))
                elif previous_text:
                    user += f"\nPrevious reply:\n{previous_text}"
    else:
        user = _user_text(kind, data)
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


async def stream_events(db, kind: str, data: dict):
    """Yield one helper call's events in the SSE wire shape the frontend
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
    """One helper call, collected (thinking deltas dropped)."""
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


def parse_draft_json(text: str) -> dict | None:
    """A draft-shaped JSON object from a helper reply, or None.

    Draft-shaped means a JSON object with a non-empty ``nodes`` list (and
    ``edges`` a list when present) — the same bar the chat card's
    ``extractDraftBlocks`` applies. Fences and surrounding prose are
    tolerated (first ``{`` to last ``}``), but any other JSON — a name
    alone, an unrelated object — is not a draft and returns None, so the
    caller can offer one repair re-prompt instead of saving a non-draft.
    """
    parsed = parse_step_json(text)
    if not isinstance(parsed, dict):
        return None
    if not isinstance(parsed.get("nodes"), list) or not parsed["nodes"]:
        return None
    if "edges" in parsed and not isinstance(parsed["edges"], list):
        return None
    return parsed


# Aliases: the draft parser under the names a caller might reach for.
parse_helper_draft = parse_draft_json
is_draft_shaped = lambda text: parse_draft_json(text) is not None  # noqa: E731


def parse_result(kind: str, text: str) -> dict:
    """Shape a collected reply for the structured (complete) kinds."""
    if kind == "title":
        return {"title": _first_line(text)[:200]}
    if kind == "name":
        return {"name": _first_line(text)[:120]}
    if kind == "description":
        return {"description": text.strip()[:1000]}
    if kind == "draft_flow":
        # Structured like add_step: a parsed draft (or None when the reply
        # was not draft-shaped) plus the raw text — never a bare {text}
        # fall-through, so callers can validate and repair instead of
        # guessing whether the reply was a draft at all.
        return {"draft": parse_draft_json(text), "text": text}
    if kind == "add_step":
        parsed = parse_step_json(text)
        step = normalize_step_proposal(parsed) if parsed is not None else None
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
