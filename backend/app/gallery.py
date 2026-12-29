"""The ready-made flows of the app, in the same format as a shared file.

`<<name>>` is a question asked before the flow is added; `role` stands for an agent the
user picks. See services/gallery.py for the format.
"""
from __future__ import annotations

from itertools import pairwise

FORMAT, VERSION = "syqenza.flow", 1

CODER = {"key": "coder", "name": "Coder", "about": "Changes the code"}
REVIEWER = {"key": "reviewer", "name": "Reviewer", "about": "Reads and judges, changes nothing"}
TESTS = {"key": "tests", "label": "Command that runs the tests", "value": "npm test"}

NEXT = "on_success"


def _flow(ident: str, name: str, description: str, roles: list[dict], nodes: list[dict],
          questions: list[dict] = (), needs: str = "") -> dict:
    """A straight line of steps, each after the one before."""
    keys = [node["key"] for node in nodes]
    placed = [{**node, "position": {"x": 80 + 280 * (n % 4), "y": 80 + 140 * (n // 4)}}
              for n, node in enumerate(nodes)]
    return {"format": FORMAT, "version": VERSION, "id": ident, "name": name,
            "description": description, "needs": needs, "roles": list(roles),
            "questions": list(questions), "nodes": placed,
            "edges": [{"from": a, "to": b, "condition": NEXT}
                      for a, b in pairwise(keys)]}


FLOWS = [
    _flow("fix-bug", "Fix a bug",
          "Finds the cause, fixes it until the tests pass, and has another agent check the fix.",
          [CODER, REVIEWER], [
              {"key": "cause", "kind": "agent", "role": "coder", "label": "Find the cause",
               "prompt": "Find the cause of this problem:\n\n{{ inputs.task }}\n\nReproduce it if "
                         "you can. Do not fix it yet. Say what is wrong, where, and how to fix it."},
              {"key": "fix", "kind": "agent", "role": "coder", "label": "Fix it",
               "prompt": "Fix this problem:\n\n{{ inputs.task }}\n\nWhat was found:\n\n"
                         "{{ nodes.cause.text }}\n\nMake the smallest change that fixes the cause, "
                         "and add a test that fails without it.",
               "until": "<<tests>>", "until_tries": 5},
              {"key": "review", "kind": "agent", "role": "reviewer", "label": "Check the fix",
               "prompt": "Review the uncommitted changes in this folder. They should fix:\n\n"
                         "{{ inputs.task }}\n\nChange nothing. List real problems only, the most "
                         "important first, or say that it is fine."}],
          [TESTS]),
    _flow("feature-to-pr", "From a task to a pull request",
          "Plans the work, waits for your yes, builds it until the tests pass and opens a pull request.",
          [CODER, REVIEWER], [
              {"key": "plan", "kind": "agent", "role": "reviewer", "label": "Make a plan",
               "prompt": "Plan this work, change nothing yet:\n\n{{ inputs.task }}\n\nRead the code "
                         "first. Give at most 10 steps with the files they touch, and what could go wrong."},
              {"key": "approve", "kind": "approval", "label": "Approve the plan",
               "message": "Read the plan. Approve it to start the work."},
              {"key": "build", "kind": "agent", "role": "coder", "label": "Build it",
               "prompt": "Do this work:\n\n{{ inputs.task }}\n\nFollow this plan:\n\n"
                         "{{ nodes.plan.text }}\n\nCover the new behaviour with tests.",
               "until": "<<tests>>", "until_tries": 5},
              {"key": "send", "kind": "pull_request", "label": "Open a pull request", "message": ""}],
          [TESTS], needs="a git repository with a remote; gh for opening the request by itself"),
    _flow("best-of-two", "Two agents, the better one wins",
          "Two agents do the same task on separate copies. Those that fail the tests drop out, "
          "you choose from the rest.",
          [{**CODER, "name": "First agent"},
           {"key": "second", "name": "Second agent", "about": "Best on another engine or model"}], [
              {"key": "build", "kind": "agent", "role": "coder", "rival_roles": ["second"],
               "label": "Do the task",
               "prompt": "{{ inputs.task }}\n\nKeep the change small and in the style of the code "
                         "around it. Briefly say what you did and why.",
               "until": "<<tests>>", "until_tries": 3}],
          [TESTS], needs="a git repository"),
    _flow("more-tests", "Write the missing tests",
          "Finds what is not covered and writes tests for it until all of them pass.",
          [CODER], [
              {"key": "find", "kind": "agent", "role": "coder", "label": "Find the gaps",
               "prompt": "Find the most important behaviour in this project that no test covers."
                         "\n\nFocus on: {{ inputs.task }}\n\nChange nothing. List at most 5 cases, "
                         "each with the file and what could break unnoticed."},
              {"key": "write", "kind": "agent", "role": "coder", "label": "Write the tests",
               "prompt": "Write tests for these cases:\n\n{{ nodes.find.text }}\n\nChange only test "
                         "files. If a test shows a real bug, leave the code as it is, mark the test "
                         "as expected to fail and say so in your answer.",
               "until": "<<tests>>", "until_tries": 5}],
          [TESTS]),
    _flow("review-branch", "Review a branch",
          "Takes the changes of the current branch and gives a short review. Changes nothing.",
          [REVIEWER], [
              {"key": "diff", "kind": "script", "label": "Collect the changes",
               "command": "git log --oneline <<base>>..HEAD && git diff --stat <<base>>...HEAD"},
              {"key": "review", "kind": "agent", "role": "reviewer", "label": "Review",
               "prompt": "Review the changes of this branch against <<base>>. Read them with "
                         "`git diff <<base>>...HEAD`. Overview:\n\n{{ nodes.diff.text }}\n\nChange "
                         "nothing. Give: what the change does in 2 sentences, problems that must be "
                         "fixed (file and line), and questions to the author."}],
          [{"key": "base", "label": "Compare with the branch", "value": "main"}],
          needs="a git repository"),
    _flow("update-deps", "Update the dependencies",
          "Updates packages in small steps until the tests pass, then asks before anything goes on.",
          [CODER], [
              {"key": "update", "kind": "agent", "role": "coder", "label": "Update packages",
               "prompt": "Update the dependencies of this project to their newest compatible "
                         "versions. Go package by package, skip a major version that needs large "
                         "changes, and keep the lock file in step. Answer with a table: package, "
                         "old version, new version, note.",
               "until": "<<tests>>", "until_tries": 5},
              {"key": "approve", "kind": "approval", "label": "Look at the updates",
               "message": "Read what was updated and approve it."}],
          [TESTS], needs="an agent that may use the internet"),
    _flow("day-summary", "What happened in the project",
          "Sums up the latest commits in plain words. Good to start every morning by itself.",
          [REVIEWER], [
              {"key": "log", "kind": "script", "label": "Read the history",
               "command": "git log --since='<<since>>' --stat --no-merges | head -c 60000"},
              {"key": "summary", "kind": "agent", "role": "reviewer", "label": "Write the summary",
               "prompt": "Sum up these commits for the team in at most 8 plain sentences: what "
                         "changed for the users, what is under way, what looks risky. If there "
                         "are none, say so.\n\n{{ nodes.log.text }}"}],
          [{"key": "since", "label": "Since when", "value": "1 day ago"}], needs="a git repository"),
    _flow("write-docs", "Bring the documentation up to date",
          "Compares the documentation with the code and corrects what no longer holds.",
          [CODER, REVIEWER], [
              {"key": "compare", "kind": "agent", "role": "reviewer", "label": "Find what is wrong",
               "prompt": "Compare the README and other documentation of this project with the code."
                         "\n\nFocus on: {{ inputs.task }}\n\nChange nothing. List what is wrong, "
                         "missing or no longer true, with the file."},
              {"key": "write", "kind": "agent", "role": "coder", "label": "Correct it",
               "prompt": "Correct the documentation. What was found:\n\n{{ nodes.compare.text }}\n\n"
                         "Change documentation files only. Check every command you write by reading "
                         "the code. Short sentences, no marketing."}]),
]
