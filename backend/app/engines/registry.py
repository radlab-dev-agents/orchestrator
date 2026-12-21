"""Engine registry + environment probing (is the CLI installed and logged in)."""
from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from ..config import settings
from .base import PERMISSION_PRESETS
from .claude import ClaudeEngine
from .codex import CodexEngine
from .custom import CustomEngine
from .demo import DemoEngine

_ENGINES = {e.name: e for e in (ClaudeEngine(), CodexEngine(), CustomEngine())}
if settings.expose_demo_engine:
    _ENGINES["demo"] = DemoEngine()


def get_engine(name: str):
    try:
        return _ENGINES[name]
    except KeyError:
        raise ValueError(f"unknown engine: {name}") from None


def engine_names() -> list[str]:
    return list(_ENGINES)


@dataclass
class EngineStatus:
    name: str
    label: str
    installed: bool = False
    version: str = ""
    binary: str = ""
    auth_hint: str = ""
    caps: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


async def _probe(binary: str, version_args: list[str]) -> tuple[bool, str, str]:
    path = shutil.which(binary)
    if not path:
        return False, "", ""
    try:
        proc = await asyncio.create_subprocess_exec(
            path, *version_args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
        text = (out or b"").decode("utf-8", "replace").strip().splitlines()
        return True, (text[0][:120] if text else ""), path
    except (TimeoutError, OSError):
        return True, "", path


async def discover() -> list[EngineStatus]:
    """Probing both CLIs concurrently — used by /api/system/engines and the UI."""
    claude = _probe("claude", ["--version"])
    codex = _probe("codex", ["--version"])
    c_inst, c_ver, c_path = await claude
    x_inst, x_ver, x_path = await codex

    statuses: list[EngineStatus] = []
    for name, installed, version, path in (
            ("claude", c_inst, c_ver, c_path), ("codex", x_inst, x_ver, x_path)):
        eng = _ENGINES[name]
        st = EngineStatus(name=name, label=eng.label, installed=installed,
                          version=version, binary=path, caps=eng.caps)
        if not installed:
            st.notes.append(
                f"`{name}` was not found in PATH. Install the CLI and log in, "
                "or use the demo agent.")
        else:
            if name == "claude" and not (Path.home() / ".claude").exists():
                st.auth_hint = "No ~/.claude — you probably need to run `claude login`."
            if name == "codex" and not (Path.home() / ".codex" / "auth.json").exists():
                st.auth_hint = "No ~/.codex/auth.json — you probably need to run `codex login`."
            if name == "codex":
                st.notes.append(
                    "`codex exec` cannot display an approval prompt — permissions "
                    "are settled by the policy (never/auto-review), not by the UI.")
        statuses.append(st)

    if "demo" in _ENGINES:
        statuses.append(EngineStatus(
            name="demo", label=_ENGINES["demo"].label, installed=True,
            version="built-in", binary="python", caps=_ENGINES["demo"].caps,
            notes=["Test engine: streams sample events without calling a model."]))
    statuses.append(EngineStatus(
        name="custom", label=_ENGINES["custom"].label, installed=True,
        version="per agent", binary="sh", caps=_ENGINES["custom"].caps,
        notes=["Runs the command defined on the agent — any CLI or shim script."]))
    return statuses


_version_cache: dict[str, str] = {}


async def engine_version(name: str) -> str:
    """CLI version recorded on every turn — for diagnosing parser regressions."""
    if name in _version_cache:
        return _version_cache[name]
    if name == "demo":
        _version_cache[name] = "wbudowany"
        return _version_cache[name]
    if name == "custom":
        _version_cache[name] = "per-agent"
        return _version_cache[name]
    installed, version, _ = await _probe(name, ["--version"])
    resolved = version or ("unknown" if installed else "no CLI")
    _version_cache[name] = resolved
    return resolved


def presets() -> dict[str, dict[str, str]]:
    return PERMISSION_PRESETS
