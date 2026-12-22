#!/usr/bin/env python3
"""Scratch repro of the flow-edge semantics. Talks to a running server.

    python scripts/repro_flow_edges.py [base_url]

Scenarios:
  1. a failed head node followed by `always` edges (the canvas default)
  2. head -> gate(approval, on_success) -> c(always), head -> c2(on_failure)
     — reject the gate, the run must settle without c running
  3. the same graph, approve the gate — c must run, c2 must be skipped
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8099").rstrip("/")
TOKEN = os.environ.get("APP_TOKEN", "").strip()


def call2(*args):
    import subprocess
    return subprocess.run(args, capture_output=True, text=True, check=False)


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if TOKEN:
        req.add_header("x-app-token", TOKEN)
    with urllib.request.urlopen(req, timeout=60) as res:
        payload = res.read()
        return json.loads(payload) if payload else None


def wait_until(predicate, seconds, what=""):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = predicate()
        if value is not None:
            return value
        time.sleep(0.5)
    raise SystemExit(f"timed out waiting for {what}")


def statuses(run_id):
    data = call("GET", f"/api/flow-runs/{run_id}")
    out = {n["node_key"]: n["status"] for n in data["node_runs"]}
    out["__run__"] = data["flow_run"]["status"]
    return out


def finish(run_id, seconds=120):
    return wait_until(lambda: statuses(run_id) if statuses(run_id)["__run__"]
                      not in ("pending", "running") else None,
                      seconds, f"run {run_id} to finish")


def agent_node(key, agent_id):
    return {"key": key, "kind": "agent", "label": key, "agent_id": agent_id,
            "prompt": "{{ inputs.task }}", "join": "all"}


def gate_node(key):
    return {"key": key, "kind": "approval", "label": key, "message": "approve?"}


_PROJECT_ID = None


def run_flow(graph, name, project_id=None):
    global _PROJECT_ID
    if project_id is None:                      # flows live inside a project now
        if _PROJECT_ID is None:
            _PROJECT_ID = call("POST", "/api/projects", {
                "name": "repro", "root_path": os.getcwd()})["id"]
        project_id = _PROJECT_ID
    flow = call("POST", "/api/flows", {"name": f"repro-{name}-{time.time():.0f}",
                                       "project_id": project_id,
                                       "nodes": graph["nodes"], "edges": graph["edges"]})
    stored = call("GET", f"/api/flows/{flow['id']}")["graph"]
    print(f"   [{name}] saved nodes:", [n["key"] for n in stored["nodes"]],
          "edges:", [(e["from"], e["to"], e["condition"]) for e in stored["edges"]])
    run = call("POST", f"/api/flows/{flow['id']}/runs",
               {"inputs": {"task": "t"}, "isolate": False})
    return run["id"]


def main():
    # a project = a tiny git repo, so the flow can work in a worktree
    repo = os.path.join("/tmp", "orch-repro-repo")
    if not os.path.isdir(os.path.join(repo, ".git")):
        os.makedirs(repo, exist_ok=True)
        call2("git", "-C", repo, "init", "-q")
        with open(os.path.join(repo, "README.md"), "w") as f:
            f.write("hi\n")
        call2("git", "-C", repo, "add", "-A")
        call2("git", "-C", repo, "-c", "user.email=t@t", "-c", "user.name=t",
              "commit", "-qm", "init")
    project = call("POST", "/api/projects", {"name": f"repro {time.time():.0f}",
                                             "root_path": repo})
    print("project", project["id"][:8], project.get("root_path"))

    # an agent whose machine is offline -> its turn fails immediately
    ghost = call("POST", "/api/runners", {"name": f"ghost {time.time():.0f}"})["id"]
    offline = call("POST", "/api/agents", {"name": f"repro-offline {time.time():.0f}",
                                           "engine": "demo", "runner_id": ghost,
                                           "permission_preset": "readonly", "isolate_worktree": False})
    head = call("POST", "/api/agents", {"name": f"repro-head {time.time():.0f}",
                                        "engine": "demo", "permission_preset": "readonly",
                                        "isolate_worktree": False,
                                        "project_id": project["id"], "working_dir": repo})
    demo = call("POST", "/api/agents", {"name": f"repro-demo {time.time():.0f}",
                                        "engine": "demo", "permission_preset": "readonly",
                                        "isolate_worktree": False,
                                        "project_id": project["id"],
                                        "working_dir": repo})

    # --- 1. failed head + `always` chain (the canvas default) ---
    g1 = {"nodes": [agent_node("a", offline["id"]), agent_node("b", offline["id"])],
          "edges": [{"from": "a", "to": "b", "condition": "always"}]}
    st = finish(run_flow(g1, "always-chain", project["id"]))
    print("1) failed head + always chain:", st,
          "->", "OK" if st["b"] == "skipped" else "BUG: b ran")

    # --- 2/3. head -on_success-> gate -always-> c ; head -on_failure-> c2 ---
    g2 = {"nodes": [agent_node("a", head["id"]), gate_node("gate"),
                    agent_node("c", demo["id"]), agent_node("c2", demo["id"])],
          "edges": [{"from": "a", "to": "gate", "condition": "on_success"},
                    {"from": "gate", "to": "c", "condition": "always"},
                    {"from": "a", "to": "c2", "condition": "on_failure"}]}

    r2 = run_flow(g2, "reject", project["id"])
    wait_until(lambda: statuses(r2).get("gate") == "waiting" or None, 30, "gate waiting")
    gate = next(n for n in call("GET", f"/api/flow-runs/{r2}")["node_runs"]
                if n["node_key"] == "gate")
    print("2) gate waiting; rejecting it")
    call("POST", f"/api/node-runs/{gate['id']}/approve", {"decision": "rejected", "note": "no"})
    st = finish(r2)
    print("   after reject:", st, "->", "OK" if st["c"] == "skipped" else "BUG: c ran")

    r3 = run_flow(g2, "approve", project["id"])
    wait_until(lambda: statuses(r3).get("gate") == "waiting" or None, 30, "gate waiting")
    gate3 = next(n for n in call("GET", f"/api/flow-runs/{r3}")["node_runs"]
                 if n["node_key"] == "gate")
    call("POST", f"/api/node-runs/{gate3['id']}/approve", {"decision": "approved"})
    st = finish(r3)
    print("3) after approve:", st, "->", "OK" if st["c"] == "succeeded" else "?? c did not succeed")


if __name__ == "__main__":
    main()
