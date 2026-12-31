"""From a run to a pull request: push its branch and open the request.

`gh` opens it when it is installed and logged in. Without it the branch is still pushed
and the answer is a link to the form of the hosting service, filled in as far as it allows.
Nothing here forces a push or touches the checkout of the repository.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
from urllib.parse import quote, urlencode

import sqlalchemy as sa

from ..models import Flow, FlowRun, NodeRun, Project, utcnow
from . import commit_msg, versions, worktrees
from .costs import run_cost
from .worktrees import GitError, _git

PUSH_TIMEOUT_S = 180
MAX_BODY = 20000
_CREDENTIALS = re.compile(r"(\w+://)[^/@\s]+@")
_SLUG = re.compile(r"[^a-z0-9]+")


def _redact(text: str) -> str:
    """A remote may carry a token in its address; an error message must not."""
    return _CREDENTIALS.sub(r"\1", text)


async def _exec(argv: list[str], cwd: str, stdin: str = "",
                timeout: float = PUSH_TIMEOUT_S) -> tuple[int, str, str]:
    """A command that may talk to a server: never asks for a password, never hangs."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -oBatchMode=yes")
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin.encode("utf-8")), timeout)
    except (TimeoutError, asyncio.CancelledError) as exc:
        proc.kill()
        await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise GitError(f"{argv[0]} {argv[1]} did not finish in {int(timeout)} s") from None
    return (proc.returncode or 0, _redact(out.decode("utf-8", "replace")),
            _redact(err.decode("utf-8", "replace")))


async def remote_of(repo: str) -> tuple[str, str]:
    """(name, address) of the remote to push to: `origin`, or the only other one."""
    names = (await _git("remote", cwd=repo, check=False))[1].split()
    if not names:
        raise GitError("the repository has no remote to push to — add one with "
                       "`git remote add origin <address>`")
    name = "origin" if "origin" in names else names[0]
    url = (await _git("remote", "get-url", name, cwd=repo, check=False))[1].strip()
    return name, url


def web_address(url: str) -> str:
    """https://host/owner/repo of a remote address, "" when there is none (a local path)."""
    match = re.match(r"^(?:https?|ssh|git)://(?:[^/@]+@)?([^/:]+)(?::\d+)?/(.+?)(?:\.git)?/?$", url) \
        or re.match(r"^(?:[\w.-]+@)([\w.-]+):(?!/)(.+?)(?:\.git)?/?$", url)
    return f"https://{match[1]}/{match[2]}" if match else ""


def form_link(url: str, base: str, head: str, title: str, body: str) -> str:
    """The page of the hosting service that opens a request for this branch."""
    web = web_address(url)
    host = web.split("/")[2] if web else ""
    body = body[:3000]              # an address has its limits; the rest can be pasted
    if "github" in host:
        return f"{web}/compare/{quote(base)}...{quote(head)}?" + urlencode(
            {"expand": 1, "title": title, "body": body})
    if "gitlab" in host:
        return f"{web}/-/merge_requests/new?" + urlencode({
            "merge_request[source_branch]": head, "merge_request[target_branch]": base,
            "merge_request[title]": title, "merge_request[description]": body})
    if "bitbucket" in host:
        return f"{web}/pull-requests/new?" + urlencode({"source": head, "dest": base})
    return ""


async def _default_base(repo: str, remote: str) -> str:
    ref = (await _git("symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD",
                      cwd=repo, check=False))[1].strip()
    if ref.startswith(f"{remote}/"):
        return ref.removeprefix(f"{remote}/")
    current = await worktrees.current_branch(repo)
    return current if current and current != "HEAD" else "main"


def _short(text: str, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


async def _describe(db, run: FlowRun, flow: Flow | None, changes: str) -> tuple[str, str]:
    """(title, description) made of what the run knows: the task, the answer, the checks."""
    graph = await versions.graph_for_run(db, run, flow) or {}
    nodes = {n.get("key"): n for n in graph.get("nodes") or []}
    rows = (await db.execute(sa.select(NodeRun).where(
        NodeRun.flow_run_id == run.id, NodeRun.status.in_(("succeeded", "failed")))
        .order_by(NodeRun.finished_at))).scalars().all()
    name = flow.name if flow else "a flow"
    task = str((run.inputs or {}).get("task") or "").strip()
    title = _short((task.splitlines() or [""])[0], 72) or name
    parts = []
    if task:
        parts.append(f"## Task\n\n{_short(task, 3000)}")
    answers = [r for r in rows if r.kind == "agent" and r.status == "succeeded"
               and str((r.outputs or {}).get("text") or "").strip()]
    if answers:
        parts.append(f"## What was done\n\n{_short(answers[-1].outputs['text'], 6000)}")
    checks = [r for r in rows if r.kind == "script"]
    if checks:
        parts.append("## Checks\n\n" + "\n".join(
            f"- {'✅' if r.status == 'succeeded' else '❌'} "
            f"{(nodes.get(r.node_key) or {}).get('label') or r.node_key}" for r in checks))
    if changes:
        parts.append(f"## Files\n\n```\n{_short(changes, 4000)}\n```")
    cost = await run_cost(db, run.id)
    if cost["turns"]:
        more = " or more" if cost["unpriced"] else ""
        price = f", ${cost['cost_usd']:.2f}{more}" if cost["cost_usd"] else ""
        parts.append(f"---\nMade by the flow “{name}”: {cost['turns']} agent "
                     f"step{'' if cost['turns'] == 1 else 's'}{price}.")
    return title, "\n\n".join(parts)[:MAX_BODY]


async def _places(db, run: FlowRun) -> tuple[str, str]:
    project = await db.get(Project, run.project_id) if run.project_id else None
    return await worktrees.locate(run.context or {}, project.root_path if project else "")


async def _merged(repo: str, branch: str, into: str, tree: str) -> bool:
    """Is everything the run did already in the branch `into`?"""
    if (await _git("merge-base", "--is-ancestor", branch, into, cwd=repo, check=False))[0]:
        return False
    return not tree or not (await _git("status", "--porcelain", cwd=tree, check=False))[1].strip()


async def propose(db, run: FlowRun) -> dict:
    """Everything the window shows before anything leaves this computer."""
    ctx = run.context or {}
    branch = ctx.get("worktree_branch")
    if not branch or branch == "(detached)" or not ctx.get("base_root"):
        raise GitError("this run did not work on a separate copy, so it has no branch to push — "
                       "run the flow with “separate copy” on")
    base_root, tree = await _places(db, run)
    remote, url = await remote_of(base_root)
    flow = await db.get(Flow, run.flow_id) if run.flow_id else None
    done = ctx.get("pull_request") or {}
    default = await _default_base(base_root, remote)
    base = done.get("base") or (ctx.get("target_branch") or "").strip() \
        or ((flow.target_branch or "").strip() if flow else "") or default
    fork = ctx.get("fork_commit") or ctx.get("base_commit")
    tip = await worktrees.resolve_ref(base_root, branch)
    if not done and tip != fork and await _merged(base_root, branch, base, tree):
        # Merged here into the branch it was made for: what is left is the way from there on.
        if base == default or await _merged(base_root, branch, default, tree):
            raise GitError(f"the changes of this run are already in “{default}”, or it made none — "
                           "there is nothing to propose")
        base = default
    if not fork:
        for start in (base, f"{remote}/{base}", "HEAD"):
            fork = (await _git("merge-base", start, branch, cwd=base_root, check=False))[1].strip()
            if fork:
                break
    changes = await worktrees.diff_stat(tree, fork) if tree else \
        (await _git("diff", "--stat", fork, branch, cwd=base_root, check=False))[1].strip()
    if not changes:
        raise GitError("this run changed no files — there is nothing to propose")
    title, body = await _describe(db, run, flow, changes)
    slug = _SLUG.sub("-", title.lower().encode("ascii", "ignore").decode())[:40].strip("-")
    return {"title": title, "body": body, "base": base, "remote": remote,
            "address": web_address(url) or _redact(url),
            "branch": done.get("branch") or f"syqenza/{slug or 'run'}-{run.id[:8]}",
            "gh": bool(shutil.which("gh")), "existing": done or None}


async def create(db_scope, flow_run_id: str, *, title: str = "", body: str = "",
                 base: str = "", draft: bool = False) -> dict:
    # A title typed by the human is their commit message — used verbatim.
    # Without one, the leftover work gets the normal step template.
    explicit_title = " ".join(title.split())[:250]
    """Commit what the run left, push its branch, open the request. Run again, it only
    pushes: the request that is already there picks the new commits up by itself."""
    async with db_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None:
            raise GitError("run does not exist")
        plan = await propose(db, run)
        repo, tree = await _places(db, run)
        flow = await db.get(Flow, run.flow_id) if run.flow_id else None
        project = await db.get(Project, run.project_id) if run.project_id else None
        ctx = dict(run.context or {})
        overrides = {k: str(getattr(project, k, "") or "") for k in
                     ("git_user_name", "git_user_email", "commit_template")} \
            if project else {}
        if explicit_title:
            step_text = explicit_title
            author = await worktrees.resolve_author(repo, overrides or None)
        else:
            step_text, author = await commit_msg.build_worktree_commit(
                db, repo=repo, project=overrides or None, worktree=tree,
                flow_name=flow.name if flow else "flow",
                node_label=f"run {flow_run_id[:8]}", node_key="run",
                run_id=flow_run_id)
    title = " ".join((title or plan["title"]).split())[:250]
    body, base = body or plan["body"], (base or plan["base"]).strip()
    if base.startswith("-") or (await _git("check-ref-format", "--branch", base,
                                           cwd=repo, check=False))[0]:
        raise GitError(f"invalid branch name: {base!r}")
    if tree:
        await worktrees.commit_all(tree, step_text, author=author)
    head, remote = plan["branch"], plan["remote"]
    code, _, err = await _exec(
        ["git", "push", remote, f"refs/heads/{ctx['worktree_branch']}:refs/heads/{head}"],
        repo)
    if code:
        raise GitError(f"git push to {remote} failed: {err.strip()[-800:]}")

    existing = plan["existing"] or {}
    result = {"branch": head, "base": base, "remote": remote, "at": utcnow().isoformat(),
              "url": existing.get("url", ""), "created": bool(existing.get("created")), "note": ""}
    if not result["created"]:
        _, address = await remote_of(repo)
        if plan["gh"] and web_address(address):
            argv = ["gh", "pr", "create", "--head", head, "--base", base, "--title", title,
                    "--body-file", "-", *(["--draft"] if draft else [])]
            code, out, err = await _exec(argv, repo, stdin=body)
            links = re.findall(r"https://\S+", out if not code else err)
            if links and (not code or "already exists" in err):
                result.update(url=links[-1], created=True)
            else:
                result["note"] = f"gh could not open it: {err.strip()[-400:]}"
        if not result["created"]:
            result["url"] = form_link(address, base, head, title, body)
            result["note"] = result["note"] or ("" if plan["gh"] else "gh is not installed")
    async with db_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is not None:
            run.context = {**(run.context or {}), "pull_request": result}
    return result
