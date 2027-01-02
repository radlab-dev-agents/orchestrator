"""The Helper on a merge that stopped: why it did, and what the file should hold now.

The model never writes a whole file. It gets every conflict with the lines around it and
with what each side was *for* (the task of the step, its own summary, the commits), and
answers conflict by conflict; the resolver puts the answers in as ordinary decisions.
Nothing is cut without a word: a conflict too long to be sent is left to the human.
"""
from __future__ import annotations

import re

import sqlalchemy as sa

from ..models import Flow, FlowRun, NodeRun, PlanRun, PlanStepRun
from . import helper, merge_conflict, versions
from .worktrees import GitError

AROUND = 30                 # lines shown before and after a conflict
MAX_CONFLICT = 24_000       # characters of one conflict; a longer one is for a human
MAX_BATCH = 30_000          # characters of conflicts in one question
MAX_STEPS = 6               # steps of a run told about, the newest first
MAX_PROMPT = 1500
MAX_SUMMARY = 1500

_ANSWER = re.compile(r"^=== CONFLICT (\d+) ===[ \t]*\n(.*?)^=== END \1 ===", re.S | re.M)
_PARTS = re.compile(r"\s*DECISION:[ \t]*(\w+)[ \t]*\n\s*WHY:[ \t]*([^\n]*)\n(?:\s*RESULT:[ \t]*\n(.*))?\Z", re.S)
_MARKER = re.compile(r"^(<{7}|>{7}|\|{7})( |$)|^={7}$", re.M)


def conflicts(text: str) -> list[dict]:
    """The conflicts of a file with markers, in the order (and by the rules) the resolver
    numbers them: see `parseHunks` in merge-model.js."""
    found: list[dict] = []
    plain: list[str] = []
    now: dict | None = None
    waiting: list[dict] = []                     # conflicts that still collect lines after them
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        if now is None:
            if line.startswith("<<<<<<<"):
                now = {"ours": [], "base": None, "theirs": [], "section": "ours",
                       "before": plain[-AROUND:], "after": [], "raw": [raw]}
                plain, waiting = [], []
            else:
                plain.append(raw)
                for item in waiting:
                    if len(item["after"]) < AROUND:
                        item["after"].append(raw)
            continue
        now["raw"].append(raw)
        if now["section"] == "ours" and (line == "|||||||" or line.startswith("||||||| ")):
            now["base"], now["section"] = [], "base"
        elif now["section"] != "theirs" and line == "=======":
            now["section"] = "theirs"
        elif now["section"] == "theirs" and line.startswith(">>>>>>>"):
            found.append(now)
            waiting, now = [now], None
        else:
            now[now["section"]].append(raw)
    return found


def _find(lines: list[str], part: list[str], start: int) -> int:
    """Where `part` begins in `lines`, when it is there exactly once."""
    hits = [i for i in range(start, len(lines) - len(part) + 1) if lines[i:i + len(part)] == part]
    return hits[0] if len(hits) == 1 else -1


def add_base(found: list[dict], base: str) -> None:
    """What stood there before both sides, for conflicts git wrote without it. Looked up by
    the lines around; when they do not point at one place, nothing is claimed."""
    lines, at = base.split("\n"), 0
    for item in found:
        if item["base"] is not None or not base:
            continue
        start = end = -1
        for size in range(min(8, len(item["before"])), 1, -1):
            hit = _find(lines, item["before"][-size:], at)
            if hit >= 0:
                start = hit + size
                break
        for size in range(min(8, len(item["after"])), 1, -1):
            if start < 0:
                break
            hit = _find(lines, item["after"][:size], start)
            if hit >= 0:
                end = hit
                break
        if 0 <= start <= end:
            item["base"], at = lines[start:end], end


def _conflict_text(number: int, item: dict) -> str:
    def part(title: str, lines: list[str] | None) -> str:
        if lines is None:
            return ""
        return f"--- {title} ---\n" + ("\n".join(lines) if lines else "(nothing)") + "\n"
    return (f"=== CONFLICT {number} ===\n"
            + part("lines before (stay as they are)", item["before"])
            + part("BASE", item["base"]) + part("OURS", item["ours"]) + part("THEIRS", item["theirs"])
            + part("lines after (stay as they are)", item["after"]))


def _cut(text: str, limit: int, *, end: bool = False) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "[…] " + text[-limit:] if end else text[:limit] + " […]"


# --- what each side was for ---------------------------------------------------------------
def _step_text(label: str, prompt: str, summary: str) -> str:
    out = f"Step “{label}”."
    if prompt.strip():
        out += f"\nIts task: {_cut(prompt, MAX_PROMPT)}"
    if summary.strip():
        out += f"\nWhat it says it did: {_cut(summary, MAX_SUMMARY, end=True)}"
    return out


async def _steps(db, run: FlowRun, path: str) -> dict[str, str]:
    """Steps of a run that changed the file → their task and their own summary."""
    nodes = {n.get("key"): n for n in (await versions.graph_for_run(db, run)).get("nodes") or []}
    rows = (await db.execute(sa.select(NodeRun).where(NodeRun.flow_run_id == run.id)
                             .order_by(NodeRun.finished_at.desc()))).scalars()
    told = {}
    for row in rows:
        outputs = row.outputs or {}
        node = nodes.get(row.node_key) or {}
        if path in ((outputs.get("handover") or {}).get("files") or []):
            told[row.node_key] = _step_text(node.get("label") or row.node_key,
                                            str(node.get("prompt") or ""), str(outputs.get("text") or ""))
    return dict(list(told.items())[:MAX_STEPS])


async def _goal(db, run: FlowRun) -> str:
    flow = await db.get(Flow, run.flow_id)
    lines = [f"Flow “{flow.name}”. {_cut(flow.description or '', 600)}".strip()] if flow else []
    lines += [f"Input {key}: {_cut(str(value), 1200)}" for key, value in list((run.inputs or {}).items())[:6]
              if isinstance(value, (str, int, float)) and str(value).strip()]
    return "\n".join(lines)


async def purpose(db, path: str, *, node: NodeRun | None = None, run: FlowRun | None = None,
                  plan: PlanRun | None = None) -> dict[str, str]:
    """{goal, ours, theirs}: why the two sides changed this file. For a step `ours` is the
    run it is merged into; for a run or a plan it is the target branch."""
    if node is not None:
        run = await db.get(FlowRun, node.flow_run_id)
        steps = await _steps(db, run, path)
        nodes = (await versions.graph_for_run(db, run)).get("nodes") or []
        own = next((n for n in nodes if n.get("key") == node.node_key), {})
        steps.pop(node.node_key, None)
        return {"goal": await _goal(db, run), "ours": "\n\n".join(steps.values()),
                "theirs": _step_text(own.get("label") or node.node_key, str(own.get("prompt") or ""),
                                     str((node.outputs or {}).get("text") or ""))}
    if run is not None:
        return {"goal": await _goal(db, run), "ours": "",
                "theirs": "\n\n".join((await _steps(db, run, path)).values())}
    told, goals = [], [f"Plan “{plan.chain_name}”."]
    for step in (await db.execute(sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan.id)
                                  .order_by(PlanStepRun.position.desc()))).scalars():
        flow_run = await db.get(FlowRun, step.flow_run_id) if step.flow_run_id else None
        if flow_run is not None:
            own = list((await _steps(db, flow_run, path)).values())
            if own:
                goals.append(await _goal(db, flow_run))
            told += own
    return {"goal": "\n".join(goals[:4]), "ours": "", "theirs": "\n\n".join(told[:MAX_STEPS])}


async def _material(base_root: str, path: str, why: dict[str, str], instruction: str) -> str:
    """Everything but the conflicts themselves."""
    parts = [f"File: {path}"]
    if instruction.strip():
        parts.append(f"What the user wants the result to be (this comes first):\n{instruction.strip()}")
    if why["goal"]:
        parts.append(f"The goal of it all:\n{why['goal']}")
    for side, rev, name in (("ours", "HEAD", "OURS, the branch that receives the changes"),
                            ("theirs", "MERGE_HEAD", "THEIRS, the changes coming in")):
        commits = await merge_conflict.commit_notes(base_root, path, rev)
        text = "\n".join(x for x in (why[side], f"Commits to this file:\n{commits}" if commits else "") if x)
        parts.append(f"Purpose of {name}:\n{text or '(not known — judge by the lines)'}")
    return "\n\n".join(parts)


# --- the answers --------------------------------------------------------------------------
def read_answers(text: str) -> dict[int, dict]:
    """Conflict number → {lines, why, ask}. One without its END line was cut off: no answer."""
    out = {}
    for number, body in _ANSWER.findall(text.replace("\r\n", "\n")):
        match = _PARTS.match(body)
        if not match:
            continue
        decision, why, result = match.group(1).lower(), match.group(2).strip(), match.group(3)
        if decision == "ask" or result is None:
            out[int(number)] = {"lines": None, "ask": True,
                                "why": why or "The two sides exclude each other here."}
            continue
        lines = result.removesuffix("\n").split("\n") if result else []
        if len(lines) > 1 and lines[0].startswith("```") and lines[-1].strip() == "```":
            lines = lines[1:-1]
        if _MARKER.search("\n".join(lines)):
            out[int(number)] = {"lines": None, "ask": True,
                                "why": "The answer still had conflict markers in it, so it was not used."}
            continue
        out[int(number)] = {"lines": lines, "ask": False, "why": why}
    return out


def _batches(wanted: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    out: list[list[tuple[int, str]]] = []
    size = 0
    for number, text in wanted:
        if not out or size + len(text) > MAX_BATCH:
            out.append([])
            size = 0
        out[-1].append((number, text))
        size += len(text)
    return out


async def _prepare(db, conflict: dict, path: str, why: dict[str, str], instruction: str):
    if (await helper.get_settings(db)).get("merge_helper") is False:
        raise helper.HelperNotConfigured("the merge helper is disabled in Settings")
    base_root = conflict["base_root"]
    version = await merge_conflict.file_versions(base_root, path)
    if version["binary"] or version["ours_missing"] or version["theirs_missing"]:
        raise helper.HelperBadRequest("the Helper can only work on text both sides still have")
    found = conflicts(version["current"])
    if not found:
        raise GitError("this file has no conflict left")
    add_base(found, version["base"])
    return found, await _material(base_root, path, why, instruction)


async def resolve(db, conflict: dict, path: str, why: dict[str, str], instruction: str = "",
                  only: list[int] | None = None):
    """Events: `hunk` {index, lines, why, ask} for each conflict asked about (`only`, from 0),
    as soon as it is known, with the provider's `thinking` in between."""
    found, material = await _prepare(db, conflict, path, why, instruction)
    wanted = []
    for index, item in enumerate(found):
        if only is not None and index not in only:
            continue
        if len("\n".join(item["raw"])) > MAX_CONFLICT:
            yield {"type": "hunk", "index": index, "lines": None, "ask": True,
                   "why": "This conflict is too long for the Helper — decide it by hand."}
            continue
        wanted.append((index + 1, _conflict_text(index + 1, item)))
    for batch in _batches(wanted):
        text = ""
        async for event in helper.stream_events(db, "merge_resolve", {
                "text": f"{material}\n\n" + "\n".join(t for _, t in batch)}):
            if event["type"] == "delta":
                text += event["text"]
                yield {"type": "writing"}
            else:
                yield event
        answers = read_answers(text)
        for number, _ in batch:
            yield {"type": "hunk", "index": number - 1, **(answers.get(number) or {
                "lines": None, "ask": True, "why": "The Helper gave no usable answer for this one."})}


async def explain(db, conflict: dict, path: str, why: dict[str, str], instruction: str = ""):
    """Events of one Markdown answer: why it stopped and what each side was after."""
    found, material = await _prepare(db, conflict, path, why, instruction)
    texts = [(i + 1, _conflict_text(i + 1, item)) for i, item in enumerate(found)
             if len("\n".join(item["raw"])) <= MAX_CONFLICT]
    if not texts:
        raise helper.HelperBadRequest("the conflicts of this file are too long for the Helper")
    shown = _batches(texts)[0]
    left = len(found) - len(shown)
    note = f"\n\n({left} more conflicts of this file are not shown to you; say so.)" if left else ""
    async for event in helper.stream_events(db, "merge_explain", {
            "text": f"{material}\n\n" + "\n".join(t for _, t in shown) + note}):
        yield event
