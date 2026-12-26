#!/usr/bin/env python3
"""End-to-end check of the merge conflict resolver, in a real browser.

Builds a real git repository with a merge stopped on conflicts (two text hunks,
a Polish file name, a binary file, a modify/delete conflict and a file git
merges by itself), starts the real application on a throwaway database, opens
the resolver window in Chromium and clicks through it. Then it checks what
ended up on disk and in the history. Any JavaScript error fails the run.

    /home/user/.venv-orch/bin/python tests/merge_resolver_smoke.py

It needs the backend requirements and `playwright` with its Chromium
(`python -m playwright install chromium`). Screenshots go to /tmp.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.models import Base, Flow, FlowRun
from playwright.sync_api import sync_playwright

IDENT = ["-c", "user.name=e2e", "-c", "user.email=e2e@local"]
APP_V1 = "def one():\n    return 1\n\ndef two():\n    return 2\n\ndef three():\n    return 3\n"
# Two hunks: one() changes on both sides; three() has one line on target and
# two lines on the run branch, so ticking a single run line is a custom pick.
RUN_APP = "def one():\n    return 11\n\ndef two():\n    return 2\n\ndef three():\n    total = 33\n    return total\n"
MAIN_APP = "def one():\n    return 10\n\ndef two():\n    return 2\n\ndef three():\n    return 30\n"


def git(*args: str, cwd: Path, check: bool = True) -> str:
    return subprocess.run(["git", *IDENT, *args], cwd=cwd, check=check,
                          capture_output=True, text=True).stdout


def build_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)
    (repo / "app.py").write_text(APP_V1, encoding="utf-8")
    (repo / "gone.txt").write_text("keep\n", encoding="utf-8")
    (repo / "zażółć.md").write_text("base\n", encoding="utf-8")
    (repo / "logo.bin").write_bytes(b"\x00\x01base")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "base", cwd=repo)

    git("checkout", "-q", "-b", "feature", cwd=repo)
    (repo / "app.py").write_text(RUN_APP, encoding="utf-8")
    (repo / "zażółć.md").write_text("run\n", encoding="utf-8")
    (repo / "logo.bin").write_bytes(b"\x00\x01run")
    (repo / "gone.txt").unlink()
    (repo / "notes.txt").write_text("added by the run\n", encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "run: rework one() and three()", cwd=repo)

    git("checkout", "-q", "main", cwd=repo)
    (repo / "app.py").write_text(MAIN_APP, encoding="utf-8")
    (repo / "zażółć.md").write_text("main\n", encoding="utf-8")
    (repo / "logo.bin").write_bytes(b"\x00\x01main")
    (repo / "gone.txt").write_text("changed on main\n", encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "main: adjust one() and three()", cwd=repo)

    git("merge", "--no-ff", "-q", "feature", "-m", "merge feature", cwd=repo, check=False)
    assert (repo / ".git" / "MERGE_HEAD").exists(), "the merge should stop on conflicts"
    return repo


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def seed_run(db: Path, repo: Path) -> str:
    engine = sa.create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        flow = Flow(name="e2e merge", graph={}, files=[], target_branch="main")
        session.add(flow)
        session.flush()
        run = FlowRun(flow_id=flow.id, status="succeeded", context={"merge_conflict": {
            "base_root": str(repo), "branch": "feature", "target": "main"}})
        session.add(run)
        session.commit()
        return run.id


def wait_for(url: str, timeout: float = 40) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except Exception:  # noqa: BLE001 — the server is still starting
            time.sleep(0.3)
    raise SystemExit(f"server did not come up at {url}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mr-e2e-"))
    repo = build_repo(tmp)
    db = tmp / "orch.db"
    run_id = seed_run(db, repo)
    (tmp / "data").mkdir()
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ,
           "DATABASE_URL": f"sqlite+aiosqlite:///{db}",
           "DATA_DIR": str(tmp / "data"),
           "APP_HOST": "127.0.0.1"}
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port)], cwd=ROOT / "backend", env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    failures: list[str] = []
    errors: list[str] = []
    try:
        wait_for(base)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
            # Browser console errors for failed requests are reported through the
            # response list below, so they are not counted twice.
            page.on("console", lambda msg: errors.append(f"console: {msg.text}")
                    if msg.type == "error" and "Failed to load resource" not in msg.text else None)
            rejected: list[str] = []
            page.on("response", lambda r: rejected.append(f"{r.status} {r.url}")
                    if r.status >= 400 else None)
            page.goto(base)
            page.wait_for_load_state("networkidle")
            page.evaluate(
                """async (runId) => {
                    const m = await import('/static/js/views/merge-resolver.js');
                    await m.openMergeResolver({ kind: 'flow', id: runId });
                }""", run_id)
            modal = page.locator("#modal-root .modal-xl")
            modal.wait_for()

            def check(name: str, ok: bool, detail: str = "") -> None:
                print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
                if not ok:
                    failures.append(name)

            def shot(name: str) -> None:
                page.screenshot(path=f"/tmp/mr-{name}.png")

            def toast(text: str) -> bool:
                try:
                    page.locator(".toast", has_text=text).first.wait_for(timeout=5000)
                    return True
                except Exception:  # noqa: BLE001
                    return False

            def row(name: str):
                return page.locator(f'#modal-root .mr-row[data-select="{name}"]')

            # 0. Overview: every file of the merge, with its status.
            names = page.locator("#modal-root .mr-row").all_inner_texts()
            check("file list shows all five files", len(names) == 5, f"{len(names)} rows")
            check("conflicts are marked", page.locator("#modal-root .mr-row.s-conflict").count() == 4)
            check("auto-merged file is marked", page.locator("#modal-root .mr-row.s-auto").count() == 1)
            check("header counts the files", "0 of 4 files" in modal.inner_text())
            check("complete is disabled while files conflict",
                  page.locator('#modal-root button[data-act="complete"]').is_disabled())
            shot("01-overview")

            # 1. Escape with conflicts left asks inside the window, and Cancel keeps it open.
            page.keyboard.press("Escape")
            check("Escape asks before leaving",
                  page.locator('#modal-root button[data-act="confirm-yes"]').count() == 1)
            page.locator('#modal-root button[data-act="confirm-no"]').click()
            check("Cancel keeps the window open", modal.count() == 1)

            # 2. app.py: two hunks, one whole side and one custom line selection.
            row("app.py").click()
            hunks = page.locator("#modal-root .mr-hunk")
            check("app.py has two conflict hunks", hunks.count() == 2, f"{hunks.count()} hunks")
            check("save is blocked while hunks are open",
                  page.locator('#modal-root button[data-act="save"]').is_disabled())
            hunks.nth(0).locator('.mr-hunk-bar button[data-pick="ours"]').click()
            hunks.nth(1).locator('button[data-line="theirs"][data-idx="0"]').click()  # one of two run lines
            check("hunk 1 shows the whole-side state",
                  "Taken from ours" in hunks.nth(0).inner_text())
            check("hunk 2 shows a custom selection",
                  "Custom selection" in hunks.nth(1).inner_text())
            check("save unlocks when every hunk is decided",
                  page.locator('#modal-root button[data-act="save"]').is_enabled())
            row("notes.txt").click()
            page.locator("#modal-root .mr-sbs-row").first.wait_for(timeout=5000)
            check("auto-merged diff preview opens for notes.txt",
                  page.locator("#modal-root .mr-sbs-row").count() >= 1)
            row("app.py").click()
            page.locator('#modal-root button[data-act="undo"]').click()
            undo_disabled_save = page.locator('#modal-root button[data-act="save"]').is_disabled()
            page.locator('#modal-root button[data-act="redo"]').click()
            check("undo/redo work on line picks",
                  undo_disabled_save and page.locator('#modal-root button[data-act="save"]').is_enabled())
            check("single footer without duplicate empty modal footer",
                  page.locator("#modal-root .modal-xl > footer").count() == 1
                  and not page.locator("#modal-root .modal-xl > footer").is_visible())
            shot("02-app-py-picked")
            page.locator('#modal-root button[data-act="save"]').click()
            check("saving app.py reports success", toast("Saved app.py"))
            check("app.py turns resolved", page.locator(
                '#modal-root .mr-row[data-select="app.py"].s-resolved').count() == 1)
            expected_app = "def one():\n    return 10\n\ndef two():\n    return 2\n\ndef three():\n    total = 33\n"
            check("app.py on disk has the picked lines",
                  (repo / "app.py").read_text(encoding="utf-8") == expected_app)

            # 3. Polish file name. First a manual result with leftover markers: the
            #    server must refuse it, and the window must stay as it was.
            row("zażółć.md").click()
            check("zażółć.md is listed and opens", hunks.count() == 1)
            before = (repo / "zażółć.md").read_text(encoding="utf-8")
            page.locator('#modal-root button[data-act="manual-on"]').click()
            page.locator("#modal-root #mr-editor").fill("<<<<<<< HEAD\nmain\n=======\nrun\n>>>>>>> feature\n")
            page.locator('#modal-root button[data-act="save"]').click()
            check("markers in a manual result are refused", toast("conflict markers"))
            check("the window survives the refusal", modal.count() == 1)
            check("the file is untouched by the refused save",
                  (repo / "zażółć.md").read_text(encoding="utf-8") == before)
            page.locator('#modal-root button[data-act="manual-off"]').click()
            hunks.nth(0).locator('.mr-hunk-bar button[data-pick="both"]').click()
            page.locator('#modal-root button[data-act="save"]').click()
            check("zażółć.md saved", toast("Saved zażółć.md"))
            check("zażółć.md keeps both sides",
                  (repo / "zażółć.md").read_text(encoding="utf-8") == "main\nrun\n")

            # 5. Binary file: whole-side choice.
            row("logo.bin").click()
            check("binary file gets the binary notice",
                  "Binary file" in page.locator("#modal-root .mr-view").inner_text())
            page.locator('#modal-root button[data-act="take"][data-side="theirs"]').click()
            check("binary file takes the run version", toast("Took the run side of logo.bin"))
            check("logo.bin on disk is the run version",
                  (repo / "logo.bin").read_bytes() == b"\x00\x01run")

            # 6. Modify/delete: the run deleted gone.txt; keep the deletion.
            row("gone.txt").click()
            view = page.locator("#modal-root .mr-view").inner_text()
            check("modify/delete conflict is explained", "Modify / delete conflict" in view)
            page.locator('#modal-root button[data-act="take"][data-side="theirs"]').click()
            check("deletion is kept", toast("Took the run side of gone.txt"))
            check("gone.txt is removed from the working tree", not (repo / "gone.txt").exists())
            shot("03-binary-and-delete")

            # 7. Everything resolved: complete asks inside the window, then commits.
            complete = page.locator('#modal-root button[data-act="complete"]')
            check("complete unlocks when every file is resolved", complete.is_enabled())
            page.locator("#modal-root #mr-msg").fill("Połącz feature — e2e")
            complete.click()
            check("complete asks before committing",
                  page.locator('#modal-root button[data-act="confirm-yes"]').count() == 1)
            page.locator('#modal-root button[data-act="confirm-yes"]').click()
            page.wait_for_selector("#modal-root .modal-xl", state="detached", timeout=10000)
            check("window closes after completing", modal.count() == 0)

            browser.close()

        subject = git("log", "-1", "--format=%s", cwd=repo).strip()
        parents = git("log", "-1", "--format=%P", cwd=repo).split()
        check("merge commit has the typed message", subject == "Połącz feature — e2e", subject)
        check("merge commit has two parents", len(parents) == 2, str(parents))
        check("merge state is gone", not (repo / ".git" / "MERGE_HEAD").exists())
        check("resolved list is cleared", not (repo / ".git" / "orchestrator-merge-resolved").exists())
        check("notes.txt came through the merge", (repo / "notes.txt").exists())
        check("no JavaScript errors", not errors, "; ".join(errors)[:500])
        check("only the refused save was rejected by the server",
              len(rejected) == 1 and "/merge-conflict/file" in rejected[0], "; ".join(rejected))
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()

    print(json.dumps({"failures": failures, "errors": errors}, ensure_ascii=False))
    return 1 if failures or errors else 0


if __name__ == "__main__":
    sys.exit(main())
