import { api, setToken, token } from '../api.js';
import { esc, icon, toast, fmtTime, infoButton, formRow } from '../ui.js';
import { themeMode, setThemeMode } from '../theme.js';
import { copilotInvalidate } from '../copilot.js';
import { launchOnboarding } from './onboarding.js';
import { inSight } from '../marks.js';
import { budgetCard, wireBudgetCard } from './settings-budgets.js';
import { notifyCard, wireNotifyCard } from './settings-notify.js';
import {
  localInstallButtonHtml, localInstallMethodsHtml, wireLocalInstall,
} from '../local-install.js';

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

function limitSummary(limits) {
  const perFlow = limits.max_agents_per_flow || '∞';
  const flows = limits.max_flows || '∞';
  return `<span class="badge">${esc(limits.max_agents)} / ${esc(perFlow)} / ${esc(flows)}</span>`;
}

function providerSummary(timeoutS) {
  return `<span class="badge">${esc(timeoutS)}s timeout</span>`;
}

function thinkingSummary(maxChars) {
  if (maxChars === null || maxChars === undefined || maxChars === '') {
    return '<span class="badge">unlimited</span>';
  }
  return Number(maxChars) === 0
    ? '<span class="badge">hidden</span>'
    : `<span class="badge">${Number(maxChars).toLocaleString()} chars</span>`;
}

function copilotSummary(copilot) {
  if (!copilot || !copilot.provider_id || !copilot.model) {
    return '<span class="badge">off</span>';
  }
  return `<span class="badge run">${esc(copilot.model)}</span>`;
}

function appearanceSummary(mode) {
  const labels = { auto: 'Auto', light: 'Light', dark: 'Dark' };
  return `<span class="badge">${esc(labels[mode] || 'Auto')}</span>`;
}

function setCardSummary(key, html) {
  const slot = document.querySelector(`[data-card-summary="${key}"]`);
  if (slot) slot.innerHTML = html;
}

function limitsCard(limits) {
  return `<div class="card settings-card" id="limits-card" data-settings-card="limits"
      data-icon="runs" data-subtitle="Concurrency limits for chats and flows">
    <b>Parallel work</b>
    <span class="settings-summary-src" hidden>${limitSummary(limits)}</span>
    <p class="tiny faint settings-card-intro">Work over a limit waits in the queue —
      it does not fail. A change applies at once; nothing already running is stopped.</p>
    <div class="settings-num-list">
      ${LIMITS.map(([key, lowest, label, hint]) => `
        <label class="settings-num-row">
          <span class="settings-num-meta">
            <span class="lbl">${label}</span>
            <span class="hint">${hint}</span>
          </span>
          <input type="number" data-limit="${key}" min="${lowest}" max="100" step="1"
            value="${limits[key]}">
        </label>`).join('')}
    </div>
    <div class="settings-card-foot">
      <button class="btn primary" id="save-limits">Save limits</button>
    </div>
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
    setCardSummary('limits', limitSummary(values));
    toast('Limits saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the limits', 'err');
  }
}

function providerCard(timeoutS) {
  return `<div class="card settings-card" id="provider-card" data-settings-card="providers"
      data-icon="brain" data-subtitle="Default request timeout for LLM endpoints">
    <b>Model providers</b>
    <span class="settings-summary-src" hidden>${providerSummary(timeoutS)}</span>
    <p class="tiny faint settings-card-intro">How long a provider chat waits for an answer
      (or for the next streamed chunk) before giving up — slow local reasoning models need
      room. A provider can override this in its own form.</p>
    <div class="settings-num-list">
      <label class="settings-num-row">
        <span class="settings-num-meta">
          <span class="lbl">Provider request timeout (seconds)</span>
          <span class="hint">Applies to model fetching and chat replies alike; the default is 30.</span>
        </span>
        <input type="number" id="provider-timeout" min="1" max="600" step="1" value="${timeoutS}">
      </label>
    </div>
    <div class="settings-card-foot">
      <button class="btn primary" id="save-provider-settings">Save provider settings</button>
    </div>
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
    setCardSummary('providers', providerSummary(number));
    toast('Provider settings saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the provider settings', 'err');
  }
}

function thinkingCard(maxChars) {
  const value = (maxChars === null || maxChars === undefined) ? '' : maxChars;
  return `<div class="card settings-card" id="thinking-card" data-settings-card="thinking"
      data-icon="eye" data-subtitle="How much reasoning is rendered in chats">
    <b>Thinking display</b>
    <span class="settings-summary-src" hidden>${thinkingSummary(maxChars)}</span>
    <p class="tiny faint settings-card-intro">How much of an agent's or model's
      reasoning the chats show. Leave empty for unlimited; <b>0</b> hides thinking
      completely; a number keeps only the most recent characters. The full reasoning
      is always stored — this only changes what is rendered.</p>
    <div class="settings-num-list">
      <label class="settings-num-row">
        <span class="settings-num-meta">
          <span class="lbl">Max thinking characters</span>
          <span class="hint">Empty = unlimited (the default), 0 = hidden.</span>
        </span>
        <input type="number" id="thinking-max-chars" min="0" step="1" value="${value}"
          placeholder="unlimited">
      </label>
    </div>
    <div class="settings-card-foot">
      <button class="btn primary" id="save-thinking-settings">Save thinking settings</button>
    </div>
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
    setCardSummary('thinking', thinkingSummary(value));
    toast('Thinking settings saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the thinking settings', 'err');
  }
}

function copilotCard(copilot, providers) {
  const efforts = [['', 'Provider default'], ['low', 'Low'],
    ['medium', 'Medium'], ['high', 'High'],
    ['xhigh', 'X-High'], ['max', 'Max']];
  const feat = (key, label) => `<label class="settings-feat-row">
    <input type="checkbox" data-copilot-feature="${key}" ${copilot[key] !== false ? 'checked' : ''}>
    <span>${label}</span></label>`;
  const featGroup = (title, items) => `<div class="settings-feat-group">
    <div class="settings-feat-title">${title}</div>
    ${items.map(([k, l]) => feat(k, l)).join('')}
  </div>`;
  return `<div class="card settings-card" id="copilot-card" data-settings-card="copilot"
      data-icon="sparkles" data-subtitle="Optional helper model for chats and flows">
    <b>Helper model</b>
    <span class="settings-summary-src" hidden>${copilotSummary(copilot)}</span>
    <p class="tiny faint settings-card-intro">A bare model — not an agent — that helps
      while you work: rewriting and expanding instructions, translations, explaining turns,
      summaries, next-step ideas, flow-node prompts and flow drafts. Pick a provider and a
      model; with neither picked, no helper buttons appear anywhere. The toggles only gate
      the automatic bits — everything is also available on demand.</p>
    <div class="two">
      ${formRow({ label: 'Provider', control: `<select id="copilot-provider">
          <option value="">— none (helper off) —</option>
          ${inSight(providers, copilot.provider_id).map((p) => `<option value="${esc(p.id)}" ${copilot.provider_id === p.id ? 'selected' : ''}>${esc(p.name)} (${esc(p.kind)})</option>`).join('')}
        </select>` })}
      ${formRow({ label: 'Reasoning effort', control: `<select id="copilot-effort">
          ${efforts.map(([v, label]) => `<option value="${v}" ${copilot.effort === v ? 'selected' : ''}>${label}</option>`).join('')}
        </select>` })}
    </div>
    ${formRow({ label: 'Model', control: `<span class="row settings-model-row">
        <select id="copilot-model" class="flex1 minw-0">
          ${copilot.model
            ? `<option value="${esc(copilot.model)}" selected>${esc(copilot.model)}</option>`
            : '<option value="">— fetch models first —</option>'}
        </select>
        <button type="button" class="btn" id="copilot-fetch-models">Fetch models</button>
      </span>`,
      hint: 'Pick from the provider\'s models (Fetch models), like a provider\'s default model.' })}
    ${formRow({ labelHtml: 'Extra system prompt <span class="tiny faint">(optional)</span>',
      control: `<textarea id="copilot-system" class="settings-prose" rows="2" placeholder="e.g. Answer in Polish, keep it terse">${esc(copilot.system_prompt || '')}</textarea>` })}
    <div class="settings-feat-head">
      <span class="lbl">Features</span>
      <span class="tiny faint">Turning a switch off hides only that button or automation.</span>
    </div>
    <div class="settings-feat-grid">
      ${featGroup('Composer', [
        ['rewrite', 'Rewrite my instruction'],
        ['expand', 'Expand into a task brief'],
        ['translate', 'Translate PL ↔ EN'],
      ])}
      ${featGroup('While chatting', [
        ['explain', 'Explain a turn'],
        ['tasks', 'Extract next steps from a reply'],
        ['summarize', 'Summarize a chat'],
      ])}
      ${featGroup('Automations', [
        ['suggest_next', 'Suggest next steps after a reply'],
        ['explain_errors', 'Explain failed turns and propose a fix'],
        ['auto_titles', 'Name chats after the first answer'],
      ])}
      ${featGroup('Flows', [
        ['draft_flow', 'Draft a whole flow with the model'],
        ['add_step', 'Add a step by description'],
        ['node_prompt', 'Write a node prompt from intent'],
        ['node_review', 'Review a node prompt'],
        ['names', 'Generate names (flow, node label)'],
        ['description', 'Generate flow descriptions'],
      ])}
      ${featGroup('Merges', [
        ['merge_resolver', 'Merge conflict resolver window'],
        ['merge_helper', 'Helper proposals inside the resolver'],
      ])}
    </div>
    <div class="settings-card-foot">
      <button class="btn primary" id="save-copilot-settings">Save helper settings</button>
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
    toast('Pick a model too — or clear the provider to turn the helper off', 'err');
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
    setCardSummary('copilot', copilotSummary(payload));
    toast('Helper settings saved', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    toast(err.message || 'Could not save the helper settings', 'err');
  }
}

// --- onboarding -------------------------------------------------------------
// The first-run tour. `completed` true = it will not launch on startup;
// the toggle re-arms it (completed=false), the button runs it right now.
function onboardingSummary(completed) {
  return completed
    ? '<span class="badge">finished</span>'
    : '<span class="badge warn">will launch on next start</span>';
}

function onboardingCard(completed) {
  return `<div class="card settings-card" id="onboarding-card" data-settings-card="onboarding"
      data-icon="sparkles" data-subtitle="The first-run tour of the whole app">
    <b>Onboarding tour</b>
    <span class="settings-summary-src" hidden>${onboardingSummary(completed)}</span>
    <p class="tiny faint settings-card-intro">An interactive walkthrough of every area —
      projects, agents, chats and flows. It launches
      automatically on the first app start, and can be replayed whenever you like.</p>
    <label class="settings-feat-row">
      <input type="checkbox" id="onboarding-toggle" ${!completed ? 'checked' : ''}>
      <span>Launch the tour automatically on app startup</span>
    </label>
    <p class="tiny faint mt-6 mb-0" id="onboarding-hint">
      ${completed
        ? 'The tour is finished. Turn the switch on to see it again on the next start — or run it now.'
        : 'The tour will open the next time the app starts.'}
    </p>
    <div class="settings-card-foot">
      <button class="btn" id="onboarding-replay">Run the tour now</button>
    </div>
  </div>`;
}

async function saveOnboardingToggle(card, enabled) {
  try {
    await api.patch('/api/system/onboarding', { completed: !enabled });
    setCardSummary('onboarding', onboardingSummary(!enabled));
    const hint = card.querySelector('#onboarding-hint');
    hint.textContent = enabled
      ? 'The tour will open the next time the app starts.'
      : 'The tour is switched off. Turn the switch on to see it again on the next start — or run it now.';
    toast(enabled ? 'Onboarding re-armed for the next start' : 'Onboarding tour switched off', 'ok');
    window.dispatchEvent(new Event('orch:system-changed'));
  } catch (err) {
    card.querySelector('#onboarding-toggle').checked = !enabled;   // revert
    toast(err.message || 'Could not save the onboarding setting', 'err');
  }
}

// Settings cards collapse by clicking their title row. The per-card choice
// is remembered in localStorage; until the user touches a card, only CLI
// engines starts open and every other card starts collapsed.
const SETTINGS_OPEN_DEFAULT = new Set(['appearance']);
const SETTINGS_COLLAPSED_KEY = 'orch_settings_collapsed';

function settingsCollapsedMap() {
  try { return JSON.parse(localStorage.getItem(SETTINGS_COLLAPSED_KEY) || '{}'); }
  catch { return {}; }
}

function syncToggleAllBtn(root) {
  const btn = document.getElementById('settings-toggle-all');
  if (!btn) return;
  const anyCollapsed = [...root.querySelectorAll('[data-settings-card]')]
    .some((card) => card.classList.contains('is-collapsed'));
  btn.textContent = anyCollapsed ? 'Expand all' : 'Collapse all';
}

function wireSettingsCards(root) {
  root.querySelectorAll('[data-settings-card]').forEach((card) => {
    const key = card.dataset.settingsCard;
    const title = card.querySelector(':scope > b');
    if (!title) return;
    const icoName = card.dataset.icon || 'settings';
    const subtitle = card.dataset.subtitle || '';
    const summarySrc = card.querySelector(':scope > .settings-summary-src');
    const summaryHtml = summarySrc ? summarySrc.innerHTML : '';
    if (summarySrc) summarySrc.remove();

    const head = document.createElement('div');
    head.className = 'card-head-row settings-card-head';
    head.dataset.cardToggle = key;
    head.title = 'Collapse / expand';
    head.setAttribute('role', 'button');
    head.tabIndex = 0;

    const ico = document.createElement('span');
    ico.className = 'stat-section-icon';
    ico.innerHTML = icon(icoName, 15);

    const text = document.createElement('span');
    text.className = 'settings-card-title';
    text.appendChild(title);
    if (subtitle) {
      const sub = document.createElement('small');
      sub.className = 'tiny faint';
      sub.textContent = subtitle;
      text.appendChild(sub);
    }

    const summary = document.createElement('span');
    summary.className = 'settings-card-summary';
    summary.dataset.cardSummary = key;
    summary.innerHTML = summaryHtml;

    const chev = document.createElement('span');
    chev.className = 'card-chev';
    chev.innerHTML = icon('chevronDown', 14);

    head.append(ico, text, summary, chev);
    const body = document.createElement('div');
    body.className = 'card-body settings-card-body';
    while (card.firstChild) body.appendChild(card.firstChild);
    card.append(head, body);

    const apply = () => {
      const map = settingsCollapsedMap();
      const collapsed = key in map ? !!map[key] : !SETTINGS_OPEN_DEFAULT.has(key);
      card.classList.toggle('is-collapsed', collapsed);
      head.setAttribute('aria-expanded', String(!collapsed));
      body.hidden = collapsed;
    };
    apply();
    const toggle = () => {
      const map = settingsCollapsedMap();
      map[key] = !card.classList.contains('is-collapsed');
      try { localStorage.setItem(SETTINGS_COLLAPSED_KEY, JSON.stringify(map)); }
      catch { /* private mode: the choice just does not stick */ }
      apply();
      syncToggleAllBtn(root);
    };
    head.onclick = toggle;
    head.onkeydown = (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); toggle(); }
    };
  });
  syncToggleAllBtn(root);
}

const APPEARANCE = [
  ['auto', icon('monitor', 16), 'Auto', 'Follow the system'],
  ['light', icon('sun', 16), 'Light', 'Bright surfaces'],
  ['dark', icon('moon', 16), 'Dark', 'Easy on the eyes'],
];

export async function settingsView(_args, ctx) {
  ctx.setChrome('Settings',
    '<button class="btn ghost" id="settings-toggle-all">Expand all</button>'
    + '<button class="btn" id="refresh">Refresh</button>',
    infoButton('Settings of the whole app. The other tabs hold your projects, machines, keys, models and tags.'));
  const refreshBtn = document.getElementById('refresh');
  if (refreshBtn) refreshBtn.onclick = () => settingsView([], ctx);

  let fetched;
  try {
    fetched = await Promise.all([
      api.get('/api/system'), api.get('/api/system/engines'),
      api.get('/api/system/audit?limit=40'),
      api.get('/api/copilot/settings').catch(() => null),
      api.get('/api/model-providers').catch(() => []),
      api.get('/api/system/onboarding').catch(() => null),
      api.get('/api/system/notifications').catch(() => null),
      api.get('/api/system/budgets').catch(() => null),
    ]);
  } catch (err) {
    // The server demands APP_TOKEN and this browser has none (or a stale one).
    // Show ONLY the token form — everything else needs the authorized calls
    // that just failed. Without this the view used to die with
    // "set the token in Settings" while Settings itself could not render.
    if (err && err.status === 401) { tokenGate(ctx); return; }
    throw err;
  }
  const [info, engines, audit, copilotInfo, providers, onboardingInfo, notifyInfo, budgetInfo] = fetched;
  const mode = themeMode();
  const engineList = engines.engines || [];
  const installedCount = engineList.filter((e) => e.installed).length;
  // Local install (docs/local-engine-install-contract.md §3): all four
  // fields are always present on a contract backend; absent on older ones,
  // in which case no install controls are offered at all.
  const localInstallState = {
    allowLocalInstall: engines.allow_local_install === true,
    installInProgress: engines.install_in_progress || null,
    installMethods: engines.install_methods || {},
  };
  const dbSummary = `${info.is_sqlite ? 'SQLite' : 'PostgreSQL'} · v${esc(info.version)}`;

  ctx.view.innerHTML = `
    <div class="settings-page">
      <div class="settings-grid">
        <div class="settings-col">
          <div class="settings-group-title">This computer</div>
          <div class="card settings-card" data-settings-card="engines"
              data-icon="prompt" data-subtitle="The programs your agents run on">
            <b>Engines</b>
            <span class="settings-summary-src" hidden><span class="badge dot ${installedCount ? 'ok' : 'warn'}">${installedCount} / ${engineList.length} installed</span></span>
            <p class="tiny faint settings-card-intro">Found on this computer. An agent needs its engine installed and logged in.</p>
            ${localInstallState.installMethods && Object.keys(localInstallState.installMethods).length
              ? (localInstallState.allowLocalInstall
                  ? ''
                  : `<div class="notice warn tiny settings-engine-hint">Local installs are disabled — set <span class="mono">ALLOW_LOCAL_INSTALL=1</span> in <span class="mono">.env</span> and restart the backend.</div>`)
              : ''}
            <div class="settings-engine-list">
              ${engineList.map((engine) => `
                <div class="settings-engine">
                  <div class="row">
                    <b>${esc(engine.label)}</b>
                    ${engine.installed
                      ? '<span class="badge ok dot">installed</span>'
                      : '<span class="badge err dot">missing</span>'}
                    <span class="tiny faint mono right">${esc(engine.version || '')}</span>
                  </div>
                  ${engine.binary ? `<div class="tiny mono faint settings-engine-bin">${esc(engine.binary)}</div>` : ''}
                  ${engine.notes.map((note) => `<div class="tiny faint settings-engine-note">• ${esc(note)}</div>`).join('')}
                  ${engine.auth_hint ? `<div class="notice warn tiny settings-engine-hint">${esc(engine.auth_hint)}</div>` : ''}
                  ${Object.entries(engine.caps || {}).some(([, value]) => value)
                    ? `<div class="row wrap card-tags settings-engine-caps">
                        ${Object.entries(engine.caps || {}).filter(([, value]) => value)
                          .map(([cap]) => `<span class="chip">${esc(cap)}</span>`).join('')}
                      </div>` : ''}
                  ${localInstallButtonHtml(engine, localInstallState)
                    ? `<div class="row mt-8">${localInstallButtonHtml(engine, localInstallState)}</div>` : ''}
                  <div data-local-install-status="${esc(engine.name)}"></div>
                </div>`).join('')}
            </div>
            ${localInstallMethodsHtml(localInstallState.installMethods)}
            <div id="local-install-status"></div>
          </div>

          <div class="card settings-card" data-settings-card="appearance"
              data-icon="sun" data-subtitle="Theme preference for this browser">
            <b>Appearance</b>
            <span class="settings-summary-src" hidden>${appearanceSummary(mode)}</span>
            <p class="tiny faint settings-card-intro">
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

          ${notifyInfo ? notifyCard(notifyInfo) : ''}

          <div class="card settings-card" data-settings-card="environment"
              data-icon="machine" data-subtitle="Database, paths, version and API token">
            <b>Environment</b>
            <span class="settings-summary-src" hidden>${info.auth_required ? '<span class="badge warn">token required</span> ' : ''}<span class="badge">${dbSummary}</span></span>
            <dl class="kv settings-kv">
              <dt>Database</dt><dd class="mono">${esc(info.database)}</dd>
              <dt>Database type</dt><dd>${info.is_sqlite ? 'SQLite (WAL)' : 'PostgreSQL'}</dd>
              <dt>Data directory</dt><dd class="mono">${esc(info.data_dir)}</dd>
              <dt>"No limits" permission</dt><dd>${info.allow_yolo ? '<span class="badge err">allowed</span>' : '<span class="badge ok">blocked</span>'}</dd>
              <dt>Version</dt><dd class="mono">${esc(info.version)}</dd>
            </dl>
            <hr>
            <div class="settings-subhead">
              <b>App access</b>
              <p class="tiny faint">
                You set the token in <span class="mono">.env</span> as <span class="mono">APP_TOKEN</span>.
                Here you enter it on the browser side (localStorage).
              </p>
            </div>
            <div class="settings-token-row">
              <input type="password" id="token" placeholder="APP_TOKEN value" value="${esc(token())}">
              <button class="btn" id="save-token">Save</button>
              <button class="btn ghost" id="clear-token">Clear</button>
            </div>
            ${info.auth_required ? '<div class="notice warn tiny mt-12">The server requires a token (APP_TOKEN is set).</div>' : ''}
          </div>

          <div class="card settings-card" data-settings-card="eventlog"
              data-icon="history" data-subtitle="Recent administrative actions">
            <b>Event log</b>
            <span class="settings-summary-src" hidden><span class="badge">${audit.length} ${audit.length === 1 ? 'entry' : 'entries'}</span></span>
            ${audit.length ? `<div class="settings-audit-scroll">
              <table class="table settings-audit-table">
                <thead><tr><th class="w-96">Time</th><th>Action</th><th class="right w-92">Entity</th></tr></thead>
                <tbody>
                  ${audit.map((row) => `<tr>
                    <td class="tiny faint nowrap">${fmtTime(row.ts)}</td>
                    <td class="tiny">${esc(row.action)}</td>
                    <td class="tiny mono faint right">${esc((row.entity_id || '').slice(0, 8))}</td>
                  </tr>`).join('')}
                </tbody>
              </table>
            </div>` : '<div class="stat-empty settings-audit-empty"><b>No entries yet</b><span>Administrative actions will appear here.</span></div>'}
          </div>

          ${onboardingCard(!!onboardingInfo?.completed)}
        </div>

        <div class="settings-col">
          <div class="settings-group-title">Model &amp; execution</div>
          ${copilotCard(copilotInfo || {}, providers)}
          ${budgetInfo ? budgetCard(budgetInfo) : ''}
          ${limitsCard(info.limits)}
          ${providerCard(info.provider_timeout_s ?? 30)}
          ${thinkingCard(info.thinking_max_chars)}
        </div>
      </div>
    </div>`;

  document.getElementById('refresh').onclick = () => settingsView([], ctx);
  wireSettingsCards(ctx.view);
  wireLocalInstall(ctx.view, engines, { onRefresh: () => settingsView([], ctx) });
  wireNotifyCard(ctx.view, setCardSummary);
  wireBudgetCard(ctx.view, setCardSummary);
  const toggleAllBtn = document.getElementById('settings-toggle-all');
  if (toggleAllBtn) toggleAllBtn.onclick = () => {
    const cards = [...ctx.view.querySelectorAll('[data-settings-card]')];
    const shouldExpand = cards.some((card) => card.classList.contains('is-collapsed'));
    const map = settingsCollapsedMap();
    cards.forEach((card) => {
      const key = card.dataset.settingsCard;
      map[key] = !shouldExpand;
      card.classList.toggle('is-collapsed', !shouldExpand);
      const head = card.querySelector('.settings-card-head');
      const body = card.querySelector('.settings-card-body');
      if (head) head.setAttribute('aria-expanded', String(shouldExpand));
      if (body) body.hidden = !shouldExpand;
    });
    try { localStorage.setItem(SETTINGS_COLLAPSED_KEY, JSON.stringify(map)); }
    catch { /* private mode */ }
    syncToggleAllBtn(ctx.view);
  };
  document.getElementById('save-limits').onclick = () =>
    saveLimits(document.getElementById('limits-card'));
  document.getElementById('save-provider-settings').onclick = () =>
    saveProviderSettings(document.getElementById('provider-card'));
  document.getElementById('save-thinking-settings').onclick = () =>
    saveThinkingSettings(document.getElementById('thinking-card'));
  document.getElementById('save-copilot-settings').onclick = () =>
    saveCopilotSettings(document.getElementById('copilot-card'));
  const onboardingCardEl = document.getElementById('onboarding-card');
  if (onboardingCardEl) {
    onboardingCardEl.querySelector('#onboarding-toggle').onchange = (event) =>
      saveOnboardingToggle(onboardingCardEl, event.target.checked);
    onboardingCardEl.querySelector('#onboarding-replay').onclick = async () => {
      try {
        await api.patch('/api/system/onboarding', { completed: false });
      } catch { /* offline: the tour still opens */ }
      launchOnboarding();
    };
  }
  document.getElementById('copilot-fetch-models').onclick = () =>
    fillCopilotModels(document.getElementById('copilot-card'), true);
  document.getElementById('copilot-provider').onchange = () =>
    fillCopilotModels(document.getElementById('copilot-card'), false);
  ctx.view.querySelectorAll('[data-theme-mode]').forEach((opt) => {
    const pick = () => {
      setThemeMode(opt.dataset.themeMode);
      setCardSummary('appearance', appearanceSummary(opt.dataset.themeMode));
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
    infoButton('Settings of the whole app. The other tabs hold your projects, machines, keys, models and tags.'));
  ctx.view.innerHTML = `
    <div class="card settings-card maxw-580">
      <div class="settings-card-head settings-card-head-static">
        <span class="stat-section-icon">${icon('env', 15)}</span>
        <span class="settings-card-title">
          <b>API token required</b>
          <small class="tiny faint">Authenticate this browser to view and edit settings</small>
        </span>
      </div>
      <div class="settings-card-body">
        <p class="tiny faint settings-card-intro">
          The server was started with <span class="mono">APP_TOKEN</span> set, so every API
          call needs it. The value is in <span class="mono">.env</span> in the project root
          (the startup log also prints it when it had to generate one).
          Paste it below — it is stored only in this browser (localStorage).
        </p>
        <div class="settings-token-row">
          <input type="password" id="token" placeholder="APP_TOKEN value" value="${esc(token())}">
          <button class="btn primary" id="save-token">Save</button>
          <button class="btn ghost" id="clear-token">Clear</button>
        </div>
        <p class="tiny faint mt-12 mb-0">
          Running only on localhost? Set <span class="mono">APP_HOST=127.0.0.1</span> and clear
          <span class="mono">APP_TOKEN</span> in <span class="mono">.env</span>, then restart —
          no token is needed on loopback.
        </p>
      </div>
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
