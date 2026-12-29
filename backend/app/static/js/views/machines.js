import { api, ApiError, openSocket } from '../api.js';
import {
  esc, icon, modal, toast, fmtTime, confirmAction, emptyState, viewMode, wireViewToggle,
  wireFilter, infoButton, listBar, card as uiCard,
} from '../ui.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';
import { pinnedFirst, thingMenu } from '../marks.js';

let machineTagFilter = [];

// The "Machines" view — remote computers on which the agents should run (workers).
// The worker connects TO us (pull), so no ports need to be opened on the remote machine.

function statusPill(runner) {
  if (runner.status === 'revoked') return '<span class="badge err dot">revoked</span>';
  if (runner.online) return '<span class="badge ok dot">online</span>';
  return '<span class="badge warn dot">offline</span>';
}

// One chip per machine: the newest remote install and whether it worked. A red
// one is the only hint the list gives that the panel has something to explain.
function installStatusChip(runner) {
  const status = runner.install_last_status;
  if (!status) return '';
  const failed = FAILED_STATUSES.includes(status);
  return `<span class="chip ${failed ? 'err' : 'ok'}" title="last remote install on this machine">`
       + `${failed ? '✗' : '✓'} install ${esc(status)}</span>`;
}

function card(runner) {
  const engines = (runner.engines || []).map((e) =>
    `<span class="chip ${e.installed ? 'ok' : 'dim'}" title="${esc(e.version || '')}">${esc(e.name)}${e.installed ? '' : ' ✗'}</span>`
  ).join(' ');
  const busy = runner.online
    ? `<span class="chip">${runner.busy}/${runner.max_concurrency} turns</span>` : '';
  return `<div class="card machine" data-runner="${runner.id}" data-filter-name="${esc(runner.name)}" data-card="[data-info]" tabindex="0">
    <div class="card-top">
      <div class="agent-avatar">${icon('machine', 18)}</div>
      <div class="flex1">
        <b>${esc(runner.name)}</b>
        <div class="tiny faint">${esc(runner.host || 'no hostname')} ${runner.platform ? '· ' + esc(runner.platform) : ''}</div>
      </div>
      ${statusPill(runner)}
      ${machineMenu(runner)}
    </div>
    <div class="row wrap card-tags my-12">
      ${engines || '<span class="chip dim">no engines reported</span>'}
      ${busy}
      <span class="chip">${runner.agents} agent(s)</span>
      ${runner.commands ? `<span class="chip">${runner.commands} command(s)</span>` : ''}
      ${installStatusChip(runner)}
      ${runner.tags?.length ? renderTags(runner.tags) : ''}
    </div>
    <p class="tiny faint mt-0 mb-12">
      ${runner.online
        ? `connected${runner.last_seen ? ' · ' + fmtTime(runner.last_seen) : ''}`
        : runner.last_seen ? `last seen: ${fmtTime(runner.last_seen)}` : 'never connected yet'}
    </p>
  </div>`;
}

const machineMenu = (runner) => thingMenu('machine', runner, [
  { label: 'Details and engines', attrs: `data-info="${runner.id}"`, icon: 'machine' },
  { label: 'Edit', attrs: `data-rename="${runner.id}"`, icon: 'settings' },
  '-',
  runner.status !== 'revoked' && { label: 'Disconnect', attrs: `data-revoke="${runner.id}"`, icon: 'env', danger: true,
    title: 'Revokes its secret' },
  { label: 'Delete', attrs: `data-del="${runner.id}"`, icon: 'x', danger: true },
]);

export async function machinesView(_args, ctx) {
  const mode = viewMode('machines', 'grid');
  ctx.setChrome('Machines', '<button class="btn primary" id="new-machine">+ New machine</button>',
    infoButton(`Agents run on this computer unless you add another one. Start <span class="mono">./run-worker.sh</span> there and it
      connects by itself — no ports to open. Its secret is shown only once.`));
  wireViewToggle(() => machinesView(_args, ctx));
  const runners = pinnedFirst(await api.get(`/api/runners?archived=false${tagFilterQuery(machineTagFilter)}`));
  if (ctx.stale) return;

  // The same machines as one row each — both action buttons live in the row,
  // so the bindings below work in either layout.
  const live = runners.filter((r) => r.status !== 'revoked');
  const listRows = live.map((runner) => `<tr data-runner="${runner.id}" data-filter-name="${esc(runner.name)}" data-card="[data-info]" tabindex="0">
    <td><b>${esc(runner.name)}</b>
      <div class="tiny faint">${esc(runner.host || 'no hostname')}${runner.platform ? ' · ' + esc(runner.platform) : ''}</div>
      ${runner.tags?.length ? `<div class="mt-4">${renderTags(runner.tags)}</div>` : ''}</td>
    <td>${statusPill(runner)}</td>
    <td class="tiny">${(runner.engines || []).map((e) =>
      `<span class="chip ${e.installed ? 'ok' : 'dim'}" title="${esc(e.version || '')}">${esc(e.name)}${e.installed ? '' : ' ✗'}</span>`).join(' ') || '<span class="chip dim">no engines reported</span>'}</td>
    <td class="tiny nowrap">
      <span class="chip">${runner.agents} agent(s)</span>
      ${runner.commands ? `<span class="chip">${runner.commands} command(s)</span>` : ''}
      ${runner.online ? `<span class="chip">${runner.busy}/${runner.max_concurrency} turns</span>` : ''}
      ${installStatusChip(runner)}</td>
    <td class="tiny faint nowrap">${runner.online
      ? `connected${runner.last_seen ? ' · ' + fmtTime(runner.last_seen) : ''}`
      : runner.last_seen ? `last seen: ${fmtTime(runner.last_seen)}` : 'never connected yet'}</td>
    <td class="right nowrap">${machineMenu(runner)}</td>
  </tr>`).join('');

  ctx.view.innerHTML = `
    ${listBar({ key: 'machines', mode, tags: 'machine-tag-filter', archives: 'machines' })}
    ${live.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th>Machine</th><th>Status</th><th>Engines</th><th>Load</th><th>Seen</th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${live.map(card).join('')}</div>`)
      : machineTagFilter.length ? emptyState('No matching machines', 'No machine carries the selected tags.')
        : emptyState('Everything runs on this computer', 'Add another machine when you want agents to work there too.',
          { label: 'Add a machine', click: '#new-machine' })}
    ${runners.some((r) => r.status === 'revoked')
      ? uiCard({ cls: 'mt-24 maxw-720', title: 'Disconnected machines', icon: 'machine',
        body: `<p class="tiny faint mt-0">Their secret was revoked, so they cannot come back by themselves. <b>Connect again</b> gives a machine
          a new secret; its name, tags, agents and commands stay as they were.</p>${runners.filter((r) => r.status === 'revoked').map((r) => `
          <div class="line-row" data-filter-name="${esc(r.name)}"><span class="line-ico">${icon('machine', 14)}</span>
            <span class="line-main"><b>${esc(r.name)}</b><span class="tiny faint">${esc(r.host || 'no hostname')}${
              r.agents ? ` · ${r.agents} agent(s) wait for it` : ''}</span></span>
            <button type="button" class="btn small" data-restore="${r.id}">Connect again</button>
            ${machineMenu(r)}</div>`).join('')}` }) : ''}
  `;

  ctx.view.querySelectorAll('[data-info]').forEach((btn) => {
    btn.onclick = () => openMachineInfo(ctx, btn.dataset.info);
  });

  wireTagFilterBar(ctx.view.querySelector('#machine-tag-filter'), {
    selected: machineTagFilter,
    onChange: (next) => { machineTagFilter = next; machinesView(_args, ctx); },
  });
  document.getElementById('new-machine').onclick = () => openNewMachine(ctx);
  wireFilter(ctx.view, 'machines');

  ctx.view.querySelectorAll('[data-revoke]').forEach((btn) => {
    btn.onclick = async () => {
      if (!await confirmAction('Revoke the secret? The worker loses its connection. You can connect the machine again later, with a new secret.',
                               'Disconnect')) return;
      await api.post(`/api/runners/${btn.dataset.revoke}/revoke`, {});
      toast('Secret revoked', 'ok');
      machinesView([], ctx);
    };
  });
  ctx.view.querySelectorAll('[data-restore]').forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        showSecret(await api.post(`/api/runners/${btn.dataset.restore}/restore`, {}), ctx);
      } catch (err) {
        toast(err.message || 'Could not connect the machine again', 'err');
        btn.disabled = false;
      }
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

// --------------------------------------------------------------------------- //
//  Machine info modal: worker identity + engines table + remote install (the
//  vendor's own installer script). The Edit / New machine modals stay untouched
//  — this one is read-oriented.
// --------------------------------------------------------------------------- //

// Engines the server can install remotely (mirrors the server-side recipe
// allowlist: `demo` and `custom` are never installable — they render with
// no Install button at all).
const INSTALLABLE_ENGINES = ['claude', 'codex', 'copilot', 'qwen', 'opencode', 'gemini'];

// Job statuses that mean "this did not install everything it was asked to" —
// they get a red pill and the worker's own words underneath.
const FAILED_STATUSES = ['partial', 'failed', 'refused', 'timeout', 'unknown_job'];
const TERMINAL_STATUSES = ['succeeded', ...FAILED_STATUSES];

const PHASE_LABEL = {
  checking: 'checking', installing: 'installing', verifying: 'verifying',
  output: '', done: 'done', error: 'error',
};

function installBlockReason(eng, runner) {
  if (!INSTALLABLE_ENGINES.includes(eng.name)) return 'this engine cannot be installed remotely';
  if (!runner.online) return 'machine is offline — start run-worker.sh on it';
  if (runner.worker?.install_supported === false) {
    return `this machine runs worker ${runner.version || '?'} — update it there (git pull + restart run-worker.sh)`;
  }
  if (!(runner.worker?.allow_install)) return 'installs are disabled on the worker (--allow-install)';
  if (runner.install_in_progress) return 'another install job is already running on this machine';
  if (eng.installed) return 'already installed';
  return '';
}

// One log line of a job: the installer's own output is shown as it comes, the
// phase milestones are labelled.
function installStepKey(step) {
  return `${step?.engine || ''}|${step?.phase || ''}|${step?.at || ''}|${step?.message || ''}`;
}

// The poll returns the authoritative list so far; the WS adds the live tail
// between two polls. Replacing the log with the poll would throw that tail away
// (and, on the finish frame, the whole log) — so keep what only we have seen.
export function mergeInstallProgress(current, incoming) {
  const merged = (incoming || []).map((step) => ({ ...step }));
  const seen = new Set(merged.map(installStepKey));
  for (const step of current || []) {
    const key = installStepKey(step);
    if (!seen.has(key)) {
      merged.push({ ...step });
      seen.add(key);
    }
  }
  return merged;
}

function enginesTableHtml(engines, runner) {
  const rows = (engines || []).map((eng) => {
    const reason = installBlockReason(eng, runner);
    const action = INSTALLABLE_ENGINES.includes(eng.name)
      ? `<button class="btn tiny" data-install="${esc(eng.name)}"${reason ? ' disabled' : ''}${reason ? ` title="${esc(reason)}"` : ''}>Install</button>`
      : '';
    return `<tr data-engine-row="${esc(eng.name)}">
      <td><b>${esc(eng.name)}</b>${eng.label ? ` <span class="faint tiny">${esc(eng.label)}</span>` : ''}</td>
      <td>${eng.installed
        ? `<span title="installed" class="text-green">${icon('check', 13)}</span>`
        : `<span class="faint" title="not installed">${icon('x', 13)}</span>`}</td>
      <td class="mono tiny">${esc(eng.version || '—')}</td>
      <td class="tiny">${eng.auth_hint ? `<span title="${esc(eng.auth_hint)}" class="text-amber">${esc(eng.auth_hint)}</span>` : ''}</td>
      <td class="right">${action}</td>
    </tr>`;
  }).join('');
  return `<table class="table">
    <thead><tr><th>Engine</th><th>Installed</th><th>Version</th><th>Auth hint</th><th></th></tr></thead>
    <tbody>${rows || '<tr><td colspan="5" class="faint tiny">no engines reported</td></tr>'}</tbody>
  </table>`;
}

function installLogHtml(entries, id = 'm-install-log') {
  const lines = (entries || []).map((p) => {
    if (p.phase === 'output') return p.message || '';
    const label = PHASE_LABEL[p.phase] || p.phase || '?';
    return `${p.engine ? `[${p.engine}] ` : ''}${label}${p.message ? ' — ' + p.message : ''}`;
  });
  return `<pre class="mono tiny mt-8 mb-0 maxh-220 overflow-auto prewrap" id="${id}">${lines.map(esc).join('\n')}</pre>`;
}

// Why it failed, in the worker's own words: the job's error plus one line per
// engine (the installer's last line is already inside `error`).
function installOutcomeHtml(job) {
  if (!job?.status || !TERMINAL_STATUSES.includes(job.status)) return '';
  const failed = FAILED_STATUSES.includes(job.status);
  const result = job.result || {};
  const error = job.error || result.error || '';
  const entries = Array.isArray(result.engines_out) ? result.engines_out : [];
  const pill = `<span class="badge ${failed ? 'err' : 'ok'} dot">${esc(job.status)}</span>`;
  const rows = entries.map((entry) => {
    const bits = [];
    if (entry.skipped) bits.push(entry.skipped);
    if (entry.version_installed) bits.push(`version ${entry.version_installed}`);
    if (entry.path) bits.push(entry.path);
    if (entry.path_added) bits.push(`${entry.path_added} added to the worker's PATH`);
    if (entry.error) bits.push(`✗ ${entry.error}`);
    return `<div class="tiny${entry.error ? '' : ' faint'}"><b>${esc(entry.name || '?')}</b>`
         + `${bits.length ? ' — ' + esc(bits.join(' · ')) : ''}</div>`;
  }).join('');
  return `<div class="mt-12">
      <div class="row gap-8">${pill}
        <span class="tiny faint">${(job.engines || []).map(esc).join(', ')}</span>
      </div>
      ${error ? `<div class="notice ${failed ? 'err' : 'warn'} mt-8">
          <b class="tiny">Reason:</b> <span class="mono tiny">${esc(error)}</span></div>` : ''}
      ${rows ? `<div class="mt-6">${rows}</div>` : ''}
    </div>`;
}

// What each Install button would run: the vendor's installer script, straight
// from the server-side recipe allowlist (`install_methods` on the detail).
function installerCommandsHtml(runner) {
  const methods = runner.install_methods || {};
  const names = Object.keys(methods);
  if (!names.length) return '';
  return `<details class="tiny mt-12">
    <summary class="faint pointer">how installs run (${names.length} engines)</summary>
    <div class="mt-6">${names.map((name) => {
      const method = methods[name] || {};
      return `<div class="my-4"><b>${esc(name)}</b> `
        + `<span class="chip">${esc(method.method || '')}</span> `
        + `<span class="mono faint">${esc(method.command || '')}</span>`
        + `${method.note ? `<div class="faint">${esc(method.note)}</div>` : ''}</div>`;
    }).join('')}</div></details>`;
}

async function openMachineInfo(ctx, runnerId) {
  let runner;
  try {
    runner = await api.get(`/api/runners/${runnerId}`);
  } catch (err) {
    toast(err.message || 'Failed to load machine', 'err');
    return;
  }
  const allowInstall = runner.worker?.allow_install === true;
  const enginesStale = runner.engines_live === false
    ? ' title="engine data from last connection — machine is offline"' : '';
  const installBadge = runner.status === 'revoked' ? ''
    : !allowInstall
      ? `<span class="chip dim">installs disabled (--allow-install)</span>`
      : runner.worker?.install_supported === false
        ? `<span class="chip warn" title="the worker on that machine is older than the install protocol — update it there">worker too old to install</span>`
        : `<span class="chip ok">installs: allowed (vendor installer)</span>`;

  const scopeItems = (runner.scope || []);
  const modalState = { job: null, log: [], polling: null, socket: null, done: false, finalized: false };

  const overlay = modal({
    title: `Machine — ${runner.name}`,
    wide: true,
    body: `<div class="row wrap mb-12">
        ${statusPill(runner)}
        <span class="tiny faint">${esc(runner.host || 'no hostname')}${runner.platform ? ' · ' + esc(runner.platform) : ''}</span>
        <span class="chip">worker ${esc(runner.version || '—')}</span>
        <span class="chip">last seen: ${runner.last_seen ? esc(fmtTime(runner.last_seen)) : 'never connected yet'}</span>
        <span class="chip">${runner.agents ?? 0} agent(s)</span>
        ${runner.commands ? `<span class="chip">${runner.commands} command(s)</span>` : ''}
        ${runner.online ? `<span class="chip">${runner.busy}/${runner.max_concurrency} turns</span>` : ''}
        ${installBadge}
      </div>
      ${runner.tags?.length ? `<div class="mb-12">${renderTags(runner.tags)}</div>` : ''}
      ${scopeItems.length ? `<details class="mono tiny mb-12">
        <summary class="faint pointer">scope (${scopeItems.length})</summary>
        <div class="mt-6">${scopeItems.map((s) => `<div>${esc(typeof s === 'string' ? s : JSON.stringify(s))}</div>`).join('')}</div>
      </details>` : ''}
      <h3${enginesStale} class="mt-16 mb-8 fs-2">Engines</h3>
      <div id="m-engines">${enginesTableHtml(runner.engines, runner)}</div>
      ${installerCommandsHtml(runner)}
      <div id="m-install-status"></div>`,
    actions: [
      { label: 'Close', kind: 'ghost' },
    ],
    onClose: () => {
      modalState.done = true;
      if (modalState.polling) clearInterval(modalState.polling);
      modalState.socket?.close();
    },
  });

  const enginesHost = overlay.querySelector('#m-engines');
  const statusHost = overlay.querySelector('#m-install-status');

  // --- install flow --------------------------------------------------------
  // The newest finished job of this machine — what a reopen (or a panel that
  // was closed while the install ran) has to explain itself with.
  const renderLastInstall = () => {
    const last = runner.install_last;
    if (!last) return '';
    const log = Array.isArray(last.progress) ? last.progress : [];
    return `<div class="mt-16">
        <h3 class="faint m-0 fs-2">Last install
          ${last.finished_at ? `<span class="tiny">${esc(fmtTime(last.finished_at))}</span>` : ''}</h3>
        ${installOutcomeHtml(last)}
        ${log.length ? `<details class="mt-6"><summary class="tiny faint pointer">log (${log.length} lines)</summary>
          ${installLogHtml(log, 'm-install-log-last')}</details>` : ''}
      </div>`;
  };

  const renderInstallStatus = () => {
    const { job } = modalState;
    if (!job) { statusHost.innerHTML = renderLastInstall(); return; }
    const running = !job.finished_at && !TERMINAL_STATUSES.includes(job.status);
    statusHost.innerHTML = `<div class="row wrap gap-8 mt-12">
        ${running ? '<span class="spinner"></span>' : ''}
        <b class="tiny">${esc(job.status || 'dispatched')}</b>
        <span class="tiny faint">${(job.engines || []).map(esc).join(', ')}</span>
        ${running ? '<span class="tiny faint">— the installer\'s output streams below</span>' : ''}
      </div>
      ${installLogHtml(modalState.log)}
      ${running ? '' : installOutcomeHtml(job)}`;
  };

  const appendProgress = (entries) => {
    modalState.log = mergeInstallProgress(modalState.log, entries);
    renderInstallStatus();
  };

  const refreshAfterJob = async () => {
    modalState.polling && clearInterval(modalState.polling);
    modalState.polling = null;
    modalState.socket?.close();
    modalState.socket = null;
    try {
      const fresh = await api.get(`/api/runners/${runner.id}`);
      runner = fresh;
      runner.install_in_progress = null;
      enginesHost.innerHTML = enginesTableHtml(fresh.engines, runner);
      wireInstallButtons();
    } catch { /* the refresh is best-effort */ }
    machinesView([], ctx);
  };

  const disableInstallButtons = () => {
    enginesHost.querySelectorAll('[data-install]').forEach((b) => {
      b.disabled = true;
      b.title = 'an install job is already running on this machine';
    });
  };

  const handleJobUpdate = (job) => {
    if (modalState.done || !job || modalState.finalized) return;
    if (modalState.job && job.job_id && job.job_id !== modalState.job.job_id) return;
    modalState.job = job;
    // Every poll returns the complete list so far, so it is the authority — but
    // the WS tail that arrived since the last poll is only in our log, and the
    // finish frame carries no `progress` at all. Merging keeps both.
    if (Array.isArray(job.progress)) {
      modalState.log = mergeInstallProgress(modalState.log, job.progress);
    }
    renderInstallStatus();
    if (TERMINAL_STATUSES.includes(job.status) || job.finished_at) {
      modalState.finalized = true;
      const engines = (job.engines || []).join(', ') || 'install';
      const reason = job.error || job.result?.error || '';
      if (job.status === 'succeeded') toast(`Install finished: ${engines}`, 'ok');
      else if (job.status === 'unknown_job') {
        toast(`Install ${engines}: the server lost track of the job`
              + (reason ? ` — ${reason}` : ''), 'err');
      } else toast(`Install ${engines}: ${job.status}${reason ? ' — ' + reason : ''}`, 'err');
      refreshAfterJob();
    }
  };

  const pollJob = (jobId) => {
    modalState.polling = setInterval(async () => {
      if (modalState.done || !modalState.job || modalState.job.job_id !== jobId) return;
      try {
        const job = await api.get(`/api/runners/${runner.id}/engines/install/${jobId}`);
        handleJobUpdate(job);
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          handleJobUpdate({ ...modalState.job, job_id: jobId, status: 'unknown_job', finished_at: new Date().toISOString() });
        }
      }
    }, 2000);
  };

  const attachSocket = () => {
    modalState.socket = openSocket('/ws/global');
    modalState.socket.addEventListener('message', (event) => {
      if (modalState.done) return;
      let data = {};
      try { data = JSON.parse(event.data); } catch { return; }
      if (data.kind !== 'runner.engine_install') return;
      if (data.runner_id && data.runner_id !== runner.id) return;
      if (!modalState.job) {
        // Started somewhere else (another tab, or a second click): adopt it, so
        // this panel shows the same job instead of nothing.
        if (!data.job_id) return;
        modalState.job = { job_id: data.job_id, runner_id: runner.id, engines: [],
                           status: 'running', progress: [] };
        disableInstallButtons();
        pollJob(data.job_id);
      }
      if (data.job_id && data.job_id !== modalState.job.job_id) return;
      // Merge the live event into the job we are tracking (polling stays as fallback).
      const merged = { ...modalState.job, ...data };
      if (data.finished_at || TERMINAL_STATUSES.includes(data.status)) handleJobUpdate(merged);
      else { modalState.job = merged; appendProgress([data]); }
    });
  };

  // The confirmation window shows the exact command that will run on the remote
  // machine — an install is a `curl | sh` from the vendor, and the user should
  // read it before clicking. `modal()` is single-overlay, so this replaces the
  // panel; after it settles we re-open it (see the note in `startInstall`).
  const confirmInstall = (name) => new Promise((resolve) => {
    const method = (runner.install_methods || {})[name] || null;
    modal({
      title: `Install ${name}`,
      body: `<p class="tiny">This runs on <b>${esc(runner.name)}</b> as the worker's own user;
        its output streams into the machine panel while it works.</p>
        <pre class="mono tiny m-0 maxh-120 overflow-auto prewrap">${esc(method?.command || '(command unknown — refresh the page)')}</pre>
        ${method?.note ? `<p class="hint mt-8">${esc(method.note)}</p>` : ''}
        ${method?.source ? `<p class="hint">Source: <a href="${esc(method.source)}" target="_blank" rel="noreferrer">${esc(method.source)}</a></p>` : ''}`,
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => resolve(false) },
        { label: 'Install', kind: 'primary', onClick: () => resolve(true) },
      ],
      onClose: () => resolve(false),
    });
  });

  const startInstall = async (name) => {
    const ok = await confirmInstall(name);
    if (ok) {
      try {
        await api.post(`/api/runners/${runner.id}/engines/install`, { engines: [name] });
      } catch (err) {
        toast(err.message || 'Failed to start install', 'err');
      }
    }
    // Re-open the panel: on success the job is already `install_in_progress` on
    // the server (stored before the 202 is returned), so the fresh window opens
    // with it attached (spinner + live log); on cancel/409 the user lands back
    // here, and a job that already finished shows up as `install_last`.
    openMachineInfo(ctx, runner.id);
  };

  const wireInstallButtons = () => {
    enginesHost.querySelectorAll('[data-install]').forEach((btn) => {
      btn.onclick = () => startInstall(btn.dataset.install);
    });
  };

  // An install already dispatched to this machine: open with the job attached.
  if (runner.install_in_progress) {
    modalState.job = { ...runner.install_in_progress, status: 'running', progress: [] };
    disableInstallButtons();
    pollJob(runner.install_in_progress.job_id);
  }
  attachSocket();
  renderInstallStatus();
  wireInstallButtons();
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
        <div id="m-tags"></div></div>`,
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
    body: `<div class="notice warn mb-12">
        This is the only moment you see the client secret. Only its hash stays in the database —
        after closing this window (including the <b>Esc</b> key or a click on the backdrop) it cannot
        be recovered. If you lose it: disconnect the machine and choose <b>Connect again</b> for a new one.
      </div>
      <label class="field"><span class="lbl">Command to run on the machine "${esc(created.name)}"</span>
        <textarea id="cmd" readonly class="minh-98 mono fs-1">${esc(command)}</textarea>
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
