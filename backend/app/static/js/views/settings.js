import { api, setToken, token } from '../api.js';
import { esc, icon, toast, fmtTime, infoButton } from '../ui.js';
import { themeMode, setThemeMode } from '../theme.js';
import { copilotInvalidate } from '../copilot.js';

// [API field, lowest value, label, hint] — see services/limits.py
const LIMITS = [
  ['max_agents', 1, 'Agents working at once (total)',
   'Chats and flows together. A remote machine also has its own limit '
   + '(run-worker.sh --max-concurrency).'],
  ['max_agents_per_flow', 0, 'Agents per flow run',
   'Parallel steps of one flow, sub-flows included. 0 = only the total limit.'],
  ['max_flows', 0, 'Flow runs at once',
   'Further runs stay pending and start in turn. Sub-flows do not count. 0 = no limit.'],
];

function limitsCard(limits) {
  return `<div class="card" id="limits-card" data-settings-card="limits">
    <b>Parallel work</b>
    <p class="tiny faint" style="margin:4px 0 12px">Work over a limit waits in the queue —
      it does not fail. A change applies at once; nothing already running is stopped.</p>
    ${LIMITS.map(([key, lowest, label, hint]) => `
      <label class="field"><span class="lbl">${label}</span>
        <input type="number" data-limit="${key}" min="${lowest}" max="100" step="1"
          value="${limits[key]}">
        <span class="hint">${hint}</span></label>`).join('')}
    <button class="btn primary" id="save-limits">Save limits</button>
  </div>`;
}

async function saveLimits(card) {
  const values = {};
  for (const [key, lowest, label] of LIMITS) {
    const number = Number(card.querySelector(`[data-limit="${key}"]`).value || NaN);
    if (!Number.isInteger(number) || number < lowest || number > 100) {
      toast(`${label}: a whole number from ${lowest} to 100`, 'err');
      return;
    }
    values[key] = number;
  }
  try {
    await api.patch('/api/system/limits', values);
    toast('Limits saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the limits', 'err');
  }
}

function providerCard(timeoutS) {
  return `<div class="card" id="provider-card" data-settings-card="providers">
    <b>Model providers</b>
    <p class="tiny faint" style="margin:4px 0 12px">How long a provider chat waits for an answer
      (or for the next streamed chunk) before giving up — slow local reasoning models need
      room. A provider can override this in its own form.</p>
    <label class="field"><span class="lbl">Provider request timeout (seconds)</span>
      <input type="number" id="provider-timeout" min="1" max="600" step="1" value="${timeoutS}">
      <span class="hint">Applies to model fetching and chat replies alike; the default is 30.</span></label>
    <button class="btn primary" id="save-provider-settings">Save provider settings</button>
  </div>`;
}

async function saveProviderSettings(card) {
  const number = Number(card.querySelector('#provider-timeout').value || NaN);
  if (!Number.isInteger(number) || number < 1 || number > 600) {
    toast('Provider timeout: a whole number from 1 to 600 seconds', 'err');
    return;
  }
  try {
    await api.patch('/api/system/provider-settings', { timeout_s: number });
    toast('Provider settings saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the provider settings', 'err');
  }
}

function thinkingCard(maxChars) {
  const value = (maxChars === null || maxChars === undefined) ? '' : maxChars;
  return `<div class="card" id="thinking-card" data-settings-card="thinking">
    <b>Thinking display</b>
    <p class="tiny faint" style="margin:4px 0 12px">How much of an agent's or model's
      reasoning the chats show. Leave empty for unlimited; <b>0</b> hides thinking
      completely; a number keeps only the most recent characters. The full reasoning
      is always stored — this only changes what is rendered.</p>
    <label class="field"><span class="lbl">Max thinking characters</span>
      <input type="number" id="thinking-max-chars" min="0" step="1" value="${value}"
        placeholder="unlimited">
      <span class="hint">Empty = unlimited (the default), 0 = hidden.</span></label>
    <button class="btn primary" id="save-thinking-settings">Save thinking settings</button>
  </div>`;
}

async function saveThinkingSettings(card) {
  const raw = card.querySelector('#thinking-max-chars').value.trim();
  let value = null;
  if (raw !== '') {
    value = Number(raw);
    if (!Number.isInteger(value) || value < 0 || value > 10000000) {
      toast('Thinking display: leave empty, 0, or a whole number of characters', 'err');
      return;
    }
  }
  try {
    await api.patch('/api/system/thinking-settings', { max_chars: value });
    toast('Thinking settings saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the thinking settings', 'err');
  }
}

function copilotCard(copilot, providers) {
  const efforts = [['', 'Effort: provider default'], ['low', 'Effort: low'],
    ['medium', 'Effort: medium'], ['high', 'Effort: high'],
    ['xhigh', 'Effort: xhigh'], ['max', 'Effort: max']];
  const feat = (key, label) => `<label class="row" style="gap:6px">
    <input type="checkbox" data-copilot-feature="${key}" ${copilot[key] !== false ? 'checked' : ''}> ${label}</label>`;
  const featGroup = (title) => `<div class="tiny faint" style="margin:12px 0 4px"><b>${title}</b></div>`;
  return `<div class="card" id="copilot-card" data-settings-card="copilot">
    <b>Copilot (model-side help)</b>
    <p class="tiny faint" style="margin:4px 0 12px">A bare model — not an agent — that helps
      while you work: rewriting and expanding instructions, translations, explaining turns,
      summaries, next-step ideas, flow-node prompts and flow drafts. Pick a provider and a
      model; with neither picked, no copilot buttons appear anywhere. The toggles only gate
      the automatic bits — everything is also available on demand.</p>
    <label class="field"><span class="lbl">Provider</span>
      <select id="copilot-provider">
        <option value="">— none (copilot off) —</option>
        ${(providers || []).map((p) => `<option value="${esc(p.id)}" ${copilot.provider_id === p.id ? 'selected' : ''}>${esc(p.name)} (${esc(p.kind)})</option>`).join('')}
      </select></label>
    <label class="field"><span class="lbl">Model</span>
      <span class="row" style="gap:6px">
        <select id="copilot-model" style="flex:1">
          ${copilot.model
            ? `<option value="${esc(copilot.model)}" selected>${esc(copilot.model)}</option>`
            : '<option value="">— fetch models first —</option>'}
        </select>
        <button type="button" class="btn small ghost" id="copilot-fetch-models">Fetch models</button>
      </span>
      <span class="hint">Pick from the provider's models (Fetch models), like a provider's default model.</span>
      </label>
    <label class="field"><span class="lbl">Reasoning effort</span>
      <select id="copilot-effort">
        ${efforts.map(([v, label]) => `<option value="${v}" ${copilot.effort === v ? 'selected' : ''}>${label}</option>`).join('')}
      </select></label>
    <label class="field"><span class="lbl">Extra system prompt (optional)</span>
      <textarea id="copilot-system" rows="2" placeholder="e.g. Answer in Polish, keep it terse">${esc(copilot.system_prompt || '')}</textarea></label>
    <p class="tiny faint" style="margin:14px 0 0">Every feature has its own switch — turning one
      off hides only that button/automation, the rest keep working.</p>
    ${featGroup('Composer')}
    ${feat('rewrite', 'Rewrite my instruction')}
    ${feat('expand', 'Expand into a task brief')}
    ${feat('translate', 'Translate PL ↔ EN')}
    ${featGroup('While chatting')}
    ${feat('explain', 'Explain a turn')}
    ${feat('tasks', 'Extract next steps from a reply')}
    ${feat('summarize', 'Summarize the session')}
    ${featGroup('Automations')}
    ${feat('suggest_next', 'Suggest next steps after a reply')}
    ${feat('explain_errors', 'Explain failed turns and propose a fixed prompt')}
    ${feat('auto_titles', 'Auto-title new sessions after the first reply')}
    ${featGroup('Flows')}
    ${feat('draft_flow', 'Draft a whole flow with the model')}
    ${feat('add_step', 'Add a step by description (canvas right-click)')}
    ${feat('node_prompt', 'Write a node prompt from intent')}
    ${feat('node_review', 'Review a node prompt')}
    ${feat('names', 'Generate names (flow name, node label)')}
    ${feat('description', 'Generate flow descriptions')}
    <div style="margin-top:10px">
      <button class="btn primary" id="save-copilot-settings">Save copilot settings</button>
    </div>
  </div>`;
}

async function fillCopilotModels(card, loud) {
  const pid = card.querySelector('#copilot-provider').value;
  if (!pid) {
    if (loud) toast('Pick a provider first', 'err');
    return;
  }
  try {
    const res = await api.get(`/api/model-providers/${pid}/models`);
    const models = res.models || [];
    // A real <select>, not an input+datalist: a datalist filters its
    // suggestions by the field's current value, so with the first model
    // already in the box the dropdown looked like it had only that one.
    const select = card.querySelector('#copilot-model');
    const current = select.value;
    const ids = models.map((m) => m.id).filter(Boolean);
    const all = current && !ids.includes(current) ? [current, ...ids] : ids;
    select.innerHTML = all.length
      ? all.map((id) => `<option value="${esc(id)}">${esc(id)}</option>`).join('')
      : '<option value="">— no models returned —</option>';
    if (current && all.includes(current)) select.value = current;
    else if (ids.length) select.value = ids[0];
    if (loud) toast(`Fetched ${models.length} models`, 'ok');
  } catch (err) {
    if (loud) toast(err.message || 'Could not fetch the models', 'err');
  }
}

async function saveCopilotSettings(card) {
  const providerId = card.querySelector('#copilot-provider').value || null;
  const model = card.querySelector('#copilot-model').value.trim();
  if (providerId && !model) {
    toast('Pick a model too — or clear the provider to turn the copilot off', 'err');
    return;
  }
  try {
    const payload = {
      provider_id: providerId,
      model,
      effort: card.querySelector('#copilot-effort').value,
      system_prompt: card.querySelector('#copilot-system').value.trim(),
    };
    card.querySelectorAll('[data-copilot-feature]').forEach((cb) => {
      payload[cb.dataset.copilotFeature] = cb.checked;
    });
    await api.patch('/api/copilot/settings', payload);
    copilotInvalidate();
    toast('Copilot settings saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the copilot settings', 'err');
  }
}

// Settings cards collapse by clicking their title row. The per-card choice
// is remembered in localStorage; until the user touches a card, CLI
// engines, Appearance and Environment start open and the rest collapsed.
const SETTINGS_OPEN_DEFAULT = new Set(['engines', 'appearance', 'environment']);
const SETTINGS_COLLAPSED_KEY = 'orch_settings_collapsed';

function settingsCollapsedMap() {
  try { return JSON.parse(localStorage.getItem(SETTINGS_COLLAPSED_KEY) || '{}'); }
  catch { return {}; }
}

function wireSettingsCards(root) {
  root.querySelectorAll('[data-settings-card]').forEach((card) => {
    const key = card.dataset.settingsCard;
    const title = card.querySelector(':scope > b');
    if (!title) return;
    const head = document.createElement('div');
    head.className = 'card-head-row';
    head.dataset.cardToggle = key;
    head.title = 'Collapse / expand';
    head.setAttribute('role', 'button');
    head.tabIndex = 0;
    const chev = document.createElement('span');
    chev.className = 'card-chev';
    chev.innerHTML = icon('chevronDown', 14);
    head.append(title, chev);
    const body = document.createElement('div');
    body.className = 'card-body';
    while (card.firstChild) body.appendChild(card.firstChild);
    card.append(head, body);
    const apply = () => {
      const map = settingsCollapsedMap();
      const collapsed = key in map ? !!map[key] : !SETTINGS_OPEN_DEFAULT.has(key);
      card.classList.toggle('is-collapsed', collapsed);
      body.hidden = collapsed;
    };
    apply();
    const toggle = () => {
      const map = settingsCollapsedMap();
      map[key] = !card.classList.contains('is-collapsed');
      try { localStorage.setItem(SETTINGS_COLLAPSED_KEY, JSON.stringify(map)); }
      catch { /* private mode: the choice just does not stick */ }
      apply();
    };
    head.onclick = toggle;
    head.onkeydown = (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); toggle(); }
    };
  });
}

const APPEARANCE = [
  ['auto', icon('monitor', 16), 'Auto', 'Follow the system'],
  ['light', icon('sun', 16), 'Light', 'Bright surfaces'],
  ['dark', icon('moon', 16), 'Dark', 'Easy on the eyes'],
];

export async function settingsView(_args, ctx) {
  ctx.setChrome('Settings', '<button class="btn" id="refresh">Refresh</button>',
    infoButton(`App-wide settings: this browser's API token, appearance, runtime limits (how much may work at once), detected engines, and the recent audit log. The token is <span class="mono">APP_TOKEN</span> from .env — or generated on startup when the app is exposed beyond localhost. Per-project settings live on the project's own page.`));
  const refreshBtn = document.getElementById('refresh');
  if (refreshBtn) refreshBtn.onclick = () => settingsView([], ctx);

  let fetched;
  try {
    fetched = await Promise.all([
      api.get('/api/system'), api.get('/api/system/engines'),
      api.get('/api/system/audit?limit=40'),
      api.get('/api/copilot/settings').catch(() => null),
      api.get('/api/model-providers').catch(() => []),
    ]);
  } catch (err) {
    // The server demands APP_TOKEN and this browser has none (or a stale one).
    // Show ONLY the token form — everything else needs the authorized calls
    // that just failed. Without this the view used to die with
    // "set the token in Settings" while Settings itself could not render.
    if (err && err.status === 401) { tokenGate(ctx); return; }
    throw err;
  }
  const [info, engines, audit, copilotInfo, providers] = fetched;
  const mode = themeMode();

  ctx.view.innerHTML = `
    <div class="settings-grid">
      <div class="settings-col">
        <div class="card" data-settings-card="engines">
          <b>CLI engines</b>
          <p class="tiny faint" style="margin:4px 0 12px">We probe PATH and the login files. The CLI version is recorded on every turn.</p>
          ${engines.engines.map((engine) => `
            <div style="border-top:1px solid var(--border-soft);padding:10px 0">
              <div class="row">
                <b>${esc(engine.label)}</b>
                ${engine.installed
                  ? '<span class="badge ok dot">installed</span>'
                  : '<span class="badge err dot">missing</span>'}
                <span class="tiny faint mono right">${esc(engine.version || '')}</span>
              </div>
              ${engine.binary ? `<div class="tiny mono faint" style="margin-top:3px">${esc(engine.binary)}</div>` : ''}
              ${engine.notes.map((note) => `<div class="tiny faint" style="margin-top:5px">• ${esc(note)}</div>`).join('')}
              ${engine.auth_hint ? `<div class="notice warn tiny" style="margin-top:6px">${esc(engine.auth_hint)}</div>` : ''}
              <div class="row wrap card-tags" style="margin-top:7px">
                ${Object.entries(engine.caps || {}).filter(([, value]) => value)
                  .map(([cap]) => `<span class="chip">${esc(cap)}</span>`).join('')}
              </div>
            </div>`).join('')}
        </div>

        <div class="card" data-settings-card="appearance">
          <b>Appearance</b>
          <p class="tiny faint" style="margin:4px 0 10px">
            The choice is stored in this browser. "Auto" follows the system setting and
            switches together with it.
          </p>
          <div class="appearance">
            ${APPEARANCE.map(([key, ico, label, hint]) => `
              <div class="opt ${key === mode ? 'sel' : ''}" data-theme-mode="${key}" role="button" tabindex="0">
                <span class="ico">${ico}</span>
                <span><b>${label}</b><small>${hint}</small></span>
              </div>`).join('')}
          </div>
        </div>

        <div class="card" data-settings-card="environment">
          <b>Environment</b>
          <dl class="kv" style="margin-top:10px">
            <dt>Database</dt><dd class="mono">${esc(info.database)}</dd>
            <dt>Database type</dt><dd>${info.is_sqlite ? 'SQLite (WAL)' : 'PostgreSQL'}</dd>
            <dt>Data directory</dt><dd class="mono">${esc(info.data_dir)}</dd>
            <dt>"No questions" preset</dt><dd>${info.allow_yolo ? '<span class="badge err">allowed</span>' : '<span class="badge ok">blocked</span>'}</dd>
            <dt>Version</dt><dd>${esc(info.version)}</dd>
          </dl>
          <hr>
          <b>App access</b>
          <p class="tiny faint" style="margin:4px 0 8px">
            You set the token in <span class="mono">.env</span> as <span class="mono">APP_TOKEN</span>.
            Here you enter it on the browser side (localStorage).
          </p>
          <div class="row">
            <input type="password" id="token" placeholder="app token" value="${esc(token())}">
            <button class="btn" id="save-token">Save</button>
            <button class="btn ghost" id="clear-token">Clear</button>
          </div>
          ${info.auth_required ? '<div class="notice warn tiny" style="margin-top:8px">The server requires a token (APP_TOKEN is set).</div>' : ''}
        </div>

        <div class="card" data-settings-card="eventlog">
          <b>Event log</b>
          <div style="max-height:360px;overflow:auto;margin-top:10px">
            ${audit.length ? `<table class="table"><tbody>
              ${audit.map((row) => `<tr>
                <td class="tiny faint" style="width:80px;white-space:nowrap">${fmtTime(row.ts)}</td>
                <td class="tiny">${esc(row.action)}</td>
                <td class="tiny mono faint right">${esc((row.entity_id || '').slice(0, 8))}</td>
              </tr>`).join('')}
            </tbody></table>` : '<div class="tiny faint">no entries</div>'}
          </div>
        </div>
      </div>

      <div class="settings-col">
        ${copilotCard(copilotInfo || {}, providers)}
        ${limitsCard(info.limits)}
        ${providerCard(info.provider_timeout_s ?? 30)}
        ${thinkingCard(info.thinking_max_chars)}

        </div>
      </div>
    </div>`;

  document.getElementById('refresh').onclick = () => settingsView([], ctx);
  wireSettingsCards(ctx.view);
  document.getElementById('save-limits').onclick = () =>
    saveLimits(document.getElementById('limits-card'));
  document.getElementById('save-provider-settings').onclick = () =>
    saveProviderSettings(document.getElementById('provider-card'));
  document.getElementById('save-thinking-settings').onclick = () =>
    saveThinkingSettings(document.getElementById('thinking-card'));
  document.getElementById('save-copilot-settings').onclick = () =>
    saveCopilotSettings(document.getElementById('copilot-card'));
  document.getElementById('copilot-fetch-models').onclick = () =>
    fillCopilotModels(document.getElementById('copilot-card'), true);
  document.getElementById('copilot-provider').onchange = () =>
    fillCopilotModels(document.getElementById('copilot-card'), false);
  ctx.view.querySelectorAll('[data-theme-mode]').forEach((opt) => {
    const pick = () => {
      setThemeMode(opt.dataset.themeMode);
      ctx.view.querySelectorAll('[data-theme-mode]').forEach((other) => {
        other.classList.toggle('sel', other === opt);
      });
    };
    opt.onclick = pick;
    opt.onkeydown = (event) => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); pick(); }
    };
  });
  document.getElementById('save-token').onclick = () => {
    setToken(document.getElementById('token').value.trim());
    toast('Token saved', 'ok');
    settingsView([], ctx);        // reload — the data calls should pass now
  };
  document.getElementById('clear-token').onclick = () => {
    setToken('');
    toast('Token removed');
    settingsView([], ctx);
  };
  // Projects are managed in their own view (#/projects, first in the sidebar) —
  // this page stays app-wide only.
}

// Shown when the API answers 401: renders ONLY the token form (no /api calls),
// so there is always somewhere to paste the APP_TOKEN — even on the very first
// visit. The value lives in .env as APP_TOKEN=… (init.sh or the startup
// enforcement writes it there when APP_HOST points outside loopback).
function tokenGate(ctx) {
  ctx.setChrome('Settings', '',
    infoButton(`App-wide settings: this browser's API token, appearance, runtime limits (how much may work at once), detected engines, and the recent audit log. The token is <span class="mono">APP_TOKEN</span> from .env — or generated on startup when the app is exposed beyond localhost. Per-project settings live on the project's own page.`));
  ctx.view.innerHTML = `
    <div class="card" style="max-width:560px">
      <b>API token required</b>
      <p class="tiny faint" style="margin:8px 0">
        The server was started with <span class="mono">APP_TOKEN</span> set, so every API
        call needs it. The value is in <span class="mono">.env</span> in the project root
        (the startup log also prints it when it had to generate one).
        Paste it below — it is stored only in this browser (localStorage).
      </p>
      <div class="row">
        <input type="password" id="token" placeholder="APP_TOKEN value" value="${esc(token())}">
        <button class="btn primary" id="save-token">Save</button>
        <button class="btn ghost" id="clear-token">Clear</button>
      </div>
      <p class="tiny faint" style="margin-top:10px">
        Running only on localhost? Set <span class="mono">APP_HOST=127.0.0.1</span> and clear
        <span class="mono">APP_TOKEN</span> in <span class="mono">.env</span>, then restart —
        no token is needed on loopback.
      </p>
    </div>`;
  document.getElementById('save-token').onclick = () => {
    setToken(document.getElementById('token').value.trim());
    toast('Token saved', 'ok');
    settingsView([], ctx);        // retry with the new token
  };
  document.getElementById('clear-token').onclick = () => {
    setToken('');
    settingsView([], ctx);
  };
  document.getElementById('token').focus();
}
