import { api, closeAllSockets } from './api.js';
import { esc, icon, toast } from './ui.js';
import { initTheme, toggleTheme } from './theme.js';
import { getProjects, setProjects, currentProjectId, setProjectId } from './context.js';
import { agentsView } from './views/agents.js';
import { chatView } from './views/chat.js';
import { flowsView } from './views/flows.js';
import { runsView } from './views/runs.js';
import { groupsView } from './views/groups.js';
import { settingsView } from './views/settings.js';
import { statsView } from './views/stats.js';
import { envsView } from './views/envs.js';
import { machinesView } from './views/machines.js';
import { providersView } from './views/providers.js';
import { commandsView } from './views/commands.js';
import { promptsView } from './views/prompts.js';
import { backupView } from './views/backup.js';
import { plannedView } from './views/planned.js';
import { projectsView } from './views/projects.js';
import { howtoView } from './views/howto.js';
import { definitionsView } from './views/definitions.js';
import { launchOnboarding, getOnboardingCompleted } from './views/onboarding.js';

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
    setChrome(title, actionsHtml = '', infoHtml = '') {
      if (this.stale) return;
      document.getElementById('view-title').textContent = title;
      document.getElementById('view-info').innerHTML = infoHtml;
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
  projects: projectsView,
  agents: agentsView,
  sessions: chatView,     // the renamed Chats view
  chat: chatView,         // old links keep working
  flows: flowsView,
  runs: runsView,
  groups: groupsView,
  machines: machinesView,
  providers: providersView,
  commands: commandsView,
  prompts: promptsView,
  envs: envsView,
  backup: backupView,
  planned: plannedView,
  settings: settingsView,
  stats: statsView,
  howto: howtoView,
  definitions: definitionsView,
};

// --------------------------------------------------------------------------- //
//  Project context switcher (top bar)
// --------------------------------------------------------------------------- //
async function refreshProjects() {
  try {
    setProjects(await api.get('/api/projects'));
  } catch (err) {
    console.debug('[ctx] could not load projects', err);
  }
  renderCtxSwitch();
}

function renderCtxSwitch() {
  const btn = document.getElementById('ctx-btn');
  const menu = document.getElementById('ctx-menu');
  if (!btn || !menu) return;
  const project = currentProjectId();
  const name = getProjects().find((p) => p.id === project)?.name;
  btn.innerHTML = project
    ? `<span class="ico">${icon('folder', 14)}</span><span class="ctx-name">${esc(name || 'project')}</span><span class="chev">${icon('chevronDown', 12)}</span>`
    : `<span class="ico">${icon('globe', 14)}</span><span class="ctx-name">Global</span><span class="chev">${icon('chevronDown', 12)}</span>`;
  btn.classList.toggle('on-project', !!project);
  menu.innerHTML = `<div class="ctx-menu-head">Work context</div>
    <button class="ctx-item ${project ? '' : 'sel'}" data-pid="">
      <span class="ctx-item-title">${icon('globe', 13)} Global</span>
      <small>agents · scripts · sessions without a project</small>
    </button>
    ${getProjects().map((p) => `
    <button class="ctx-item ${p.id === project ? 'sel' : ''}" data-pid="${esc(p.id)}">
      <span class="ctx-item-title">${icon('folder', 13)} ${esc(p.name)}</span>
      <small>${esc(p.root_path)}</small>
    </button>`).join('')}
    <button class="ctx-item sep" data-manage="1"><span class="ctx-item-title">${icon('settings', 13)} Manage projects…</span></button>`;
  menu.querySelectorAll('[data-pid]').forEach((item) => {
    item.onclick = () => {
      menu.hidden = true;
      setProjectId(item.dataset.pid);   // fires orch:ctx → route() re-runs
    };
  });
  const manage = menu.querySelector('[data-manage]');
  if (manage) manage.onclick = () => { menu.hidden = true; location.hash = '#/projects'; };
}

function wireCtxSwitch() {
  const btn = document.getElementById('ctx-btn');
  const menu = document.getElementById('ctx-menu');
  if (!btn || !menu) return;
  btn.onclick = (event) => {
    event.stopPropagation();
    menu.hidden = !menu.hidden;
  };
  document.addEventListener('click', (event) => {
    if (!menu.hidden && !menu.contains(event.target) && event.target !== btn) menu.hidden = true;
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') menu.hidden = true;
  });
  window.addEventListener('hashchange', () => { menu.hidden = true; });
  window.addEventListener('orch:ctx', () => {
    renderCtxSwitch();
    route({ switched: true });   // every view refetches under the new context
  });
}

// Views that manage their own project filter in their toolbar and therefore
// hide the shared Global/project context switcher (see route() below).
const NO_CTX_VIEWS = new Set(['stats', 'envs', 'backup', 'settings', 'howto', 'definitions']);

async function route({ switched = false } = {}) {
  const raw = (location.hash || '#/agents').replace(/^#\/?/, '');
  const [name, ...args] = raw.split('/').filter(Boolean);
  const view = routes[name] || agentsView;
  document.querySelectorAll('#nav a').forEach((a) => {
    a.classList.toggle('active', a.dataset.route === name || (!name && a.dataset.route === 'agents'));
  });
  // These views are global-by-default (their own project filter lives in
  // their toolbar), so the shared context switcher is hidden there and
  // restored when leaving the view.
  const ctxSwitch = document.getElementById('ctx-switch');
  if (ctxSwitch) ctxSwitch.style.display = NO_CTX_VIEWS.has(name) ? 'none' : '';
  closeAllSockets();
  const viewCtx = createViewContext();
  viewCtx.switched = switched;          // drawn again because the project context changed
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
    const foot = document.getElementById('sysfoot');
    const summary = `${ready.join(', ') || 'no engines'} · ${info.limits.max_agents} slots · ${dbLabel} · ${info.version || 'dev'}`;
    foot.title = summary;
    foot.innerHTML =
      `<div class="sys-status"><span class="live-dot ${ready.length ? 'ok' : ''}"></span>` +
      `<span class="sys-label">${esc(ready.join(', ') || 'no engines')}</span>` +
      `<span class="sys-slots mono">${info.limits.max_agents} slots</span></div>` +
      `<div class="sys-db mono" title="${esc(info.database)}">${dbLabel} · ${esc(info.version || 'dev')}</div>` +
      `<a class="sys-gh" href="https://github.com/radlab-dev-group/syqenza" target="_blank" rel="noopener noreferrer" title="Syqenza on GitHub">${icon('github', 14)}<span class="sys-label">GitHub</span></a>`;
    if (info.auth_required && !localStorage.getItem('orch_token')) {
      toast('The app requires an API token — set it in Settings.', 'err');
    }
  } catch (err) {
    document.getElementById('sysfoot').textContent = err.message;
  }
}

// --------------------------------------------------------------------------- //
//  Collapsible sidebar menu
// --------------------------------------------------------------------------- //
const SIDEBAR_KEY = 'orch_sidebar_collapsed';

function syncSidebarButton() {
  const btn = document.getElementById('sidebar-toggle');
  if (!btn) return;
  const collapsed = document.documentElement.dataset.sidebar === 'collapsed';
  btn.setAttribute('aria-expanded', String(!collapsed));
  btn.title = collapsed ? 'Expand menu (Ctrl+B)' : 'Collapse menu (Ctrl+B)';
}

function toggleSidebar() {
  const collapsed = document.documentElement.dataset.sidebar === 'collapsed';
  if (collapsed) {
    delete document.documentElement.dataset.sidebar;
    try { localStorage.removeItem(SIDEBAR_KEY); } catch { /* ignore */ }
  } else {
    document.documentElement.dataset.sidebar = 'collapsed';
    try { localStorage.setItem(SIDEBAR_KEY, '1'); } catch { /* ignore */ }
  }
  syncSidebarButton();
}

function wireSidebarToggle() {
  document.querySelectorAll('#nav a').forEach((link) => {
    const label = link.querySelector('.nav-lbl')?.textContent.trim() || link.textContent.trim();
    if (label) {
      link.title = label;
      link.setAttribute('aria-label', label);
    }
  });
  const btn = document.getElementById('sidebar-toggle');
  if (btn) btn.addEventListener('click', toggleSidebar);
  document.addEventListener('keydown', (event) => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
    if (event.key.toLowerCase() !== 'b') return;
    const tag = event.target?.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || event.target?.isContentEditable) return;
    event.preventDefault();
    toggleSidebar();
  });
  syncSidebarButton();
}

initTheme();
wireSidebarToggle();
document.getElementById('theme-toggle').addEventListener('click', () => toggleTheme());
wireCtxSwitch();

window.addEventListener('hashchange', route);
route();
refreshProjects();          // fills the project switcher as soon as the API answers
bootFooter();

// First-run onboarding: the wizard launches on boot unless it has been
// completed (or switched off) — the state lives in the database.
(async () => {
  try {
    if (!(await getOnboardingCompleted())) launchOnboarding();
  } catch (err) {
    console.debug('[onboarding] not launched:', err);
  }
})();
setInterval(bootFooter, 60000);
window.addEventListener('orch:system-changed', bootFooter);
// The Projects view creates/deletes projects — keep the switcher's list fresh.
window.addEventListener('orch:projects', () => refreshProjects());
