import { api } from '../api.js';
import {
  esc, icon, modal, toast, confirmAction, emptyState, viewMode, wireViewToggle, wireFilter,
  infoButton, listBar, moreOptions,
} from '../ui.js';
import { currentProjectId, listQuery, scopeChip } from '../context.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';
import { inSight, lockModalForm, pinnedFirst, readonlyBadge, thingMenu } from '../marks.js';

let commandTagFilter = [];

// The "Commands" view — a library of predefined commands (shell scripts) that
// script nodes of a flow can reuse. Same idea as agents: a definition you create
// once and attach where you need it. Each command says WHERE it runs — this
// machine (default) or a remote one from the Machines tab. Scope follows the
// agents too: global (usable everywhere) or bound to a single project.

function machineBadge(cmd, runners) {
  if (!cmd.runner_id) {
    return `<span class="badge" title="Runs on this machine">${icon('script', 11)} local</span>`;
  }
  const runner = runners.find((r) => r.id === cmd.runner_id);
  return `<span class="badge ${runner?.online ? 'ok' : 'warn'} dot" title="Remote machine">` +
    `${icon('machine', 11)} ${esc(runner?.name || 'remote')}</span>`;
}

function commandCard(cmd, runners, projects) {
  return `<div class="card" data-command="${cmd.id}" data-filter-name="${esc(cmd.name)}" data-card='[data-act="edit"]' tabindex="0">
    <div class="card-top">
      <div class="agent-avatar">${icon('script', 18)}</div>
      <div class="flex1">
        <b>${esc(cmd.name)}</b>
        <div class="card-meta truncate">${esc(cmd.description || 'No description')}</div>
      </div>
      ${commandMenu(cmd)}
    </div>
    <div class="mono tiny cmd-code">${esc(cmd.command)}</div>
    <div class="row wrap card-foot card-tags">
      ${commandChips(cmd, runners, projects)}
    </div>
  </div>`;
}

const commandMenu = (cmd) => thingMenu('command', cmd, [
  { label: 'Edit', attrs: 'data-act="edit"', icon: 'settings' },
  '-',
  { label: 'Delete', attrs: 'data-act="delete"', icon: 'x', danger: true },
]);

const commandChips = (cmd, runners, projects) => `${readonlyBadge(cmd)}${machineBadge(cmd, runners)}
  ${scopeChip(cmd.project_id, { projects })}
  <span class="card-meta">used in ${cmd.flows} ${cmd.flows === 1 ? 'step' : 'steps'}</span>
  ${cmd.tags?.length ? renderTags(cmd.tags) : ''}`;

export async function commandsView(_args, ctx) {
  const mode = viewMode('commands', 'grid');
  ctx.setChrome('Commands', '<button class="btn primary" id="new-command">+ New command</button>',
    infoButton(`A command is a shell script you write once and use as a step in any flow — change it here
      and every flow that uses it follows. It can read the inputs of the run:
      <span class="mono">{{ inputs.task }}</span>.`));
  wireViewToggle(() => commandsView(_args, ctx));
  const [found, runners, projects] = await Promise.all([
    api.get(`/api/commands?archived=false&${listQuery()}${tagFilterQuery(commandTagFilter)}`), api.get('/api/runners'),
    api.get('/api/projects'),
  ]);
  if (ctx.stale) return;
  const commands = pinnedFirst(found);

  const listRows = commands.map((c) => `<tr data-command="${c.id}" data-filter-name="${esc(c.name)}" data-card='[data-act="edit"]' tabindex="0">
    <td><b>${esc(c.name)}</b>
      <div class="card-meta truncate maxw-240">${esc(c.description || '')}</div></td>
    <td class="mono maxw-320 truncate" title="${esc(c.command)}">${esc(c.command)}</td>
    <td><span class="row wrap card-tags">${commandChips(c, runners, projects)}</span></td>
    <td class="right nowrap">${commandMenu(c)}</td>
  </tr>`).join('');

  ctx.view.innerHTML = `
    ${listBar({ key: 'commands', mode, tags: 'command-tag-filter', archives: 'commands' })}
    ${commands.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th>Command</th><th>Script</th><th></th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${commands.map((c) => commandCard(c, runners, projects)).join('')}</div>`)
      : commandTagFilter.length ? emptyState('No matching commands', 'No command carries the selected tags.')
        : emptyState('No commands yet', 'A shell script your flows can reuse — for example “Run tests”.',
          { label: 'Create a command', click: '#new-command' })}
  `;

  wireTagFilterBar(ctx.view.querySelector('#command-tag-filter'), {
    selected: commandTagFilter,
    onChange: (next) => { commandTagFilter = next; commandsView(_args, ctx); },
  });
  document.getElementById('new-command').onclick = () => openCommandForm(null, ctx, runners, projects);
  wireFilter(ctx.view, 'commands');

  ctx.view.querySelectorAll('[data-command]').forEach((card) => {
    const cmd = commands.find((c) => c.id === card.dataset.command);
    // Read-only: Edit opens a locked preview; Delete is a definition edit.
    if (cmd.readonly) card.querySelector('[data-act="delete"]').disabled = true;
    card.querySelector('[data-act="edit"]').onclick = () => openCommandForm(cmd, ctx, runners, projects);
    card.querySelector('[data-act="delete"]').onclick = async () => {
      if (cmd.readonly) { toast('This command is read-only — unlock it to edit', 'err'); return; }
      if (!await confirmAction(
        cmd.flows
          ? `This command is used by ${cmd.flows} flow node(s) — deleting it will be refused until you detach it. Delete anyway?`
          : 'Delete this command?', 'Delete')) return;
      try {
        await api.del(`/api/commands/${cmd.id}`);
        toast('Command deleted', 'ok');
      } catch (err) {
        toast(err.message || 'Error', 'err');
      }
      commandsView([], ctx);
    };
  });
}

export function openCommandForm(cmd, ctx, runners, projects = []) {
  const machines = inSight(runners, cmd?.runner_id).filter((r) => r.status !== 'revoked');
  // A new command joins the current context; an existing one keeps its scope.
  const scopeDefault = cmd ? (cmd.project_id || '') : currentProjectId();
  let tagPicker = null;
  modal({
    title: cmd ? 'Edit command' : 'New command',
    body: `<label class="field"><span class="lbl">Name</span>
        <input type="text" id="c-name" value="${esc(cmd?.name || '')}" placeholder="e.g. Run tests"></label>
      <label class="field"><span class="lbl">Script</span>
        <textarea id="c-command" class="mono minh-110"
          placeholder="python -m pytest -q">${esc(cmd?.command || '')}</textarea>
        <span class="hint">Runs in the folder of the flow run. It can use
          <span class="mono">{{ inputs.task }}</span> and <span class="mono">{{ nodes.key.output }}</span>.</span>
      </label>
      ${moreOptions('Description and tags', `<label class="field"><span class="lbl">Description</span>
        <input type="text" id="c-desc" value="${esc(cmd?.description || '')}"
          placeholder="What is this command for"></label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="c-tags"></div></div>`, [cmd?.description, ...(cmd?.tags || []).map((t) => t.name)])}
      ${moreOptions('Where and how long it runs', `<div class="two">
        <label class="field"><span class="lbl">Available in</span>
          <select id="c-project">
            <option value="" ${scopeDefault ? '' : 'selected'}>Every project</option>
            ${projects.map((p) => `<option value="${esc(p.id)}" ${scopeDefault === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
          </select></label>
        <label class="field"><span class="lbl">Runs on</span>
          <select id="c-runner">
            <option value="" ${!cmd?.runner_id ? 'selected' : ''}>This computer</option>
            ${machines.map((r) => `<option value="${r.id}" ${cmd?.runner_id === r.id ? 'selected' : ''}>` +
              `${esc(r.name)}${r.online ? ' — online' : ' — offline'}</option>`).join('')}
          </select></label></div>
        <label class="field"><span class="lbl">Time limit (seconds)</span>
          <input type="number" id="c-timeout" min="1" max="86400"
            value="${cmd?.timeout_s || 900}"></label>`,
    [scopeDefault && (projects.find((p) => p.id === scopeDefault)?.name || 'one project'),
      cmd?.runner_id && (machines.find((r) => r.id === cmd.runner_id)?.name || 'another machine'),
      cmd && cmd.timeout_s !== 900 && `${cmd.timeout_s} s`])}`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: cmd ? 'Save' : 'Create',
        kind: 'primary',
        onClick: async (overlay) => {
          if (cmd?.readonly) throw new Error('This command is read-only — unlock it to edit');
          const name = overlay.querySelector('#c-name').value.trim();
          const command = overlay.querySelector('#c-command').value;
          if (!name) throw new Error('Name is required');
          if (!command.trim()) throw new Error('Command is required');
          const body = {
            name,
            description: overlay.querySelector('#c-desc').value.trim(),
            command,
            timeout_s: Math.max(1, Number(overlay.querySelector('#c-timeout').value) || 900),
            runner_id: overlay.querySelector('#c-runner').value || null,
            // null = global, an id = the one project this command belongs to
            project_id: overlay.querySelector('#c-project').value || null,
          };
          const tagIds = tagPicker ? tagPicker.getIds() : (cmd?.tags || []).map((t) => t.id);
          if (!cmd) body.tag_ids = tagIds;
          else if (!sameIdSet(tagIds, (cmd?.tags || []).map((t) => t.id))) body.tag_ids = tagIds;
          if (cmd) await api.patch(`/api/commands/${cmd.id}`, body);
          else await api.post('/api/commands', body);
          toast(cmd ? 'Command saved' : 'Command created', 'ok');
          commandsView([], ctx);
        },
      },
    ],
    onMount: (overlay) => {
      const host = overlay.querySelector('#c-tags');
      if (host) tagPicker = mountTagPicker(host, { initial: cmd?.tags || [] });
      if (cmd?.readonly) lockModalForm(overlay, 'This command');
      else overlay.querySelector('#c-name').focus();
    },
    onClose: () => tagPicker?.destroy(),
  });
}
