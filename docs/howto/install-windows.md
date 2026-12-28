# Machine setup — Windows

Prepare a Windows host to run the orchestrator worker and agent CLIs.
Because `run-worker.sh` is a Bash script, **WSL2 (Ubuntu)** is the
recommended path; native PowerShell steps are included below if you need
to run directly on Windows.

## Option A — WSL2 with Ubuntu (recommended)

WSL2 gives you a full Linux environment where `./run-worker.sh`, POSIX
paths, and all shell-based engine installers work identically to a Linux
host:

```powershell
# Run in an elevated PowerShell window, then reboot when prompted
wsl --install -d Ubuntu
```

Once Ubuntu launches, follow the [Linux (Ubuntu) setup guide](install-ubuntu.md)
inside the WSL terminal.

Keep repositories inside the Linux filesystem (e.g. `~/repos/...`)
rather than `/mnt/c/...` for noticeably faster Git worktree operations.

## Option B — Native Windows (PowerShell)

### 1. Base requirements

| Component | Why it is needed |
|---|---|
| Python 3.11+ | Runs `worker/worker.py` inside `.worker-venv`. |
| Git for Windows | Isolated worktrees, merges, and optional Git Bash. |
| Node.js 22+ LTS | Shared runtime for npm-based CLIs (Copilot CLI and Qwen Code require Node 22+; Claude Code requires 18+). |

### 2. System packages (WinGet)

```powershell
winget install --id Python.Python.3.12 -e
winget install --id Git.Git -e
winget install --id OpenJS.NodeJS.LTS -e
```

Close and reopen PowerShell so the updated `PATH` takes effect, then
confirm:

```powershell
py -3.12 --version
git --version
node --version
```

### 3. Worker dependencies

If you run inside **Git Bash**, `./run-worker.sh` works directly. From
native **PowerShell**, create `.worker-venv` and invoke `worker/worker.py`
directly:

```powershell
cd C:\path\to\orchestrator
py -3.12 -m venv .worker-venv
.\.worker-venv\Scripts\python.exe -m pip install -q --upgrade pip
.\.worker-venv\Scripts\python.exe -m pip install -q -r worker\requirements.txt
.\.worker-venv\Scripts\python.exe worker\worker.py --help
```

Connect using the values shown in **Machines → + New machine**:

```powershell
.\.worker-venv\Scripts\python.exe worker\worker.py `
  --url http://<server>:8080 `
  --id <id> `
  --secret <secret> `
  --path-map /server-path=C:\local-path
```

### 4. Install engine CLIs

Install only the engines you plan to run on this host. Each link points
to its local-setup recipe for config files and EnvSets.

- **[Claude Code](claude.md)**
  ```powershell
  winget install Anthropic.ClaudeCode
  # Alternative: npm install -g @anthropic-ai/claude-code@latest
  ```
- **[Codex](codex.md)**
  ```powershell
  irm https://chatgpt.com/codex/install.ps1 | iex
  # Alternative: npm install -g @openai/codex
  ```
- **[Copilot CLI](copilot.md)**
  ```powershell
  winget install GitHub.Copilot
  # Alternative (Node 22+): npm install -g @github/copilot
  ```
- **[Qwen Code](qwen.md)**
  ```powershell
  # Alternative (Node 22+): npm install -g @qwen-code/qwen-code@latest
  # Standalone PowerShell installer is listed in the Qwen Code repo README.
  ```
- **[OpenCode](opencode.md)**
  ```powershell
  npm install -g @opencode/cli
  ```
- **[Gemini CLI](gemini.md)** *(hybrid / cloud auth)*
  ```powershell
  npm install -g @google/gemini-cli
  ```

### 5. Optional: local model runtime / gateway

For local-only turns, install Ollama or a local OpenAI-compatible server
on Windows or on the LAN, and optionally configure the
[LLM Router gateway](gateway.md).

### 6. `PATH` and background tasks (Task Scheduler)

Task Scheduler jobs do not inherit edits made only in a PowerShell
profile. Install CLIs to machine/user `PATH` (WinGet and the official
Node installer do this automatically), restart the task after any
install, and pass full paths for `python.exe` and `worker.py`.

### 7. Verify

```powershell
py -3.12 --version
git --version
node --version
foreach ($bin in 'claude','codex','copilot','qwen','opencode','gemini') {
  $cmd = Get-Command $bin -ErrorAction SilentlyContinue
  if ($cmd) { Write-Host "OK $bin -> $($cmd.Source)" } else { Write-Host "SKIP $bin" }
}
.\.worker-venv\Scripts\python.exe worker\worker.py --help
```

Then confirm the machine shows as **online** in the **Machines** tab.

## Troubleshooting

| Symptom | Cause & fix |
|---|---|
| `running scripts is disabled on this system` | Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` (needed for PowerShell launchers / npm `.ps1` shims). |
| `./run-worker.sh` opens in an editor | Run it inside **WSL2** or **Git Bash**, or use the PowerShell commands in section 3. |
| `py -3.12` not recognized | Reinstall Python with `winget` or check *Add Python to PATH* during setup. |
| CLI installed but not found by worker | Reopen PowerShell / restart Task Scheduler after installing, or verify the binary's folder is in User/System `PATH`. |
| Slow Git worktrees in WSL2 | Move repositories from `/mnt/c/...` into the Linux home directory (e.g. `~/repos/...`). |
