"""Engine registry + environment probing (is the CLI installed and logged in)."""
from __future__ import annotations

import asyncio
import re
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
# that knows the installer URL, how to pin a version and how to verify the
# install. The worker runs the *resolved* `command` — it never builds one.
#
# Rule: the vendor's own installer script wins
# (`curl -fsSL https://chatgpt.com/codex/install.sh | sh`). A package manager is
# used only where the vendor publishes no script at all — today that is Gemini
# CLI, which Google ships as an npm package (or a brew formula) only.
#
#   `command`          the shell line for the latest release;
#   `command_version`  the same line with `{version}` where a pinned release goes
#                      (absent = this engine cannot be pinned);
#   `env`              extra environment for the installer;
#   `verify`           argv that proves the CLI is there afterwards;
#   `dirs`             directories the installer puts the binary into — the
#                      worker uses them to find a CLI that landed outside its
#                      frozen PATH (and says so, instead of failing the job);
#   `source`           where the command comes from (shown in the UI).
INSTALL_RECIPES: dict[str, dict] = {
    "claude": {
        "method": "script",
        "command": "curl -fsSL https://claude.ai/install.sh | bash",
        "command_version": "curl -fsSL https://claude.ai/install.sh | bash -s -- {version}",
        "env": {},
        "verify": ["claude", "--version"],
        "dirs": ["$HOME/.local/bin"],
        "source": "https://code.claude.com/docs/en/setup",
    },
    "codex": {
        "method": "script",
        "command": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",
        "command_version": ("curl -fsSL https://chatgpt.com/codex/install.sh | "
                            "sh -s -- --release {version}"),
        "env": {"CODEX_NON_INTERACTIVE": "1"},
        "verify": ["codex", "--version"],
        "dirs": ["$HOME/.local/bin"],
        "source": "https://learn.chatgpt.com/docs/codex/cli",
    },
    "copilot": {
        "method": "script",
        "command": "curl -fsSL https://gh.io/copilot-install | bash",
        "command_version": "curl -fsSL https://gh.io/copilot-install | VERSION={version} bash",
        "env": {},
        "verify": ["copilot", "--version"],
        "dirs": ["$HOME/.local/bin", "/usr/local/bin"],
        "source": "https://docs.github.com/en/copilot/how-tos/copilot-cli/install-copilot-cli",
    },
    "qwen": {
        "method": "script",
        "command": ("curl -fsSL https://qwen-code-assets.oss-cn-hangzhou.aliyuncs.com/"
                    "installation/install-qwen-standalone.sh | bash"),
        "command_version": ("curl -fsSL https://qwen-code-assets.oss-cn-hangzhou.aliyuncs.com/"
                            "installation/install-qwen-standalone.sh | bash -s -- --version {version}"),
        "env": {},
        "verify": ["qwen", "--version"],
        "dirs": ["$HOME/.local/bin"],
        "source": "https://github.com/QwenLM/qwen-code",
    },
    "opencode": {
        "method": "script",
        "command": "curl -fsSL https://opencode.ai/v2/install | bash",
        "command_version": "curl -fsSL https://opencode.ai/v2/install | bash -s -- --version {version}",
        "env": {},
        "verify": ["opencode", "--version"],
        "dirs": ["$HOME/.opencode/bin"],
        "source": "https://opencode.ai/docs/",
    },
    # Google publishes no installer script for Gemini CLI — npm (or brew) is the
    # only official path, so this single recipe stays on a package manager.
    "gemini": {
        "method": "package",
        "manager": "npm",
        "package": "@google/gemini-cli",
        "command": "npm install -g @google/gemini-cli",
        "command_version": "npm install -g @google/gemini-cli@{version}",
        "env": {},
        "verify": ["gemini", "--version"],
        "dirs": [],
        "source": "https://geminicli.com/docs/get-started/installation",
        "note": ("Google ships Gemini CLI as an npm package (or a brew formula) only — "
                 "there is no official install script, so this engine uses npm."),
    },
}

# Budget for a `timeout_s` of 60..3600: the worker enforces the budget itself,
# the server only adds slack for the dispatch and the final result frame.
INSTALL_TIMEOUT_DEFAULT = 900.0
INSTALL_TIMEOUT_MIN = 60.0
INSTALL_TIMEOUT_MAX = 3600.0
INSTALL_TIMEOUT_SLACK_S = 30.0

# A pinned release goes into a shell line, so it may only ever be a bare version
# token: no spaces, quotes or metacharacters (400 otherwise).
INSTALL_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,48}$")

# Worker protocol version that understands the resolved `command` (an older
# worker only knows `nash install <package>` and would answer "unsupported").
INSTALL_MIN_WORKER_VERSION = "1.8"


def install_recipe(name: str) -> dict | None:
    """The install recipe for `name`, or None when it cannot be installed
    (`demo` is built in, `custom` is the agent's own command)."""
    recipe = INSTALL_RECIPES.get(name or "")
    return dict(recipe) if recipe else None


def installable_names() -> list[str]:
    """Every engine name a remote install job may ask for."""
    return list(INSTALL_RECIPES)


def check_version(version: str) -> str:
    """The validated release token ("" = latest). Raises ValueError on anything
    that could not go into a shell line safely."""
    token = (version or "").strip()
    if not token:
        return ""
    if not INSTALL_VERSION_RE.match(token):
        raise ValueError(
            f"version must be a bare release token (e.g. 1.2.3, 0.178.0, latest), got {token[:60]!r}")
    return token


def resolve_install_spec(name: str, version: str = "") -> dict | None:
    """One `engines[]` entry of an install job: the recipe with the command
    already resolved for `version` (WORKER_SPEC §1). None when not installable."""
    recipe = INSTALL_RECIPES.get(name or "")
    if recipe is None:
        return None
    token = check_version(version)
    template = recipe.get("command_version") if token else None
    command = (template.format(version=token) if template else recipe["command"])
    return {
        "name": name,
        "method": recipe.get("method", "script"),
        "command": command,
        "env": dict(recipe.get("env") or {}),
        "verify": list(recipe.get("verify") or []),
        "dirs": list(recipe.get("dirs") or []),
        "source": str(recipe.get("source") or ""),
        "version": token,
        "note": str(recipe.get("note") or ""),
    }


def install_methods() -> dict[str, dict]:
    """What the UI may show before an install: the exact command per engine."""
    return {
        name: {"method": recipe.get("method", "script"),
               "command": recipe["command"],
               "command_version": str(recipe.get("command_version") or ""),
               "source": str(recipe.get("source") or ""),
               "note": str(recipe.get("note") or ""),
               "pinnable": bool(recipe.get("command_version"))}
        for name, recipe in INSTALL_RECIPES.items()
    }


def worker_version_tuple(version: str) -> tuple[int, ...]:
    """`"1.8"` -> `(1, 8)`; anything unparsable becomes `(0,)`."""
    parts = []
    for chunk in str(version or "").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts) or (0,)


def worker_supports_install(version: str) -> bool:
    """True when the connected worker understands the resolved `command`."""
    return worker_version_tuple(version) >= worker_version_tuple(INSTALL_MIN_WORKER_VERSION)


def presets() -> dict[str, dict[str, str]]:
    return PERMISSION_PRESETS
