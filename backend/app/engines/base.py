"""Shared contract for engine adapters.

The application does not know that `claude` or `codex` exist — it only knows this interface.
An adapter is a *pure* function: it builds argv and parses JSONL lines. That way it is
tested against fixtures, without launching the real CLI.
"""
from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from typing import Any, Protocol

PERMISSION_PRESETS: dict[str, dict[str, str]] = {
    "readonly": {"label": "Read only", "desc": "The agent reads the repo, it cannot change anything."},
    "safe-edit": {"label": "Edit in directory", "desc": "Writes inside the workspace, commands from an allowlist."},
    "network": {"label": "Edit + network", "desc": "As above, plus network access for commands."},
    "autonomous": {"label": "No questions (risky)", "desc": "No permission sandbox — must be allowed in Settings → Risky options."},
}

# Reasoning effort — how hard the model thinks ("effort level"). One level per agent,
# stored in `agents.effort`; "" means "the CLI decides" (its own default for the model).
# It is a column, so it travels through the whole stack (API, remote worker payload,
# backup export/import) — only the argv it becomes differs per engine, and that is the
# adapter's job:
#   claude -> `--effort <level>` (v2.1.x+) plus CLAUDE_CODE_EFFORT_LEVEL in the env, so a
#             build without the flag still honours the level
#   codex  -> `-c model_reasoning_effort=<level>` (a global flag, before `resume`)
# Claude Code says this while it thinks, thousands of times in a long answer and without a word
# of what it thinks (that comes as "reasoning"). Not stored; older chats still hold them.
THINKING_TICK = "system/thinking_tokens"

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
EFFORT_ENV = "CLAUDE_CODE_EFFORT_LEVEL"
EFFORT_CODEX_KEY = "model_reasoning_effort"


def clean_effort(value: object, allowed: tuple[str, ...] = EFFORT_LEVELS) -> str:
    """A level the adapters understand, or "" (the CLI decides).

    Unknown values are dropped rather than refused: a backup from a newer
    installation may carry a level this one does not know, and a flag the CLI
    rejects would fail every turn — the CLI default at least runs.
    """
    level = str(value or "").strip().lower()
    return level if level in allowed else ""


@dataclass
class TurnRequest:
    """Everything the adapter needs to build the command."""
    turn_id: str
    prompt: str                      # full prompt (system + task)
    user_prompt: str
    cwd: str
    model: str | None = None
    permission_preset: str = "safe-edit"
    session_ref: str | None = None   # engine session id to resume (--resume / resume)
    new_session_id: str | None = None  # id that we assign on the first turn
    max_turns: int = 40
    max_budget_usd: float | None = None
    effort: str = ""                 # reasoning effort: low|medium|high|xhigh|max ("" = the CLI decides)
    output_schema: dict | None = None
    engine_opts: dict[str, Any] = field(default_factory=dict)
    allow_dangerous: bool = False
    extra_env: dict[str, str] = field(default_factory=dict)


def is_reconnect_notice(message: str) -> bool:
    """A CLI's transient "the stream dropped, retrying" notice.

    Codex (and Claude) print these mid-turn — `Reconnecting... 1/5 (stream
    disconnected before response.completed)` — and then carry on. They are
    progress, not failures: adapters must not record them as the turn error.
    """
    text = (message or "").strip().lower()
    return text.startswith("reconnecting") or "stream disconnected" in text


@dataclass
class NormalizedEvent:
    """A single event in a format the UI and the database understand."""
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    raw_type: str = ""


@dataclass
class ParserState:
    """State accumulated while parsing the stream of a single turn."""
    session_id: str | None = None
    text_parts: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str = ""
    structured_output: Any = None
    saw_result: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(self.text_parts).strip()


class Engine(Protocol):
    name: str
    label: str
    caps: dict[str, bool]

    def build_command(self, req: TurnRequest) -> list[str]: ...

    def build_env(self, req: TurnRequest) -> dict[str, str]: ...

    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]: ...


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def as_obj(line: str) -> dict | None:
    line = line.strip()
    if not line or not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def truncate(value: Any, limit: int = 4000) -> Any:
    """Trims long payloads in events (the full data lands in the .jsonl file anyway)."""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"\n… [truncated {len(value) - limit} characters]"
    if isinstance(value, list):
        return [truncate(v, limit) for v in value[:50]]
    if isinstance(value, dict):
        return {k: truncate(v, limit) for k, v in list(value.items())[:50]}
    return value


def shell_preview(argv: list[str]) -> str:
    """Readable command preview for logs/UI (no secrets)."""
    return " ".join(shlex.quote(a if len(a) < 300 else a[:300] + "…") for a in argv)


# What the CLIs print when the conversation we ask them to resume no longer exists
# (Claude Code, Codex): the resume fails before the model runs.
_LOST_SESSION_MARKERS = ("no conversation found with session id",
                         "no rollout found for thread id",
                         "no rollout found for conversation id")


def lost_session(ref: str | None, texts: list) -> bool:
    """Did the CLI fail because it no longer has the conversation `ref`?"""
    if not ref:
        return False
    needle = ref.lower()
    return any(needle in line and any(marker in line for marker in _LOST_SESSION_MARKERS)
               for line in (str(text).lower() for text in texts if text))


def compose_env(req: TurnRequest, defaults: dict[str, str] | None = None) -> dict[str, str]:
    """Process environment: scrubbed base env + variables from the env library.

    We deliberately do not hand the orchestrator configuration (APP_TOKEN,
    DATABASE_URL and friends) to the agent — see `services.envs.scrub_base_env`.
    """
    import os

    from ..services.envs import scrub_base_env

    env = scrub_base_env(dict(os.environ))
    if defaults:
        env.update(defaults)
    env.update({str(k): str(v) for k, v in (req.extra_env or {}).items()})
    return env


def compose_prompt(system_prompt: str, skill_prompt: str, user_prompt: str) -> str:
    """A single text prompt — behaves identically in both engines.

    We deliberately avoid flags such as --append-system-prompt: those bind us to one CLI,
    and version differences are the most common source of breakage.

    A section the task text already carries is not repeated: the flow editor drops the
    agent's prompt into the node's "Prompt", so prepending it again would send the
    same role twice.
    """
    task = user_prompt.strip()
    parts: list[str] = []
    if system_prompt.strip() and system_prompt.strip() not in task:
        parts.append(f"# Role and rules\n{system_prompt.strip()}")
    if skill_prompt.strip() and skill_prompt.strip() not in task:
        parts.append(f"# Additional context\n{skill_prompt.strip()}")
    parts.append(f"# Task\n{user_prompt.strip()}")
    return "\n\n".join(parts)
