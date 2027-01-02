# Changelog

All notable changes to **Syqenza** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
The version reported by `GET /api/system` (and shown in **Settings → Environment**) is
`0.1.0`.

## [Unreleased]

### Added

- **Every flow of a plan has its own settings.** Click a block: inputs, `[[KEY]]` values, files, *Safe copy and merging* and
  *Notifications*, as in the Run window. What you do not change is as in the flow. It holds for a run of the plan and when the
  flow starts by itself. The plan chooses between that and one copy for all its flows, and warns when a flow
  would not see the changes of the one before.
- **Safe copy and merging in the settings of a flow.** The Run window, triggers and plans start from it.
- **Many notification channels.** Settings → Notifications takes any number of ntfy topics, Slack and Discord
  webhooks and plain addresses, each with a name, a switch, a test and its last error. The address saved so far becomes the
  first channel. A channel can have a token, a login and password, or a header of its own. Addresses and tokens are
  encrypted in the database.
- **Choose what is told and where.** The start and end of a run or a plan, the start and end of its steps, a ready answer
  in a chat: for everything in Settings, or for one project, flow, plan, trigger, run, chat or step. A section in the
  Run window, one in the settings of a flow, and **Notifications…** in the "⋯" menus. What waits for a decision is always sent.
- **Merge from the phone.** A finished run with changes sends *Review & merge*: a page with the changed files and one button.
  A clash leaves nothing half merged. An ntfy channel can carry *Approve* and *Reject* in the message itself.

### Changed

- **A plan tells about the start and the end of its flows** as each flow or its block says. Before, only the plan was told.
  Untick *When the flow ends* where you do not want it.

### Fixed

- **The next flow of a plan waits until the one before it has stored its result and merged.** It could start a moment too early.
- **A changed cost limit or branch of a flow counts as a change**, so leaving the editor no longer drops it.
- **A flow that waits for another one starts once per run.** When the same run ended again, after a failed step was left out or a
  step was run again, the trigger started a second run. New triggers now wait for success unless you pick another outcome.
- **A run started by a trigger uses the branch of its flow.** It started from whatever the project was on.
- **Drawings of drafted flows stay when Draft flow is switched off.** The chat showed the raw JSON and no way to
  save. The switch now decides only what is sent with the next message. A card also has **Show JSON** and, when it is
  the newest, **Change this draft**.
- **A draft with a new agent can be saved again.** The check before the save refused every new agent without
  a budget (*max_budget_usd: must be a number*).
- **Two-phase shows that it is on and does what it says.** A switched-on button looked the same as one under the
  mouse; it is now coloured and says *on* or *off*. It was described as meant for drafts over 7 steps, although it
  applies to every draft. A draft in one phase was told that large flows are made in two, so it could come
  back without tasks. Repairs of the shape are marked as such, switching Draft flow off no longer
  leaves a draft half made, and a shape left without its tasks has a button, **Write the tasks**.
- **What you ask for in Draft flow is really set.** The branch and the budget of a drafted flow were dropped on
  save, a *no step limit* became 40 in *Add step by description*, and after *Ask model to fix* the card forgot its
  project. A draft can no longer write over a value saved in a set of variables. The card now shows what each
  new agent gets: environments, effort, step limit, permissions, machine.
- **Steps after a repair loop wait until the loop is over.** When a check failed, the step after it was
  passed over at once, so a step joining several branches started without the branch still
  under repair, and everything after it ran twice. Now nothing leaves a loop before its last round.
  A loop also goes around at once, not only when the rest of the run is quiet or nobody is being asked.
  A step meant for every failed round (a message, say) therefore belongs inside the loop.
- **Inputs left empty no longer go unnoticed.** A flow started with an empty `{{ inputs.… }}` gave the agent
  a task with a gap, and it made something up. The Run window of a flow or a plan now names the empty
  inputs and their steps and asks first; the page of a run shows them too, however it was started.
- **Draft flow does not ask for what the conversation already settled.** Findings, plans and decisions are
  to be written into the tasks of the steps, not left as inputs nobody fills. After work that changes files
  a draft goes on only `on_success`; an `always` there is marked and sent along by *Ask model to fix*.
- **The Helper could cut a long file in a merge.** It was sent only the first 20,000 characters of each
  version and wrote the whole file anew, so saving its proposal in a longer file lost the rest. It now
  answers conflict by conflict and the lines around them stay as they are; a conflict too long to be
  sent is left to you, and says so.
- **The merge window is fast in big files.** Changes far apart made everything between them count as
  changed, thousands of lines were drawn, and every click drew them again (over a second in a file
  of 5,000 lines). Lines are now matched exactly and a click redraws only the conflict it is about.
- **A flow no longer waits forever for a step that has already ended.** On a busy computer a very
  quick step (a script, a decision) could finish before its start was saved. That save then put it
  back to "running", and the run, with the flow that had called it, never ended.
- **The next step of a flow has the work of the one before it.** An agent that wrote in the main
  checkout instead of its copy used to end as "succeeded" with nothing to hand on; now the step
  fails and names the files, and Claude Code cannot edit there at all. A refused commit, or commits
  on a branch the agent made itself, no longer count as done while the work is lost. Prompts
  name the step's folder and the commits and files of the earlier steps.
- **A chat finds what it did a turn earlier.** Every turn started in a new copy of the project,
  without the uncommitted work of the last one. A conversation now keeps one copy; branches
  and forks start from the turn they leave.

### Added

- **Work goes on after a restart.** Stopping the app used to end the agents at work as *cancelled* and the
  run as failed. Now they wait in the queue and, after the start, go on in the same conversation and
  the same folder. A script that was running starts again; before, the run waited for it forever.
  After a crash the engines left behind are stopped first, and nothing waits for the heartbeat.
- **Finish a run without its last step.** When only a step at the end failed, such as opening the pull
  request, *Finish without this step* on the run page leaves it out: the run ends as succeeded and its
  changes can be merged by hand. A step that has not started yet can be left out too.
- **Environments by name and effort for a drafted flow.** A new agent gets the sets named after its engine or
  itself (*Claude envs* for Claude Code): ticked on the draft card, in the agent form and in *Add step by
  description*, and yours to change. **Effort** next to the project, in the chat and on Home, sets the
  level of the whole flow. See [Draft flow](docs/howto/draft-flow.md).
- **A new Home.** One box asks an agent, drafts a flow from a description or runs a flow, with the
  Helper at hand to rewrite, extend or translate the text. Below it: what needs you, what runs now
  and at which step, what starts next, and the last chats and runs, where *Why?* has the Helper
  explain a failed one. *More you can do* leads to schedules, plans, machines and limits, and can be hidden.
  An empty installation shows the first steps and ready-made flows.
- **The Helper settles merge conflicts by purpose.** *Propose* knows the goal of the flow, the tasks of the
  steps that changed the file and the commits of both sides, writes one sentence why for each conflict,
  and asks you when the two sides exclude each other. *Explain* is formatted text. While the Helper
  works, here and on Home, you see what it does, for how long, and *Stop*.
- **Help explains how the app works**, not only how to set up engines: the Helper and what it sends, clashing
  changes, Draft flow, several agents on one step, automatic start and limits on money. Each says when it asks you
  and what it will not do, and opens from the window it is about. The guide (`lp/`) has chapters on Home and the
  Dashboard, on conflicts with an example, and on the Helper. The one on Draft flow shows how to talk first and
  draft then, how words become a graph, and how to get agents that work side by side.
- **Dashboard, a page you put together yourself** (Home → Dashboard). Tiles are dragged, resized,
  added and removed, also with the keyboard; it starts with a useful set and *Back to default* returns to it.
  It can be the page the app opens on. The layout travels in a backup.
- **Settings → Folders:** the folder for work outside of projects and the one for agents' separate
  copies can be changed in the app, at once and without a restart. What is saved there wins over
  `SYQENZA_GLOBAL_WORKDIR` and `SYQENZA_WORKTREES_DIR` in `.env`, and *Undo* returns to them. A folder
  for copies inside a git repository is refused. A backup leaves these settings out.
- **Settings → Risky options:** agents without limits (`ALLOW_YOLO`) and installing engines from the app
  (`ALLOW_LOCAL_INSTALL`) can be allowed without editing `.env`. Allowing one takes a one-time code
  that the server writes in its terminal, so an agent cannot do it with a request of its own, and the
  question names the agents that are let loose. Blocking is always one click.
- **Share a flow with somebody on your network** without LAN mode, a token or a restart. ⋯ → *Share…*
  makes a link for 5 to 60 minutes on a port of its own, which holds that one flow and closes once it
  has been fetched. The receiving Syqenza reads a link into the own network after you agree to that
  computer. The link this replaces carried `APP_TOKEN`, and with it access to the whole app.
- **All chats in parts.** *With agents*, *With models* and *From flow runs* are sections that fold
  with a click, each with its count, and stay the way they were left. A search looks into the
  folded ones too, while *Select → All* takes only the chats in sight.
- **Pinned and Archive as tiles or a list**, each remembering its own choice, like the other tabs.

### Changed

- **An agent's answer is easier to read.** All it did between two things it said is one folded line,
  *Thought, ran 11 commands, read 6 files*, that opens into its thinking and calls in plain words, with
  a mark on those that failed. While the agent works the line stays folded, one below it says what it
  thinks or runs now and for how long, the text is formatted as it comes, and an opened block stays open.
- **Moving in a long chat:** buttons for the previous and next message and for the newest, which says
  *New* when something came in below. Older drafts of a flow fold into one line.
- **Long chats with Claude open faster:** the empty `thinking_tokens` events, often half of all, are no
  longer stored, nor sent from older chats.
- **The card of a draft flow is short and readable.** Steps are one line each, in the order they run
  and in the groups of the diagram; a click opens the prompt, and a long list starts folded. Agents
  and commands have names instead of ids, and conditions read *if passed* instead of
  `nodes.check.output.passed == True`. The diagram shows the whole flow, opens in full screen and
  leads to a step with a click.
- **Refresh is in the top bar of every page**, in one place. It keeps what is not saved yet: a flow is
  saved first, the plan canvas asks, and a message being typed stays in its box.
- **The pin is always in sight** on tiles, in tables and in the list of chats: an outline to pin,
  filled to unpin. It used to show only on what was pinned already.
- **A run links to its flow** with the same quiet badge a flow has for the chat it came from.
- **Agents' git copies are made outside the repository** (`~/.syqenza/worktrees/<id>` in the default
  install, or `SYQENZA_WORKTREES_DIR`). Existing copies stay where they are and keep working.
- **Tags are quiet pastel pills** instead of solid blocks, readable in both themes whatever colour
  a tag has. Settings → Tags shows the tags in use with their bars and, apart from them, the ones
  not used yet. Beside them: a ring of what tags are on (flows, runs, chats…) and how many are in use.
- **Several tags can be deleted at once:** *Select* on the Tags page, and *Remove unused*, which
  spares a tag somebody put on something in the meantime.
- **Chat branches now fork the CLI session when the engine can.** `caps["fork"]` is checked
  at regenerate and *branch from here* time; the new `ChatBranch` carries the source
  `fork_from_engine_session_id`, the runner sends it as `--fork-session` (Claude),
  `codex exec fork` or `opencode run --fork`, and stores the branch's own session id after
  the first turn. A fork is armed only at the leaf of a branch — a CLI copy cannot truncate
  history — and engines without the cap keep the bounded `with_context_prefix` text seed.
  Branch summaries report `pending_cli_fork`, and the schema grows by one nullable column.
- **CI is live and the lint is clean.** `.github/workflows/ci.yml` (moved out of
  `workflows-todo`) runs ruff, pytest, the HTTP smoke test and the drag smoke test on pushes
  to `main` and pull requests; `ruff check .` now passes with zero findings, and the README's
  Known gaps and `plans/roadmap.md` describe the code as it is.
- **Provider API keys are encrypted at rest.** `ModelProvider.api_key` holds a Fernet token
  (`SYQENZA_SECRET_KEY` or `DATA_DIR/secret.key`), with plaintext fallback for rows written
  before this change. The API returns only a masked preview (`••••abc`), the edit form shows it
  as the placeholder, and an export carries the real key only with secret values on.
- **Each cron trigger has its own timezone.** An IANA name (e.g. `Europe/Warsaw`) is validated
  with `ZoneInfo`, offered in the Triggers modal and the Planned canvas, and used for the cron
  match, the next firing times, the missed windows and the firing-history bookkeeping. Blank
  keeps the computer's local time, so existing triggers do not move. The zone travels in
  backups and chain steps.
- **The window that asks before a delete is readable with many files.** What is left on the disk is
  in lists that fold, with the name first and its folder beside it. Only the lists scroll: the
  *Also delete from the disk* box stays in sight, says how much it removes, and the button
  changes with it.
- **Agent commits read like normal commits.** A step gets `flow: step (agent)` with the changed
  files, the first line of the answer and `Syqenza-Agent/Flow/Node/Run` trailers plus
  `Co-authored-by: Syqenza (<agent>) <syqenza@local>`; merges get a standard `Merge branch
  '…' into <target>` message. The author is the project's git-user override or the
  repository's `git config user.*` (read live, shown and prefilled in the project form), the
  committer is always `Syqenza <syqenza@local>` — no more `orchestrator@local`.
- **Optional helper-written commit subjects.** Settings → Helper model has an opt-in *Write
  commit messages with the helper* toggle; it only does anything with a provider and model
  configured, has a 10 s timeout and always falls back to the deterministic template.
  Projects also accept a `{flow} {node} {agent} {run} {files} {summary}` message template.

- **Help has a menu.** All topics are listed on the left of every page, the headings of the open
  one on the right, with the way back above the text and the previous and next topic below it.
- **A section of the sidebar opens on the page you left it on**, e.g. Library on *Prompts*.
  Clicking the section you are in goes to its first page.
- **A backup file is named `syqenza_backup-….json`** (it was `orchestrator-backup-…`).
- **One order in the top bar on every page.** What is open and how it stands is on the left: the
  name, a pin, *Read-only* (click to unlock) and, for a flow, *Ready to run*, *Not saved yet* or
  its problems. Actions are on the right, and after a line the tools of the app: search, pinned,
  help. *Refresh* is the same icon everywhere, a read-only flow has no *Save*, the five ways to
  arrange steps share one entry of the ⋯ menu, and the light/dark switch moved to the bottom of
  the sidebar.
- **Diffs are coloured like in a code review tool.** The changes of a run, a chat turn, a plan and
  a step done by several agents show one block per file with line numbers, green and red lines and
  the changed words marked. The summary after a merge is coloured too.
- **Autolayout makes a drafted flow readable.** A new arrangement, used by the preview in chat,
  stored when the draft is saved as a flow, and offered as *Autolayout* in the menus of the flow
  editor (the former one stays as *Tidy up*). Groups never overlap, parallel ones stand side by
  side, steps follow the order they run in, and arrows go round the cards. Arrows into a step
  nearly everything leads to are fainter. The preview opens at a readable zoom; *fit* shows it all.
- **The Engines card in Settings is a short list:** what is on this computer, what is not
  installed, and what is always there. A row opens to show the path and abilities. *Install* shows
  the exact command first and asks for a version there; a failure says why under the engine. When
  installing from the app is off, the button gives the command to copy instead of being greyed out.
- **The Pinned button stands next to Help** in the top bar.
- **Landing page and guide:** the install commands come in one console with a choice of Linux,
  macOS or Windows, and the guide shows how to install an engine from the app.
- **A simpler interface.** The sidebar went from seventeen entries to five sections — Home,
  Chats, Flows, Library, Settings — with their pages as tabs; every old link still works.
  **Home** starts a chat from one box and shows what needs approval and what runs. **Ctrl+K**
  goes to any page, flow, agent or chat. All lists share one bar, clickable cards, one main
  action and a ⋯ menu; checkboxes appear only after *Select*. Inside a project the lists also
  show the global items it can use. Agent, flow and model chats live in one list. Forms open
  with the few needed fields and fold the rest, saying what differs from the default. The
  flow editor checks the flow by itself and says whether it can run. The same things have the
  same names everywhere (*needs approval*, *done*, *step*, *chat*), and the first-run tour has
  six cards instead of sixteen.
- **The page of a run fits one screen.** The diagram and the list of steps stand side by side;
  a step is one line and opens in place with its answer, so a run of fifteen steps no longer
  scrolls away. The side panel can be widened, or shrunk to a strip of icons with a dot for the
  state of each step. Locked, the strip stays folded when a step is clicked.
- **Flow editor:** the name, project, tags and files of a flow moved to a panel behind
  *Settings*; the prompt of a step fills the panel, opens in a large window, and *Insert* puts
  the result of another step into it. The panel can be widened.
- **Environments** are tiles, four in a row on a wide screen, with their variables on them. A set
  folds in both layouts, and in the list a click on a variable opens it too.
- **Tags** show a chart of what each tag is used on; the table is one click away.
- **Backup** picks the sections as tiles, takes a file dropped on the page, and asks before a
  download only when the file will hold readable secrets.
- **The icon of an agent** is a button showing the icon itself, with some 160 icons in groups and
  a search in English and Polish.
- Chats *from flow runs* fold all at once, and the list remembers what was folded.
- The **Runs** list filters by one flow at a time (it used to take several).
- **Approve** and **Try again** on the page of a run act at once, without a second question.

### Fixed

- **A failed step no longer starts the repair of a later loop.** An *always* arrow led out of a
  step that was skipped, and a decision that was skipped or failed took its `default` arrow as if
  no case had matched. Nothing leads out of a skipped step now, and `default` needs a decision
  that finished.
- **A loop passed over while an earlier one repairs runs afterwards.** When the tests passed after
  the repair, the steps behind them stayed skipped and the run ended as *succeeded* without them.
- `./run.sh` without options no longer stops with *unbound variable* on the bash that macOS ships,
  and `./init.sh --insert-demo` no longer waits 20 seconds for a wrong address.
- **A step inside a loop waits for the one before it even when it also has an arrow from
  outside the loop.** *Plan → review* next to *implement → review* let the review start together
  with the implementation, and then once more after it.
- **A run with a loop no longer goes around twice when nothing asked for it.** When the check
  passed at the first try, the repair step was skipped, but the moment it was skipped counted as
  a new result. If the arrow back from it was `always` or an expression, the finished run
  started its steps again. Now only a step that really started again begins another round. A step
  that waits for the first of several branches is also not repeated when a slower branch
  finishes later.
- **Environment variables an agent did not get.** A value that cannot be read, because the
  encryption key is another one, is marked in Environments and named in the chat; it was left
  out without a word before. Values saved before `SYQENZA_SECRET_KEY` was set stay readable.
- Editing a variable that is not a secret shows its value instead of dots. Editing a secret no
  longer turns it into a plain variable.
- *Create pull request* and *Merge into* find the repository and the separate copy of a run after
  their folders were moved or renamed, and say what is wrong instead of an internal error.
- **Create pull request** was missing on runs made by an older version, when the agents had
  committed their work. A run already merged into its branch is proposed to the main branch.
- *New chat* with the list set to **With models** asks for a provider and a model, not for an
  agent. Without any agent it no longer refuses when there is a provider.
- With SQLite, times were shown shifted by your offset from UTC, and a step that had just
  started showed an hour of work.
- *Schedule* showed the next start of a cron trigger by UTC, while it fired by local time.
- One trigger that failed to fire no longer holds back the others due at the same minute.
- Deleting or stopping a run missed the answers of a step that was run again.
- A step working on its own copy let the next steps start before its changes were merged into
  the run, and an app restart at that moment left the changes out.
- The cost of an answer from another machine was missing from the total of its chat.
- A run in which every step worked on its own copy showed no changes at the end, because the steps
  had already committed them. Changes are now counted from where the copy of the run began.
- A step waiting because its changes clash with the run could be approved from Home, which left the
  changes out. It now offers *Resolve*, and the API refuses to approve it.
- A flow last run long ago was shown as *never run* once other flows had fifty newer runs.
- `GET /api/search?project_id=…` always answered with an empty list.
- The list of tags was cut off by the window it was in; a submenu near the edge covered its menu;
  the tabs of a section showed a scroll bar.
- The dates under the chart in *Analytics* overlapped at both ends and stood unevenly.
- A click on a top bar button right after a page opened was lost while its data was loading.

### Added

- **A flow and the chat it was made in lead to each other.** A flow saved from a draft or made
  with *Make a flow from this chat* shows *From a chat* next to its name; the chat shows its flows
  at the top. Flows made before this change have no link.
- **Sharing on your LAN.** `SYQENZA_LAN=1` (default `0`) binds `0.0.0.0` unless an
  explicit `APP_HOST` is set, forces `APP_TOKEN` (generated into `.env` and logged
  when empty), and pairs with `SYQENZA_PUBLIC_URL` — the address links for other
  machines are built from, with a warning when it is left empty. In LAN mode a
  flow's ⋯ and editor menus gain **Share…**: a read-only link
  `http://<address you opened the page with>[:port]/api/flows/<id>/share?token=<APP_TOKEN>`
  with a **Copy link** button, warned as carrying the whole instance's token. The
  gallery accepts `http://` and private-network links only in LAN mode, so a flow
  can be imported from another machine on the network (reviewed with **Look**,
  added only on **Add flow**). `./run.sh` shows `SYQENZA_PUBLIC_URL` in its start
  banner in LAN mode, and the worker command shown when a machine is added uses
  the configured `APP_PORT` instead of a hardcoded 8080.
- **Pinned is now one click away from every page**, via a pin button in the top bar.
- **Browser notifications from another computer**: when the browser blocks them, Settings shows
  how to allow them, with an exception in Chrome or Edge or an SSH tunnel.
- **The history of a trigger**: when it fired, how each run went and which times it missed
  because the app was off. *Run now* on the same page.
- "Repeat for each" has a limit of items, 100 unless the step says otherwise. A longer list
  starts nothing.
- **Ready-made flows.** A gallery to start from, flows opened from a link or a file, and *Save
  as a file* to share yours. Every command is shown, risky ones marked, before a flow is added.
- **Several agents on one step.** Up to four agents do the same step at the same time, each on
  its own copy. The check drops the weak results and you choose the best one.
- **Make a flow from this chat.** In the menu of a chat: its messages become the steps and the
  tests the agent ran become the check of the last one.
- **Repeat until it works.** Give an agent step a command, such as the tests: while it fails
  the agent gets its output and fixes the work, up to a number of tries you set.
- **Limits on money.** A limit for the month and for one run (or its own for a flow). At a
  limit new work waits and you are asked whether to go on — in the app or from the phone.
  Engines that report only tokens get a price in *Settings → Spending*. The run page shows
  what the run cost. The budget of an agent now also stops OpenCode, not only Claude Code.
- **From a run to a pull request.** *Create pull request* on the page of a run pushes its branch and
  opens the request with the task, the last answer, the checks, the files and the cost; you see
  and edit all of it first. A new step, *Pull request*, does the same inside a flow. It uses `gh`;
  without it the branch is pushed and you get a link to the form on GitHub, GitLab or Bitbucket.
- **Decide from your phone.** Everything that waits for you — an approval step of a flow (it sent
  no notification before), a tool call, a clash of changes — is announced with a signed link to a
  page with that one decision: what is asked, the results so far, *Approve* and *Reject*. The
  address is set in **Settings → Notifications**, with a test button; ntfy, Slack and Discord get
  messages in their own format. The same card turns on notifications in the browser.
- **Pin anything.** Chats, single messages, flows, runs, plans, agents, projects, prompts, commands,
  groups, machines, environments and providers have *Pin* in their ⋯ menu. Pinned things come first
  in their lists and are collected in **Home → Pinned**. Pinned chats and messages also stay on top
  of the list in **Chats**, whichever chat is open; a click goes to the very message. Pins live in the
  database, so every browser shows the same ones (`GET /api/pins`, `POST /api/marks`).
- **Archive anything** but a message, one by one or after *Select*. It leaves the lists and the pickers,
  keeps working where it is already used, and comes back whole from **Home → Archive**
  (`GET /api/archive`; every list takes `archived=true|false`). What still runs or starts by itself is
  refused, with the reason. This replaces the archive of agents at the bottom of their page.
- **A disconnected machine can be connected again**: it gets a new secret and keeps its name, tags,
  agents and commands (`POST /api/runners/{id}/restore`).
- **Flows and runs can be filtered by status.** `GET /api/flow-runs` takes `status` (repeatable) and
  `latest=true`, which answers with the newest run of every flow.
- **Remote engines install with the vendor's own installer script — and you can watch
  it.** `Install` on a machine used to run `nash install <package>` (an npm-style
  package manager that does not exist); it now runs the CLI's official installer,
  exactly as the Help pages document it: `curl -fsSL
  https://chatgpt.com/codex/install.sh | sh`, `…/claude.ai/install.sh | bash`,
  `…/gh.io/copilot-install | bash`, `…/opencode.ai/v2/install | bash`, the Qwen
  standalone installer — and `npm` **only** for Gemini CLI, which Google publishes
  as an npm package (or a brew formula) and nothing else. The recipe lives in
  `engines/registry.py` and stays the single source of truth: the server resolves
  the finished command (version pinning per installer — `bash -s -- 1.2.3`,
  `sh -s -- --release 0.40.0`, `VERSION=1.0.0 bash`, `--version 0.33.1`) and the
  worker executes it verbatim, so it can never invent a package name or a URL. The
  confirmation window shows the command before it runs, and the panel streams the
  installer's own output line by line while it works (`phase=output`, ANSI stripped,
  capped per engine) — an install is no longer a spinner and a wait. A CLI that lands
  outside the worker's frozen PATH (`~/.local/bin`, `~/.opencode/bin`) is found and
  its directory put in front of PATH, and the worker re-announces its capabilities
  afterwards, so the engines table stops showing ✗ for something that is now
  installed. `WORKER_VERSION` **1.8** — update `run-worker.sh` on every machine; an
  older worker is refused with a 409 that says so instead of failing with
  "unsupported install manager".

- **Hand-set marks on runs.** Each run now carries a manual `mark_status`
  (`not-run` | `in-progress` | `running` | `done` | `failed`), separate from
  the execution `status` the engine owns. It is set from a picker in the runs
  list or on the run's page (`PATCH /flow-runs/{id}/mark-status`), defaults to
  `not-run` (including rows written before the column existed), and the list
  can be narrowed to one mark with the counted Status chips
  (`GET /flow-runs?mark_status=…`, `GET /flow-runs/mark-status-counts`).

- **Refreshing a finished run's agents** (`plans/refresh-run-agents.md`). A run
  whose agent changed since it launched marks the step *changed since*; on a
  finished run, each stale agent (or all of them at once) can be re-stamped at
  its current definition after confirming the diff — the graph, the flow version
  and already-queued turns keep their pins, so only the next rerun picks up the
  new definition. `POST /flow-runs/{id}/agents/{agent_id}/refresh` and
  `POST /flow-runs/{id}/agents/refresh-all`, terminal runs only.

- **Screenshot attachments in session chat** (`plans/chat-screenshot-attachments.md`).
  With *Attachments* on, a screenshot can be pasted (Ctrl+V / Cmd+V) or files dropped
  onto the chat pane; images show thumbnails in the composer and in the transcript
  (queued turns keep them after a reload via an images-only staged-preview endpoint),
  and a turn of attachments alone gets a default prompt from the server. Uploads that
  claim to be images must carry the matching magic bytes (SVG refused), and staged
  uploads no turn ever claimed are purged by the housekeeping after 24 hours.

- **How to: running the agent engines locally** (`plans/howto-local-engines.md`).
  A new **System → Help** view renders the recipes in `docs/howto/` — one
  page per engine (Claude Code, Codex, Copilot, Qwen Code, OpenCode,
  Gemini CLI), plus principles and an LLM Router gateway setup — each with
  a verdict ("Local", "Local via gateway", "Hybrid only") and a "prove it"
  checklist. The docs are the single source of truth: the front-end fetches
  them through new allowlisted `GET /api/howto` endpoints and renders them
  with the existing Markdown renderer, so editing a `.md` file changes the
  UI without a code change. The nav gains a **System** group (Help, Backup,
  Settings); Runtime keeps Machines, Environments, Providers. Every recipe
  was verified against the vendor's docs (and the installed CLIs where
  present) on 2026-12-25 — the verification matrix is kept as
  `docs/howto/VERIFICATION.md`.

- **Draft-flow quality pass** (`plans/draft-flow-improvement.md`). The draft
  card now previews the exact diagram layout that will be saved (layered,
  serpentine or autolayout, chosen by shape) with L4 metrics, blocks the
  save on deterministic validation (schema, references, graph rules and
  condition syntax — mirrored in Python and JS), reports dropped
  nodes/edges instead of hiding them, and sends every save through
  `POST /flow-draft/apply` even without definitions. Blocking problems can
  be sent back to the model as a structured repair round (max 3, the best
  draft so far is marked), "Tidy" transforms are validated before they
  apply and stay one-click undoable, and saves log layout/quality
  telemetry (`flow_draft.applied`) without prompt text. A 17-draft corpus
  (`backend/tests/fixtures/drafts/`) pins validation and layout baselines.

- **Auto-merge of a finished run into its target branch.** The Run dialog
  gains *Merge into the target branch when the run succeeds* (implies
  isolation, requires a target branch). A succeeded run then commits its
  worktree and merges into the target — but only under strict gates: the
  repository must be on the target branch and clean, and the target tip must
  not have moved since the run forked. Refusals land as `merge_error` in the
  run context and the worktree is kept for a manual merge; merges areZob
  serialized per repository.

- **Per-agent worktree isolation in flow runs.** The Run dialog gains
  *Isolate each agent node in its own worktree* (which forces whole-run
  isolation), and every agent node in the canvas gains a *Worktree* setting
  — Inherit / Own worktree / Share the run's worktree. An isolated node forks
  from the run worktree's current HEAD, and its changes are merged back into
  the run's worktree before the node counts as succeeded, so downstream nodes
  still see them. Integrations are serialized per run; a conflict fails the
  node and keeps its worktree for inspection instead of silently sharing the
  directory.

- **Target branch for a flow run.** A flow now has a default *target branch*
  (Flow details), and the Run dialog may override it per run. An isolated run
  forks its worktree from that branch's tip (recorded as `base_commit` in the
  run context) instead of whatever `HEAD` happens to be, and the one-click
  merge refuses to run unless the repository is checked out on the target
  branch — changes can no longer land on the wrong branch by accident. A
  non-existent target branch is reported in the run context instead of
  silently falling back to the shared directory.

- **Double-click a flow node in the Planned network to open its latest
  run.** The scheduled-network diagram reuses the run preview's
  double-click handling: a double-click on a flow that has run navigates
  to that run's preview (`#/runs/<id>`), and on a flow that has not run
  yet to its editor instead. Single-click picking, pan and zoom are
  unchanged; the `node_runs` payload now carries the run id the
  navigation needs.

- **Double-click an agent node in a run preview to open it in the flow
  editor.** The run's diagram keeps its single-click, pan and zoom behaviour;
  a double-click on an agent step navigates to the source flow and centres
  and pulses that agent's node (matched by node key, falling back to
  `agent_id`), clearing the highlight after a few seconds or the next
  interaction. Double-clicking a non-agent node, or a node whose flow is
  gone, shows a hint instead of navigating away.

- **Add-step-by-description understands every canvas kind.** Right-clicking
  the canvas, a node ("after/before this…") or an arrow ("insert here…")
  now opens one copilot modal that can propose any step — an existing or a
  new specialized agent, a catalog/inline/new script command, a decision
  (with cases), an approval, a note, a sub-flow or a fan-out — instead of
  only agent/script. The kind can be locked in the modal (Auto infers it
  from Polish/English wording), catalog entries are referenced by ID, and
  the flow's nodes, edges, inputs and the insertion point travel with the
  request so prompts and decision cases cite real node keys. Nothing is
  written while the model streams: the proposal is previewed with its
  rationale, warnings and alternatives, every field stays editable, and
  only the confirmed step reaches the new transactional
  `POST /api/copilot/add-step/apply`, which resolves or creates (deduped by
  name in scope) the agent/command definition behind it — no more orphan
  definitions, first-agent/demo-engine fallbacks or `git status` stand-ins.
  The canvas menu also gained the missing **Add decision** entry.
  Copilot never proposes a revoked runner: the draft/add-step catalogs no
  longer list revoked machines at all, offline ones are labelled (and used
  only when named), the proposal normalizer drops revoked/unknown runner
  picks to the local machine with a warning, and the apply endpoints refuse
  or downgrade them — the preview also gained a Machine field offering only
  machines that can still run.

- **Four more CLI engines: Copilot CLI, Qwen Code, OpenCode and Gemini CLI.**
  Agents can now pick these engines next to Claude Code, Codex, Custom and
  Demo — they appear in the engine dropdown, the Settings → CLI engines card
  (probed on PATH with a login hint when their config folder is missing) and
  every flow node. Each adapter launches the CLI headless in the session's
  working directory, streams its JSONL events into the usual chat/run view
  (text, thinking, tool calls and results) and resumes the same conversation
  on the next turn. Permissions follow the same rule as Codex — there is no
  mid-turn approval popup for these CLIs, so the preset is baked into the
  launch: `readonly` maps to each CLI's plan/deny mode wherever one exists
  (Gemini/Qwen `plan`, Copilot `--deny-tool`), editable presets run with the
  CLI's unattended approvals (Gemini/Qwen `yolo`, Copilot `--allow-all-tools`
  plus the `--assisted-approval` safety review for safe-edit/network,
  OpenCode `--auto`; `autonomous`/dangerous skips even the review). Effort
  passes through to OpenCode as `--variant`; the other three CLIs decide
  themselves. OpenCode also reports per-step token usage and USD cost.
  Install: `npm i -g @github/copilot`, `npm i -g @qwen-code/qwen-code`,
  `npm i -g opencode-ai` (or the curl installer), `npm i -g @google/gemini-cli`.

- **Model providers + provider chats.** A new **Providers** item in the Runtime
  menu manages LLM endpoints chats talk to directly (no agent, no CLI runner):
  **Ollama** (`http://host:11434`) and **OpenAI-compatible** (any API speaking the
  OpenAI chat format — `/v1` is added for you), each with a host and an optional
  API key. No provider is created by default — the list starts empty.
  **Test connection** (on the card and inside the add/edit form, before saving)
  fetches the model list from the host; **Models** shows it, and each card
  probes its host and paints an online/offline pill. The view toggles between
  tiles and a list like Agents — name filter, checkboxes, bulk delete — and
  the Models list also picks the provider's **default model**, preselected
  when a new chat is created with that provider. Inside **Sessions**, a new
  **Chats** tab lists conversations with a bare model of a provider — global or
  in the current project, exactly like agent sessions — including the
  multi-select bulk delete. Creating one fetches the
  provider's models to pick from; replies stream token-by-token (SSE) and every
  message persists, so the transcript survives a reload. The provider and model
  can be switched mid-chat from the pane header, which also edits the title and
  system prompt. Deleting a provider deletes its chats with it. HTTP is
  stdlib-only, so no new dependency. The chat uses the same centered 840px
  column as agent sessions, with the provider/model pickers in the composer
  bar next to Send; a reasoning model's thinking streams live into a
  collapsible block above the reply and stays embedded in the persisted
  message, like a session turn's reasoning. Providers carry their own request
  timeout on top of the Settings-wide default (30s — slow reasoning models no
  longer trip a 10s wall), and chats a reasoning-effort picker next to the
  model. Replies regenerate into switchable variants (the ‹ n/m › pager, like
  session branches) and every message can be copied or deleted — this message
  only, or this and later, like session turns. The add/edit provider form also
  fetches the host's models to pick the default right there. Deleting an
  answer removes only that variant (siblings stay switchable; the earliest
  survivor becomes the new root) and "this and later" rewinds by
  conversation slot rather than row creation time, so a late-regenerated
  variant no longer drags unrelated branches with it. Per-message actions
  now sit in the same right-aligned row as session turns (the bubble no
  longer stretches away from them), and the chat pane's Edit button groups
  with Delete on the right instead of floating mid-header. The Prompts tab
  gained bulk delete like the other tabs; a new provider's timeout now
  starts at the Settings-wide value, the connection test fills the
  Default-model picker right away (Fetch models remains as its own
  button), and every provider-chat message carries its time. Provider
  cards and rows carry a new-chat icon that opens a conversation on the
  provider's default model in the current context. Backups now also carry
  model providers (API keys only with secret values on), the prompt
  library and the Settings-page values (limits, provider timeout). Archived
  agents can be unarchived from their chip under the Archived heading.
  Provider-chat model lists are fetched fresh when a chat opens and when the
  provider changes, with a refresh icon beside the model select for changes
  while the chat sits open; a message's time and buttons now hug its own
  bubble, with a wider gap before the next message. A reply keeps
  generating in the background when its chat is left: coming back shows
  the live partial streaming with the Stop button (which settles whatever
  arrived), instead of a transcript that looks finished.

- **Tile footers wrap instead of overflowing the card border.** On narrow
  tiles (~310-340px columns) the provider card's action row — chat icon,
  Test connection, Models, Edit, Delete — was wider than the card, and the
  right-aligned Delete button ended up flush with (even past) the card's
  right border, so the frame looked missing at that corner. Card footers
  now wrap like the agent/flow tiles already did (`row wrap card-foot`),
  applied to providers, commands, groups, machines, prompts and runs
  tiles; Delete drops to its own line, still right-aligned, inside the
  padding.

- **Canvas menu icon fixed; Settings cards collapse.** The copilot entry in
  the flow canvas right-click menu passed the icon *name* where pre-rendered
  SVG is expected, so the literal text "sparkles" leaked into the row and
  overlapped the label — it renders `icon('sparkles', 14)` now. Settings
  cards are collapsible by clicking their title row (chevron rotates,
  keyboard accessible), with the choice remembered per card: by default
  only **CLI engines** starts open, and Copilot, Parallel work, Model
  providers, Thinking display, Appearance, Environment and the Event log
  start collapsed.

- **New projects open on a planning board.** The New project dialog gains
  **Create & specify flows**: it creates the project and lands you straight
  in its first session — titled "Planning: <project>" — with a one-time
  tutorial board explaining, in a longer read, how to specify every flow
  the project will need from inside a session: plain-words turns and
  approvals, Draft-flow mode with its scope picker and draft cards, saving
  flows plus their missing definitions, iterating in chat, the copilot's
  Draft-with-model alternative, composer helpers, and the road from a
  saved draft to a running flow in the editor. The board is bilingual with
  an **English/Polski** toggle (remembered), and shows only on that first
  arrival. If the workspace has no usable agent yet, the project is still
  created and you land on its page with a hint to add an agent first.

- **Copilot: a step by description, per-feature toggles, tidier Settings.**
  Right-clicking empty flow canvas now offers **Add step by description…**
  (when the feature is on): describe what the step should do and the copilot
  picks an agent or command from the flow's catalog — or proposes a new
  definition, which is created on the spot — and drops the node where you
  right-clicked, label and prompt filled in. Every copilot feature now has
  its own switch in **Settings → Copilot**, grouped (Composer / While
  chatting / Automations / Flows): rewrite, expand, translate, explain,
  extract-tasks, summarize, the three automations, model flow drafts,
  add-step, node-prompt writing/review, name and description generation —
  turning one off hides only that button or automation. The Settings page
  itself is rebalanced: the two columns now hold comparable weight (CLI
  engines, Appearance, Environment and the event log on the left; Copilot
  leading the tunable cards on the right) instead of one endless column
  next to a void.

- **Copilot work is visible while it runs.** Composer transforms
  (rewrite/expand/translate in agent sessions and provider chats) show a
  spinner row with a per-action label ("Rewriting your instruction…")
  above the box and keep the typed text until the first token lands,
  instead of clearing it into silence; the three buttons disable during
  the call. Streaming copilot modals (Explain, Summarize, task lists,
  prompt review, model flow drafts) gain an indeterminate progress bar
  and spinner, and text replies can be toggled between **Formatted** and
  **Raw MD** views. Background reactions announce themselves too:
  next-step chips sit behind a spinner row with the sparkles icon, and
  the error card shows a spinner while the cause is being worked out.
  The turn **Collapse** button carries its label like Expand does, and
  the flow editor grows a **description** writer next to the name one
  (`description` copilot kind, fed by the flow name + step chain).

- **Copilot model picker shows every fetched model.** The Settings → Copilot
  model field was a text input with a `datalist`; a datalist filters its
  suggestions by the field's current value, so once fetching had put the
  first model in the box, the dropdown appeared to contain only that one.
  It is a real `<select>` now (like a provider's default model), listing
  every fetched model; a saved value that the host no longer returns is
  kept as an extra option.

- **Copilot — a small model helping while you work.** **Settings → Copilot**
  picks any configured provider + model (plus an optional system prompt and a
  reasoning effort); with nothing picked, no copilot button appears anywhere
  and the app behaves exactly as before. When configured, the composers of
  agent sessions and provider chats gain three one-click transforms that
  stream straight into the message box (with an Undo row that survives pane
  redraws): **rewrite** the typed text into a clear agent instruction,
  **expand** a short note into a task brief, and **translate** PL↔EN. After a
  reply, **next-step chips** offer clickable follow-ups above the composer;
  a failed turn gets an **error card** proposing the likely cause and a fixed
  prompt; each turn gains **Explain** (a plain-language modal) and
  **Extract tasks** (a checkbox list that builds the next message). The chat
  toolbar's **Summarize** condenses the conversation into a brief you can
  carry into a fresh chat, and fresh sessions/chats are **auto-titled** after
  the first exchange. In Draft-flow mode, **Draft with model** drafts the
  whole flow directly with the copilot (validated through the same catalog +
  apply path as agent drafts). The flow inspector writes agent-node prompts
  from a short intent (**Write with copilot**), **reviews** a prompt
  (stop criterion, invented files, verifiability) with an improved version,
  and the flow editor can **name** a flow from its description. All of it runs
  server-side through `POST /api/copilot/stream|complete`
  (`services/copilot.py`); the three automations (auto-titles, error cards,
  next-step chips) can each be switched off in the same Settings card, and
  backup export carries the settings like the other `AppSetting` keys.

- **Thinking, followed and capped.** Live reasoning blocks in agent sessions
  and provider chats now scroll with their own stream (pinned to the newest
  lines instead of sitting at the top of the block). A new Settings card,
  **Thinking display**, controls how much reasoning is rendered: empty (the
  default) is unlimited, `0` hides thinking entirely, a number keeps only
  the newest N characters — the full text is always stored. The Draft-flow
  target picker is now a proper popup in the Prompts picker's style
  (globe/folder icon, name, chevron; choices in the shared menu with a ✓ on
  the current one) instead of a native select, whose opened list cannot be
  styled. And while you type in a session or chat composer, that row's
  green dot pulses on the list — the same breathing dot as a generating reply.
- **Composer polish (session pane).** The **Sample task** button is a
  first-message helper only — it shows while the box is empty and the chat
  has no turns, and hides on typing, on picking the sample, and once the
  first turn is sent. The composer foot row no longer wraps: **Send** stays
  on the button row and the hint truncates instead of pushing buttons down.
  The Draft-flow target picker now matches the Prompts scope chip — a globe
  (Global) or folder (project) icon leads the select and follows the choice.
- **Generating sessions/chats breathe on the lists.** `GET /api/sessions`
  and `GET /api/provider-chats` now flag rows that are mid-reply (a queued,
  running or waiting-approval turn; a chat with live background generation)
  with `generating`. The Sessions and Chats lists render a pulsing green
  dot on those rows before the title, and while the list is open it quietly
  re-checks every few seconds (class toggles only — scroll and selection
  survive), so a reply that starts elsewhere lights its dot too.
- **Sessions can be renamed.** The session pane header gains the same Edit
  affordance provider chats have: a small dialog for the session's title,
  saved through the existing session PATCH, updating the header and the
  sessions list in place (an empty title is refused). While there: a deep
  link to a session (`#/sessions/<id>`) now opens that session even when the
  last-visited tab was Chats, instead of landing on the Chats list.
- **Autolayout untangles harder, and two editor conveniences.** Edge crossings
  are now the layout's dominant constraint, not a hope: several seeds
  (serpentine grids in both directions and the layered layout) are relaxed
  and scored, the drawing with the fewest crossings wins, and a final
  untangle pass moves any node still crossing edges toward the middle of its
  neighbours while that strictly improves the score. Edges sharing a node
  side also fan out along the side instead of leaving from a single point,
  so bundles read as fingers rather than knots. The flow's **Flow details**
  bar gains a "Hide the Properties panel" checkbox (remembered across
  visits) for a wider canvas while wiring. Provider chats gain the **xhigh**
  and **max** reasoning-effort levels, matching agents and flow nodes.
- **Autolayout.** A fourth arrangement joins the flow canvas, named for the
  hand-arranged drawings it imitates: nodes are taken in flow order (a
  depth-first walk, so parallel branches stay neighbours and a repair loop's
  back edge simply joins the walk), seeded into a serpentine grid matched to
  the pane, then relaxed like a physical model — springs along the edges,
  repulsion between nodes, overlaps resolved, everything kept inside the
  pane — until edges cross as little as the forces can manage. It is the
  dropdown's resting choice and the first item of the canvas's Auto layout
  submenu; the layered flow-order and wrapped layouts remain for when a
  strict left-to-right (or top-to-bottom) reading matters more.
- **Flow layouts redrawn properly.** Applying a layout now also re-aims every
  edge's ports at the new geometry — edges leave and enter through the sides
  the two nodes face each other with (left/right across a left-to-right flow,
  top/bottom down a vertical one, whatever a wrapped band's drop needs) — so
  the curves run the short, plastic way round instead of looping across the
  canvas, and the Bézier handles are capped for the same reason. The layering
  keeps a thin lane for edges that skip columns and untwists over those lanes
  too, so long edges bend around the columns instead of through them.
  **Wrapped columns** folds the layers into serpentine bands matched to the
  pane's shape and stretches the spacing so the drawing fills the page. In
  the flow header, choosing a layout in the dropdown applies it immediately
  (after the confirmation; declining restores the previous choice) — the
  separate Auto layout button is gone, and the header wraps cleanly instead
  of pushing its buttons off-screen.
- **Flow layout choices.** The flow canvas's Auto layout is now a choice of three
  arrangements — **Flow order (left → right)**, **Flow order (top → bottom)** and
  **Wrapped columns** (the original pane-fitted one) — each confirmed before it
  replaces the node positions and fitted whole into the pane afterwards. The two
  flow-order layouts never wrap: one strip from the first step to the last, layers
  by longest path from the starts, barycentre-ordered so branches stay together
  and edges untwist. The same flow-order layout is applied when a Draft-flow card
  is saved into its project/global home, so a freshly drafted diagram opens readable.
- **Conversation branches in chat, plus turn-level tools.** Regenerating a finished
  turn now runs its prompt on a **new branch** instead of overwriting the answer:
  the old reply stays on its branch, the chat switches to the new one, and the
  branch selector above the transcript switches between lines of conversation
  (later messages always continue on the active branch; each branch resumes its
  own engine session, a fork's first turn being seeded with the ancestors'
  transcript — or with a checkpoint summary when the branch has one).
  **Branch from here** starts an empty branch after any turn; **New chat**
  continues from a turn in a fresh session carrying the context. Turns can be
  **deleted** (this turn only, or this and later — a rewind; files the agent
  already changed stay changed), **pinned** (with a pinned-only filter),
  **collapsed** to a one-line preview, **searched** within the chat, and their
  replies **copied** (code blocks get hover copy buttons too). The transcript
  **exports to Markdown** from the new chat toolbar, and a **Checkpoint** turn
  summarizes the branch so later forks seed from the summary instead of the
  whole history. **Compare** shows an alternative branch's answer to the same
  prompt side by side. Seeded turns display only your own words — the
  branch-context scaffolding stays out of the transcript, exports and later
  seeds. (The in-place **Retry** of a failed turn is unchanged.)
- **Branches UX fixes:** the variant pager (`‹ n/m ›`) counts the whole family —
  regenerations of regenerations included — branch names are unique within a
  chat, **Compare** offers only branches holding an alternative answer, a
  collapsed turn previews its last text, reasoning or tool call instead of
  "(no reply text)", reasoning blocks are collapsed by default (open only
  while the turn runs), the turn actions live in their own separated row under
  the status badges, and the composer's Draft-flow footer wraps cleanly
  instead of squeezing controls apart.
- **Predefined prompts for Draft-flow mode, managed in their own Prompts tab.**
  While Draft flow is on, the composer's new **Prompts** button lists a library of
  scenario recipes (global ones plus the current project's own); picking one drops
  its body into the message box — edit it, add your specifics, send. Prompts are a
  small CRUD library (`/api/chat-prompts`, scope rules like agents/commands: a
  project prompt is offered only in its context) managed from the new **Prompts**
  tab under Workforce. A starter library of ten detailed recipes ships as
  `chat_prompts_seed.json` and loads on first start only while the table is empty,
  so user edits are never overwritten: *Flow from this conversation*, *Flow from
  attached artifacts*, *Bugfix pipeline*, *Feature implementation*, *Code review
  with fix loop*, *Repository audit*, *Test coverage push*, *Procedure to flow*,
  *Security review* and *Documentation from code*. Each body speaks to the drafting
  agent in terms of the full mechanism set — catalog reuse vs `definitions`
  proposals, decision nodes and bounded conditional cycles, approval gates before
  risky steps, sub-flows and fan-out, one shared map for artefacts several steps
  must agree on, script steps for mechanical proof routed on `exit_code`, and
  `{{ inputs.* }}` instead of hardcoded specifics.

- **Version history keeps everything; the flow editor's right-click no longer summons
  Properties; pickers say whose library an item is from; run actions confirm; the list
  layouts line up.** Definition versions are no longer pruned: every version of an
  agent or flow — including intermediate saves that never ran — stays in the history
  and can be viewed, compared and rolled back to (previously only the current version
  and the ones a run launched with survived, so the history usually showed just the
  newest). In the flow editor, right-clicking a node or an edge shows only the context
  menu; the Properties panel opens on left-click. The editor palette (agents, commands,
  groups), the Planned palette (flows) and the inspector pickers (agent, predefined
  command, sub-flow and fan-out flow) are grouped by scope — **This project** /
  **Other projects** / **Global**. The run view asks for confirmation before **Stop**,
  **Approve**, **Reject** and **Retry** (Delete and Merge already did). And the Flows,
  Agents and Runs table layouts are fixed: the bulk checkbox now sits in its own
  column instead of being squeezed into the name cell, which used to shift every
  column after it.

- **Reconnect notices are transient; the chat Inspector remembers itself; Global has a
  default working directory; lists select in bulk.** A CLI's "Reconnecting... (stream
  disconnected...)" line no longer fails the turn or sticks in the transcript: adapters
  emit it as a transient notice that the chat removes as soon as the next real event
  arrives. The chat **Inspector** panel starts hidden and remembers open/closed between
  visits (localStorage). `SYQENZA_GLOBAL_WORKDIR` in `.env` names the working directory
  Global things use by default — chat turns of global agents and project-less flow runs
  (shown in Settings → Environment via `/api/system`) instead of erroring out or falling
  back to a per-run scratch dir. Agents, Projects, Flows and Runs lists get per-item
  checkboxes (plus select-all in table layouts) and a bulk bar: **Delete** the selection
  (one confirmation, per-item failures reported together) and — except for projects —
  **Move to** a chosen project or back to Global, via small dedicated move endpoints
  (`PATCH /agents/{id}/project`, `/flows/{id}/project`, `/flow-runs/{id}`).

- **Conditional edges, decision nodes and loops in flows.** Edge conditions may now be
  arbitrary expressions over `nodes.<key>.output` / `inputs` (validated before saving —
  no dunders, no builtins), not just always/on_success/on_failure. A new **Decision**
  node kind (`cases: [{label, when}]`) routes by output with no agent turn: the first
  matching case wins, outgoing edges carry its label (or `default` when nothing
  matches), and the node succeeds with `{verdict}` either way. Cycles are legal when
  they pass a conditional edge or a decision branch — the engine re-runs settled nodes
  whose taken inputs changed, bounded per node by `max_iterations` (default 10) and
  run-wide by an execution cap — while unconditional cycles are still rejected with a
  readable message. The editor gains the Decision palette item, a cases editor, label
  pickers on both the edge inspector and the right-click menu, and a max-iterations
  field; the draft prompt now teaches decision routing and conditional loops.

- **Draft flows from a chat session.** The composer's *Draft flow* toggle (with a
  Project/Global target switch) makes the server append a catalog of your agents,
  commands and flows plus the draft contract to the turn. The agent replies with a
  plan and a `flow-draft` block, rendered in the transcript as a card — steps
  resolved to catalog names, run inputs (`{{ inputs.* }}`) listed — with *Save as
  flow* creating the flow through the usual validation and canvas positions laid
  out automatically. A global draft sees only global members and must stay
  generic (project specifics travel as run inputs), so one reusable flow — e.g. a
  pentest — can be drafted once and run in any project; a project draft may be
  tailored to the session's repository. Works from project and global sessions.
- **Draft flows can propose missing definitions.** When the flow needs an agent,
  command or shared map that does not exist yet, the agent may put it under the
  draft's `definitions` (`agent_key`/`command_key` on nodes) instead of
  substituting a worse fit. The card lists every proposal with a checkbox —
  agents with their engine/files, commands, and *shared maps* (one mapping file
  referenced by key from many agents, so file names stay identical everywhere) —
  and one *Create missing & save flow* button creates the checked members in the
  draft's scope (reusing a same-name member when one exists), rewires the nodes
  to the real ids and saves the flow, all in one transaction. The catalog in the
  turn now also carries creation options (engines, machines, env sets by id and
  var names, permission presets); env values the agent supplies are stored
  encrypted and chipped on the card. The draft instructions require step prompts
  to refer to shared files/artefacts by map key instead of repeating literal
  names, and a map with no natural carrier gets its own dedicated agent. The
  draft card also lints step prompts: naming a map's file literally in a step
  that does not use the map is flagged before saving (the map would not be
  appended to that step). Drafted maps are now registered by key in the target
  scope (`/api/shared-maps` CRUD): later drafts see them in the catalog and
  reference them by key alone, and redefining an existing key resolves to the
  stored map with a warning instead of staging a divergent copy. When a drafted
  agent already exists, the card offers an opt-in to append its maps directly to
  the existing definition (skill prompt + file, versioned like any agent edit;
  idempotent on re-apply), and previews exactly what the server appends — to a
  step's prompt for node-level maps and to a new agent's final skill prompt.
  Map entries are validated (identifier names, non-empty values); duplicate
  targets warn at apply time and are rejected by the registry API. The chat
  gains an **Inspector** side panel: live draft coverage (resolved/missing
  steps), file names mined from the conversation with one-click creation of a
  `conversation-files` shared map, and a session-memory digest of turns and
  saved drafts. While an agent streams its draft, a composing skeleton lists
  the steps as they appear. Draft cards show a diff against the previous draft
  in the session and offer **Tidy** transforms on the unsaved draft —
  parallelize independent steps, gate script steps behind an approval,
  rewrite literal file names to map keys, detach maps. The draft prompt now
  draws first: the block is the turn's only deliverable (one short numbered
  plan line, the complete block, then brief assumptions — no clarifying
  questions, no file-writing, no deferring), with an example skeleton to copy,
  an explicit DAG rule (retry logic becomes sequential steps, never back-edges)
  and a pre-send self-check.
- **Draft-flow target dropdown.** The scope chips in the chat composer are now a
  dropdown (Global library + every project, defaulting to the session's own
  scope) that always holds its place — toggling Draft flow no longer shifts the
  button. A draft can be aimed at any project right from the composer, including
  from a global chat; the catalog, the draft card's scope chip and the saved
  flow all follow that choice.
- **Runs list: filter by flow.** Chips above the runs list (one per flow in scope, plus
  *All flows*) pick one or several flows; the runs are then fetched filtered on the server
  (`GET /api/flow-runs` takes repeated `flow_id` parameters) instead of mixing every flow's
  history into one list. The choice is remembered between visits, and the name filter keeps
  working on top of it. The rerun duration is fixed along the way: a rerun resets the run's
  `started_at`, so the displayed duration covers the rerun itself instead of spanning the
  idle gap since the first launch.
- **Header info tooltips on the remaining pages.** Sessions, Runs (list and run detail),
  the Planned list, Analytics, Backup, Settings, the flow editor and the project page now
  carry the same info button next to their title, opening a short tooltip that explains
  what the page is and how its main controls behave.
- **View introductions hide behind the header info button.** The one-paragraph explanations
  on top of Projects, Agents, Flows, Groups, Machines, Commands, Environments and the
  Planned editor are no longer shown all the time: an info button next to the view title
  in the top bar opens the text as a tooltip under the header (click elsewhere or press
  Escape to close).
- **No project-name chip above the Runs and Sessions lists.** The scope chip that repeated
  the current project's name (or `all projects` / `global`) is removed from both views —
  the project is picked from the top-bar switcher, so restating it above the list was
  noise. The small scope note under the Sessions tabs stays, and per-item project chips
  are untouched: in the global view they still show whose each run, agent or flow is.
- **Definition versions for agents and flows (snapshots, diff, rollback).** Every save that
  changes an agent or flow definition appends a numbered snapshot (`definition_versions`);
  history keeps the current version and every version a run was launched with (pinned
  while the run exists) — intermediate saves that never ran are pruned, so rollback
  always lands on a state that actually executed. Node positions and edge ports are
  geometry, not definition — a canvas
  drag does not burn a version. A flow run is stamped at creation with the flow version and
  the version of every agent its nodes use, and the engine executes the snapshot graph and
  snapshot agents, so editing a prompt mid-run cannot change the run under way; the run
  view draws the launched graph and links the pinned versions (**flow vN** chip, **agent vN**
  at each step). The **Versions** window (agent cards, flow editor and flow cards) lists the
  snapshots, compares any two leaf by leaf, and rolls back by applying an old version as a
  new current one — history is never rewritten. API: `GET|POST /agents/{id}/versions…` and
  `/flows/{id}/versions…`, plus `GET /flow-runs/{id}/definition`. Pre-versioning definitions
  are backfilled as v1 on first use. Every mutation path records a version
  (form saves, file changes, backup import, machine-removal cleanup), and a geometry-only
  resave never rewrites a snapshot a run launched with. The Versions window was reworked:
  one scroll region, the definition as compact rows (empty fields omitted), and the
  compare bar stuck to the bottom of the window.
- **An analytics dashboard (costs / tokens / KPIs).** A new **Analytics** view in the Insights
  nav group. `GET /api/stats/overview` (`from`, `to`, `project_id` — read-only aggregation over
  `turns`, no schema changes) sums the last 30 days by default: KPI cards (turns, cost, input
  and output tokens, succeeded / failed / success rate, average duration), a daily bar chart
  (turns, tokens in / out or cost, switchable) with full `YYYY-MM-DD` dates, and tables of the
  totals per agent, per project and per engine. The toolbar has a range selector (last 7 / 30 /
  90 days, *Custom* with date fields and an *Apply* button) and a project filter. Because the
  view carries its own project filter, the shared Global/project context switcher is hidden in
  Analytics (and in Settings, Backup and Environments, which work the same way) and restored in
  every other view.
- **Inserting a step on an arrow.** Drag a node type (not a note), an agent or a command from
  the palette of the flow editor onto an arrow: `A → B` becomes `A → new → B`. The first half
  keeps the arrow's condition; the second runs after the new step succeeded (an `always` arrow
  stays `always`, except after an approval). On the Planned canvas drop a flow on an arrow of a
  plan: a scheduled or webhook step keeps its trigger, “after the previous flow” moves to the
  new one. Dragging a block already on the canvas onto an arrow does the same in both editors:
  in the flow editor its old arrows are removed, in Planned its step moves with it (a plan it
  leaves closes ranks, and one left empty is pruned on save). Cards move apart when there is
  no room, and one undo takes it all back.
- **Drag tests.** `tests/drag_smoke.py` (Playwright) drags on the flow editor, the Planned
  canvas and a run diagram and checks what gets saved (`requirements-ui.txt`). CI runs it as a
  third job; the workflow is back in `.github/workflows/`, and `ruff check .` is clean.
- **Undo and redo on the canvas.** `Ctrl/Cmd+Z` and `Ctrl/Cmd+Shift+Z` (or `Ctrl+Y`), or the
  ↶ ↷ buttons beside the zoom, in the flow editor and on the Planned canvas. What is typed
  into one field is one step. In Planned the history starts over after a save and after a
  saved plan is deleted.
- **A new secret for a webhook.** *New secret* in the Triggers window, next to every webhook in
  the Triggers table of Planned and on the trigger page
  (`POST /api/triggers/{id}/secret`): the URL stays, the old secret stops working at once.
  The trigger page now shows the whole URL.
- **Reordering steps on the canvas.** In the flow editor, drop a node on another one: on the
  same straight line it moves there and the rest shift, otherwise the two swap; the menu of a
  node also has *Move earlier* / *Move later*. Arrows, conditions, positions and *wait for
  every / first branch* stay with the place, so the drawing keeps its shape and no cycle can
  appear. A `nodes.<key>` reference that now reads a later step raises a warning. In
  **Planned → Draw on canvas** the flows of one plan reorder the same way (also ↑ / ↓ in the
  plan's step list, a new arrow between two of them, or *Reverse direction*): what starts
  each place — the outcome, a cron, a webhook — stays, and each flow keeps its own trigger.
  A moved webhook therefore has a different URL and a new secret; the old URL stops working
  when the plan is saved, and the canvas says so.
- **Dragging arrows** in the flow editor and on the Planned canvas. Drag an arrow (the end
  nearer to where you grab it moves), or the dot under a lone arrowhead, onto another node
  or another side of the same one. Cycles and duplicates are refused. In a plan a moved arrow
  does what drawing it would: the line reorders, or takes a free flow in (with the outcome
  the arrow waited for).
- **Zoom and pan in the run and network diagrams.** The wheel (with or without `Ctrl/Cmd`)
  or the − / fit / + buttons zoom, dragging pans. A live refresh of a run keeps the zoom,
  the position and the picked node.
- **Links between flows, plans, triggers and runs.** A run links to its flow, its trigger, the
  parent run, the sub-flow run and the run of every fan-out item. The flow editor lists the
  plans and flows that use the flow and opens the flow behind a sub-flow, fan-out or plan
  block. The Triggers window, the trigger page and the steps of a plan run link to each other
  and to the flows. A plan opened from another project switches to its project.
- **Files that stay with an agent or a flow.** Pick files or a folder from disk in the agent
  form (*Attached files*, shown with *Attachments* on) or in the flow editor (*Files of the
  flow*). A flow's files reach every run of it, in the steps of agents with *Attachments* and
  in script steps; an agent's own files go to all its chats and steps. They are copied into
  the working directory (ignored by git there; an agent's own only for the length of the turn)
  and named in the prompt; the transcript lists them as links. Stored in `data/agent-files/`,
  carried by Backup, not sent to remote machines (`POST /api/agent-files`,
  `PATCH /api/agents/{id}/files`, `files` on agents and flows; files an earlier build pinned
  to a single step move to its flow). Two new columns (`agents.files`, `flows.files`) arrive
  with the startup migration.
- **`[[KEY]]` values in the Run window.** The Run window of a flow and of a plan lists every
  `[[KEY]]` the steps need, by agent and step, prefilled with the values set on the steps;
  what you change applies to that run (`vars` in the run requests,
  `POST /api/{flows,flow-chains}/{id}/run-form`). A run missing a value does not start: 400,
  or — started by a plan, a schedule, a webhook or another flow — it is recorded as failed
  with the reason (the webhook and **Fire** answer `ok: false`) and its steps show as *not
  run*. One new column (`turns.role_prompts`) arrives with the startup migration.
- **Limits for parallel work, with a queue.** *Settings → Parallel work*: agents working at
  once (total), agents per flow run, flow runs at once. Work over a limit stays queued — it
  never fails — and the chat, the run timeline and the run header say what it waits for
  (`PATCH /api/system/limits`). `MAX_CONCURRENT_TURNS` is now the default until a total is
  saved. One new table (`app_settings`) arrives with the startup migration.
- **Files for a flow or plan run.** The Run window has *Add files* / *Add a folder*, and file
  and folder buttons next to the input fields (`POST /api/run-files`, `files` in the run
  request). They go to agents with *Attachments* and to script steps, and a flow or plan
  without such an agent offers none. Each batch goes into a new folder; uploads no run uses
  are deleted after 24 hours. Not sent to remote machines.
- **File paths in answers are links.** Paths that exist in the turn's directories open in a
  viewer with line numbers, Markdown, images, folders and download
  (`/api/turns/{id}/files…`). This makes those directories readable through the API — set
  `APP_TOKEN` if others can reach it.
- **Chats working at once** — the agent's `concurrency_limit` can be set in the agent form.
- **Delete many chats at once.** *Select* in the session list picks several chats
  (Shift+click picks a range, *All* respects the name filter) and deletes them
  (`POST /api/sessions/bulk-delete`). Running turns are stopped first; approvals, artifacts,
  search entries and staged uploads go with the chats — single delete does the same now.
- **Global flows.** A flow no longer has to belong to a project: a global one is listed in
  every project and runs in the project chosen in the Run dialog (plans and chained triggers
  pass theirs on). A project-less run's script nodes work in an empty `data/scratch/<run>`
  directory, not in the data directory.
- **Duplicate agents and flows** — `Name (copy 00)`, `01`, …
  (`POST /api/agents/{id}/duplicate`, `POST /api/flows/{id}/duplicate`).
- **Filter by name** on every list (agents, flows, runs, sessions, plans, projects, commands,
  groups, environments, machines).
- **Attach several files or a whole directory.** The structure is kept, nothing in the
  workspace is overwritten, and the prompt names a directory once.
- **Variables as fields, not JSON.** Run inputs, plan inputs, node `[[KEY]]` overrides and
  sub-flow / fan-out inputs are edited as one field per name, pre-filled with the names the
  templates read.

- **The capabilities reach the flow canvas.** A node whose agent has capabilities grows the
  matching fields in the inspector: `[[KEY]]` values, one field each, right under *Prompt*
  and appearing as it is typed (values may contain
  `{{ inputs.x }}`, so each run binds them from its payload), the attachments folder and the
  review base ref — each an optional per-run override, empty = the agent's value. The run
  prepares its prompt with the same queue-time code as `POST …/turns`: review diff first,
  `[[KEY]]` binding second, the `{{ }}` render third, the diff section appended last (a diff
  full of braces is never fed back through a template pass) — an unbound `[[KEY]]` fails the
  node instead of shipping the literal token. The node's *Structured output* falls back to
  the agent's schema when the field is empty.
- **Four agent capabilities, composed freely.** The agent form grows a *Capabilities*
  block whose switches combine (an agent may bind variables **and** accept files):
  **`[[KEY]]` variables** — a per-session map (`PATCH /api/sessions/{id}/vars`) binds
  every placeholder when the turn is queued, the composer shows a live
  `vars 2/3 ✓/⚠` indicator next to a modal editor, and an unbound key refuses the
  turn (400 + modal) instead of shipping the literal `[[PR]]` to the engine;
  **attachments** — a paperclip in the composer stages files
  (`POST /api/sessions/{id}/uploads`, ≤ 20 MB) that are copied into the working
  directory (the agent's folder, created when missing) right before the engine
  starts, with a hint line per file; **PR review** — `git diff base..HEAD` is
  computed at queue time and bound as `[[DIFF]]` / `[[BASE]]` / `[[HEAD]]`
  (injected as a section when the prompt never says `[[DIFF]]`), the answer is
  asked to end with a JSON verdict that lands as a `review_verdict` artifact and
  is pushed through the notification webhook (`review.verdict`); **structured
  output** — an agent-level JSON schema rides the turn as `output_schema`
  (Claude gets `--json-schema`, Codex a schema file — enforced natively where
  possible, an instruction block everywhere else), the answer is parsed and
  checked on finalize and, when clean, merged into the session map so the next
  turn binds `[[field]]`, with the fields kept as an `extract` artifact.
  Backup export/import carries `capabilities`; the two new columns
  (`agents.capabilities`, `sessions.vars`) arrive with the startup migration
  (`./migrate.sh` by hand, if you run it yourself).
- **Tiles or list, your call.** Every collection view — Flows, Agents, Commands, Groups,
  Machines, Runs, Projects and Environments — wears a two-button layout toggle in the top
  bar: cards ↔ one row per item. The choice is remembered per view (`localStorage`), each
  view keeps the layout it already had until you switch, and both layouts carry the same
  buttons, so every action works identically in either.
- **The waiting work shows itself.** `GET /api/approvals/pending` lists everything still
  waiting on a human — approval gates of runs that are open *and* pending tool calls —
  with the flow, run or conversation each belongs to. The project detail gains an
  **Awaiting approval** section that decides from the page (Approve/Reject for gates,
  Allow/Deny for tool calls, each with a jump to the run or chat, refreshing live), and
  the flows list, the runs list and the run header wear the same amber
  *awaiting approval* chip next to the status, with a count.
- **Sub-flow and fan-out nodes.** A flow can call another flow: the **Sub-flow** node runs
  it as one step and waits for the result (inputs rendered into the child's `inputs`, the
  child sharing the parent's working tree), and the **Fan-out** node runs it once per item
  of a list — a `{{ … }}` expression, with `{{ item }}` / `{{ index }}` available in the
  inputs and `max_parallel` bounded to 1–10. Child runs carry `parent_run_id` /
  `parent_node_id` (**run `./migrate.sh` once** — two columns are added), a restart
  reattaches to them, a user cancel takes the whole descendant tree down while a shutdown
  leaves it to resume, and *Validate* refuses a sub-flow that leads back to its caller
  (nesting capped at three levels).
- **Full-text search of transcripts.** The Sessions list has a search box: every finished
  turn is indexed (prompt + answer) in the same transaction that finalizes it — FTS5 on
  SQLite, an `ILIKE` fallback on PostgreSQL — and results show a snippet that jumps to the
  conversation.
- **A real queue in the chat.** Sending while a turn runs no longer fails with a 409: the
  message is queued (one turn per session, the dispatcher already deferred busy sessions)
  and the queue survives a restart. A queued prompt can be edited
  (`PATCH /api/turns/{id}` — refused once the turn started) and a finished turn gets
  **run again**. Editing a *completed* turn's input stays out of reach: the engine-side
  transcript is already built around it (noted in PLANNING.md).
- **Custom engine, defined in the UI.** The agent form's engine select offers
  **Custom CLI (bring your own)** with a *Command* field: any shell command run per turn
  (`{prompt}` / `{model}` / `{session_ref}` / `{cwd}` substituted shell-quoted,
  `SYQENZA_PROMPT` & friends in the environment). Output is JSONL following the demo
  engine's line convention or plain text — both stream into the chat.
- **Approval rules in the UI.** The chat header has a **rules** button: the "remember for
  this session" rules of that conversation, listed with their session and forgettable one
  by one (`GET / DELETE /api/approval-rules`).
- **Outbound notifications.** With `NOTIFY_WEBHOOK_URL` set, the app POSTs
  `{kind, title, app, at, url, data}` when an approval is pending, a flow run finishes or
  a plan run finishes. Empty = off; a failing receiver is logged and swallowed.
- **The tabs of a project open its views.** The project detail page (Projects → a project)
  has working tabs — Sessions, Flow Sessions, Agents, Flows, Plans, Runs. Each one switches
  the context to that project and lands on the matching list pre-filtered (the two session
  tabs also pick the right kind inside Sessions), so a project's work is one click away
  instead of dead labels. The detail page lists the project's own agents too.
- **Agents and commands are scoped: global or per project.** An agent (and a predefined
  command) is either 🌐 **global** — visible and usable in every project — or 📁 **bound to
  one project** — listed only while that project is the context (the switcher in the top
  right). The list endpoints take `?project_id=<id|global>`, cards and forms carry the scope
  (the Scope select defaults to the current context), and the guards agree everywhere: a
  session refuses an agent of another project, a flow's *validate* flags cross-project
  agent/command nodes and the run fails such a node instead of executing it, while the flow
  editor's palette offers the global library plus the flow's own project.
- **Delete, not only archive.** An agent card carries both buttons: *Archive* hides it from
  the lists (the old behaviour of `DELETE /api/agents/{id}`), while *Delete* removes the
  definition for good — `DELETE /api/agents/{id}?permanent=true` takes the agent and its
  chat history with it and refuses (409) while a flow still points at it, exactly like a
  predefined command does on delete.
- **+ New plan — a plan without the canvas.** The Planned list has a builder: name the plan,
  pick the flows top to bottom, say what lets each of them start (*after any finish*,
  *after success*, *after a failure*) and what starts the head of the line (nothing — you
  press Run — a cron, or a webhook). It writes the same chain the canvas does
  (`POST /api/flow-chains`), so a plan can be composed in ten seconds and then adjusted by
  dragging it around.
- **The canvas remembers where you left the flows.** Every step of a chain stores a
  `position` (`{x, y}`, the contract a node of a flow already has) and the sides its arrows
  pass through, so a saved drawing comes back exactly as it was arranged — after a reload,
  in another browser, on another day — instead of every line being laid out again in a row
  from the top left. A step without a position (a plan made with **+ New plan**, a chain
  drawn before this) is laid out by the canvas: right of its predecessor, or under
  everything else. The arrows of a line are geometry now too: move a flow and the arrow
  leaves through the side the two boxes face each other with.
- **The secret of a webhook a plan creates is shown once.** A chain whose head starts on a
  webhook answers with `webhook_secrets` (`trigger_id → secret`) in the request that made
  it — the same one-time reveal the Triggers API does — and the UI puts it in a copy-me
  dialog. Before this a webhook plan could be created but never called: only the hash was
  stored and nobody had ever seen the secret.
- **▶ Run the plan, where the plan is drawn.** The strip of a saved plan on the canvas
  carries Run now, so a line can be started without going back to the list (it warns when
  the drawing has unsaved changes: the stored plan runs, not the one on the screen).
- **A chain of flows is now something you can *run*, not only draw.** **▶ Run** in Planned
  executes the whole line as one unit: `POST /api/flow-chains/{id}/run` snapshots the chain
  into step rows (`plan_runs`, `plan_step_runs` — new tables, created by the same
  non-destructive migration) and an executor walks them one at a time
  (`backend/app/flows/plans.py`). So *flow → flow → …* finally has a single thing to watch,
  to cancel and to read afterwards, instead of a pile of runs whose only connection was a
  trigger. The plan view (`#/planned/runs/<id>`) lists every step with its status, its flow
  run and the arrow that let it start, and updates live over `/ws/plan-runs/{id}`; the
  *Plans* card in Planned lists every run of every chain with its progress (`3 / 5`).
- **The arrow decides, and the plan says when it did not.** The condition of a step is the
  `source_outcome` its trigger already carries (`any` / `succeeded` / `failed`). When the flow
  before it finished another way, the plan stops and marks the remaining steps `skipped` with
  the sentence that explains it (*“Build” finished failed and the arrow into “Publish” only
  continues on succeeded*). An `on failure` arrow still carries the line on to a recovery
  flow, and the plan is then reported as succeeded — the failure is in the step list.
- **The output of one flow reaches the next.** Every step receives the plan's `inputs` plus
  `inputs.upstream`: the status and the whole `result` of the run that just finished, so a
  prompt can read `{{ inputs.upstream.result.nodes.review.structured.verdict }}`. The same
  payload rides in the run context, so a run detail can say where it came from
  (`context.plan_run_id`, `context.plan_step`). Text is cut to 2 000 characters per node.
- **One worktree for the whole plan.** *Isolate the whole plan in one git worktree* gives the
  line a single tree, created on the first step and passed to the rest — the second flow sees
  what the first one changed — and the whole plan is one branch: `GET
  /api/plan-runs/{id}/diff` and `POST /api/plan-runs/{id}/merge`, buttons *Show the diff* and
  *Merge the branch* in the plan view.
- **Cancelling a plan stops the flow in flight.** `POST /api/plan-runs/{id}/cancel` cancels the
  turns of the running step and never starts the rest of the line; the remaining steps are
  marked `cancelled` in the same tick, so nothing sits at `running` forever.
- **A plan survives a restart.** The step rows are written when the plan starts (a snapshot:
  editing the chain mid-run changes nothing in flight) and the position lives in the database.
  `lifespan` relaunches whatever was in flight; the flow engine resumes the flow run the plan
  was waiting for, and the plan simply keeps waiting for it.

### Fixed

- **A failed remote install now says why — and keeps saying it.** Three places used to
  swallow the reason. The worker reported `exit code N` with no context; it now adds the
  installer's last output line, so the panel shows `exit code 1: Error: no such release`
  instead of a bare number. The finish frame on the global WS carried only a status; it
  now carries `error`, `finished_at` and a trimmed `result`. And the panel replaced its
  log with the poll's `progress[]` on every update — the finish frame has no `progress`
  at all, so the log went **blank** in the same instant the error appeared, which is
  exactly when it was needed. The log is merged now (`mergeInstallProgress`, pinned by
  `backend/tests/test_install_log_js.py`), the panel renders a `Reason:` notice plus one
  line per engine (version, path, `✗` error), the toast carries the same text, the
  machine list shows a `✗ install failed` chip, and `install_last` on
  `GET /api/runners/{id}` keeps the outcome readable after the panel was closed — or
  after the job finished before the panel re-opened. A dispatch that never reached the
  machine records the transport error (`the machine is offline …`) instead of an empty
  result, and a job the store has forgotten is a 404 → `unknown_job` with that reason
  attached.

- **Laying out a plan twice no longer doubles its triggers — and a scheduled
  line no longer runs every flow twice.** Saving a chain used to create a
  brand-new trigger for every arrow that did not name one, so drawing the
  same line (flow1 → flow2 → flow3) again piled up a second trigger per
  arrow: the cron head fired two runs, and each finished run started the
  next flow once per trigger. Making a trigger for a step is now
  idempotent: an arrow already described by an existing trigger (same flow,
  kind, watched flow, outcome and schedule) reuses it, applying only what
  the step says explicitly — a webhook keeps its secret, a switch nobody
  mentioned stays as it was. A different outcome or schedule is still a
  different arrow with its own trigger.

- **The Copilot model pick now reaches the CLI.** The adapter passed the
  chosen model as `-m`, which the CLI does not accept as the model flag, so
  a model selected for a Copilot agent never took effect. The adapter now
  passes `--model <model>` (and no flag at all when no model is set).

- **Copilot reasoning rendered as one block per token.** The CLI streams
  `assistant.reasoning_delta` per token, and the adapter forwarded each
  delta as its own `reasoning` event — hundreds of tiny "step N"
  collapsibles in the session view. The adapter now coalesces consecutive
  deltas and emits one block per reasoning phase (flushed before the next
  message, tool call or result), matching how Claude Code blocks render.
  (The previous patch also merged consecutive blocks in the session fold;
  the adapter-side coalescing makes the result independent of the
  browser-side script version.)

- **Reasoning from the new engines (Copilot/OpenCode/Qwen) never rendered.**
  Those adapters emitted the thinking stream as `thinking.delta`, but the
  session view folds events on the canonical `reasoning` type (what Claude
  Code and Codex emit), so the blocks were dropped on the floor. The
  adapters now emit `reasoning`, and the session fold merges consecutive
  reasoning deltas into one block — Copilot streams its thinking token by
  token, which would otherwise become hundreds of tiny collapsibles.

- **Copilot CLI sessions showed no content.** The first adapter parsed the
  flat event names from the documentation (`agent_message_chunk` and
  friends), but the shipping CLI (verified on 1.0.129) emits a
  `{type, data}` envelope — `assistant.message_delta{deltaContent}` for the
  streamed answer, `session.start{sessionId}`, `tool.execution_start/
  complete`, and a terminal `result{exitCode}` line with no `data`. The
  parser now reads the real envelope (thinking deltas, per-message output
  tokens, tool calls/results included) and still accepts the older flat
  names. Turns also launch with `--no-auto-update`.
- **Turn costs are now saved on the turn row.** The runner handed the cost to
  the finalizer as `cost` while the column is `cost_usd`, so the saved value
  was silently dropped (session totals were unaffected). Claude turns keep
  their printed cost now too.

- The secret of a webhook added in the **Triggers** window could not be read: the window
  showing it closed the moment it opened.
- **The network diagram of Planned (a trigger's page) did not look like the drawn plan.** It
  now keeps the places and arrow sides of the canvas and moves overlapping plans apart. Its
  cards were taller than the layout assumed, so they stuck out of the frames and could cover
  the plan's name. Long plan and group names, and long flow names in the canvas palette, end
  in “…”.
- The run diagram and timeline showed sub-flow and fan-out steps as notes or agents; they
  have their own icon and label now.
- The Triggers window shows the new firing time right after **Fire**.
- **`[[KEY]]` in an agent's System prompt and Extra context is filled in.** It reached the
  engine literally; and where a flow step's *Prompt* was the agent's own (the editor fills it
  in), the role was sent twice — once filled in, once with the placeholders. A `[[KEY]]` name
  may now use letters of any alphabet (`[[język]]` was not recognised).
- **A finished run no longer shows steps as `queued`.** A step the run never reached is
  labelled *not run* in the run's diagram.
- **Parallel flow steps were shown as running while they waited.** Steps sharing one agent
  ran one after another; on a remote machine at its `--max-concurrency` the extra steps
  failed. They now run side by side, or show `queued` with the reason, and wait for a busy
  machine.
- **Markdown in answers:** tables showed as raw pipes, numbered lists and links were not
  formatted, and code in a block that began with a heading or a list was lost.
- **A finished flow step shows the prompt that was sent**, not the template.
- A rerun pressed right after *Cancel* could leave the run `running` with nothing driving it.
- **Retry** now shows the new attempt: the old events made the new ones look like duplicates
  (same sequence numbers), so the page kept the old answer. A turn stopped while still queued
  no longer gets cancelled again the moment it is retried (local and remote), verdict/extract
  artifacts no longer pile up, attachments are delivered again, and retrying a failed flow
  step reopens the flow run. The node *Retry* button on a finished run did nothing; it now
  runs from that node.
- **Continuing after Stop:** the engine session id is stored as soon as the CLI reports it
  (not only when the turn ends), and a chat whose CLI conversation is gone starts a new one
  instead of failing every following message.
- **Chat composer:** after a message was sent, Enter sent the next one twice; a redraw no
  longer wipes what is being typed.
- **Codex reasoning** appears above the answer it led to, not below it.
- **Reasoning effort:** an env set or host `CLAUDE_CODE_EFFORT_LEVEL` no longer overrides the
  level chosen on the agent or node; unknown node levels are ignored; a remote worker now
  builds the engine's environment like a local turn (this also gives remote custom engines
  their `SYQENZA_*` variables) and keeps "unlimited" turns unlimited (`WORKER_VERSION` 1.6 —
  **update and restart `run-worker.sh` on every machine**).
- Attachment names with spaces were refused at send time.
- **Merge** answered "cannot tell which repository to merge into" for a chat or a flow run
  without a project: finishing the turn overwrote the repository recorded with its worktree.
- Deleting chats could leave search-index rows behind that stopped later turns from being
  indexed.
- **Saving a flow no longer drops per-kind node fields.** The graph save rebuilds every node
  from a whitelist of keys, and `flow_id` + `inputs` (sub-flow), `items` + `max_parallel`
  (fan-out) were not on it — a save through the API silently stripped them (the tests never
  noticed: they build graphs directly). `capabilities` joined the same pass-through, and
  *Validate* now rejects a `capabilities` that is not an object.

### Changed

- **The list tabs show only the scope's own.** The Agents, Commands and Flows tabs mixed the
  global library into every project's list; now a project lists its own, Global the global
  ones. The endpoints take a `strict` flag for it; the editors keep the loose form, so global
  items are still offered where they are used.
- **Switching a plan off stops its triggers.** Its cron does not run, its webhook answers 409
  (“switched off with its plan …”) and a finished flow does not start the next one. Until now
  the plan only left the diagram while its triggers went on firing. The triggers keep their own
  switch and show as *plan off*; *Run* and *Fire* by hand still start. A trigger that a
  switched-on plan uses as well keeps firing. **On upgrade:** plans that are switched off today
  stop firing — switch on the ones whose schedule you rely on.
- **A webhook address dies with the webhook.** `/hooks/{id}` answers 404 for a trigger that is
  no longer a webhook — a plan step switched to a cron or to *after another flow* forgets its
  secret, and gets a new one if it is switched back. Until now the old URL and secret went on
  starting the flow.
- **An agent's own limit applies to its chats only.** Flow steps that share an agent run in
  parallel, bounded by the limits in Settings. With a limit on flow runs, a rerun of a
  finished run waits its turn like a new one.
- **The UI says *plan*, everywhere.** The card that used to be *Chains* is **Plans**, the
  card of executions is **Plan runs**, and the buttons follow (*+ New plan*, *Delete the
  plan*, *Draw the plan*). The API, the tables and the code keep `flow_chain`: same row,
  older name, so every URL, script and patch keeps working.
- **The UI says *Helper*, everywhere the bare model helps.** The Settings card that used
  to be *Copilot (model-side help)* is **Helper model**, and tooltips, toasts, busy
  labels, modal titles and the not-configured errors follow (*Helper is working…*,
  *Helper named the flow*, *Settings → Helper model*), as does the model's own system
  prompt. The **Copilot CLI** engine card is untouched — that one really is Copilot. The
  API, the settings key and the code keep `copilot`: same routes (`/api/copilot/*`), same
  saved settings, so every script keeps working.
- **A plan never fires the triggers of its own chain.** A flow run started by a plan carries
  `context.plan_run_id`, and `services/triggers.fire_flow_run_triggers` skips the triggers that
  belong to that plan's chain — the executor already knows which flow comes next. Triggers
  outside the chain are still fired, so a plan's flows keep feeding whatever else waits for
  them.
- **Running the same chain twice at once is refused** (409, with the id of the run already in
  flight): two runs of one line would fight over the same worktree and the same files.
- **Two flows waiting for each other are refused where they are drawn.** An arrow that would
  close a loop between flows — in the Triggers modal or on the Planned canvas
  (`services/triggers.would_cycle`) — is answered with a 400 and the path (*One → Two → Three
  → One*). Such a pair used to be accepted and then started each other forever.
- **A `flow_run` trigger with nothing to wait for reads “by hand”** instead of *“after a
  deleted flow”* — in the Planned list, in the chain line, in the flow's Triggers modal and in
  the trigger detail.

### Changed

- **Isolation is opt-in for flows — no worktree unless you ask.** The **Run** dialog no longer
  pre-ticks *Isolate the whole run in a git worktree* and no longer pre-fills the **Inputs**
  box with a sample task: both start empty, as the run is expected to. Behind it the defaults
  moved with it — `FlowRunIn.isolate` is `false` (`api/routes/schemas.py`), the engine only
  creates a worktree when `context.isolate` says so (`flows/engine.py`), and a run started by
  a trigger takes the trigger's own `isolate` column (**off** by default,
  `services/triggers.py: fire`). Rationale: a chain of runs — *this flow after that one* — or a
  cron schedule used to leave one `git worktree` behind per firing. The switches stay: one
  checkbox per run in the dialog, one per trigger in the Triggers modal (`isolate` in
  `TriggerIn`/`TriggerUpdateIn`, a `worktree` chip in the list), and the choice travels in a
  backup (export/import in `services/transfer.py`). Existing triggers are migrated to
  `isolate = false` — tick the box where you want the old behaviour.

- **The last of the Polish — the code and the interface speak English.** Comments and
  docstrings across the backend, the engines and the worker, the log lines (`"komenda …"` →
  `"command …"`), the error messages (`"nieznany silnik"` → `"unknown engine"`, `"cykl"` →
  `"cycle"`) and the strings the UI still showed in Polish — labels and toasts (**Silnik** →
  **Engine**, **Edytor** → **Edit**, **zatwierdzone** → **approved**, **Skopiowane** →
  **Copied**) — are in English now. Two of them reach beyond the pixel: the section headings
  `compose_prompt` prepends to a prompt changed with them (`# Rola i zasady` →
  `# Role and rules`, `# Kontekst dodatkowy` → `# Additional context`, `engines/base.py`),
  and the tool card a timeline files an orphan result under is called **result** instead of
  *wynik* (`turn-flow.js`, `views/chat.js`). The agent's prompt lands in the node's **Prompt**
  field — the flow docs called it *Polecenie* — and the cycle tests look for the path separator
  instead of the word "cykl".

- **A confirmation asks in the app's voice.** The last two native `confirm()` boxes —
  the chat's *"Delete this chat together with its transcript?"* and the environments
  view's *"Delete this variable?"* / *"Delete the whole set?"* — now open the styled
  confirmation modal (`confirmAction`, `ui.js`) instead of the browser's grey one, so
  every deletion in the interface asks the same way.

### Fixed

- **The README's screenshot links were dead.** It pointed at `docs/screens/12…18-*.png`
  (`ui_smoke.py` writes them on the machine that runs the test; only `02-chat.png` is
  committed). The references are gone — the Tests section already says where the script
  saves its screenshots.
- **The link to `PLANNING.md` was dead.** The file now exists: the prioritized roadmap
  (migrations, worker file transfer, approval-rule UI, Codex bridge, flow loops, FTS,
  trigger follow-ups) this CHANGELOG announced when the README started linking it.
- **The version disagreed with itself.** `GET /api/system` and the OpenAPI docs answered
  `0.1.0`, `.version` said `0.0.1`, and the header of this file described the file instead
  of the code. One source now: both endpoints read `.version`, which carries `0.1.0` — the
  value the code implements (a description never overrules the code).
- **The README said the approval bridge waits `900 s`; the code waits `600`.**
  `APPROVAL_TIMEOUT_S` defaults to 600 in `config.py` — the description follows the code.
  `.env.example` also documents the four settings it was missing: `APPROVAL_TIMEOUT_S`,
  `SYQENZA_PUBLIC_URL`, `EVENT_RETENTION_DAYS`, `EVENT_FLUSH_MS`.
- **One worker script instead of two.** `run-worker-py312.sh` differed from
  `run-worker.sh` by a single line (the `python3.12` fallback); `run-worker.sh` now walks
  `python3`, `python3.13`, `python3.12`, `python3.11` and takes the first that is Python
  3.11+ (`$PYTHON` still wins when set), and the duplicate is gone.
- **`repro_flow_edges.py` left the test suite** for `scripts/`, next to the other scripts
  that talk to a running server; pytest never collected it (it is not `test_*`).
- **A long project name no longer crushes the agent (or command) card.** The scope chip
  truncates to a sane width — full name in the tooltip — and sits in the wrapping badge
  row instead of the card header, so a name like "Agents orchestrator NFS" stretches
  nothing and the agent's title and slug keep their space.
- **Typing in the canvas inspector no longer blows the stack.** `renderInspector` commits
  the focused field before it replaces the panel (`commitFocusedField`,
  `views/flow-canvas.js`) — and the handler of that field usually ends in a re-render of
  its own, which committed the same field again (still in the DOM, still focused), whose
  handler rendered again: *Maximum call stack size exceeded*, twice per edit. Every
  `change` in the node panel hit it (a label, a prompt, a select) and so did the arrow of
  a chain; the value was committed and drawn before the stack ran out, which is why it
  read as a flicker rather than a failure. The commit now happens once.
- **Planned's canvas could be left, but not back.** "← list" set `location.hash` to
  `#/planned` — the hash the canvas was opened under — so no `hashchange` fired and
  nothing was drawn (`views/planned.js`). The canvas is a route of its own now
  (`#/planned/chains[/<chainId>]`), which also makes it a deep link; leaving with a
  drawing that is not saved asks first, on the way out — the nav is caught before the
  router replaces the view, since a question asked from a `hashchange` is one nobody can
  answer.
- **The network diagram framed nothing.** `GET /api/planned-runs` returned the chains
  beside the graph while `flow-diagram.js` looks for them inside it (`graph.chains`), so
  the frames the chains were drawn with never appeared. They are in the graph now
  (`api/routes/planned.py`).
- **Ctrl+C actually stops the server now.** The cron scheduler's sleep between ticks
  wrapped `asyncio.sleep` in `contextlib.suppress(asyncio.CancelledError)`
  (`services/triggers.py: scheduler_loop`) — so when the lifespan cancelled the task on
  shutdown, the cancel was swallowed inside the sleep and asyncio never re-delivered it:
  the task never finished, `await task` hung, and uvicorn sat forever at "Waiting for
  application shutdown" (a second Ctrl+C can't help there — no `force_exit` in that
  phase). It took a `kill -9`. The sleep is bare now, so the cancel lands. Two related
  snappiness fixes: the WebSocket pump (`api/ws.py: _pump`) races a persistent
  `ws.receive()` against the event queue, so a closed client is noticed immediately
  instead of at the next 25 s ping; and `run.py` sets `timeout_graceful_shutdown=10` so a
  stuck connection or background task is force-cancelled after 10 s.
- **A note no longer breaks the flow.** A note is a sticky note: it is never executed, so an
  edge that touches one is now an **annotation** — drawn dashed, without an arrowhead and
  without a condition — and it is invisible to the scheduling. Before, an agent with a note
  drawn in front of it waited for a node run that never existed, decided that no incoming
  edge was selected and was **skipped**; now it starts like any other root node. The flow
  also no longer *passes through* a note (`agent → note → agent` does not connect the two
  agents, see `flow_edges` in `flows/order.py`, used by the engine, the rerun plan, the
  validation and the canvas), the run diagram shows a note as "note — not a step" instead of
  "queued", and the note card carries a dashed frame and a "not a step" badge.

### Added

- **Planned can be drawn: chains of flows on the canvas.** **Planned → Draw chains**
  opens the flow editor's canvas in a planned mode (`#/planned/chains`,
  `views/planned.js`): the palette carries the *flows*, you drop one on another to
  connect them, click an arrow to say what starts the flow it leads into — after the
  previous one finished, on a cron, on a webhook — name the line and save. The canvas
  (`views/flow-canvas.js`) grows a second subject: a **chain** is a frame around its
  flows, with its name on the strip, an arrow per step and the trigger of every step
  read back from the server, so the line is redrawn the way it was drawn (its ports
  travel with the step). A new line, a duplicate, a rename, a switch and a delete all
  live on the canvas; **Save** writes every line and leaves you on it — where the flows
  were drawn is kept.
  Behind it, `flow_chains` (`models.py`) and `api/routes/chains.py`: the flows in order,
  each with the trigger that starts it, and **nothing new runs because of it** — every
  arrow is an ordinary `Trigger`, the one the flow's Triggers modal lists and the
  scheduler fires, so a step that already has one keeps it (and takes what the arrow now
  says onto it: a cron where "after the previous flow" was, another outcome, a line
  redrawn around a different flow before it) instead of growing a twin. Deleting a
  drawing leaves its triggers — they are the schedule now. A backup carries the chains
  (`services/transfer.py`: the section after `triggers`, both references remapped, a
  step whose flow or trigger did not travel dropping out of the line). The network
  diagram frames the lines it is given (`graph.chains`). 23 tests in
  `backend/tests/test_chains.py`.
- **Planned runs — every schedule and every "after another flow" chain in one
  view.** The nav gains a **Planned** entry (`views/planned.js`): one list of every
  trigger of every flow — the next firing times of a cron, the flow and outcome a
  `flow_run` trigger follows, the enabled flag, the latest run and when it last
  fired. Picking one opens a **read-only diagram of the scheduling network** — flow
  nodes coloured by their latest run, arrows labelled with the outcome, the next
  firing time on every cron node — drawn on the same canvas the run diagram uses,
  which gains a `flow` node kind (`views/flow-diagram.js`, `--kind-flow` in
  `style.css`). One dependency-free endpoint feeds it — `GET /api/planned-runs`
  (`api/routes/planned.py`) — returning the trigger list, the graph between flows and
  the latest run of every flow in it (`node_runs`); disabled triggers wait in the list
  but drop out of the diagram. 5 tests in `backend/tests/test_planned_runs.py`.
- **Run from the flow card.** Every card in the Flows list gains a **Run** (▶)
  button next to the editor's: the **Run flow** dialog — the inputs, the
  worktree switch and *now* or *after another flow finishes* — is no longer
  hidden in the editor. It is extracted into a shared `runFlowModal`
  (`views/flows.js`) that both the editor and the card open, so the same inputs
  and the same chaining option travel whichever path you take.
- **Reasoning effort — how hard the model thinks.** Every agent gets an **effort**
  (`low` / `medium` / `high` / `xhigh` / `max`, or nothing — the CLI default) in its
  form (`agents.effort`, `api/routes/schemas.py`), and a flow node can **pin its own
  level** over the agent's — or pin the CLI default instead ("from the agent" is what
  a fresh node starts on). The engines carry it: Claude Code gets `--effort <level>`
  plus `CLAUDE_CODE_EFFORT_LEVEL` in the environment, so a build without the flag still
  honours the level (`engines/claude.py`), Codex a global `-c model_reasoning_effort=…`
  placed before `resume` (`engines/codex.py`). An unknown level is dropped rather than
  refused (`engines/base.py: clean_effort`) — a backup from a newer installation may
  carry a level this build does not know. The level travels in the worker payload and
  in the backup export/import (`services/transfer.py`); the Agents list, the canvas
  and the run diagram wear a ⚡ badge for it (`effort.js`, `flow-canvas.js`,
  `flow-diagram.js`). **The pin runs, it does not only show:** a node's choice is
  written onto its turn — `turns.effort`, `NULL` when the node follows its agent,
  `""` when it pins the CLI default, a level when it pins one
  (`flows/engine.py: turn_effort`, the column added by the migrator) — and the
  runner puts that on the request ahead of the agent's level, on the local path
  and in the payload sent to a remote machine (`runner.py`). Before, the pin was
  drawn on the node and quietly ignored at run time.
- **The run timeline opens — a click shows the prompt or the command behind a step.**
  Clicking a row in the timeline (or jumping to the node from the diagram) toggles a
  preview under it (`views/runs.js`): the prompt a finished node actually sent, or the
  template a queued one will render, next to the agent's system/skill prompt; a script
  node's command with its origin (a library command or typed inline, this machine or a
  remote one, the timeout); an approval's message; a note. Clicks on the row's own
  controls — buttons, the transcript and chat links, the output `<details>` — pass
  through.
- **Chaining flows: "start this flow when a run of that flow finishes"** — a third trigger
  kind (`flow_run`) next to cron and the webhook. It watches a chosen flow (`source_flow_id`)
  and an outcome (`any` / `succeeded` / `failed`, a cancelled run counting as failed); when a
  run of the watched flow reaches its final state, the engine starts a run of the dependent
  flow (`services/triggers.py: fire_flow_run_triggers`, called from `flows/engine.py:_finish`).
  The new run keeps `upstream: {flow_id, flow_name, flow_run_id, status}` in its context and
  the run view shows *"after a run of «…»"* plus a jump to the upstream run. The **Run** dialog
  now asks *when* to start: right away, or after another flow's run — with a live hint whether
  that flow is running now ("it starts the moment that run finishes") or not ("it waits for
  the next finished run"). It is a trigger, not a lock: the dependent flow can always be started
  by hand. A backup now carries the chain as well: the export keeps `source_flow_id` /
  `source_outcome` and the import remaps the watched flow to the local one.
  Also fixed `Trigger.last_flow_run_id`, which was always `null` because the id was
  read before the flush.
- **A Groups view — the library's own shelf** (`static/js/views/groups.js`, **Groups** in the
  left sidebar). Every saved group shows the nodes it holds (with their kinds), the node and
  edge counts and its date, and can be **renamed** or **deleted** from there — until now those
  two actions existed only in the editor's palette right-click. *Use in a flow…* asks which
  flow and opens its editor, where the group waits under *Groups*. Deleting a template leaves
  the flows that already inserted it untouched (an inserted group is a copy, not a link).
- **Submenus in the context menu** (`openMenu` in `static/js/ui.js`) — an entry can carry a
  flyout list (`submenu: [...]`), opened on hover or click, positioned to the right of its
  parent and clamped to the window; the menu scrolls when the list is longer than the screen,
  and **Esc closes the flyout first, then the menu**. The editor uses it to offer the
  **predefined agents and commands** straight from the canvas right-click (`Add agent`,
  `Add script`) instead of only a bare node, and the same way lists the **groups saved in the
  library** (*Insert a group from the library*).
- **Right-click menus in the flow editor** — the secondary button opens the menu of whatever
  is under the cursor: the canvas (add any node kind, group the selection, save it as a group,
  paste here, select all, auto layout, fit to view), a node (group, save as group, duplicate,
  copy, disconnect all edges, delete), an edge (the transition condition — `always`,
  after success / failure, an expression — reverse direction with a cycle check, delete) and a
  group frame (select its nodes, collapse/expand, rename, save to the library, remove the
  frame, delete the group with its nodes). The menu is a small generic component
  (`openMenu` in `static/js/ui.js`), so the rest of the app can reuse it.
- **Selecting several nodes and edges** — **Ctrl/Cmd+click** toggles an item, **Shift+drag**
  on the background marks a rectangle, **Ctrl+A** selects everything, **Esc** clears. The
  inspector switches to a selection panel (group / save as group / copy / delete), dragging
  any marked node moves the whole selection, and **Ctrl+C · Ctrl+V** copy a piece of a graph
  between flows (fresh keys, layout and prompts kept, groups recreated as frames). Deleting a
  selection cleans up the frames that pointed at the removed nodes; renaming a node's key
  follows into the groups.
- **Groups of nodes** — **Ctrl+G** (or the right-click menu) wraps the selected nodes in a
  named frame stored in the flow graph (`graph.groups`: `[{id, name, nodes, collapsed}]`).
  A group selects all its nodes on a title click, drags as one piece (also when one of its
  nodes is grabbed), collapses into a single tile (edges of the hidden nodes attach to the
  tile) and is purely organisational — the engine and the validation ignore it. The server
  normalises what it stores (`_groups` in `routes/flows.py`): members that do not exist are
  dropped, a node belongs to one group only, ids are unique, empty groups disappear. The run
  view draws the same frames, always expanded.
- **Group library — one group, many flows** — a group can be saved as a reusable template
  (`GET|POST /api/node-groups`, `GET|PATCH|DELETE /api/node-groups/{id}`, table
  `group_templates`); the palette of every flow editor lists them under **Groups**, so a
  group can be dragged (or double-clicked) into **any** flow: its nodes arrive with fresh
  keys, the layout, the prompts, the agent/command links and a frame named after the
  template. Renaming and deleting from the library sit in the palette's own right-click menu.
  The library is part of the backup (`node_groups` section of the transfer document — the
  imported nodes are re-pointed at the local agents and commands, 16 tests in
  `backend/tests/test_groups.py`).

- **Rerun from a node** — a run can start again **from a chosen agent / command / approval**
  node: that node and everything that (directly or not) depends on it are reset to `pending`
  and run a second time, while every step above keeps its result and is not touched — a
  mistake in step 3 no longer costs steps 1-2. New endpoint `POST /api/flow-runs/{id}/rerun`
  with `{"node_key": …}`, and a **rerun from here** button on every executable node of the run
  graph (on hover) plus in its timeline entry; a confirmation lists exactly the steps that
  will run, in order. The same `FlowRun` is reused (no duplicate history): the nodes of the
  rerun set are stopped first — their tasks *and* their turns, waiting for the turns to
  settle so a late `cancelled` write cannot swallow the reset — then their rows are cleared
  and the supervisor relaunched; it works on finished, failed, cancelled and still running
  runs. Notes are never part of a rerun (they are canvas annotations, not steps). The plan is
  computed in `backend/app/flows/order.py` (`downstream_of`) — same file as the execution
  order below; 17 tests in `backend/tests/test_flow_order.py`, an API smoke and a Playwright
  check cover it.
- **Steps of a run in execution order** — the list under the run graph follows the order in
  which the nodes actually run (topological: a node after everything it depends on, canvas
  order within one wave — `flows/order.py`, `execution_order`), not the order in which the
  engine happened to create the `NodeRun` rows; `GET /api/flow-runs/{id}` returns it as
  `execution_order` and `steps` (1-based numbers), and both the graph nodes and the timeline
  entries show their step number.

- **Deleting runs** — the **Runs** list gets a delete button per row and the run detail
  view a **Delete** button: `DELETE /api/flow-runs/{id}` removes the run with its node
  runs, the chat sessions the engine created for the agent nodes, and their turns and
  events (turns and events go through the foreign-key cascades; turns that belong to the
  run but have no session are collected by `node_run_id`). A still-running run gets a
  best-effort cancel of its active turns first, and the `flow:{id}` bus gets a
  `flow.deleted` event.
- **Flow sessions in Chats** — every node with a chat session (the agent nodes) in the run
  timeline gets an **open in chats** button that jumps to `#/chat/<session-id>` with the
  Chats sidebar switched to the **Flow sessions** tab, so the conversation behind the node
  opens directly.
- **Backup — the whole configuration as one JSON file** — tab **Backup** plus
  `GET/POST /api/transfer/…` (and `GET /api/transfer/sections` for the export form): export
  the definitions — projects, machines, env sets, agents, commands, flows, triggers — with
  per-section checkboxes and counts, and import them back into this or any other instance.
  Entities match by id, then by name (agents by slug); every reference (agent → project /
  machine / env set, command → machine, flow node → agent / command, trigger → flow) is
  remapped through the old → new id map, so a merge never duplicates; `on_match=update|skip`
  decides what happens to existing matches; dangling references become NULL. Machines and
  webhook triggers travel as **secret hashes** (the worker keeps its own secret file, outside
  callers keep their own secret — both keep working). Env secrets travel as plain values only
  with the "Secret values" toggle on; off, the import keeps the values already stored.
  Versioned document (`agent-orchestrator.transfer`, v1) — a foreign/newer file gets a clear
  400. The import report says created / updated / skipped / failed per section with item
  errors. The logic lives in `services/transfer.py` (`backend/tests/test_transfer.py`, 13
  tests); the e2e smoke does an export → re-import round-trip.
- **Predefined commands** — a library of named shell commands, the script-node twin of an
  agent definition: name, description, text, timeout and **the machine it runs on** (this
  computer or a remote one from Machines). `CRUD /api/commands` (the list reports
  `runner_name`/`runner_online` and the number of flow nodes using each command); a flow
  script node points at a definition via `command_id`, and the definition stays the source
  of truth (text, timeout and machine come from it, templates are rendered with the flow's
  context). The flow editor gained a **Commands** section in the palette and a
  *Predefined command* select in the inspector. Execution: a command with a machine is
  dispatched to the worker as a new **`script` job kind** (worker ≥ 1.1 — `WORKER_VERSION`
  bumped; older workers get a clear "too old" error instead of a KeyError) and runs on
  that machine; inline commands behave exactly as before (local, as written). Safety:
  `validate` flags dangling references, deleting a command still used by a flow node is
  refused (409), a machine with assigned commands cannot be deleted, and the worker hub
  now routes events per job id (several jobs in flight on one machine no longer mix
  sinks). The demo seed creates a "Run tests" command and uses it in the ready flow.
- **Triggers** — a flow can start itself: `cron` schedules (dependency-free five-field
  parser, background scheduler with per-minute dedup, invalid expressions auto-disabled)
  and `webhook`s (`POST /hooks/{id}` outside `/api`, secret shown once, `X-Trigger-Secret`
  or `?secret=`, JSON body under `inputs.payload`). CRUD under
  `/api/flows/{flow_id}/triggers`, manual **Fire** from the UI (Flows → Triggers).
- **CI** — `.github/workflows/ci.yml`: ruff + pytest, plus an e2e smoke job on the demo
  engine with no APP_TOKEN; exact-pinned `backend/requirements.txt` and
  `requirements-dev.txt`; ruff/pytest configuration in `pyproject.toml`.
- **`PLANNING.md`** — prioritized roadmap of the remaining gaps (migrations, worker file
  transfer, approval-rule UI, Codex bridge, flow loops, FTS, trigger follow-ups).

### Fixed

- **The Max turns field showed `40` for an unlimited agent** — the label was the typo
  "Max tur", and an agent with the *unlimited* checkbox set (`max_turns = 0`) displayed
  `40` in the disabled input, because `0 || 40` — a form that meant "no limit" looked
  like a finite cap of forty. The field now reads **Max turns** and, when unlimited,
  stays empty with an `∞` placeholder, so it shows what the checkbox says.

- **"Worktree isolation is off" was ignored for chats** — the **New chat** dialog had the
  checkbox hard-coded to `checked` and always sent it, so the session stored
  `isolate_worktree=True` and the agent's own setting never had a chance; there was also no
  way to change it afterwards (`PATCH /api/sessions/{id}` answered 405) although the chat
  header displayed the value. The dialog now follows the selected agent (with a hint when
  the agent works in the shared directory), the header chip is a button that switches the
  chat and persists it through the new `PATCH /api/sessions/{id}` (`title`,
  `isolate_worktree`, `working_dir`), and `PATCH /api/agents/{id}` uses
  `exclude_unset` — a partial update no longer resets `isolate_worktree` to the schema
  default `True`. `Runner._wants_isolation()` states the rule in one place (the chat
  decides, the agent is the fallback, `NULL` never means "isolate"), the runner logs which
  directory it chose, and `backend/tests/test_isolation.py` pins the resolution table plus
  the two routes (11 tests).

- **"interrupted (application shutdown)" on a turn that keeps working** — the message was
  the hard-coded label of *every* `CancelledError` reaching the job task, and a
  cancellation only ever changed a row in the database: the CLI runs in its own session
  (`start_new_session=True`) and a worker is a separate machine, so the agent kept
  editing files after the transcript had been closed. Three defects behind it:
  (1) `await` on the reader `gather` the timeout path had just cancelled raises
  `CancelledError` — a `BaseException`, which `suppress(Exception)` never caught — so a
  **timeout** escaped as a bogus cancellation and was reported as a shutdown (§
  `_drain` in `runner.py`, same fix in `worker.py`); (2) nothing stopped the engine on
  cancellation or on an exception in the middle of a turn — a turn that died on a
  database error left `claude` running to completion, invisibly (§ `Runner._stop_work`,
  plus `Task.cancelling()` to keep a *real* cancellation propagating);
  (3) a remote turn could not be cancelled at all — the worker knows the `cancel` frame
  but the server never sent it, and the worker only read its own `cancelled` flag after
  the CLI had exited (§ `RunnerHub.cancel`, `Worker.cancel`). Now: only a genuine
  shutdown says "interrupted (application shutdown)", any other cancellation says so
  explicitly, and the engine process (local process group or remote job) is stopped
  either way. 12 tests in `backend/tests/test_interruptions.py`.
- **A tool result with `U+0000` killed the turn** — PostgreSQL refuses `\u0000` in
  `jsonb` and in `text`, so one binary byte in a CLI line broke the batched INSERT into
  `run_events` (`DataError: unsupported Unicode escape sequence`) and, because that
  exception travelled up through the engine reader, the whole turn: the transcript
  stopped mid-sentence while the agent kept working. `app/sanitize.py` drops NUL bytes
  and replaces lone surrogates in every event payload, result text, stderr tail and
  error message; `EventSink.flush` no longer raises — a failed batch is retried row by
  row and only the row that still cannot be stored is dropped (the browser gets all
  events over the WebSocket anyway).

- **Migrations on PostgreSQL** — `./migrate.sh` died with `syntax error at or near
  "AUTOINCREMENT"`: the `schema_migrations` log table was created with the **SQLite DDL
  first**, and only afterwards did the code branch for PostgreSQL (drop it, recreate it
  with `BIGSERIAL`) — a branch that never got a chance to run, so on a fresh database the
  whole migration aborted **before `create_all`** and not even the tables were created (at
  startup the same crash was swallowed as a warning; new columns were never added). The log
  table is now created once, per dialect — `INTEGER PRIMARY KEY AUTOINCREMENT` on SQLite,
  `BIGSERIAL` + `TIMESTAMPTZ` on PostgreSQL — and the DROP-and-recreate hack is gone. Log
  checksums are stable too (`hash()` is salted per process — the same statement logged twice
  got two checksums; now `sha256`). `asyncpg` is pinned in `backend/requirements.txt`.
  Verified against a real PostgreSQL 12: fresh database → 20 tables, re-run → no-op, a
  dropped column → re-added and logged; regression tests in `backend/tests/test_migrate.py`.
- **Streams: the 64 KiB line limit is gone — no cap at all** — the 1.4 stopgap (a
  16 MiB `STREAM_LIMIT` plus tolerating an over-limit line) still had a ceiling: a
  stream-json line longer than it **killed the turn on the server** (the local runner
  in `runner.py` never had the guard — one big tool result took the whole turn down
  with `ValueError: Separator is found, but chunk is longer than limit`) and silently
  **dropped the line on the worker**. Both process readers now go through
  `app/lines.py::iter_lines`, which reads fixed chunks and splits them into lines —
  a line may be as long as memory allows, on both sides (`WORKER_VERSION` 1.5 —
  **restart `run-worker.sh` on every machine**). The server's WebSocket accepts
  frames up to 64 MiB (`ws_max_size` in `run.py`), and a regression test pushes a
  1 MiB line through a real subprocess (`backend/tests/test_lines.py`).
- **Flow editor: the node layout was thrown away on save** — the API stores the coordinates
  of a node as `position`, while the canvas dragged nodes around on flat `x`/`y` and sent
  those back; the server kept reading only `position`, so every save wrote `{0, 0}` and the
  editor re-laid the whole graph out (one row per level — unreadable on a wider flow). The
  canvas now adopts the stored `position` on load and writes it back on save, `POST/PATCH
  /api/flows` accepts a flat `x`/`y` pair as well, the read-only diagram on a run picks the
  stored coordinates up too, and leaving the editor with unsaved changes writes them back as
  a silent draft. The same whitelist also dropped the text of a **note** node and the
  **`join`** setting of a node with several inputs (the engine read it back as `all` every
  time) — both are stored now.
- **Worker: a turn that never finished on a remote machine** — the outbox flusher batched
  `event` messages, but when a `result` frame arrived in the middle of a batch (the job ends
  while the flusher is still writing the previous frame) it was re-emitted as an empty event
  frame instead of being sent. The server never received the result: the turn stayed
  `running` until timeout and the machine remained "busy" for every later dispatch. Now only
  `event` messages are batched; `result`/`pong`/`heartbeat` pass through untouched and in
  order (`WORKER_VERSION` 1.2 — **restart `run-worker.sh` on every machine**; regression
  tests in `backend/tests/test_worker_flusher.py`).

### Changed

- **Flow editor — pan, wheel zoom, four-sided ports, `on_success` by default, Ctrl+S
  keeps the caret** — the canvas behaves like the other node editors: dragging the
  background pans the diagram (grab/grabbing cursor, a plain click still clears the
  selection), and the wheel zooms without a modifier, anchored at the cursor. Every node
  now carries a connection dot on **each of its four sides**: a link can start from any
  port and land on any side (dropped on a node body, the nearest side is picked), the
  edge stores `from_port`/`to_port` (kept by `PATCH /api/flows/{id}`, drawn by the editor
  and by the read-only run diagram; edges saved before ports fall back to the side the
  layout direction implies), and the curve leaves each end through its side's normal.
  A new connection defaults to **`on_success`** instead of `always`. **Ctrl+S** no longer
  drops the focus while typing in an inspector field — the field's value is still
  committed before the save, and the caret goes back where it was.

- **Flow editor — the description as a full-row textarea** — the flow description moves out
  of the cramped meta row into a multi-line textarea spanning the whole row (a placeholder
  invites a short summary of what the flow does), and typing into the **name** or the
  description now raises the "● unsaved changes" badge too — before, only a canvas change
  did, so a renamed flow could be closed without a hint of unsaved edits.

- **Flow — the agent's prompt lands in the node** — picking an agent in a flow node (drag
  from the palette, or the *Agent* select in the inspector) copies the prompt from the agent's
  definition (`system_prompt`, falling back to `skill_prompt`) into **Prompt**. A text the
  user wrote themselves is kept — only an empty one, the default task text, or the previous
  agent's prompt is replaced (a toast says so). Since the role would otherwise be sent twice,
  `compose_prompt` skips a section the task text already carries
  (`backend/tests/test_engines.py`).
- **Security** — the app binds to `127.0.0.1` by default; exposing it (`APP_HOST` outside
  loopback) now generates a missing `APP_TOKEN` at startup (written to `.env`) and refuses
  to run without one; `init.sh` generates the token too; token checks use
  `hmac.compare_digest` (main + WebSocket).
- **Code layout** — `backend/app/api/routes.py` (1248 lines, 55 endpoints) split into the
  router package `backend/app/api/routes/` (system, projects, agents, approvals, runners,
  envs, sessions, flows, triggers); `from app.api.routes import AgentIn, browse_dirs` keeps
  working.

### Changed

- **Merge conflict resolver redesigned.** The window lists every file the
  merge touches (conflict, resolved, auto-merged) with the incoming commits
  behind each file. A conflicted file shows ours, result and theirs side by
  side; every line can be ticked on either side, each conflict has
  Ours / Both / Theirs / None, and F7 / Shift+F7 walk the open conflicts.
  Binary files and modify/delete conflicts take a whole side. The commit
  message is editable, and confirmations stay inside the window.

### Fixed

- **The resolver could write any file in the repository.** Paths from the
  browser are checked: only files of the open merge can be read or written,
  and `..` or absolute paths are refused.
- **Non-ASCII file names were not listed as conflicts** (git printed them as
  octal escapes).
- **A refused save or an error from the resolver ended in HTTP 500**; the
  reason now shows in the window.
- **Cancelling "Abort merge" closed the whole resolver**, because the
  confirmation was a second modal.

## [0.0.1] — 2026-12-17

First public snapshot: a complete, working local application for running and orchestrating
CLI agents (Claude Code, Codex) — not an MVP. Everything described below is implemented,
wired into the UI and covered by the test suite.

### Added

**Core and engine layer**
- FastAPI application (`backend/app`) with SQLite (WAL) by default and a configuration-only
  switch to PostgreSQL (`DATABASE_URL`); portable column types, no dialect-specific SQL.
- Durable job queue in the database: transactional claim, heartbeat, orphan recovery after a
  restart, global and per-agent concurrency limits, `SIGINT` → `SIGKILL` cancellation.
- Engine adapter layer with a common interface (`build_command`, `build_env`, `parse_line`)
  and three implementations: **Claude Code** (`claude -p --output-format stream-json`),
  **Codex** (`codex exec --json`, `resume <thread_id>`) and a **demo** engine that emulates a
  CLI without network or API keys.
- Normalized event stream shared by all engines (`session.init`, `message.delta`, `message`,
  `reasoning`, `tool.call`, `tool.result`, `file.change`, `plan.update`, `turn.completed`,
  `turn.failed`), replayable over WebSocket with `?since=seq`.
- Raw JSONL of every process kept in `data/logs/<turn_id>.jsonl`, so a parser drifting from a
  new CLI version can be debugged against real data.
- Additive schema migrations (`app/migrate.py`) with `--dry-run` and `--json`, logged in
  `schema_migrations`, executed automatically on startup.

**Agents, chats and configuration**
- Agents as definitions: name, description, emoji picked from a ~70-emoji grid, engine, model,
  system prompt, **working directory chosen in a built-in directory browser**
  (`GET /api/fs/browse`, git detection, write permissions, hidden directories), permission
  preset, runner (local or remote), turn limit (**`0` = unlimited**), budget, timeout.
- Chats where every message is one CLI turn: live transcript, **"thinking" / reasoning blocks
  visible as they stream**, tool calls, file changes, cost and token counters, raw process log,
  diff, cancel, retry, and one-click worktree merge into the repository.
- Permission presets instead of hand-written CLI flags: *read only* → *edit in directory* →
  *edit + network* → *no questions* (blocked until `ALLOW_YOLO=1`) → *yolo* (hidden).
- Projects with a `root_path`, validated so an agent can never run outside the configured
  directories.

**Flows (DAG) and the visual editor**
- Durable flows with persistent state: agent nodes, approval gates, script steps, notes,
  edge conditions (`always`, `on_success`, `on_failure`, expressions), node retry and timeout,
  parallel branches, and `Σ all` / `Σ any` joins.
- Structured output passing: a node with `output_schema` feeds the next node's prompt through
  sandboxed Jinja2 templates (`{{ inputs.task }}`, `{{ nodes.plan.output.plan }}`).
- Hand-written graphical editor (`views/flow-canvas.js`, zero libraries): palette of node types
  and agents, drag & drop with a 10 px grid, connecting through ports (cycles and duplicates
  rejected), property inspector, one-click variable insertion, auto layout, zoom, direction
  switch, Ctrl/Cmd+S and Delete.
- Flow validation endpoint, "insert example" chain (plan → gate → implementation → tests →
  review) and a per-flow run list.
- **Run graph** in the run details (`views/flow-diagram.js`): the same layout as the editor,
  status colours (running / waiting for approval / done / failed / skipped), traversed edges
  solid, conditions on labels, click a node → scroll to its timeline entry, zoom, layered
  fallback layout when a graph has no stored coordinates.

**Isolation, approvals, secrets**
- One `git worktree` per run (per flow run inside a flow), diff against the base commit, and a
  one-click **merge into the repository** (`git merge --no-ff`, dirty-repo guard, no automatic
  conflict resolution).
- Per-tool approvals for Claude Code through an MCP bridge (`tools/mcp_approval.py`, stdio
  JSON-RPC 2.0, no dependencies): the CLI asks, a card appears in the chat (**Allow / Deny /
  remember for this session**), the decision is returned as
  `{"behavior":"allow","updatedInput":…}` / `{"behavior":"deny","message":…}`, and a timeout or
  a broken link always means *deny* (fail-closed). "Remember" rules are stored per session.
- Environment library: named env sets attached to agents in order, stored with Fernet
  encryption (`SYQENZA_SECRET_KEY` or a generated `data/secret.key` with `0600`), values never
  returned by the API (masked `••••abc`), the base environment scrubbed of `APP_TOKEN`,
  `DATABASE_URL`, `SYQENZA_*`, `DATA_DIR`, and only key **names** recorded in the turn output.

**Remote machines**
- Worker client (`worker/worker.py` + `run-worker.sh`) that connects to the orchestrator over
  WebSocket (`/ws/runner`), so no ports are opened on the remote machine and NAT works.
- Client-secret authentication shown once (SHA-256 stored, constant-time comparison), instant
  revoke, live online/offline status, path mapping (`--path-map`), scope limits, concurrency
  limit, local worktrees, batched event streaming and the same adapters as the server.
- Turns are finalized identically whether they run locally or remotely (`runner_id`,
  `runner_name`, worktree, diff, log), and a dropped link is retried exactly once when **no**
  event arrived yet (25 s), never duplicating work.

**UI**
- Single-page UI in Jinja2 + hand-written ES modules — no Node, no bundler, no CDN.
- **Light and dark theme** (`static/js/theme.js`): `auto` | `light` | `dark`, stored in
  `localStorage['orch_theme']`, resolved into `<html data-theme>` before the first paint, a
  sun/moon toggle in the top bar, an **Appearance** card in Settings, and every colour defined
  as a CSS token so both palettes stay in sync.
- Views for agents, chats, flows, the canvas editor, runs (with the run graph), machines,
  environments and settings (engines, projects, appearance, app token, event log).
- Global event stream, toasts, modals, empty states and status badges with a single visual
  language shared by the editor and the read-only diagram.

**Operations, documentation, tests**
- Scripts: `./init.sh` (idempotent bootstrap, **no demo data** unless `--insert-demo`/`--seed`,
  `--reset`, `--no-venv`), `./run.sh` (`--port`, `--no-migrate`, `--insert-demo`),
  `./migrate.sh` (`--dry-run`, `--json`), `./run-worker.sh`, plus
  `scripts/seed_demo.py`, `scripts/e2e_smoke.py`, `scripts/reset-db.sh`, `scripts/dev.sh`.
  Every script resolves one interpreter (`$PYTHON` → `.venv/bin/python` → `python3`) and never
  needs `source activate`.
- Playground seed: a small git repository, three demo agents (Architect, Implementer, Reviewer)
  and the flow "Plan → approval → implementation → tests → review".
- `README.md` (features, engines, flows, remote machines, security, PostgreSQL switch, API
  overview, troubleshooting, known gaps), `PLAN.md` (architecture and delivery plan, decisions,
  deviations) and `docs/screens/*.png` with 17 screenshots, including both themes.
- **54 unit tests** (`backend/tests`: JSONL parsers on fixtures, templates and conditions, DAG
  readiness, secrets, the MCP bridge, worktree merge, turn resume, the directory browser,
  `max_turns=0`, reasoning events) and three end-to-end suites: `scripts/e2e_smoke.py`,
  `tests/ui_smoke.py` (12 Playwright steps, fails on any JS console error, regenerates the
  screenshots, verifies both themes), `tests/worker_smoke.py`, `tests/approval_smoke.py`.

### Security

- `APP_TOKEN` guards `/api` and the WebSocket endpoints once set; without it the app is meant
  for localhost only.
- "No questions" (`autonomous`) and "yolo" presets stay disabled until `ALLOW_YOLO=1`.
- Worktree isolation by default, path validation against `projects.root_path`, no raw shell
  interpolation of prompts.
- Secrets encrypted at rest, masked in every API response, never sent to a remote machine
  (variables are decrypted server-side), and never written to the audit log.
- Every consequential action (agent created, flow started, gate approved, approval decided)
  lands in `audit_log`.

### Changed

- **The product is English-only**: UI labels, JavaScript views, Python docstrings and comments,
  log lines, error messages, shell scripts, tests, demo data, `README.md` and `PLAN.md`. There
  is no i18n layer and no language switch.
- The version reported by the app is `0.0.1` (previously the placeholder `0.1.0`) — this is the
  first release, so the numbering starts at `0.0.1`.

### Fixed

Issues found and fixed while building this snapshot (kept here so the first release notes are
honest about the behaviour they guarantee):

- Duplicated chat events when the HTTP response and the WebSocket replay overlapped — events are
  now merged by `seq`.
- The machine secret was lost right after creation because the modal closed itself: the action
  now returns `false`, the list refreshes immediately and the warning states that closing the
  window means losing the secret for good.
- Deleting a machine was blocked by archived agents — they are now detached automatically;
  only active agents block the deletion (409 with a count).
- `POST /api/sessions` crashed (`project_id` was not a valid `ChatSession` column) — the model
  definition was corrected and the whole schema re-checked field by field.
- A remote turn could be dispatched twice when the worker reconnected — retries are now allowed
  only while no event has been received.
- `max_turns = 0` used to be treated as "use the default" — the adapters now omit
  `--max-turns` entirely and the queue enforces no interruption.
- Singular/plural counters (`1 chat` / `n chats`) and node key slugs with accented characters.

### Known limitations

- Remote machines: no tunneling (use HTTPS behind a reverse proxy on a public network), no file
  transfer other than the diff, and no server-side merge of a remote worktree.
- The approval bridge covers Claude Code only; `codex exec` has no equivalent, so there the
  permission preset and the sandbox apply.
- Migrations add tables and columns but never change types or drop columns.
- No full-text search in transcripts, no flow triggers (cron, git webhook), no loops in flows,
  no approval-rule management in the UI.
