# Machine setup — macOS

Prepare a macOS host (Apple Silicon or Intel) to run the orchestrator
worker and agent CLIs.

## 1. Base requirements

| Component | Why it is needed |
|---|---|
| Xcode Command Line Tools | Provides `git` and compilers if a wheel ever falls back to source. |
| Homebrew | Cleanest package manager for Python, Git, Node.js, and engine CLIs. |
| Python 3.11+ | Runs `worker/worker.py` inside `.worker-venv` (created by `run-worker.sh`). |
| Node.js 22+ LTS | Shared runtime for npm-based CLIs (Copilot CLI and Qwen Code require Node 22+; Claude Code requires 18+). |

## 2. System packages (Homebrew)

Install Xcode Command Line Tools (if not already present):

```bash
xcode-select --install
```

Install Homebrew (if not already installed):

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/homebrew-install/HEAD/install.sh)"
```

On **Apple Silicon** (`/opt/homebrew`), make sure Homebrew is on your
`PATH` in `~/.zprofile`:

```bash
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"
```

Install Python 3.12, Git, `jq`, and Node.js 22:

```bash
brew install python@3.12 git jq node@22
```

If `node@22` is keg-only, add it to `PATH` (Homebrew prints the exact
line after install):

```bash
echo 'export PATH="/opt/homebrew/opt/node@22/bin:$PATH"' >> ~/.zprofile
```

*(On Intel Macs, Homebrew's prefix is `/usr/local` instead of `/opt/homebrew`.)*

## 3. Worker dependencies

From the repository root, `run-worker.sh` creates `.worker-venv` and
installs `worker/requirements.txt` (`websockets>=12`, `sqlalchemy`,
`greenlet`, `aiosqlite`, `cryptography`, `asyncpg`) automatically:

```bash
PYTHON=/opt/homebrew/bin/python3.12 ./run-worker.sh --help
```

*(On Intel Macs, omit `PYTHON=` or use `/usr/local/bin/python3.12`.)*

Connect the machine using the command shown in **Machines → + New
machine**. If repository paths differ between the server and this Mac,
append `--path-map /server-path=/local-path`.

## 4. Install engine CLIs

Install only the engines you plan to run on this host. Each link points
to its local-setup recipe for config files and EnvSets.

- **[Claude Code](claude.md)**
  ```bash
  curl -fsSL https://claude.ai/install.sh | bash
  # Alternative: brew install --cask claude-code
  # Alternative: npm install -g @anthropic-ai/claude-code@latest
  ```
- **[Codex](codex.md)**
  ```bash
  curl -fsSL https://chatgpt.com/codex/install.sh | sh
  # Alternative: brew install --cask codex
  # Alternative: npm install -g @openai/codex
  ```
- **[Copilot CLI](copilot.md)**
  ```bash
  curl -fsSL https://gh.io/copilot-install | bash
  # Alternative: brew install --cask copilot-cli
  # Alternative (Node 22+): npm install -g @github/copilot
  ```
- **[Qwen Code](qwen.md)**
  ```bash
  curl -fsSL https://qwen-code-assets.oss-cn-hangzhou.aliyuncs.com/installation/install-qwen-standalone.sh | bash
  # Alternative: brew install qwen-code
  # Alternative (Node 22+): npm install -g @qwen-code/qwen-code@latest
  ```
- **[OpenCode](opencode.md)**
  ```bash
  curl -fsSL https://opencode.ai/v2/install | bash
  # Alternative: brew install anomalyco/tap/opencode-v2
  # Alternative: npm install -g @opencode/cli
  ```
- **[Gemini CLI](gemini.md)** *(hybrid / cloud auth)*
  ```bash
  npm install -g @google/gemini-cli
  # Alternative: brew install gemini-cli
  ```

## 5. Optional: local model runtime / gateway

For local-only turns, install Ollama or a local OpenAI-compatible server
on this Mac or on the LAN, and optionally set up the
[LLM Router gateway](gateway.md).

## 6. `PATH` and background services (`launchd`)

`launchd` agents do **not** read `~/.zshrc` or `~/.zprofile`, so they
often miss `/opt/homebrew/bin` and `~/.local/bin`. Set `PATH` explicitly
in the plist's `EnvironmentVariables` dictionary:

```xml
<key>EnvironmentVariables</key>
<dict>
  <key>PATH</key>
  <string>/opt/homebrew/bin:/opt/homebrew/opt/node@22/bin:/Users/you/.local/bin:/usr/local/bin:/usr/bin:/bin</string>
</dict>
```

## 7. Verify

```bash
python3.12 --version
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
| `xcode-select: note: no developer tools` | Run `xcode-select --install` and finish the installer dialog. |
| `brew: command not found` on Apple Silicon | Add `eval "$(/opt/homebrew/bin/brew shellenv)"` to `~/.zprofile` and open a new terminal. |
| `no Python 3.11+ in PATH` | macOS system Python may be 3.9 — install `brew install python@3.12` and pass `PYTHON=/opt/homebrew/bin/python3.12`. |
| Engine installed in terminal, missing in `launchd` worker | `launchd` ignores shell rc files — set `PATH` in `EnvironmentVariables` (section 6). |
| Repo path mismatch on remote run | Pass `--path-map /server-path=/local-path` to `run-worker.sh`. |
