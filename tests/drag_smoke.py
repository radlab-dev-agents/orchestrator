#!/usr/bin/env python3
"""Dragging in a real browser (Playwright): the flow editor, the Planned canvas, a run diagram.

Requires a running application and the Playwright browser:
    pip install -r requirements-ui.txt && python -m playwright install chromium
    python tests/drag_smoke.py [http://127.0.0.1:8080]

It makes its own project, flows and plans over the API, drags with the mouse, checks the
drawing and what a save stores, and removes what it made. A JS error fails the test; the
screen at the moment of a failure is left in the temporary directory.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"
ROOT = Path(__file__).resolve().parent.parent


def app_token() -> str:
    """`SMOKE_TOKEN`, else `APP_TOKEN` of the repository's `.env` — empty on an open server."""
    token = os.environ.get("SMOKE_TOKEN", "").strip()
    env_file = ROOT / ".env"
    if not token and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("APP_TOKEN="):
                token = line.split("=", 1)[1].strip().strip("\"'")
    return token


TOKEN = app_token()


def api(method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if TOKEN:
        request.add_header("X-App-Token", TOKEN)
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()
    return json.loads(payload) if payload else None


def until(check, what: str, seconds: float = 20):
    """The first truthy value of `check()` — a save or a run takes a moment."""
    deadline = time.time() + seconds
    while True:
        value = check()
        if value:
            return value
        assert time.time() < deadline, f"timed out: {what}"
        time.sleep(0.2)


# --------------------------------------------------------------------------- #
#  What the test draws on
# --------------------------------------------------------------------------- #
made_flows: list[str] = []
made_chains: list[str] = []
made_commands: list[str] = []


def new_flow(project: str, name: str, places: dict[str, tuple[int, int]],
             arrows: list[str] = (), groups: list[dict] = (), sides: dict | None = None,
             conditions: dict[str, str] | None = None) -> str:
    """A flow of script nodes; `arrows` are pairs like "ab", each `on_success` unless
    `conditions` says otherwise for that pair. `sides` are the ports the arrows use
    (`from_port`, `to_port`); left out, the canvas picks."""
    flow = api("POST", "/api/flows", {
        "name": name, "project_id": project,
        "nodes": [{"key": key, "kind": "script", "command": "true",
                   "position": {"x": x, "y": y}} for key, (x, y) in places.items()],
        "edges": [{"from": a, "to": b,
                   "condition": (conditions or {}).get(a + b, "on_success"),
                   **(sides or {})}
                  for a, b in arrows],
        "groups": list(groups)})
    made_flows.append(flow["id"])
    return flow["id"]


def new_plan(project: str, name: str, steps: list[dict]) -> str:
    chain = api("POST", "/api/flow-chains",
                {"name": name, "project_id": project, "steps": steps})
    made_chains.append(chain["id"])
    return chain["id"]


def saved(flow_id: str) -> tuple[set[str], set[tuple[str, str, str]]]:
    """The stored node keys and arrows of a flow."""
    graph = api("GET", f"/api/flows/{flow_id}")["graph"]
    return ({node["key"] for node in graph["nodes"]},
            {(e["from"], e["to"], e.get("condition") or "always") for e in graph["edges"]})


def plan_steps(chain_id: str) -> list[dict]:
    return api("GET", f"/api/flow-chains/{chain_id}")["steps"]


# --------------------------------------------------------------------------- #
#  The canvas
# --------------------------------------------------------------------------- #
CARDS = """() => Object.fromEntries([...document.querySelectorAll('.fc-node')].map((n) =>
  [n.dataset.key, {x: n.offsetLeft, y: n.offsetTop, w: n.offsetWidth, h: n.offsetHeight}]))"""


def open_canvas(page, url: str, cards: int) -> None:
    page.goto(f"{BASE}/{url}")
    until(lambda: page.locator(".fc-node").count() == cards, f"{cards} cards on {url}")
    page.wait_for_timeout(300)


def cards(page) -> dict[str, dict]:
    return page.evaluate(CARDS)


def overlapping(boxes: dict[str, dict]) -> list[tuple[str, str]]:
    keys = sorted(boxes)
    return [(a, b) for i, a in enumerate(keys) for b in keys[i + 1:]
            if boxes[a]["x"] < boxes[b]["x"] + boxes[b]["w"]
            and boxes[b]["x"] < boxes[a]["x"] + boxes[a]["w"]
            and boxes[a]["y"] < boxes[b]["y"] + boxes[b]["h"]
            and boxes[b]["y"] < boxes[a]["y"] + boxes[a]["h"]]


def centre(locator) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def card_grip(page, key: str) -> tuple[float, float]:
    """A point of a card's header — away from its ports, so a drag moves the card."""
    box = page.locator(f'.fc-node[data-key="{key}"]').bounding_box()
    return box["x"] + 60, box["y"] + 14


def on_arrow(page, index: int, share: float = 0.5, below: int = 0) -> tuple[float, float]:
    """A screen point on the drawn arrow `index`, `share` of the way along it — or `below`
    it by that many canvas pixels (the canvas may be zoomed out)."""
    return tuple(page.evaluate("""([index, share, below]) => {
      const path = document.querySelector(`[data-edge="${index}"] .fc-edge-line`);
      const at = path.getPointAtLength(path.getTotalLength() * share);
      const on = new DOMPoint(at.x, at.y + below).matrixTransform(path.getScreenCTM());
      return [on.x, on.y];
    }""", [index, share, below]))


def empty_spot(page) -> tuple[float, float]:
    box = page.locator("#fc-stage").bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] - 90


def drag(page, start: tuple[float, float], end: tuple[float, float], while_over=None) -> None:
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(start[0] + 8, start[1] + 8, steps=3)
    page.mouse.move(*end, steps=12)
    page.mouse.move(end[0] + 1, end[1], steps=2)
    if while_over:
        while_over()
    page.mouse.up()
    page.wait_for_timeout(350)


def palette(page, selector: str) -> tuple[float, float]:
    item = page.locator(f".fc-palette {selector}").first
    item.scroll_into_view_if_needed()
    return centre(item)


def save(page) -> None:
    page.keyboard.press("Control+s")


# --------------------------------------------------------------------------- #
#  The flow editor
# --------------------------------------------------------------------------- #
def flow_insert(page, project: str) -> None:
    flow = new_flow(project, "Drag insert", {"a": (60, 60), "b": (350, 60), "c": (640, 60)},
                    ["ab", "bc"])
    open_canvas(page, f"#/flows/{flow}", 3)
    before = cards(page)

    lit = []
    drag(page, palette(page, '[data-kind="script"]'),
         on_arrow(page, 0, below=10),                         # beside the line is enough
         while_over=lambda: lit.append(page.locator(".fc-edge.insert").count()))
    assert lit == [1], "the arrow under the dragged block is not highlighted"
    assert page.locator(".fc-edge.insert").count() == 0, "the highlight stayed after the drop"
    after = cards(page)
    new = (set(after) - set(before)).pop()
    assert page.locator(".fc-edge").count() == 3
    # the gap was 80 px: the card takes b's place, b and c move out by one column
    assert (after[new]["x"], after[new]["y"]) == (350, 60), after[new]
    assert (after["a"]["x"], after["b"]["x"], after["c"]["x"]) == (60, 640, 930), after
    assert not overlapping(after), overlapping(after)

    page.keyboard.press("Control+z")                          # one step undoes all of it
    until(lambda: page.locator(".fc-node").count() == 3, "undo of the insert")
    assert cards(page) == before and page.locator(".fc-edge").count() == 2
    page.keyboard.press("Control+Shift+z")
    until(lambda: page.locator(".fc-node").count() == 4, "redo of the insert")

    save(page)
    until(lambda: len(saved(flow)[0]) == 4, "the flow is saved")
    assert saved(flow)[1] == {("a", new, "on_success"), (new, "b", "on_success"),
                              ("b", "c", "on_success")}, saved(flow)[1]
    print("✓ a block dropped on an arrow goes between its two steps (and undoes at once)")

    # a note is not a step, and an empty spot is not an arrow
    open_canvas(page, f"#/flows/{flow}", 4)
    drag(page, palette(page, '[data-kind="note"]'), on_arrow(page, 0))
    drag(page, palette(page, '[data-kind="approval"]'), empty_spot(page))
    assert page.locator(".fc-node").count() == 6 and page.locator(".fc-edge").count() == 3
    print("✓ a note or a drop beside the arrows adds a block and leaves the arrows alone")

    # a predefined command goes in the same way; an arrow of a vertical flow opens downwards
    command = api("POST", "/api/commands",
                  {"name": "Drag command", "command": "true", "project_id": project})["id"]
    made_commands.append(command)
    column = new_flow(project, "Drag column", {"a": (200, 40), "b": (200, 180)}, ["ab"])
    open_canvas(page, f"#/flows/{column}", 2)
    drag(page, palette(page, f'[data-command="{command}"]'), on_arrow(page, 0))
    boxes = cards(page)
    new = (set(boxes) - {"a", "b"}).pop()
    assert (boxes[new]["x"], boxes[new]["y"]) == (200, 180), boxes
    assert boxes["b"]["x"] == 200 and boxes["b"]["y"] > 180 + boxes[new]["h"], boxes
    save(page)
    until(lambda: len(saved(column)[0]) == 3, "the flow is saved")
    nodes = api("GET", f"/api/flows/{column}")["graph"]["nodes"]
    assert [n.get("command_id") for n in nodes if n["key"] == new] == [command], nodes
    print("✓ a predefined command goes into an arrow, here downwards")

    # between two members of a group the new step joins it; a collapsed group hides its
    # cards, but the room is made as if they were shown
    for collapsed, arrow, members in ((False, 0, ["a", "b"]), (True, 1, ["a", "b"])):
        flow = new_flow(project, f"Drag group {collapsed}",
                        {"a": (60, 60), "b": (350, 60), "c": (640, 60)}, ["ab", "bc"],
                        [{"id": "g", "nodes": members, "collapsed": collapsed}],
                        {"from_port": "right", "to_port": "left"})
        page.goto(f"{BASE}/#/flows/{flow}")
        page.wait_for_selector(".fc-group")
        page.wait_for_timeout(300)
        drag(page, palette(page, '[data-kind="script"]'), on_arrow(page, arrow))
        save(page)
        until(lambda url=f"/api/flows/{flow}": len(api("GET", url)["graph"]["nodes"]) == 4,
              "the flow is saved")
        graph = api("GET", f"/api/flows/{flow}")["graph"]
        places = {n["key"]: n["position"]["x"] for n in graph["nodes"]}
        new = (set(places) - {"a", "b", "c"}).pop()
        if collapsed:                                             # a, b | new, c
            assert [places[k] for k in ("a", "b", new, "c")] == [60, 350, 640, 930], places
            assert graph["groups"][0]["nodes"] == members
        else:                                                     # a, new, b | c
            assert [places[k] for k in ("a", new, "b", "c")] == [60, 350, 640, 930], places
            assert graph["groups"][0]["nodes"] == [*members, new]
    print("✓ groups: a step put inside one joins it; a collapsed one keeps its room")


def flow_insert_existing(page, project: str) -> None:
    # a loose card already on the canvas, dragged onto an arrow, goes between its ends —
    # the palette insert, without creating a card
    flow = new_flow(project, "Drag insert existing",
                    {"a": (60, 60), "b": (350, 60), "c": (640, 60), "d": (350, 300)},
                    ["ab", "bc"], conditions={"ab": "on_failure"})
    open_canvas(page, f"#/flows/{flow}", 4)
    before = cards(page)

    lit = []
    drag(page, card_grip(page, "d"), on_arrow(page, 0, below=10),
         while_over=lambda: lit.append(page.locator(".fc-edge.insert").count()))
    assert lit == [1], "the arrow under the dragged card is not highlighted"
    assert page.locator(".fc-edge.insert").count() == 0, "the highlight stayed after the drop"
    assert page.locator(".fc-node").count() == 4 and page.locator(".fc-edge").count() == 3
    after = cards(page)
    assert (after["d"]["x"], after["d"]["y"]) == (350, 60), after
    assert [after[k]["x"] for k in "adbc"] == [60, 350, 640, 930], after
    assert not overlapping(after), overlapping(after)

    page.keyboard.press("Control+z")                          # one step undoes all of it
    until(lambda: page.locator(".fc-edge").count() == 2, "undo of the insert")
    assert cards(page)["d"]["x"] == before["d"]["x"] and cards(page)["d"]["y"] == before["d"]["y"]
    page.keyboard.press("Control+Shift+z")
    until(lambda: page.locator(".fc-edge").count() == 3, "redo of the insert")

    save(page)
    until(lambda: ("a", "d", "on_failure") in saved(flow)[1], "the flow is saved")
    # the first half keeps the arrow's condition; the second runs after d succeeded
    assert saved(flow)[1] == {("a", "d", "on_failure"), ("d", "b", "on_success"),
                              ("b", "c", "on_success")}, saved(flow)[1]
    print("✓ a card already on the canvas dropped on an arrow goes between its two steps")

    # a card wired in elsewhere leaves that wiring behind: it is placed only here
    flow = new_flow(project, "Drag insert connected",
                    {"a": (60, 60), "b": (350, 60), "x": (60, 300), "d": (350, 300)},
                    ["ab", "xd"])
    open_canvas(page, f"#/flows/{flow}", 4)
    drag(page, card_grip(page, "d"), on_arrow(page, 0))
    assert page.locator(".fc-node").count() == 4 and page.locator(".fc-edge").count() == 2
    save(page)
    until(lambda: ("a", "d", "on_success") in saved(flow)[1], "the flow is saved")
    assert saved(flow)[1] == {("a", "d", "on_success"), ("d", "b", "on_success")}, saved(flow)[1]
    print("✓ a wired-in card dropped on an arrow leaves its old arrows behind")


def flow_drag(page, project: str) -> None:
    places = {"a": (60, 60), "b": (350, 60), "c": (640, 60), "d": (350, 260)}
    flow = new_flow(project, "Drag move", places, ["ab", "bc"])
    open_canvas(page, f"#/flows/{flow}", 4)

    grip = card_grip(page, "d")
    drag(page, grip, (grip[0] + 120, grip[1] + 40))
    moved = cards(page)["d"]                                   # the canvas may be zoomed out
    assert moved["x"] >= 450 and moved["y"] >= 290, moved
    print("✓ a card moves where it is dragged")

    drag(page, centre(page.locator('.fc-node[data-key="d"] [data-port="top"]')),
         centre(page.locator('.fc-node[data-key="c"] [data-port="bottom"]')))
    assert page.locator(".fc-edge").count() == 3, "no arrow drawn from the dot"
    drag(page, centre(page.locator('.fc-node[data-key="c"] [data-port="top"]')),
         centre(page.locator('.fc-node[data-key="a"] [data-port="top"]')))
    assert page.locator(".fc-edge").count() == 3, "an arrow closing a cycle was accepted"
    print("✓ dots draw arrows; a cycle is refused")

    drag(page, on_arrow(page, 0, 0.8), card_grip(page, "d"))  # the head of a → b, onto d
    save(page)
    until(lambda: ("a", "d", "on_success") in saved(flow)[1], "the moved arrow is saved")
    assert saved(flow)[1] == {("a", "d", "on_success"), ("b", "c", "on_success"),
                              ("d", "c", "on_success")}, saved(flow)[1]
    print("✓ the head of an arrow moves to another step")

    line = new_flow(project, "Drag order", {"a": (60, 60), "b": (350, 60), "c": (640, 60)},
                    ["ab", "bc"])
    open_canvas(page, f"#/flows/{line}", 3)
    drag(page, card_grip(page, "c"), card_grip(page, "a"))
    boxes = cards(page)
    assert [boxes[k]["x"] for k in "cab"] == [60, 350, 640], boxes
    save(page)
    until(lambda: ("c", "a", "on_success") in saved(line)[1], "the new order is saved")
    assert saved(line)[1] == {("c", "a", "on_success"), ("a", "b", "on_success")}
    print("✓ a card dropped on another changes the order, the drawing keeps its shape")


# --------------------------------------------------------------------------- #
#  Planned
# --------------------------------------------------------------------------- #
def plans(page, project: str) -> None:
    one, two, extra = (new_flow(project, f"Drag {name}", {"s": (60, 60)})
                       for name in ("one", "two", "extra"))
    item = f'[data-flow="{extra}"]'

    def plan(name: str, second: dict) -> str:
        return new_plan(project, name, [
            {"flow_id": one, "kind": "flow_run", "position": {"x": 60, "y": 60}},
            {"flow_id": two, "position": {"x": 350, "y": 60}, **second}])

    # "two after one succeeded" becomes "extra after one succeeded, two after extra"
    chain = plan("Drag plan", {"kind": "flow_run", "source_outcome": "succeeded"})
    kept = plan_steps(chain)[1]["trigger_id"]
    open_canvas(page, f"#/planned/chains/{chain}", 2)
    drag(page, palette(page, item), on_arrow(page, 0))
    assert page.locator(".fc-node").count() == 3 and page.locator(".fc-edge").count() == 2
    assert not overlapping(cards(page)), cards(page)
    page.keyboard.press("Control+z")
    until(lambda: page.locator(".fc-node").count() == 2, "undo of the insert")
    assert page.locator(".fc-edge").count() == 1
    page.keyboard.press("Control+Shift+z")
    until(lambda: page.locator(".fc-node").count() == 3, "redo of the insert")
    drag(page, palette(page, item), on_arrow(page, 0))        # already there: refused
    assert page.locator(".fc-node").count() == 3, "a flow went into its plan twice"
    save(page)
    steps = until(lambda: len(plan_steps(chain)) == 3 and plan_steps(chain), "the plan is saved")
    assert [s["flow_id"] for s in steps] == [one, extra, two]
    assert [(s["trigger"]["source_flow_id"], s["trigger"]["source_outcome"])
            for s in steps[1:]] == [(one, "succeeded"), (extra, "succeeded")], steps
    assert steps[2]["trigger_id"] == kept, "the flow after the new one lost its trigger"
    assert [s["position"]["x"] for s in steps] == [60, 350, 640], steps
    print("✓ a flow dropped on a plan's arrow goes between the two, triggers rewired")

    # a schedule stays with its flow
    cron = plan("Drag cron plan", {"kind": "cron", "schedule": "0 5 * * *"})
    kept = plan_steps(cron)[1]["trigger_id"]
    open_canvas(page, f"#/planned/chains/{cron}", 2)
    drag(page, palette(page, item), on_arrow(page, 0))
    save(page)
    steps = until(lambda: len(plan_steps(cron)) == 3 and plan_steps(cron), "the plan is saved")
    assert steps[1]["trigger"]["source_flow_id"] == one, steps
    assert (steps[2]["trigger_id"], steps[2]["trigger"]["kind"],
            steps[2]["trigger"]["schedule"]) == (kept, "cron", "0 5 * * *"), steps[2]
    print("✓ a scheduled step keeps its cron when a flow goes in before it")

    open_canvas(page, f"#/planned/chains/{chain}", 3)
    keys = sorted(cards(page), key=lambda key: cards(page)[key]["x"])
    drag(page, card_grip(page, keys[2]), card_grip(page, keys[1]))
    save(page)
    until(lambda: [s["flow_id"] for s in plan_steps(chain)] == [one, two, extra],
          "the steps changed places")
    print("✓ a flow dropped on another of its plan changes the order")

    # a loose block already on the canvas, dragged onto an arrow, goes between the two —
    # the palette insert, without creating a block. Fresh flows: the ones above already
    # watch each other both ways in other plans, and a trigger cycle across plans is
    # refused at save.
    ex_one, ex_two, ex_extra = (new_flow(project, f"Drag existing {name}", {"s": (60, 60)})
                                for name in ("one", "two", "extra"))
    chain = new_plan(project, "Drag existing plan", [
        {"flow_id": ex_one, "kind": "flow_run", "position": {"x": 60, "y": 60}},
        {"flow_id": ex_two, "kind": "flow_run", "source_outcome": "succeeded",
         "position": {"x": 350, "y": 60}}])
    open_canvas(page, f"#/planned/chains/{chain}", 2)
    known = set(cards(page))
    drag(page, palette(page, f'[data-flow="{ex_extra}"]'), empty_spot(page))
    until(lambda: page.locator(".fc-node").count() == 3, "the loose block is on the canvas")
    loose = (set(cards(page)) - known).pop()
    assert page.locator(".fc-edge").count() == 1

    lit = []
    drag(page, card_grip(page, loose), on_arrow(page, 0, below=10),
         while_over=lambda: lit.append(page.locator(".fc-edge.insert").count()))
    assert lit == [1], "the arrow under the dragged block is not highlighted"
    assert page.locator(".fc-edge.insert").count() == 0, "the highlight stayed after the drop"
    assert page.locator(".fc-node").count() == 3 and page.locator(".fc-edge").count() == 2
    assert not overlapping(cards(page)), cards(page)
    save(page)
    steps = until(lambda: len(plan_steps(chain)) == 3 and plan_steps(chain), "the plan is saved")
    assert [s["flow_id"] for s in steps] == [ex_one, ex_extra, ex_two], steps
    assert [(s["trigger"]["source_flow_id"], s["trigger"]["source_outcome"])
            for s in steps[1:]] == [(ex_one, "succeeded"), (ex_extra, "succeeded")], steps
    assert [s["position"]["x"] for s in steps] == [60, 350, 640], steps
    print("✓ a flow already on the canvas dropped on a plan's arrow goes between the two")

    # a block that already is a step of the plan moves within the line the same way:
    # [one, two, extra] with extra dragged onto the one→two arrow is [one, extra, two]
    mv_one, mv_two, mv_extra = (new_flow(project, f"Drag moved {name}", {"s": (60, 60)})
                                for name in ("one", "two", "extra"))
    chain = new_plan(project, "Drag move in plan", [
        {"flow_id": mv_one, "kind": "flow_run", "position": {"x": 60, "y": 60}},
        {"flow_id": mv_two, "kind": "flow_run", "source_outcome": "succeeded",
         "position": {"x": 350, "y": 60}},
        {"flow_id": mv_extra, "kind": "flow_run", "source_outcome": "succeeded",
         "position": {"x": 640, "y": 60}}])
    open_canvas(page, f"#/planned/chains/{chain}", 3)
    keys = sorted(cards(page), key=lambda key: cards(page)[key]["x"])
    drag(page, card_grip(page, keys[2]), on_arrow(page, 0))
    assert page.locator(".fc-node").count() == 3 and page.locator(".fc-edge").count() == 2
    save(page)
    steps = until(lambda: [s["flow_id"] for s in plan_steps(chain)]
                  == [mv_one, mv_extra, mv_two] and plan_steps(chain),
                  "the steps changed places")
    assert [(s["trigger"]["source_flow_id"], s["trigger"]["source_outcome"])
            for s in steps[1:]] == [(mv_one, "succeeded"), (mv_extra, "succeeded")], steps
    print("✓ a flow of the plan dragged onto one of its arrows moves between the two")


# --------------------------------------------------------------------------- #
#  A run's diagram
# --------------------------------------------------------------------------- #
def run_diagram(page, project: str) -> None:
    flow = new_flow(project, "Drag run", {k: (60 + 290 * i, 60) for i, k in enumerate("abcde")},
                    ["ab", "bc", "cd", "de"])
    run = api("POST", f"/api/flows/{flow}/runs", {})
    run_id = run.get("id") or run["flow_run_id"]
    until(lambda: api("GET", f"/api/flow-runs/{run_id}")["flow_run"]["status"]
          in ("succeeded", "failed", "cancelled"), "the run ends", 60)
    page.goto(f"{BASE}/#/runs/{run_id}")
    page.wait_for_selector(".fd-node")
    page.wait_for_timeout(800)
    for _ in range(4):
        page.click('.fd-zoom [data-zoom="in"]')
    scrolled = "() => document.querySelector('.fd-stage').scrollLeft"
    before = page.evaluate(scrolled)
    x, y = centre(page.locator(".fd-stage"))
    drag(page, (x, y), (x - 200 if before < 100 else x + 200, y))
    assert abs(page.evaluate(scrolled) - before) > 80, "dragging does not pan the diagram"
    print("✓ a zoomed run diagram pans when dragged")


def cleanup(project: str) -> None:
    for chain_id in made_chains:
        api("DELETE", f"/api/flow-chains/{chain_id}")
    for flow_id in made_flows:
        api("DELETE", f"/api/flows/{flow_id}")
    for command_id in made_commands:
        api("DELETE", f"/api/commands/{command_id}")
    api("DELETE", f"/api/projects/{project}")


def main() -> int:
    started = time.time()
    project = api("POST", "/api/projects",
                  {"name": "Drag Smoke", "root_path": str(ROOT)})["id"]
    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 1600, "height": 900})
            context.add_init_script(
                f"localStorage.setItem('orch_project_ctx', {json.dumps(project)});"
                + (f"localStorage.setItem('orch_token', {json.dumps(TOKEN)});" if TOKEN else ""))
            page = context.new_page()
            page.on("console", lambda msg: errors.append(f"console: {msg.text}")
                    if msg.type == "error" else None)
            page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
            try:
                flow_insert(page, project)
                flow_insert_existing(page, project)
                flow_drag(page, project)
                plans(page, project)
                run_diagram(page, project)
            except BaseException:
                shot = Path(tempfile.gettempdir()) / "drag_smoke_failure.png"
                page.screenshot(path=str(shot))
                print(f"screen at the failure: {shot}; JS errors: {errors}")
                raise
            browser.close()
    finally:
        cleanup(project)
    assert not errors, errors
    print(f"\n✅ dragging OK ({time.time() - started:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
