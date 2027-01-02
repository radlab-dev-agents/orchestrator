# Syqenza

**SY**nergistic specification · **Q**ueued orchestration · **E**xecution · **N**etworked agents · **Z**ero-friction runtime · **A**utomation — collaborative specification, coordinated workflows and distributed agent execution.

**Syqenza** turns natural-language specifications into **validated, executable agent workflows**.
Its centerpiece is **Draft Flow**: design a multi-step DAG directly in chat — grounded in your
actual catalog of agents, commands, flows, environments, and remote machines — preview the
exact layout, validate references and conditions, repair issues with one click, and apply it
straight into the graphical editor. A built-in **AI Helper** (configured once in **Settings →
Helper model** via any model provider) accelerates every step: drafting flows, adding single
steps, writing and reviewing node prompts, rewriting/translating instructions, explaining turns,
and resolving git merge conflicts.

Under the hood, Syqenza runs, chats with, and orchestrates CLI agents (**Claude Code**,
**Codex**, **Copilot CLI**, **Qwen Code**, **OpenCode**, **Gemini CLI**, custom engines, and
the built-in `demo` engine) in one local process with SQLite (PostgreSQL-ready), zero frontend
dependencies (no Node, no CDN), and a full audit trail.

![Flow editor in Syqenza](docs/screens/02-flow-editor.png)

## Draft Flow & AI Helper (primary workflow)

Instead of manually wiring every node and prompt from scratch, start from intent:

1. **Toggle *Draft flow* in the chat composer** — pick either **Global** (reusable across
   every project; sees global catalog members only) or a **specific project** (sees that
   project's members plus globals).
2. **Catalog-grounded planning** — `backend/app/services/flow_draft.py` injects the live
   catalog (agents, predefined commands, existing flows, runners/machines with online status,
   environment sets, shared maps, engines, permission presets) into the turn. The agent replies
   with a prose plan and a structured ```` ```flow-draft ```` JSON block using real catalog IDs
   (or explicit `definitions` for new agents/commands it proposes).
3. **Interactive preview & validation** — the chat card renders the exact layout that will be
   saved (**Autolayout**: groups stay whole and side by side, steps follow the order they
   run in, arrows go round the cards), declared `inputs`, execution order, and live validation:
   - **Blocking errors** (schema, unknown references, unconditional cycles, decision cases,
     condition syntax) disable saving until resolved.
   - **Warnings** (long labels, consumed outputs without `output_schema`, decisions without a
     `default` edge) stay visible without blocking.
   - **Ask model to fix** sends blocking problems back for up to **3 structured repair rounds**
     (marking the best draft so far while keeping every card visible).
   - **Tidy** transforms are validated before applying and can be undone.
4. **Apply & verify** — saving goes through `POST /api/flow-draft/apply` (creating any
   approved definitions first) and immediately runs a post-save `validate` report on the card.

![Draft flow & chat](docs/screens/02-chat.png)

![Generated Draft Flow card in a session](docs/screens/09-draft-flow-chat.png)

### Built-in AI Helper

Configure one provider and model under **Settings → Helper model** (`backend/app/services/helper.py`).
Every helper action is a short, streaming one-shot completion — nothing is written to chats or
flows until you explicitly apply it:

- **Flow authoring** — `draft_flow` (full flow JSON under the Draft Flow contract),
  `add_step` (add a single `agent`, `script`, `decision`, `approval`, `note`, `subflow`, or
  `foreach` step matching your intent), `node_prompt` (write a self-contained step prompt with
  `{{ inputs.* }}` / `{{ nodes.<key>.output.* }}`), `node_review` (strengths, risks, missing
  done-criterion, plus improved prompt), `name`, and `description`.
- **Chat & instruction assistance** — `rewrite`, `expand` (Markdown brief with Goal, Context,
  Steps, Acceptance criteria), `translate` (Polish ↔ English preserving code and identifiers),
  `explain`, `tasks` (next-step checklist), `summarize`, `title`, `next`, and `error_help`
  (cause explanation + fixed prompt).
- **Git merge conflicts** — *Propose* decides the open conflicts of a file by what each side was
  *for*: it is told the goal of the flow, the task and summary of the steps that changed the file,
  the commits of both sides and, if you write it, what you want. Each conflict gets its own answer
  with one sentence why; when the two purposes exclude each other it asks you instead. The answers
  are ordinary decisions in the window: nothing is saved until you save, and *Undo* takes them back.
  The rest of the file is never sent or rewritten. *Explain* says why the merge stopped.

![Settings and Helper model](docs/screens/05-settings-helper.png)

## Finding your way around

![Home](docs/screens/00-home.png)

The sidebar has five sections; the pages of a section are tabs under the top bar:

| Section | What is there |
| --- | --- |
| **Home** | *Home*: ask an agent, draft a flow or run one; what needs you, what runs now, what starts next · *Dashboard* (your own page) · *Pinned* · *Archive* |
| **Chats** | every conversation in one list — with agents, with bare models, from flow runs (a filter picks the kind) |
| **Flows** | *Flows* · *Runs* · *Schedule* (plans and triggers) |
| **Library** | *Agents* · *Prompts* · *Commands* · *Groups* |
| **Settings** | *General* · *Projects* · *Machines* · *Environments* · *Providers* · *Tags* · *Backup* · *Analytics* |

- The switch at the top of the sidebar picks the **project** you work in: new things belong to it,
  and lists show its own items plus the *global* ones. *All projects* shows everything.
- **Home** starts things from one box: *Ask an agent* opens a chat, *Draft a flow* has an agent draw a
  flow from your description, *Run a flow* lists the pinned and the last used ones with how they ended. With a Helper model picked it can
  rewrite, extend or translate what you typed, and *Why?* beside a failed run explains it.
- **Dashboard** is put together by you: press *Edit*, then drag tiles, pull a corner to resize, add
  or remove them (flows to start with one click, costs, activity, machines, notes…). The layout is
  one for the whole app and is kept in its database; what the tiles show follows the chosen project.
  *Open the app here* makes it the first page, *Back to default* brings the first layout back.
- **Ctrl+K** goes to any page, flow, agent or chat and searches the text of the chats.
- Every list works the same: search, filters, **Select** for several items at once, tiles or a
  table. Click an item to open it; everything else you can do with it is under **⋯**.
- Forms ask for the few things that are needed; other options are folded, and the fold says what
  already differs from the default.

![Dashboard while it is edited](docs/screens/11-dashboard.png)

| Flows | Agents | Chats |
| :---: | :---: | :---: |
| ![Flows](docs/screens/01-flows.png) | ![Agents](docs/screens/03-agents.png) | ![Chats](docs/screens/04-sessions.png) |

| Run of a flow | Commands | Providers |
| :---: | :---: | :---: |
| ![Run](docs/screens/10-run.png) | ![Commands](docs/screens/07-commands.png) | ![Providers](docs/screens/08-providers.png) |

## What it does

- **Agents as definitions** — name, description, **emoji from a picker**, engine (claude / codex / demo),
  model, system prompt, **working directory chosen in a directory browser**, **permission
  preset**, limits (turns — including **unlimited**, budget, timeout).
- **Chats** — every message is one turn of the CLI process; transcript, **a "thinking" /
  reasoning block visible live**, tool calls, cost and tokens, the raw process log, the diff
  of changes. Events stream over WebSocket. Sending while a turn runs **queues the message**
  (the queue survives a restart; a queued prompt can still be edited, a finished one can be
  run again), and the **search box** of the chat list finds titles and the text of any message.
  **Select** in the list picks several chats (Shift+click picks a range) and deletes them at once.
- **Readable answers** — Markdown with tables, lists and code blocks; in a chat the files an
  answer names are links that open in a viewer ([more](#answers-markdown-and-file-links)).
- **Parallel work with limits** — how many agents work at once, how many per flow run and how
  many flow runs go side by side; the rest wait in a queue that says why
  ([more](#parallel-work-limits-and-the-queue)).
- **Files for a run** — add files or a folder in the Run window of a flow or a plan, next to
  the `[[KEY]]` values its steps need ([more](#files-for-a-run)).
- **Files that stay** — attach files from your computer to an agent or to a flow; they reach
  the agents with *Attachments* ([more](#files-attached-to-agents-and-flows)).
- **Tiles or list** — every collection switches between cards and a table with the two-button
  toggle on its bar; the choice is remembered per view.
- **Search, filter, duplicate** — every list has a search box (case and accents make no
  difference) and a filter by tag; **Runs** can also be narrowed to one flow and to a **mark** —
  your own note on a run (*in progress*, *running*, *done*, *failed*), separate from the state the
  engine owns. The mark is changed from a picker in a list row or on the run's page.
  An agent or a flow can be duplicated in one click
  (`Name (copy 00)`, `01`, …; an agent keeps its environment sets, a flow keeps its graph —
  triggers and history stay with the original).
- **Run graph** — in "Runs" a selected run is drawn **exactly like the flow editor does**
  (the same nodes, edges and conditions), only in status colours: running / waiting for
  approval / done / failed / skipped. Clicking a node scrolls to its entry on the timeline.
- **Flows (DAG)** — "agent A finishes → agent B starts", human approval gates, edge
  conditions (`on_success`, `on_failure`, expressions), passing the **structured output**
  of one node into the prompt of the next, node retry, durable state (restarting the app
  resumes the flow). A **sub-flow node** runs another flow as one step and waits for it;
  a **fan-out node** runs it once per item of a list (`{{ … }}` expression, up to 10 in
  parallel, at most 100 items unless the step says more — a longer list starts nothing) — both share the working tree of the parent run, resume after a restart and
  are cancelled together with it. *Validate* refuses a sub-flow that leads back to its
  caller; nesting is capped at three levels. A flow belongs to a project or is **global**:
  listed in every project, it runs in the project you start it in.
- **Plans** — a drawn chain of flows, executable as one unit: **▶ Run** walks the line flow
  after flow, each arrow deciding whether the next one starts, the result of the flow that
  finished handed to the next one as `inputs.upstream`, each flow with its own inputs, files,
  copy and notifications or one git worktree for the whole plan (one branch to merge), a cancel that stops the flow in flight and a restart
  that resumes. A plan never fires the triggers of its own chain, so nothing runs twice; an
  arrow that would close a loop between two flows is refused where it is drawn.
- **Predefined commands** — a library of named shell commands (text, timeout and the
  machine it runs on: local or a remote one), reusable by flow script nodes — like agents,
  but for plain commands; edit the definition once and every flow picks it up.
- **Backup to a JSON file** — export the whole configuration (agents, machines, commands,
  projects, env sets, flows, triggers — sections pickable, counts shown) and import it back
  into this or another instance: entities match by id, then by name, every reference is
  remapped, nothing duplicates. Tab **Backup**.
- **Work isolation** — a chat works in its own `git worktree` by default, so agents do
  not destroy each other's work; at the end you see a diff to review and **merge the branch
  into the repository** with one button (`git merge --no-ff`). The switch is real in both
  directions: turn it off on the agent (or per chat — the **worktree / shared directory**
  button in the chat header) and the agent works directly in the project directory, on the
  branch you have checked out. A **flow run** is the other way round — **opt-in**: *Work on a
  separate copy* is off until you turn it on, for every run in *Settings of the flow* or for one
  in its Run window, because a chain of runs would otherwise leave one worktree behind per hop.
- **Per-tool approvals** — Claude Code asks you to approve a specific call
  (e.g. `Bash: rm -rf build`) during a turn; a card shows up in the chat and the decision
  goes back to the CLI through the MCP bridge. You can also "remember for this session" —
  and **What I always allow** in the ⋯ menu of the chat lists them and forgets them one by one.
- **Work goes on after a restart** — stop the app while agents work (Ctrl+C, `systemctl stop`, even
  `kill -9`) and start it again: each agent takes up the same conversation in the same folder, told that
  it was cut off. A script or a pull request step that was running starts again from its beginning, so
  make scripts safe to run twice. What you stopped yourself stays stopped.
- **Durable queue** — job state lives in the database: restarting the process does not lose
  turns, orphaned processes are killed, there is a heartbeat and recovery.
- **Cost and permission control** — presets (read only → no questions), limits on money for an answer, a run and a month,
  an event log.
- **The `demo` engine** — lets you click through the whole app without API keys and without
  a CLI. It also serves as an installation smoke test.

## Requirements

- Python 3.11+ (tested on 3.13)
- git (for worktree isolation)
- optionally: `claude` and/or `codex` in `PATH`, logged in (`claude login`, `codex login`).
  **Settings → General → Engines** installs them for you once it is allowed in **Risky options** there;
  otherwise it shows the command to run

| System | Install git and Python |
|---|---|
| Ubuntu, Debian | `sudo apt update && sudo apt install -y git curl python3 python3-venv` |
| Ubuntu 22.04 | also `sudo apt install -y python3.11 python3.11-venv`, then `PYTHON=python3.11 ./init.sh` |
| macOS | `brew install git python` (Intel: also `brew install rust pkgconf openssl@3`) |
| Windows | `wsl --install -d Ubuntu` in PowerShell as administrator, then the Ubuntu line inside it |

## Start in 3 steps

```bash
./init.sh          # venv + dependencies + .env + database schema — NO demo data
./run.sh           # server on http://127.0.0.1:8080 (Ctrl+C stops it)
```

Want a ready playground (demo repo, three agents, a flow)? `./init.sh --insert-demo`
(the old name `--seed` still works). By default the database starts **empty**.

The third step is your first agent in the UI → **+ New agent** (engine `demo`, so you do not
burn tokens) → **Open chat**.

### Scripts

| File | What it is for |
|---|---|
| `./init.sh` | Bootstrap: venv, `pip install`, `.env` from `.env.example`, the `data/` directory, the database schema. **Inserts no data.** Idempotent. Options: `--insert-demo` (playground; `--seed` = old name), `--reset` (wipes the database and data), `--no-venv`. |
| `./run.sh` | Start the server. Pulls in the environment if it is missing and checks the schema. Options: `--port 8090`, `--no-migrate`, `--insert-demo`. |
| `./migrate.sh` | Schema migrations: adds the missing tables and columns (`CREATE TABLE`, `ALTER TABLE … ADD COLUMN`) and logs every change in `schema_migrations`. `--dry-run` prints the plan, `--json` gives a machine-readable report. |
| `./run-worker.sh` | Worker on a **remote** machine (see "Remote machines"). |
| `./scripts/seed_demo.py` | Playground: the `demo-repo/` repo, 3 agents, a ready flow. |
| `./scripts/reset-db.sh` | Deletes `backend/data` (database, logs, artifacts) after confirmation; the agents' git copies are kept. |
| `./scripts/dev.sh` | Shorthand for `init.sh` + `run.sh` in one go. |

Migrations are **non-destructive by design**: they delete nothing and never change types —
they only add what is missing. That makes `./migrate.sh` safe on a database with data, and
the app runs them automatically on startup anyway (the log shows
`migration: ALTER TABLE …`).

All scripts resolve **a single Python interpreter for the whole script** (`$PYTHON` first,
then `.venv/bin/python`, then `python3`) and use it explicitly — no `source activate`, so
there is never a mix of "venv here, system python there". To point at your own interpreter:
`PYTHON=/usr/local/bin/python3.12 ./init.sh`.

### Or: a ready playground with one command

```bash
./init.sh --insert-demo
./run.sh
```

### First 5 minutes

1. **Settings → Projects → add** a directory with a git repo (e.g. `/home/you/repos/mine`).
2. **Library → Agents → + New agent**:
   - name `Implementer`, emoji 🛠️,
   - engine: pick **Demo (no model)** first — to check that everything works,
   - project: the one from step 1, permissions: "Edit files",
   - instruction: `You are a concise engineer. Answer in short sentences.`
3. **New chat** on its card (or **Home**) → type a task → watch the events stream in (text deltas, tool calls, file
   changes) and, at the end, the diff and the cost.
4. **Flows → + New flow → ⋯ → Insert an example → Run** — you get
   plan → approval → implementation → tests → review. Approve the gate in the UI.
5. Once the path works on demo, switch the agent's engine to `claude` or `codex`.

## Sharing a flow with somebody on your network

No LAN mode, token or restart is needed for this. A flow's **⋯ → Share…** makes a link that works for
5 to 60 minutes, or until the flow has been fetched once:

* the link opens a port of its own (8081, `SYQENZA_SHARE_PORT`) that knows this one flow, at an address
  nobody guesses. The app itself stays on `127.0.0.1`. The port closes with the last link, and you can
  end it earlier with **Stop sharing**;
* the flow comes with its steps, prompts, commands and nested flows, but without agents, keys, `[[KEY]]`
  values, files, shared maps and projects;
* the other person opens **Flows → Ready-made**, pastes the link and presses **Look**. Their Syqenza asks
  whether to read from that computer of the network, then shows every command and prompt before
  **Add flow** saves anything;
* the link travels over plain `http://`, so use it in a network you trust. When it cannot be reached, a
  firewall on your computer may have to let the port in.

Somebody further away gets the same thing with **⋯ → Save as a file**.

## Using the whole app on your LAN (opt-in)

By default Syqenza listens only on this computer (`127.0.0.1:8080`) and needs no token.
**LAN mode** makes it reachable from other devices on the same network — a phone, a
laptop, a machine running a worker. It is off by default (`SYQENZA_LAN=0` in `.env`).

1. **Turn it on and pair it with a public address.** Set `SYQENZA_LAN=1` and
   `SYQENZA_PUBLIC_URL` to this machine's address on the network, e.g.
   `http://192.168.0.10:8080`. The two belong together: without
   `SYQENZA_PUBLIC_URL`, the app logs a warning and links generated for other machines
   (workers, the MCP bridge, notifications) do not use a loopback address — set it,
   do not leave it empty. An explicit `APP_HOST` still wins over the `0.0.0.0` bind
   that LAN mode applies when no `APP_HOST` is set.
2. **A token becomes mandatory.** With `SYQENZA_LAN=1` and an empty `APP_TOKEN`,
   `./init.sh` — or the server at startup — generates one, saves it into `.env` and
   logs it. Set your own instead with
   `python -c "import secrets;print(secrets.token_urlsafe(24))"`. A token that is
   already set is kept. Other devices enter it when the UI asks. (LAN mode forces
   the token even if `APP_HOST` points at loopback.)
3. **Restart with `./run.sh`.** The start banner shows `SYQENZA_PUBLIC_URL` only in
   LAN mode with a public URL set; otherwise it shows the loopback address.
   The bind alone does not open a firewall: if other devices cannot connect, allow
   inbound TCP on `APP_PORT` (8080 by default) on this machine, and keep the
   instance on your LAN only.

> **Plain HTTP.** LAN mode speaks `http://` — traffic and the token travel unencrypted.
> Use it on a network you trust; for anything beyond the LAN, put the app behind
> a VPN or an HTTPS reverse proxy instead.

## Connecting the real engines

### Running the engines locally

Want an engine CLI to use a model on this machine or on the LAN instead of
the cloud? The recipes live in [`docs/howto/`](docs/howto/) (also served
in the app under **Help**, next to short topics on how the app works): one page per engine plus principles
and an LLM Router gateway setup, each with a verdict ("Local", "Local via
gateway", or "Hybrid only") and a "prove it" checklist. Engine variables
belong in attached EnvSets — see
[docs/howto/principles.md](docs/howto/principles.md).

### Claude Code

The app calls the headless mode (`claude -p`) and parses `--output-format stream-json`.
The behaviours the adapter accounts for:

| Setting | What the app does |
|---|---|
| session | first turn: `--session-id <uuid>`, later turns: `--resume <id>` (the state is kept in the database) |
| permissions | always explicit: either `--permission-prompt-tool` or `--permission-prompts none` |
| no interaction | `--permission-prompts none` — the process never hangs waiting for approval |
| cost | `total_cost_usd` from the `result` message (with `--resume` it is the conversation total — we count increments) |
| limits | `--max-turns`, `--max-budget-usd` |
| structured output | `--json-schema` (flow nodes with `output_schema`) |

The presets in practice:

- **Read only** → `--permission-mode default --disallowedTools Bash,Write,Edit,MultiEdit,NotebookEdit`
- **Edit in directory** → `--permission-mode acceptEdits --allowedTools <allowlist>` (the default
  list: `Read/Glob/Grep/Edit/Write`, `git status|diff|add|commit`, `pytest`, `npm test`…)
- **No questions ⚠️** → `--permission-mode bypassPermissions --dangerously-skip-permissions`,
  works once it is allowed in **Settings → Risky options** (or `ALLOW_YOLO=1`); otherwise the app
  falls back to limited permissions and says so in the turn.

> Note: since v2.1.302 `claude -p` starts in Manual mode — a call that needs approval
> **is rejected** if nobody answers. That is why the policy is always set explicitly
> instead of relying on "default".

### Codex

The call is `codex exec` with `--json`; later turns are
`codex exec <flags> resume <THREAD_ID> "<prompt>"` (the thread id comes from the
`thread.started` event). The known limitations:

| Limitation | How we handle it |
|---|---|
| `--full-auto` is deprecated | we use `-s read-only` / `-s workspace-write` explicitly |
| `codex exec` cannot show an approval prompt | `-c approval_policy="never"` (or `--approve-for-me`) — the process never hangs |
| sandbox without network (`npm install` fails) | the "Edit + network" preset → `-c sandbox_workspace_write.network_access=true` |
| it requires a git repo | `--skip-git-repo-check`; with isolation we create a worktree anyway |
| overriding flags | `-C`, `-s`, `-c` go **before** the word `resume` |
| no cost in the stream | we count tokens from `turn.completed.usage`; the cost depends on your plan |

### Demo engine

`python tools/demo_engine.py` pretends to be a CLI: it emits deltas, a tool call, a file
change (`orch-demo-report.md` in the working directory), a structured result and
`turn.completed`. It calls no model — it exists for UI tests and for learning the interface.

### Custom engine (bring your own)

The agent form's engine select offers **Custom CLI** with a *Command* field — any shell
command, run once per turn. `{prompt}`, `{model}`, `{session_ref}` and `{cwd}` are
substituted into it (shell-quoted); the prompt also arrives as `SYQENZA_PROMPT`, the session
reference as `SYQENZA_SESSION_REF`, and an output schema as `SYQENZA_OUTPUT_SCHEMA`. Two output
styles work without a switch: **JSONL** lines following the demo engine's convention
(`delta`, `message`, `reasoning`, `tool.call`, `turn.completed` with `structured_output`,
`error` — streaming, thinking blocks, tool cards and structured output all light up), or
**plain text**, which streams into the chat as written. A ten-line shim around any CLI is
enough.

## Graphical flow editor

Tab **Flows → Editor**: a drag-and-drop canvas with no external libraries.

* **Adding** — drag a node type from the left column, or a **specific agent**
  (a double click inserts it into a free spot so it does not cover existing nodes).
* **Inserting** — drop a node type, an agent or a command **on an arrow**: the new step goes
  between the two, and the cards move apart if there is no room. The first half keeps the
  arrow's condition; the second runs after the new step succeeded (an `always` arrow stays
  `always`, except after an approval). A note or a saved group dropped there is just added.
  Dragging a block **already on the canvas** onto an arrow does the same — it goes between
  the two (the first half keeps the arrow's condition, the second follows the rule above)
  and its previous arrows are removed, so it is wired in only there.
* **Connecting** — grab the dot on the bottom/right edge of a node and drag it onto another
  node. A cycle is rejected immediately (a flow must be a DAG), and so is a duplicate.
* **Moving an arrow** — drag it (the end nearer to where you grab it moves), or grab the dot
  under a lone arrowhead, and drop it on another node or another side of the same one.
* **Dragging** — nodes keep their position (stored in the graph), 10 px grid.
* **Reordering** — drop a node **on another node**: on the same straight line it moves there
  and the rest shift, otherwise the two swap (also *Move earlier* / *Move later* in the menu
  of a node). Arrows, conditions, positions and `join` stay with the place; the step (key,
  prompt, agent, group) moves. A `nodes.<key>` reference that now reads a later step raises
  a warning.
* **Undo / redo** — **Ctrl/Cmd+Z** takes an edit back, **Ctrl/Cmd+Shift+Z** (or **Ctrl+Y**)
  brings it again; the ↶ ↷ buttons beside the zoom do the same. What you type into one field
  is one step (while the cursor is in a field, the keys undo its text as usual). Undo only
  changes the drawing — save as usual afterwards. The same works on the canvas of a plan;
  there the history starts over after a save, or after a saved plan is deleted, because both
  change triggers on the server.
* **Inspector** (right column) — label, key, agent, prompt with one-click variable insertion
  (`{{ nodes.plan.output.plan }}`), output schema, gate message, script command, edge
  condition.
* **Project or global** — *Global* in the editor's **Project** select makes the flow usable
  everywhere; the palette then offers the global agents and commands. A run of a global flow
  takes the project chosen in the Run dialog (a plan step takes the plan's project, a
  chained trigger the upstream run's). Without any project each agent works in its own
  working directory (it must have one), and script nodes get an empty scratch directory of
  the run (`data/scratch/<run id>`) — cron and webhook triggers have no project to pass on.
* **Parallelism** — nothing to switch on: nodes that do not depend on each other start at
  the same time (the engine launches everything that is ready), also when they use the same
  agent — as far as the [limits](#parallel-work-limits-and-the-queue) allow; the rest wait in
  the queue. The **⟂** badge shows that a branch may run in parallel.
* **Waiting for a result** — a node with several inputs has a choice:
  **wait for every branch** (`Σ all`, the default) or **start on the first finished branch**
  (`Σ any`, e.g. a race between two attempts).
* **Edge conditions** — `always`, `when the previous one succeeded`, `when the previous one failed`,
  or your own expression (e.g. `nodes.review.output.verdict == 'changes'`).
* **Notes are sticky notes** ("not a step" on the card) — never executed, and **the flow never
  passes through one**. An edge that touches a note is drawn **dashed, without an arrowhead**:
  it only says "these two belong together". So `agent → note → agent` does *not* connect the
  two agents (draw the transition directly), a node with only a note in front of it starts
  normally instead of being skipped, and you cannot loop through a note — the validation says
  nothing, because nothing runs on that line.
* **Auto layout**, zoom (`Ctrl`+wheel, buttons, "fit"), a direction switch
  (↕ vertical in a narrow panel, ↔ horizontal), **Ctrl/Cmd+S** saves, **Delete** removes the
  selection.
* **Insert example** — a ready chain: plan → gate → implementation → tests → review.
* **Right-click (secondary button)** — the menu belongs to whatever is under the cursor:
  * on the **background**: add a node of any kind — and **`Add agent` / `Add script` open
    the list of your predefined agents and commands**, while *Insert a group from the
    library* lists the saved groups, so the node you want is one click away instead of a
    bare template — plus **group the selection**, **save the selection as a group**,
    **paste here**, select all, auto layout, fit to view;
  * on a **node**: group / save as a group, duplicate, copy, disconnect all edges, delete;
  * on an **edge**: the transition condition (`always`, `after success`, `after failure`, an
    expression), **reverse direction** (refused if it would close a cycle), delete;
  * on a **group frame**: select its nodes, collapse/expand, rename, save to the library,
    remove the frame, delete the group with its nodes.
* **Selecting several items** — **Ctrl/Cmd+click** adds and removes a node or an edge,
  **Shift+drag** on the background marks a rectangle, **Ctrl+A** takes everything,
  **Esc** clears. Dragging one of the marked nodes moves the whole selection;
  **Ctrl+C / Ctrl+V** copy a selection between flows (**Ctrl+D** duplicates it in place).
* **Groups** — select some nodes and press **Ctrl+G** (or right-click → *Group selected
  nodes*): a named frame appears around them. A group:
  * selects all of its nodes when you click its title, and **drags as one piece** (also when
    you grab one of its nodes — a frame never tears away from what it holds);
  * **collapses** to a single tile (▸) when the detail is not needed — the edges that enter
    and leave the group attach to the tile;
  * is **purely organisational**: the engine ignores it, validation ignores it.
  Groups live in the flow graph (`graph.groups`), so they travel with the flow, its export
  and the backup.

### Draft flow: a flow drawn in chat

Turn on **Draft flow** in the chat composer (global or a chosen project):
the turn carries the catalog for that scope, and the agent answers with a
`flow-draft` JSON block. The card shows a diagram preview of the exact
layout that will be saved (**Autolayout** — the same arrangement the
editor's menu offers), the steps, declared inputs, and validation: blocking problems
(schema, references, cycles, decision cases, condition syntax) disable
the save, warnings (long labels, a consumed result without
`output_schema`, a decision without a `default` edge) do not. Dropped
nodes/edges are reported, never hidden. **Ask model to fix** sends the
blocking problems back as a structured repair round (max 3 — the best
draft so far is marked). A newer draft folds the older ones into a line with
*Show*, unless the newest cannot be saved and an older one is the best; **Tidy** transforms are
validated before they apply and can be undone. Saving always goes
through `POST /api/flow-draft/apply`, even without new definitions, and
is followed by a post-save `validate` report on the card.

The toggle decides only what is sent: cards stay in the chat after it is switched off (**Show JSON** opens the
source, **Change this draft** switches it on again for the same project and effort). **Two-phase** is a switch for
every draft: the agent first draws the steps and arrows, the server checks them, and a second turn is sent by
itself to write the tasks. It is worth it above about 7 steps.

The steps are a list with one line each, in the order they run (a repair right after the
check that asks for it) and under the groups of the diagram. A click opens the prompt and the
full conditions. With more than 8 steps the list starts folded, and only steps with a problem
stay in sight. A click on the diagram opens that step in the list; **Full screen** shows the
diagram large, with the clicked step beside it.

### The group library: one group, many flows

Right-click a group → **Save “…” to the group library** (or right-click a selection →
*Save selection as a group*). The group appears under **Groups** in the left column of every
flow editor: drag it onto the canvas or double-click it, and its nodes arrive **with fresh
keys** (so nothing collides), the layout, the prompts and a frame named after the group.
Right-click an entry to insert it, rename it or delete it from the library. This is the
"build it once, drop it into every flow" path — the same way agents and commands work.

**Managing the shelf** — **Library → Groups** is the library's own view: every
group with the nodes it holds, how many (and which kinds), and the two things that need a
home outside the canvas — **Rename** and **Delete** (*Use in a flow…* asks which flow and
opens its editor, where the group waits under *Groups*). Deleting removes the template only:
flows that already inserted it keep their nodes, because an inserted group is a copy.

Endpoints: `GET|POST /api/node-groups`, `GET|PATCH|DELETE /api/node-groups/{id}`
(`POST` with `{name, description, nodes, edges}`). The library is part of the backup
(`node_groups` section) — imported nodes are re-pointed at the local agents and commands.

## Predefined commands: a library for script nodes

A script node can type its command inline — or point at a definition from the library
(**Commands → + New command**), exactly like an agent node points at an agent:

* **the definition carries everything**: name, description, shell text, timeout and
  **the machine it runs on** — *This machine (local)* or a remote one from **Machines**
  (the same "Where this agent runs" idea as in the agent form);
* **in the flow editor**: pick it in the inspector (*Predefined command*), or drag it from
  the new **Commands** section of the left column (a double click inserts a node);
* **the definition is the source of truth**: changing the text, the timeout or the machine
  in **Library → Commands** updates every flow that uses it — the node keeps only a display
  snapshot for the diagram;
* **templates work** in library commands (`pytest -k {{ inputs.task }}`): they are rendered
  with the flow's context, just like prompts (an inline command still runs exactly as
  written);
* **remote execution**: a command assigned to a machine is dispatched to the worker as a
  new `script` job kind (worker ≥ 1.1) — the worker runs the shell command on its own
  computer (paths mapped with `--path-map`) and sends stdout + the exit code back over the
  same pull-over-WebSocket channel as turns, so nothing is opened on the remote machine;
* **safety**: **Validate** flags a node whose definition was deleted; deleting a command
  that a flow node still uses is refused (409); a machine with assigned commands cannot be
  deleted until they are reassigned.

`CRUD /api/commands` — the list also reports `runner_name`, `runner_online` and how many
flow nodes use each command.

## Runs: a run graph instead of a bare list of nodes

After opening a specific run (Runs → click a row) you see:

* the **flow graph** drawn from the stored graph coordinates — exactly the same layout as in
  the editor (the palette/inspector stay in the editor), with status colours:
  🔄 running (pulses), ✋ waiting for approval, ✅ done, ❌ failed, ⏭ skipped;
* "traversed" edges (the source node succeeded) are solid, the rest are dashed, and the
  conditions (`on_failure`, expressions) are visible on the labels;
* **groups keep their frames** here too — a run reads the way the flow was built (drawn
  expanded on purpose: this view is about the status of every single node);
* clicking a node highlights and scrolls to the matching timeline entry below;
* the run links to its flow, its trigger and its parent run; a sub-flow step to the child
  run, a fan-out step to the run of every item;
* the **flow vN** chip (and an **agent vN** button at every agent node) opens the exact
  definition versions this run was launched with — see *Definition versions* below;
* a graph without stored positions gets a computed layout (layers by dependency);
* the drawing scales to the card width; the wheel or − / fit / + zoom, dragging pans, and a
  live refresh keeps the view.

Under the graph come the **steps in execution order** (not in the order the rows were
created): each entry carries its step number, the same number the node shows on the graph.
The order comes from the graph — a node always comes after everything it depends on
(`flows/order.py`, `execution_order`), so a canvas where `code` was drawn before `plan`
still lists `plan` first.

**Run** — the button on a flow card and in the editor's toolbar — opens a dialog with two
honest defaults: **Inputs** is one field per `{{ inputs.… }}` name the flow reads (add
more with *+ add variable*; empty fields are not sent, and `[…]`, `{…}`, `true` or `42`
are passed as JSON values, anything else as text), and **Safe copy and merging** starts as
*Settings of the flow* say: unless turned on there, the run works in the project's own
directory. That is what makes chains cheap: a flow started *after another flow* or by a cron
trigger does not create a worktree per firing. A change in this dialog holds for the one run
(`POST /api/flows/{id}/runs` takes `isolate`, `isolate_agents`, `merge_on_finish` and
`target_branch`; what is left out is as in the flow).

In an isolated run the next step starts only when the work of the one before it is there:

* a step with its own copy counts as done after its work is **committed and merged** into the run.
  A commit that git refuses (a hook, for example) fails the step and keeps its copy; what steps
  without a copy of their own did is committed before a copy is made;
* the prompt says which folder is the step's, and lists the commits and files of the earlier
  steps, with the files left out because git ignores them;
* if the agent wrote in the **main folder of the project** instead, the step fails and names the
  files. Nothing there is moved or undone. Your own edits there during a run do not count,
  unless the agent's commands name that folder too. Claude Code is also refused edits there by
  its edit tools, in every permission mode; shell commands are only caught by the check.

The copies live outside the repository; **Settings → Folders** (or `SYQENZA_WORKTREES_DIR` in `.env`)
says where.

### Ready-made flows and sharing

**Flows → Ready-made** has flows to start from (fix a bug, from a task to a pull request, two
agents and the better one wins, …). **Use** shows a flow before it is added: every command it
runs, with a warning where one deletes, downloads, sends or needs administrator rights, what
the agents are told, and the permissions of the agents you give its roles. Nothing runs until
you press *Run*. The warnings are a help for reading, not a guarantee.

To share a flow choose **Save as a file** in its ⋯ menu, or **Share…** for a
[link on your network](#sharing-a-flow-with-somebody-on-your-network). The file has the steps,
prompts, commands and nested flows, but no agents, keys, `[[KEY]]` values, files, shared maps or
projects of yours. The other person opens the file or pastes a link to it: any https address,
also the page of the file on GitHub, GitLab or a gist. The app reads a link only when you press
*Look*, asks before it reads from an address in your own network, never reads from `localhost`, and adds
exactly what it showed. The format is described at the top of `backend/app/services/gallery.py`; the flows of the gallery are in
`backend/app/gallery.py`.

### A flow from a chat

When a chat went well, ⋯ → **Make a flow from this chat** turns it into a flow without asking a
model: every message with a finished answer becomes a step of the same agent, in order. In the
window uncheck the detours and polish the words. A step starts a new chat, so it does not
remember the earlier messages; it gets the answer of the step before. **The first step gets a
new task every time** puts the task of the run in place of the first message. If the agent ran
tests, a linter or a build, the last such command is offered as the check the last step
repeats until it passes. Only the version of the chat on the screen counts; attachments are
not carried over.

### Several agents on one step

In an agent step **Let others try it too** adds up to three more agents (the same one may be
added again). They all get the same prompt, at the same time, each on its own copy of the
project and in its own chat, so the run needs a git repository. Those that end with an error or
fail *Repeat until this command passes* drop out. When one is left, the flow goes on with it;
when more, the step waits for you, on the page of the run: compare the answers and changes and
press **Use this one**. Its changes go into the run. The work of the others stays on the
branches `node/<step run>-<attempt>-<n>`, the copies are removed. Every answer costs, so the
step costs as much as all of them together. In the graph: `rivals`.

### Repeat until it works

An agent step can carry a command, usually the tests: **Repeat until this command passes**.
It runs after the answer, in the folder the agent worked in and on its machine. Exit code 0
ends the step. Otherwise the agent gets the output in the same chat and fixes it, at most 5
answers in all (1–20). When the last one fails too, the step fails and the next steps do not
start. A step working on its own copy is merged into the run only after the check passed. The
page of a run shows the last output and which try passed. Every answer counts to the limits on
money, and an answer that ends with an error is not repeated. In the graph: `until`,
`until_tries`.

### Limits on money

**Settings → Spending** takes a limit for a calendar month (chats and flows together) and one
for each run of a flow; a flow can have its own in its settings, 0 there means none. A run
counts with everything it started: sub-flows, repeated steps, attempts that failed. At a limit
nothing fails: running steps finish, further ones stay in the queue, and you are asked — on
Home, on the run, and by notification — whether to allow as much again or to stop the run. So
the sum can end above the limit by what was under way.

Claude Code and OpenCode report their cost. For Codex, Gemini and Qwen enter the price of
tokens in the same card and the cost is estimated (≈); without a price they count as $0.
Copilot and custom commands report no usage, so no limit sees them, and neither are direct
model chats and the helper counted.

The budget of an agent is for one answer. Claude Code keeps to it itself and OpenCode is
stopped when it passes it; the others report what they used only at the end, too late to stop.

### From a run to a pull request

A finished run that worked on a separate copy has **Create pull request**; with nothing to propose
it says why. A run already merged into its branch here is proposed to the main branch.
The window shows everything before it leaves the computer: the title (the first line of the
task), the description (task, answer of the last agent, results of the script steps, files,
cost), the target branch and the address of the remote. *Create* commits what the run left,
pushes its branch as `syqenza/<title>-<run>` (never with force, never touching your checkout)
and opens the request with `gh`. Without `gh`, or when it is not logged in, the branch is
pushed and you get a link to the filled-in form of GitHub, GitLab or Bitbucket. Run some steps
again and the button pushes the new commits to the same request.

The step **Pull request** does the same in the middle or at the end of a flow; its result
(`nodes.<key>.text`) is the address. It sends your code out without asking, so put an
**Approval** before it unless that is what you want.

```
GET  /api/flow-runs/{id}/pull-request          what would be sent (changes nothing)
POST /api/flow-runs/{id}/pull-request          {title, body, base, draft}; empty = as proposed
```

### Commits made by Syqenza

Every commit the app makes on your behalf is a **normal commit**, not `flow 3834d963 /
repair_tests`. An agent step gets a subject built from the flow, the step label and the agent
(`Ship it: Repair tests (Solo)`), a body with the changed files and the first line of the
agent's answer, and trailers so history stays greppable:

```
Ship it: Repair tests (Solo)

Files: backend/app/x.py, tests/test_x.py
The failing assertion is fixed.
Syqenza-Agent: Solo
Syqenza-Flow: Ship it
Syqenza-Node: repair_tests
Syqenza-Run: 3834d963
Co-authored-by: Syqenza (Solo) <syqenza@local>
```

Merge commits are deliberately different — a standard `Merge branch '…' into main (Ship it)`
with `Syqenza-Flow` / `Syqenza-Run`, never a step description. The **author** is the git user
of the repository (`git config user.name` / `user.email`), which the project form shows and
prefills; you can override it in **Projects → Edit → Git identity and commit messages**.
The **committer** is always `Syqenza <syqenza@local>`, and an agent step adds a
`Co-authored-by` trailer for the agent. There is no `orchestrator@local` identity.

Detection is just `git config user.name` and `git config user.email` run with that folder as
the working directory: git itself merges the repository's `.git/config`,
`~/.gitconfig` (or `$XDG_CONFIG_HOME/git/config`), `/etc/gitconfig` and any `includeIf`
files. **You do not need a `~/.git` folder** — you need a `user.name` and `user.email`
*somewhere* in git config, e.g.:

```
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
```

...or the same commands without `--global` inside the project's repository. A project
folder does need its own git repository (`.git`) for worktrees and merges to work.
The button only prefills the two override fields — leaving them empty means "read git
config at every commit", so the identity stays live if you change it later. Older
Syqenza versions committed with `-c user.name=orchestrator`, so a repo whose commits
all came from the app may genuinely have no `user.*` set; that is what the hint reports.

The same folded section of the project form holds an optional **commit message template**
with `{flow} {node} {agent} {run} {files} {summary}`; the trailers are always added.
Commit subjects are otherwise deterministic. If you want the model to word them, configure a
provider and model in **Settings → Helper model** and turn on **Write commit messages with
the helper** (off by default). That is one short helper call per step, cut off after 10 s;
an unconfigured helper, an error, a timeout or an empty reply falls back to the template,
so a commit never fails because of the model. When you type a title for a pull request,
that title is used verbatim for the commit.

```
GET  /api/projects/git-identity?path=/home/you/repo    {name, email} from git config
```

### Files for a run

The Run window of a flow and of a plan shows the files saved with the flow (**From the
flow**) and, when an agent of it has the *Attachments* capability, **Files for this run
(optional)** — *Add files* and *Add a folder* (structure kept; `.git`, `node_modules`,
`__pycache__` and `.venv` are left out; up to 500 files per run, 20 MB each). Files reach the
agents with *Attachments*, and script steps. There are two ways to hand them over:

* **Attach them to the run** — they are copied into a new folder of the working directory the
  step runs in (`uploads/<id>/…`, or the agent's attachments folder; the folder ignores itself
  in git) and named in the prompt with `[attachment] <path>` lines.
* **Put one into an input** — the file and folder buttons next to an input field upload it and
  write its path (`uploads/<id>/spec.md`) into the field, so `{{ inputs.spec }}` names it;
  several files become a JSON list. The copy is made for the same steps as above — a step of an
  agent without *Attachments* gets the path only.

Every batch gets a new folder, so nothing in the project is overwritten. Remote machines do not
receive run files. Files that would reach no agent are refused (400): no agent of the flow or
the plan has *Attachments*, or every step is remote. *After another flow* starts later, so it
takes no files. Over the API: `POST /api/run-files` (multipart `batch`, `file`, `path`), then
pass `"files": {"batch": …, "attach": [ids], "for_fields": [ids]}` to
`POST /api/flows/{id}/runs` or `POST /api/flow-chains/{id}/run`. Uploads that no run uses are
deleted after 24 hours.

**[[KEY]] values.** The Run window also lists, by agent and step, every `[[KEY]]` the steps
need (sub-flows included; see [variables](#agent-capabilities-variables-attachments-review-structured-output)),
prefilled with the values set on the steps. What you change applies to that run only
(`"vars": {"<flow id>:<step key>": {"KEY": "value"}}` in the same requests). A run that
misses a value does not start: **START** answers 400 and names the step and the keys; a run
started by a plan, a schedule, a webhook or another flow is recorded as failed, with the same
reason. A value built from step outputs (`{{ nodes.plan.output.pr }}`) can only be checked
when its step starts — an empty one fails that step.

**Run again from a node** — every executable node (agent, script, approval) has a
*Run again from here*, on the graph (hover the node) and in its timeline entry. That
node **and everything that depends on it** is reset to `pending` and runs a second time;
the steps above keep their results and are reused, so a mistake in step 3 does not cost
steps 1-2. Pressing it on the approval does not re-run the planning that fed it, and
pressing it on the last node re-runs only that node.
`POST /api/flow-runs/{id}/rerun` with `{"node_key": "…"}` does the same over the API; it
works on a finished, failed, cancelled or still running run (the nodes of the rerun set are
stopped first — their tasks and their turns — before their rows are cleared) and returns
the plan it applied: `{"node": …, "rerun": [keys…]}`.

**Finish without a step** — when a step at the end failed (say, the pull request could not be
opened) but the work before it is good, *Finish without this step* leaves it out of this run. The
run is then judged by its other steps: if nothing else failed it ends as succeeded and **Merge into**
appears. A step that has not started yet can be left out the same way (*Leave this step out* in its
menu), as long as no step after it still waits. *Run again from here* takes it back in. The flow
itself does not change. Over the API: `POST /api/flow-runs/{id}/leave-out` with `{"node_key": "…"}`.

**Retry** — a failed, cancelled or skipped step has a *Retry* button that does the same from
that node. *Retry* on the failed step's message in the chat re-runs that very turn instead,
in the same conversation, and the flow run reopens and carries on from it.

Component: `static/js/views/flow-diagram.js` (read-only), `.fd-*` styles in `style.css`.

## Definition versions: snapshots, diff, rollback

Every save of an agent or a flow definition that actually changes it appends a numbered
snapshot (`definition_versions`, `services/versions.py`): the whole definition as the API
stores it — prompts, engine settings, env-set attachments, the graph. History keeps only
the current version and every version a run was launched with (pinned while the run
exists) — an intermediate save that never ran is editing scaffolding, and is pruned when
the next version lands, so rollback always lands on a state that actually executed.
Dragging a node on the canvas is geometry, not a definition, and does
not burn a version — and never rewrites a pinned snapshot. Every path that changes a
definition records one: form saves, file attach/detach, rollback, a backup import, even
the cleanup that detaches archived agents from a deleted machine.

* **What ran then?** A flow run is stamped at creation with the flow version and the
  version of every agent its nodes use. The run executes the *snapshot* graph, and an
  agent node queues its turn against the snapshot agent — editing a prompt mid-run (or
  while a turn waits in the queue) cannot change the run under way. The run view draws
  the launched graph and offers the pinned versions: the **flow vN** chip in the header,
  **agent vN** at each agent step.
* **Compare.** The **Versions** window (🕘 on an agent card, **Versions** in the flow
  editor's toolbar and on flow cards) lists the snapshots; pick any two and compare —
  a leaf-by-leaf diff (flow nodes and edges are matched by key, so a moved node diffs
  as itself).
* **Rollback.** Applying an old version writes it as a *new* current version — history is
  never rewritten, and runs that already launched are untouched. A rollback whose
  pointers have died since (a machine unregistered, a project deleted) falls back to
  none instead of resurrecting them.
* **Refresh a finished run's agents.** A run whose agent changed since it launched
  marks that step *changed since*; stop the run first, then update the agent (per
  step, from the diagram, or *Update all agents*) to re-stamp it at the current
  definition — the diff is shown first. The graph, the flow version and turns
  already queued keep their pins; only the next rerun uses the new definition.

API: `GET /agents/{id}/versions`, `GET /agents/{id}/versions/{vid}`,
`GET /agents/{id}/versions/{vid}/diff?against={vid2}`,
`POST /agents/{id}/versions/{vid}/rollback` (the same four under `/flows/…`), and
`GET /flow-runs/{id}/definition` — what a run launched with, payloads included,
`POST /flow-runs/{id}/agents/{agent_id}/refresh` and
`POST /flow-runs/{id}/agents/refresh-all` — re-stamp a finished run's agents
at their current definitions (the `definition` entries flag `stale` agents).
Definitions saved before versioning existed get a *backfill* v1 the first time they are
listed or run. Chat turns follow the live agent; only flow nodes are pinned. Env sets
are referenced by id in a snapshot and resolved live at execution, so a rotated secret
takes effect everywhere at once.

## Triggers: cron schedules, webhooks, and "after another flow finishes"

A flow can start itself — **Triggers** (on a flow card, and in the editor's toolbar) opens
the trigger list:

* **cron** — a standard five-field expression (`minute hour day-of-month month day-of-week`)
  with `*`, ranges `a-b`, steps `*/n` and comma lists; `7` means Sunday. When both the
  day-of-month and day-of-week fields are restricted, the classic cron rule applies: the
  trigger fires when **either** matches. The scheduler ticks every 30 s in the background and
  never fires the same trigger twice within one minute; an invalid expression written straight
  into the database is logged and auto-disabled instead of killing the loop.
* **webhook** — `POST /hooks/{trigger_id}` (note: **outside** `/api` on purpose). The secret is
  shown exactly once at creation, like a machine secret; pass it in the
  `X-Trigger-Secret` header or as `?secret=`. The JSON body (e.g. the GitHub push payload)
  arrives under `inputs.payload`, so a node can use `{{ inputs.payload.ref }}`.
  Non-JSON bodies are accepted too — the hook still fires.
  **New secret** (in the trigger list, in **Schedule** under ⋯ of each webhook and on the trigger's
  page) replaces the secret: the URL
  stays, the old secret stops working at once. A trigger that stops being a webhook (a plan
  step switched to a cron or to *after another flow*) loses its secret, so its URL answers
  404; switched back to a webhook, it gets a new one. While its plan is switched off the hook
  answers 409 and starts nothing.
* **after another flow** (`kind: flow_run`) — **start this flow when a run of the flow you
  pick finishes**. You can say *any finished run*, *only when it succeeded* or *only when it
  failed* (a cancelled run counts as failed). The easiest way in is the **Run** dialog: pick
  *"When a run of another flow finishes…"*, choose the flow and the outcome, press START — the
  inputs you typed travel with the trigger, so the run that starts later sees them.
  The `[[KEY]]` values and files typed there do not travel with it (set them on the steps or
  the flow; the dialog warns about a value the later run would miss).
  This is a **trigger, not a lock**: the dependent flow can still be started by hand at any
  time, and while the watched flow has nothing running, the trigger simply **waits** for its
  next finished run — the dialog says which case you are in. When a watched flow's run ends,
  every matching trigger starts its own run; the new run's context keeps
  `upstream: {flow_id, flow_name, flow_run_id, status}`, and the run view shows
  *"after a run of «…»"* with a link to that upstream run.
  **One run starts one run.** A run can end more than once (a step is run again, or a failed one is left out); the trigger
  does not fire again for it, and its history says *not started again*. The one exception: the first start followed a failure
  and was cancelled, and the run then ended well. A run started by any trigger uses the branch set in its flow.

The page of a trigger (**Schedule**, click it) has its **history**: the last 200 times it fired,
how each run went, why one could not start, and the times it **missed** because the app was off
or the computer asleep. Missed times are counted up to 31 days back and shown in **Schedule** as
well. They are not made up for by themselves, since a run hours late may do harm: **Run now**
starts one. Cron reads the clock of the computer the app runs on.

Every kind merges the trigger's own `inputs` with the call's inputs and starts a normal flow run
(statuses, approvals — everything the same as pressing **Run**). Its runs work
on the copy and the branch that *Safe copy and merging* of the flow says, unless the trigger has
its own (`safe_copy`; `isolate: true` alone still gives every fired run a worktree). The run's context
records where it came from (`trigger.source`: `cron` / `hook` / `manual` / `flow_run`). The
**Fire** button in the modal runs a trigger immediately (authenticated like the rest of
`/api`). A run that misses a [`[[KEY]]` value](#files-for-a-run) is still recorded, as failed:
**Fire** and the webhook answer `"ok": false` with the reason (`error`) and the `flow_run_id`. Deleting the watched flow deletes the triggers that wait for it (they could never
fire again); deleting the dependent flow deletes its own triggers. A **backup carries the chain
too**: the export keeps `source_flow_id` / `source_outcome`, and an import remaps the watched
flow to the local one (by id, then by name) — so a `flow_run` trigger never lands pointing at a
flow that does not exist.

**Schedule** turns the whole schedule into a picture: **Flows → Schedule**, a page that
lists every trigger of every flow — for a cron the upcoming firing times, for a `flow_run`
trigger the flow it follows and the outcome it waits for — and picking one opens a
**read-only diagram of the scheduled network**: flow nodes coloured by their latest run,
arrows labelled with the outcome (*after Plan succeeded*), the next firing time on every
cron node, and a frame around every line a chain was drawn with. A plan appears there the way
it was drawn — the same places and arrow sides; plans whose drawings would overlap are moved
apart.

### Plans: a line of flows, drawn or listed

The UI calls a chain a **plan** (the API, the tables and the code keep `flow_chain` — same
row, older name). There are two ways to make one and they write the same thing.

**Schedule → + New plan** is the short way: name the plan, pick the flows top to bottom, say
what lets each one start (*after any finish*, *after success*, *after a failure*) and what
starts the head of the line (nothing — you press **Run** — a cron, or a webhook). No canvas
involved: `POST /api/flow-chains` with the steps in order. A plan whose head is a webhook
answers with its secret **once** (`webhook_secrets`, a map `trigger_id → secret`), because
only the hash is stored — that is the one moment it can be copied.

**Schedule → Edit** on a plan opens the canvas the flow editor uses, drawing *flows* instead
of steps (`#/planned/chains`). Drag a flow from the palette onto the canvas, drop it **on
another flow** to connect them, drop it on an empty spot to start a new plan. Every arrow is
a trigger: click it and say what starts the flow it leads into — *after the previous one
finished* (any run, only a success, only a failure), *on a cron*, or *on a webhook*. The
first flow of a plan has nothing before it, so its arrow is the start of the whole line.
Name the line in the bar (or on its strip), **Save** — the plan is stored as the flows in
order, each with the trigger that starts it (`flow_chains`, `api/routes/chains.py`). The
strip of a saved plan also carries **▶ Run**, so a line can be started where it was drawn.

The drawing schedules nothing by itself: **every arrow is an ordinary trigger**, the same one
the Triggers modal of that flow lists and the scheduler fires. That is what makes the canvas an
editor rather than a second schedule — set an arrow to a cron and the trigger of that step
becomes a cron (the Triggers modal says so, and the Schedule page shows the next firing);
delete the drawing and the triggers stay, because they are the schedule now. A plan can be
renamed, switched off or deleted from the list; the drawing carries the ports its arrows were
drawn through, so a line comes back the way it was drawn. What a chain can do *besides* being
a schedule — run as one unit, from the top — is the next section.

**Switching a plan off** stops everything its triggers would start by themselves: the cron does
not run, the webhook answers 409, a finished flow does not start the next one, and its arrows
leave the preview diagram. The triggers keep their own switch (they show as *plan off*), so
switching the plan on brings it all back. *Run* on the plan and *Fire* on a trigger still work,
a plan run already under way goes on, and a trigger that a switched-on plan uses as well keeps
firing.

**Inserting a flow**: drop it **on an arrow** `A → B` of a plan and it goes between the two.
Dragging a flow block already on the canvas onto an arrow does the same: a loose block joins
the plan between the two, and a block that already is a step of a plan (that one, or another)
moves there with its step — the line it leaves closes ranks behind it.
If `B` started *after the previous one*, the new flow now waits for what `B` waited for, and
`B` waits for the new flow (for its success, unless the arrow said *any run*). A cron or a
webhook stays with `B`, so its time and URL do not change; the new flow then follows `A` after
any run. As everywhere, the plan is stored on **Save**.

**Reordering a plan**: drop a flow on another one of the same plan, use ↑ / ↓ in the plan's
step list, or draw (or drag) an arrow between two of its flows. Dragging an arrow onto a
free flow takes that flow into the line. The arrows stay and the flows change
places — what starts each place (the outcome, a cron, a webhook) stays there, while each flow
keeps its own trigger (name, inputs, on/off). A webhook at the head of a line therefore gets
a different URL and a new secret, shown after **Save**: update whoever calls it. The old URL
stops working.

Endpoints:

```
GET|POST /api/flows/{flow_id}/triggers       list / create (kind: cron|webhook|flow_run)
PATCH|DELETE /api/triggers/{id}              update (schedule/enabled/inputs/source) / remove
POST /api/triggers/{id}/fire                 manual fire from the UI
POST /api/triggers/{id}/secret               webhook: replace the secret (shown once)
POST /hooks/{trigger_id}                     the hook (X-Trigger-Secret or ?secret=)
GET /api/planned-runs                        the Schedule page — every trigger, the chains
                                             and the graph the diagram draws
GET|POST /api/flow-chains                    list / make a plan (steps in order, each with
                                             its `position` and the arrow before it)
GET|PATCH|DELETE /api/flow-chains/{id}       read it / rename, switch, rewrite / delete the
                                             drawing (its triggers stay)
```

A **backup carries the chains** too: the export adds `flow_chains` after `triggers`, and an
import remaps every step to the local flow and trigger — a step whose flow or trigger did not
travel simply drops out of the line.

### Running a line: plan runs

A chain used to be only a *drawing*: it existed as a pile of ordinary triggers, so executing
the line meant waiting for its head to fire and then hoping every arrow did its job — with no
single place saying *how far did it get*. **▶ Run** on a plan in Schedule is the missing half:
the whole line runs as one unit, flow after flow, and you watch it as one thing
(`#/planned/runs/<id>`, live over `/ws/plan-runs/<id>`).

What the executor (`backend/app/flows/plans.py`) promises:

- **Order.** The flows run in the order of the line, one at a time; a step starts only after
  the previous one reached a final state.
- **Arrows.** The arrow into a step is its condition (`any` / `succeeded` / `failed` — the same
  `source_outcome` its trigger carries). When the flow before it finished in a way the arrow
  does not accept, the plan **stops** and the remaining steps are marked `skipped`, each saying
  which arrow held it: *“Build” finished failed and the arrow into “Publish” only continues
  on succeeded*.
- **Data.** Every step gets the plan's own `inputs` (what you typed in the Run dialog) and,
  from the second step on, `inputs.upstream` — the finished run of the previous flow:

  ```jinja
  Summarise: {{ inputs.upstream.result.nodes.review.structured.verdict }}
  The review said: {{ inputs.upstream.result.nodes.review.text }}
  ```

  Same shape as the run detail shows, cut to 2 000 characters of text per node.
- **Blocks.** Click a block to set, for its flow in this plan, what its Run window has: inputs,
  `[[KEY]]` values, files, *Safe copy and merging*, *Notifications*. What you leave is as in the
  flow. A block is the trigger that starts its flow, so this also holds when a cron, a webhook or
  the flow before it starts it. Two plans with the same arrow start the flow once while their
  blocks set the same, and once each when they differ.
- **One tree.** With *all flows share one separate copy* (the panel of the plan, or its Run
  window) the line gets a **single**
  worktree and every flow inside it works there — so the reviewing flow sees what the coding
  flow changed, and the plan is **one branch to merge** (the plan view has *Show the diff* and
  *Merge the branch*). Without it every flow works as its block or the flow itself says, and sees
  the changes of the one before only when that one merges into the branch it starts from; the
  editor warns when it would not. A step waits until the run before it has merged.
- **Cancel.** Stopping a plan cancels the flow that is in flight (its turns included) and the
  rest of the line never starts — nothing is left saying `running`.
- **Durability.** The step rows are written when the plan starts (a snapshot: editing the
  chain mid-run changes nothing about the run in flight) and the position lives in the
  database. Restart the app and the plan resumes where it was; the flow run in flight is picked
  up by the flow engine, the plan keeps waiting for it.

The verdict of a whole plan: **failed** when it stopped on a failure or the last flow that ran
did not succeed, **succeeded** when it got to the end — including the case where a middle flow
failed and an *on failure* arrow deliberately carried the line on to a recovery flow (the step
list still shows that failure).

**Where you leave the flows is where they come back.** Every step of a plan stores a
`position` — `{x, y}`, the same contract as a node of a flow — and the arrows store the sides
they pass through. So the canvas draws a saved plan exactly where it was arranged instead of
laying every line out again from the top left, in another browser or after a reload; a plan
never opened on the canvas, or one made with **+ New plan**, simply has no positions and the
canvas lays its line out itself (under everything else, left to right). Coordinates are
geometry: they change nothing about what runs.

**A plan run is not a second scheduler.** A chain that should fire on a cron keeps its
triggers, and those triggers work exactly as before; Run is what you press when you want the
line *now*, from the top. The two do not double each other: a flow run started by a plan
carries `context.plan_run_id`, and the flow engine skips the triggers of **that plan's own
chain** when such a run finishes (`services/triggers.plan_owned_triggers`) — while triggers
outside the chain are still fired, so a plan's flows feed whatever else waits for them.

```
POST /api/flow-chains/{id}/run               run the line now ({inputs, isolate}; isolate left out
                                             = as the plan says); 409 when
                                             the same chain is already in flight
GET  /api/plan-runs[?chain_id=&limit=]       the plans that ran, newest first
GET  /api/plan-runs/{id}                     one plan with its steps
POST /api/plan-runs/{id}/cancel              stop the flow in flight, skip the rest
GET  /api/plan-runs/{id}/diff                the plan's worktree as one patch
POST /api/plan-runs/{id}/merge               merge that branch into the repository
```

Two flows pointing at each other are refused **where they are drawn** — in the Triggers modal
and on the canvas of a plan alike (`services/triggers.would_cycle`): an arrow that would close a
loop is answered with the path (*One → Two → Three → One*), because such a pair used to be
accepted and then started each other forever.

The whole feature is dependency-free (a ~150-line cron parser in
`backend/app/services/triggers.py`); the scheduler is a task in the application lifespan,
next to the housekeeping loop.

## Remote machines: the secret is shown right away

After adding a machine (Machines → **+ New machine**) a window opens immediately with a
ready command `./run-worker.sh --url … --id … --secret orch_…`. The window used to be closed
instantly by the form-hiding logic, so the secret was lost and the machine only appeared
after a refresh. Now:

* the window with the secret stays open (also after clicking **Copy command**);
* the machine list below refreshes right away — after closing the window (even with **Esc**)
  the new machine is already there;
* the warning says plainly that closing the window means losing the secret for good;
* deleting a machine is not blocked by **archived** agents (they are detached automatically);
  only active agents block it.

## Approving individual tool calls (MCP bridge)

The permission preset answers "allowed / not allowed" roughly. If you want to decide
**per call**, enable **Approval bridge** for the agent (a checkbox in the agent form,
`claude` engine):

```
claude -p … --permission-prompt-tool mcp__orchestrator__request_approval --mcp-config <tmp>.json
```

What happens:

1. The CLI reaches a call that is not on the allowlist → it calls the MCP tool
   `request_approval` with the tool name, arguments and a reason.
2. `tools/mcp_approval.py` (a separate process, stdio, JSON-RPC 2.0) sends the request to the
   orchestrator: `POST /api/turns/{id}/approvals`.
3. A card shows up in the chat with the call and the buttons **Allow / Deny**
   (+ *remember for this session* — then the next identical calls go through without asking).
4. The bridge waits for the decision with a long poll (`/api/approvals/{id}/wait`) and answers
   the CLI: `{"behavior":"allow","updatedInput":{…}}` or
   `{"behavior":"deny","message":"…"}`.
5. No decision within `APPROVAL_TIMEOUT_S` (600 s by default) = **denial** — we never let a
   call through silently when the link is broken.

"Remember" rules land in the `approval_rules` table and apply to the *agent + session* pair;
**What I always allow** in the ⋯ menu of the chat lists them for the conversation and forgets them
one by one.

**Waiting in the open.** `GET /api/approvals/pending` collects everything still waiting on
a human — these tool calls *and* the approval gates of runs that are open — with the flow,
run or conversation each belongs to. The UI reads it at every level: the project page gets
an **Awaiting approval** section that decides straight from the page (Approve/Reject for
gates, Allow/Deny for tool calls, each with a jump to the run or chat, refreshing while
something waits), and the flows list, the runs list and the run header wear the same amber
*awaiting approval* chip next to the status, with a count.

## Outbound notifications

**Settings → Notifications** tells you in this browser and through any number of channels.

*Show notifications in this browser* tells you when something starts to wait while the app is open
in another tab. Browsers allow that only over https or on localhost; opened at
`http://<address in your network>`, the page shows two ways around it, with the commands filled in: an
exception in Chrome or Edge, and an SSH tunnel.

**Channels.** A channel is an address the app POSTs to. ntfy, Slack and Discord are recognised by the
address and get a message in their own format; anything else gets JSON
(`{kind, title, app, at, url, data}`). Each channel has a name, a switch, a test, and its last error.
A receiver that lets in only known senders (an ntfy server with access control, your own webhook) can get a token
(`Authorization: Bearer`), a login and password, or a header of its own; Slack and Discord have the token in the address.
Addresses and tokens are encrypted in the database; a saved token is never shown again, is used only for the server it was
given for and does not follow a redirect. `NOTIFY_WEBHOOK_URL` in `.env` is the only channel until a list
is saved in Settings. A failing receiver is logged, shown in Settings and swallowed: a notification never
breaks the run that triggered it. An answer of "too many messages" (429) is waited out once.

**What is told.** One rule has the same shape everywhere and each place stores only what it wants
different; the closest one wins: Settings → project → flow → plan → trigger → this run (a chat:
Settings → project → chat). Open it with **Notifications…** in the "⋯" menu, or in the Run window.

| Kind | When | Default |
|---|---|---|
| `approval.pending` | something waits for you: an approval step, a tool call, a clash, a cost limit | always, every channel |
| `flow.started`, `plan.started` | the first step really starts (not when it is queued) | off; suggested for *Start later* |
| `flow.finished`, `plan.finished` | the run ended: result, steps, time, cost, start of the error | on |
| `flow.ready_to_merge`, `plan.ready_to_merge` | as above, with changes to merge | with the one above |
| `step.update` | steps started or ended; those within a few seconds share a message | off |
| `chat.answered` | an answer in a chat is ready (never what it says) | off |
| `review.verdict` | a review agent gave its verdict | on |

A step can have its own setting in the flow editor (*More options*), which wins over the run. Sub-flows,
items of a list and flows of a plan send nothing of their own except questions: the whole is told once.

**Deciding from the phone.** The message about a decision links to a page made for that one
decision (`/a/…`): what is asked, the results of the steps before it, the files changed so
far, a note and two buttons. The page needs no app token, because the link is signed and *is*
the permission: whoever has it can answer that decision, and only that one. Opening the link
decides nothing, so link previews in chats are harmless. A channel without *Can answer from the message*
gets a link to the app instead; that is the default for a new Slack or Discord channel. An ntfy channel can also
carry the two buttons inside the message. The phone must reach the app: set
`SYQENZA_PUBLIC_URL` to such an address (a VPN such as Tailscale, or a proxy with https).

**Merging from the phone.** *Review & merge* opens the same kind of page with the changed files, the target
branch and a warning when that branch has moved. Nothing is ever left half merged: when the changes clash, or the
project folder has unsaved changes, the page says so and the merge waits for you at the computer.

## Resuming turns and housekeeping

* **Losing the link to a remote machine** — if the worker disappeared *before* it sent the
  first event, the orchestrator waits up to 25 s for it to come back and dispatches the turn
  **once more** (the transcript shows a warning "the machine came back — retrying the
  dispatch"). If events were already flowing, the turn ends as `failed` — we do not duplicate
  work that cannot be undone. You can also retry any turn by hand:
  `POST /api/turns/{id}/retry` or the **Try again** button under the answer.
* **Retry is a clean attempt** — the same prompt, chat and engine conversation; the previous
  attempt's events, verdict and cost figures are cleared from the turn (the raw log file of a
  turn run on this machine keeps both attempts).
* **Continuing after Stop** — the engine's conversation id is stored as soon as the CLI
  announces it, so the next message continues the same conversation. If the CLI no longer
  has that conversation (stopped before it was saved, or cleaned up by the CLI), the turn
  starts a new one once and says so in the transcript.
* **One copy per conversation** — the next turn goes on in the folder and on the branch of the
  turn before it, whose work is committed first, so the agent finds what it did and each turn
  still shows its own changes. A branch or fork of the chat gets a copy that starts from the turn
  it leaves. Once everything is merged, the copy moves on to the project's current commit; until
  then it does not see commits made in the project meanwhile. A remote machine still starts
  every turn from a fresh copy.
* **Merging a worktree** — merges everything the conversation has done on its branch so far. a finished turn with isolation shows **merge into repo**.
  The orchestrator first commits the agent's work on its branch, checks that the repository
  is clean and runs `git merge --no-ff`. Conflicts are not resolved automatically — you get
  the `git` message and the merge is aborted (`git merge --abort`).
* **Event retention** — `EVENT_RETENTION_DAYS` (30 by default, `0` = never delete) clears
  `run_events` older than N days and finished jobs older than 7 days. The cleanup runs once
  an hour in the background (the first one a minute after startup).

## Parallel work: limits and the queue

**Settings → Parallel work** holds three limits; changing them stops nothing that is running:

| Limit | Meaning | Default |
|---|---|---|
| Agents working at once (total) | chats and flow steps together (1–100) | `MAX_CONCURRENT_TURNS` (3) until saved |
| Agents per flow run | parallel steps of one run, its sub-flows included (0 = no limit) | no limit |
| Flow runs at once | further runs wait as `pending`, oldest first (0 = no limit) | no limit |

Work over a limit stays **queued** and starts when a place is free; a limit never fails a step.
The chat, the run timeline and the run header say what a waiting turn or run waits for. A run
paused at an approval still counts as running. Sub-flows never wait for the *flow runs* limit —
their parent already holds a place. A rerun of a finished run queues like a new one (*Retry* of
a single step's message in its chat does not).

The agent's **Chats working at once** setting (`concurrency_limit`, 1 by default) limits its chats
only: flow steps that share an agent run side by side under the limits above. A remote machine
takes as many jobs as its worker's `--max-concurrency`; the rest wait for it.

## Answers: Markdown and file links

Answers are rendered as Markdown: tables, nested and numbered lists, code blocks, quotes,
links. HTML in an answer is shown as text, and images are offered as links, never loaded.

In a chat, once a turn has finished, the file and folder paths it names that **exist** become
links. They open a viewer with line numbers (`path:42` jumps to the line), rendered or source
Markdown, images and folder listings, with *Copy path* and *Download*. Paths are looked up in
the turn's worktree, the working directory and the project root — also by their tail
(`cam/PENTESTY.md` finds `docs/cam/PENTESTY.md`); when several match, you choose. Files of
agents on a remote machine cannot be opened.

## Agent form: emoji, working directory, turn limit

* **Emoji from a picker** — the 📋 button next to the field opens a grid of ~70 emoji
  (categories: roles, tools, data, animals). You can still type your own characters.
* **Working directory from the browser** — the **📁 Choose…** button opens a panel with a list
  of directories (`GET /api/fs/browse`): shortcuts (home, application repository, data
  directory), going deeper, going back up, hidden directories on demand. Each directory shows
  whether it is a **git repository** (so worktree isolation will work) and whether writing is
  allowed. A double click on a directory selects it immediately.
* **Max turns: "unlimited"** — the checkbox zeroes the limit (`max_turns = 0`); the adapters
  then add no `--max-turns` to the CLI command and the queue forces no interruption after N
  turns.

## Files attached to agents and flows

Files picked from your computer can stay with an agent or with a flow, and are handed over
every time — no need to add them again for each run. An agent gets files only while it has the
*Attachments* capability.

* **On an agent** — *Attached files* in the agent form, shown with *Attachments* on (*Add
  files* / *Add a folder*). Every chat and every flow step of the agent gets them. With
  *Attachments* off the files stay saved but are not sent (the agent's card says *off*).
* **On a flow** — *Files of the flow* in the flow editor, under the description. Every run gets
  them — started by hand, by a plan, a schedule, a webhook or another flow — in the steps of
  agents with *Attachments* and in script steps; a sub-flow also gets the files of the flows
  that called it. The editor warns when no agent of the flow can take them.

The files are copied into the working directory (a worktree included) before each turn or
step: a flow's to `uploads/<id>/…` (or the agent's attachments folder), where they stay for
the next steps; an agent's own to `agent-files/<id>/…`, removed again when the turn ends. Both
folders have a `.gitignore` of their own, so the copies never appear in a diff and a merge
cannot commit them; a copy already there is left as it is. The prompt gets one
`[attachment] <path>` line per file (one per folder), and the transcript lists them as links.

Folders keep their structure (`.git`, `node_modules`, `__pycache__` and `.venv` are left out),
up to 500 files per agent or flow, 20 MB each. The files are stored in `data/agent-files/`; a
duplicated agent or flow shares them. An upload that nothing names any more is deleted by the
housekeeping once it is 7 days old. Agents on remote machines do not receive them — the
transcript says so.

Over the API: `POST /api/agent-files` (multipart `batch` — `att-` + 10 hex characters, `file`,
optional `path` inside a folder) returns a reference; put references in an agent's `files`
(`PATCH /api/agents/{id}/files` with `{"add": [...], "remove": [...]}` changes only those) or
in a flow's `files`. Files on a single step — from an earlier version, or a group saved with
them — move to the files of the flow.

## Agent capabilities: variables, attachments, review, structured output

Four optional behaviours live in the **Capabilities** block of the agent form and
compose freely — an agent may bind variables *and* accept files. Each switch is a
plain key of `agents.capabilities` (absent = off), so the prompts stay visible in
the turn and nothing is hidden in the engine layer.

* **`[[KEY]]` variables** — the prompts (the message or step, and the agent's own role and
  skill prompts) may contain `[[PR]]`-style placeholders; names may use any alphabet.
  The composer shows a **Variables** button with a live `vars 2/3 ✓/⚠` indicator and a
  session-scoped modal (`PATCH /api/sessions/{id}/vars`, a full replace). At queue
  time every key is substituted from the map and the *rendered* prompt is stored —
  retries and prompt edits see exactly what the engine saw. An unbound key refuses
  the turn with a 400 that lists the missing placeholders, instead of shipping the
  literal `[[PR]]` to the engine.
* **Attachments** — only an agent with this capability gets files at all: those of the
  composer, its own [attached files](#files-attached-to-agents-and-flows) and those of a flow
  or a run. With it on, the composer grows a paperclip (several
  files at once) and a folder button (a whole directory, structure kept; `.git`,
  `node_modules`, `__pycache__` and `.venv` are left out); a screenshot can also be pasted
  (Ctrl+V / Cmd+V) or files dropped onto the chat pane. Images show a thumbnail in the
  composer and in the transcript, and a turn consisting of attachments alone is allowed —
  the server supplies a default prompt. Files (≤ 20 MB each, up to 500
  per turn, multipart `POST /api/sessions/{id}/uploads` — plus a `path` field for a file of
  a directory) stage per session, ride the turn (`attachment_ids`) and are copied into the
  working directory — the agent's folder, created when missing — right before the engine
  starts (a worktree included). The prompt gets one line per file, or one per directory.
  A file that claims to be an image must carry the matching magic bytes (SVG is refused);
  staged uploads no turn ever claimed are deleted by the housekeeping once 24 hours old.
  Nothing is overwritten: a name already taken gets a `-1` suffix (a directory too, so it is
  never merged into an existing one). A folder or path that would escape the working
  directory is refused. Not available for agents on a remote machine.
* **PR review** — `review: {base}` computes `git diff base..HEAD` **at queue
  time** against the shared directory (the worktree created for the turn checks
  out the same commit, so the numbers hold), binds `[[DIFF]]` / `[[BASE]]` /
  `[[HEAD]]` — auto-injected as a `<diff>` section when the prompt never says
  `[[DIFF]]` — and appends instructions demanding a trailing JSON verdict. The
  parsed verdict lands as a `review_verdict` artifact on the turn and is pushed
  through the notification webhook (`review.verdict`) after the turn commits.
* **Structured output** — an agent-level JSON schema rides the turn as
  `output_schema`: Claude receives `--json-schema`, Codex a schema file (the
  engines that can enforce it do so natively; everyone else gets an instruction
  block). On a successful turn the answer is parsed (last JSON object, fenced
  block preferred), checked against a light subset of the schema and — when clean
  — merged into the session map, so the next turn binds `[[field]]`; the fields
  and any schema errors are kept as an `extract` artifact.

Both new columns (`agents.capabilities`, `sessions.vars`) are added by the
startup migration — run `./migrate.sh` once if you migrate by hand. Configuration
backup (`Settings → Backup`) carries `capabilities` with the agents.

**In a flow**, an agent node of a capable agent shows the same fields in its inspector as
*per-run overrides*: `[[KEY]]` values, right under *Prompt* (one field per placeholder of the
step's and the agent's prompts, appearing as you type; more can be added — values may contain
`{{ inputs.x }}`, so each run binds them from its payload; the [Run window](#files-for-a-run)
can set them for one run), and further down the attachments folder and the review base ref.
Empty keeps the agent's value; the node's
*Structured output* falls back to the agent's schema when the field is empty. The run
prepares its prompt with the same code as the chat — diff, binding, `{{ }}` render,
sections appended last — and an unbound `[[KEY]]` fails the node instead of shipping the
literal token.

## The agent's "thinking" visible live

A reasoning model (Claude with extended thinking, Codex with reasoning, and the demo engine
too) sends `reasoning` events. The chat shows them as a **🧠 block above the answer**:

* while the agent works the block is **open and pulsing** ("🧠 thinking · 115 chars · step 2"),
  so you can see the agent is not stuck;
* after the turn the last block stays open and the earlier ones can be expanded with a click;
* the blocks are independent of the answer text and the tool calls, so nothing gets mixed up.

Codex leaves raw reasoning out of its `--json` stream, so it is read from the thread's
rollout file (`$CODEX_HOME/sessions/…`) and placed before the output it preceded.

In `tools/demo_engine.py` the "thinking" is simulated, so you can see the effect without a
CLI.

## Remote machines (an agent on another computer)

Do you want an agent to run on a second computer (a different OS, a stronger GPU, other
logged-in CLIs)? You run a **worker** there — it connects to this application itself, so you
**open no ports** on the remote machine and it also works through NAT.

### How to hook it up

1. **Machines → + New machine** → a name.
2. Copy the command shown (the secret is visible **only once**) and run it on the remote
   machine:

   ```bash
   ./run-worker.sh --url http://192.168.0.10:8080 --id <id> --secret <secret>
   ```

3. The machine card turns **online** and shows the detected engines (`claude`, `codex`,
   `demo`) and the concurrency setting.
4. In the agent form pick **Where this agent runs → 🖥️ machine name**.
5. A flow needs nothing more — inside one graph you can combine local and remote agents;
   the flow state lives in the server's database.

The worker creates its own `.worker-venv` and installs `websockets`. It needs Python 3.11+
and the CLI of the engine you want to use.

### What the worker does with a job

* maps server paths onto local ones (`--path-map /srv/repo=/home/you/repo`, may be repeated),
* creates a **local git worktree** (the same isolation as for local turns) and works in it,
* starts the CLI process and streams the same normalized events as it does locally
  (`session.init`, `message.delta`, `tool.call`, `file.change`, …), so the UI and the
  WebSocket do not know where the turn runs,
* sends the result back: status, text, structured output, cost/tokens, the diff (`status` +
  patch), the stderr tail and the log; the worktree is removed after the turn
  (`--keep-worktrees` keeps it).

### Security

* The client secret is shown **once**; the database only keeps its SHA-256, compared in
  constant time.
* **Revoke** drops the connection immediately and invalidates the secret (the worker cannot
  come back without a new one). **Connect again** issues that new one and keeps the machine as it was.
* The worker has no access to the database or to the orchestrator API — it only receives the
  job payload.
* The agent sends to the machine **only** the variables from its env sets (secrets are
  decrypted on the server side); the orchestrator's own configuration never leaves the server.
* The process permissions on the remote machine follow from the agent's preset — use an
  account with minimal rights there if the machine is not yours.

### Deliberate limitations

* Work on the remote machine is **not** visible in the server's diffs beyond the patch that is
  sent — you merge where the repository lives.
* Losing the link during a turn: if the worker sent no event yet, the job is retried once it
  comes back (up to 25 s); once the work has started the turn ends as `failed` and you can
  retry it manually (`retry`).

## Environment variable library (secrets)

Instead of typing API keys into every agent, you keep them in named **sets** and attach them
to an agent. Tab **🔐 Environments**.

1. **+ New set** → e.g. "ACME client (staging)".
2. **+ variable** → `ANTHROPIC_API_KEY`, the value, kind *secret*.
3. In the agent form tick the sets in the **Environment variables (library)** section.

What happens underneath:

* the values are **encrypted** (Fernet; the key comes from `SYQENZA_SECRET_KEY` or a generated
  `data/secret.key` with `0600` permissions) — the database holds no plaintext secrets;
* a value saved with a key that is no longer there cannot be read: **Environments** marks it
  *enter it again*, and an agent that needs it starts with a warning in the chat. After
  you set `SYQENZA_SECRET_KEY`, values saved earlier are still read with `data/secret.key`;
* the API **never** returns a secret value — only a preview `••••abc`;
* on every run the agent process receives the variables as environment variables (it works
  through the remote runner too — the values are decrypted on the server side);
* the order of the sets matters: a later one overrides an earlier one;
* `turn.output` records **only the names** of the injected keys and sets (an audit without
  leaking values);
* the base environment is scrubbed: the agent receives no `APP_TOKEN`, `DATABASE_URL`,
  `SYQENZA_*`, `DATA_DIR` or other orchestrator configuration variables — unless you add them to
  a set yourself (the UI then shows ⚠ *reserved*).

A set can be attached to many agents and detached at any time. Deleting a set detaches it from
the agents but does not delete the turn history (the key names stay in the audit).

## Backup: the whole configuration as one JSON file

Tab **Backup**. Export writes one JSON document with the definitions — every section is a
checkbox with its count; Import reads a file back, previews what it carries and merges it in.

What travels: **projects, machines, environment sets, agents, commands, flows, triggers** —
with the files attached to the exported agents, flows and groups (inside the document,
base64), so it grows with them.
The history — chats, turns, runs, events — stays in the database (this is a configuration
backup, not a database dump).

**Import semantics**

* an entity matches a local one by **id** first, then by **name** (agents by slug);
* a match with `update` (the default) has its fields overwritten, with `skip` it stays;
  no match → the entity is inserted (its id preserved when it is free);
* every reference is remapped through the old → new id map — agent → project / machine /
  env set, command → machine, flow node → agent / command, trigger → flow — so importing
  into an instance that already knows some of the entities **merges**, never duplicates;
* a reference that resolves nowhere becomes NULL; the report says created / updated /
  skipped / failed per section, item errors included;
* an agent whose engine is missing on the target fails with a clear per-item error — the
  rest of the import proceeds.

**Secrets and machines**

* env values travel as plain text **only with the "Secret values" toggle on** — store the
  file like a password file; with it off, sets travel as keys only and the import keeps the
  values already in the target database;
* machines and webhook triggers travel as **secret hashes** — the worker keeps its own
  secret file and outside callers keep their own secret, so both keep working after an
  import;
* the document is versioned (`agent-orchestrator.transfer`, v1) — a foreign or newer file
  gets a clear 400, never a half-import.

```
GET  /api/transfer/sections                     sizes of every section
GET  /api/transfer/export?only=agents,flows&include_secrets=false
POST /api/transfer/import   {"document": …, "only": [...], "on_match": "update"|"skip"}
```

## Security — read this before the first "no questions" run

- The application runs **real commands** in your system with your permissions.
- The default presets are restricted (read only / editing in a directory + a command
  allowlist).
- The "no questions" preset (`autonomous` / `--yolo`) is **blocked** until you allow it in
  **Settings → Risky options** or set `ALLOW_YOLO=1`. Enable it only inside a container/VM.
- Allowing a risky option in the app takes a one-time code that the server writes in its terminal
  (in its log when it has none). Locally the API needs no token, so without the code an agent could
  lift its own limits with one request. Someone who can read that terminal or log can read the code.
- `APP_TOKEN`: when set, `/api` and the WS endpoints require the `X-App-Token` header
  (the UI asks for it in Settings). Without a token the application is open to the whole
  network — if you expose it beyond localhost, **always** set a token or an authenticating
  reverse proxy.
- Every chat works in an isolated worktree (a flow run only when you tick the box);
  you see the diff before the merge. A directory outside the configured paths is never run.
- All decisions (creating an agent, starting a flow, approving a gate) land in `audit_log`.
- **File links read your files.** `GET /api/turns/{id}/files` serves any file under the turn's
  worktree, working directory and project root — secrets such as `.env` included (symlinks
  that lead outside are refused). Whoever can call the API can read them: set `APP_TOKEN`.

## Switching to PostgreSQL

No code changes — just `DATABASE_URL`:

```bash
export DATABASE_URL=postgresql+asyncpg://orchestrator:password@localhost:5432/orchestrator
cd backend && python run.py
```

`asyncpg` is pinned in `backend/requirements.txt`, so `./init.sh` already brings it in. The
same migrator handles both databases — automatically on startup, or by hand with
`./migrate.sh` (the `schema_migrations` log table is `AUTOINCREMENT` on SQLite, `BIGSERIAL`
on PostgreSQL).

Or use the ready compose file:

```bash
docker compose up -d db
```

The models use portable types: UUID as `String(36)`, JSON with a `JSONB` variant, times as
`TIMESTAMPTZ` in UTC. Queries go through the ORM — there is no dialect-specific SQL. The job
queue works on both databases (`UPDATE … WHERE state='queued'`), and with many workers on
PostgreSQL it can be swapped for `FOR UPDATE SKIP LOCKED`.

## Architecture

```
browser (Jinja2 + hand-written JS, no build step)
   │  REST /api         │  WS /ws/turns, /ws/flows, /ws/global
FastAPI ─ dispatcher (queue in the DB, heartbeat, recovery, limits)
   │              └── flow supervisor (DAG, state in the DB)
engine adapters: claude | codex | demo  → argv + JSONL parser
   │
CLI subprocesses  →  git worktree per run
   │
SQLite (WAL) or PostgreSQL
```

Files worth knowing:

| Path | Role |
|---|---|
| `backend/app/runner.py` | the queue, job claiming, process launching, result classification, recovery |
| `backend/app/engines/claude.py`, `codex.py` | command building and stream parsers (pure functions, testable) |
| `backend/app/flows/engine.py` | DAG execution, node readiness, gates, flow diff |
| `backend/app/flows/templates.py` | Jinja2 in a sandbox + edge conditions |
| `backend/app/services/worktrees.py` | git worktree, diff, commit |
| `backend/app/services/handover.py` | what a flow step leaves for the next; work in the wrong folder |
| `backend/app/services/chat_worktrees.py` | one copy per conversation |
| `backend/app/services/transfer.py` | the JSON backup: export / import with reference remapping |
| `backend/app/api/routes/` | the whole REST API (one module per domain) |
| `backend/app/static/js/views/*.js` | views: agents, chat, flows, runs, settings, environments, machines, commands, backup |
| `backend/app/static/js/theme.js` | the light/dark/auto theme switch |

### How to add a new engine (e.g. Gemini CLI, aider, your own script)

1. Create `backend/app/engines/yours.py` with a class exposing `name`, `label`, `caps`,
   `build_command(req)`, `build_env(req)`, `parse_line(line, state)`.
2. Register it in `engines/registry.py` (one line in `_ENGINES`).
3. Write a parser test on two or three lines of real output (`backend/tests/test_engines.py`).

The rest of the application — the queue, the UI, the flows, the worktrees — needs no changes.

### API (overview)

```
GET  /api/system, /api/system/engines          environment and engine state
GET  /api/fs/browse?path=&show_hidden=         directory browser (working directory picker)
CRUD /api/projects, /api/agents, /api/flows
GET  /api/flows?project_id=<id>|global         a project's flows + global ones | global only
GET  /api/upcoming[?project_id=&limit=]        what starts by itself next, the nearest first
GET|PATCH /api/dashboard                       {"tiles": […]|null, "start_page"} — null = the default tiles
GET  /api/pins, /api/archive[?project_id=]     everything pinned / archived, newest first
POST /api/marks                                {"entity_type", "ids", "pinned"?, "archived"?} — the lists take ?archived=
POST /api/agents/{id}/duplicate, /api/flows/{id}/duplicate   a copy "Name (copy 00)"
POST /api/agents/{id}/smoke                    "does the CLI answer" test
GET  /api/sessions?origin=chat|flow|all        the chat list
POST /api/sessions/bulk-delete                 {"ids": […]} — stops their turns, then deletes
POST /api/sessions/{id}/turns                  a new turn (409 while the previous one runs)
GET  /api/turns/{id}/events?since=N            turn events (replay)
POST /api/turns/{id}/cancel                    SIGINT → SIGKILL after 8 s
POST /api/turns/{id}/retry                     a clean new attempt (reopens a failed flow step)
POST /api/turns/{id}/merge                     merge the worktree into the repo (git merge --no-ff)
POST /api/turns/{id}/approvals                 a request to approve a tool call
GET  /api/approvals?turn_id=&status=           the request list; /{id} and /{id}/wait (long poll)
POST /api/approvals/{id}/decide                allow|deny + note + remember
GET  /api/turns/{id}/diff|log                  the diff and the raw process log
POST /api/turns/{id}/files/resolve             {"paths": […]} — which named files exist
GET  /api/turns/{id}/files?path=, …/files/raw  one file or folder of the turn | download
POST /api/run-files, DELETE /api/run-files/{batch}   files for a flow or plan run
POST /api/agent-files                          store a file to attach to an agent or a flow
PATCH /api/agents/{id}/files                   {"add": [ref], "remove": [ref]}
PATCH /api/system/limits                       {"max_agents", "max_agents_per_flow", "max_flows"}
POST /api/flows/{id}/validate|runs             graph validation and start
POST /api/{flows,flow-chains}/{id}/run-form    what the Run window asks for: [[KEY]] values, files
GET|POST /api/env-sets                         the env library (values always masked)
POST /api/env-sets/{id}/vars, DELETE /api/env-vars/{id}
CRUD /api/commands                             the predefined-command library (machine per command)
GET|POST /api/node-groups, PATCH|DELETE /{id}  the group library (reusable pieces of a flow)
GET|POST /api/runners, POST /api/runners/{id}/revoke   remote machines (secret shown once)
POST /api/runners/{id}/restore                 a revoked machine again, with a new secret
WS   /ws/runner?id=…&secret=…                  the worker channel (job → event* → result)
POST /api/node-runs/{id}/approve|retry         gates; retry = run again from that node
POST /api/flow-runs/{id}/cancel|merge          stop a flow and merge its worktree
POST /api/flow-runs/{id}/rerun                 {"node_key": …} — run again from that node
POST /api/flow-runs/{id}/leave-out             {"node_key": …} — finish the run without that step
PATCH /api/flow-runs/{id}/mark-status           {"mark_status": …} — hand-set mark on a run
GET /api/flow-runs?status=…&latest=true         runs by state; `latest` = the newest one of every flow
GET /api/flow-runs/mark-status-counts           how many in-scope runs carry each mark
GET|POST /api/flows/{flow_id}/triggers         cron/webhook triggers (secret shown once)
PATCH|DELETE /api/triggers/{id}, POST …/fire   edit / delete / fire right now
POST /api/triggers/{id}/secret                 replace a webhook's secret (shown once)
POST /hooks/{trigger_id}                       the hook itself (X-Trigger-Secret, no APP_TOKEN)
GET  /api/transfer/export?only=&include_secrets  the configuration as one JSON document
GET  /api/transfer/sections                    section sizes for the export form
POST /api/transfer/import                      merge a document back (update | skip)
WS   /ws/turns/{id}?since=N, /ws/flows/{id}, /ws/global
```

## Tests

```bash
cd backend && python -m pytest tests -q         # parsers, templates, conditions, DAG, secrets,
                                                # the MCP bridge, worktree merge, turn resume,
                                                # the directory browser, "unlimited", thinking
                                                # blocks, predefined commands, provider secrets,
                                                # cron zones, the JSON backup round-trip
python scripts/e2e_smoke.py                     # the whole flow over HTTP (demo engine)
python tests/ui_smoke.py                        # Playwright: agent → chat → flow → gate → canvas
                                                # → environments → machines → themes
python tests/worker_smoke.py                    # remote machine E2E: hello → job → events → offline
python tests/commands_smoke.py                  # predefined commands E2E: library → machine → flow → guards
python tests/approval_smoke.py                  # bridge E2E: request → API decision → allow/deny → rule
python tests/drag_smoke.py                      # Playwright: dragging on the canvases (running app)
```

The Playwright scripts need `pip install -r requirements-ui.txt` and
`python -m playwright install chromium`. CI (`.github/workflows/ci.yml`) runs ruff and pytest,
the end-to-end smoke test and `drag_smoke.py` on every push to `main` and every pull request.

`tests/ui_smoke.py` also checks **emoji from the picker**, the **directory browser**, the
**"unlimited"** checkbox, the thinking block, the **run graph in the run details**
(nodes + click → timeline), the **machine secret shown right away** after creation, and both
**themes** (dark and light render, the choice is persisted). It saves screenshots into
`docs/screens/` and **stops on any JS console error** — the fastest way to catch UI
regressions.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| "Executable not found: claude" | the CLI is not in the `PATH` of the server process; pass the full path in the agent's `engine_opts.binary` or run the server as the same user that has the CLI |
| The agent finishes a turn immediately with an error | the CLI is not logged in (`claude login` / `codex login`) or a permission was rejected — check the "log" next to the turn |
| Codex cannot download packages | the "Edit + network" preset (`sandbox_workspace_write.network_access=true`) |
| No worktree isolation | the directory is not a git repository — `git init`, or disable isolation for the agent |
| `database is locked` | SQLite with many parallel turns; lower the total in **Settings → Parallel work** or move to PostgreSQL |
| A step or turn stays `queued` | a limit is reached or a machine is busy — the run or chat says which |
| A turn "hangs" after a restart | work that was cut off goes on by itself right after the start (after a crash of another computer on the same database: within about two minutes); if not, cancel it and send it again |

## Known gaps (next steps)

The full, prioritized roadmap lives in **[plans/roadmap.md](plans/roadmap.md)**. In short:

- **Remote machines**: no tunneling (the worker connects over `ws://`/`wss://` — on a public
  network use HTTPS behind a reverse proxy), no bounded file sync beyond the diff, and no
  server-side merge of a remote worktree (you merge where the repository lives).
- **The approval bridge** currently covers Claude Code (`--permission-prompt-tool`). Codex has
  no counterpart in `exec` mode — there the permission preset and the sandbox remain.
  The "remember" rule is per session; its rules are managed in the chat (⋯ → *What I always allow*),
  but the agent card does not count them yet.
- **Migrations**: `./migrate.sh` adds tables and columns but does not change types or drop
  columns — those changes are done by hand after a review (Alembic is not needed as long as
  the schema only grows).
- **Search** covers chat turns (FTS5 on SQLite, `ILIKE` on PostgreSQL), not a run's timeline;
  on PostgreSQL a `tsvector`/GIN index would replace the scan at larger scale.
- **Loops**: the editor draws no arrows back except conditional loops with `max_iterations`;
  a step repeats with *Repeat until this command passes*, and fan-out has an item cap. A plain
  "run this N times" *repeat* node is still open. A sub-flow that would lead back to its caller
  is refused. A finished turn's prompt cannot be changed in place, but **Regenerate** accepts
  an edited prompt on a new branch (the old answer stays): on Claude/Codex/OpenCode the branch
  forks the CLI session, other engines get a bounded transcript seed.
- **Missed cron windows** are written down and shown (see Firing history), never made up for;
  whether to offer an explicit catch-up action is still open.

Done and no longer gaps: CI (`ruff` + pytest + the two smoke jobs), firing history, an IANA
timezone per cron trigger, the fan-out item cap, encrypted provider keys, normal-looking agent
commits with a live git identity, engine-session forking on chat branches (`caps["fork"]`),
full-text search, sub-flows and approval-rule management.
