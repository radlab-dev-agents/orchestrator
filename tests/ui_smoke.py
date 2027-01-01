#!/usr/bin/env python3
"""UI test in a real browser (Playwright) + screenshots for docs/screens.

Requires a running application and the Playwright browser:
    pip install playwright && python -m playwright install chromium
    python tests/ui_smoke.py [http://127.0.0.1:8080]

It walks the user journey: create an agent -> streaming chat ->
flow with an approval gate -> settings, plus a light-theme pass. Any JS/console error fails the test.

The clean-up at the end deletes with raw SQL, against the database of the server that was
tested — point it at the right one when the server is not the default instance:
    SMOKE_DB=/tmp/orch2/orch.db python tests/ui_smoke.py http://127.0.0.1:8099
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"
DB_PATH = Path(os.environ.get("SMOKE_DB")
               or Path(__file__).resolve().parent.parent / "backend" / "data"
               / "orchestrator.db")
SCREENS = Path(__file__).resolve().parent.parent / "docs" / "screens"
SCREENS.mkdir(parents=True, exist_ok=True)

errors: list[str] = []


def drop_flow(page, flow_index: int, client_x: float, client_y: float) -> None:
    """Drag a flow of the Planned palette onto the canvas.

    The palette is a HTML5 drag source, and Chromium's synthetic mouse does not always
    start one — the drag is dispatched by hand, with a real `DataTransfer`.
    """
    items = page.locator(".fc-agent[data-flow]")
    flow_id = items.nth(flow_index).get_attribute("data-flow")
    page.evaluate("""([flowId, x, y]) => {
      const item = document.querySelector(`.fc-agent[data-flow="${flowId}"]`);
      const stage = document.querySelector('#fc-stage');
      const dt = new DataTransfer();
      item.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer: dt }));
      stage.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true,
        dataTransfer: dt, clientX: x, clientY: y }));
      stage.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true,
        dataTransfer: dt, clientX: x, clientY: y }));
      item.dispatchEvent(new DragEvent('dragend', { bubbles: true, dataTransfer: dt }));
    }""", [flow_id, client_x, client_y])
    page.wait_for_timeout(500)


def press_more(page, scope, label: str) -> None:
    """Open the "⋯" menu inside `scope` (a locator or the page) and choose an entry."""
    scope.locator("[data-more-btn]").last.click()
    page.locator(".ctx-menu .ctx-item", has_text=label).first.click()


def loaded(page) -> None:
    """The view is drawn: a button pressed before that would land on the old one."""
    page.wait_for_function(
        "() => { const v = document.querySelector('#view');"
        " return v && v.innerText.trim() && !v.innerText.includes('loading…'); }", timeout=20000)


def app_token() -> str:
    """The API token of the server under test, where the page reads it from.

    A server that enforces `APP_TOKEN` answers 401 to everything else, and the page
    takes the token from `localStorage` (Settings writes it there). `SMOKE_TOKEN` wins;
    without it the repo's own `.env` is read — the token of a server started from the
    repository, which is the usual case. Empty when there is nothing to seed: the
    server runs on loopback without a token, or the test only walks what is public.
    """
    token = os.environ.get("SMOKE_TOKEN", "").strip()
    if not token:
        env_file = Path(__file__).resolve().parent.parent / ".env"
        if env_file.exists():
            for line in env_file.read_text().splitlines():
                if line.strip().startswith("APP_TOKEN="):
                    token = line.split("=", 1)[1].strip().strip("\"'")
    return token


def cleanup_chain(name: str) -> None:
    """Deletes the chain the Planned section drew — and the triggers of its steps.

    A chain leaves its triggers behind on purpose (they are the schedule now); a chain
    this test drew is not, so they go with it.
    """
    if not DB_PATH.exists():
        return
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        rows = cur.execute("SELECT id, steps FROM flow_chains WHERE name = ?",
                           (name,)).fetchall()
        for chain_id, steps in rows:
            triggers = [step.get("trigger_id") for step in json.loads(steps or "[]")
                        if step.get("trigger_id")]
            if triggers:
                marks = ",".join("?" * len(triggers))
                cur.execute(f"DELETE FROM triggers WHERE id IN ({marks})", triggers)
            cur.execute("DELETE FROM flow_chains WHERE id = ?", (chain_id,))
        conn.commit()
    finally:
        conn.close()


def cleanup_created(since: float) -> None:
    """Deletes whatever this test managed to create — so it leaves no garbage behind.

    The test is local (same machine, same database), so we clean up with raw SQL:
    the API has no cascading delete for runs, and leaving "New flow" entries
    and demo runs behind pollutes the user's lists.
    """
    if not DB_PATH.exists():
        return
    since_iso = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(since - 5))
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM agents WHERE name IN "
                    "('UI Agent', 'UI Helper', 'UI Scratch')")
        agent_ids = [row[0] for row in cur.fetchall()]
        cur.execute("SELECT id FROM flows WHERE created_at >= ?", (since_iso,))
        flow_ids = [row[0] for row in cur.fetchall()]
        cur.execute("SELECT id FROM flow_runs WHERE created_at >= ?", (since_iso,))
        run_ids = [row[0] for row in cur.fetchall()]
        if flow_ids:
            marks = ",".join("?" * len(flow_ids))
            cur.execute(f"SELECT id FROM flow_runs WHERE flow_id IN ({marks})", flow_ids)
            run_ids += [row[0] for row in cur.fetchall()]
        run_ids = sorted(set(run_ids))
        # sessions created by flow nodes are titled "flow <run-id> / <node>"
        for run_id in run_ids:
            cur.execute("SELECT id FROM sessions WHERE title LIKE ?", (f"flow {run_id[:8]}%",))
            for (session_id,) in cur.fetchall():
                cur.execute("DELETE FROM run_events WHERE turn_id IN "
                            "(SELECT id FROM turns WHERE session_id = ?)", (session_id,))
                cur.execute("DELETE FROM approvals WHERE turn_id IN "
                            "(SELECT id FROM turns WHERE session_id = ?)", (session_id,))
                cur.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
                cur.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        if run_ids:
            marks = ",".join("?" * len(run_ids))
            cur.execute(f"DELETE FROM node_runs WHERE flow_run_id IN ({marks})", run_ids)
            cur.execute(f"DELETE FROM flow_runs WHERE id IN ({marks})", run_ids)
        if flow_ids:
            marks = ",".join("?" * len(flow_ids))
            cur.execute(f"DELETE FROM flows WHERE id IN ({marks})", flow_ids)
        if agent_ids:
            marks = ",".join("?" * len(agent_ids))
            cur.execute(f"SELECT id FROM sessions WHERE agent_id IN ({marks})", agent_ids)
            session_ids = [row[0] for row in cur.fetchall()]
            if session_ids:
                smarks = ",".join("?" * len(session_ids))
                cur.execute("DELETE FROM run_events WHERE turn_id IN "
                            f"(SELECT id FROM turns WHERE session_id IN ({smarks}))", session_ids)
                cur.execute("DELETE FROM approvals WHERE turn_id IN "
                            f"(SELECT id FROM turns WHERE session_id IN ({smarks}))", session_ids)
                cur.execute(f"DELETE FROM turns WHERE session_id IN ({smarks})", session_ids)
                cur.execute(f"DELETE FROM sessions WHERE id IN ({smarks})", session_ids)
            cur.execute(f"DELETE FROM agents WHERE id IN ({marks})", agent_ids)
        # the project of the journey (created in step 0): detach whatever is
        # left of it, drop its plan/trigger leftovers, then the row itself
        cur.execute("SELECT id FROM projects WHERE name = 'UI Smoke'")
        for (project_id,) in cur.fetchall():
            cur.execute("UPDATE sessions SET project_id = NULL WHERE project_id = ?",
                        (project_id,))
            cur.execute("SELECT id, steps FROM flow_chains WHERE project_id = ?",
                        (project_id,))
            chains = cur.fetchall()
            chain_ids = [row[0] for row in chains]
            if chain_ids:
                cmarks = ",".join("?" * len(chain_ids))
                triggers = [step.get("trigger_id")
                            for (_, steps) in chains
                            for step in json.loads(steps or "[]")
                            if step.get("trigger_id")]
                if triggers:
                    tmarks = ",".join("?" * len(triggers))
                    cur.execute(f"DELETE FROM triggers WHERE id IN ({tmarks})", triggers)
                cur.execute(f"DELETE FROM flow_chains WHERE id IN ({cmarks})", chain_ids)
            cur.execute("DELETE FROM triggers WHERE flow_id IN "
                        "(SELECT id FROM flows WHERE project_id = ?)", (project_id,))
            cur.execute("DELETE FROM group_templates WHERE project_id = ?", (project_id,))
            cur.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    started = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        token = app_token()
        if token:
            # a server that enforces APP_TOKEN answers 401 to everything else — and a
            # 401 on the way in even sends the page to Settings. The token is in
            # localStorage before the first request, so the walk starts authorised.
            context.add_init_script(
                "localStorage.setItem('orch_token', " + json.dumps(token) + ");")
        page = context.new_page()
        page.on("console", lambda msg: errors.append(f"console.{msg.type}: {msg.text}")
                if msg.type == "error" else None)
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))

        # the first-run tour would cover everything below
        page.goto(BASE + "/healthz")
        page.evaluate("""token => fetch('/api/system/onboarding', {method: 'PATCH',
          headers: {'Content-Type': 'application/json', 'X-App-Token': token},
          body: JSON.stringify({completed: true})})""", token)

        # --- 0. Project context -------------------------------------------
        # Flows and plans live inside projects now: create one first, so the rest
        # of the journey runs in a project context (the switcher keeps it for the
        # whole session — creating the project switches it automatically).
        page.goto(BASE + "/#/projects", wait_until="domcontentloaded")
        page.wait_for_selector("#new-project", timeout=15000)
        loaded(page)
        page.click("#new-project")
        page.wait_for_selector("#p-name", timeout=10000)
        page.fill("#p-name", "UI Smoke")
        page.fill("#p-path", str(Path(__file__).resolve().parent.parent))
        page.click(".modal footer .btn.primary")     # "Create"
        page.wait_for_selector(".proj-hero", timeout=15000)
        page.screenshot(path=str(SCREENS / "21-project.png"))
        print("✓ project created — the context switched to it")

        # the tabs of the project detail jump to the matching views, always
        # inside this project's context (regression: they used to be dead)
        proj_hash = page.evaluate("() => location.hash")
        page.click('.proj-tabs [data-tab="sessions"]')
        page.wait_for_function("() => location.hash === '#/sessions'", timeout=10000)
        page.wait_for_selector("#chat-kind", timeout=10000)
        assert page.input_value("#chat-kind") == "all", "the Chats tab did not open all chats"
        page.goto(BASE + "/" + proj_hash, wait_until="domcontentloaded")
        page.wait_for_selector(".proj-tabs", timeout=15000)
        page.click('.proj-tabs [data-tab="flow-sessions"]')
        page.wait_for_function("() => location.hash === '#/sessions'", timeout=10000)
        page.wait_for_selector("#chat-kind", timeout=10000)
        assert page.input_value("#chat-kind") == "flow", \
            "the Flow chats tab did not switch the kind of chats"
        page.evaluate("localStorage.setItem('orch_chat_origin', 'all')")
        page.goto(BASE + "/" + proj_hash, wait_until="domcontentloaded")
        page.wait_for_selector(".proj-hero", timeout=15000)
        print("✓ the project tabs navigate (Chats / Flow chats)")

        # --- 1. Agents -----------------------------------------------------
        page.goto(BASE + "/#/agents", wait_until="domcontentloaded")
        page.wait_for_selector("#new-agent")
        loaded(page)
        page.wait_for_timeout(400)
        page.screenshot(path=str(SCREENS / "00-start.png"))
        page.click("#new-agent")
        page.fill("#f-name", "UI Agent")
        # the rarely used options are folded; this test walks all of them
        for fold in page.locator(".modal details.options > summary").all():
            fold.click()
        page.fill("#f-desc", "Agent created by the UI test")

        # emoji from the picker (not typed by hand)
        page.click("#emoji-open")
        page.wait_for_selector(".emoji-panel:not([hidden])", timeout=10000)
        assert page.locator(".emoji-panel .emoji").count() >= 40, "the emoji list should be sizeable"
        page.screenshot(path=str(SCREENS / "12-agent-emoji.png"))
        page.click('.emoji-panel [data-emoji="🛠️"]')
        assert page.input_value("#f-emoji") == "🛠️"

        # working directory picked in the browser. The picker opens on the home
        # directory, which need not hold anything — the repository is one of its
        # shortcuts, and that is the directory worth picking.
        page.click("#cwd-open")
        page.wait_for_selector(".dir-row", timeout=10000)
        dir_path = page.input_value("#dir-path")
        assert dir_path.startswith("/"), f"the browser should show a path, got: {dir_path}"
        page.screenshot(path=str(SCREENS / "13-agent-cwd.png"))
        shortcut = page.locator('#dir-shortcuts [data-goto]', has_text="Application repository")
        assert shortcut.count() == 1, "the picker offers no shortcut to the repository"
        shortcut.click()
        page.wait_for_timeout(400)
        page.click("#dir-pick")
        assert page.input_value("#f-cwd").endswith("syqenza")

        # turn limit: "unlimited"
        page.check("#f-unlimited")
        assert page.is_disabled("#f-maxturns")

        # scope: this one stays global — the select offers every project too
        page.select_option("#f-project", "")
        page.select_option("#f-engine", "demo")
        page.fill("#f-system", "You are a concise assistant.")
        page.screenshot(path=str(SCREENS / "14-agent-limits.png"))
        page.click("button:has-text('Create agent')")
        page.wait_for_selector('.card:has-text("UI Agent")', timeout=15000)
        page.screenshot(path=str(SCREENS / "01-agents.png"))
        print("✓ agent created (global scope)")

        # a second agent, bound to the current project (the Scope default) —
        # the flow example needs two agents visible inside this project, and
        # both scopes get a chip on the card
        page.click("#new-agent")
        page.wait_for_selector("#f-name", timeout=10000)
        page.fill("#f-name", "UI Helper")
        page.select_option("#f-engine", "demo")
        page.click("button:has-text('Create agent')")
        page.wait_for_selector('.card:has-text("UI Helper")', timeout=15000)
        glob_card = page.locator(".card", has_text="UI Agent").first
        proj_card = page.locator(".card", has_text="UI Helper").first
        assert glob_card.locator(".chip.glob").count() == 1, "the global agent has no 🌐 chip"
        assert proj_card.locator(".chip.proj").count() == 1, "the project agent has no 📁 chip"
        print("✓ second agent created (project scope, both chips visible)")

        # a third agent only to walk the Delete button — a permanent removal,
        # not the archiving the Archive button does
        page.click("#new-agent")
        page.wait_for_selector("#f-name", timeout=10000)
        page.fill("#f-name", "UI Scratch")
        page.select_option("#f-engine", "demo")
        page.click("button:has-text('Create agent')")
        page.wait_for_selector('.card:has-text("UI Scratch")', timeout=15000)
        press_more(page, page.locator('.card:has-text("UI Scratch")'), "Delete")
        page.wait_for_selector(".modal", timeout=8000)
        page.click(".modal footer .btn.danger")
        page.wait_for_selector('.card:has-text("UI Scratch")', state="detached",
                               timeout=15000)
        print("✓ agent deleted for real (the card is gone, not archived)")

        # --- 2. Streaming chat --------------------------------------------
        card = page.locator(".card", has_text="UI Agent").first
        card.locator('[data-act="chat"]').click()
        page.wait_for_selector("#prompt", timeout=15000)
        page.fill("#prompt", "Look through the working directory and write a report.")
        page.click("#btn-send")
        page.wait_for_selector("text=demo engine", timeout=60000)
        page.wait_for_selector(".transcript .badge.ok", timeout=60000)
        page.wait_for_selector(".think", timeout=30000)
        assert "reasoning" in page.inner_text(".think summary")
        page.screenshot(path=str(SCREENS / "02-chat.png"))
        print("✓ streaming chat, turn finished (reasoning block visible)")

        # --- 3. Flow -------------------------------------------------------
        page.goto(BASE + "/#/flows", wait_until="domcontentloaded")
        page.wait_for_selector("#new-flow")
        loaded(page)
        # The modal may not open if the click lands while the list is being re-rendered —
        # one retry so the test is not flaky.
        for attempt in range(2):
            page.click("#new-flow")
            try:
                page.wait_for_selector("#btn-run", timeout=10000)
                break
            except Exception:
                if attempt == 1:
                    raise
                page.wait_for_timeout(500)
        # the flow this test builds — the list holds the installation's own flows too,
        # so the canvas section below opens *this* one by its route, not the first row
        flow_hash = page.evaluate("() => location.hash")
        press_more(page, page.locator("#topbar-actions"), "Insert an example")
        page.wait_for_timeout(300)
        press_more(page, page.locator("#topbar-actions"), "Check for problems")
        page.wait_for_selector("#flow-state:has-text('Ready to run')", timeout=15000)
        page.screenshot(path=str(SCREENS / "03-flow-editor.png"))
        print("✓ flow built from the example and validated")

        page.click("#btn-run")
        # one field per input the flow reads — the example reads inputs.task
        page.fill('[data-kv="run-inputs"] .kv-row:has([data-kv-name="task"]) textarea',
                  "UI smoke task", timeout=15000)
        page.click(".modal footer .btn.primary")
        page.wait_for_selector("[data-approve]", timeout=90000)
        page.screenshot(path=str(SCREENS / "04-flow-gate.png"))
        print("✓ the flow reached the approval gate")

        page.click("[data-approve]")
        page.wait_for_function(
            "() => document.querySelectorAll('.run-steps .tl-ok').length >= 4", timeout=90000)
        page.wait_for_timeout(600)
        page.screenshot(path=str(SCREENS / "05-flow-done.png"), full_page=True)
        print("✓ the flow finished after approval")

        # a second flow of this project — the Planned canvas draws a line out of
        # two flows, and its palette only offers this project's flows
        page.goto(BASE + "/#/flows", wait_until="domcontentloaded")
        page.wait_for_selector("#new-flow", timeout=15000)
        # same retry as the flow section above: the click may land while the
        # list is re-rendering, and then nothing happens
        for attempt in range(2):
            page.click("#new-flow")
            try:
                page.wait_for_selector("#btn-run", timeout=10000)
                break
            except Exception:
                if attempt == 1:
                    raise
                page.wait_for_timeout(500)
        page.wait_for_timeout(400)
        print("✓ second flow of the project created")

        # --- 4. Settings ---------------------------------------------------
        page.goto(BASE + "/#/settings", wait_until="domcontentloaded")
        page.wait_for_selector('[data-settings-card="engines"]')
        page.screenshot(path=str(SCREENS / "06-settings.png"))
        print("✓ settings render")

        # --- env library ---
        page.click('#subnav a[href="#/envs"]')
        page.wait_for_selector("#new-env-set", timeout=15000)
        page.wait_for_timeout(700)   # the list loads asynchronously
        if not page.locator(".env-set", has_text="Smoke env set").count():
            page.click("#new-env-set")
            page.fill("#s-name", "Smoke env set")
            page.fill("#s-desc", "created by the UI test")
            page.click(".modal footer .btn.primary")
            page.wait_for_selector("text=Smoke env set", timeout=15000)
        card = page.locator(".env-set", has_text="Smoke env set")
        card.locator("[data-add-var]").last.click()
        # a key unique per run — otherwise a repeated test gets 409 (the key already exists)
        var_key = f"SMOKE_{int(time.time()) % 100000}"
        page.fill("#v-key", var_key)
        page.fill("#v-value", "smoke-value")
        page.click(".modal footer .btn.primary")
        card.locator(f"text={var_key}").wait_for(timeout=15000)
        card_text = card.inner_text()
        assert "••••" in card_text, "the secret must not be shown in clear text"
        assert "smoke-value" not in card_text, "the secret value leaked into the UI"
        page.screenshot(path=str(SCREENS / "08-envs.png"))
        print("✓ env library: a set + a secret (value masked)")

        # --- 5. Runs -------------------------------------------------------
        page.goto(BASE + "/#/runs", wait_until="domcontentloaded")
        page.wait_for_selector("table.table", timeout=15000)
        page.screenshot(path=str(SCREENS / "07-runs.png"))
        print("✓ the run list")

        # the run graph in the run details (the same drawing as in the editor)
        page.click("tr[data-run]")
        page.wait_for_selector(".fd-node", timeout=20000)
        diagram_nodes = page.locator(".fd-node").count()
        assert diagram_nodes >= 3, f"the run graph has only {diagram_nodes} nodes"
        assert page.locator(".fd-edge").count() >= 2, "no edges in the run graph"
        page.locator(".fd-node").first.click()
        page.wait_for_selector(".tl-item.hl", timeout=8000)
        page.screenshot(path=str(SCREENS / "15-run-graph.png"))
        print(f"✓ run: a graph of {diagram_nodes} nodes + click -> timeline")

        # --- 6. Graphical flow editor (canvas) -----------------------------
        page.goto(BASE + "/" + flow_hash, wait_until="domcontentloaded")
        page.wait_for_selector(".fc-node", timeout=15000)
        base_nodes = page.locator(".fc-node").count()
        assert base_nodes >= 5, f"expected the example nodes, got {base_nodes}"
        assert page.locator(".fc-edge").count() >= 4, "no edges on the canvas"

        # add a node from the palette (double click = insert into a free spot)
        page.dblclick(".fc-agent >> nth=0")
        page.wait_for_timeout(350)
        assert page.locator(".fc-node").count() == base_nodes + 1, "the palette node was not added"

        # click a node -> the inspector with the prompt
        page.click('.fc-node[data-key="code"]')
        page.wait_for_selector("#fc-prompt", timeout=8000)
        assert page.input_value("#fc-agent"), "the inspector does not show the node agent"

        # dragging a node
        box = page.locator('.fc-node[data-key="code"]').bounding_box()
        before = (box["x"], box["y"])
        page.mouse.move(box["x"] + 60, box["y"] + 14)
        page.mouse.down()
        page.mouse.move(box["x"] + 170, box["y"] + 90, steps=8)
        page.mouse.up()
        page.wait_for_timeout(250)
        after = page.locator('.fc-node[data-key="code"]').bounding_box()
        assert abs(after["x"] - before[0]) > 30, "dragging a node does not work"

        # the settings panel takes room from the canvas — close it before drawing
        page.click("#fc-inspector-close")
        # connecting with ports: the last node -> "review" (the ports are named by the
        # side of the card they sit on: `.fc-port[data-port="right"]`)
        last = page.evaluate("() => [...document.querySelectorAll('.fc-node')].pop().dataset.key")
        src = page.locator(f'.fc-node[data-key="{last}"] .fc-port[data-port="right"]').bounding_box()
        dst = page.locator('.fc-node[data-key="review"] .fc-port[data-port="left"]').bounding_box()
        edges_before = page.locator(".fc-edge").count()
        page.mouse.move(src["x"] + src["width"] / 2, src["y"] + src["height"] / 2)
        page.mouse.down()
        page.mouse.move(dst["x"] + dst["width"] / 2, dst["y"] + dst["height"] / 2, steps=14)
        page.mouse.up()
        page.wait_for_timeout(300)
        assert page.locator(".fc-edge").count() == edges_before + 1, "connecting with ports does not work"
        assert page.locator("#fc-cond").count() == 1, "no edge inspector"

        page.screenshot(path=str(SCREENS / "09-canvas.png"))
        print("✓ canvas: adding, dragging, connecting with ports, inspector")

        # --- 6b. Planned: drawing a chain of flows -------------------------
        page.goto(BASE + "/#/planned", wait_until="domcontentloaded")
        page.wait_for_selector("#btn-new-plan", timeout=15000)
        page.wait_for_timeout(700)                    # the list loads asynchronously
        # A fresh project has no chains and its flows carry no triggers yet — the
        # list may legitimately be empty here; the real check is after the save
        # below ("the drawn chain is on the list").
        assert page.locator("#btn-new-plan").count() == 1, "the Planned view lost its header"
        page.goto(BASE + "/#/planned/chains", wait_until="domcontentloaded")
        page.wait_for_selector(".fc-agent[data-flow]", timeout=15000)
        # the palette holds this project's flows; a fresh project starts with an
        # empty canvas (no chains yet) — the line is drawn below
        assert page.locator(".fc-agent[data-flow]").count() >= 2, \
            "the palette offers fewer than two flows of this project"
        page.screenshot(path=str(SCREENS / "19-planned-canvas.png"))

        # A line of two flows the canvas does not carry yet — the flows already drawn
        # belong to the lines that are, and dropping one of them says "already here".
        chain_name = f"UI chain {int(time.time()) % 100000}"
        drawn = set(page.evaluate("""() => [...document.querySelectorAll('.fc-node.is-flow .fc-node-key')]
                                           .map((el) => el.textContent.trim())"""))
        palette = page.locator(".fc-agent[data-flow]")
        free = [index for index in range(palette.count())
                if palette.nth(index).get_attribute("data-flow") not in drawn]
        assert len(free) >= 2, "every flow of this installation is already drawn"
        spot = page.evaluate("""() => {                       // a spot with no node under it
          const box = document.querySelector('#fc-stage').getBoundingClientRect();
          for (let y = box.bottom - 30; y > box.top + 20; y -= 15) {
            for (let x = box.left + 20; x < box.right - 20; x += 15) {
              const el = document.elementFromPoint(x, y);
              if (el && !el.closest('.fc-node')) return [x, y];
            }
          }
          return null;
        }""")
        assert spot, "no empty spot on the canvas"
        drop_flow(page, free[0], spot[0], spot[1])            # a line of its own
        head = page.locator(".fc-node.is-flow").last.bounding_box()
        drop_flow(page, free[1], head["x"] + head["width"] * 0.7, head["y"] + head["height"] / 2)
        page.fill("#fc-bar-name", chain_name)
        page.locator("#fc-bar-name").dispatch_event("change")
        page.wait_for_timeout(300)
        assert page.locator(".fc-chain", has_text=chain_name).count() == 1, "the frame is not named"

        page.click("#fc-bar-save")
        page.wait_for_timeout(2000)
        badge = page.evaluate("() => document.querySelector('#fc-bar-dirty').textContent")
        assert "unsaved" not in badge, f"the bar still asks to be saved after a save: {badge!r}"

        # back to the list (the arrow asks first if anything is still unsaved)
        page.click("#view-back")
        page.wait_for_timeout(600)
        if page.locator(".modal").count():
            page.locator(".modal button", has_text="Leave").click()
            page.wait_for_timeout(900)
        assert page.locator("#view-title").inner_text() == "Schedule", "the arrow did not go back"
        assert page.locator(".chain-row", has_text=chain_name).count() == 1, \
            "the drawn chain is not on the list"
        page.screenshot(path=str(SCREENS / "20-planned-list.png"))
        cleanup_chain(chain_name)
        page.click("#refresh")
        page.wait_for_timeout(900)
        print("✓ planned: the canvas draws a chain, saves it, the list shows it")

        # --- 10. Remote machines: the secret is visible right away ---------
        page.goto(BASE + "/#/machines", wait_until="domcontentloaded")
        page.wait_for_selector("#new-machine", timeout=15000)
        machine_name = f"UI machine {int(time.time()) % 100000}"
        page.click("#new-machine")
        page.wait_for_selector("#m-name", timeout=10000)
        page.fill("#m-name", machine_name)
        page.click(".modal footer .btn.primary")
        # Regression: the modal with the secret used to close instantly and the secret was lost.
        page.wait_for_selector("#cmd", timeout=10000)
        secret_line = page.input_value("#cmd")
        assert "run-worker.sh" in secret_line and "--secret orch_" in secret_line, \
            f"command without a secret: {secret_line[:80]}"
        page.screenshot(path=str(SCREENS / "16-machine-secret.png"))
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        assert page.locator(".card", has_text=machine_name).count() == 1, \
            "the machine did not show up in the list without a refresh"
        # clean up: delete the test machine
        press_more(page, page.locator(".card", has_text=machine_name), "Delete")
        page.wait_for_selector(".modal footer .btn.danger", timeout=8000)
        page.click(".modal footer .btn.danger")
        page.wait_for_timeout(600)
        print("✓ machines: secret shown right away, the list is current, cleanup OK")

        # --- 11. Home and Ctrl+K -------------------------------------------
        page.goto(BASE + "/#/home", wait_until="domcontentloaded")
        page.wait_for_selector("#start-text", timeout=15000)
        assert page.locator("#nav a").count() == 5, "the sidebar should hold five sections"
        page.keyboard.press("Control+k")
        page.keyboard.type("new agent")
        page.keyboard.press("Enter")
        page.wait_for_selector(".modal #f-name", timeout=20000)
        page.keyboard.press("Escape")
        page.goto(BASE + "/#/home", wait_until="domcontentloaded")
        page.wait_for_selector("#start-text", timeout=15000)
        page.click('[data-start-mode="ask"]')
        page.fill("#start-text", "Say hello")
        page.click("#start button[type=submit]")
        page.wait_for_function("() => location.hash.startsWith('#/sessions/')", timeout=15000)
        page.wait_for_selector(".transcript .badge.ok", timeout=60000)
        print("✓ Home starts a chat; Ctrl+K opens the agent form")

        page.goto(BASE + "/#/dashboard", wait_until="domcontentloaded")
        page.wait_for_selector(".dash-tile", timeout=15000)
        shown = page.locator(".dash-tile").count()
        page.click("#dash-edit")
        page.click('[data-add="agents"]')
        page.wait_for_function("n => document.querySelectorAll('.dash-tile').length === n", arg=shown + 1)
        page.locator("[data-remove]").last.click()
        page.wait_for_function("n => document.querySelectorAll('.dash-tile').length === n", arg=shown)
        page.click("#dash-done")
        print("✓ Dashboard: a tile is added and removed")

        # --- 12. Theme toggle (dark / light) -------------------------------
        page.goto(BASE + "/#/agents", wait_until="domcontentloaded")
        page.wait_for_selector("#theme-toggle", timeout=10000)
        page.wait_for_selector("#new-agent", timeout=10000)

        def force_theme(mode: str) -> None:
            page.evaluate("mode => localStorage.setItem('orch_theme', mode)", mode)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#theme-toggle", timeout=10000)

        force_theme("dark")
        assert page.get_attribute("html", "data-theme") == "dark", "dark mode did not apply"
        page.wait_for_timeout(350)
        page.screenshot(path=str(SCREENS / "18-theme-dark.png"))

        force_theme("light")
        assert page.get_attribute("html", "data-theme") == "light", "light mode did not apply"
        page.wait_for_timeout(350)
        page.screenshot(path=str(SCREENS / "17-theme-light.png"))

        # the toggle switches the mode and remembers the choice
        page.click("#theme-toggle")
        page.wait_for_timeout(350)
        toggled = page.get_attribute("html", "data-theme")
        assert toggled == "dark", f"the toggle did not switch to dark (got {toggled})"
        stored = page.evaluate("() => localStorage.getItem('orch_theme')")
        assert stored == "dark", f"the choice was not stored (got {stored})"
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#theme-toggle", timeout=10000)
        assert page.get_attribute("html", "data-theme") == "dark", "the theme was not persisted"

        # back to the automatic mode for a clean state
        force_theme("auto")
        print("✓ theme: dark and light render, the toggle persists the choice")

        browser.close()

    if errors:
        print("\n❌ browser errors:")
        for err in errors:
            print("  -", err)
        return 1
    cleanup_created(started)
    print("✓ cleaned up: the agents / flows / runs created by the test")
    print(f"\n✅ UI OK — screenshots in {SCREENS}")
    return 0


def run():
    try:
        return main()
    except Exception as exc:  # noqa: BLE001
        print(f"\n❌ test aborted: {type(exc).__name__}: {str(exc)[:300]}")
        for err in errors[:10]:
            print("  -", err)
        return 1


if __name__ == "__main__":
    sys.exit(run())
