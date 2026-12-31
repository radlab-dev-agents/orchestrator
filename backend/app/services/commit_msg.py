"""Commit messages for automated commits: template first, AI only on opt-in.

Every automated commit (agent step, duel entry, run merge, plan merge) used
to say ``flow <id8> / <node_key>``. The message is now built from what the
run actually knows — flow name, step label, agent, changed files and the
agent's answer — with Syqenza trailers for traceability:

    my-flow: repair tests

    Files: backend/app/foo.py, tests/test_foo.py
    Syqenza-Agent: coder
    Syqenza-Flow: my-flow
    Syqenza-Node: repair_tests
    Syqenza-Run: 3834d963

    Co-authored-by: Syqenza (coder) <syqenza@local>

The author/committer split lives in ``worktrees`` (author = project git
user, committer = Syqenza); this module only builds the text.

AI generation is strictly opt-in: Settings → Helper model → "Commit
messages" (``commit_messages`` in copilot settings, default off) AND a
configured helper provider/model. Any failure (no helper, timeout, empty
reply) falls back to the template — a commit must never fail because of
the model.
"""
from __future__ import annotations

import asyncio
import logging
import re

from . import worktrees

log = logging.getLogger("syqenza.commit_msg")

AI_TIMEOUT_S = 10.0
MAX_FILES = 10
MAX_SUMMARY = 600


class _KeepUnknown(dict):
    """`str.format_map` that leaves unknown {placeholders} as they were."""
    def __missing__(self, key):
        return "{" + str(key) + "}"


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _first_sentence(text: str, limit: int = MAX_SUMMARY) -> str:
    """First meaningful sentence/line of the agent's answer, for the body."""
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("#>-*• ").strip()
        if line:
            return _short(line, limit)
    return ""


def _files_line(files: list[str] | str | None) -> str:
    if isinstance(files, str):
        files = [f.strip() for f in files.splitlines() if f.strip()]
    all_files = [f for f in (files or []) if f]
    shown = all_files[:MAX_FILES]
    if not shown:
        return ""
    more = f" (+{len(all_files) - MAX_FILES} more)" if len(all_files) > MAX_FILES else ""
    return ", ".join(shown) + more


def step_message(*, flow_name: str = "", node_label: str = "", node_key: str = "",
                 agent_name: str = "", files: list[str] | str | None = None,
                 summary: str = "", run_id: str = "",
                 template: str = "") -> str:
    """The deterministic commit message for one agent step.

    `template` (project override) may use {flow} {node} {agent} {run}
    {files} {summary}; unknown placeholders are left alone. Without a
    template the subject is ``<flow>: <node label> (<agent>)``.
    """
    flow = _short(flow_name or "flow", 60)
    node = _short(node_label or node_key or "step", 60)
    agent = _short(agent_name, 40)
    run = (run_id or "")[:8]
    files_line = _files_line(files)
    summary_line = _first_sentence(summary)

    if template and template.strip():
        try:
            text = template.format_map(_KeepUnknown(flow=flow, node=node,
                                                    agent=agent, run=run,
                                                    files=files_line,
                                                    summary=summary_line))
        except (IndexError, ValueError):   # malformed braces: keep it literal
            text = template
        text = text.strip()
        if text:
            return _with_trailers(text, agent=agent, flow=flow,
                                  node_key=node_key, run=run,
                                  files_line=files_line)

    subject = f"{flow}: {node}" + (f" ({agent})" if agent else "")
    body: list[str] = []
    if files_line:
        body.append(f"Files: {files_line}")
    if summary_line:
        body.append(summary_line)
    text = subject + ("\n\n" + "\n".join(body) if body else "")
    return _with_trailers(text, agent=agent, flow=flow,
                          node_key=node_key, run=run, files_line="")


def merge_message(*, flow_name: str = "", run_id: str = "",
                  branch: str = "", target: str = "") -> str:
    """Standard merge-commit message (distinct from step commits)."""
    flow = _short(flow_name or "flow", 60)
    run = (run_id or "")[:8]
    if branch:
        subject = f"Merge branch '{branch}' into {target or 'run'} ({flow})"
    else:
        subject = f"Merge {flow} run {run} into {target or 'main'}"
    body = f"Syqenza-Flow: {flow}"
    if run:
        body += f"\nSyqenza-Run: {run}"
    return f"{subject}\n\n{body}"


def _with_trailers(text: str, *, agent: str, flow: str, node_key: str,
                   run: str, files_line: str) -> str:
    lines = [text.rstrip()]
    trailers = []
    if files_line and "Files:" not in text:
        trailers.append(f"Files: {files_line}")
    if agent:
        trailers.append(f"Syqenza-Agent: {agent}")
    if flow:
        trailers.append(f"Syqenza-Flow: {flow}")
    if node_key:
        trailers.append(f"Syqenza-Node: {node_key}")
    if run:
        trailers.append(f"Syqenza-Run: {run}")
    if agent:
        trailers.append(f"Co-authored-by: Syqenza ({agent}) <{worktrees.SYQENZA_EMAIL}>")
    if trailers:
        lines.append("\n".join(trailers))
    return "\n\n".join(lines)


def clean_ai_message(text: str) -> str:
    """Strip fences/preamble from a model reply; "" when unusable."""
    text = str(text or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
    text = re.sub(r"\n?```$", "", text).strip()
    # Drop a leading "Commit message:" style preamble if present.
    text = re.sub(r"^(commit message|message):\s*", "", text, flags=re.I)
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    subject = lines[0].strip().strip('"\'“”')
    if len(subject) < 3 or len(subject) > 200:
        return ""
    body = "\n".join(lines[1:])[:2000].strip()
    return subject + (f"\n\n{body}" if body else "")


async def ai_subject(db, *, prompt: str, answer: str, files: str,
                     flow_name: str, node_label: str) -> str | None:
    """AI commit message, or None when helper is off/unconfigured/fails.

    Never raises: the caller falls back to the template.
    """
    try:
        from . import copilot
        settings = await copilot.get_settings(db)
        if not settings.get("commit_messages"):
            return None
        if not settings.get("provider_id") or not settings.get("model"):
            return None  # helper must be configured, not just toggled on
        data = {"prompt": prompt or "", "answer": answer or "",
                "files": files or "", "flow": flow_name or "",
                "node": node_label or ""}
        text = await asyncio.wait_for(
            copilot.complete_text(db, "commit_message", data),
            timeout=AI_TIMEOUT_S)
        cleaned = clean_ai_message(text)
        return cleaned or None
    except Exception as exc:  # noqa: BLE001 — fallback is the contract
        log.warning("AI commit message failed, using template: %s", exc)
        return None


async def build_step_message(db, *, project=None, flow_name: str = "",
                             node_label: str = "", node_key: str = "",
                             agent_name: str = "",
                             files: list[str] | str | None = None,
                             summary: str = "", run_id: str = "",
                             prompt: str = "") -> str:
    """Template message, with the AI subject swapped in when opted in.

    The AI reply replaces only the subject line; files/trailers stay
    deterministic so history remains greppable either way.
    """
    template = ""
    if project is not None:
        template = str(getattr(project, "commit_template", "")
                       or (project.get("commit_template") if isinstance(project, dict) else "")
                       or "")
    message = step_message(flow_name=flow_name, node_label=node_label,
                           node_key=node_key, agent_name=agent_name,
                           files=files, summary=summary, run_id=run_id,
                           template=template)
    if db is None:
        return message
    ai = await ai_subject(db, prompt=prompt, answer=summary or "",
                          files=_files_line(files), flow_name=flow_name,
                          node_label=node_label)
    if not ai:
        return message
    # Keep everything from the first blank line on (body + trailers).
    parts = message.split("\n\n", 1)
    rest = parts[1] if len(parts) > 1 else ""
    ai_subject_line = ai.split("\n\n", 1)[0].strip()
    if not ai_subject_line:
        return message
    return ai_subject_line + (f"\n\n{rest}" if rest else "")


async def build_worktree_commit(db, *, repo: str, project=None,
                                worktree: str = "", flow_name: str = "",
                                node_label: str = "", node_key: str = "",
                                agent_name: str = "", summary: str = "",
                                run_id: str = "", prompt: str = ""
                                ) -> tuple[str, tuple[str, str]]:
    """(step message, author) for the uncommitted work in a worktree.

    One place for routes that commit leftovers before merging/pushing: it
    resolves the git identity, lists changed files, and only then asks the
    optional helper for a subject. Any failure here falls back to the plain
    template so the git operation can still go ahead.
    """
    try:
        author = await worktrees.resolve_author(repo, project)
        files = await worktrees.changed_files(worktree) if worktree else []
        message = await build_step_message(
            db, project=project, flow_name=flow_name, node_label=node_label,
            node_key=node_key, agent_name=agent_name, files=files,
            summary=summary, run_id=run_id, prompt=prompt)
        return message, author
    except Exception as exc:  # noqa: BLE001 — commit must go on
        log.warning("worktree commit message fallback: %s", exc)
        return (step_message(flow_name=flow_name, node_label=node_label,
                             node_key=node_key, agent_name=agent_name,
                             summary=summary, run_id=run_id),
                worktrees.SYQENZA_IDENTITY)
