import { api } from '../api.js';
import { attachedFilesHtml, attachmentBoxes, fileEntries } from '../attached-files.js';
import { esc, icon, modal, toast, confirmAction, emptyState, viewMode, viewToggle, wireViewToggle, filterBox, wireFilter, infoButton, bulkBarHtml, wireBulkBar, bulkReport } from '../ui.js';
import { currentProjectId, currentProject, ctxQuery, scopeChip } from '../context.js';
import { effortSelect } from './effort.js';
import { openVersions } from './versions.js';
import { fetchTags, mountTagPicker, renderTags, tagDotHtml } from '../tags.js';

// Tag filter (OR logic) for the list: kept across re-renders so toggling a
// chip refetches with the selection instead of losing it.
let agentTagFilter = [];

const tagFilterQuery = (ids) => ids.map((id) => `&tag_ids=${encodeURIComponent(id)}`).join('');
const sameIdSet = (a = [], b = []) => a.length === b.length && a.every((id) => b.includes(id));

/** Fill a `.tag-filter-bar` placeholder with one toggle chip per tag.
 *  A failed or empty tag load leaves the bar hidden and the list untouched. */
async function wireTagFilterBar(bar, { selected, onChange }) {
  let tags = [];
  try { tags = await fetchTags(); } catch { return; }
  if (!bar?.isConnected || !Array.isArray(tags) || !tags.length) {
    if (bar) bar.hidden = true;
    return;
  }
  const paint = (current) => {
    bar.innerHTML = `<span class="tiny faint">Tags</span>`
      + tags.map((t) => `<button type="button" class="chip tag-filter-chip${current.includes(t.id) ? ' on' : ''}" `
        + `data-tag-filter-id="${esc(t.id)}" aria-pressed="${current.includes(t.id)}" `
        + `title="Show only items with this tag">${tagDotHtml(t)}<span class="chip-lbl">${esc(t.name)}</span></button>`).join('')
      + (current.length ? `<button type="button" class="btn small ghost" data-tag-filter-clear>Clear</button>` : '');
    bar.querySelectorAll('[data-tag-filter-id]').forEach((btn) => {
      btn.onclick = () => {
        const id = btn.dataset.tagFilterId;
        onChange(current.includes(id) ? current.filter((x) => x !== id) : [...current, id]);
      };
    });
    const clear = bar.querySelector('[data-tag-filter-clear]');
    if (clear) clear.onclick = () => onChange([]);
  };
  paint(selected);
}

// Single characters only (no ZWJ sequences) — such emoji render everywhere,
// including older systems and browsers without a profession-family emoji font.
const EMOJIS = [
  '🤖', '🛠️', '🧠', '💻', '👷', '🕵️', '🔬', '🏫', '📐', '🧩',
  '📚', '📝', '🔍', '🔎', '🧪', '⚙️', '🔧', '🔨', '🪛', '🧰',
  '🚀', '🛰️', '⚡', '🔥', '💡', '🎯', '🏗️', '🧱', '🗂️', '📦',
  '🧭', '🗺️', '📊', '📈', '💰', '⏱️', '📅', '✅', '⚠️', '🛡️',
  '🔐', '🔑', '🌐', '☁️', '🗄️', '🐳', '🐍', '🐙', '🦀', '🧬',
  '🎨', '🖌️', '🎬', '🎧', '📷', '✍️', '📖', '🗣️', '👀', '🫡',
  '⚖️', '🛰️', '🦉', '🐝', '🦊', '🐺', '🐧', '🦄', '🌈', '⭐',
];

const PRESets = {
  readonly: { label: 'Read only', desc: 'The agent reads the repo, it does not change files.' },
  'safe-edit': { label: 'Edit in directory', desc: 'Writes inside the workspace, commands from an allowlist.' },
  network: { label: 'Edit + network', desc: 'As above, plus network access (npm install etc.).' },
  autonomous: { label: 'No questions', warn: true, desc: 'No permission sandbox. Requires ALLOW_YOLO=1 in .env.' },
};

export async function agentsView(_args, ctx) {
  const mode = viewMode('agents', 'grid');
  const projectId = currentProjectId();
  const projectName = currentProject()?.name || 'project';
  ctx.setChrome('Agents', viewToggle('agents', mode)
    + `<button class="btn primary" id="new-agent">+ New agent</button>`,
    infoButton(`An agent is a definition: engine (Claude Code / Codex), model, role prompt and a permission set.
      Every session and every flow run creates its own session inside that agent.
      ${projectId
        ? `Showing only the agents of <b>${esc(projectName)}</b> — global agents are offered in the flow editor, not listed here.`
        : 'You are in <b>Global</b> context — only global agents are listed here; project agents show up when that project is selected in the switcher (top right).'}`));
  wireViewToggle(() => agentsView(_args, ctx));
  // The list shows only the context's own agents: a project lists its own
  // (strict), Global lists the global ones. Global agents are offered where
  // they are used — in the flow editor's panel, not here.
  const [agents, projects, engineInfo, envSets, runners] = await Promise.all([
    api.get(`/api/agents?${ctxQuery()}&strict=true${tagFilterQuery(agentTagFilter)}`), api.get('/api/projects'),
    api.get('/api/system/engines'), api.get('/api/env-sets'), api.get('/api/runners'),
  ]);
  if (ctx.stale) return;
  const engines = {};
  (engineInfo.engines || []).forEach((e) => { engines[e.name] = e; });

  const cards = agents.filter((a) => !a.is_archived).map((agent) => {
    const engine = engines[agent.engine] || {};
    const ready = engine.installed;
    const preset = PRESets[agent.permission_preset] || { label: agent.permission_preset };
    return `<div class="card" data-agent="${agent.id}" data-filter-name="${esc(agent.name)}">
      <div class="row">
        <input type="checkbox" class="bulk-check" data-bulk-id="${agent.id}" title="Select agent">
        <div class="agent-avatar">${agent.emoji ? esc(agent.emoji) : icon('agent', 18)}</div>
        <div class="flex1">
          <b>${esc(agent.name)}</b>
          <div class="tiny faint mono" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(agent.slug)}</div>
        </div>
        ${ready ? '<span class="badge ok dot">ready</span>' : '<span class="badge err dot">no CLI</span>'}
      </div>
      <p class="muted" style="font-size:12.5px;min-height:34px;margin:8px 0">
        ${esc(agent.description || 'no description')}
      </p>
      <div class="row wrap card-tags" style="margin-bottom:10px">
        ${scopeChip(agent.project_id, { projects })}
        <span class="badge accent">${esc(engine.label || agent.engine)}</span>
        ${agent.model ? `<span class="badge mono">${esc(agent.model)}</span>` : ''}
        ${agent.effort ? `<span class="badge effort" title="Reasoning effort">${icon('bolt', 11)} ${esc(agent.effort)}</span>` : ''}
        <span class="badge${preset.warn ? ' warn' : ''}">${preset.warn ? icon('warning', 11) : ''} ${esc(preset.label)}</span>
        ${agent.runner_id
          ? `<span class="badge ${(runners.find((r) => r.id === agent.runner_id) || {}).online ? 'ok' : 'warn'} dot">${icon('machine', 11)} ${esc((runners.find((r) => r.id === agent.runner_id) || {}).name || 'remote')}</span>`
          : ''}
        ${(agent.env_sets || []).length
          ? `<span class="badge ok" title="${esc((agent.env_sets || []).map((e) => e.name).join(', '))}">${icon('env', 11)} ${(agent.env_sets || []).length} env</span>`
          : ''}
        ${(agent.files || []).length
          ? `<span class="badge${agent.capabilities?.ingest ? '' : ' warn'}" title="${esc(fileEntries(agent.files).map((e) => e.name).join(', '))}${
            agent.capabilities?.ingest ? '' : ' — not sent: Attachments is off'}">${icon('attach', 11)} ${agent.files.length} file${agent.files.length === 1 ? '' : 's'}${
            agent.capabilities?.ingest ? '' : ' · off'}</span>`
          : ''}
        <span class="badge">${agent.sessions} ${agent.sessions === 1 ? 'session' : 'sessions'}</span>
      </div>
      ${agent.tags?.length ? `<div style="margin:-2px 0 10px">${renderTags(agent.tags)}</div>` : ''}
      <div class="row wrap card-foot">
        <button class="btn small primary" data-act="chat">Open chat</button>
        <button class="btn small" data-act="edit">Edit</button>
        <button class="btn small" data-act="test">Test</button>
        <button class="btn small ico-only" data-act="versions" title="Definition versions — what ran, what changed, roll back" aria-label="Definition versions">${icon('history', 12)}</button>
        <button class="btn small ico-only" data-act="duplicate" title="Duplicate this agent" aria-label="Duplicate this agent">${icon('copy', 12)}</button>
        <button class="btn small ghost right" data-act="archive">Archive</button>
        <button class="btn small danger" data-act="delete" title="Delete the agent and its sessions">Delete</button>
      </div>
    </div>`;
  }).join('');

  // The same agents as one row each — every data-act button the bindings below
  // expect is present, so either layout wires up the same way.
  const listRows = agents.filter((a) => !a.is_archived).map((agent) => {
    const engine = engines[agent.engine] || {};
    const preset = PRESets[agent.permission_preset] || { label: agent.permission_preset };
    return `<tr data-agent="${agent.id}" data-filter-name="${esc(agent.name)}">
      <td><input type="checkbox" class="bulk-check" data-bulk-id="${agent.id}" title="Select agent"></td>
      <td><div class="row" style="gap:8px;align-items:center">
        <div class="agent-avatar">${agent.emoji ? esc(agent.emoji) : icon('agent', 16)}</div>
        <div><b>${esc(agent.name)}</b>
          <div class="tiny faint mono">${esc(agent.slug)}</div>
          ${agent.tags?.length ? `<div style="margin-top:4px">${renderTags(agent.tags)}</div>` : ''}</div>
      </div></td>
      <td class="tiny" style="white-space:nowrap">
        ${engine.installed ? '<span class="badge ok dot">ready</span>' : '<span class="badge err dot">no CLI</span>'}
        <span class="badge accent">${esc(engine.label || agent.engine)}</span>
        ${agent.model ? `<span class="badge mono">${esc(agent.model)}</span>` : ''}
        <span class="badge${preset.warn ? ' warn' : ''}">${esc(preset.label)}</span>
        ${scopeChip(agent.project_id, { projects })}
      </td>
      <td class="tiny faint" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
        title="${esc(agent.description || '')}">${esc(agent.description || 'no description')}</td>
      <td class="tiny" style="white-space:nowrap">${agent.sessions} session(s)</td>
      <td class="right" style="white-space:nowrap">
        <button class="btn small primary" data-act="chat">Open chat</button>
        <button class="btn small" data-act="edit">Edit</button>
        <button class="btn small" data-act="test">Test</button>
        <button class="btn small ico-only" data-act="versions" title="Definition versions — what ran, what changed, roll back" aria-label="Definition versions">${icon('history', 12)}</button>
        <button class="btn small ico-only" data-act="duplicate" title="Duplicate this agent" aria-label="Duplicate this agent">${icon('copy', 12)}</button>
        <button class="btn small ghost" data-act="archive">Archive</button>
        <button class="btn small danger" data-act="delete">Delete</button>
      </td>
    </tr>`;
  }).join('');

  ctx.view.innerHTML = `
    <div class="tag-filter-bar" id="tag-filter-bar" style="margin-bottom:10px"></div>
    ${agents.length ? filterBox('agents') + bulkBarHtml() : ''}
    ${agents.filter((a) => !a.is_archived).length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th style="width:30px"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Agent</th><th>Engine</th><th>Description</th><th>Sessions</th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${cards}</div>`)
      : emptyState('No agents yet', 'Create your first agent — e.g. "Implementer" on the demo engine, to try the app without tokens.')}
    ${agents.some((a) => a.is_archived)
      ? `<h3 style="margin:22px 0 8px;font-size:13px" class="faint">Archived (${agents.filter((a) => a.is_archived).length})</h3>
         <div class="row wrap">${agents.filter((a) => a.is_archived)
            .map((a) => `<span class="chip" data-filter-name="${esc(a.name)}" data-unarchive="${a.id}" title="Click to unarchive" style="cursor:pointer">${esc(a.emoji)} ${esc(a.name)}</span>`).join('')}</div>`
      : ''}
  `;

  document.getElementById('new-agent').onclick = () => openAgentForm(null, projects, engines, ctx, envSets, runners);
  const tagBar = ctx.view.querySelector('#tag-filter-bar');
  if (tagBar) wireTagFilterBar(tagBar, {
    selected: agentTagFilter,
    onChange: (ids) => { agentTagFilter = ids; agentsView(_args, ctx); },
  });
  wireFilter(ctx.view, 'agents');
  ctx.view.querySelectorAll('[data-unarchive]').forEach((chip) => {
    chip.onclick = async () => {
      const agent = agents.find((a) => a.id === chip.dataset.unarchive);
      if (!await confirmAction(
        `Unarchive agent "${agent.name}"? It returns to the active list.`, 'Unarchive')) return;
      try {
        await api.post(`/api/agents/${agent.id}/unarchive`);
        toast('Agent unarchived', 'ok');
      } catch (err) {
        toast(err.message || 'Could not unarchive the agent', 'err');
        return;
      }
      agentsView(_args, ctx);
    };
  });
  wireBulkBar(ctx.view, {
    selected: new Set(), projects,
    onDelete: async (ids) => {
      if (!await confirmAction(
        `Delete ${ids.length} agent(s) permanently? Their sessions and history go with them — `
        + 'this cannot be undone. A flow that still uses an agent must be edited first.',
        'Delete')) return;
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.del(`/api/agents/${id}?permanent=true`))), 'agent',
        () => agentsView(_args, ctx));
    },
    onMove: async (ids, projectId) => {
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.patch(`/api/agents/${id}/project`, { project_id: projectId }))), 'agent',
        () => agentsView(_args, ctx));
    },
  });

  ctx.view.querySelectorAll('[data-agent]').forEach((card) => {
    const agent = agents.find((a) => a.id === card.dataset.agent);
    card.querySelector('[data-act="edit"]').onclick = () => openAgentForm(agent, projects, engines, ctx, envSets, runners);
    card.querySelector('[data-act="versions"]').onclick = () => openVersions({
      kind: 'agent', id: agent.id, name: agent.name,
      onChanged: () => agentsView(_args, ctx),
    });
    card.querySelector('[data-act="duplicate"]').onclick = async (event) => {
      event.currentTarget.disabled = true;
      try {
        const copy = await api.post(`/api/agents/${agent.id}/duplicate`);
        toast(`Created “${copy.name}”`, 'ok');
      } catch (err) {
        toast(err.message || 'Could not duplicate the agent', 'err');
      }
      agentsView(_args, ctx);
    };
    card.querySelector('[data-act="archive"]').onclick = async () => {
      if (!await confirmAction(`Archive agent "${agent.name}"?`, 'Archive')) return;
      await api.del(`/api/agents/${agent.id}`);
      toast('Agent archived', 'ok');
      agentsView(_args, ctx);
    };
    card.querySelector('[data-act="delete"]').onclick = async () => {
      const sessions = agent.sessions || 0;
      if (!await confirmAction(
        `Delete agent "${agent.name}" permanently? `
        + (sessions ? `${sessions} session(s) and their history go with it — ` : '')
        + 'this cannot be undone. A flow that still uses the agent must be '
        + 'edited first (the API refuses while it does).', 'Delete')) return;
      try {
        await api.del(`/api/agents/${agent.id}?permanent=true`);
        toast('Agent deleted', 'ok');
      } catch (err) {
        toast(err.message || 'Could not delete the agent', 'err');
        return;
      }
      agentsView(_args, ctx);
    };
    card.querySelector('[data-act="chat"]').onclick = async () => {
      // The session lands in the current context (project or global), same as
      // "+ New session" in the Sessions view.
      const session = await api.post('/api/sessions', {
        agent_id: agent.id, title: 'New session',
        project_id: currentProjectId() || null,
      });
      ctx.navigate(`#/sessions/${session.id}`);
    };
    card.querySelector('[data-act="test"]').onclick = async () => {
      const res = await api.post(`/api/agents/${agent.id}/smoke`);
      toast('Test started — opening the session', 'ok');
      ctx.navigate(`#/sessions/${res.session_id}`);
    };
  });
}

export function openAgentForm(agent, projects, engines, ctx, envSets = [], runners = []) {
  const isNew = !agent;
  const a = agent || {
    name: '', description: '', emoji: '🤖', engine: 'claude', model: '', effort: '',
    // project_id: null = global; the form's Scope select picks the project
    // (defaults to the current context for a new agent).
    system_prompt: '', skill_prompt: '', project_id: null, working_dir: '',
    permission_preset: 'safe-edit', isolate_worktree: true, max_turns: 40,
    max_budget_usd: null, turn_timeout_s: 1800, concurrency_limit: 1, engine_opts: {},
    env_sets: [], runner_id: null, capabilities: {},
  };
  const attached = new Set((a.env_sets || []).map((e) => e.id));
  const turnsUnlimited = a.max_turns === 0;
  const caps = a.capabilities || {};
  const schemaText = caps.output && caps.output.schema
    ? JSON.stringify(caps.output.schema, null, 2) : '';
  // A new agent joins the context you are working in (the switcher, top
  // right); an existing one keeps the scope it was saved with.
  const scopeDefault = isNew ? currentProjectId() : (a.project_id || '');
  const engineOptions = Object.entries(engines).map(([name, info]) =>
    `<option value="${name}" ${a.engine === name ? 'selected' : ''}>${esc(info.label)}${info.installed ? '' : ' (not installed)'}</option>`
  ).join('');

  const body = `<div class="two">
      <label class="field"><span class="lbl">Name</span>
        <input type="text" id="f-name" value="${esc(a.name)}" placeholder="e.g. Implementer">
      </label>
      <label class="field"><span class="lbl">Emoji</span>
        <div class="row" style="gap:6px">
          <input type="text" id="f-emoji" value="${esc(a.emoji)}" maxlength="4" style="flex:1">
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
      <textarea id="f-command" class="mono" style="min-height:70px"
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
      <div class="row" style="gap:6px">
        <input type="text" id="f-cwd" value="${esc(a.working_dir)}" placeholder="/home/you/projects/my-project" style="flex:1">
        <button type="button" class="btn small ghost" id="cwd-open" title="Browse directories">${icon('folder', 13)} Choose…</button>
      </div>
      <span class="hint">Absolute path — where this agent's global chats work. A session
        created inside a project uses the project's directory instead.</span>
      <div class="dir-picker" id="dir-picker" hidden>
        <div class="row" style="gap:6px;align-items:center">
          <button type="button" class="btn small ghost" id="dir-up" title="Parent directory">↑</button>
          <input type="text" id="dir-path" class="mono" style="flex:1;font-size:12px" placeholder="/">
          <button type="button" class="btn small ghost" id="dir-go">Go</button>
          <button type="button" class="btn small ghost" id="dir-hidden" title="Show hidden directories">${icon('eye', 13)}</button>
        </div>
        <div class="dir-shortcuts" id="dir-shortcuts"></div>
        <div class="dir-list" id="dir-list"></div>
        <div class="row" style="gap:6px;margin-top:6px">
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
      <textarea id="f-system" style="min-height:110px">${esc(a.system_prompt)}</textarea>
      <span class="hint">Prepended to every call, before the task itself.</span>
    </label>
    <label class="field"><span class="lbl">Extra context (optional)</span>
      <textarea id="f-skill" style="min-height:70px">${esc(a.skill_prompt)}</textarea>
    </label>
    <div class="three">
      <label class="field"><span class="lbl">Max turns</span>
        <input type="number" id="f-maxturns" value="${turnsUnlimited ? '' : (a.max_turns || 40)}"
               placeholder="${turnsUnlimited ? '∞' : ''}" min="1" max="10000"
               ${turnsUnlimited ? 'disabled' : ''}>
        <label class="tiny" style="display:flex;gap:6px;align-items:center;margin-top:6px">
          <input type="checkbox" id="f-unlimited" ${turnsUnlimited ? 'checked' : ''} style="width:auto">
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
             style="max-width:140px">
      <span class="hint">How many chats of this agent may run a turn at the same time. Flow steps
        are not held back by this — their limits are in Settings → Parallel work.</span>
    </label>
    <label class="field" style="display:flex;gap:9px;align-items:flex-start">
      <input type="checkbox" id="f-bridge" ${a.approval_bridge ? 'checked' : ''} style="width:auto;margin-top:3px">
      <span>Ask me before every new command <span class="tiny faint">(MCP bridge, Claude Code only)</span>
        <span class="hint" style="display:block">When the agent wants a tool outside the allowlist, an
          "Allow / Deny" card appears in the chat. Without this the CLI follows the permission preset.</span></span>
    </label>
    <label class="field" style="display:flex;gap:9px;align-items:center">
      <input type="checkbox" id="f-isolate" ${a.isolate_worktree ? 'checked' : ''} style="width:auto">
      <span>Isolate the work in a git worktree (recommended)</span>
    </label>
    <div class="field">
      <span class="lbl">Capabilities <span class="tiny faint">— optional, composed freely</span></span>
      <label class="tiny" style="display:flex;gap:6px;align-items:flex-start">
        <input type="checkbox" id="f-cap-vars" ${caps.input_vars ? 'checked' : ''} style="width:auto;margin-top:2px">
        <span><b>[[KEY]] variables</b>
          <span class="hint" style="display:block">The composer shows a variables button; every [[KEY]]
            in the prompt is bound from the session map, and an unbound key refuses the turn.</span></span>
      </label>
      <label class="tiny" style="display:flex;gap:6px;align-items:flex-start;margin-top:7px">
        <input type="checkbox" id="f-cap-ingest" ${caps.ingest ? 'checked' : ''} style="width:auto;margin-top:2px">
        <span><b>Attachments</b>
          <span class="hint" style="display:block">Files picked next to Send are copied into the working
            directory (the folder below, created when missing) before the turn runs. Only an agent
            with this on gets files at all: its own attached files and those of a flow or a run.</span></span>
      </label>
      <div id="ingest-fields" style="display:${caps.ingest ? '' : 'none'}">
        <label class="field" style="margin-top:4px">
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
      <label class="tiny" style="display:flex;gap:6px;align-items:flex-start;margin-top:7px">
        <input type="checkbox" id="f-cap-review" ${caps.review ? 'checked' : ''} style="width:auto;margin-top:2px">
        <span><b>PR review</b>
          <span class="hint" style="display:block">The git diff against the base ref rides along as
            [[DIFF]] / [[BASE]] / [[HEAD]]; the answer must end with a JSON verdict — stored on the
            turn and pushed to the notification webhook.</span></span>
      </label>
      <label class="field" id="review-base-field" style="display:${caps.review ? '' : 'none'};margin-top:4px">
        <span class="lbl">Base ref</span>
        <input id="f-review-base" value="${esc(caps.review ? (caps.review.base || 'main') : 'main')}" placeholder="main">
      </label>
      <label class="tiny" style="display:flex;gap:6px;align-items:flex-start;margin-top:7px">
        <input type="checkbox" id="f-cap-output" ${caps.output ? 'checked' : ''} style="width:auto;margin-top:2px">
        <span><b>Structured output</b>
          <span class="hint" style="display:block">A JSON schema — enforced natively where the engine can,
            via an instruction everywhere else; the parsed object merges into the session variables
            (so the next turn binds [[field]]) and lands as an artifact.</span></span>
      </label>
      <label class="field" id="output-schema-field" style="display:${caps.output ? '' : 'none'};margin-top:4px">
        <span class="lbl">JSON Schema (object)</span>
        <textarea id="f-output-schema" rows="4" style="font-family:var(--mono,monospace);font-size:12px"
          placeholder='{"type":"object","required":["name"],"properties":{"name":{"type":"string"}}}'>${esc(schemaText)}</textarea>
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
          <input type="checkbox" value="${set.id}" ${attached.has(set.id) ? 'checked' : ''} style="width:auto">
          <span><b>${esc(set.name)}</b>
            <small class="dim">${set.vars.length} vars · ${esc((set.vars || []).map((v) => v.key).join(', ') || 'empty')}</small></span>
        </label>`).join('')}
      </div>` : '<p class="hint">You have no sets yet. Create them in the <a href="#/envs">Environments</a> tab.</p>'}
      <span class="hint">The selected sets are exported into the process on every run.</span>
    </div>`;

  const savedFiles = a.files || [];
  let files = [...savedFiles];
  let fileBoxes = null;
  let tagPicker = null;

  modal({
    title: isNew ? 'New agent' : `Edit: ${a.name}`,
    body,
    wide: true,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: isNew ? 'Create agent' : 'Save',
        kind: 'primary',
        onClick: async (overlay) => {
          await fileBoxes.settle();          // files still uploading belong to the agent
          if (!overlay.isConnected) return;  // cancelled while they were on their way
          // Attachments unticked: nothing new is attached; the saved files stay saved.
          const attach = overlay.querySelector('#f-cap-ingest').checked
            ? files : files.filter((ref) => savedFiles.includes(ref));
          const payload = {
            files: attach,
            name: overlay.querySelector('#f-name').value.trim(),
            emoji: overlay.querySelector('#f-emoji').value.trim() || '🤖',
            description: overlay.querySelector('#f-desc').value.trim(),
            engine: overlay.querySelector('#f-engine').value,
            model: overlay.querySelector('#f-model').value.trim(),
            effort: overlay.querySelector('#f-effort').value,
            // Scope: null = global (every project), an id = the one project
            // this agent belongs to and is visible in.
            project_id: overlay.querySelector('#f-project').value || null,
            working_dir: overlay.querySelector('#f-cwd').value.trim(),
            permission_preset: overlay.querySelector('input[name="preset"]:checked').value,
            system_prompt: overlay.querySelector('#f-system').value,
            skill_prompt: overlay.querySelector('#f-skill').value,
            max_turns: overlay.querySelector('#f-unlimited').checked
              ? 0 : (Number(overlay.querySelector('#f-maxturns').value) || 40),
            max_budget_usd: Number(overlay.querySelector('#f-budget').value) || null,
            turn_timeout_s: Number(overlay.querySelector('#f-timeout').value) || 1800,
            isolate_worktree: overlay.querySelector('#f-isolate').checked,
            approval_bridge: overlay.querySelector('#f-bridge').checked,
            concurrency_limit: Math.min(100, Math.max(1, Math.round(
              Number(overlay.querySelector('#f-concurrency').value) || 1))),
            engine_opts: overlay.querySelector('#f-engine').value === 'custom'
              ? { ...(a.engine_opts || {}),
                  command: overlay.querySelector('#f-command').value.trim() }
              : (a.engine_opts || {}),
            env_set_ids: [...overlay.querySelectorAll('.env-opt input:checked')]
              .map((input) => input.value),
            runner_id: overlay.querySelector('#f-runner').value || null,
            // Capabilities — an absent key means the behaviour is off.
            capabilities: (() => {
              const built = {};
              if (overlay.querySelector('#f-cap-vars').checked) built.input_vars = true;
              if (overlay.querySelector('#f-cap-ingest').checked) {
                built.ingest = { folder: overlay.querySelector('#f-ingest-folder').value.trim() };
              }
              if (overlay.querySelector('#f-cap-review').checked) {
                built.review = { base: overlay.querySelector('#f-review-base').value.trim() || 'main' };
              }
              if (overlay.querySelector('#f-cap-output').checked) {
                const raw = overlay.querySelector('#f-output-schema').value.trim();
                let schema = null;
                try { schema = JSON.parse(raw); } catch (err) {
                  throw new Error(`Output schema is not valid JSON — ${err.message}`);
                }
                if (!schema || typeof schema !== 'object' || Array.isArray(schema)) {
                  throw new Error('Output schema must be a JSON object');
                }
                built.output = { schema };
              }
              return built;
            })(),
          };
          if (!payload.name) throw new Error('Name is required');
          // tag_ids is sent on create; on edit only when the selection changed,
          // so an untouched picker leaves the saved tags alone.
          const tagIds = tagPicker?.getIds() || [];
          if (isNew) payload.tag_ids = tagIds;
          else if (!sameIdSet(tagIds, (agent?.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
          if (isNew) await api.post('/api/agents', payload);
          else await api.patch(`/api/agents/${a.id}`, payload);
          toast(isNew ? 'Agent created' : 'Saved', 'ok');
          agentsView([], ctx);
        },
      },
    ],
    onClose: () => tagPicker?.destroy(),
    onMount: (overlay) => {
      const tagHost = overlay.querySelector('#f-tags');
      if (tagHost) {
        try {
          tagPicker = mountTagPicker(tagHost, { initial: agent?.tags || [] });
        } catch { tagPicker = null; }
      }
      fileBoxes = attachmentBoxes(overlay);
      fileBoxes.wire('agent-form', {
        list: () => files,
        add: (refs) => { files = [...files, ...refs]; },
        remove: (gone) => { files = files.filter((ref) => !gone.includes(ref)); },
      });
      // --- custom engine: the command field follows the engine select ---
      const engineSel = overlay.querySelector('#f-engine');
      const customField = overlay.querySelector('#custom-engine-field');
      if (engineSel && customField) {
        engineSel.onchange = () => {
          customField.style.display = engineSel.value === 'custom' ? '' : 'none';
        };
      }
      // --- capabilities: each detail field follows its checkbox ---
      for (const [boxSel, fieldSel] of [
        ['#f-cap-ingest', '#ingest-fields'],
        ['#f-cap-review', '#review-base-field'],
        ['#f-cap-output', '#output-schema-field'],
      ]) {
        const box = overlay.querySelector(boxSel);
        const field = overlay.querySelector(fieldSel);
        if (box && field) {
          box.onchange = () => { field.style.display = box.checked ? '' : 'none'; };
        }
      }
      // --- emoji: the picker panel ---
      const emojiPanel = overlay.querySelector('#emoji-panel');
      const emojiInput = overlay.querySelector('#f-emoji');
      overlay.querySelector('#emoji-open').onclick = () => {
        emojiPanel.hidden = !emojiPanel.hidden;
        if (!emojiPanel.hidden) emojiPanel.scrollIntoView({ block: 'nearest' });
      };
      emojiPanel.querySelectorAll('[data-emoji]').forEach((btn) => {
        btn.onclick = () => {
          emojiInput.value = btn.dataset.emoji;
          emojiPanel.hidden = true;
          emojiPanel.querySelectorAll('.sel').forEach((el) => el.classList.remove('sel'));
          btn.classList.add('sel');
        };
      });
      emojiPanel.querySelectorAll('[data-emoji]').forEach((btn) => {
        if (btn.dataset.emoji === emojiInput.value.trim()) btn.classList.add('sel');
      });

      // --- working directory: the browser ---
      const picker = overlay.querySelector('#dir-picker');
      const cwdInput = overlay.querySelector('#f-cwd');
      const listEl = overlay.querySelector('#dir-list');
      const pathEl = overlay.querySelector('#dir-path');
      const statusEl = overlay.querySelector('#dir-status');
      const shortcutsEl = overlay.querySelector('#dir-shortcuts');
      let current = '';
      let showHidden = false;

      const load = async (path) => {
        listEl.innerHTML = '<p class="hint" style="padding:8px">loading…</p>';
        try {
          const data = await api.get(`/api/fs/browse?path=${encodeURIComponent(path || '')}`
            + `&show_hidden=${showHidden ? 'true' : 'false'}`);
          current = data.path;
          pathEl.value = data.path;
          shortcutsEl.innerHTML = data.shortcuts.map((sc) =>
            `<button type="button" class="chip" data-goto="${esc(sc.path)}">${esc(sc.label)}</button>`).join('');
          shortcutsEl.querySelectorAll('[data-goto]').forEach((chip) => {
            chip.onclick = () => load(chip.dataset.goto);
          });
          listEl.innerHTML = data.entries.length
            ? data.entries.map((entry) => `<div class="dir-row" data-dir="${esc(entry.path)}">
                <span class="chat-item-ico">${entry.is_git ? icon('git', 13) : icon('folder', 13)}</span>
                <span class="flex1 mono">${esc(entry.name)}</span>
                ${entry.is_git ? '<span class="badge ok dot tiny">git</span>' : ''}
              </div>`).join('')
            : '<p class="hint" style="padding:8px">no subdirectories</p>';
          listEl.querySelectorAll('[data-dir]').forEach((row) => {
            row.onclick = () => load(row.dataset.dir);
            row.ondblclick = () => { cwdInput.value = row.dataset.dir; picker.hidden = true; };
          });
          overlay.querySelector('#dir-up').disabled = !data.parent;
          overlay.querySelector('#dir-up').onclick = () => data.parent && load(data.parent);
          statusEl.textContent = [data.is_git ? 'git repository' : 'no git (worktree isolation will not work)',
            data.writable ? 'writable' : 'not writable'].join(' · ');
          statusEl.className = `tiny flex1 ${data.is_git && data.writable ? 'faint' : 'warn'}`;
        } catch (err) {
          listEl.innerHTML = `<p class="notice err" style="margin:8px">${esc(err.message || 'failed to load')}</p>`;
        }
      };

      overlay.querySelector('#cwd-open').onclick = () => {
        picker.hidden = !picker.hidden;
        if (!picker.hidden) load(cwdInput.value.trim() || a.working_dir || '');
      };
      overlay.querySelector('#dir-pick').onclick = () => {
        cwdInput.value = current;
        picker.hidden = true;
        toast('Working directory set', 'ok');
      };
      overlay.querySelector('#dir-go').onclick = () => load(pathEl.value.trim());
      pathEl.onkeydown = (event) => { if (event.key === 'Enter') { event.preventDefault(); load(pathEl.value.trim()); } };
      overlay.querySelector('#dir-hidden').onclick = (event) => {
        showHidden = !showHidden;
        event.target.classList.toggle('on', showHidden);
        load(current);
      };

      // --- max turns: unlimited ---
      const unlimited = overlay.querySelector('#f-unlimited');
      const maxTurns = overlay.querySelector('#f-maxturns');
      unlimited.onchange = () => {
        maxTurns.disabled = unlimited.checked;
        if (unlimited.checked) {
          maxTurns.dataset.prev = maxTurns.value;
          maxTurns.value = '';
          maxTurns.placeholder = '∞';
        } else {
          maxTurns.value = maxTurns.dataset.prev || 40;
          maxTurns.placeholder = '';
        }
      };

      overlay.querySelectorAll('.env-opt').forEach((opt) => {
        opt.addEventListener('click', () => {
          const box = opt.querySelector('input');
          setTimeout(() => opt.classList.toggle('sel', box.checked), 0);
        });
      });
      overlay.querySelectorAll('.preset').forEach((preset) => {
        preset.addEventListener('click', () => {
          overlay.querySelectorAll('.preset').forEach((p) => p.classList.remove('sel'));
          preset.classList.add('sel');
          preset.querySelector('input').checked = true;
        });
      });
    },
  });
}
