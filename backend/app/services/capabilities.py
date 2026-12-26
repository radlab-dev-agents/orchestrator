"""Agent capabilities — four optional behaviours an agent definition can switch on.

They are composed independently (a dict on `agents.capabilities`, no exclusive
"kind"), so an agent may bind `[[KEY]]` variables *and* accept attachments:

1. `input_vars: true` — `[[KEY]]` placeholders in the prompt and in the agent's own
   System prompt / Extra context are bound from the session map
   (`PATCH /api/sessions/{id}/vars`) when the turn is queued; a missing key refuses
   the turn instead of sending the literal `[[KEY]]` to the engine.
2. `ingest: {folder}` — files uploaded with the turn are copied into the working
   directory (a subfolder, created when missing) right before the turn runs, and
   the prompt gets a line saying where they landed.
3. `review: {base}` — the git diff against a base ref is computed at queue time,
   bound as `[[DIFF]]` / `[[BASE]]` / `[[HEAD]]` (injected as a section when the
   prompt does not reference `[[DIFF]]`), the answer is asked to end with a JSON
   verdict, and the parsed verdict lands on the turn + the notification webhook.
4. `output: {schema}` — a JSON schema rides along as `turn.output_schema` (the
   engines that can, enforce it natively) plus a fallback instruction block; on
   success the parsed object is validated, merged into the session map (so the
   next turn binds `[[field]]`) and stored as an artifact.

Everything prompt-shaped lives here so the routes stay thin and the tests can
exercise the logic without HTTP.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import time
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

import sqlalchemy as sa

from ..config import settings
from ..db import session_scope

# [[KEY]] — deliberately not `{{ … }}`: that spelling already belongs to the
# flow engine's input rendering, and `{prompt}` to the custom engine's shell
# substitution. Three syntaxes, three layers, no collisions. Letters of any
# alphabet count ([[język]]).
VAR_PATTERN = re.compile(r"\[\[(\w+)\]\]")
REVIEW_KEYS = ("DIFF", "BASE", "HEAD")     # bound by the review capability itself

MAX_DIFF_CHARS = 120_000
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# Raster images only — no SVG (it can carry scripts). Mirrors
# `services/turn_files.py` IMAGE_TYPES; kept here so the upload route can
# validate staged bytes without importing the file-viewer service.
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
MAX_ATTACHMENTS = 500          # files of one turn — an uploaded directory counts each
MAX_UPLOAD_DEPTH = 20
MAX_VARS = 50
MAX_VAR_VALUE = 4000
_UPLOAD_DIR_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8)


class CapabilityError(ValueError):
    """A capability could not do its job — routes translate this to HTTP 400."""


# --------------------------------------------------------------------------- #
#  [[KEY]] variables
# --------------------------------------------------------------------------- #
def extract_keys(prompt: str) -> list[str]:
    """Every `[[KEY]]` of the prompt, unique, in order of appearance."""
    seen: dict[str, None] = {}
    for key in VAR_PATTERN.findall(prompt or ""):
        seen[key] = None
    return list(seen)


def render_prompt(prompt: str, values: dict[str, str]) -> str:
    """Substitute every bound key; unknown keys stay as the literal `[[KEY]]`
    (the caller refuses those before we get here when input_vars is on)."""
    return VAR_PATTERN.sub(lambda m: str(values.get(m.group(1), m.group(0))),
                           prompt or "")


def missing_keys(prompt: str, values: dict[str, Any],
                 bound: dict[str, Any] | None = None) -> list[str]:
    """Keys of the prompt with neither a session value nor a server binding."""
    bound = bound or {}
    return [k for k in extract_keys(prompt)
            if k not in values and k not in bound]


def safe_folder(folder: str) -> str:
    """The ingest subfolder must stay inside the working directory."""
    folder = (folder or "").strip().strip("/")
    if not folder:
        return ""
    path = Path(folder)
    if path.is_absolute() or ".." in path.parts:
        raise CapabilityError(f"attachment folder must stay inside the working "
                              f"directory (got: {folder})")
    return str(path)


def upload_root() -> Path:
    return settings.uploads_dir


async def ensure_upload_directory(directory: Path) -> None:
    """Allow briefly missing parents on network storage to recover before upload.

    Retry only ENOENT and only before reserving a file or reading its contents.
    Permission errors, full disks and other storage failures propagate immediately.
    Waiting asynchronously lets other requests continue during recovery.
    """
    for delay in _UPLOAD_DIR_RETRY_DELAYS:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            return
        except FileNotFoundError:
            await asyncio.sleep(delay)
    directory.mkdir(parents=True, exist_ok=True)


def upload_error_detail(exc: OSError) -> str:
    if isinstance(exc, FileNotFoundError):
        return (
            "Server upload storage is unavailable. Check DATA_DIR and make sure "
            "its directory or network drive is mounted and writable."
        )
    return (
        "Could not save uploaded file. Check server storage permissions "
        "and available disk space."
    )


def is_image_name(name: str) -> bool:
    """A raster image by file extension (the only kinds previews ever show)."""
    return Path(name or "").suffix.lower() in IMAGE_TYPES


def validate_image_header(head: bytes, name: str, content_type: str = "") -> None:
    """Check the first bytes of an upload that claims to be an image.

    The client-supplied `Content-Type` is not trusted: a file whose extension
    or declared type says "image" must carry the matching magic bytes, and SVG
    is refused outright (scripts). Non-image uploads pass untouched — their
    bytes are never served as HTML either way.
    """
    ext = Path(name or "").suffix.lower()
    declared = (content_type or "").split(";")[0].strip().lower()
    if ext == ".svg" or declared == "image/svg+xml":
        raise CapabilityError("SVG images are not accepted — upload a PNG, "
                              "JPEG, GIF or WebP instead")
    if ext not in IMAGE_TYPES and not declared.startswith("image/"):
        return
    expected = IMAGE_TYPES.get(ext) or (declared if declared in IMAGE_TYPES.values() else None)
    if expected is None:
        raise CapabilityError(f"unsupported image type for {name!r} — upload a "
                              "PNG, JPEG, GIF or WebP instead")
    magic_ok = (
        (expected == "image/png" and head[:8] == b"\x89PNG\r\n\x1a\n")
        or (expected == "image/jpeg" and head[:3] == b"\xff\xd8\xff")
        or (expected == "image/gif" and head[:6] in (b"GIF87a", b"GIF89a"))
        or (expected == "image/webp" and len(head) >= 12
            and head[:4] == b"RIFF" and head[8:12] == b"WEBP"))
    if not magic_ok:
        raise CapabilityError(f"the file {name!r} does not look like a "
                              f"{expected.split('/')[1].upper()} image "
                              "(the header does not match the file type)")


def takes_files(agent) -> bool:
    """Files reach an agent only while it has "Attachments"."""
    return bool(agent is not None and (agent.capabilities or {}).get("ingest"))


def keep_out_of_git(folder: Path) -> None:
    """A folder of copied files ignores itself: no diff shows it, no merge commits it."""
    with contextlib.suppress(FileExistsError), \
            (folder / ".gitignore").open("x", encoding="utf-8") as handle:
        handle.write("*\n")


def safe_name(name: str) -> str:
    """A file or directory name that is safe to create (no separators, no dot-dirs)."""
    cleaned = re.sub(r"[^\w.\- ]+", "_", name or "").strip()[:120]
    return "attachment" if cleaned in ("", ".", "..") else cleaned


def safe_upload_path(path: str) -> list[str]:
    """The segments of a file's path inside an uploaded directory.

    This is the browser's `webkitRelativePath` ("project/src/app.py"). It has to
    stay inside that directory, and may not plant files into a `.git`.
    """
    parts = path.replace("\\", "/").split("/")
    if len(parts) > MAX_UPLOAD_DEPTH or any(part in ("", ".", "..", ".git") for part in parts):
        raise CapabilityError(f"unsafe upload path: {path[:200]}")
    return [safe_name(part) for part in parts]


def _upload_meta(session_id: str, upload_id: str) -> Path:
    return upload_root() / session_id / ".meta" / f"{upload_id}.json"


def remember_upload_dir(session_id: str, upload_id: str, subdir: str) -> None:
    """Where inside an uploaded directory a staged file sits (kept beside it)."""
    meta = _upload_meta(session_id, upload_id)
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({"subdir": subdir}), encoding="utf-8")


def upload_dir_of(session_id: str, upload_id: str) -> str:
    try:
        data = json.loads(_upload_meta(session_id, upload_id).read_text(encoding="utf-8"))
        return safe_folder(str(data["subdir"]))
    except (OSError, ValueError, KeyError, TypeError):
        return ""                      # a single file (or an unreadable note)


async def purge_orphan_uploads(*, max_age_hours: float = 24) -> int:
    """Delete staged uploads no turn ever claimed, older than `max_age_hours`.

    An upload that is never sent with a turn leaves its bytes under
    `upload_root()/{session_id}/` forever; without this the staging area grows
    without bound. Files still referenced by an Artifact (queued turns point
    at the staged path, delivered turns keep it in `meta["staged"]`) and fresh
    uploads are kept. The `.meta` sidecars of removed files go with them.
    """
    from ..models import Artifact

    root = upload_root()
    if not root.is_dir():
        return 0
    referenced: set[str] = set()
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(Artifact.path, Artifact.meta))).all()
        for path, meta in rows:
            if path:
                referenced.add(str(Path(path).resolve()))
            staged = (meta or {}).get("staged")
            if staged:
                referenced.add(str(Path(staged).resolve()))
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for session_dir in root.iterdir():
        if not session_dir.is_dir():
            continue
        for stored in list(session_dir.iterdir()):
            if stored.is_dir():
                continue
            try:
                if stored.stat().st_mtime >= cutoff:
                    continue
                if str(stored.resolve()) in referenced:
                    continue
            except OSError:
                continue
            stored.unlink(missing_ok=True)
            removed += 1
        # Sidecars of files just removed (or long gone) are orphans too.
        meta_dir = session_dir / ".meta"
        if meta_dir.is_dir():
            for sidecar in list(meta_dir.iterdir()):
                if sidecar.is_file() and sidecar.stem not in {
                        p.name for p in session_dir.iterdir() if p.is_file()}:
                    try:
                        if sidecar.stat().st_mtime < cutoff:
                            sidecar.unlink(missing_ok=True)
                    except OSError:
                        pass
    return removed


def planned_attachment(folder: str, subdir: str, name: str) -> tuple[str, str]:
    """(path, uploaded directory or "") of a staged file, relative to the workspace."""
    tree = str(Path(folder) / Path(subdir).parts[0]) if subdir else ""
    return str(Path(folder) / subdir / name), tree


def attachment_hints(files: list[tuple[str, str]]) -> list[str]:
    """Prompt lines for uploads: one per single file, one per uploaded directory —
    a directory of 300 files must not become 300 lines of the prompt."""
    counts = Counter(tree for _, tree in files if tree)
    lines: list[str] = []
    listed: set[str] = set()
    for path, tree in files:
        if not tree:
            lines.append(f"[attachment] {path}")
        elif tree not in listed:
            listed.add(tree)
            plural = "s" if counts[tree] != 1 else ""
            lines.append(f"[attachment] {tree}/ (directory, {counts[tree]} file{plural})")
    return lines


def free_name(directory: Path, name: str, *, is_dir: bool = False) -> str:
    """`name`, or `name-1`, `name-2`, … — the first one not taken in `directory`."""
    stem, suffix = (name, "") if is_dir else (Path(name).stem, Path(name).suffix)
    candidate, counter = name, 1
    while (directory / candidate).exists():
        candidate = f"{stem}-{counter}{suffix}"
        counter += 1
    return candidate


# --------------------------------------------------------------------------- #
#  Review — the diff, computed at queue time
# --------------------------------------------------------------------------- #
async def _git(cwd: Path, *args: str, timeout: float = 15) -> str:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat", PAGER="cat")
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(cwd), *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        raise CapabilityError(
            f"git {' '.join(args)} timed out after {timeout}s") from None
    if proc.returncode != 0:
        message = (err.decode(errors="replace") or
                   f"git {' '.join(args)} failed with {proc.returncode}").strip()
        raise CapabilityError(message[:300])
    return out.decode(errors="replace")


async def compute_review(base_dir: str, ref: str) -> dict[str, str]:
    """`{DIFF, BASE, HEAD}` of `merge-base(ref, HEAD)…HEAD` in the working copy.

    Computed at queue time against the shared directory — a worktree created
    later for the turn checks out the same commit, so the numbers hold.
    """
    base = Path(base_dir or "").expanduser()
    if not str(base_dir or "").strip():
        raise CapabilityError("no working directory — set one on the agent or "
                              "the project before using review mode")
    if not base.is_dir():
        raise CapabilityError(f"the working directory does not exist: {base}")
    try:
        await _git(base, "rev-parse", "--git-dir")
    except CapabilityError:
        raise CapabilityError(f"not a git repository: {base}") from None
    try:
        merge = (await _git(base, "merge-base", ref, "HEAD")).strip()
    except CapabilityError:
        raise CapabilityError(
            f"cannot find a merge-base with '{ref}' — fetch the branch or fix "
            f"the agent's review base") from None
    head = (await _git(base, "rev-parse", "--short", "HEAD")).strip()
    base_short = (await _git(base, "rev-parse", "--short", merge)).strip()
    diff = (await _git(base, "diff", "--no-ext-diff", "--unified=3",
                       merge, "HEAD")).strip()
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n… [diff truncated]"
    return {"DIFF": diff or "(no changes)",
            "BASE": base_short, "HEAD": head}


def review_instructions(base: str, head: str) -> str:
    return (f"\n\n--- Review instructions ---\n"
            f"You are reviewing the changes between {base} and {head} "
            f"(the diff is in this prompt). Judge only what the diff shows. "
            f"End your answer with a single JSON object and nothing after it:\n"
            f'{{"verdict": "approve" | "request_changes", '
            f'"summary": "<one paragraph>", "issues": ["<specific finding>", …]}}')


def output_instructions(schema: dict) -> str:
    return ("\n\n--- Output ---\nRespond with ONE single JSON object that "
            "matches this JSON Schema and nothing else:\n"
            + json.dumps(schema, ensure_ascii=False))


# --------------------------------------------------------------------------- #
#  Queue-time preparation — shared by POST …/turns and the flow engine
# --------------------------------------------------------------------------- #
class UnboundVarsError(CapabilityError):
    """A [[KEY]] has neither a session value nor a node override."""


async def review_base_dir(db, session, agent) -> str:
    """Where the review diff is computed: the session's directory first (a flow
    run points at its worktree), then the agent's, then the project root."""
    base = ((getattr(session, "working_dir", "") or "").strip()
            or ((agent.working_dir if agent is not None else "") or "").strip())
    if not base and getattr(session, "project_id", None):
        from ..models import Project
        project = await db.get(Project, session.project_id)
        base = project.root_path if project else ""
    return base


def capability_values(session, agent, overrides: dict | None = None) -> dict[str, str]:
    """The [[KEY]] map: the session's, then the node's overrides — the node,
    being the run-level setting, wins."""
    values = dict(getattr(session, "vars", None) or {})
    for key, value in ((overrides or {}).get("vars") or {}).items():
        values[str(key)] = str(value)
    return values


def bind_prompt(prompt: str, values: dict[str, Any], *, require: bool) -> tuple[str, list[str]]:
    """Substitute every [[KEY]] that has a value; returns the rendered prompt
    plus the keys the prompt referenced *before* binding. With require=True an
    unbound key raises UnboundVarsError instead of shipping the literal token."""
    referenced = extract_keys(prompt)
    if require:
        missing = [key for key in referenced if key not in values]
        if missing:
            raise UnboundVarsError(
                "unbound prompt variable(s): "
                + ", ".join(f"[[{key}]]" for key in missing))
    return render_prompt(prompt, values), referenced


def review_settings(agent_caps: dict | None,
                    overrides: dict | None = None) -> dict | None:
    """The effective review config: the agent must have the capability on (a
    stale node override after switching agents never enables it by itself),
    and the node's base wins over the agent's. None = off."""
    agent_review = (agent_caps or {}).get("review") or {}
    if not agent_review:
        return None
    node_review = (overrides or {}).get("review") or {}
    base = str(node_review.get("base") or agent_review.get("base") or "main")
    return {"base": base}


def output_schema_for(node_schema: Any, agent_caps: dict | None) -> dict | None:
    """The schema a turn carries: the node's when it has one, else the agent's
    — the same node-over-agent rule as every other capability field."""
    if isinstance(node_schema, dict) and node_schema:
        return node_schema
    agent_schema = ((agent_caps or {}).get("output") or {}).get("schema")
    return agent_schema if isinstance(agent_schema, dict) and agent_schema else None


def append_capability_sections(prompt: str, *, referenced: list[str],
                               auto: dict[str, str], review_cfg: dict | None,
                               schema: dict | None) -> str:
    """The blocks appended after the prompt proper. They are added *after* the
    optional {{ }} render on purpose: a diff full of braces must never be fed
    back through a template pass."""
    if review_cfg:
        if "DIFF" not in referenced:
            prompt += (f'\n\n<diff base="{auto["BASE"]}..HEAD">\n'
                       f"{auto['DIFF']}\n</diff>")
        prompt += review_instructions(auto["BASE"], auto["HEAD"])
    if isinstance(schema, dict):
        prompt += output_instructions(schema)
    return prompt


def role_prompts(agent) -> dict[str, str]:
    """The agent's own prompts, which go to the engine besides the task."""
    return {name: (getattr(agent, name, "") or "") for name in ("system_prompt", "skill_prompt")}


def _rendered(value: str, render_fn) -> str:
    """One [[KEY]] value as the {{ }} render of the flow would leave it."""
    if render_fn is None or ("{{" not in value and "{%" not in value):
        return value
    try:
        return render_fn(value)
    except ValueError:          # broken template: the render of the prompt reports it
        return value


class PreparedPrompt(NamedTuple):
    prompt: str
    schema: dict | None
    role: dict | None = None    # the agent's prompts with [[KEY]] bound; None = as defined


async def prepare_prompt(db, session, agent, raw_prompt: str, *,
                         overrides: dict | None = None,
                         node_schema: Any = None,
                         render_fn=None,
                         empty_is_missing: bool = False) -> PreparedPrompt:
    """Everything that happens to a prompt at queue time, in one order:

    1. the review diff (node base > agent base), 2. `[[KEY]]` binding (node
    vars > session vars, auto-bound review keys exempt), 3. the optional
    `{{ }}` render — a flow node's templates, so a var value may itself
    contain `{{ inputs.x }}` and bind per run —, 4. the diff section,
    review instructions and output block, appended last.

    With `input_vars` the agent's own prompts are bound too (returned as `role`).
    A flow step passes `empty_is_missing`: a value that renders to nothing is no value.

    Raises CapabilityError (review) or UnboundVarsError (variables); a
    render_fn may raise whatever it raises (TemplateRenderError).
    """
    caps = (agent.capabilities or {}) if agent is not None else {}
    overrides = overrides if isinstance(overrides, dict) else {}
    auto: dict[str, str] = {}
    review_cfg = review_settings(caps, overrides)
    if review_cfg:
        base_dir = await review_base_dir(db, session, agent)
        auto = await compute_review(base_dir, review_cfg["base"])
    values = capability_values(session, agent, overrides)
    require = bool(caps.get("input_vars"))
    own = role_prompts(agent) if require else {}
    role = None
    if require:
        filled = {key: _rendered(value, render_fn) for key, value in values.items()} | auto
        if empty_is_missing:
            filled = {key: value for key, value in filled.items()
                      if value.strip() or key in auto}
        # One refusal for the task and for the agent's own prompts.
        bind_prompt("\n".join([raw_prompt, *own.values()]), filled, require=True)
        role = {name: render_prompt(text, filled) for name, text in own.items()}
    prompt, referenced = bind_prompt(raw_prompt, {**values, **auto}, require=False)
    referenced = list(dict.fromkeys(referenced + extract_keys("\n".join(own.values()))))
    schema = output_schema_for(node_schema, caps)
    if render_fn is not None:
        prompt = render_fn(prompt)
    prompt = append_capability_sections(prompt, referenced=referenced,
                                        auto=auto, review_cfg=review_cfg,
                                        schema=schema)
    return PreparedPrompt(prompt, schema, role)


# --------------------------------------------------------------------------- #
#  Parsing answers (verdict + extractor share the same scanner)
# --------------------------------------------------------------------------- #
def parse_json_block(text: str) -> dict[str, Any] | None:
    """The last JSON object in an answer: a ```json fence wins, otherwise the
    first `{` that decodes. Returns None when nothing object-shaped is there."""
    text = (text or "").strip()
    if not text:
        return None
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = list(reversed(fenced))
    first_brace = text.find("{")
    if first_brace >= 0:
        candidates.append(text[first_brace:])
    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            obj, _ = decoder.raw_decode(candidate.lstrip())
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def validate_schema(data: Any, schema: dict) -> list[str]:
    """A deliberate subset of JSON Schema: object/required/property types.

    Enough to catch a wrong or partial extract without pulling in a validator
    dependency; the engines that enforce natively already did the hard part.
    """
    errors: list[str] = []
    if not isinstance(schema, dict):
        return ["schema is not an object"]
    if schema.get("type") == "object" and not isinstance(data, dict):
        return [f"expected an object, got {type(data).__name__}"]
    if not isinstance(data, dict):
        return errors
    for key in schema.get("required") or []:
        if key not in data:
            errors.append(f"missing required field: {key}")
    types = {"string": str, "number": (int, float), "boolean": bool,
             "array": list, "object": dict}
    for key, prop in (schema.get("properties") or {}).items():
        if key not in data or not isinstance(prop, dict):
            continue
        expected = types.get(prop.get("type"))
        if (expected and not isinstance(data[key], expected)) or (
                prop.get("type") == "number" and isinstance(data[key], bool)):
            errors.append(f"field {key}: expected {prop.get('type')}, "
                          f"got {type(data[key]).__name__}")
    return errors


# --------------------------------------------------------------------------- #
#  Ingest — deliver the uploads into the workspace when the turn starts
# --------------------------------------------------------------------------- #
async def deliver_attachments(turn_id: str, cwd: str, prompt: str) -> str:
    """Copy this turn's uploads into the working directory (the folder the
    agent had when the turn was queued), then name them in the prompt.

    Runs after `_resolve_cwd`, so the directory — and any worktree — exists.
    Re-entrant: a resumed or retried turn keeps the copies it already has, and
    copies the staged file again only when its copy is gone.
    """
    from ..models import Artifact

    planned: list[tuple[str, str]] = []      # what the queued prompt names
    files: list[tuple[str, str]] = []        # where the files really are
    notes: list[str] = []
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(Artifact).where(Artifact.turn_id == turn_id,
                                      Artifact.kind == "attachment")
            .order_by(Artifact.created_at))).scalars().all()
        root = Path(cwd).resolve()
        trees: dict[tuple[str, str], str] = {}   # (folder, directory) -> name used here
        for row in rows:
            meta = dict(row.meta or {})
            name = safe_name(meta.get("name") or Path(row.path).name)
            try:
                folder = safe_folder(meta.get("folder") or "")
                subdir = safe_folder(meta.get("subdir") or "")
            except CapabilityError as exc:
                notes.append(f"[attachment skipped: {exc}]")
                continue
            planned.append(planned_attachment(folder, subdir, name))
            done = Path(meta["copied_to"]) if meta.get("copied_to") else None
            if done and done.is_file() and root in done.resolve().parents:
                files.append((str(done.resolve().relative_to(root)), meta.get("tree") or ""))
                continue
            src = Path(meta.get("staged") or row.path)
            if not src.is_file():
                notes.append(f"[attachment missing: {name}]")
                continue
            target_dir, tree = root / folder, ""
            if subdir:
                top, *rest = Path(subdir).parts
                if (folder, top) not in trees:
                    # never mix an uploaded directory into one that is already there
                    trees[folder, top] = free_name(target_dir, top, is_dir=True)
                tree = str(Path(folder) / trees[folder, top])
                target_dir = target_dir.joinpath(trees[folder, top], *rest)
            target_dir = target_dir.resolve()
            if target_dir != root and root not in target_dir.parents:
                notes.append(f"[attachment skipped: folder escapes the "
                             f"working directory: {meta.get('folder')}]")
                continue
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / free_name(target_dir, name)
            shutil.copy2(src, target)
            row.path = str(target)
            row.meta = meta | {"staged": str(src), "copied_to": str(target), "tree": tree}
            files.append((str(target.relative_to(root)), tree))
        await db.flush()
    hints = attachment_hints(files) + notes
    if not hints:
        return prompt
    # Replace the queue-time lines: a file may have landed under another name
    # (never overwrite), and the engine should read the right one.
    lines = (prompt or "").rstrip().split("\n")
    for line in attachment_hints(planned):
        for index in range(len(lines) - 1, -1, -1):
            if lines[index] == line:
                del lines[index]
                break
    return "\n".join(lines).rstrip() + "\n\n" + "\n".join(hints)


# --------------------------------------------------------------------------- #
#  Finalize — verdict + extract, called from the runner's transaction
# --------------------------------------------------------------------------- #
async def finalize_capabilities(db, turn, session, agent) -> list[dict]:
    """Called with the turn's final status, inside the finalize transaction.

    Returns the notifications to fire *after* the commit (a webhook POST does
    not belong inside an open transaction). Silent when the capability is off
    or the answer carries no parseable object.
    """
    from ..models import Artifact

    caps = (agent.capabilities or {}) if agent is not None else {}
    notes: list[dict] = []
    if turn.status != "succeeded":
        return notes

    review = caps.get("review") or {}
    if review:
        verdict = parse_json_block(turn.result_text or "")
        value = (verdict or {}).get("verdict")
        if isinstance(value, str) and value:
            meta = {
                "verdict": value,
                "summary": str((verdict or {}).get("summary") or "")[:600],
                "issues": [str(i)[:300] for i in
                           ((verdict or {}).get("issues") or [])][:20],
                "base": str(review.get("base") or "main"),
            }
            db.add(Artifact(turn_id=turn.id, kind="review_verdict",
                            path="", meta=meta))
            notes.append({"kind": "review.verdict",
                          "title": f"Review verdict: {value}",
                          "data": {"turn_id": turn.id,
                                   "session_id": turn.session_id, **meta}})

    output_cfg = caps.get("output") or {}
    schema = output_cfg.get("schema")
    if isinstance(schema, dict):
        data = (turn.output or {}).get("structured")
        if not isinstance(data, dict):
            data = parse_json_block(turn.result_text or "")
        if isinstance(data, dict):
            errors = validate_schema(data, schema)
            properties = schema.get("properties") or {}
            fields = {k: data[k] for k in properties if k in data} \
                if properties else dict(data)
            db.add(Artifact(turn_id=turn.id, kind="extract", path="",
                            meta={"fields": sorted(fields), "errors": errors}))
            if session is not None and not errors:
                merged = dict(session.vars or {})
                for key, value in fields.items():
                    merged[key] = value if isinstance(value, str) \
                        else json.dumps(value, ensure_ascii=False)
                session.vars = merged
    await db.flush()
    return notes
