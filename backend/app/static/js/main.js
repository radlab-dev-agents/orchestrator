import { api, closeAllSockets } from './api.js';
import { esc, toast } from './ui.js';
import { initTheme, toggleTheme } from './theme.js';
import { agentsView } from './views/agents.js';
import { chatView } from './views/chat.js';
import { flowsView } from './views/flows.js';
import { runsView } from './views/runs.js';
import { groupsView } from './views/groups.js';
import { settingsView } from './views/settings.js';
import { envsView } from './views/envs.js';
import { machinesView } from './views/machines.js';
import { commandsView } from './views/commands.js';
import { backupView } from './views/backup.js';
import { plannedView } from './views/planned.js';

const viewEl = document.getElementById('view');

// Every route gets its OWN context. Late async responses from the previous
// view (e.g. a fetched run state) land in a detached element and never
// overwrite the top bar or the content of the new view.
let epoch = 0;

function createViewContext() {
  const myEpoch = ++epoch;
  const element = document.createElement('div');
  viewEl.replaceChildren(element);
  return {
    view: element,
    get stale() { return myEpoch !== epoch; },
    setChrome(title, actionsHtml = '') {
      if (this.stale) return;
      document.getElementById('view-title').textContent = title;
      document.getElementById('topbar-actions').innerHTML = actionsHtml;
    },
    flush(fullscreen) {
      if (this.stale) return;
      viewEl.className = fullscreen ? 'content flush' : 'content';
    },
    navigate(hash) { location.hash = hash; },
  };
}

export const ctx = { navigate: (hash) => { location.hash = hash; } };

const routes = {
  agents: agentsView,
  chat: chatView,
  flows: flowsView,
  runs: runsView,
  groups: groupsView,
  machines: machinesView,
  commands: commandsView,
  envs: envsView,
  backup: backupView,
  planned: plannedView,
  settings: settingsView,
};

async function route() {
  const raw = (location.hash || '#/agents').replace(/^#\/?/, '');
  const [name, ...args] = raw.split('/').filter(Boolean);
  const view = routes[name] || agentsView;
  document.querySelectorAll('#nav a').forEach((a) => {
    a.classList.toggle('active', a.dataset.route === name || (!name && a.dataset.route === 'agents'));
  });
  closeAllSockets();
  const viewCtx = createViewContext();
  viewEl.className = 'content';
  viewCtx.view.innerHTML = '<div class="empty">loading…</div>';
  try {
    await view(args, viewCtx);
  } catch (err) {
    console.error(err);
    // 401 = the server wants APP_TOKEN. Settings has the form for it (it
    // renders even without authorization) — send the user there instead of a
    // dead-end error on every view.
    if (err && err.status === 401 && name !== 'settings') {
      location.hash = '#/settings';
      return;
    }
    viewCtx.view.innerHTML =
      `<div class="notice err">Failed to load the view: ${esc(err.message)}</div>`;
  }
}

async function bootFooter() {
  try {
    const info = await api.get('/api/system');
    const engines = await api.get('/api/system/engines');
    const ready = (engines.engines || []).filter((e) => e.installed).map((e) => e.name);
    const dbLabel = info.is_sqlite ? 'sqlite' : 'postgres';
    document.getElementById('sysfoot').innerHTML =
      `<div class="sys-status"><span class="live-dot ${ready.length ? 'ok' : ''}"></span>` +
      `<span>${esc(ready.join(', ') || 'no engines')}</span>` +
      `<span class="sys-slots mono">${info.max_concurrent_turns} slots</span></div>` +
      `<div class="sys-db mono" title="${esc(info.database)}">${dbLabel} · ${esc(info.version || 'dev')}</div>`;
    if (info.auth_required && !localStorage.getItem('orch_token')) {
      toast('The app requires an API token — set it in Settings.', 'err');
    }
  } catch (err) {
    document.getElementById('sysfoot').textContent = err.message;
  }
}

initTheme();
document.getElementById('theme-toggle').addEventListener('click', () => toggleTheme());

window.addEventListener('hashchange', route);
route();
bootFooter();
setInterval(bootFooter, 60000);
