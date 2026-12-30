import { api, ApiError, openSocket } from './api.js';
import { copyText, esc, icon, modal, toast, fmtTime } from './ui.js';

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

const CAP_LABEL = {
  resume: 'continue a chat', fork: 'branch a chat', approvals: 'ask before it acts',
  partial_stream: 'answer live', cost: 'report its cost', structured_output: 'return data',
};
const BUILT_IN = ['demo', 'custom'];

// `codex login` inside a sentence of the backend reads as code.
const withCode = (text) => esc(text).replace(/`([^`]+)`/g, '<code>$1</code>');
// "2.1.358 (Claude Code)" and "codex-cli 0.180.0" stand next to the name already.
const shortVersion = (text) => String(text || '').match(/\d+(?:\.\d+)+[\w.+-]*/)?.[0] || text || '';

const statusHost = (name) => `<div data-local-install-status="${esc(name)}"></div>`;

function readyEngineHtml(engine) {
  const caps = Object.entries(engine.caps || {}).filter(([, on]) => on)
    .map(([cap]) => CAP_LABEL[cap] || cap.replaceAll('_', ' '));
  const builtIn = BUILT_IN.includes(engine.name);
  const state = engine.auth_hint ? ['warn', 'check sign-in'] : ['ok', 'ready'];
  return `<div class="engine" data-engine="${esc(engine.name)}">
      <details>
        <summary>
          <b>${esc(engine.label)}</b>
          <span class="mono tiny faint">${esc(shortVersion(engine.version))}</span>
          ${builtIn ? '' : `<span class="engine-state ${state[0]}">${state[1]}</span>`}
          <span class="engine-chev">${icon('chevronDown', 14)}</span>
        </summary>
        <dl class="engine-more">
          ${engine.binary && !builtIn ? `<dt>Program</dt><dd class="mono">${esc(engine.binary)}</dd>` : ''}
          ${caps.length ? `<dt>It can</dt><dd>${esc(caps.join(', '))}</dd>` : ''}
          ${(engine.notes || []).length ? `<dt>Good to know</dt><dd>${engine.notes.map(withCode).join('<br>')}</dd>` : ''}
        </dl>
      </details>
      ${engine.auth_hint ? `<p class="engine-hint">${withCode(engine.auth_hint)}</p>` : ''}
      ${builtIn ? '' : statusHost(engine.name)}
    </div>`;
}

function missingEngineHtml(engine, state) {
  const busy = state.allowLocalInstall && state.installInProgress;
  const button = !isLocalInstallable(engine.name, state.installMethods) ? ''
    : `<button type="button" class="btn small" data-local-install="${esc(engine.name)}"
        ${busy ? 'disabled title="another engine is being installed"' : ''}>${
          state.allowLocalInstall ? 'Install' : 'How to install'}</button>`;
  return `<div class="engine" data-engine="${esc(engine.name)}">
      <div class="engine-row"><b>${esc(engine.label)}</b>${button}</div>
      ${statusHost(engine.name)}
    </div>`;
}

/** How many of the programs that must be installed are there: [found, all]. */
export function countEngines(engines) {
  const real = engines.filter((engine) => !BUILT_IN.includes(engine.name));
  return [real.filter((engine) => engine.installed).length, real.length];
}

/** The engines by what can be done with them: use, install, or neither (built in). */
export function enginesHtml(engines, state) {
  const real = engines.filter((engine) => !BUILT_IN.includes(engine.name));
  const group = (title, rows) => (rows.length
    ? `<h3 class="engine-group">${title}</h3><div class="engine-list">${rows.join('')}</div>` : '');
  return group('On this computer', real.filter((e) => e.installed).map(readyEngineHtml))
    + group('Not installed', real.filter((e) => !e.installed).map((e) => missingEngineHtml(e, state)))
    + group('Always there', engines.filter((e) => BUILT_IN.includes(e.name)).map(readyEngineHtml));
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
  return `<pre class="mono tiny mt-8 mb-0 maxh-220 overflow-auto prewrap engine-code" id="${id}">${lines.map(esc).join('\n')}</pre>`;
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
  // One engine: its error is the reason above already.
  const rows = (error && entries.length === 1 ? [] : entries).map((entry) => {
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
// (contract §3 install_last). A success is one folded line; a failure says why.
export function localInstallLastHtml(last) {
  if (!last) return '';
  const log = Array.isArray(last.progress) ? last.progress : [];
  const when = last.finished_at ? ` ${esc(fmtTime(last.finished_at))}` : '';
  const logHtml = log.length ? localInstallLogHtml(log, 'local-install-log-last') : '';
  if (last.status === 'succeeded') {
    return `<details class="engine-last"><summary>Installed from here${when}</summary>
      ${localInstallOutcomeHtml(last)}${logHtml}</details>`;
  }
  return `<div class="engine-last">${localInstallOutcomeHtml(last)}
      ${logHtml ? `<details class="mt-6"><summary>What the installer said${when}</summary>${logHtml}</details>` : ''}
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
    target.innerHTML = `<div class="engine-last">
        ${running ? '<div class="row gap-8"><span class="spinner"></span><span>Installing. This can take a few minutes.</span></div>' : localInstallOutcomeHtml(job)}
        ${localInstallLogHtml(state.log)}
      </div>`;
    const log = target.querySelector('#local-install-log');
    if (log) log.scrollTop = log.scrollHeight;
  };

  const disableButtons = () => {
    root.querySelectorAll('[data-local-install]').forEach((btn) => {
      btn.disabled = true;
      btn.title = 'another engine is being installed';
    });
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

  const labelOf = (name) => (enginesData?.engines || []).find((e) => e.name === name)?.label || name;

  // The exact command comes first: it is a vendor's installer script, so the user reads it
  // before it runs. Where installing from here is off, the same window is the instruction.
  const openInstall = (name) => {
    const method = installMethods[name] || {};
    const versionOf = (overlay) => overlay.querySelector('#li-version')?.value.trim() || '';
    const commandOf = (version) => (version && VERSION_RE.test(version) && method.command_version
      ? method.command_version.replace('{version}', version) : method.command || '');
    modal({
      title: `Install ${labelOf(name)}`,
      body: `<p class="mt-0">${allowLocalInstall
        ? 'This command runs on the computer Syqenza runs on, as the same user:'
        : 'Run this in a terminal on the computer Syqenza runs on, then press <b>Refresh</b> here:'}</p>
        <pre class="mono tiny m-0 prewrap engine-code" id="li-command">${esc(commandOf(''))}</pre>
        ${method.note ? `<p class="hint">${esc(method.note)}</p>` : ''}
        ${method.pinnable ? `<label class="engine-version" for="li-version">Version</label>
          <input type="text" id="li-version" placeholder="latest" autocomplete="off" spellcheck="false">` : ''}
        ${method.source ? `<p class="hint"><a href="${esc(method.source)}" target="_blank" rel="noreferrer">Instructions of the maker</a></p>` : ''}
        ${allowLocalInstall ? '' : `<p class="hint">To install with one click instead, set
          <code>ALLOW_LOCAL_INSTALL=1</code> in the <code>.env</code> file and start Syqenza again.</p>`}`,
      actions: [
        { label: allowLocalInstall ? 'Cancel' : 'Close', kind: 'ghost' },
        allowLocalInstall
          ? { label: 'Install', kind: 'primary', onClick: (overlay) => startInstall(name, versionOf(overlay)) }
          : { label: 'Copy the command', kind: 'primary', onClick: async (overlay) => {
              const done = await copyText(overlay.querySelector('#li-command').textContent);
              toast(done ? 'Copied' : 'Could not copy. Select the command and press Ctrl+C.', done ? 'ok' : 'err');
              return false;
            } },
      ],
      onMount: (overlay) => overlay.querySelector('#li-version')?.addEventListener('input', () => {
        overlay.querySelector('#li-command').textContent = commandOf(versionOf(overlay));
      }),
    });
  };

  // `false` keeps the window open.
  const startInstall = async (name, version) => {
    if (version && !VERSION_RE.test(version)) {
      toast(`A version is a number like 1.2.3, not “${version}”`, 'err');
      return false;
    }
    const started = await api.post('/api/system/engines/install', {
      engines: [name], ...(version ? { version } : {}),
    });
    state.job = { ...started, engines: started.engines || [name],
                  status: started.status || 'dispatched', progress: [] };
    state.log = [];
    state.finalized = false;
    disableButtons();
    renderStatus();
    pollJob(started.job_id);
    return true;
  };

  root.querySelectorAll('[data-local-install]').forEach((btn) => {
    if (!btn.disabled) btn.onclick = () => openInstall(btn.dataset.localInstall);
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
