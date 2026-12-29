// Agents view templates — pure HTML-returning functions.
// Markup for the agents list (cards + table rows) and the agent form body
// lives here; agents.js keeps the fetch logic and the event wiring. Helpers
// (esc, icon, scopeChip, renderTags) are imported so the templates stay
// self-contained and readable.

import { esc, icon, emptyState, listBar, moreMenu } from '../ui.js';
import { scopeChip } from '../context.js';
import { renderTags } from '../tags.js';
import { effortSelect } from '../views/effort.js';
import { attachedFilesHtml } from '../attached-files.js';

// Emoji picker list for the agent form. Single characters only (no ZWJ
// sequences) so they render everywhere, including older systems without a
// profession-family emoji font.
export const EMOJIS = [
  '🤖', '🛠️', '🧠', '💻', '👷', '🕵️', '🔬', '🏫', '📐', '🧩',
  '📚', '📝', '🔍', '🔎', '🧪', '⚙️', '🔧', '🔨', '🪛', '🧰',
  '🚀', '🛰️', '⚡', '🔥', '💡', '🎯', '🏗️', '🧱', '🗂️', '📦',
  '🧭', '🗺️', '📊', '📈', '💰', '⏱️', '📅', '✅', '⚠️', '🛡️',
  '🔐', '🔑', '🌐', '☁️', '🗄️', '🐳', '🐍', '🐙', '🦀', '🧬',
  '🎨', '🖌️', '🎬', '🎧', '📷', '✍️', '📖', '🗣️', '👀', '🫡',
  '⚖️', '🛰️', '🦉', '🐝', '🦊', '🐺', '🐧', '🦄', '🌈', '⭐',
];

// Permission presets — the four options shown in the agent form.
export const PRESets = {
  readonly: { label: 'Read only', desc: 'The agent reads the repo, it does not change files.' },
  'safe-edit': { label: 'Edit in directory', desc: 'Writes inside the workspace, commands from an allowlist.' },
  network: { label: 'Edit + network', desc: 'As above, plus network access (npm install etc.).' },
  autonomous: { label: 'No questions', warn: true, desc: 'No permission sandbox. Requires ALLOW_YOLO=1 in .env.' },
};

/** Everything an agent can do besides talking — the same menu on a card and in a row. */
const agentMenu = () => moreMenu([
  { label: 'Edit', attrs: 'data-act="edit"', icon: 'settings' },
  { label: 'Test', attrs: 'data-act="test"', icon: 'check' },
  { label: 'Versions', attrs: 'data-act="versions"', icon: 'history' },
  { label: 'Duplicate', attrs: 'data-act="duplicate"', icon: 'copy' },
  '-',
  { label: 'Archive', attrs: 'data-act="archive"', icon: 'folder' },
  { label: 'Delete', attrs: 'data-act="delete"', icon: 'x', danger: true },
]);

/** What deserves a badge: a problem, or something that differs from the ordinary agent. */
function agentBadges(agent, { engines, projects, runners }) {
  const engine = engines[agent.engine] || {};
  const runner = agent.runner_id ? (runners.find((r) => r.id === agent.runner_id) || { name: 'remote' }) : null;
  const filesOff = (agent.files || []).length && !agent.capabilities?.ingest;
  return `${engine.installed ? '' : `<span class="badge err dot" title="Its command line tool is not installed — see Settings">${esc(engine.label || agent.engine)} not installed</span>`}
    ${scopeChip(agent.project_id, { projects })}
    ${agent.permission_preset === 'autonomous' ? `<span class="badge warn">${icon('warning', 11)} ${esc(PRESets.autonomous.label)}</span>` : ''}
    ${runner ? `<span class="badge ${runner.online ? 'ok' : 'warn'} dot">${icon('machine', 11)} ${esc(runner.name)}</span>` : ''}
    ${filesOff ? `<span class="badge warn" title="Attachments is off, so its files are not sent">${icon('attach', 11)} files off</span>` : ''}
    ${agent.tags?.length ? renderTags(agent.tags) : ''}`;
}

/** Engine, model and use in one quiet line. */
function agentMeta(agent, engines) {
  const engine = engines[agent.engine] || {};
  return [engine.label || agent.engine, agent.model, agent.effort && `${agent.effort} effort`,
    `${agent.sessions} ${agent.sessions === 1 ? 'chat' : 'chats'}`].filter(Boolean).map(esc).join(' · ');
}

/** One agent as a grid card. `engines` maps engine name → info; `projects`
 *  and `runners` resolve the scope and machine badges. */
export function agentCardHtml(agent, { engines = {}, projects = [], runners = [] } = {}) {
  return `<div class="card" data-agent="${agent.id}" data-filter-name="${esc(agent.name)}" data-card='[data-act="edit"]' tabindex="0">
      <div class="card-top">
        <input type="checkbox" class="bulk-check" data-bulk-id="${agent.id}" title="Select agent">
        <div class="agent-avatar">${agent.emoji ? esc(agent.emoji) : icon('agent', 18)}</div>
        <div class="flex1"><b>${esc(agent.name)}</b>
          <div class="card-meta truncate">${agentMeta(agent, engines)}</div></div>
        ${agentMenu()}
      </div>
      <p class="card-desc">${esc(agent.description || 'No description')}</p>
      <div class="row wrap card-foot">
        <button class="btn small primary" data-act="chat">New chat</button>
        <span class="row wrap card-tags">${agentBadges(agent, { engines, projects, runners })}</span>
      </div>
    </div>`;
}

/** One agent as a table row (list mode). */
export function agentRowHtml(agent, { engines = {}, projects = [], runners = [] } = {}) {
  return `<tr data-agent="${agent.id}" data-filter-name="${esc(agent.name)}" data-card='[data-act="edit"]' tabindex="0">
      <td><input type="checkbox" class="bulk-check" data-bulk-id="${agent.id}" title="Select agent"></td>
      <td><div class="row"><div class="agent-avatar">${agent.emoji ? esc(agent.emoji) : icon('agent', 16)}</div>
        <div><b>${esc(agent.name)}</b><div class="card-meta">${agentMeta(agent, engines)}</div></div></div></td>
      <td class="tiny faint maxw-340 truncate" title="${esc(agent.description || '')}">${esc(agent.description || '')}</td>
      <td><span class="row wrap card-tags">${agentBadges(agent, { engines, projects, runners })}</span></td>
      <td class="right nowrap"><button class="btn small" data-act="chat">New chat</button> ${agentMenu()}</td>
    </tr>`;
}

/** The whole agents list view: the list bar, grid or table, and the archived
 *  section. `cards`/`listRows` are the pre-rendered per-agent markup. */
export function agentsListHtml({ agents, mode, cards, listRows, filtered = false }) {
  const active = agents.filter((a) => !a.is_archived);
  const archived = agents.filter((a) => a.is_archived);
  return `
    ${listBar({ key: 'agents', mode, tags: 'tag-filter-bar', select: true })}
    ${active.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th class="w-30"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Agent</th><th>Description</th><th></th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${cards}</div>`)
      : filtered ? emptyState('No matching agents', 'No agent carries the selected tags.')
        : emptyState('No agents yet', 'An agent is who does the work: a name, an engine and an instruction. The demo engine needs no account.',
          { label: 'Create an agent', click: '#new-agent' })}
    ${archived.length ? `<details class="mt-24"><summary class="faint pointer">Archived (${archived.length})</summary>
         <div class="row wrap mt-8">${archived.map((a) => `<button type="button" class="chip" data-filter-name="${esc(a.name)}" data-unarchive="${a.id}" title="Bring back">${esc(a.emoji)} ${esc(a.name)}</button>`).join('')}</div></details>` : ''}`;
}

/** The body of the New/Edit agent form modal. `a` is the agent being edited
 *  (or a default blank one for a new agent); the lookups resolve the scope,
 *  engine, environment and runner selects. `attached` is the set of env-set
 *  ids currently checked, so the env rows render as selected. */
export function agentFormBodyHtml(a, { projects = [], engines = {}, envSets = [], runners = [], attached = new Set(), scopeDefault = '' } = {}) {
  const turnsUnlimited = a.max_turns === 0;
  const caps = a.capabilities || {};
  const schemaText = caps.output && caps.output.schema
    ? JSON.stringify(caps.output.schema, null, 2) : '';
  const engineOptions = Object.entries(engines).map(([name, info]) =>
    `<option value="${name}" ${a.engine === name ? 'selected' : ''}>${esc(info.label)}${info.installed ? '' : ' (not installed)'}</option>`
  ).join('');

  return `<div class="two">
      <label class="field"><span class="lbl">Name</span>
        <input type="text" id="f-name" value="${esc(a.name)}" placeholder="e.g. Implementer">
      </label>
      <label class="field"><span class="lbl">Emoji</span>
        <div class="row gap-6">
          <input type="text" id="f-emoji" value="${esc(a.emoji)}" maxlength="4" class="flex1">
          <button type="button" class="btn small ghost" id="emoji-open" title="Pick from the list">${icon('grid', 14)} Pick</button>
        </div>
        <div class="emoji-panel" id="emoji-panel" hidden>
          ${EMOJIS.map((e) => `<button type="button" class="emoji" data-emoji="${e}">${e}</button>`).join('')}
        </div>
      </label>
    </div>
    <label class="field"><span class="lbl">Description</span>
      <input type="text" id="f-desc" value="${esc(a.description)}" placeholder="What this agent does">
    </label>
    <div class="field"><span class="lbl">Tags</span>
      <div id="f-tags"></div>
      <span class="hint">Colored labels shared by agents, flows, plans, sessions and chats —
        pick existing ones or type a new name to create it.</span>
    </div>
    <label class="field"><span class="lbl">Scope</span>
      <select id="f-project">
        <option value="" ${scopeDefault ? '' : 'selected'}>Global — usable in every project</option>
        ${projects.map((p) => `<option value="${esc(p.id)}" ${scopeDefault === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
      </select>
      <span class="hint">A <b>global</b> agent appears in every project. An agent bound to a
        <b>project</b> is visible and usable only while that project is the context
        (the switcher in the top right corner).</span>
    </label>
    <div class="two">
      <label class="field"><span class="lbl">Engine</span>
        <select id="f-engine">${engineOptions}</select>
      </label>
      <label class="field"><span class="lbl">Model (optional)</span>
        <input type="text" id="f-model" value="${esc(a.model)}" placeholder="CLI default">
      </label>
    </div>
    <label class="field" id="custom-engine-field"
      style="${a.engine === 'custom' ? '' : 'display:none'}">
      <span class="lbl">Command (custom engine)</span>
      <textarea id="f-command" class="mono minh-70"
        placeholder="mycli --prompt {prompt}">${esc((a.engine_opts || {}).command || '')}</textarea>
      <span class="hint">A shell command run for every turn.
        <span class="mono">{prompt}</span>, <span class="mono">{model}</span>,
        <span class="mono">{session_ref}</span> and <span class="mono">{cwd}</span>
        are substituted (shell-quoted); the prompt also arrives as
        <span class="mono">SYQENZA_PROMPT</span>. Output may be JSONL (the
        <span class="mono">demo</span> engine's line convention) or plain text —
        both stream into the chat.</span>
    </label>
    <label class="field"><span class="lbl">Reasoning effort</span>
      ${effortSelect('f-effort', a.effort)}
      <span class="hint">How hard the model thinks before it answers: more effort = better
        reasoning, more tokens and time. The CLI default applies when nothing is picked
        (Claude Code: <span class="mono">--effort</span>, Codex:
        <span class="mono">model_reasoning_effort</span>, OpenCode: passed through as
        <span class="mono">--variant</span>; other engines ignore it).</span>
    </label>
    <label class="field"><span class="lbl">Working directory</span>
      <div class="row gap-6">
        <input type="text" id="f-cwd" value="${esc(a.working_dir)}" placeholder="/home/you/projects/my-project" class="flex1">
        <button type="button" class="btn small ghost" id="cwd-open" title="Browse directories">${icon('folder', 13)} Choose…</button>
      </div>
      <span class="hint">Absolute path — where this agent's global chats work. A session
        created inside a project uses the project's directory instead.</span>
      <div class="dir-picker" id="dir-picker" hidden>
        <div class="row gap-6 items-center">
          <button type="button" class="btn small ghost" id="dir-up" title="Parent directory">↑</button>
          <input type="text" id="dir-path" class="mono flex1 fs-1" placeholder="/">
          <button type="button" class="btn small ghost" id="dir-go">Go</button>
          <button type="button" class="btn small ghost" id="dir-hidden" title="Show hidden directories">${icon('eye', 13)}</button>
        </div>
        <div class="dir-shortcuts" id="dir-shortcuts"></div>
        <div class="dir-list" id="dir-list"></div>
        <div class="row gap-6 mt-6">
          <button type="button" class="btn small primary" id="dir-pick">Use this directory</button>
          <span class="tiny faint flex1" id="dir-status"></span>
        </div>
      </div>
    </label>
    <label class="field"><span class="lbl">Permissions</span>
      <div class="presets" id="f-presets">
        ${Object.entries(PRESets).map(([key, p]) => `
          <label class="preset ${a.permission_preset === key ? 'sel' : ''}" data-preset="${key}">
            <input type="radio" name="preset" value="${key}" ${a.permission_preset === key ? 'checked' : ''}>
            <div><b>${esc(p.label)}</b><small>${esc(p.desc)}</small></div>
          </label>`).join('')}
      </div>
    </label>
    <label class="field"><span class="lbl">System prompt (role)</span>
      <textarea id="f-system" class="minh-110">${esc(a.system_prompt)}</textarea>
      <span class="hint">Prepended to every call, before the task itself.</span>
    </label>
    <label class="field"><span class="lbl">Extra context (optional)</span>
      <textarea id="f-skill" class="minh-70">${esc(a.skill_prompt)}</textarea>
    </label>
    <div class="three">
      <label class="field"><span class="lbl">Max turns</span>
        <input type="number" id="f-maxturns" value="${turnsUnlimited ? '' : (a.max_turns || 40)}"
               placeholder="${turnsUnlimited ? '∞' : ''}" min="1" max="10000"
               ${turnsUnlimited ? 'disabled' : ''}>
        <label class="tiny flex gap-6 items-center mt-6">
          <input type="checkbox" id="f-unlimited" ${turnsUnlimited ? 'checked' : ''} class="w-auto">
          <span>unlimited</span>
        </label>
      </label>
      <label class="field"><span class="lbl">USD budget (0 = none)</span>
        <input type="number" id="f-budget" value="${a.max_budget_usd ?? ''}" step="0.5" min="0">
      </label>
      <label class="field"><span class="lbl">Turn timeout (s)</span>
        <input type="number" id="f-timeout" value="${a.turn_timeout_s}" min="30">
      </label>
    </div>
    <label class="field"><span class="lbl">Chats working at once</span>
      <input type="number" id="f-concurrency" value="${a.concurrency_limit || 1}" min="1" max="100"
             class="maxw-140">
      <span class="hint">How many chats of this agent may run a turn at the same time. Flow steps
        are not held back by this — their limits are in Settings → Parallel work.</span>
    </label>
    <label class="field flex gap-8 items-start">
      <input type="checkbox" id="f-bridge" ${a.approval_bridge ? 'checked' : ''} class="w-auto mt-4">
      <span>Ask me before every new command <span class="tiny faint">(MCP bridge, Claude Code only)</span>
        <span class="hint block">When the agent wants a tool outside the allowlist, an
          "Allow / Deny" card appears in the chat. Without this the CLI follows the permission preset.</span></span>
    </label>
    <label class="field flex gap-8 items-center">
      <input type="checkbox" id="f-isolate" ${a.isolate_worktree ? 'checked' : ''} class="w-auto">
      <span>Isolate the work in a git worktree (recommended)</span>
    </label>
    <div class="field">
      <span class="lbl">Capabilities <span class="tiny faint">— optional, composed freely</span></span>
      <label class="tiny flex gap-6 items-start">
        <input type="checkbox" id="f-cap-vars" ${caps.input_vars ? 'checked' : ''} class="w-auto mt-2">
        <span><b>[[KEY]] variables</b>
          <span class="hint block">The composer shows a variables button; every [[KEY]]
            in the prompt is bound from the session map, and an unbound key refuses the turn.</span></span>
      </label>
      <label class="tiny flex gap-6 items-start mt-8">
        <input type="checkbox" id="f-cap-ingest" ${caps.ingest ? 'checked' : ''} class="w-auto mt-2">
        <span><b>Attachments</b>
          <span class="hint block">Files picked next to Send are copied into the working
            directory (the folder below, created when missing) before the turn runs. Only an agent
            with this on gets files at all: its own attached files and those of a flow or a run.</span></span>
      </label>
      <div id="ingest-fields" style="display:${caps.ingest ? '' : 'none'}">
        <label class="field mt-4">
          <span class="lbl">…inside folder (empty = the working directory itself)</span>
          <input id="f-ingest-folder" value="${esc(caps.ingest ? (caps.ingest.folder || '') : '')}" placeholder="docs">
        </label>
        <div class="field">
          <span class="lbl">Attached files <span class="tiny faint">— optional</span></span>
          ${attachedFilesHtml('agent-form')}
          <span class="hint">Every chat and flow step of this agent gets them: copied into
            <span class="mono">agent-files/</span> in the working directory for the turn (git ignores
            that folder) and removed after it, named in the prompt. Remote machines do not receive
            them.</span>
        </div>
      </div>
      <label class="tiny flex gap-6 items-start mt-8">
        <input type="checkbox" id="f-cap-review" ${caps.review ? 'checked' : ''} class="w-auto mt-2">
        <span><b>PR review</b>
          <span class="hint block">The git diff against the base ref rides along as
            [[DIFF]] / [[BASE]] / [[HEAD]]; the answer must end with a JSON verdict — stored on the
            turn and pushed to the notification webhook.</span></span>
      </label>
      <label class="field" id="review-base-field" style="display:${caps.review ? '' : 'none'};margin-top:4px">
        <span class="lbl">Base ref</span>
        <input id="f-review-base" value="${esc(caps.review ? (caps.review.base || 'main') : 'main')}" placeholder="main">
      </label>
      <label class="tiny flex gap-6 items-start mt-8">
        <input type="checkbox" id="f-cap-output" ${caps.output ? 'checked' : ''} class="w-auto mt-2">
        <span><b>Structured output</b>
          <span class="hint block">A JSON schema — enforced natively where the engine can,
            via an instruction everywhere else; the parsed object merges into the session variables
            (so the next turn binds [[field]]) and lands as an artifact.</span></span>
      </label>
      <label class="field" id="output-schema-field" style="display:${caps.output ? '' : 'none'};margin-top:4px">
        <span class="lbl">JSON Schema (object)</span>
        <textarea id="f-output-schema" rows="4"
          placeholder='{"type":"object","required":["name"],"properties":{"name":{"type":"string"}}}' class="mono fs-1">${esc(schemaText)}</textarea>
      </label>
    </div>
    <label class="field"><span class="lbl">Where this agent should run</span>
      <select id="f-runner">
        <option value="" ${a.runner_id ? '' : 'selected'}>This machine (local)</option>
        ${runners.filter((r) => r.status !== 'revoked').map((r) =>
          `<option value="${r.id}" ${a.runner_id === r.id ? 'selected' : ''}>${esc(r.name)}${r.online ? ' — online' : ' — offline'}</option>`).join('')}
      </select>
      <span class="hint">A remote machine requires <span class="mono">run-worker.sh</span> to be running
        (Machines tab). A flow works regardless of where each agent lives — you can
        mix agents from different computers in one graph.</span>
    </label>
    <div class="field">
      <span class="lbl">Environment variables (library)</span>
      ${envSets.length ? `<div class="env-pick">
        ${envSets.map((set) => `<label class="env-opt ${attached.has(set.id) ? 'sel' : ''}">
          <input type="checkbox" value="${set.id}" ${attached.has(set.id) ? 'checked' : ''} class="w-auto">
          <span><b>${esc(set.name)}</b>
            <small class="dim">${set.vars.length} vars · ${esc((set.vars || []).map((v) => v.key).join(', ') || 'empty')}</small></span>
        </label>`).join('')}
      </div>` : '<p class="hint">You have no sets yet. Create them in the <a href="#/envs">Environments</a> tab.</p>'}
      <span class="hint">The selected sets are exported into the process on every run.</span>
    </div>`;
}
