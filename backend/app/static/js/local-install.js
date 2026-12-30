import { api, ApiError, openSocket } from './api.js';
import { esc, icon, modal, toast, fmtTime } from './ui.js';

// Local engine install (docs/local-engine-install-contract.md): installs run
// on the machine that hosts the backend itself, via
// POST /api/system/engines/install, polled at
// GET /api/system/engines/install/{job_id} and streamed over the global WS
// as kind `local.engine_install`. Mirrors the remote flow in views/machines.js
// (installBlockReason / installOutcomeHtml) but never touches a worker:
// runner_id is always the "local" sentinel and the gate is the backend's
// ALLOW_LOCAL_INSTALL flag, reported as `allow_local_install`.

export const LOCAL_INSTALLABLE = ['claude', 'codex', 'copilot', 'qwen', 'opencode', 'gemini'];
// Local jobs never produce cancelled/refused/unknown_job (no worker, no
// transport) — see contract §4. `failed` covers the poll-404 fallback below.
export const LOCAL_FAILED_STATUSES = ['partial', 'failed', 'timeout'];
export const LOCAL_TERMINAL_STATUSES = ['succeeded', ...LOCAL_FAILED_STATUSES];
const PHASE_LABEL = {
  checking: 'checking', installing: 'installing', verifying: 'verifying',
  output: '', done: 'done', error: 'error',
};
// Contract §5: a bare release token, same regex the backend validates.
export const VERSION_RE = /^[0-9A-Za-z][0-9A-Za-z.+-]{0,48}$/;

export function isLocalInstallable(name, installMethods) {
  if (installMethods && typeof installMethods === 'object') {
    return Object.prototype.hasOwnProperty.call(installMethods, name);
  }
  return LOCAL_INSTALLABLE.includes(name);
}

// Why an engine's Install button is disabled, in priority order. Empty = go.
export function localInstallBlockReason(engine, state = {}) {
  const { allowLocalInstall, installInProgress, installMethods } = state;
  if (!isLocalInstallable(engine?.name, installMethods)) {
    return 'this engine cannot be installed locally';
  }
  if (!allowLocalInstall) {
    return 'local installs are disabled — set ALLOW_LOCAL_INSTALL=1 in .env and restart the backend';
  }
  if (installInProgress) return 'another install job is already running on this machine';
  if (engine.installed) return 'already installed';
  return '';
}

export function localInstallButtonHtml(engine, state = {}) {
  if (!isLocalInstallable(engine?.name, state.installMethods)) return '';
  const reason = localInstallBlockReason(engine, state);
  const method = state.installMethods?.[engine.name] || {};
  const versionInput = method.pinnable
    ? `<input type="text" class="tiny" data-local-version="${esc(engine.name)}"
        placeholder="version (latest)" title="Pin a release, e.g. 1.2.3 — empty installs the latest"
        ${reason ? 'disabled' : ''}>`
    : '';
  return `<span class="row gap-8">
      ${versionInput}
      <button type="button" class="btn tiny" data-local-install="${esc(engine.name)}"
        ${reason ? 'disabled' : ''}${reason ? ` title="${esc(reason)}"` : ''}>Install</button>
    </span>`;
}

export function localInstallMethodsHtml(installMethods) {
  const methods = installMethods || {};
  const names = Object.keys(methods);
  if (!names.length) return '';
  return `<details class="tiny mt-12">
    <summary class="faint pointer">how local installs run (${names.length} engines)</summary>
    <div class="mt-6">${names.map((name) => {
      const method = methods[name] || {};
      return `<div class="my-4"><b>${esc(name)}</b> `
        + `<span class="chip">${esc(method.method || '')}</span> `
        + `<span class="mono faint">${esc(method.command || '')}</span>`
        + (method.pinnable ? ` <span class="chip">version pinning</span>` : '')
        + `${method.note ? `<div class="faint">${esc(method.note)}</div>` : ''}</div>`;
    }).join('')}</div></details>`;
}

function installStepKey(step) {
  return `${step?.engine || ''}|${step?.phase || ''}|${step?.at || ''}|${step?.message || ''}`;
}

// The poll returns the authoritative list so far; the WS adds the live tail
// between polls. Merging keeps the tail the poll hasn't seen yet.
export function mergeLocalInstallProgress(current, incoming) {
  const merged = (incoming || []).map((step) => ({ ...step }));
  const seen = new Set(merged.map(installStepKey));
  for (const step of current || []) {
    const key = installStepKey(step);
    if (!seen.has(key)) { merged.push({ ...step }); seen.add(key); }
  }
  return merged;
}

export function localInstallLogHtml(entries, id = 'local-install-log') {
  const lines = (entries || []).map((p) => {
    if (p.phase === 'output') return p.message || '';
    const label = PHASE_LABEL[p.phase] || p.phase || '?';
    return `${p.engine ? `[${p.engine}] ` : ''}${label}${p.message ? ' — ' + p.message : ''}`;
  });
  return `<pre class="mono tiny mt-8 mb-0 maxh-220 overflow-auto prewrap" id="${id}">${lines.map(esc).join('\n')}</pre>`;
}

// Final outcome, in the job's own words: status pill, error reason, and one
// line per engine. Same shape as machines.js installOutcomeHtml.
export function localInstallOutcomeHtml(job) {
  if (!job?.status || !LOCAL_TERMINAL_STATUSES.includes(job.status)) return '';
  const failed = LOCAL_FAILED_STATUSES.includes(job.status);
  const result = job.result || {};
  const error = job.error || result.error || '';
  const entries = Array.isArray(result.engines_out) ? result.engines_out : [];
  const pill = `<span class="badge ${failed ? 'err' : 'ok'} dot">${esc(job.status)}</span>`;
  const rows = entries.map((entry) => {
    const bits = [];
    if (entry.skipped) bits.push(entry.skipped);
    if (entry.version_installed) bits.push(`version ${entry.version_installed}`);
    if (entry.path) bits.push(entry.path);
    if (entry.path_added) bits.push(`${entry.path_added} added to PATH`);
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

// The newest finished local job, shown when the Settings view reopens
// (contract §3 install_last). `install_last` may carry a trimmed progress
// tail, so the log is collapsible.
export function localInstallLastHtml(last) {
  if (!last) return '';
  const log = Array.isArray(last.progress) ? last.progress : [];
  return `<div class="mt-16">
      <h3 class="faint m-0 fs-2">Last local install
        ${last.finished_at ? `<span class="tiny">${esc(fmtTime(last.finished_at))}</span>` : ''}</h3>
      ${localInstallOutcomeHtml(last)}
      ${log.length ? `<details class="mt-6"><summary class="tiny faint pointer">log (${log.length} lines)</summary>
        ${localInstallLogHtml(log, 'local-install-log-last')}</details>` : ''}
    </div>`;
}

export function wireLocalInstall(root, enginesData, { onRefresh } = {}) {
  const installMethods = enginesData?.install_methods || {};
  const allowLocalInstall = enginesData?.allow_local_install === true;
  // The status panel belongs to the engine being installed: render it into
  // that engine's own host in the list. `#local-install-status` stays as a
  // fallback for jobs whose engines are not (yet) known or not listed.
  const fallbackHost = root.querySelector('#local-install-status');
  if (!fallbackHost && !root.querySelector('[data-local-install-status]')) return;
  const hostFor = (engines) => {
    for (const name of engines || []) {
      const host = [...root.querySelectorAll('[data-local-install-status]')]
        .find((el) => el.dataset.localInstallStatus === name);
      if (host) return host;
    }
    return fallbackHost;
  };
  const state = {
    job: null, log: [], polling: null, socket: null, finalized: false, done: false,
    host: null,
  };

  const refreshAfterJob = async () => {
    if (state.polling) { clearInterval(state.polling); state.polling = null; }
    // Keep the socket: a fresh view opens its own and the router closes this
    // one; closing here would drop the terminal frame mid-render.
    try {
      const fresh = await api.get('/api/system/engines');
      if (fresh?.install_in_progress) return; // a newer job took over — let it run
    } catch { /* refresh is best-effort */ }
    onRefresh?.();
  };

  const renderStatus = () => {
    const { job } = state;
    const target = hostFor(job?.engines || enginesData?.install_last?.engines || []);
    if (!target) return;
    if (state.host && state.host !== target) state.host.innerHTML = '';
    state.host = target;
    if (!job) { target.innerHTML = localInstallLastHtml(enginesData?.install_last); return; }
    const running = !job.finished_at && !LOCAL_TERMINAL_STATUSES.includes(job.status);
    target.innerHTML = `<div class="row wrap gap-8 mt-12">
        ${running ? '<span class="spinner"></span>' : ''}
        <b class="tiny">${esc(job.status || 'dispatched')}</b>
        <span class="tiny faint">${(job.engines || []).map(esc).join(', ')}</span>
        ${running ? '<span class="tiny faint">— the installer\'s output streams below</span>' : ''}
      </div>
      ${localInstallLogHtml(state.log)}
      ${running ? '' : localInstallOutcomeHtml(job)}`;
  };

  const disableButtons = () => {
    root.querySelectorAll('[data-local-install]').forEach((btn) => {
      btn.disabled = true;
      btn.title = 'an install job is already running on this machine';
    });
    root.querySelectorAll('[data-local-version]').forEach((input) => { input.disabled = true; });
  };

  const handleJobUpdate = (job) => {
    if (state.done || !job || state.finalized) return;
    if (state.job && job.job_id && job.job_id !== state.job.job_id) return;
    state.job = job;
    if (Array.isArray(job.progress)) {
      state.log = mergeLocalInstallProgress(state.log, job.progress);
    }
    renderStatus();
    if (LOCAL_TERMINAL_STATUSES.includes(job.status) || job.finished_at) {
      state.finalized = true;
      const engines = (job.engines || []).join(', ') || 'install';
      const reason = job.error || job.result?.error || '';
      if (job.status === 'succeeded') toast(`Install finished: ${engines}`, 'ok');
      else toast(`Install ${engines}: ${job.status}${reason ? ' — ' + reason : ''}`, 'err');
      // Give the outcome a moment on screen, then rediscover so the engine
      // list shows the newly installed binary.
      setTimeout(() => { if (!state.done) refreshAfterJob(); }, 1200);
    }
  };

  const pollJob = (jobId) => {
    if (state.polling) clearInterval(state.polling);
    state.polling = setInterval(async () => {
      if (state.done || !state.job || state.job.job_id !== jobId) return;
      try {
        handleJobUpdate(await api.get(`/api/system/engines/install/${jobId}`));
      } catch (err) {
        // Local jobs are never `unknown_job` (contract §4) — a 404 means the
        // ring dropped it or the backend restarted, so surface it as failed.
        if (err instanceof ApiError && err.status === 404) {
          handleJobUpdate({ ...state.job, job_id: jobId, status: 'failed',
            error: 'unknown install job', finished_at: new Date().toISOString() });
        }
      }
    }, 2000);
  };

  const attachSocket = () => {
    state.socket = openSocket('/ws/global');
    state.socket.addEventListener('message', (event) => {
      if (state.done) return;
      let data = {};
      try { data = JSON.parse(event.data); } catch { return; }
      // Discriminator is `kind`, not job_id: never react to the remote flow.
      if (data.kind !== 'local.engine_install') return;
      if (data.runner_id && data.runner_id !== 'local') return;
      if (!state.job) {
        if (!data.job_id) return;
        state.job = { job_id: data.job_id, runner_id: 'local', engines: [],
                      status: 'running', progress: [] };
        disableButtons();
        pollJob(data.job_id);
      }
      if (data.job_id && data.job_id !== state.job.job_id) return;
      const merged = { ...state.job, ...data };
      if (data.finished_at || LOCAL_TERMINAL_STATUSES.includes(data.status)) handleJobUpdate(merged);
      else { state.job = merged; state.log = mergeLocalInstallProgress(state.log, [data]); renderStatus(); }
    });
  };

  // Show the exact command that will run on this machine before starting —
  // it is a vendor installer script, so the user reads it first.
  const confirmInstall = (name, version) => new Promise((resolve) => {
    const method = installMethods[name] || null;
    modal({
      title: `Install ${name} locally`,
      body: `<p class="tiny">This runs on <b>this computer</b> (the backend's own machine)
          as the backend's user; its output streams under this engine while it works.</p>
        <pre class="mono tiny m-0 maxh-120 overflow-auto prewrap">${esc(method?.command || '(command unknown — refresh the page)')}</pre>
        ${method?.note ? `<p class="hint mt-8">${esc(method.note)}</p>` : ''}
        ${method?.source ? `<p class="hint">Source: <a href="${esc(method.source)}" target="_blank" rel="noreferrer">${esc(method.source)}</a></p>` : ''}
        <p class="hint">Version: <b>${version ? esc(version) : 'latest'}</b></p>`,
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => resolve(false) },
        { label: 'Install', kind: 'primary', onClick: () => resolve(true) },
      ],
      onClose: () => resolve(false),
    });
  });

  const startInstall = async (name) => {
    const input = root.querySelector(`[data-local-version="${name}"]`);
    const method = installMethods[name] || {};
    let version = '';
    if (method.pinnable && input) {
      version = input.value.trim();
      if (version && !VERSION_RE.test(version)) {
        toast(`Version must be a bare release token (e.g. 1.2.3) — got “${version}”`, 'err');
        return;
      }
    }
    if (!await confirmInstall(name, version)) return;
    try {
      const started = await api.post('/api/system/engines/install', {
        engines: [name],
        // Non-pinnable recipes ignore the pin server-side, but the UI does
        // not collect one for them at all (contract §5).
        ...(version ? { version } : {}),
      });
      state.job = { ...started, status: started.status || 'dispatched', progress: [] };
      state.finalized = false;
      disableButtons();
      renderStatus();
      pollJob(started.job_id);
    } catch (err) {
      toast(err.message || 'Failed to start install', 'err');
    }
  };

  root.querySelectorAll('[data-local-install]').forEach((btn) => {
    if (!btn.disabled) btn.onclick = () => startInstall(btn.dataset.localInstall);
  });

  // A job already running when the view opened: attach immediately.
  if (enginesData?.install_in_progress?.job_id) {
    state.job = { ...enginesData.install_in_progress, status: 'running', progress: [] };
    disableButtons();
    pollJob(enginesData.install_in_progress.job_id);
  }
  attachSocket();
  renderStatus();
}
