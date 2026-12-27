"""Safe rendering of prompt templates and edge conditions.

Jinja2 in sandbox mode (no Python attribute access) — the templates come from the
user, but they must never be able to execute code.
"""
from __future__ import annotations

import ast
import re
from typing import Any

from jinja2 import ChainableUndefined, StrictUndefined, TemplateError, meta
from jinja2.sandbox import SandboxedEnvironment

# Two environments that behave identically apart from missing values:
#  * strict  — flow run: a missing variable is an error, the prompt would be incomplete;
#  * lenient — graph validation: we only check syntax, the context is empty.
_env = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False,
                            trim_blocks=True, lstrip_blocks=True)
_env_lenient = SandboxedEnvironment(undefined=ChainableUndefined, autoescape=False,
                                   trim_blocks=True, lstrip_blocks=True)


class TemplateRenderError(ValueError):
    pass


def build_context(flow_inputs: dict, node_states: dict[str, dict[str, Any]],
                  flow_run: dict) -> dict[str, Any]:
    """Context available inside templates: `inputs`, `nodes`, `flow_run`."""
    nodes = {}
    for key, state in node_states.items():
        outputs = state.get("outputs") or {}
        nodes[key] = {
            "status": state.get("status"),
            "output": outputs.get("structured"),
            "text": outputs.get("text") or "",
            "structured": outputs.get("structured"),
        }
    return {"inputs": flow_inputs or {}, "nodes": nodes, "flow_run": flow_run or {}}


def render(template: str, context: dict[str, Any], strict: bool = True) -> str:
    if not template:
        return ""
    env = _env if strict else _env_lenient
    try:
        return env.from_string(template).render(**context).strip()
    except TemplateError as exc:
        raise TemplateRenderError(f"template error: {exc}") from exc


def free_names(template: str) -> set[str]:
    """The context variables a template reads (`inputs`, `nodes`, `item`, …)."""
    try:
        return meta.find_undeclared_variables(_env_lenient.parse(template or ""))
    except TemplateError as exc:
        raise TemplateRenderError(f"template error: {exc}") from exc


def referenced_nodes(template: str) -> set[str]:
    """Node keys used by the template — used to check the graph actually contains them."""
    out: set[str] = set()
    for match in re.finditer(r"nodes\.([A-Za-z0-9_-]+)", template or ""):
        out.add(match.group(1))
    return out


class _Dot(dict):
    """Dict with attribute access — conditions are written like `nodes.a.output.x`."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def _dot(value: Any) -> Any:
    if isinstance(value, dict):
        return _Dot({k: _dot(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_dot(v) for v in value]
    return value


# Condition words with a fixed meaning in the engine (see _readiness); a
# decision case label may not reuse one of them, and "default" is special:
# only an edge leaving a decision node may carry it.
RESERVED_CONDITIONS = {"always", "on_success", "on_failure", "true", "false", "never"}


def validate_condition(expression: Any) -> str:
    """Syntax/safety check for an edge condition or a decision `when`.

    Returns "" when valid, else a human-readable problem. Mirrors
    `evaluate_condition`'s grammar — one expression over nodes/inputs/flow_run
    with any/all/len/str/int — but never executes it: compile + AST walk that
    rejects private/dunder access before the value is ever stored.
    """
    expr = str(expression or "").strip()
    if expr in ("", "always", "on_success", "on_failure", "true", "false", "never", "default"):
        return ""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        return f"invalid condition '{expr}': {exc.msg}"
    for part in ast.walk(tree):
        if isinstance(part, ast.Name) and part.id.startswith("_"):
            return f"invalid condition '{expr}': name '{part.id}' is not allowed"
        if isinstance(part, ast.Attribute) and part.attr.startswith("_"):
            return f"invalid condition '{expr}': attribute '{part.attr}' is not allowed"
    return ""


def evaluate_condition(expression: str, context: dict[str, Any]) -> bool:
    """Edge condition. Empty/`always` = always true; no access to built-in functions."""
    expr = (expression or "always").strip()
    if expr in ("", "always", "true"):
        return True
    if expr in ("never", "false"):
        return False
    try:
        return bool(eval(expr, {"__builtins__": {}}, {
            "nodes": _dot(context.get("nodes", {})),
            "inputs": _dot(context.get("inputs", {})),
            "flow_run": _dot(context.get("flow_run", {})),
            "any": any, "all": all, "len": len, "str": str, "int": int,
            "True": True, "False": False, "true": True, "false": False,
        }))
    except Exception as exc:
        raise ValueError(f"invalid condition '{expr}': {exc}") from exc
