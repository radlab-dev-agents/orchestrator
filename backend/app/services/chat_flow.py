"""A flow made from a chat that went well: every message a step, the tests a check.

Nothing is asked of a model. The proposal is what was typed; the window lets the user
drop, shorten and rename before the flow is made.
"""
from __future__ import annotations

import re

import sqlalchemy as sa

from ..models import ChatSession, RunEvent
from . import chat_branches as branches

MAX_STEPS = 30
_ATTACHED = re.compile(r"^\[attachment\] .*\n?", re.M)
# What usually says whether the work is good; `cd x && npm test` counts too.
_CHECK = re.compile(
    r"\b(pytest|tox|nox|jest|vitest|mocha|phpunit|rspec|ctest|eslint|ruff|mypy|tsc|"
    r"(npm|pnpm|yarn|bun)( run)? (test|lint|build|check|typecheck)\S*|"
    r"(go|cargo|dotnet|mix|swift) (test|check|vet|clippy|build)|"
    r"(make|just) \S*(test|check|lint)\S*|(mvn|gradle|\./gradlew|\./mvnw) .*(test|check|verify)|"
    r"python3? -m (pytest|unittest))\b")
_SHELL_WRAPPER = re.compile(r"""^(?:/\S*/)?(?:ba|z|da)?sh -l?c (['"])(.*)\1$""", re.S)


def label_of(prompt: str) -> str:
    """The first words of a message, short enough for the card of a step."""
    line = next((ln.strip(" #*->") for ln in prompt.splitlines() if ln.strip(" #*->")), "Step")
    line = re.split(r"(?<=[.!?:;])\s", line, maxsplit=1)[0].rstrip(".:;,")
    words, label = line.split(), ""
    for word in words:
        if label and len(label) + 1 + len(word) > 32:
            break
        label = f"{label} {word}".strip()
    label = re.sub(r"(\s(a|an|the|and|or|to|of|in|on|for|with|that|this))+$", "", label, flags=re.I)
    return label[:40] or "Step"


def command_of(payload: dict) -> str:
    """The shell command of a `tool.call` event, "" for any other tool."""
    given = (payload or {}).get("input")
    command = given.get("command") or given.get("cmd") if isinstance(given, dict) else None
    if isinstance(command, list):            # ["bash", "-lc", "npm test"]
        command = command[-1] if command else ""
    command = command.strip() if isinstance(command, str) else ""
    wrapped = _SHELL_WRAPPER.match(command)
    return wrapped.group(2).strip() if wrapped else command


async def propose(db, session: ChatSession) -> dict:
    """{name, steps: [{label, prompt}], checks: [command]} from the way the chat shows now."""
    branch = await branches.get_branch(db, session.id, session.active_branch_id or branches.MAIN)
    path = await branches.branch_path_turns(db, session.id, branch) if branch else []
    turns = [t for t in path if t.status == "succeeded" and not t.checkpoint][:MAX_STEPS]
    steps = []
    for turn in turns:
        prompt = _ATTACHED.sub("", branches.clean_prompt(turn.prompt or "")).strip()
        if prompt:
            steps.append({"label": label_of(prompt), "prompt": prompt})
    checks: list[str] = []
    if turns:
        events = (await db.execute(
            sa.select(RunEvent.payload).where(
                RunEvent.turn_id.in_([t.id for t in turns]), RunEvent.type == "tool.call")
            .order_by(RunEvent.id.desc()))).scalars()
        for payload in events:
            command = command_of(payload)
            if command and len(command) <= 200 and "\n" not in command \
                    and _CHECK.search(command) and command not in checks:
                checks.append(command)
    title = (session.title or "").strip()
    return {"name": title if title and title != "New chat" else (
                steps[0]["label"] if steps else "Flow"),
            "steps": steps, "checks": checks[:8]}


def _literal(text: str) -> str:
    """Braces typed in the chat stay text, they are not a template of the flow."""
    return re.sub(r"\{[{%#]", lambda m: "{{ '" + m.group(0) + "' }}", text)


def build(steps: list[dict], agent_id: str, *, check: str = "", ask_task: bool = False) -> dict:
    """Nodes and edges of a chain. Each step is a new chat, so it is handed the answer of
    the one before; `ask_task` puts the task of the run in place of the first message."""
    nodes, edges, taken = [], [], set()
    for index, step in enumerate(steps):
        base = re.sub(r"[^a-z0-9]+", "_", step["label"].lower()).strip("_")[:30] or "step"
        base = f"step_{base}" if base[0].isdigit() else base       # a key is read as a name
        key, extra = base, 2
        while key in taken:
            key, extra = f"{base}_{extra}", extra + 1
        taken.add(key)
        prompt = "{{ inputs.task }}" if ask_task and index == 0 else _literal(step["prompt"])
        if nodes:
            before = nodes[-1]["key"]
            prompt += ("\n\n---\nThe step before (its changes are already in the folder) "
                       f"answered:\n\n{{{{ nodes.{before}.text }}}}")
            edges.append({"from": before, "to": key, "condition": "on_success"})
        nodes.append({"key": key, "kind": "agent", "label": step["label"], "agent_id": agent_id,
                      "prompt": prompt, "position": {"x": 80 + 280 * (index % 4),
                                                     "y": 80 + 140 * (index // 4)}})
    if check.strip() and nodes:
        nodes[-1]["until"] = check.strip()
    return {"nodes": nodes, "edges": edges}
