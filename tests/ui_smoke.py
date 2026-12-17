#!/usr/bin/env python3
"""UI test in a real browser (Playwright) + screenshots for docs/screens.

Requires a running application and the Playwright browser:
    pip install playwright && python -m playwright install chromium
    python tests/ui_smoke.py [http://127.0.0.1:8080]

It walks the user journey: create an agent -> streaming chat ->
flow with an approval gate -> settings, plus a light-theme pass. Any JS/console error fails the test.
"""
from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"
DB_PATH = Path(__file__).resolve().parent.parent / "backend" / "data" / "orchestrator.db"
SCREENS = Path(__file__).resolve().parent.parent / "docs" / "screens"
SCREENS.mkdir(parents=True, exist_ok=True)

errors: list[str] = []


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
        cur.execute("SELECT id FROM agents WHERE name = 'UI Agent'")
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
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    started = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("console", lambda msg: errors.append(f"console.{msg.type}: {msg.text}")
                if msg.type == "error" else None)
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))

        # --- 1. Agents -----------------------------------------------------
        page.goto(BASE + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#new-agent")
        page.wait_for_timeout(400)
        page.screenshot(path=str(SCREENS / "00-start.png"))
        page.click("#new-agent")
        page.fill("#f-name", "UI Agent")
        page.fill("#f-desc", "Agent created by the UI test")

        # emoji from the picker (not typed by hand)
        page.click("#emoji-open")
        page.wait_for_selector(".emoji-panel:not([hidden])", timeout=10000)
        assert page.locator(".emoji-panel .emoji").count() >= 40, "the emoji list should be sizeable"
        page.screenshot(path=str(SCREENS / "12-agent-emoji.png"))
        page.click('.emoji-panel [data-emoji="🛠️"]')
        assert page.input_value("#f-emoji") == "🛠️"

        # working directory picked in the browser
        page.click("#cwd-open")
        page.wait_for_selector(".dir-row", timeout=10000)
        dir_path = page.input_value("#dir-path")
        assert dir_path.startswith("/"), f"the browser should show a path, got: {dir_path}"
        page.screenshot(path=str(SCREENS / "13-agent-cwd.png"))
        page.click('.dir-row:has-text("orchestrator")')
        page.wait_for_timeout(400)
        page.click("#dir-pick")
        assert page.input_value("#f-cwd").endswith("orchestrator")

        # turn limit: "unlimited"
        page.check("#f-unlimited")
        assert page.is_disabled("#f-maxturns")

        page.select_option("#f-engine", "demo")
        project_options = page.eval_on_selector_all(
            "#f-project option", "els => els.map(e => e.value).filter(Boolean)")
        if project_options:
            page.select_option("#f-project", project_options[0])
        page.fill("#f-system", "You are a concise assistant.")
        page.screenshot(path=str(SCREENS / "14-agent-limits.png"))
        page.click("button:has-text('Create agent')")
        page.wait_for_selector("text=UI Agent", timeout=15000)
        page.screenshot(path=str(SCREENS / "01-agents.png"))
        print("✓ agent created")

        # --- 2. Streaming chat --------------------------------------------
        card = page.locator(".card", has_text="UI Agent").first
        card.locator('[data-act="chat"]').click()
        page.wait_for_selector("#prompt", timeout=15000)
        page.fill("#prompt", "Look through the working directory and write a report.")
        page.click("#btn-send")
        page.wait_for_selector("text=demo engine", timeout=60000)
        page.wait_for_selector(".badge.ok", timeout=60000)
        page.wait_for_selector(".think", timeout=30000)
        assert "reasoning" in page.inner_text(".think summary")
        page.screenshot(path=str(SCREENS / "02-chat.png"))
        print("✓ streaming chat, turn finished (reasoning block visible)")

        # --- 3. Flow -------------------------------------------------------
        page.goto(BASE + "/#/flows", wait_until="domcontentloaded")
        page.wait_for_selector("#new-flow")
        # The modal may not open if the click lands while the list is being re-rendered —
        # one retry so the test is not flaky.
        for attempt in range(2):
            page.click("#new-flow")
            try:
                page.wait_for_selector("#btn-example", timeout=10000)
                break
            except Exception:
                if attempt == 1:
                    raise
                page.wait_for_timeout(500)
        page.click("#btn-example")
        page.wait_for_timeout(300)
        page.click("#btn-validate")
        page.wait_for_selector("text=The graph is valid", timeout=15000)
        page.screenshot(path=str(SCREENS / "03-flow-editor.png"))
        print("✓ flow built from the example and validated")

        page.click("#btn-run")
        page.wait_for_selector("#r-inputs", timeout=15000)
        page.click("button:has-text('START')")
        page.wait_for_selector("[data-approve]", timeout=90000)
        page.screenshot(path=str(SCREENS / "04-flow-gate.png"))
        print("✓ the flow reached the approval gate")

        page.click("[data-approve]")
        page.wait_for_function(
            "() => document.querySelectorAll('.badge.ok').length >= 4", timeout=90000)
        page.wait_for_timeout(600)
        page.screenshot(path=str(SCREENS / "05-flow-done.png"), full_page=True)
        print("✓ the flow finished after approval")

        # --- 4. Settings ---------------------------------------------------
        page.goto(BASE + "/#/settings", wait_until="domcontentloaded")
        page.wait_for_selector("text=CLI engines")
        page.screenshot(path=str(SCREENS / "06-settings.png"))
        print("✓ settings render")

        # --- env library ---
        page.click('#nav a[data-route="envs"]')
        page.wait_for_selector("#new-env-set", timeout=15000)
        page.wait_for_timeout(700)   # the list loads asynchronously
        if not page.locator(".env-set", has_text="Smoke env set").count():
            page.click("#new-env-set")
            page.fill("#s-name", "Smoke env set")
            page.fill("#s-desc", "created by the UI test")
            page.click(".modal footer .btn.primary")
            page.wait_for_selector("text=Smoke env set", timeout=15000)
        card = page.locator(".env-set", has_text="Smoke env set")
        card.locator("[data-add-var]").click()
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
        page.goto(BASE + "/#/flows", wait_until="domcontentloaded")
        page.wait_for_selector('[data-open]', timeout=15000)
        page.click('[data-open]')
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

        # connecting with ports: the last node -> "review"
        last = page.evaluate("() => [...document.querySelectorAll('.fc-node')].pop().dataset.key")
        src = page.locator(f'.fc-node[data-key="{last}"] .fc-port.out').bounding_box()
        dst = page.locator('.fc-node[data-key="review"] .fc-port.in').bounding_box()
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
        page.locator(".card", has_text=machine_name).locator("[data-del]").click()
        page.wait_for_selector(".modal footer .btn.danger", timeout=8000)
        page.click(".modal footer .btn.danger")
        page.wait_for_timeout(600)
        print("✓ machines: secret shown right away, the list is current, cleanup OK")

        # --- 11. Theme toggle (dark / light) -------------------------------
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
