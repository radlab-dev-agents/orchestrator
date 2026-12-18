#!/usr/bin/env python3
"""Creates the playground: a small git repo + three agents (demo engine) + a ready flow.

Right after starting the app you have something to click — no API keys needed.
When you want to hook up a real CLI, just change the engine of the agent in the UI.

    python scripts/seed_demo.py [--base http://127.0.0.1:8080] [--force]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT / "demo-repo"


def api(base: str, method: str, path: str, body=None, token: str = ""):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-App-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            payload = res.read().decode()
            return json.loads(payload) if payload else None
    except urllib.error.HTTPError as exc:
        raise SystemExit(
            f"HTTP {exc.code} {method} {path}: {exc.read().decode()[:400]}") from None


def ensure_repo() -> Path:
    if (REPO / ".git").exists():
        return REPO
    REPO.mkdir(parents=True, exist_ok=True)
    (REPO / "README.md").write_text(
        "# Demo repository\n\nA small project to play with the agent orchestrator.\n",
        encoding="utf-8")
    (REPO / "app.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    \"\"\"Adds two numbers.\"\"\"\n"
        "    return a + b\n",
        encoding="utf-8")
    (REPO / "tests").mkdir(exist_ok=True)
    (REPO / "tests" / "test_app.py").write_text(
        "from app import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n",
        encoding="utf-8")
    for cmd in (["init", "-q"], ["add", "-A"],
                ["-c", "user.name=seed", "-c", "user.email=seed@local",
                 "commit", "-qm", "initial state"]):
        subprocess.run(["git", *cmd], cwd=REPO, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"-> demo repo: {REPO}")
    return REPO


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--token", default="")
    parser.add_argument("--force", action="store_true",
                        help="create duplicates even if the data already exists")
    args = parser.parse_args()

    repo = ensure_repo()
    projects = api(args.base, "GET", "/api/projects", token=args.token)
    project = next((p for p in projects if p["root_path"] == str(repo)), None)
    if project is None:
        project = api(args.base, "POST", "/api/projects", {
            "name": "Demo repo", "root_path": str(repo),
            "description": "Playground for testing agents without tokens.",
        }, token=args.token)
        print(f"-> project: {project['name']}")

    existing = api(args.base, "GET", "/api/agents", token=args.token)
    if existing and not args.force:
        print("! agents already exist — skipping (use --force to add duplicates)")

    def create_agent(name, emoji, desc, preset, system_prompt):
        return api(args.base, "POST", "/api/agents", {
            "name": name, "emoji": emoji, "description": desc, "engine": "demo",
            "permission_preset": preset, "project_id": project["id"],
            "isolate_worktree": True, "system_prompt": system_prompt,
        }, token=args.token)

    if not existing or args.force:
        planner = create_agent(
            "Architect", "🧠", "Plans the work, splits the task into steps.", "readonly",
            "You are an architect. You plan briefly, in bullet points. You never change files.")
        coder = create_agent(
            "Implementer", "🛠️", "Writes code and runs the tests.", "safe-edit",
            "You are an engineer. You make changes in the repository and verify them.")
        reviewer = create_agent(
            "Reviewer", "🔍", "Reads the changes and judges their quality.", "readonly",
            "You are a reviewer. You judge changes briefly and to the point.")
        print(f"-> agents: {planner['name']}, {coder['name']}, {reviewer['name']}")

        tests_command = api(args.base, "POST", "/api/commands", {
            "name": "Run tests",
            "description": "Playground: the test suite of the demo repo (never fails the node).",
            "command": "python -m pytest -q || true",
            "timeout_s": 300,
        }, token=args.token)
        print(f"-> command: {tests_command['name']} (predefined, local machine)")

        flow = api(args.base, "POST", "/api/flows", {
            "name": "Plan → approval → implementation → tests → review",
            "description": "A classic chain: plan first, then the code after approval, "
                           "and a review at the end.",
            "project_id": project["id"],
            "nodes": [
                {"key": "plan", "kind": "agent", "label": "Plan", "agent_id": planner["id"],
                 "prompt": "Plan the work for this task:\n\n{{ inputs.task }}\n\n"
                           "Return the plan in the `plan` field.",
                 "output_schema": {"type": "object", "required": ["plan"],
                                   "properties": {"plan": {"type": "string"}}},
                 "position": {"x": 80, "y": 40}},
                {"key": "gate", "kind": "approval", "label": "Plan approval",
                 "message": "Approve the plan before the agent starts changing code.",
                 "position": {"x": 80, "y": 190}},
                {"key": "code", "kind": "agent", "label": "Implementation",
                 "agent_id": coder["id"],
                 "prompt": "Implement this plan in the repository:\n\n"
                           "{{ nodes.plan.output.plan }}\n\n"
                           "Briefly describe what you changed.",
                 "position": {"x": 80, "y": 340}},
                {"key": "test", "kind": "script", "label": "Tests",
                 "command_id": tests_command["id"],
                 "command": tests_command["command"],
                 "position": {"x": 350, "y": 340}},
                {"key": "review", "kind": "agent", "label": "Review",
                 "agent_id": reviewer["id"],
                 "prompt": "Review the changes in the repository. "
                           "Return the verdict in the `verdict` field (ok/changes).",
                 "output_schema": {"type": "object", "required": ["verdict"],
                                   "properties": {"verdict": {"type": "string"},
                                                  "comment": {"type": "string"}}},
                 "position": {"x": 620, "y": 340}},
            ],
            "edges": [
                {"from": "plan", "to": "gate", "condition": "always"},
                {"from": "gate", "to": "code", "condition": "always"},
                {"from": "code", "to": "test", "condition": "always"},
                {"from": "test", "to": "review", "condition": "always"},
            ],
        }, token=args.token)
        print(f"-> flow: {flow['name']}")

    print(f"\nDone. Open {args.base} → Agents and start a chat.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
