import { api, openSocket } from '../api.js';
import { esc, icon, modal, toast, fmtTime, confirmAction, emptyState, viewMode, viewToggle, wireViewToggle,
         filterBox, wireFilter, infoButton } from '../ui.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';

let machineTagFilter = [];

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
    ? `<span class="chip">${runner.busy}/${runner.max_concurrency} turns</span>` : '';
  return `<div class="card machine" data-runner="${runner.id}" data-filter-name="${esc(runner.name)}">
    <div class="row">
      <div class="agent-avatar">${icon('machine', 18)}</div>
      <div class="flex1">
        <b>${esc(runner.name)}</b>
        <div class="tiny faint">${esc(runner.host || 'no hostname')} ${runner.platform ? '· ' + esc(runner.platform) : ''}</div>
      </div>
      ${statusPill(runner)}
    </div>
    <div class="row wrap card-tags" style="margin:10px 0">
      ${engines || '<span class="chip dim">no engines reported</span>'}
      ${busy}
      <span class="chip">${runner.agents} agent(s)</span>
      ${runner.commands ? `<span class="chip">${runner.commands} command(s)</span>` : ''}
      ${runner.tags?.length ? renderTags(runner.tags) : ''}
    </div>
    <p class="tiny faint" style="margin:0 0 10px">
      ${runner.online
        ? `connected${runner.last_seen ? ' · ' + fmtTime(runner.last_seen) : ''}`
        : runner.last_seen ? `last seen: ${fmtTime(runner.last_seen)}` : 'never connected yet'}
    </p>
    <div class="row wrap card-foot">
      <button class="btn small" data-rename="${runner.id}">Edit</button>
      ${runner.status !== 'revoked'
        ? `<button class="btn small danger" data-revoke="${runner.id}">Revoke secret</button>` : ''}
      <button class="btn small danger right" data-del="${runner.id}">Delete</button>
    </div>
  </div>`;
}

export async function machinesView(_args, ctx) {
  const mode = viewMode('machines', 'grid');
  ctx.setChrome('Machines', viewToggle('machines', mode)
    + '<button class="btn primary" id="new-machine">+ New machine</button>', infoButton(`An agent can run locally or on another machine. On a remote one you start
      <span class="mono">./run-worker.sh</span> — the worker connects to this app itself
      (no ports to open, it works through NAT too). The client secret is shown
      <b>once</b>, only its hash stays in the database; "Revoke" drops the connection instantly.`));
  wireViewToggle(() => machinesView(_args, ctx));
  const tagQs = machineTagFilter.length ? `?${tagFilterQuery(machineTagFilter).slice(1)}` : '';
  const runners = await api.get(`/api/runners${tagQs}`);
  if (ctx.stale) return;

  // The same machines as one row each — both action buttons live in the row,
  // so the bindings below work in either layout.
  const live = runners.filter((r) => r.status !== 'revoked');
  const listRows = live.map((runner) => `<tr data-runner="${runner.id}" data-filter-name="${esc(runner.name)}">
    <td><b>${esc(runner.name)}</b>
      <div class="tiny faint">${esc(runner.host || 'no hostname')}${runner.platform ? ' · ' + esc(runner.platform) : ''}</div>
      ${runner.tags?.length ? `<div style="margin-top:4px">${renderTags(runner.tags)}</div>` : ''}</td>
    <td>${statusPill(runner)}</td>
    <td class="tiny">${(runner.engines || []).map((e) =>
      `<span class="chip ${e.installed ? 'ok' : 'dim'}" title="${esc(e.version || '')}">${esc(e.name)}${e.installed ? '' : ' ✗'}</span>`).join(' ') || '<span class="chip dim">no engines reported</span>'}</td>
    <td class="tiny" style="white-space:nowrap">
      <span class="chip">${runner.agents} agent(s)</span>
      ${runner.commands ? `<span class="chip">${runner.commands} command(s)</span>` : ''}
      ${runner.online ? `<span class="chip">${runner.busy}/${runner.max_concurrency} turns</span>` : ''}</td>
    <td class="tiny faint" style="white-space:nowrap">${runner.online
      ? `connected${runner.last_seen ? ' · ' + fmtTime(runner.last_seen) : ''}`
      : runner.last_seen ? `last seen: ${fmtTime(runner.last_seen)}` : 'never connected yet'}</td>
    <td class="right" style="white-space:nowrap">
      <button class="btn small" data-rename="${runner.id}">Edit</button>
      ${runner.status !== 'revoked'
        ? `<button class="btn small danger" data-revoke="${runner.id}">Revoke secret</button>` : ''}
      <button class="btn small danger" data-del="${runner.id}">Delete</button>
    </td>
  </tr>`).join('');

  ctx.view.innerHTML = `
    <div class="tag-filter-bar" id="machine-tag-filter" hidden></div>
    ${live.length ? filterBox('machines') : ''}
    ${live.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th>Machine</th><th>Status</th><th>Engines</th><th>Load</th><th>Seen</th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${live.map(card).join('')}</div>`)
      : emptyState(machineTagFilter.length ? 'No matching machines' : 'No remote machines',
        machineTagFilter.length ? 'No machines carry the selected tag(s).' : 'Everything runs locally. Add a machine if you want to dispatch work to another computer.')}
    ${runners.some((r) => r.status === 'revoked')
      ? `<h3 style="margin:22px 0 8px;font-size:13px" class="faint">Revoked (${runners.filter((r) => r.status === 'revoked').length})</h3>
         <div class="row wrap">${runners.filter((r) => r.status === 'revoked')
            .map((r) => `<span class="chip" data-filter-name="${esc(r.name)}">${esc(r.name)}</span>`).join('')}</div>` : ''}
  `;

  wireTagFilterBar(ctx.view.querySelector('#machine-tag-filter'), {
    selected: machineTagFilter,
    onChange: (next) => { machineTagFilter = next; machinesView(_args, ctx); },
  });
  document.getElementById('new-machine').onclick = () => openNewMachine(ctx);
  wireFilter(ctx.view, 'machines');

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
      let tagPicker = null;
      modal({
        title: 'Edit machine',
        body: `<label class="field"><span class="lbl">Name</span>
          <input type="text" id="m-name" value="${esc(runner.name)}"></label>
          <div class="field"><span class="lbl">Tags</span>
            <div id="m-tags"></div>
            <span class="hint">Press Enter or a comma to add a tag; unknown names are created on the fly.</span></div>`,
        onMount: (overlay) => {
          const host = overlay.querySelector('#m-tags');
          if (host) tagPicker = mountTagPicker(host, { initial: runner.tags || [] });
          overlay.querySelector('#m-name').focus();
        },
        onClose: () => tagPicker?.destroy(),
        actions: [
          { label: 'Cancel', kind: 'ghost' },
          {
            label: 'Save', kind: 'primary',
            onClick: async (overlay) => {
              const name = overlay.querySelector('#m-name').value.trim();
              if (!name) throw new Error('Name is required');
              const payload = { name };
              const tagIds = tagPicker ? tagPicker.getIds() : (runner.tags || []).map((t) => t.id);
              if (!sameIdSet(tagIds, (runner.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
              await api.patch(`/api/runners/${runner.id}`, payload);
              toast('Saved', 'ok');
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
  let tagPicker = null;
  modal({
    title: 'New machine',
    body: `<label class="field"><span class="lbl">Name</span>
        <input type="text" id="m-name" placeholder="e.g. MacBook / GPU server" autofocus>
        <span class="hint">After creating it you get a command to paste on that machine.</span>
      </label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="m-tags"></div>
        <span class="hint">Press Enter or a comma to add a tag; unknown names are created on the fly.</span></div>`,
    onMount: (overlay) => {
      const host = overlay.querySelector('#m-tags');
      if (host) tagPicker = mountTagPicker(host, { initial: [] });
    },
    onClose: () => tagPicker?.destroy(),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Create and show secret',
        kind: 'primary',
        onClick: async (overlay) => {
          const name = overlay.querySelector('#m-name').value.trim();
          if (!name) throw new Error('Name is required');
          const tagIds = tagPicker ? tagPicker.getIds() : [];
          const created = await api.post('/api/runners', { name, tag_ids: tagIds });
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
  let setupOs = 'ubuntu';
  try {
    const saved = localStorage.getItem('orch_howto_setup_os');
    if (['ubuntu', 'windows', 'macos'].includes(saved)) setupOs = saved;
  } catch { /* storage unavailable */ }
  modal({
    title: 'Save this secret now',
    wide: true,
    body: `<div class="notice warn" style="margin-bottom:12px">
        This is the only moment you see the client secret. Only its hash stays in the database —
        after closing this window (including the <b>Esc</b> key or a click on the backdrop) it cannot
        be recovered. Your only option then is to revoke the secret and create a new one.
      </div>
      <label class="field"><span class="lbl">Command to run on the machine "${esc(created.name)}"</span>
        <textarea id="cmd" readonly style="min-height:98px;font-family:var(--mono);font-size:12px">${esc(command)}</textarea>
      </label>
      <p class="hint">The worker needs Python 3.11+ and <span class="mono">websockets</span> — <span class="mono">run-worker.sh</span>
        creates the environment itself. If the repository lives under a different path on that machine,
        add <span class="mono">--path-map /server-path=/local-path</span>.
        Need host packages first? See <a href="#/howto/install-${setupOs}">Help → Machine setup</a>
        (<a href="#/howto/install-ubuntu">Ubuntu</a> · <a href="#/howto/install-windows">Windows</a> · <a href="#/howto/install-macos">macOS</a>).</p>`,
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
            toast('Copied', 'ok');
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
