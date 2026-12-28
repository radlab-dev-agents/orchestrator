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
from .copilot import CopilotEngine
from .custom import CustomEngine
from .demo import DemoEngine
from .gemini import GeminiEngine
from .opencode import OpenCodeEngine
from .qwen import QwenEngine

_ENGINES = {e.name: e for e in (
    ClaudeEngine(), CodexEngine(), CopilotEngine(), QwenEngine(),
    OpenCodeEngine(), GeminiEngine(), CustomEngine())}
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


# CLI-probed engines: name == binary on PATH (engine_version() relies on it).
_PROBED = ("claude", "codex", "copilot", "qwen", "opencode", "gemini")

_AUTH_HINTS: dict[str, tuple[Path, str]] = {
    "claude": (Path.home() / ".claude",
               "No ~/.claude — you probably need to run `claude login`."),
    "codex": (Path.home() / ".codex" / "auth.json",
              "No ~/.codex/auth.json — you probably need to run `codex login`."),
    "copilot": (Path.home() / ".copilot",
                "No ~/.copilot — run `copilot` once to sign in with GitHub "
                "(or set COPILOT_GITHUB_TOKEN)."),
    "qwen": (Path.home() / ".qwen",
             "No ~/.qwen — run `qwen` once to configure a model/provider "
             "(OAuth or an API key)."),
    "opencode": (Path.home() / ".local/share/opencode",
                 "No ~/.local/share/opencode — run `opencode auth login` "
                 "to add a provider."),
    "gemini": (Path.home() / ".gemini",
               "No ~/.gemini — run `gemini` once to sign in with a Google "
               "account (or set GEMINI_API_KEY)."),
}

_NOTES: dict[str, str] = {
    "codex": ("`codex exec` cannot display an approval prompt — permissions "
              "are settled by the policy (never/auto-review), not by the UI."),
    "copilot": ("Headless Copilot denies tool calls without allow flags, so the "
                "permission preset is baked into the launch (`--allow-all-tools`, "
                "plus `--assisted-approval` safety review for safe-edit/network) — "
                "there is no mid-turn approval prompt."),
    "qwen": ("Headless Qwen with the default approval mode silently drops the "
             "write tools, so editable presets launch with `--approval-mode yolo` "
             "(readonly uses `plan`) — permissions are settled by the preset, "
             "not by the UI."),
    "opencode": ("OpenCode has no headless read-only mode: the readonly preset "
                 "launches with `--auto` plus a do-not-edit instruction. "
                 "Sessions are stored per project in its own database."),
    "gemini": ("Gemini headless stops on shell approvals nobody can answer, so "
               "editable presets launch with `--approval-mode yolo` (readonly "
               "uses `plan`), always with `--skip-trust` for project folders."),
}


async def discover() -> list[EngineStatus]:
    """Probing all CLIs concurrently — used by /api/system/engines and the UI."""
    probes = {name: _probe(name, ["--version"]) for name in _PROBED}
    results = {name: await task for name, task in probes.items()}

    statuses: list[EngineStatus] = []
    for name in _PROBED:
        installed, version, path = results[name]
        eng = _ENGINES[name]
        st = EngineStatus(name=name, label=eng.label, installed=installed,
                          version=version, binary=path, caps=eng.caps)
        if not installed:
            st.notes.append(
                f"`{name}` was not found in PATH. Install the CLI and log in, "
                "or use the demo agent.")
        else:
            hint_path, hint_text = _AUTH_HINTS.get(name, (None, ""))
            if hint_path is not None and not hint_path.exists():
                st.auth_hint = hint_text
            if name in _NOTES:
                st.notes.append(_NOTES[name])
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
        _version_cache[name] = "built-in"
        return _version_cache[name]
    if name == "custom":
        _version_cache[name] = "per-agent"
        return _version_cache[name]
    installed, version, _ = await _probe(name, ["--version"])
    resolved = version or ("unknown" if installed else "no CLI")
    _version_cache[name] = resolved
    return resolved


# --------------------------------------------------------------------------- #
#  Remote install recipes (docs/worker-engines-api.md §0)
# --------------------------------------------------------------------------- #
# engine name -> how to install that CLI on a remote machine. The ONLY place
# that knows the package name and how to verify the install. The worker runs
# `nash install <package>` (plus `@<version>` when a version is requested);
# `manager` is the contract for the worker — anything other than "nash" there
# is reported as an unsupported install.
INSTALL_RECIPES: dict[str, dict] = {
    "claude":   {"manager": "nash", "package": "claude-code",   "verify": ["claude", "--version"]},
    "codex":    {"manager": "nash", "package": "codex-cli",     "verify": ["codex", "--version"]},
    "copilot":  {"manager": "nash", "package": "copilot-cli",   "verify": ["copilot", "--version"]},
    "qwen":     {"manager": "nash", "package": "qwen-code",     "verify": ["qwen", "--version"]},
    "opencode": {"manager": "nash", "package": "opencode-ai",   "verify": ["opencode", "--version"]},
    "gemini":   {"manager": "nash", "package": "gemini-cli",    "verify": ["gemini", "--version"]},
}

# Budget for a `timeout_s` of 60..3600: the worker enforces the budget itself,
# the server only adds slack for the dispatch and the final result frame.
INSTALL_TIMEOUT_DEFAULT = 900.0
INSTALL_TIMEOUT_MIN = 60.0
INSTALL_TIMEOUT_MAX = 3600.0
INSTALL_TIMEOUT_SLACK_S = 30.0


def install_recipe(name: str) -> dict | None:
    """The install recipe for `name`, or None when it cannot be installed
    (`demo` is built in, `custom` is the agent's own command)."""
    recipe = INSTALL_RECIPES.get(name or "")
    return dict(recipe) if recipe else None


def installable_names() -> list[str]:
    """Every engine name a remote install job may ask for."""
    return list(INSTALL_RECIPES)


def presets() -> dict[str, dict[str, str]]:
    return PERMISSION_PRESETS
