"""Data models. Types portable between SQLite and PostgreSQL."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

# JSON: TEXT/JSON in SQLite, JSONB in PostgreSQL — the same application code
JSONType = sa.JSON().with_variant(JSONB, "postgresql")
ID = sa.String(36)


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


class UtcDateTime(sa.TypeDecorator):
    """A moment in time, always read back with its time zone.

    SQLite keeps no zone, so a time came back without one, and the browser took it for
    local time: everything was shown shifted by the user's offset from UTC.
    """
    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)

    def process_result_value(self, value, dialect):
        if value is None or value.tzinfo:
            return value
        return value.replace(tzinfo=UTC)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- #
#  Projects and workspaces
# --------------------------------------------------------------------------- #
class Project(Base, TimestampMixin):
    """A project is the unit of work: flows, runs and plans always live inside one.

    It carries the repositories the agents commit to (`root_path` is the primary
    working tree, `repos` the full list), extra paths agents may read, and the
    default working directory sessions inherit when created in its context.
    """
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120))
    root_path: Mapped[str] = mapped_column(sa.String(1024))
    description: Mapped[str] = mapped_column(sa.Text, default="")
    # The project's website (an http(s) URL, "" = none) — distinct from the
    # repository URL in `repos`.
    website: Mapped[str] = mapped_column(sa.String(1024), default="")
    # [{url, path, branch}] — the repositories registered with this project.
    repos: Mapped[list] = mapped_column(JSONType, default=list)
    # Additional directories agents of this project may work in (one per entry).
    extra_paths: Mapped[list] = mapped_column(JSONType, default=list)
    # cwd a session inherits in this project's context (falls back to root_path).
    default_cwd: Mapped[str] = mapped_column(sa.String(1024), default="")
    # Git author of automated commits ("" = auto: the repository's git user,
    # then Syqenza). Syqenza is always the committer.
    git_user_name: Mapped[str] = mapped_column(sa.String(200), default="")
    git_user_email: Mapped[str] = mapped_column(sa.String(320), default="")
    # Optional commit-message template override ("" = built-in template).
    # Placeholders: {flow} {node} {agent} {run} {files} {summary}
    commit_template: Mapped[str] = mapped_column(sa.Text, default="")


class Workspace(Base, TimestampMixin):
    """Directory in which the agents work.

    kind: 'shared'   -> the directory of a project you point at,
          'worktree' -> a temporary directory created per run (isolation).
    """
    __tablename__ = "workspaces"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(sa.ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(sa.String(120))
    path: Mapped[str] = mapped_column(sa.String(1024))
    kind: Mapped[str] = mapped_column(sa.String(20), default="shared")
    base_ref: Mapped[str] = mapped_column(sa.String(120), default="HEAD")


# --------------------------------------------------------------------------- #
#  Agents
# --------------------------------------------------------------------------- #
class Agent(Base, TimestampMixin):
    __tablename__ = "agents"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120))
    slug: Mapped[str] = mapped_column(sa.String(60), unique=True)
    description: Mapped[str] = mapped_column(sa.Text, default="")
    emoji: Mapped[str] = mapped_column(sa.String(8), default="🤖")
    color: Mapped[str] = mapped_column(sa.String(16), default="#6366f1")

    engine: Mapped[str] = mapped_column(sa.String(20), default="claude")     # claude|codex|demo
    model: Mapped[str] = mapped_column(sa.String(120), default="")
    # Reasoning effort ("" = the CLI decides): low|medium|high|xhigh|max — see engines/base.EFFORT_LEVELS
    effort: Mapped[str] = mapped_column(sa.String(12), default="")
    system_prompt: Mapped[str] = mapped_column(sa.Text, default="")
    skill_prompt: Mapped[str] = mapped_column(sa.Text, default="")           # extra context/rules

    project_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True)
    working_dir: Mapped[str] = mapped_column(sa.String(1024), default="")

    permission_preset: Mapped[str] = mapped_column(sa.String(24), default="safe-edit")
    engine_opts: Mapped[dict] = mapped_column(JSONType, default=dict)   # free-form CLI overrides
    # Optional behaviours, composed independently (see services/capabilities.py):
    # {input_vars: true} | {ingest: {folder}} | {review: {base}} | {output: {schema}}
    capabilities: Mapped[dict] = mapped_column(JSONType, default=dict)
    # Files attached to the agent: [{batch, path, size}] — see services/agent_files.py.
    files: Mapped[list] = mapped_column(JSONType, default=list)

    runner_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("runners.id", ondelete="SET NULL"), nullable=True)  # NULL = the local machine
    # MCP bridge: ask a human to approve individual tool calls
    approval_bridge: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    isolate_worktree: Mapped[bool] = mapped_column(sa.Boolean, default=True)
    max_turns: Mapped[int] = mapped_column(sa.Integer, default=40)
    max_budget_usd: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    turn_timeout_s: Mapped[int] = mapped_column(sa.Integer, default=1800)
    concurrency_limit: Mapped[int] = mapped_column(sa.Integer, default=1)
    is_archived: Mapped[bool] = mapped_column(sa.Boolean, default=False)


# --------------------------------------------------------------------------- #
#  Chats
# --------------------------------------------------------------------------- #
class ChatSession(Base, TimestampMixin):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    agent_id: Mapped[str] = mapped_column(sa.ForeignKey("agents.id", ondelete="CASCADE"))
    project_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    title: Mapped[str] = mapped_column(sa.String(200), default="New chat")
    origin: Mapped[str] = mapped_column(sa.String(16), default="chat")   # chat|flow
    # Engine-side session id: `--resume <id>` (Claude) / `resume <thread_id>` (Codex)
    engine_session_id: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)
    status: Mapped[str] = mapped_column(sa.String(20), default="active")
    isolate_worktree: Mapped[bool] = mapped_column(sa.Boolean, default=True)
    working_dir: Mapped[str] = mapped_column(sa.String(1024), default="")
    # `[[KEY]]` values bound into prompts of input_vars agents (PATCH …/vars).
    vars: Mapped[dict] = mapped_column(JSONType, default=dict)
    total_cost_usd: Mapped[float] = mapped_column(sa.Float, default=0.0)
    last_activity_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    parent_session_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    # The branch new turns are appended to (see ChatBranch): 'main' until the
    # user regenerates/forks somewhere else; switching is session state.
    active_branch_id: Mapped[str] = mapped_column(sa.String(36), default="main")


class ChatBranch(Base, TimestampMixin):
    """One conversational branch of a chat session (composite PK: the branch
    id 'main' exists once per session).

    A branch diverges from a fork turn: regenerating that turn re-runs its
    prompt as the new branch's first turn (the old answer stays on the parent
    branch), and "branch from here" starts an empty branch right after it.
    Each branch owns its engine (CLI) session id — an engine that can fork
    starts a branch with its own copy of the parent CLI session, otherwise
    the first turn starts fresh with the ancestors' transcript as context;
    later turns resume the branch's own CLI session.
    """
    __tablename__ = "chat_branches"
    session_id: Mapped[str] = mapped_column(
        sa.ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True)
    branch_id: Mapped[str] = mapped_column(sa.String(36), primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(120), default="")
    forked_from_turn_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    engine_session_id: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)
    # Armed at fork time when the engine has caps["fork"]: the first turn of this
    # branch forks that CLI session instead of starting a fresh one seeded with
    # the transcript text. Cleared once the branch has its own engine session.
    fork_from_engine_session_id: Mapped[str | None] = mapped_column(
        sa.String(120), nullable=True)


class Turn(Base, TimestampMixin):
    """A single engine invocation (one turn of a conversation)."""
    __tablename__ = "turns"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(sa.ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(sa.Integer, default=1)
    prompt: Mapped[str] = mapped_column(sa.Text, default="")
    status: Mapped[str] = mapped_column(sa.String(24), default="queued", index=True)
    # queued|running|waiting_approval|succeeded|failed|cancelled|timeout
    exit_code: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    cost_usd: Mapped[float] = mapped_column(sa.Float, default=0.0)
    tokens_in: Mapped[int] = mapped_column(sa.Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(sa.Integer, default=0)
    engine_version: Mapped[str] = mapped_column(sa.String(80), default="")
    engine_session_id: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)
    error: Mapped[str] = mapped_column(sa.Text, default="")
    working_dir: Mapped[str] = mapped_column(sa.String(1024), default="")
    worktree_path: Mapped[str | None] = mapped_column(sa.String(1024), nullable=True)
    diff_stat: Mapped[str] = mapped_column(sa.Text, default="")
    diff_patch_path: Mapped[str | None] = mapped_column(sa.String(1024), nullable=True)
    node_run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    # The effort pinned on the flow node this turn belongs to ("" = the CLI decides,
    # a level pins it); NULL — a turn from a chat or a node that follows its agent —
    # means the agent's own `effort` decides.
    effort: Mapped[str | None] = mapped_column(sa.String(12), nullable=True)
    log_path: Mapped[str | None] = mapped_column(sa.String(1024), nullable=True)
    worktree_branch: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    result_text: Mapped[str] = mapped_column(sa.Text, default="")
    # Conversation branching (chat turns; flow turns stay on the default
    # 'main' with no parent): which branch this turn belongs to, the previous
    # turn on its path (NULL = continue by seq within the branch — the legacy
    # shape), and the turn it was regenerated/forked from, if any.
    branch_id: Mapped[str] = mapped_column(sa.String(36), default="main", index=True)
    parent_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    fork_of_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    pinned: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    checkpoint: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    output_schema: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # The agent's system / skill prompt with [[KEY]] bound at queue time, like `prompt`
    # itself; NULL — the agent's own, as defined.
    role_prompts: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # The definition version of the agent this turn was queued with (flow nodes
    # only; a chat turn follows the live agent). The runner executes the turn
    # from that snapshot, so editing the agent cannot change a run under way.
    agent_version_id: Mapped[str | None] = mapped_column(
        sa.String(36), nullable=True, index=True)
    output: Mapped[dict] = mapped_column(JSONType, default=dict)   # structured_output / metadata


class RunEvent(Base):
    """A normalized event from an engine stream."""
    __tablename__ = "run_events"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
    turn_id: Mapped[str] = mapped_column(sa.ForeignKey("turns.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(sa.Integer, default=0)
    ts: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    type: Mapped[str] = mapped_column(sa.String(40))
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    raw_type: Mapped[str] = mapped_column(sa.String(60), default="")


class SearchDoc(Base):
    """One searchable text per turn (prompt + answer) — see `services/search.py`.

    The integer `id` doubles as the rowid of the FTS5 companion table.
    """
    __tablename__ = "search_docs"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
    turn_id: Mapped[str] = mapped_column(
        sa.ForeignKey("turns.id", ondelete="CASCADE"), unique=True, index=True)
    session_id: Mapped[str | None] = mapped_column(
        sa.String(36), nullable=True, index=True)
    agent_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    project_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    text: Mapped[str] = mapped_column(sa.Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), default=utcnow, onupdate=utcnow)


class Approval(Base, TimestampMixin):
    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    turn_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    node_run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    tool_name: Mapped[str] = mapped_column(sa.String(120), default="")
    tool_input: Mapped[dict] = mapped_column(JSONType, default=dict)
    status: Mapped[str] = mapped_column(sa.String(20), default="pending")  # pending|approved|denied|expired
    note: Mapped[str] = mapped_column(sa.Text, default="")
    decided_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class Artifact(Base):
    __tablename__ = "artifacts"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    turn_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(sa.String(24), default="file")
    path: Mapped[str] = mapped_column(sa.String(1024), default="")
    meta: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)


# --------------------------------------------------------------------------- #
#  Job queue
# --------------------------------------------------------------------------- #
class Job(Base):
    """Durable queue. State in the database = survives a process restart."""
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(sa.String(24), index=True)      # turn
    ref_id: Mapped[str] = mapped_column(sa.String(36), index=True)    # turn id
    state: Mapped[str] = mapped_column(sa.String(20), default="queued", index=True)
    priority: Mapped[int] = mapped_column(sa.Integer, default=100)
    attempt: Mapped[int] = mapped_column(sa.Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(sa.Integer, default=1)
    run_after: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    locked_by: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    pid: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    version: Mapped[int] = mapped_column(sa.Integer, default=0)
    error: Mapped[str] = mapped_column(sa.Text, default="")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- #
#  Flow (DAG)
# --------------------------------------------------------------------------- #
class Flow(Base, TimestampMixin):
    __tablename__ = "flows"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    name: Mapped[str] = mapped_column(sa.String(160))
    description: Mapped[str] = mapped_column(sa.Text, default="")
    graph: Mapped[dict] = mapped_column(JSONType, default=dict)   # {nodes:[...], edges:[...]}
    # Files of the flow, used by every run: [{batch, path, size}] — services/agent_files.py.
    files: Mapped[list] = mapped_column(JSONType, default=list)
    # Default branch an isolated run forks from and merges back into; empty =
    # the repository's current HEAD. A run may override it at launch.
    target_branch: Mapped[str] = mapped_column(sa.String(200), default="")
    # The most one run may cost before it asks: NULL = the limit from Settings, 0 = none.
    # Not part of the versions: it is a brake, not what the flow does.
    max_cost_usd: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    # The chat the flow was made in (a saved draft, "Make a flow from this chat"). Only a
    # link: no foreign key, the chat may be deleted. Not part of the versions or backups.
    source_session_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)


# The manual mark a run carries, separate from its execution `status`
# (pending|running|waiting|succeeded|failed|cancelled, driven by the engine).
# One mark per run — a triage label set by hand in the runs list / run detail,
# never by the runner: `not-run` = not started yet, `in-progress` = work begun
# but not executing, `running` = currently executing, `done` / `failed` = the
# human verdict. Keys stay English; the UI translates them for display.
MARK_STATUSES = ("not-run", "in-progress", "running", "done", "failed")
DEFAULT_MARK_STATUS = "not-run"


def normalize_mark_status(value: object) -> str:
    """The canonical mark for a stored value: anything missing or unknown
    (rows written before the column existed) reads as `not-run`."""
    return value if value in MARK_STATUSES else DEFAULT_MARK_STATUS


# The git/merge state of a run's worktree — set automatically by the engine
# and the merge endpoints, never by hand (unlike `mark_status`). `not-merged`
# covers runs without a worktree, runs still going and runs with nothing to
# merge; `ready-to-merge` is a finished run whose worktree still holds an
# unmerged diff; `merge-conflict` is a manual merge stopped on conflicts.
GIT_STATUSES = ("not-merged", "ready-to-merge", "merged", "merge-conflict")
DEFAULT_GIT_STATUS = "not-merged"


def normalize_git_status(value: object) -> str:
    """The canonical git status for a stored value: anything missing or
    unknown (rows written before the column existed) reads as `not-merged`."""
    return value if value in GIT_STATUSES else DEFAULT_GIT_STATUS


class FlowRun(Base, TimestampMixin):
    __tablename__ = "flow_runs"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    flow_id: Mapped[str] = mapped_column(sa.ForeignKey("flows.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    status: Mapped[str] = mapped_column(sa.String(24), default="running", index=True)
    # Human mark (see MARK_STATUSES) — persisted with the run, unlike `status`
    # it is set by hand and the engine never writes it. Nullable so rows that
    # predate the column (and any raw insert) read as `not-run` via
    # normalize_mark_status instead of erroring.
    mark_status: Mapped[str | None] = mapped_column(
        sa.String(24), default=DEFAULT_MARK_STATUS, nullable=True, index=True)
    # Git/merge state of the run's worktree (see GIT_STATUSES) — written by
    # the engine and the merge endpoints, never by the user. Nullable for the
    # same legacy reason as `mark_status`: old rows read as `not-merged`.
    git_status: Mapped[str | None] = mapped_column(
        sa.String(24), default=DEFAULT_GIT_STATUS, nullable=True, index=True)
    inputs: Mapped[dict] = mapped_column(JSONType, default=dict)
    context: Mapped[dict] = mapped_column(JSONType, default=dict)
    error: Mapped[str] = mapped_column(sa.Text, default="")
    # What a human added to the cost limit after the run had used it up.
    extra_budget_usd: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    # Sub-flow (D3): who spawned this run. Nullable on purpose — a top-level run
    # has no parent, and the pair is a plain pointer, not a foreign key: deleting
    # the parent's drawing must not delete the history of what it executed.
    parent_run_id: Mapped[str | None] = mapped_column(
        sa.String(36), nullable=True, index=True)
    parent_node_id: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    # Definition versions this run was launched with (services/versions.py): the
    # flow version, and {agent_id: version_id} for every agent node in it. Plain
    # pointers, not foreign keys — a run's history must survive edits (and even
    # pruning) of the live definitions it ran on.
    flow_version_id: Mapped[str | None] = mapped_column(
        sa.String(36), nullable=True, index=True)
    agent_versions: Mapped[dict] = mapped_column(JSONType, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class DefinitionVersion(Base, TimestampMixin):
    """One saved state of an agent or a flow definition (services/versions.py).

    `payload` is the whole definition as the API stores it (every editable agent
    field resp. name/description/project/graph/files of a flow), so a version can
    be viewed, diffed and rolled back without the live row. `entity_id` is a
    plain pointer, not a foreign key: versions are the history of a definition
    that may later be deleted — and a version a run points at is exactly the one
    that must outlive edits. Every version is kept — the newest, the ones a run
    launched with, and every intermediate save — so any earlier state can be
    viewed, diffed and rolled back to.
    """
    __tablename__ = "definition_versions"
    __table_args__ = (
        sa.UniqueConstraint("entity_type", "entity_id", "version_no",
                            name="uq_definition_versions_no"),
        sa.Index("ix_definition_versions_entity", "entity_type", "entity_id"),
    )
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    entity_type: Mapped[str] = mapped_column(sa.String(16), index=True)   # agent|flow
    entity_id: Mapped[str] = mapped_column(sa.String(36))
    version_no: Mapped[int] = mapped_column(sa.Integer)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    # sha256 of the *semantic* payload (flow node positions and edge ports are
    # geometry, not definition — a drag on the canvas is not a new version).
    hash: Mapped[str] = mapped_column(sa.String(64), default="")
    source: Mapped[str] = mapped_column(sa.String(24), default="save")
    # "rollback to v3", "run <flow_run_id[:8]>"… empty = plain save.
    label: Mapped[str] = mapped_column(sa.String(200), default="")


class Spend(Base):
    """What one attempt of an agent cost. No foreign keys on purpose: deleting a chat or
    a run must not give the money back to this month's limit (services/budgets.py)."""
    __tablename__ = "spend"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow, index=True)
    turn_id: Mapped[str] = mapped_column(sa.String(36), index=True)
    agent_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    engine: Mapped[str] = mapped_column(sa.String(40), default="")
    flow_run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    root_run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    cost_usd: Mapped[float] = mapped_column(sa.Float, default=0.0)
    estimated: Mapped[bool] = mapped_column(sa.Boolean, default=False)   # tokens at a set price
    tokens_in: Mapped[int] = mapped_column(sa.Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(sa.Integer, default=0)


class NodeRun(Base, TimestampMixin):
    __tablename__ = "node_runs"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    flow_run_id: Mapped[str] = mapped_column(
        sa.ForeignKey("flow_runs.id", ondelete="CASCADE"), index=True)
    node_key: Mapped[str] = mapped_column(sa.String(80))
    kind: Mapped[str] = mapped_column(sa.String(24), default="agent")
    status: Mapped[str] = mapped_column(sa.String(24), default="pending", index=True)
    # pending|running|waiting|succeeded|failed|skipped|cancelled
    attempt: Mapped[int] = mapped_column(sa.Integer, default=0)
    session_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    turn_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    outputs: Mapped[dict] = mapped_column(JSONType, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    error: Mapped[str] = mapped_column(sa.Text, default="")


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(sa.String(80), default="local")
    action: Mapped[str] = mapped_column(sa.String(80))
    entity: Mapped[str] = mapped_column(sa.String(40), default="")
    entity_id: Mapped[str] = mapped_column(sa.String(36), default="")
    meta: Mapped[dict] = mapped_column(JSONType, default=dict)


# --------------------------------------------------------------------------- #
#  Environment variable library
# --------------------------------------------------------------------------- #
class EnvSet(Base, TimestampMixin):
    """A named set of environment variables that we attach to agents.

    Values are encrypted (key from SYQENZA_SECRET_KEY or from a file in DATA_DIR)
    and never travel back to the browser in plain text.
    """
    __tablename__ = "env_sets"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(80), unique=True)
    description: Mapped[str] = mapped_column(sa.Text, default="")


class EnvVar(Base):
    __tablename__ = "env_vars"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    env_set_id: Mapped[str] = mapped_column(
        sa.ForeignKey("env_sets.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(sa.String(120))
    value_enc: Mapped[str] = mapped_column(sa.Text, default="")   # encrypted value
    preview: Mapped[str] = mapped_column(sa.String(40), default="")  # safe hint for the UI
    is_secret: Mapped[bool] = mapped_column(sa.Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), default=utcnow, onupdate=utcnow)


class AgentEnvSet(Base):
    """Order matters: later sets override earlier ones."""
    __tablename__ = "agent_env_sets"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    agent_id: Mapped[str] = mapped_column(
        sa.ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    env_set_id: Mapped[str] = mapped_column(
        sa.ForeignKey("env_sets.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(sa.Integer, default=0)


# --------------------------------------------------------------------------- #
#  Remote machines (runners)
# --------------------------------------------------------------------------- #
class Runner(Base):
    """A machine on which agent turns are supposed to run.

    The secret is shown once at creation time; the database keeps only its hash.
    """
    __tablename__ = "runners"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(80))
    secret_hash: Mapped[str] = mapped_column(sa.String(128))
    secret_hint: Mapped[str] = mapped_column(sa.String(12), default="")
    host: Mapped[str] = mapped_column(sa.String(200), default="")
    capabilities: Mapped[dict] = mapped_column(JSONType, default=dict)
    max_concurrency: Mapped[int] = mapped_column(sa.Integer, default=1)
    status: Mapped[str] = mapped_column(sa.String(16), default="offline")  # offline|online|revoked
    last_seen: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


# --------------------------------------------------------------------------- #
#  Predefined commands (a library for script nodes)
# --------------------------------------------------------------------------- #
class CommandDef(Base, TimestampMixin):
    """A named command (a shell script) that flow nodes can reuse.

    The same idea as an agent: a definition you create once and attach where you
    need it. `runner_id` says WHERE the command runs — NULL is this machine,
    otherwise the remote machine (worker) from the Machines tab.
    """
    __tablename__ = "commands"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120))
    description: Mapped[str] = mapped_column(sa.Text, default="")
    command: Mapped[str] = mapped_column(sa.Text, default="")
    timeout_s: Mapped[int] = mapped_column(sa.Integer, default=900)
    runner_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("runners.id", ondelete="SET NULL"), nullable=True)  # NULL = the local machine
    # Scope: NULL = a global command usable in every project, otherwise visible
    # and usable only inside that project (same rule as Agent.project_id).
    project_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)


class ChatPrompt(Base, TimestampMixin):
    """A reusable instruction for the chat's Draft-flow mode.

    Picked from the composer's Prompts menu, the body lands in the message
    box (the user edits it, then sends) — so a prompt is a scenario recipe:
    how to shape the drafted flow, which mechanisms to use, what to propose
    when the catalog lacks a fit. Scope follows the agents: NULL project =
    global (offered everywhere), otherwise the prompt belongs to one project
    and is offered only in its context. `position` orders the library
    (the seeds carry their file order).
    """
    __tablename__ = "chat_prompts"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120))
    description: Mapped[str] = mapped_column(sa.Text, default="")
    body: Mapped[str] = mapped_column(sa.Text, default="")
    position: Mapped[int] = mapped_column(sa.Integer, default=0)
    project_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)


class SharedMap(Base, TimestampMixin):
    """A named registry of logical names → real paths/names (e.g. status files).

    Referenced by `key` from drafted agents/nodes so the names stay identical
    across agents; materialized as ONE staged file (`file_ref`). Scope: NULL
    project = global, otherwise only that project (same rule as Agent).
    """
    __tablename__ = "shared_maps"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(sa.String(60))
    path: Mapped[str] = mapped_column(sa.String(300), default="maps/map.md")
    entries: Mapped[dict] = mapped_column(sa.JSON, default=dict)
    file_ref: Mapped[dict] = mapped_column(sa.JSON, default=dict)
    project_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)


class GroupTemplate(Base, TimestampMixin):
    """A named, reusable piece of a flow graph: nodes plus the edges between them.

    Kept outside the flow it was cut from, so the same group can be dropped into any
    other flow — the shape and the prompts travel, the node keys are re-generated on
    insert, so a template never collides with what the target flow already has.
    """
    __tablename__ = "group_templates"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120))
    description: Mapped[str] = mapped_column(sa.Text, default="")
    nodes: Mapped[list] = mapped_column(JSONType, default=list)   # [{key, kind, …}]
    edges: Mapped[list] = mapped_column(JSONType, default=list)   # [{from, to, …}]
    # NULL = the global library; otherwise the project the group was saved in.
    project_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)


class FlowChain(Base, TimestampMixin):
    """A named line of flows drawn in **Planned**: flow after flow, each step saying what
    starts it — a cron, a webhook, or the finish of the flow before it.

    The row itself schedules nothing: it is a *drawing* over ordinary triggers. It points
    at `steps`, each one a flow plus the trigger that starts its run, so a chain can be
    re-drawn (a name change, a different outcome on one arrow, a step removed) without ever
    asking whether a trigger is shared with a chain nobody drew.

    What *does* run because of it is a `PlanRun` (see below): pressing **Run** in Planned
    snapshots these steps into `plan_step_runs` and executes them one after another.
    """
    __tablename__ = "flow_chains"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(160), default="Chain")
    description: Mapped[str] = mapped_column(sa.Text, default="")
    steps: Mapped[list] = mapped_column(JSONType, default=list)   # [{flow_id, trigger_id}]
    enabled: Mapped[bool] = mapped_column(sa.Boolean, default=True)
    # A plan is drawn inside a project — enforced by the API (flows require one too).
    project_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)


class PlanRun(Base, TimestampMixin):
    """One **execution** of a chain: the flows of the line, run one after another.

    A chain is a drawing; a plan run is what happens when you press *Run* on it. The
    executor walks the steps in order, starting and waiting for one flow run at a time,
    so `flow → flow → …` really runs as one unit: one row to watch, one row to cancel,
    one place where the input of the next flow comes from the output of the previous one.

    `chain_id` is nullable on purpose: deleting the drawing must not delete the history
    of what it executed (the name is snapshotted in `chain_name`), exactly like deleting
    a chain leaves its triggers behind.
    """
    __tablename__ = "plan_runs"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    chain_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("flow_chains.id", ondelete="SET NULL"), nullable=True, index=True)
    chain_name: Mapped[str] = mapped_column(sa.String(160), default="")
    status: Mapped[str] = mapped_column(sa.String(24), default="pending", index=True)
    # pending|running|succeeded|failed|cancelled
    inputs: Mapped[dict] = mapped_column(JSONType, default=dict)     # every step gets these
    context: Mapped[dict] = mapped_column(JSONType, default=dict)    # worktree, origin, …
    error: Mapped[str] = mapped_column(sa.Text, default="")
    position: Mapped[int] = mapped_column(sa.Integer, default=0)     # the step being run
    total: Mapped[int] = mapped_column(sa.Integer, default=0)
    isolated: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class PlanStepRun(Base, TimestampMixin):
    """One flow of a plan run — the snapshot of a step plus what it did.

    The row is written when the plan starts, not when the step runs: `position`,
    `flow_id` and `condition` are frozen there, so editing (or deleting) the chain
    halfway through a run changes nothing about the run that is in flight — what was
    planned is what executes.
    """
    __tablename__ = "plan_step_runs"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    plan_run_id: Mapped[str] = mapped_column(
        sa.ForeignKey("plan_runs.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(sa.Integer, default=0)
    flow_id: Mapped[str] = mapped_column(sa.String(36), default="")
    flow_name: Mapped[str] = mapped_column(sa.String(160), default="")
    # pending|running|succeeded|failed|skipped|cancelled
    status: Mapped[str] = mapped_column(sa.String(24), default="pending", index=True)
    # What the arrow into this step says (`any`|`succeeded`|`failed`): the plan moves on
    # to this step only when the previous one finished that way. Always `any` for the head.
    condition: Mapped[str] = mapped_column(sa.String(16), default="any")
    trigger_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    flow_run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    error: Mapped[str] = mapped_column(sa.Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class Trigger(Base, TimestampMixin):
    """Starts a flow run on a schedule (cron), from an outside event (webhook) or when a
    run of another flow finishes (`flow_run`).

    The webhook secret is shown once at creation time; the database keeps only
    its hash (same pattern as the remote machines).

    For `flow_run` the trigger watches `source_flow_id` — every finished run of that flow
    (matching `source_outcome`) starts a run of `flow_id`. The dependency is a *trigger*,
    not a lock: this flow can still be started by hand at any time, and when the watched
    flow has nothing running the trigger simply waits for its next finished run.
    """
    __tablename__ = "triggers"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    flow_id: Mapped[str] = mapped_column(
        sa.ForeignKey("flows.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(sa.String(16))        # cron | webhook | flow_run
    name: Mapped[str] = mapped_column(sa.String(120), default="")
    schedule: Mapped[str] = mapped_column(sa.String(120), default="")  # cron expression
    # IANA zone the cron expression reads ("" = the computer's own local time).
    timezone: Mapped[str] = mapped_column(sa.String(64), default="")
    # `flow_run` only: which flow is watched and which finish counts.
    source_flow_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("flows.id", ondelete="CASCADE"), nullable=True, index=True)
    source_outcome: Mapped[str] = mapped_column(sa.String(16), default="any")  # any|succeeded|failed
    secret_hash: Mapped[str] = mapped_column(sa.String(128), default="")
    secret_hint: Mapped[str] = mapped_column(sa.String(12), default="")
    enabled: Mapped[bool] = mapped_column(sa.Boolean, default=True)
    inputs: Mapped[dict] = mapped_column(JSONType, default=dict)      # merged into the run
    # Should a run started by this trigger get its own git worktree? Off by default:
    # a recurring trigger would otherwise leave one worktree behind per firing.
    isolate: Mapped[bool] = mapped_column(sa.Boolean, default=False)
    last_fired_at: Mapped[datetime | None] = mapped_column(
        UtcDateTime(), nullable=True)
    last_flow_run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)


class TriggerFiring(Base):
    """What a trigger did: started a run, could not start one, did not start a second one for
    the same run (`skipped`, `flow_run_id` is the first one), or missed its time.

    Times missed in one go (the app was off, the computer asleep) are one row: `count` of
    them between `since` and `at`.
    """
    __tablename__ = "trigger_firings"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    trigger_id: Mapped[str] = mapped_column(
        sa.ForeignKey("triggers.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow, index=True)
    status: Mapped[str] = mapped_column(sa.String(16))       # started | refused | skipped | missed
    source: Mapped[str] = mapped_column(sa.String(16), default="")
    flow_run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    count: Mapped[int] = mapped_column(sa.Integer, default=1)
    since: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    note: Mapped[str] = mapped_column(sa.Text, default="")


class ApprovalRule(Base):
    """"Remember for this session" — automatic answers for calls to a given tool."""
    __tablename__ = "approval_rules"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(
        sa.ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    tool_name: Mapped[str] = mapped_column(sa.String(120))
    decision: Mapped[str] = mapped_column(sa.String(16), default="allow")  # allow|deny
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)


class NotifyRule(Base):
    """What one thing tells about itself, and through which channels
    (services/notify_rules.py). Keyed like `EntityMark`, no foreign key. `rule` holds only
    what differs from the level above; `entity_type` is one of `notify_rules.KINDS`."""
    __tablename__ = "notify_rules"
    entity_type: Mapped[str] = mapped_column(sa.String(20), primary_key=True)
    entity_id: Mapped[str] = mapped_column(sa.String(36), primary_key=True)
    rule: Mapped[dict] = mapped_column(JSONType, default=dict)


class RunSettings(Base):
    """How runs are started from one place (services/run_settings.py). `trigger`, which is also
    a block of a plan: {safe_copy, vars, files}; `plan`: {one_copy}. Keyed like `NotifyRule`."""
    __tablename__ = "run_settings"
    entity_type: Mapped[str] = mapped_column(sa.String(20), primary_key=True)
    entity_id: Mapped[str] = mapped_column(sa.String(36), primary_key=True)
    settings: Mapped[dict] = mapped_column(JSONType, default=dict)


class AppSetting(Base):
    """Settings changed from the UI (Settings page) — one JSON object per key."""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(sa.String(60), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONType, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), default=utcnow, onupdate=utcnow)


class ModelProvider(Base, TimestampMixin):
    """An LLM endpoint chats talk to directly (no agent, no CLI runner): a
    local Ollama server or any OpenAI-compatible API. Global by design — a
    provider chat picks one per conversation. The api_key sits in plain text
    in our own DB (Backup export warns about secrets, like everywhere else).
    """
    __tablename__ = "model_providers"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120), default="")
    kind: Mapped[str] = mapped_column(sa.String(24), default="ollama")  # ollama | openai
    base_url: Mapped[str] = mapped_column(sa.String(500), default="")
    api_key: Mapped[str] = mapped_column(sa.String(500), default="")
    # Preselected when a new provider chat is created with this provider
    # (chosen from the Models list in the Providers view).
    default_model: Mapped[str] = mapped_column(sa.String(200), default="")
    # Seconds to wait on this host before giving up; 0 = the Settings default.
    timeout_s: Mapped[float] = mapped_column(sa.Float, default=0.0)


class ProviderChat(Base, TimestampMixin):
    """One conversation with a model of a ModelProvider (the Sessions tab's
    'Chats'). Global or bound to a project, exactly like an agent session."""
    __tablename__ = "provider_chats"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(sa.String(200), default="")
    project_id: Mapped[str | None] = mapped_column(
        sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    provider_id: Mapped[str] = mapped_column(
        sa.ForeignKey("model_providers.id", ondelete="CASCADE"), index=True)
    model: Mapped[str] = mapped_column(sa.String(200), default="")
    system_prompt: Mapped[str] = mapped_column(sa.Text, default="")
    # Reasoning effort sent to the provider: "", low, medium, high.
    effort: Mapped[str] = mapped_column(sa.String(16), default="")


# --------------------------------------------------------------------------- #
#  Tags
# --------------------------------------------------------------------------- #
class Tag(Base, TimestampMixin):
    """A colored label, global by design: no project, assignable to any of the
    five tagged entity types (agent, flow, plan, session, chat). Names are
    unique case-insensitively, enforced in the service (no DB unique index —
    a plain one would be case-sensitive). `color` is always `#RRGGBB`."""
    __tablename__ = "tags"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(sa.String(120))
    color: Mapped[str] = mapped_column(sa.String(7))   # always "#RRGGBB"


class EntityTag(Base):
    """One assignment of a tag to an entity. `entity_type` holds the public
    string (`agent` | `flow` | `plan` | `session` | `chat`), never the table
    name; `entity_id` has no foreign key (polymorphic across five tables), so
    entity deletion cleans assignments up in code. The composite PK makes
    duplicates impossible; `ON DELETE CASCADE` on `tag_id` follows tag deletes.
    """
    __tablename__ = "entity_tags"
    entity_type: Mapped[str] = mapped_column(sa.String(20), primary_key=True)
    entity_id: Mapped[str] = mapped_column(sa.String(36), primary_key=True)
    tag_id: Mapped[str] = mapped_column(
        sa.ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)


class EntityMark(Base):
    """The marks of one thing: since when it is pinned and since when archived
    (services/marks.py). Keyed like `EntityTag` — no foreign key, so deleting the
    thing drops the row in code. A row exists only while at least one mark is set."""
    __tablename__ = "entity_marks"
    entity_type: Mapped[str] = mapped_column(sa.String(20), primary_key=True)
    entity_id: Mapped[str] = mapped_column(sa.String(36), primary_key=True)
    pinned_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    readonly_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class ProviderMessage(Base, TimestampMixin):
    """One message of a ProviderChat (role: user | assistant). `thinking`
    carries the model's reasoning stream (assistant only), shown collapsed
    above the reply like a session turn's reasoning block."""
    __tablename__ = "provider_messages"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    chat_id: Mapped[str] = mapped_column(
        sa.ForeignKey("provider_chats.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(sa.String(16))
    content: Mapped[str] = mapped_column(sa.Text, default="")
    thinking: Mapped[str] = mapped_column(sa.Text, default="")
    # Regeneration variants: a variant's fork_of_id points at its slot's root
    # assistant message; the root's active_variant_id is the shown variant.
    fork_of_id: Mapped[str | None] = mapped_column(
        sa.String(36), nullable=True, index=True)
    active_variant_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)


# --------------------------------------------------------------------------- #
#  Tags
# --------------------------------------------------------------------------- #
# The frozen palette a tag gets when the caller does not pick a color
# (services/tags.py picks randomly from this list; the service re-exports it
# as TAG_COLOR_PALETTE). At least eight distinct, valid `#RRGGBB` values.
TAG_COLOR_PALETTE = (
    "#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444",
    "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#84cc16",
    "#06b6d4", "#eab308",
)

