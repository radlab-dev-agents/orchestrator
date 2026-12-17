import { api } from '../api.js';
import { esc, icon, modal, toast, confirmAction, emptyState } from '../ui.js';

// The "Commands" view — a library of predefined commands (shell scripts) that
// script nodes of a flow can reuse. Same idea as agents: a definition you create
// once and attach where you need it. Each command says WHERE it runs — this
// machine (default) or a remote one from the Machines tab.

function machineBadge(cmd, runners) {
  if (!cmd.runner_id) {
    return `<span class="badge" title="Runs on this machine">${icon('script', 11)} local</span>`;
  }
  const runner = runners.find((r) => r.id === cmd.runner_id);
  return `<span class="badge ${runner?.online ? 'ok' : 'warn'} dot" title="Remote machine">` +
    `${icon('machine', 11)} ${esc(runner?.name || 'remote')}</span>`;
}

function commandCard(cmd, runners) {
  return `<div class="card" data-command="${cmd.id}">
    <div class="row">
      <div class="agent-avatar">${icon('script', 18)}</div>
      <div class="flex1">
        <b>${esc(cmd.name)}</b>
        <div class="tiny faint">${esc(cmd.description || 'no description')}</div>
      </div>
      ${machineBadge(cmd, runners)}
    </div>
    <div class="mono tiny" style="display:block;margin:10px 0;padding:8px 10px;
         border:1px solid var(--line);border-radius:8px;background:var(--pre-bg);
         white-space:pre-wrap;word-break:break-all">${esc(cmd.command)}</div>
    <div class="row wrap" style="margin-bottom:10px">
      <span class="chip">timeout ${cmd.timeout_s}s</span>
      <span class="chip">${cmd.flows} flow node(s)</span>
    </div>
    <div class="row">
      <button class="btn small" data-act="edit">Edit</button>
      <button class="btn small danger right" data-act="delete">Delete</button>
    </div>
  </div>`;
}

export async function commandsView(_args, ctx) {
  ctx.setChrome('Commands', '<button class="btn primary" id="new-command">+ New command</button>');
  const [commands, runners] = await Promise.all([
    api.get('/api/commands'), api.get('/api/runners'),
  ]);
  if (ctx.stale) return;

  ctx.view.innerHTML = `
    <div class="notice" style="margin-bottom:14px">
      A predefined command is to a script node what an agent is to an agent node:
      name, shell text, timeout and <b>the machine it runs on</b> (this computer or a
      remote one — exactly like an agent's "Where this agent runs"). In the flow editor
      pick it from the inspector or drag it from the left column; the definition stays
      the source of truth, so editing it here updates every flow that uses it.
      The text supports templates: <span class="mono">{{ inputs.task }}</span>.
    </div>
    ${commands.length
      ? `<div class="grid">${commands.map((c) => commandCard(c, runners)).join('')}</div>`
      : emptyState('No commands yet',
        'Create your first command — e.g. "Run tests": python -m pytest -q — and attach it to a flow node.')}
  `;

  document.getElementById('new-command').onclick = () => openCommandForm(null, ctx, runners);

  ctx.view.querySelectorAll('[data-command]').forEach((card) => {
    const cmd = commands.find((c) => c.id === card.dataset.command);
    card.querySelector('[data-act="edit"]').onclick = () => openCommandForm(cmd, ctx, runners);
    card.querySelector('[data-act="delete"]').onclick = async () => {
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

export function openCommandForm(cmd, ctx, runners) {
  const machines = (runners || []).filter((r) => r.status !== 'revoked');
  modal({
    title: cmd ? 'Edit command' : 'New command',
    body: `<div class="two">
        <label class="field"><span class="lbl">Name</span>
          <input type="text" id="c-name" value="${esc(cmd?.name || '')}"
            placeholder="e.g. Run tests">
          <span class="hint">Visible in the flow editor — keep it tidy.</span>
        </label>
        <label class="field"><span class="lbl">Where this command runs</span>
          <select id="c-runner">
            <option value="" ${!cmd?.runner_id ? 'selected' : ''}>💻 This machine (local)</option>
            ${machines.map((r) => `<option value="${r.id}" ${cmd?.runner_id === r.id ? 'selected' : ''}>` +
              `🖥️ ${esc(r.name)}${r.online ? ' — online' : ' — offline'}</option>`).join('')}
          </select>
          <span class="hint">A remote machine needs <span class="mono">run-worker.sh</span>
            to be running (Machines tab).</span>
        </label>
      </div>
      <label class="field"><span class="lbl">Description</span>
        <input type="text" id="c-desc" value="${esc(cmd?.description || '')}"
          placeholder="What is this command for"></label>
      <label class="field"><span class="lbl">Command (shell)</span>
        <textarea id="c-command" class="mono" style="min-height:110px"
          placeholder="python -m pytest -q">${esc(cmd?.command || '')}</textarea>
        <span class="hint">Runs in the working tree of the flow run.
          Templates work: <span class="mono">{{ inputs.task }}</span>,
          <span class="mono">{{ nodes.key.output }}</span>.</span>
      </label>
      <label class="field"><span class="lbl">Timeout (seconds)</span>
        <input type="number" id="c-timeout" min="1" max="86400"
          value="${cmd?.timeout_s || 900}"></label>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: cmd ? 'Save' : 'Create',
        kind: 'primary',
        onClick: async (overlay) => {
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
          };
          if (cmd) await api.patch(`/api/commands/${cmd.id}`, body);
          else await api.post('/api/commands', body);
          toast(cmd ? 'Command saved' : 'Command created', 'ok');
          commandsView([], ctx);
        },
      },
    ],
    onMount: (overlay) => overlay.querySelector('#c-name').focus(),
  });
}
