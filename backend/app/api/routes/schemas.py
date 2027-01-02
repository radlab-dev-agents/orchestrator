"""Input schemas (pydantic models) accepted by the REST API."""
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...engines.base import clean_effort
from ...services.agent_files import clean_refs
from ...services.limits import MAX_LIMIT
from ...services.share_links import MAX_MINUTES


# --------------------------------------------------------------------------- #
#  Input schemas
# --------------------------------------------------------------------------- #
EffortLevel = Literal["", "low", "medium", "high", "xhigh", "max"]   # engines/base.EFFORT_LEVELS


class TagIn(BaseModel):
    """Create a tag. Name is trimmed and validated in the service; `color`
    omitted or null picks a palette color, an explicit value is stored verbatim."""
    name: str = Field(min_length=1, max_length=120)
    color: str | None = None


class TagPatch(BaseModel):
    """Rename and/or recolor a tag: null or omitted fields stay unchanged."""
    name: str | None = None
    color: str | None = None


class TagsBulkDeleteIn(BaseModel):
    """Several tags at once. With `only_unused` a tag that got assigned since the
    list was read is left alone: the user agreed to lose unused ones only."""
    ids: list[str] = Field(min_length=1, max_length=1000)
    only_unused: bool = False


class EntityTagsIn(BaseModel):
    """The generic tag-assignment write path (PUT /api/tags/entities/...)."""
    tag_ids: list[str]                      # required; null/missing = 422


def _clean_website(value: str | None) -> str | None:
    """A project website: trimmed, empty allowed, otherwise an http(s) URL.

    Distinct from the repository URL inside `repos` — this is the site the
    project is published at, if it has one.
    """
    if value is None:
        return None
    value = value.strip()
    if value and not value.startswith(("http://", "https://")):
        raise ValueError("website must be an http(s) URL or empty")
    return value


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    root_path: str = Field(min_length=1)
    description: str = ""
    website: str = Field(default="", max_length=1024)
    # [{url, path, branch}] — the repositories of the project (optional; root_path
    # is the primary working tree either way).
    repos: list[dict] = Field(default_factory=list)
    extra_paths: list[str] = Field(default_factory=list)
    default_cwd: str = ""
    git_user_name: str = Field(default="", max_length=200)
    git_user_email: str = Field(default="", max_length=320)
    commit_template: str = ""
    tag_ids: list[str] | None = None

    @field_validator("website")
    @classmethod
    def _clean_website_field(cls, value: str) -> str:
        return _clean_website(value) or ""


class ProjectPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    root_path: str | None = None
    description: str | None = None
    website: str | None = Field(default=None, max_length=1024)
    repos: list[dict] | None = None
    extra_paths: list[str] | None = None
    default_cwd: str | None = None
    git_user_name: str | None = Field(default=None, max_length=200)
    git_user_email: str | None = Field(default=None, max_length=320)
    commit_template: str | None = None
    tag_ids: list[str] | None = None

    @field_validator("website")
    @classmethod
    def _clean_website_field(cls, value: str | None) -> str | None:
        return _clean_website(value)


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    tag_ids: list[str] | None = None                  # None = no tags (create) / unchanged (PATCH)
    description: str = ""
    emoji: str = "🤖"
    color: str = "#6366f1"
    engine: str = "claude"
    model: str = ""
    effort: str = ""                 # reasoning effort; "" = the CLI decides (see engines/base)
    system_prompt: str = ""
    skill_prompt: str = ""
    project_id: str | None = None
    working_dir: str = ""
    permission_preset: str = "safe-edit"
    isolate_worktree: bool = True
    max_turns: int = Field(default=40, ge=0, le=10000)   # 0 = unlimited
    max_budget_usd: float | None = None
    turn_timeout_s: int = 1800
    concurrency_limit: int = Field(default=1, ge=1, le=100)    # chats; flows have their own
    engine_opts: dict = Field(default_factory=dict)
    env_set_ids: list[str] = Field(default_factory=list)
    runner_id: str | None = None      # NULL = the local machine
    approval_bridge: bool = False     # ask a human to approve tool calls (Claude + MCP)
    # Optional behaviours — input_vars / ingest / review / output; see
    # services/capabilities.py for the exact shape of each key.
    capabilities: dict = Field(default_factory=dict)
    # Files attached to the agent (uploaded through /api/agent-files first).
    files: list[dict] = Field(default_factory=list)
    # Tags by id: null/omitted = no tags on create, unchanged on PATCH; a list
    # assigns (create) or replaces exactly (PATCH). Not a model column.
    tag_ids: list[str] | None = None

    @field_validator("files")
    @classmethod
    def _known_files(cls, value: list) -> list:
        return clean_refs(value)

    @field_validator("effort")
    @classmethod
    def _known_effort(cls, value: str) -> str:
        # "" = the CLI decides. An unknown level is dropped, not rejected — a
        # client (or a backup from a newer installation) may send one this build
        # does not know, and a flag the CLI refuses would fail every turn.
        return clean_effort(value)


class AgentFilesIn(BaseModel):
    """Attach and detach files of an agent (references from /api/agent-files)."""
    add: list[dict] = Field(default_factory=list)
    remove: list[dict] = Field(default_factory=list)


class ApprovalIn(BaseModel):
    tool_name: str = Field(min_length=1, max_length=120)
    tool_input: dict = Field(default_factory=dict)
    reason: str = ""


class MergeIn(BaseModel):
    message: str = ""
    squash: bool = False
    # Branch to merge into; empty = the run's own target, the flow's default,
    # and `main` when neither was set.
    target_branch: str = Field(default="", max_length=200)


class MergeResolveFileIn(BaseModel):
    """One resolved file of an open merge conflict (content, then `git add`)."""
    path: str = Field(min_length=1, max_length=1024)
    content: str = Field(default="", max_length=2_000_000)


class MergeSideIn(BaseModel):
    """Take one whole side of a conflicted file (ours = target, theirs = run)."""
    path: str = Field(min_length=1, max_length=1024)
    side: Literal["ours", "theirs"]


class MergeCompleteIn(BaseModel):
    """Optional commit message for the finished merge."""
    message: str = Field(default="", max_length=500)


class MergeHelpIn(BaseModel):
    """Ask the Helper about one conflicted file.

    `instruction` is what the user wants the result to be. `hunks` narrows a proposal to
    some conflicts of the file, numbered from 0; without it every one is answered."""
    path: str = Field(min_length=1, max_length=1024)
    instruction: str = Field(default="", max_length=2000)
    hunks: list[int] | None = Field(default=None, max_length=2000)


class ToolDecisionIn(BaseModel):
    decision: str = Field(pattern="^(allow|deny)$")
    note: str = ""
    remember: bool = False


class RunnerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""
    tag_ids: list[str] | None = None


class RunnerPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = None
    tag_ids: list[str] | None = None


class EngineInstallIn(BaseModel):
    """Install CLIs on a remote machine (see docs/worker-engines-api.md §2).

    `engines`: 1..8 names from the server-side install allowlist
    (`engines.registry.installable_names()`); the allowlist and the
    no-duplicates rule are checked in the route (the registry owns the list).
    `version`: empty or null = latest. `timeout_s`: default 900, valid range
    [60, 3600] — outside it (or non-numeric) is a 422 from pydantic.
    """
    engines: list[str] = Field(min_length=1, max_length=8)
    version: str | None = None
    timeout_s: float | None = Field(default=None, ge=60, le=3600)


class CommandIn(BaseModel):
    """A predefined command: the text, the timeout and the machine it runs on."""
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    command: str = Field(min_length=1, max_length=20000)
    timeout_s: int = Field(default=900, ge=1, le=86400)
    runner_id: str | None = None      # NULL = the local machine
    project_id: str | None = None     # NULL = global (usable in every project)
    tag_ids: list[str] | None = None


class ChatPromptIn(BaseModel):
    """One predefined Draft-flow prompt: a name, a picker description and the body."""
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    body: str = Field(min_length=1, max_length=20000)
    project_id: str | None = None     # NULL = global (offered in every project)
    tag_ids: list[str] | None = None


class EnvSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""


class EnvVarIn(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    value: str = ""
    is_secret: bool = True


class MarksIn(BaseModel):
    """Pin and/or archive things of one kind (POST /api/marks); None = leave as it is."""
    entity_type: str = Field(max_length=20)
    ids: list[str] = Field(min_length=1, max_length=1000)
    pinned: bool | None = None
    archived: bool | None = None
    readonly: bool | None = None
    read_only: bool | None = None


class SessionIn(BaseModel):
    agent_id: str
    tag_ids: list[str] | None = None                  # None = no tags; a list = initial assignment
    title: str = "New chat"
    # None = inherit the agent's setting (an explicit true/false wins). The old
    # default of True here is why a chat could ignore an agent set to "shared dir":
    # the browser always sent the checkbox, which was hard-coded to checked.
    isolate_worktree: bool | None = None
    working_dir: str = ""
    # The project this session belongs to: a value = a project session, an explicit
    # null = a global chat without a project. When the key is absent the server
    # falls back to the X-Project-Id context header.
    project_id: str | None = None
    # Tags by id: null/omitted = no tags; a list = initial assignment.
    tag_ids: list[str] | None = None


class SessionPatchIn(BaseModel):
    """What a chat can change about itself after it was created.

    Only the fields that are present are touched (`exclude_unset` in the route), so
    a client that sends `{"title": "..."}` never resets the isolation setting.
    """
    tag_ids: list[str] | None = None                  # None = unchanged; a list replaces exactly
    title: str | None = None
    isolate_worktree: bool | None = None
    working_dir: str | None = None
    # Tags by id: null/omitted = unchanged; a list replaces exactly ([] clears).
    tag_ids: list[str] | None = None


class TurnIn(BaseModel):
    # An empty prompt is allowed with attachments (a pasted screenshot is a
    # complete message); `create_turn` substitutes a default prompt then and
    # refuses an empty prompt without attachments.
    prompt: str = ""
    # ids returned by POST /api/sessions/{id}/uploads (ingest-capable agents)
    attachment_ids: list[str] = Field(default_factory=list)
    # Draft-flow mode (the chat composer's toggle): the server appends the
    # builder catalog + contract for `draft_scope` — "project" | "global",
    # the *target* scope of the flow being drafted, independent of the
    # session's own scope (a project chat may draft a global flow).
    flow_builder: bool = False
    draft_scope: str = "global"
    # When draft_scope is "project": the target project (any project, picked
    # in the composer dropdown); omitted = the session's own project.
    draft_project_id: str | None = None
    # Repair loop (§4.4): structured blocking problems from the previous
    # draft card. With `flow_builder` the server appends a repair section
    # listing them, instead of the client embedding them in the prompt text.
    draft_repair_problems: list[str] = Field(default_factory=list)
    draft_repair_round: int = 0
    # Layout metrics (crossings, overlaps, fit zoom) of the draft being
    # repaired, so the repair prompt can name the drawing problem too.
    draft_repair_layout: dict | None = None
    # The effort picked for the whole flow next to the project ("" = not picked).
    draft_effort: EffortLevel = ""
    # Two-phase drafts (the composer switch): "full" (one phase, the default),
    # "skeleton" (phase 1: shape only) or "fill" (phase 2: prompts and
    # definitions for the validated `draft_skeleton`).
    draft_phase: str = "full"
    draft_skeleton: dict | None = None


class BulkDeleteIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)
    # Opt-in: also remove the per-turn worktrees/branches/logs/artifacts
    # (see services/run_cleanup.py). Default off — the rows go, artefacts stay.
    purge: bool = False


class SessionVarsIn(BaseModel):
    """The `[[KEY]]` map of one session — full replace, not a merge."""
    vars: dict[str, str] = Field(default_factory=dict)


class TurnPatchIn(BaseModel):
    """Editing a queued turn's prompt (see PATCH /api/turns/{id})."""
    prompt: str = Field(min_length=1)


class RegenerateIn(BaseModel):
    """Re-run a finished chat turn on a NEW branch (the old answer is kept)."""
    prompt: str | None = None          # edited prompt; None = the original, as-is
    flow_builder: bool = False         # re-append the Draft-flow catalog section
    draft_scope: str = "global"
    draft_project_id: str | None = None
    draft_effort: EffortLevel = ""
    draft_phase: str = "full"
    draft_skeleton: dict | None = None


class BranchIn(BaseModel):
    """Start an empty branch right after a turn (continue from there)."""
    from_turn_id: str
    name: str = ""


class ForkSessionIn(BaseModel):
    """Continue from a turn in a brand-new session seeded with its context."""
    from_turn_id: str


class PinIn(BaseModel):
    pinned: bool


class ModelProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str = "ollama"                  # ollama | openai
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str = ""
    default_model: str = ""
    timeout_s: float = 0
    tag_ids: list[str] | None = None


class ModelProviderPatchIn(BaseModel):
    name: str | None = None
    kind: str | None = None
    base_url: str | None = None
    api_key: str | None = None            # present = set ("" clears the key)
    default_model: str | None = None      # present = set ("" unsets it)
    timeout_s: float | None = None        # present = set (0 = Settings default)
    tag_ids: list[str] | None = None


class ProviderChatIn(BaseModel):
    provider_id: str
    tag_ids: list[str] | None = None                  # None = no tags; a list = initial assignment
    model: str = Field(min_length=1, max_length=200)
    title: str = ""
    system_prompt: str = ""
    effort: str = ""                      # "", low, medium, high
    project_id: str | None = None         # null = a global chat
    # Tags by id: null/omitted = no tags; a list = initial assignment.
    tag_ids: list[str] | None = None


class ProviderChatPatchIn(BaseModel):
    tag_ids: list[str] | None = None                  # None = unchanged; a list replaces exactly
    title: str | None = None
    model: str | None = None
    provider_id: str | None = None
    system_prompt: str | None = None
    effort: str | None = None
    # Tags by id: null/omitted = unchanged; a list replaces exactly ([] clears).
    tag_ids: list[str] | None = None


class ActivateVariantIn(BaseModel):
    variant_id: str


class ProviderSettingsIn(BaseModel):
    timeout_s: float = Field(ge=1, le=600)


class ThinkingSettingsIn(BaseModel):
    # null = unlimited, 0 = hide thinking entirely, N = keep the newest N chars
    max_chars: int | None = Field(default=None, ge=0, le=10_000_000)


class OnboardingIn(BaseModel):
    """The onboarding wizard state (Settings page + first-run launch).

    `completed` true = the wizard does not auto-launch anymore; false (or a
    fresh database with no row) = it launches on the next app start.
    """
    completed: bool


class HelperSettingsIn(BaseModel):
    provider_id: str | None = None
    model: str = Field(default="", max_length=300)
    system_prompt: str = Field(default="", max_length=4000)
    effort: str = ""
    auto_titles: bool | None = None
    explain_errors: bool | None = None
    suggest_next: bool | None = None
    # Per-feature toggles (Settings → Helper model); absent = on.
    rewrite: bool | None = None
    expand: bool | None = None
    translate: bool | None = None
    explain: bool | None = None
    merge_resolver: bool | None = None
    merge_helper: bool | None = None
    tasks: bool | None = None
    summarize: bool | None = None
    draft_flow: bool | None = None
    add_step: bool | None = None
    node_prompt: bool | None = None
    node_review: bool | None = None
    names: bool | None = None
    description: bool | None = None
    # Opt-in (one model call per automated commit); absent = off.
    commit_messages: bool | None = None


class HelperCompleteIn(BaseModel):
    # One helper call: a kind plus whichever inputs that kind needs
    # (the service validates per kind and 400s on the missing ones).
    kind: str
    text: str | None = None
    prompt: str | None = None
    answer: str | None = None
    error: str | None = None
    status: str | None = None
    intent: str | None = None
    agent: str | None = None
    label: str | None = None
    upstream: list[str] | None = None
    downstream: list[str] | None = None
    goal: str | None = None
    scope: str = "global"
    project_id: str | None = None
    nodes: list | None = None
    # add_step context: the locked kind ("auto" = infer), whether a new
    # definition may be proposed, and where the step will land / what the
    # flow around it looks like (validated per-kind in the service).
    kind_hint: str | None = None
    preference: str | None = None
    flow: dict | None = None
    edges: list | None = None
    insertion: dict | None = None
    current_flow_id: str | None = None


class HelperApplyStepIn(BaseModel):
    """A previewed add-step proposal, confirmed by the user: resolve or
    create its agent/command definition in one transaction and hand back
    the real ids (the canvas then places the node)."""

    step: dict
    scope: str = "global"                    # "global" | "project"
    project_id: str | None = None            # target project when scope is "project"
    nodes: list | None = None                # current graph nodes (for warnings)
    current_flow_id: str | None = None


class ProviderMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)


class ProviderTestIn(BaseModel):
    """A connection test against form values that may not be saved yet."""
    kind: str = "ollama"
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str | None = None       # null = fall back to the stored key
    provider_id: str | None = None   # whose stored key to fall back to
    timeout_s: float | None = None   # the form's value; null/0 = stored, then global


class SafeCopyIn(BaseModel):
    """Safe copy and merging (services/run_settings.py); left out = as the flow says."""
    isolate: bool | None = None              # work on a copy of the project
    isolate_agents: bool | None = None       # … and every agent on its own, joined after its step
    merge_on_finish: bool | None = None      # merge into the branch when the run succeeds
    target_branch: str | None = Field(default=None, max_length=200)


class FlowIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    tag_ids: list[str] | None = None                  # None = no tags (create) / unchanged (PATCH)
    description: str = ""
    project_id: str | None = None
    nodes: list[dict] = Field(default_factory=list)
    edges: list[dict] = Field(default_factory=list)
    # Named groups of nodes drawn as frames on the canvas (purely organisational).
    groups: list[dict] = Field(default_factory=list)
    # Draft inputs ([{name, description}]) the run asks for; persisted in
    # the graph so prompts using {{ inputs.<name> }} keep their declarations.
    inputs: list[dict] = Field(default_factory=list)
    # Files of the flow (from /api/agent-files); left out = keep what it has.
    files: list[dict] | None = None
    # Default branch an isolated run forks from and merges back into; "" = current HEAD.
    target_branch: str = Field(default="", max_length=200)
    # What its runs do unless their start says otherwise; left out = keep. The branch is above.
    safe_copy: SafeCopyIn | None = None
    # The most one run may cost before it asks: null = the limit from Settings, 0 = none.
    max_cost_usd: float | None = Field(default=None, ge=0, le=1e6)
    # Tags by id: null/omitted = no tags on create, unchanged on PATCH; a list
    # assigns (create) or replaces exactly (PATCH). Not a model column.
    tag_ids: list[str] | None = None

    @field_validator("files")
    @classmethod
    def _known_files(cls, value: list | None) -> list | None:
        return None if value is None else clean_refs(value)


class GroupTemplateIn(BaseModel):
    """A reusable group of nodes — the library the editor inserts from."""
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    nodes: list[dict] = Field(default_factory=list)
    edges: list[dict] = Field(default_factory=list)
    # NULL = the global library; otherwise the project the group belongs to.
    project_id: str | None = None
    # A global group may only point at global members. Accepting a global share
    # of a group with project-local members promotes those members to global
    # too (see groups.py) — the client asks first, this flag is the "yes".
    make_global: bool = False
    tag_ids: list[str] | None = None


class GroupTemplatePatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    nodes: list[dict] | None = None
    edges: list[dict] | None = None
    project_id: str | None = None
    make_global: bool = False
    tag_ids: list[str] | None = None


class RunFilesIn(BaseModel):
    """Files uploaded in the Run window (POST /api/run-files), by their ids."""
    batch: str = ""
    attach: list[str] = Field(default_factory=list, max_length=500)      # named in prompts
    for_fields: list[str] = Field(default_factory=list, max_length=500)  # held by an input


class DraftEnvVarIn(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    value: str = ""          # stored encrypted, like every env var (see services/secretbox)
    is_secret: bool = True


class DraftEnvSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""
    vars: list[DraftEnvVarIn] = Field(default_factory=list)


class DraftFileIn(BaseModel):
    """One inline text file for a drafted agent (a file name map, notes, …)."""
    path: str = Field(min_length=1, max_length=300)
    content: str = ""


def _validate_map_entries(entries: dict[str, str]) -> dict[str, str]:
    """Entry names are identifiers; values must name something real."""
    for name, target in (entries or {}).items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or len(name) > 80:
            raise ValueError(
                f"invalid map entry name {name!r} (letters, digits, '_' and '-' only, "
                "max 80 chars)")
        if not str(target).strip():
            raise ValueError(f"map entry '{name}' has an empty value")
    return entries


class DraftMapIn(BaseModel):
    """A shared name→path dictionary under a key, used by many agents/nodes."""
    key: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
    path: str = "maps/map.md"
    content: str = ""
    entries: dict[str, str] = Field(default_factory=dict)

    @field_validator("entries")
    @classmethod
    def _entries(cls, value):
        return _validate_map_entries(value)


class DraftAgentIn(BaseModel):
    """A proposed new agent definition (the full AgentIn option set + draft extras)."""
    key: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    emoji: str = "🤖"
    color: str = "#6366f1"
    engine: str = "claude"
    model: str = ""
    effort: str = ""
    system_prompt: str = ""
    skill_prompt: str = ""
    working_dir: str = ""
    permission_preset: str = "safe-edit"
    isolate_worktree: bool = True
    max_turns: int = Field(default=40, ge=0, le=10000)
    max_budget_usd: float | None = Field(default=None, ge=0)
    turn_timeout_s: int = Field(default=1800, ge=30)
    concurrency_limit: int = Field(default=1, ge=1, le=100)
    engine_opts: dict = Field(default_factory=dict)
    env_set_ids: list[str] = Field(default_factory=list)
    env_sets: list[DraftEnvSetIn] = Field(default_factory=list, max_length=10)
    # Also attach the sets named after the engine or the agent. The draft card shows them
    # ticked and sends what is left ticked, with this off.
    auto_env: bool = True
    runner_id: str | None = None
    approval_bridge: bool = False
    capabilities: dict = Field(default_factory=dict)
    files: list[DraftFileIn] = Field(default_factory=list, max_length=20)
    map_keys: list[str] = Field(default_factory=list, max_length=10)
    # User opt-in from the draft card: when the agent already exists, append its
    # maps to the existing definition instead of only warning.
    attach_maps: bool = False

    @field_validator("effort")
    @classmethod
    def _known_effort(cls, value: str) -> str:
        return clean_effort(value)


class DraftCommandIn(BaseModel):
    key: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    command: str = Field(min_length=1, max_length=20000)
    timeout_s: int = Field(default=900, ge=1, le=86400)
    runner_id: str | None = None


class DraftDefinitionsIn(BaseModel):
    # Bounds and item shapes mirror FLOW_DRAFT_SCHEMA (flows/validate.py);
    # validate_draft enforces the same rules on raw draft JSON.
    agents: list[DraftAgentIn] = Field(default_factory=list, max_length=20)
    commands: list[DraftCommandIn] = Field(default_factory=list, max_length=20)
    maps: list[DraftMapIn] = Field(default_factory=list, max_length=10)

    @field_validator("agents", "commands", "maps")
    @classmethod
    def _unique_definition_keys(cls, items: list) -> list:
        seen: set[str] = set()
        for item in items:
            if item.key in seen:
                raise ValueError(f"duplicate definition key {item.key!r}")
            seen.add(item.key)
        return items


class DraftApplyIn(BaseModel):
    """Create the drafted definitions (reusing by name in scope), rewire the
    flow's agent_key/command_key references to the real ids, and save the flow —
    all in one transaction."""
    scope: str = "global"                    # "global" | "project"
    project_id: str | None = None            # target project when scope is "project"
    flow: FlowIn
    session_id: str | None = None            # the chat the draft was made in
    definitions: DraftDefinitionsIn = Field(default_factory=DraftDefinitionsIn)
    # Effort for every agent step and new agent that does not name its own ("" = leave it).
    effort: EffortLevel = ""
    # Quality telemetry (§5.7): layout strategy, L4 metrics, repair rounds —
    # numbers and labels only, never prompt text. Logged, not stored on the flow.
    draft_quality: dict = Field(default_factory=dict)


class SharedMapIn(BaseModel):
    """One registered shared map (logical name -> real path/name), staged once."""
    key: str = Field(pattern=r"^[A-Za-z0-9_-]+$", max_length=60)
    path: str = Field(default="maps/map.md", max_length=300)
    content: str = ""
    entries: dict[str, str] = {}
    project_id: str | None = None

    @field_validator("entries")
    @classmethod
    def _entries(cls, value):
        return _validate_map_entries(value)


class SharedMapUpdateIn(BaseModel):
    path: str | None = Field(default=None, max_length=300)
    content: str | None = None
    entries: dict[str, str] | None = None


class LimitsIn(BaseModel):
    """Concurrency limits (Settings page); a field left out keeps its value."""
    max_agents: int | None = Field(default=None, ge=1, le=MAX_LIMIT)
    max_agents_per_flow: int | None = Field(default=None, ge=0, le=MAX_LIMIT)  # 0 = none
    max_flows: int | None = Field(default=None, ge=0, le=MAX_LIMIT)            # 0 = none


class FoldersIn(BaseModel):
    """Settings → Folders; a field left out keeps its value, an empty one returns to .env."""
    global_workdir: str | None = Field(default=None, max_length=1024)
    worktrees_dir: str | None = Field(default=None, max_length=1024)


class UnlockIn(BaseModel):
    code: str = Field(max_length=40)


class RiskyIn(BaseModel):
    """Settings → Risky options; one left out keeps its value, null returns to .env."""
    allow_yolo: bool | None = None
    allow_local_install: bool | None = None
    key: str = Field(default="", max_length=200)       # from the unlock; turning off needs none


class EnginePriceIn(BaseModel):
    """Dollars per million tokens, for an engine that reports no cost."""
    model_config = ConfigDict(populate_by_name=True)
    in_: float = Field(default=0, ge=0, le=1e5, alias="in")
    out: float = Field(default=0, ge=0, le=1e5)


class BudgetsIn(BaseModel):
    """Cost limits (Settings page); a field left out keeps its value, 0 = no limit."""
    month_usd: float | None = Field(default=None, ge=0, le=1e6)
    run_usd: float | None = Field(default=None, ge=0, le=1e6)
    prices: dict[str, EnginePriceIn] | None = None


class BudgetDecisionIn(BaseModel):
    decision: str = Field(pattern="^(allow|stop)$")


class ShareLinkIn(BaseModel):
    minutes: int = Field(default=10, ge=1, le=MAX_MINUTES)


class GalleryLookIn(BaseModel):
    """One of: a flow of the gallery, a link, the content of a file."""
    id: str = Field(default="", max_length=60)
    url: str = Field(default="", max_length=2000)
    document: dict | None = None
    near: str = Field(default="", max_length=300)     # the computer in the own network that was agreed to


class GalleryAddIn(BaseModel):
    document: dict
    name: str = Field(default="", max_length=200)
    project_id: str | None = None
    agents: dict[str, str] = Field(default_factory=dict)      # role -> agent id
    answers: dict[str, str] = Field(default_factory=dict)     # question -> what was typed


class PickIn(BaseModel):
    """Which answer of a step done by several agents goes on."""
    entry: int = Field(ge=0, le=20)


class ChatFlowStepIn(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=100_000)


class ChatFlowIn(BaseModel):
    """A flow made from the messages of a chat (services/chat_flow.py)."""
    name: str = Field(min_length=1, max_length=200)
    steps: list[ChatFlowStepIn] = Field(min_length=1, max_length=30)
    check: str = Field(default="", max_length=4000)
    ask_task: bool = False


class DashboardTileIn(BaseModel):
    """One tile of the Dashboard: what it shows, how wide it is (columns) and its options."""
    id: str = Field(min_length=1, max_length=40)
    type: str = Field(min_length=1, max_length=40, pattern=r"^[a-z_]+$")
    size: int = Field(default=1, ge=1, le=3)
    options: dict[str, str | int | bool | list[str] | None] = Field(default_factory=dict, max_length=12)

    @field_validator("options")
    @classmethod
    def _short(cls, value: dict) -> dict:
        if len(json.dumps(value)) > 6000:
            raise ValueError("the options of a tile are too long")
        return value


class DashboardIn(BaseModel):
    """A field left out keeps its value; `tiles: null` returns to the default ones."""
    tiles: list[DashboardTileIn] | None = Field(default=None, max_length=40)
    start_page: bool = False


class NotifyChannelIn(BaseModel):
    """One address messages go to."""
    id: str | None = Field(default=None, max_length=36)      # None = a new one
    name: str = Field(default="", max_length=80)
    url: str = Field(max_length=2000, pattern=r"^\s*https?://\S+\s*$")
    format: str = Field(default="auto", pattern="^(auto|json|ntfy|slack|discord)$")
    enabled: bool = True
    answer: bool = True                      # its messages carry the links that decide
    buttons: bool = False                    # ntfy: answer from inside the message
    # How it lets the app in; None = as saved. `secret` None or "" = the saved one.
    auth: Literal["none", "bearer", "basic", "header"] | None = None
    auth_name: str = Field(default="", max_length=200)       # the login, or the header's name
    secret: str | None = Field(default=None, max_length=4000)


class NotifyRuleIn(BaseModel):
    """What is told and where (services/notify_rules.py); left out = as the level above."""
    start: bool | None = None
    end: Literal["always", "failed", "never"] | None = None
    step_start: bool | None = None
    step_end: Literal["always", "failed", "never"] | None = None
    chat_end: Literal["always", "failed", "never"] | None = None
    channels: list[str] | None = Field(default=None, max_length=50)
    step_channels: list[str] | None = Field(default=None, max_length=50)
    decision_channels: list[str] | None = Field(default=None, max_length=50)

    def said(self) -> dict:
        return self.model_dump(exclude_none=True)


class NotificationsIn(BaseModel):
    """Settings → Notifications: the channels and the rule everything starts from."""
    # A page opened before an update still sends {url}: refuse it, or it would empty the list.
    model_config = ConfigDict(extra="forbid")
    channels: list[NotifyChannelIn] = Field(default_factory=list, max_length=50)
    rule: NotifyRuleIn = Field(default_factory=NotifyRuleIn)


class ProjectMoveIn(BaseModel):
    """Move a flow/run between scopes: a project id, or null = Global."""
    project_id: str | None = None


class FlowRunPatchIn(BaseModel):
    """Update a run's project scope and/or assigned tags."""
    project_id: str | None = None
    tag_ids: list[str] | None = None


class FlowRunIn(BaseModel):
    """Start a flow run. The switches of the copy left out are as the flow says; without a
    word from either the run works in the project's own tree."""
    inputs: dict = Field(default_factory=dict)
    isolate: bool | None = None
    # Give every agent node its own worktree, merged back into the run's
    # worktree before the next node starts. Implies `isolate`.
    isolate_agents: bool | None = None
    # Merge the run's worktree into `target_branch` automatically when the run
    # succeeds (gated: clean repo on the target, target tip unchanged). Implies
    # `isolate`; requires a target branch.
    merge_on_finish: bool | None = None
    # Branch the run's worktree forks from and merges back into; empty = the
    # flow's default target_branch, and empty there too = current HEAD.
    target_branch: str = Field(default="", max_length=200)
    # Where a global flow (one without a project) should work; ignored otherwise.
    project_id: str | None = None
    files: RunFilesIn | None = None
    # [[KEY]] values typed for this run: {"<flow id>:<node key>": {KEY: value}}.
    vars: dict[str, dict[str, str]] = Field(default_factory=dict)
    tag_ids: list[str] | None = None
    notify: NotifyRuleIn | None = None       # what this run tells, where it differs


class RunFormIn(BaseModel):
    """What a Run window holds so far — to mark the [[KEY]] values still missing."""
    inputs: dict = Field(default_factory=dict)
    vars: dict[str, dict[str, str]] = Field(default_factory=dict)


class FlowRerunIn(BaseModel):
    """Rerun a flow run from one node: that node and everything that depends on it."""
    node_key: str = Field(min_length=1, max_length=80)


class RunMarkStatusIn(BaseModel):
    """Set the human mark of a run (models.MARK_STATUSES). Not the execution
    `status` — the engine owns that; this one is only ever set by hand."""
    mark_status: str = Field(min_length=1, max_length=24)


class RunGitStatusIn(BaseModel):
    """Set the git status of a run by hand (models.GIT_STATUSES). The engine
    and the merge endpoints set it automatically; a manual choice wins until
    the next automatic transition."""
    git_status: str = Field(min_length=1, max_length=24)


class PullRequestIn(BaseModel):
    """What the window says; anything left empty is taken from the run."""
    title: str = Field(default="", max_length=250)
    body: str = Field(default="", max_length=60000)
    base: str = Field(default="", max_length=200)
    draft: bool = False


class DecisionIn(BaseModel):
    decision: str = "approved"
    note: str = ""


class TriggerIn(BaseModel):
    kind: str = "cron"                      # cron | webhook | flow_run
    name: str = Field(default="", max_length=120)
    schedule: str = Field(default="", max_length=120)   # cron expression (kind=cron)
    # kind=flow_run — start this flow when a run of `source_flow_id` finishes
    source_flow_id: str | None = None
    source_outcome: str = "any"             # any | succeeded | failed
    # cron only: IANA zone (e.g. Europe/Warsaw); "" = the computer's local time
    timezone: str = Field(default="", max_length=64)
    enabled: bool = True
    inputs: dict = Field(default_factory=dict)          # merged into the run
    isolate: bool = False                   # give each fired run its own worktree?
    safe_copy: SafeCopyIn | None = None     # the whole section; left out = as the flow


class TriggerUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    schedule: str | None = Field(default=None, max_length=120)
    source_flow_id: str | None = None
    source_outcome: str | None = None
    timezone: str | None = Field(default=None, max_length=64)  # cron only, "" = host zone
    enabled: bool | None = None
    inputs: dict | None = None
    isolate: bool | None = None


class BlockIn(BaseModel):
    """What a block of a plan sets for its flow (services/run_settings.py), as a whole:
    anything left out is as in the flow."""
    inputs: dict = Field(default_factory=dict)
    safe_copy: SafeCopyIn = Field(default_factory=SafeCopyIn)
    vars: dict[str, dict[str, str]] = Field(default_factory=dict)        # as in FlowRunIn
    files: list[dict] = Field(default_factory=list)                      # as in FlowIn
    notify: NotifyRuleIn = Field(default_factory=NotifyRuleIn)


class BlockFormIn(BaseModel):
    """What the panel of a block asks the server: the flow, and what was typed so far."""
    flow_id: str
    chain_id: str | None = None
    first: bool = True                       # no flow before it: nothing comes as `upstream`
    inputs: dict = Field(default_factory=dict)
    vars: dict[str, dict[str, str]] = Field(default_factory=dict)


class ChainStepIn(BaseModel):
    """One flow of a chain — plus what starts it.

    The step either names the trigger that starts it (`trigger_id`) or describes the
    one it wants (`kind`, and for a cron the `schedule`) — the server creates it. A
    step that names one *and* describes it edits that trigger: the arrow of the canvas
    is the trigger, and saying "on a cron" on an arrow that already has one means the
    trigger becomes a cron.
    """
    flow_id: str = Field(min_length=1)
    trigger_id: str | None = None
    kind: str | None = None                  # cron | webhook | flow_run
    name: str = Field(default="", max_length=120)
    schedule: str = Field(default="", max_length=120)
    timezone: str | None = None               # None = leave the trigger's zone alone
    source_outcome: str = "any"              # any | succeeded | failed
    enabled: bool | None = None              # the trigger's own switch
    isolate: bool | None = None              # its worktree switch
    inputs: dict | None = None               # merged into the run it starts
    settings: BlockIn | None = None          # everything set on the block; None = leave it
    # The canvas sides the arrow leaves and enters (geometry only, as on a flow edge).
    from_port: str | None = None
    to_port: str | None = None
    # Where the step sits on the Planned canvas — `{x, y}`, exactly like a flow node's
    # `position`. Pure geometry: it never changes what runs, only what comes back.
    position: dict | None = None


class FlowChainIn(BaseModel):
    """A chain as the Planned canvas sends it: the flows in order, each with its trigger."""
    tag_ids: list[str] | None = None                  # None = no tags; a list = initial assignment
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    steps: list[ChainStepIn] = Field(min_length=1, max_length=50)
    one_copy: bool = False                   # run as a plan, all its flows share one copy
    enabled: bool = True
    # A plan lives in a project (falls back to the X-Project-Id context header;
    # the route refuses to create one without a project either way).
    project_id: str | None = None
    # Tags by id: null/omitted = no tags; a list = initial assignment.
    tag_ids: list[str] | None = None


class FlowChainPatchIn(BaseModel):
    tag_ids: list[str] | None = None                  # None = unchanged; a list replaces exactly
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    enabled: bool | None = None
    steps: list[ChainStepIn] | None = None
    one_copy: bool | None = None
    # Tags by id: null/omitted = unchanged; a list replaces exactly ([] clears).
    tag_ids: list[str] | None = None


class PlanRunIn(BaseModel):
    """Start a chain as one run: its flows, top to bottom.

    `inputs` reach every step (and `inputs.upstream` carries the result of the flow
    before); `isolate` gives the whole line a single git worktree, so the second flow
    sees what the first one changed and the plan is one branch to merge. Without it every
    flow works as its block or the flow itself says; None = as the plan says. `files`
    reach every step too.
    """
    inputs: dict = Field(default_factory=dict)
    isolate: bool | None = None
    files: RunFilesIn | None = None
    vars: dict[str, dict[str, str]] = Field(default_factory=dict)     # as in FlowRunIn
    notify: NotifyRuleIn | None = None                                # as in FlowRunIn


class TransferImportIn(BaseModel):
    """The whole JSON document from GET /api/transfer/export plus the options."""
    document: dict
    only: list[str] = Field(default_factory=list)     # empty = every section present
    on_match: str = Field(default="update", pattern="^(update|skip)$")
