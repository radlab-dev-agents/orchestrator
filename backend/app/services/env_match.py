"""Which env sets belong to an agent, judging by their names.

"Claude envs" is for agents that run Claude Code, "Backend dev keys" for the agent called
Backend dev. A new agent gets such sets by itself, so that nobody has to remember to attach
them. `static/js/env-match.js` is the same rule for the forms; `test_env_match.py` holds the
two together.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

# Engines one can name a set after. "custom" and "demo" are words of any name.
ENGINES = ("claude", "codex", "copilot", "qwen", "opencode", "gemini")
MIN_NAME = 3                # an agent called "UI" would match half of the sets


def _words(text: str) -> list[str]:
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text or ""))
    return re.findall(r"[^\W_]+", split.lower())


def belongs(set_name: str, engine: str, agent_name: str = "") -> bool:
    words = _words(set_name)
    joined = "".join(words)                                  # "Open Code" = "opencode"
    named = {name for name in ENGINES if name in joined}
    if engine in named:
        return True
    mine = _words(agent_name)
    if len("".join(mine)) < MIN_NAME or (named and engine in ENGINES):
        return False                                         # a set for another engine
    return any(words[i:i + len(mine)] == mine for i in range(len(words) - len(mine) + 1))


def find(sets: Iterable, asked: str) -> str | None:
    """Id of the set asked for by its id or, as a model sometimes does, by its name."""
    sets, name = list(sets), str(asked or "").strip().lower()
    return next((s.id for s in sets if s.id == asked), None) or next(
        (s.id for s in sets if s.name.strip().lower() == name), None)


def matching(sets: Iterable, engine: str, agent_name: str = "") -> list[str]:
    """Ids of the sets ({id, name} objects) that go with this agent, in the given order."""
    return [s.id for s in sets if belongs(s.name, engine, agent_name)]
