# Machine setup — Linux (Ubuntu)

Prepare an Ubuntu (or Debian-based) host to run the orchestrator worker
and agent CLIs. This covers the host packages, the worker virtual
environment, the six engine CLIs, background-service `PATH` traps, and
a smoke checklist.

## 1. Base requirements

| Component | Why it is needed |
|---|---|
| Python 3.11+ & `python3-venv` | Runs `worker/worker.py` inside `.worker-venv` (created by `run-worker.sh`). |
| Git | Isolated worktrees and merge operations across runs. |
| `curl`, `ca-certificates`, `jq` | CLI installers and smoke checks. |
| Node.js 22+ LTS | Shared runtime for npm-based CLIs (Copilot CLI and Qwen Code require Node 22+; Claude Code requires 18+). |

## 2. System packages (Ubuntu / Debian)

```bash
sudo apt-get update
sudo apt-get install -y \
  python3 python3-venv python3-pip \
  git curl ca-certificates jq
```

Confirm Python is **3.11 or newer**:

```bash
python3 --version
```

If Ubuntu ships an older default Python (e.g. 3.10 on 22.04), install
Python 3.12 (or 3.11) alongside it and pass `PYTHON=python3.12` to
`./run-worker.sh`.

### Node.js 22 LTS (optional if you use only standalone installers)

Using `nvm` (recommended for user-owned global npm packages without `sudo`):

```bash
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
# restart your shell or source ~/.nvm/nvm.sh
nvm install 22
nvm alias default 22
node --version
```

Alternatively, install Node.js 22 system-wide via NodeSource if the
worker runs under a dedicated service user.

### Build headers (only if `pip` cannot fetch a binary wheel)

On standard `x86_64` / `arm64` hosts `pip` installs prebuilt wheels for
every package in `worker/requirements.txt`. If you are on a less common
architecture and `cryptography` fails to compile:

```bash
sudo apt-get install -y build-essential libffi-dev libssl-dev python3-dev
```

## 3. Worker dependencies

From the repository root, `run-worker.sh` creates `.worker-venv` and
installs `worker/requirements.txt` (`websockets>=12`, `sqlalchemy`,
`greenlet`, `aiosqlite`, `cryptography`, `asyncpg`) automatically:

```bash
./run-worker.sh --help
```

To connect the machine to the orchestrator, open **Machines → + New
machine** and paste the generated command. If repository paths differ
between the server and this host, append `--path-map /server-path=/local-path`.

## 4. Install engine CLIs

Install only the engines you plan to run on this host. Each link points
to its local-setup recipe for config files and EnvSets.

- **[Claude Code](claude.md)**
  ```bash
  curl -fsSL https://claude.ai/install.sh | bash
  # Alternative: npm install -g @anthropic-ai/claude-code@latest
  ```
- **[Codex](codex.md)**
  ```bash
  curl -fsSL https://chatgpt.com/codex/install.sh | sh
  # Alternative: npm install -g @openai/codex
  ```
- **[Copilot CLI](copilot.md)**
  ```bash
  curl -fsSL https://gh.io/copilot-install | bash
  # Alternative (Node 22+): npm install -g @github/copilot
  ```
- **[Qwen Code](qwen.md)**
  ```bash
  curl -fsSL https://qwen-code-assets.oss-cn-hangzhou.aliyuncs.com/installation/install-qwen-standalone.sh | bash
  # Alternative (Node 22+): npm install -g @qwen-code/qwen-code@latest
  ```
- **[OpenCode](opencode.md)**
  ```bash
  curl -fsSL https://opencode.ai/v2/install | bash
  # Alternative: npm install -g @opencode/cli
  ```
- **[Gemini CLI](gemini.md)** *(hybrid / cloud auth)*
  ```bash
  npm install -g @google/gemini-cli
  ```

## 5. Optional: local model runtime / gateway

For local-only turns, install Ollama or a local OpenAI-compatible server
on this machine or on the LAN, and optionally set up the
[LLM Router gateway](gateway.md).

## 6. `PATH` and background services (`systemd`)

Interactive login shells load `~/.profile` / `~/.bashrc`, whereas
`systemd` units start with a minimal `PATH`. If the worker reports an
installed CLI as missing, add its bin directory explicitly in the unit:

```ini
[Service]
Environment="PATH=/home/you/.local/bin:/home/you/.nvm/versions/node/v22.0.0/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=/path/to/orchestrator/run-worker.sh --url http://server:8080 --id <id> --secret <secret>
```

## 7. Verify

```bash
python3 --version
git --version
node --version
for bin in claude codex copilot qwen opencode gemini; do
  command -v "$bin" >/dev/null && echo "OK $bin: $($bin --version 2>/dev/null | head -1)" || echo "SKIP $bin"
done
./run-worker.sh --help
```

Then confirm the machine shows as **online** in the **Machines** tab
and reports the expected engines.

## Troubleshooting

| Symptom | Cause & fix |
|---|---|
| `No module named venv` / `ensurepip is not available` | Install `sudo apt-get install -y python3-venv` (or `python3.12-venv` for a versioned interpreter). |
| `no Python 3.11+ in PATH` | Install Python 3.11/3.12 and run `PYTHON=python3.12 ./run-worker.sh ...`. |
| Engine installed in terminal, missing in worker | `systemd` or non-login shell lacks `~/.local/bin` or `nvm`'s bin dir — set `PATH` explicitly (section 6). |
| `cryptography` fails to build | Upgrade `pip` inside `.worker-venv` first, or install `build-essential libffi-dev libssl-dev python3-dev`. |
| Repo path mismatch on remote run | Pass `--path-map /server-path=/local-path` to `run-worker.sh`. |
