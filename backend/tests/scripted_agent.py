"""A CLI for tests that does what its prompt says: every `DO: <shell>` line is run in the
working directory and reported as a shell call, `EDIT: <path>` as a call of an edit tool."""
import json
import re
import subprocess
import sys
from pathlib import Path


def emit(**event):
    print(json.dumps(event), flush=True)


prompt = sys.argv[1]
emit(type="session.init", session_id="s-1", model="scripted")
for kind, rest in re.findall(r"^(DO|EDIT): (.+)$", prompt, re.M):
    if kind == "DO":
        emit(type="tool.call", payload={"tool": "Bash", "input": {"command": rest}})
        subprocess.run(rest, shell=True, check=False)
    else:
        emit(type="tool.call", payload={"tool": "Edit", "input": {"file_path": rest}})
        Path(rest).write_text("edited\n", encoding="utf-8")
emit(type="message", text="done", role="assistant")
emit(type="turn.completed", cost_usd=0, tokens_in=1, tokens_out=1)
