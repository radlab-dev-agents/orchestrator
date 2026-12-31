"""Shared cleanup for manually deleted runs (flows, plans, sessions).

Manual deletes only: this module never runs on finish/cancel/merge and
there is no background sweep. The caller deletes the DB rows and commits
first, then calls :func:`purge_artifacts` with the impact collected
*before* the delete. Purge is therefore the only destructive step, and it
refuses anything that is not provably this run's own artefact:

* worktrees still referenced by another *live* FlowRun/PlanRun are skipped;
* branches are deleted only for the ``agent/``, ``flow/``, ``node/`` and
  ``plan/`` prefixes (never a human branch such as ``main``/``develop``);
* files are deleted only under ``DATA_DIR``.
"""
from __future__ import annotations

import logging
from pathlib import Path

from ..config import settings
from . import worktrees

log = logging.getLogger("syqenza.run_cleanup")

SAFE_BRANCH_PREFIXES = ("agent/", "flow/", "node/", "plan/")
# Statuses that mean the run may still write into its worktree.
LIVE_STATUSES = frozenset({
    "pending", "running", "waiting", "queued", "waiting_approval",
})

__all__ = [
    "SAFE_BRANCH_PREFIXES", "LIVE_STATUSES",
    "is_safe_branch", "is_under_data_dir", "is_live",
    "collect_delete_impact", "collect_delete_impact_async",
    "purge_artifacts", "execute_purge",
]


def _get(obj, key, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def is_safe_branch(name) -> bool:
    return isinstance(name, str) and name.startswith(SAFE_BRANCH_PREFIXES)


def is_live(status) -> bool:
    return isinstance(status, str) and status in LIVE_STATUSES


def is_under_data_dir(path, data_dir=None) -> bool:
    """True when `path` resolves strictly inside the data directory."""
    try:
        base = Path(data_dir or settings.data_dir).resolve()
        target = Path(path).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return target != base and base in target.parents


def _norm(path) -> str:
    return str(path or "").strip()


class _Collector:
    def __init__(self, data_dir=None):
        self.data_dir = Path(data_dir or settings.data_dir)
        self.worktrees: dict[str, dict] = {}
        self.branches: dict[str, dict] = {}
        self.files: dict[str, dict] = {}
        self.merge_conflicts: list[dict] = []
        self.warnings: list[str] = []

    def worktree(self, path, branch="", repo="", source="", owner=""):
        path, branch, repo = _norm(path), _norm(branch), _norm(repo)
        if not path:
            return
        entry = self.worktrees.setdefault(path, {
            "path": path, "branch": "", "repo": "", "sources": [],
            "owners": [], "shared_with": [], "skipped": False,
            "exists": Path(path).is_dir()})
        if branch and not entry["branch"]:
            entry["branch"] = branch
        if repo and not entry["repo"]:
            entry["repo"] = repo
        if source and source not in entry["sources"]:
            entry["sources"].append(source)
        if owner and owner not in entry["owners"]:
            entry["owners"].append(owner)

    def branch(self, name, repo="", source="", owner=""):
        name, repo = _norm(name), _norm(repo)
        if not name:
            return
        entry = self.branches.setdefault(name, {
            "name": name, "repo": repo, "sources": [], "owners": [],
            "shared_with": [], "deletable": is_safe_branch(name),
            "skipped": False})
        if repo and not entry["repo"]:
            entry["repo"] = repo
        if source and source not in entry["sources"]:
            entry["sources"].append(source)
        if owner and owner not in entry["owners"]:
            entry["owners"].append(owner)

    def file(self, path, source="", owner=""):
        path = _norm(path)
        if not path:
            return
        entry = self.files.setdefault(path, {
            "path": path, "sources": [], "owners": [], "exists": Path(path).is_file()})
        if source and source not in entry["sources"]:
            entry["sources"].append(source)
        if owner and owner not in entry["owners"]:
            entry["owners"].append(owner)

    def conflict(self, marker, source="", owner=""):
        marker = _as_dict(marker)
        if not marker:
            return
        files = marker.get("files") or []
        self.merge_conflicts.append({
            "source": source, "owner": owner,
            "base_root": _norm(marker.get("base_root")),
            "worktree_path": _norm(marker.get("worktree_path")),
            "branch": _norm(marker.get("branch") or marker.get("agent_branch")),
            "agent_path": _norm(marker.get("agent_path")),
            "agent_branch": _norm(marker.get("agent_branch")),
            "target": _norm(marker.get("target")),
            "files": [str(f) for f in files if f],
            "pending_merge": bool(marker.get("pending_merge"))})

    def context(self, ctx, source="", owner="", default_repo=""):
        ctx = _as_dict(ctx)
        repo = _norm(ctx.get("base_root")) or default_repo
        path, branch = _norm(ctx.get("worktree_path")), _norm(ctx.get("worktree_branch"))
        if path or branch:
            if path:
                self.worktree(path, branch, repo, source, owner)
            if branch:
                self.branch(branch, repo, source, owner)
        if ctx.get("diff_patch_path"):
            self.file(ctx["diff_patch_path"], source, owner)
        if isinstance(ctx.get("merge_conflict"), dict):
            self.conflict(ctx["merge_conflict"], source, owner)

    def turn(self, turn, source="turn", owner="", default_repo=""):
        owner = owner or _norm(_get(turn, "id"))
        path, branch = _norm(_get(turn, "worktree_path")), _norm(_get(turn, "worktree_branch"))
        repo = _norm(_as_dict(_get(turn, "output")).get("base_root")) or default_repo
        if path or branch:
            if path:
                self.worktree(path, branch, repo, source, owner)
            if branch:
                self.branch(branch, repo, source, owner)
        self.file(_get(turn, "diff_patch_path"), source, owner)
        self.file(_get(turn, "log_path"), source, owner)

    def node_run(self, node, source="node_run", owner="", default_repo=""):
        owner = owner or _norm(_get(node, "id"))
        outputs = _as_dict(_get(node, "outputs"))
        duel = _as_dict(outputs.get("duel"))
        for entry in duel.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            path, branch = _norm(entry.get("path")), _norm(entry.get("branch"))
            if path:
                self.worktree(path, branch, default_repo, f"{source}.duel", owner)
            if branch:
                self.branch(branch, default_repo, f"{source}.duel", owner)
        marker = outputs.get("merge_conflict")
        if isinstance(marker, dict):
            self.conflict(marker, f"{source}.merge_conflict", owner)
            if marker.get("agent_path"):
                self.worktree(marker["agent_path"], marker.get("agent_branch") or "",
                              default_repo, f"{source}.merge_conflict", owner)
            if marker.get("agent_branch"):
                self.branch(marker["agent_branch"], default_repo,
                            f"{source}.merge_conflict", owner)
            # The marker's base_root is the run worktree (the merge hub);
            # its own tree is already covered by the run context.

    def other_context(self, ctx, owner_id, owner_status):
        """Collect (path, branch) pairs referenced by another run, for sharing."""
        refs = set()
        ctx = _as_dict(ctx)
        if ctx.get("worktree_path"):
            refs.add(("worktree", _norm(ctx["worktree_path"])))
        if ctx.get("worktree_branch"):
            refs.add(("branch", _norm(ctx["worktree_branch"])))
        return refs


def collect_delete_impact(*, flow_run=None, plan_run=None, turns=(),
                          node_runs=(), other_flow_runs=(), other_plan_runs=(),
                          data_dir=None) -> dict:
    """Delete-impact for a run, before anything is deleted.

    Accepts ORM rows or plain dicts with the same fields. Returns exactly::

        {"worktrees": [{"path", "branch", "repo", "sources", "owners",
                        "shared_with", "skipped", "exists"}],
         "branches": [{"name", "repo", "sources", "owners", "shared_with",
                       "deletable", "skipped"}],
         "files": [{"path", "sources", "owners", "exists"}],
         "merge_conflicts": [{"source", "owner", "base_root",
                              "worktree_path", "branch", "agent_path",
                              "agent_branch", "target", "files",
                              "pending_merge"}],
         "shared_with": [<other run ids>],
         "warnings": [<str>],
         "skipped": [{"kind": "worktree"|"branch", "path"|"name",
                      "reason", "shared_with"}]}

    Worktrees/branches referenced by another live FlowRun/PlanRun are
    marked ``skipped`` (and listed in ``skipped``); purge honours that.
    Files outside ``DATA_DIR`` are dropped from ``files`` with a warning.
    """
    col = _Collector(data_dir)
    default_repo = ""
    if flow_run is not None:
        ctx = _as_dict(_get(flow_run, "context"))
        default_repo = _norm(ctx.get("base_root"))
        col.context(ctx, "flow_run.context", _norm(_get(flow_run, "id")))
    if plan_run is not None:
        ctx = _as_dict(_get(plan_run, "context"))
        default_repo = default_repo or _norm(ctx.get("base_root"))
        col.context(ctx, "plan_run.context", _norm(_get(plan_run, "id")))
    for turn in turns or ():
        col.turn(turn, default_repo=default_repo)
    for node in node_runs or ():
        col.node_run(node, default_repo=default_repo)

    # Sharing: only live other runs block a purge.
    shared_ids: list[str] = []
    for other, kind in [(o, "flow_run") for o in other_flow_runs or ()] + \
                       [(o, "plan_run") for o in other_plan_runs or ()]:
        other_id = _norm(_get(other, "id"))
        if not other_id or not is_live(_get(other, "status")):
            continue
        refs = col.other_context(_get(other, "context"), other_id, _get(other, "status"))
        hits_wt = [p for k, p in refs if k == "worktree" and p in col.worktrees]
        hits_br = [n for k, n in refs if k == "branch" and n in col.branches]
        if not hits_wt and not hits_br:
            continue
        if other_id not in shared_ids:
            shared_ids.append(other_id)
        for path in hits_wt:
            entry = col.worktrees[path]
            if other_id not in entry["shared_with"]:
                entry["shared_with"].append(other_id)
            entry["skipped"] = True
            # A branch whose only worktree is shared must not be deleted
            # either: the other run may still need it.
            if entry.get("branch") in col.branches:
                col.branches[entry["branch"]]["skipped"] = True
                if other_id not in col.branches[entry["branch"]]["shared_with"]:
                    col.branches[entry["branch"]]["shared_with"].append(other_id)
        for name in hits_br:
            entry = col.branches[name]
            if other_id not in entry["shared_with"]:
                entry["shared_with"].append(other_id)
            entry["skipped"] = True

    skipped = []
    for entry in col.worktrees.values():
        if entry["skipped"]:
            skipped.append({"kind": "worktree", "path": entry["path"],
                            "reason": "shared-with-live-run",
                            "shared_with": list(entry["shared_with"])})
            col.warnings.append(
                f"worktree {entry['path']} is still used by live run(s) "
                f"{', '.join(entry['shared_with'])} — skipped")
    for entry in col.branches.values():
        if entry["skipped"]:
            skipped.append({"kind": "branch", "name": entry["name"],
                            "reason": "shared-with-live-run",
                            "shared_with": list(entry["shared_with"])})
        elif not entry["deletable"]:
            col.warnings.append(
                f"branch {entry['name']} is not under a safe prefix "
                f"({', '.join(SAFE_BRANCH_PREFIXES)}) — kept")

    files = []
    for entry in col.files.values():
        if is_under_data_dir(entry["path"], col.data_dir):
            files.append(entry)
        else:
            col.warnings.append(
                f"file {entry['path']} is outside DATA_DIR — kept")

    return {"worktrees": list(col.worktrees.values()),
            "branches": list(col.branches.values()),
            "files": files,
            "merge_conflicts": col.merge_conflicts,
            "shared_with": shared_ids,
            "warnings": col.warnings,
            "skipped": skipped}


async def collect_delete_impact_async(db, *, flow_run_id=None, plan_run_id=None,
                                      data_dir=None) -> dict:
    """DB-backed variant: loads the run, its NodeRuns/Turns and other runs.

    Must be called before the DB delete is committed.
    """
    import sqlalchemy as sa

    from ..models import FlowRun, NodeRun, PlanRun, PlanStepRun, Turn

    flow_run = plan_run = None
    node_runs: list = []
    turns: list = []
    if flow_run_id:
        flow_run = await db.get(FlowRun, flow_run_id)
        node_runs = (await db.execute(
            sa.select(NodeRun).where(NodeRun.flow_run_id == flow_run_id))).scalars().all()
    if plan_run_id:
        plan_run = await db.get(PlanRun, plan_run_id)
        steps = (await db.execute(
            sa.select(PlanStepRun).where(PlanStepRun.plan_run_id == plan_run_id))).scalars().all()
        for step in steps:
            if not step.flow_run_id:
                continue
            if flow_run is None:
                flow_run = await db.get(FlowRun, step.flow_run_id)
            node_runs += (await db.execute(
                sa.select(NodeRun).where(NodeRun.flow_run_id == step.flow_run_id))).scalars().all()
    node_ids = [n.id for n in node_runs]
    if node_ids:
        turns = (await db.execute(
            sa.select(Turn).where(Turn.node_run_id.in_(node_ids)))).scalars().all()
    own_flow_ids = {flow_run_id} | {s.flow_run_id for s in
                                     (await db.execute(sa.select(PlanStepRun).where(
                                         PlanStepRun.plan_run_id == plan_run_id))).scalars().all()
                                     if plan_run_id and s.flow_run_id}
    other_flows = (await db.execute(sa.select(FlowRun))).scalars().all()
    other_plans = (await db.execute(sa.select(PlanRun))).scalars().all()
    return collect_delete_impact(
        flow_run=flow_run, plan_run=plan_run, turns=turns, node_runs=node_runs,
        other_flow_runs=[r for r in other_flows if r.id not in own_flow_ids],
        other_plan_runs=[r for r in other_plans if r.id != plan_run_id],
        data_dir=data_dir)


async def _main_repo_of(path: str) -> str:
    """The main repository of a worktree, via its common git dir."""
    import asyncio

    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "rev-parse", "--git-common-dir", cwd=path,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate()
    except OSError:
        return ""
    if proc.returncode != 0 or not out.strip():
        return ""
    common = Path(out.decode("utf-8", "replace").strip())
    if not common.is_absolute():
        common = Path(path) / common
    return str(common.parent) if common.name == ".git" else str(common)


async def purge_artifacts(impact: dict, *, data_dir=None, dry_run: bool = False) -> dict:
    """Execute a previously collected impact. Caller commits the DB delete first.

    Order: worktrees (``worktree remove`` + ``prune`` via
    :func:`worktrees.remove_worktree`), then safe-prefix branches with
    ``branch -D``, then files under ``DATA_DIR``. Skipped/shared and
    unsafe entries are left untouched. Returns a report dict.
    """
    data_dir = Path(data_dir or settings.data_dir)
    report = {"removed_worktrees": [], "removed_branches": [], "removed_files": [],
              "skipped": [], "errors": []}
    impact = _as_dict(impact)

    for entry in impact.get("worktrees") or []:
        if entry.get("skipped"):
            report["skipped"].append(entry)
            continue
        path, repo = _norm(entry.get("path")), _norm(entry.get("repo"))
        if not path:
            continue
        if dry_run:
            report["removed_worktrees"].append(path)
            continue
        try:
            target_repo = repo
            if not target_repo or target_repo == path or not Path(target_repo).is_dir():
                target_repo = await _main_repo_of(path) or target_repo
            await worktrees.remove_worktree(target_repo or path, path)
        except Exception as exc:  # noqa: BLE001 — report, keep purging the rest
            report["errors"].append(f"worktree {path}: {exc}")
            log.warning("run_cleanup: worktree %s: %s", path, exc)
        if not Path(path).exists():
            report["removed_worktrees"].append(path)
        else:
            report["errors"].append(f"worktree {path}: still present")

    for entry in impact.get("branches") or []:
        if entry.get("skipped"):
            report["skipped"].append(entry)
            continue
        name, repo = _norm(entry.get("name")), _norm(entry.get("repo"))
        if not name or not is_safe_branch(name):
            continue
        if not repo or not Path(repo).is_dir():
            report["errors"].append(f"branch {name}: no repository")
            continue
        if dry_run:
            report["removed_branches"].append(name)
            continue
        try:
            if await worktrees.resolve_ref(repo, f"refs/heads/{name}"):
                await worktrees._git("branch", "-D", name, cwd=repo, check=False)
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"branch {name}: {exc}")
            log.warning("run_cleanup: branch %s: %s", name, exc)
        if not await worktrees.resolve_ref(repo, f"refs/heads/{name}"):
            report["removed_branches"].append(name)

    for entry in impact.get("files") or []:
        path = _norm(entry.get("path") if isinstance(entry, dict) else entry)
        if not path or not is_under_data_dir(path, data_dir):
            continue
        if dry_run:
            report["removed_files"].append(path)
            continue
        try:
            target = Path(path)
            if target.is_file() or target.is_symlink():
                target.unlink()
        except OSError as exc:
            report["errors"].append(f"file {path}: {exc}")
        if not Path(path).exists():
            report["removed_files"].append(path)

    return report


# Alias: later callers may prefer the verb-first name.
execute_purge = purge_artifacts
