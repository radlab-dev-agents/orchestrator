"""REST API of the application (FastAPI).

Deliberate decision: every endpoint opens its own database session (`async with session_scope()`)
instead of injecting it via `Depends`. Reasons:
  * `session_scope` commits on exit and rolls back on an exception — fewer places to get wrong;
  * no dependency-resolution issues in routes with path parameters;
  * it is obvious exactly which transaction performs the write.

The endpoints live in one module per domain (system, agents, flows, …); this package
initializer only assembles them into a single router under the /api prefix.
"""
from __future__ import annotations

from fastapi import APIRouter

from . import (
    agent_files,
    agents,
    approvals,
    chains,
    chat_prompts,
    commands,
    helper,
    envs,
    flows,
    gallery,
    groups,
    home,
    howto,
    marks,
    model_providers,
    notify_rules,
    projects,
    provider_chats,
    run_files,
    runners,
    sessions,
    shared_maps,
    stats,
    system,
    tags,
    this_computer,
    transfer,
    triggers,
    turn_files,
    versions,
)

__all__ = ["AgentIn", "browse_dirs", "hook_router", "router"]

# Re-exports kept for backward compatibility (tests import from app.api.routes).
from .agents import AgentIn
from .system import browse_dirs

router = APIRouter(prefix="/api")
# Same registration order as the old single module (route matching is order-sensitive).
for _module in (system, this_computer, projects, agents, approvals, runners, envs, commands, chat_prompts, sessions,
                shared_maps, stats, gallery, flows, groups, triggers, chains, tags, transfer, run_files,
                turn_files, agent_files, versions, model_providers, provider_chats,
                helper, howto, tags, marks, home, notify_rules):
    router.include_router(_module.router)

# Webhook entry point: lives OUTSIDE the /api prefix on purpose — the outside
# world authenticates with the trigger secret, not with APP_TOKEN (main.py's
# token_guard only guards /api).
hook_router = triggers.hook_router
