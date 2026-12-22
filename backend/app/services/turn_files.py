"""The files an answer names: find them under the turn's directories and serve them.

Nothing outside those directories is reachable: every path is resolved (symlinks
included) before it is compared with the roots. The copies of agent files are
removed after each turn; a path into `agent-files/<id>/` then shows the stored
original.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from ..config import settings
from ..models import Agent, ChatSession, Project, Turn
from . import agent_files

# Not searched when a path is not where it was written from.
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache",
             ".pytest_cache", ".ruff_cache", ".tox", ".next"}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}   # no SVG: it can carry scripts
MAX_INDEXED = 40_000
INDEX_TTL = 20.0
MAX_MATCHES = 12
TEXT_LIMIT = 400_000
LIST_LIMIT = 1000
_LINE = re.compile(r"(?::(\d+)(?:[-:]\d+)*|#L(\d+)(?:-L?\d+)?)$")
_index_cache: dict[str, tuple[float, dict[str, list[tuple[str, ...]]]]] = {}


@dataclass
class Places:
    roots: list[Path]           # existing directories, the most specific first
    origins: list[str]          # where the turn worked (a worktree may be gone by now)
    # where an agent file was copied to → the stored folder it came from
    copies: dict[Path, Path] = field(default_factory=dict)


async def places(db, turn: Turn) -> Places:
    session = await db.get(ChatSession, turn.session_id)
    agent = await db.get(Agent, session.agent_id) if session else None
    if agent is not None and agent.runner_id:
        return Places([], [])                     # the files are on another machine
    project_id = (session.project_id if session else None) or (agent and agent.project_id)
    project = await db.get(Project, project_id) if project_id else None
    origins = [turn.worktree_path or "", turn.working_dir or ""]
    candidates = [*origins, (turn.output or {}).get("base_root"),
                  session.working_dir if session else "",
                  agent.working_dir if agent else "",
                  project.root_path if project else ""]
    roots: list[Path] = []
    for raw in candidates:
        if not raw:
            continue
        try:
            real = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if real.is_dir() and real != Path(real.anchor) and real not in roots:
            roots.append(real)
    found = [o for o in origins if o]
    copies: dict[Path, Path] = {}
    for ref in agent_files.clean_refs(agent.files if agent else None):
        stored = (settings.agent_files_dir / ref["batch"]).resolve()
        for base in [*roots, *(Path(o) for o in found if Path(o).is_absolute())]:
            copies[base / agent_files.FOLDER / ref["batch"][4:]] = stored
    return Places(roots, found, copies)


def _copy_of(where: Places, path: Path, want_dir: bool = False) -> tuple[Path, Path] | None:
    """(stored file, stored folder) for a path into a copy that is gone."""
    for copy, stored in where.copies.items():
        if path == copy or copy in path.parents:
            real = _real(stored / path.relative_to(copy), stored, want_dir)
            return (real, stored) if real else None
    return None


def _copy_entry(real: Path, shown: Path, line: int | None = None) -> dict:
    """The entry of a stored file under the path its copy had."""
    is_dir = real.is_dir()
    name = "/".join(shown.parts[shown.parts.index(agent_files.FOLDER):])
    return {"path": str(shown), "name": name + ("/" if is_dir else ""),
            "kind": "dir" if is_dir else "file",
            "size": None if is_dir else real.stat().st_size, "line": line}


def _search_copies(where: Places, parts: tuple[str, ...], line: int | None,
                   want_dir: bool) -> list[dict]:
    """A name or a tail of a path, looked up among the stored originals."""
    out: list[dict] = []
    seen: set[Path] = set()
    for copy, stored in where.copies.items():
        if stored in seen:
            continue
        seen.add(stored)
        for rel in sorted(_index(stored).get(parts[-1], []), key=lambda rel: (len(rel), rel)):
            full = (agent_files.FOLDER, copy.name, *rel)
            if full[-len(parts):] == parts and (
                    real := _real(stored.joinpath(*rel), stored, want_dir)):
                out.append(_copy_entry(real, copy.joinpath(*rel), line))
    return out[:MAX_MATCHES]


def _inside(path: Path, roots: list[Path]) -> Path | None:
    """The root that holds `path` (already resolved), or None."""
    return next((root for root in roots if path == root or root in path.parents), None)


def _real(path: Path, root: Path, want_dir: bool = False) -> Path | None:
    try:
        real = path.resolve()
        if _inside(real, [root]) is None or not (real.is_dir() or real.is_file()):
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return None if want_dir and not real.is_dir() else real


def _entry(real: Path, root: Path, line: int | None = None) -> dict:
    is_dir = real.is_dir()
    name = real.relative_to(root).as_posix()
    name = root.name if name == "." else name
    try:
        size = None if is_dir else real.stat().st_size
    except OSError:
        size = None
    return {"path": str(real), "name": name + ("/" if is_dir else ""),
            "kind": "dir" if is_dir else "file", "size": size, "line": line}


def _index(root: Path) -> dict[str, list[tuple[str, ...]]]:
    """name → relative paths of everything under `root` (bounded, kept briefly)."""
    now = time.monotonic()
    cached = _index_cache.get(str(root))
    if cached and now - cached[0] < INDEX_TTL:
        return cached[1]
    names: dict[str, list[tuple[str, ...]]] = {}
    count = 0
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        parts = Path(base).relative_to(root).parts
        for name in (*dirs, *files):
            names.setdefault(name, []).append((*parts, name))
        count += len(dirs) + len(files)
        if count >= MAX_INDEXED:
            break
    if len(_index_cache) >= 16:
        _index_cache.clear()
    _index_cache[str(root)] = (now, names)
    return names


def resolve(where: Places, candidate: str) -> list[dict]:
    """Which files/directories `candidate` means — none when it names nothing."""
    text = candidate.strip()
    if text.startswith("file://"):
        text = unquote(text[len("file://"):])
    line = None
    found = _LINE.search(text)
    if found:
        line = int(found.group(1) or found.group(2))
        text = text[:found.start()]
    want_dir = text.endswith("/")
    text = text.rstrip("/")
    if not text or len(text) > 400 or any(c in text for c in "\0\n\r"):
        return []
    try:
        return _resolve(where, os.path.expanduser(text), line, want_dir)
    except (OSError, ValueError, RuntimeError):     # a name too long for the disk, …
        return []


def _resolve(where: Places, text: str, line: int | None, want_dir: bool) -> list[dict]:
    path = Path(text)
    if path.is_absolute():
        for root in where.roots:
            real = _real(path, root, want_dir)
            if real:
                return [_entry(real, root, line)]
        if hit := _copy_of(where, path, want_dir):
            return [_copy_entry(hit[0], path, line)]
        for origin in where.origins:        # the worktree is gone: the same file in the repo
            if path.is_relative_to(origin) and path != Path(origin):
                rest = path.relative_to(origin)
                return _resolve(Places(where.roots, []), str(rest), line, want_dir)
        return []
    if not path.parts:                      # "." — the directory itself
        return []
    for root in where.roots:
        real = _real(root / path, root, want_dir)
        if real:
            return [_entry(real, root, line)]
    for root in where.roots:
        if ".." not in path.parts and (hit := _copy_of(where, root / path, want_dir)):
            return [_copy_entry(hit[0], root / path, line)]
    # Not where it was written from: the answer may speak from a subdirectory
    # ("main/settings.py" meaning "shop/main/settings.py"). A lone plain word is
    # too vague for that.
    parts = path.parts
    if ".." in parts or (len(parts) == 1 and not want_dir and "." not in parts[0]):
        return []
    for root in where.roots:
        hits = sorted((rel for rel in _index(root).get(parts[-1], [])
                       if rel[-len(parts):] == parts), key=lambda rel: (len(rel), rel))
        entries = [_entry(real, root, line) for rel in hits[:MAX_MATCHES]
                   if (real := _real(root.joinpath(*rel), root, want_dir))]
        if entries:
            return entries
    return _search_copies(where, parts, line, want_dir)


def resolve_many(where: Places, candidates: list[str]) -> dict[str, list[dict]]:
    if not where.roots and not where.copies:
        return {}
    found = {candidate: resolve(where, candidate) for candidate in dict.fromkeys(candidates)}
    return {candidate: matches for candidate, matches in found.items() if matches}


def locate(where: Places, path: str) -> tuple[Path, Path] | None:
    """(file or directory, its root) for a path a match reported — or None."""
    if "\0" in path or not Path(path).is_absolute():
        return None
    for root in where.roots:
        real = _real(Path(path), root)
        if real:
            return real, root
    return None if ".." in Path(path).parts else _copy_of(where, Path(path))


def view(where: Places, path: str) -> dict | None:
    """What the viewer shows: a listing, the text, or what kind of file it is."""
    hit = locate(where, path)
    if hit is None:
        return None
    real, root = hit
    shown = Path(path) if root in where.copies.values() else real
    if shown == real:
        parent = str(real.parent) if real != root else None
        info = _entry(real, root) | {"parent": parent}
    else:
        info = _copy_entry(real, shown) | {"parent": str(shown.parent) if real != root else None}
    if real.is_dir():
        children = []
        for child in sorted(real.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name != ".git" and (inner := _real(child, root)):
                entry = (_entry(inner, root) if shown == real
                         else _copy_entry(inner, shown / child.name))
                children.append(entry | {"name": child.name,
                                         "path": str(shown / child.name)})
            if len(children) > LIST_LIMIT:
                break
        return info | {"entries": children[:LIST_LIMIT], "truncated": len(children) > LIST_LIMIT}
    if real.suffix.lower() in IMAGE_TYPES:
        return info | {"kind": "image"}
    with real.open("rb") as handle:
        head = handle.read(TEXT_LIMIT + 1)
    if b"\0" in head[:8192]:
        return info | {"kind": "binary"}
    return info | {"kind": "text", "truncated": len(head) > TEXT_LIMIT,
                   "content": head[:TEXT_LIMIT].decode("utf-8", errors="replace")}
