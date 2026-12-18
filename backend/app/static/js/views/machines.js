import { api, openSocket } from '../api.js';
import { esc, icon, modal, toast, fmtTime, confirmAction, emptyState } from '../ui.js';

// The "Machines" view — remote computers on which the agents should run (workers).
// The worker connects TO us (pull), so no ports need to be opened on the remote machine.

function statusPill(runner) {
  if (runner.status === 'revoked') return '<span class="badge err dot">revoked</span>';
  if (runner.online) return '<span class="badge ok dot">online</span>';
  return '<span class="badge warn dot">offline</span>';
}

function card(runner) {
  const engines = (runner.engines || []).map((e) =>
    `<span class="chip ${e.installed ? 'ok' : 'dim'}" title="${esc(e.version || '')}">${esc(e.name)}${e.installed ? '' : ' ✗'}</span>`
  ).join(' ');
  const busy = runner.online
    ? `<span class="chip">${runner.busy}/${runner.max_concurrency} tur</span>` : '';
  return `<div class="card machine" data-runner="${runner.id}">
    <div class="row">
      <div class="agent-avatar">${icon('machine', 18)}</div>
      <div class="flex1">
        <b>${esc(runner.name)}</b>
        <div class="tiny faint">${esc(runner.host || 'no hostname')} ${runner.platform ? '· ' + esc(runner.platform) : ''}</div>
      </div>
      ${statusPill(runner)}
    </div>
    <div class="row wrap" style="margin:10px 0">
      ${engines || '<span class="chip dim">no engines reported</span>'}
      ${busy}
      <span class="chip">${runner.agents} agent(s)</span>
      ${runner.commands ? `<span class="chip">${runner.commands} command(s)</span>` : ''}
    </div>
    <p class="tiny faint" style="margin:0 0 10px">
      ${runner.online
        ? `connected${runner.last_seen ? ' · ' + fmtTime(runner.last_seen) : ''}`
        : runner.last_seen ? `last seen: ${fmtTime(runner.last_seen)}` : 'never connected yet'}
    </p>
    <div class="row">
      <button class="btn small" data-rename="${runner.id}">Rename</button>
      ${runner.status !== 'revoked'
        ? `<button class="btn small danger" data-revoke="${runner.id}">Revoke secret</button>` : ''}
      <button class="btn small danger right" data-del="${runner.id}">Delete</button>
    </div>
  </div>`;
}

export async function machinesView(_args, ctx) {
  ctx.setChrome('Machines', '<button class="btn primary" id="new-machine">+ New machine</button>');
  const runners = await api.get('/api/runners');
  if (ctx.stale) return;

  ctx.view.innerHTML = `
    <div class="notice" style="margin-bottom:14px">
      An agent can run locally or on another machine. On a remote one you start
      <span class="mono">./run-worker.sh</span> — the worker connects to this app itself
      (no ports to open, it works through NAT too). The client secret is shown
      <b>once</b>, only its hash stays in the database; "Revoke" drops the connection instantly.
    </div>
    ${runners.filter((r) => r.status !== 'revoked').length
      ? `<div class="grid">${runners.filter((r) => r.status !== 'revoked').map(card).join('')}</div>`
      : emptyState('No remote machines', 'Everything runs locally. Add a machine if you want to dispatch work to another computer.')}
    ${runners.some((r) => r.status === 'revoked')
      ? `<h3 style="margin:22px 0 8px;font-size:13px" class="faint">Revoked (${runners.filter((r) => r.status === 'revoked').length})</h3>
         <div class="row wrap">${runners.filter((r) => r.status === 'revoked')
            .map((r) => `<span class="chip">${esc(r.name)}</span>`).join('')}</div>` : ''}
  `;

  document.getElementById('new-machine').onclick = () => openNewMachine(ctx);

  ctx.view.querySelectorAll('[data-revoke]').forEach((btn) => {
    btn.onclick = async () => {
      if (!await confirmAction('Revoke the secret? The worker loses its connection and cannot come back without a new one.',
                               'Revoke')) return;
      await api.post(`/api/runners/${btn.dataset.revoke}/revoke`, {});
      toast('Secret revoked', 'ok');
      machinesView([], ctx);
    };
  });
  ctx.view.querySelectorAll('[data-del]').forEach((btn) => {
    btn.onclick = async () => {
      if (!await confirmAction('Remove this machine from the list?', 'Delete')) return;
      try {
        await api.del(`/api/runners/${btn.dataset.del}`);
        toast('Machine removed', 'ok');
        machinesView([], ctx);
      } catch (err) {
        toast(err.message || 'Failed to delete', 'err');
      }
    };
  });
  ctx.view.querySelectorAll('[data-rename]').forEach((btn) => {
    btn.onclick = () => {
      const runner = runners.find((r) => r.id === btn.dataset.rename);
      modal({
        title: 'Rename machine',
        body: `<label class="field"><span class="lbl">Name</span>
          <input type="text" id="m-name" value="${esc(runner.name)}"></label>`,
        actions: [
          { label: 'Cancel', kind: 'ghost' },
          {
            label: 'Save', kind: 'primary',
            onClick: async (overlay) => {
              await api.patch(`/api/runners/${runner.id}`,
                { name: overlay.querySelector('#m-name').value.trim() });
              toast('Zapisano', 'ok');
              machinesView([], ctx);
            },
          },
        ],
      });
    };
  });

  // live online/offline status
  const socket = openSocket('/ws/global');
  socket.addEventListener('message', (event) => {
    if (ctx.stale) return;
    let data = {};
    try { data = JSON.parse(event.data); } catch { return; }
    if (data.kind === 'runner.online' || data.kind === 'runner.offline') {
      machinesView([], ctx);
    }
  });
}

function openNewMachine(ctx) {
  modal({
    title: 'New machine',
    body: `<label class="field"><span class="lbl">Name</span>
        <input type="text" id="m-name" placeholder="e.g. MacBook / GPU server" autofocus>
        <span class="hint">After creating it you get a command to paste on that machine.</span>
      </label>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Create and show secret',
        kind: 'primary',
        onClick: async (overlay) => {
          const name = overlay.querySelector('#m-name').value.trim();
          if (!name) throw new Error('Name is required');
          const created = await api.post('/api/runners', { name });
          machinesView([], ctx);      // the list under the modal is up to date immediately
          showSecret(created, ctx);
          // `false` = do not close the modal after this action — otherwise `modal()`
          // would wipe the freshly opened window with the secret (and the secret was lost).
          return false;
        },
      },
    ],
  });
}

function showSecret(created, ctx) {
  const command = created.command.replace('<address-of-this-computer>', window.location.hostname || 'localhost');
  modal({
    title: 'Save this secret now',
    wide: true,
    body: `<div class="notice" style="border-color:#b45309">
        This is the only moment you see the client secret. Only its hash stays in the database —
        after closing this window (including the <b>Esc</b> key or a click on the backdrop) it cannot
        be recovered. Your only option then is to revoke the secret and create a new one.
      </div>
      <label class="field"><span class="lbl">Command to run on the machine "${esc(created.name)}"</span>
        <textarea id="cmd" readonly style="min-height:98px;font-family:var(--mono);font-size:12px">${esc(command)}</textarea>
      </label>
      <p class="hint">The worker needs Python 3.11+ and <span class="mono">websockets</span> — <span class="mono">run-worker.sh</span>
        creates the environment itself. If the repository lives under a different path on that machine,
        add <span class="mono">--path-map /server-path=/local-path</span>.</p>`,
    actions: [
      {
        label: 'Copy command', kind: 'primary',
        onClick: async (overlay) => {
          const text = overlay.querySelector('#cmd');
          text.select();
          try {
            await navigator.clipboard.writeText(text.value);
            toast('Copied to clipboard', 'ok');
          } catch {
            document.execCommand('copy');
            toast('Skopiowane', 'ok');
          }
          return false;
        },
      },
      {
        label: 'Close', kind: 'ghost',
        onClick: () => { machinesView([], ctx); },
      },
    ],
  });
}
