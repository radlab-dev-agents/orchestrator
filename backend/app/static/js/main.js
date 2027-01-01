import { api, closeAllSockets, getEngines } from './api.js';
import { esc, icon, openMenu, toast } from './ui.js';
import { initTheme, toggleTheme } from './theme.js';
import { getProjects, setProjects, currentProjectId, setProjectId } from './context.js';
import { homeView } from './views/home.js';
import { dashboardView } from './views/dashboard.js';
import { openPalette, pressWhenReady } from './palette.js';
import { NAV, sectionOf } from './nav.js';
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
import { galleryView } from './views/gallery.js';
import { projectsView } from './views/projects.js';
import { howtoView } from './views/howto.js';
import { definitionsView } from './views/definitions.js';
import { archiveView, pinnedView } from './views/marks.js';
import { inSight, openPinnedMenu, paintPinnedCount } from './marks.js';
import { desktopNotifyOn, tellAbout } from './desktop-notify.js';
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
    /** The top bar, the same on every page: what this is and how it stands on the left
     *  (`stateHtml`), what can be done with it on the right — other actions, the main one,
     *  "⋯". The tools of the whole app, Refresh first, come after a line and never change. */
    setChrome(title, actionsHtml = '', infoHtml = '', stateHtml = '') {
      if (this.stale) return;
      document.getElementById('view-title').textContent = title;
      document.getElementById('view-info').innerHTML = infoHtml;
      document.getElementById('view-state').innerHTML = stateHtml;
      document.getElementById('topbar-actions').innerHTML = actionsHtml;
    },
    flush(fullscreen) {
      if (this.stale) return;
      viewEl.className = fullscreen ? 'content flush' : 'content';
    },
    navigate(hash) { location.hash = hash; },
    /** What Refresh does here. Left empty it draws the page again from scratch; a page that
     *  holds something not saved yet (a drawing, a message being typed) sets its own. */
    onRefresh: null,
  };
}

export const ctx = { navigate: (hash) => { location.hash = hash; } };

const routes = {
  home: homeView,
  dashboard: dashboardView,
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
  gallery: galleryView,
  settings: settingsView,
  stats: statsView,
  howto: howtoView,
  definitions: definitionsView,
  pinned: pinnedView,
  archive: archiveView,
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
  if (!btn) return;
  const project = currentProjectId();
  const name = getProjects().find((p) => p.id === project)?.name;
  btn.innerHTML = `<span class="ico">${icon(project ? 'folder' : 'globe', 15)}</span>`
    + `<span class="ctx-name">${esc(project ? (name || 'Project') : 'All projects')}</span>`
    + `<span class="chev">${icon('chevronDown', 12)}</span>`;
  btn.classList.toggle('on-project', !!project);
}

/** The switcher's menu: no project, every project, and the way to manage them. */
function openCtxMenu() {
  const box = document.getElementById('ctx-btn').getBoundingClientRect();
  const active = currentProjectId();
  const entry = (id, label, ico) => ({
    label, icon: icon(ico, 13), hint: id === active ? '✓' : '',
    onClick: () => setProjectId(id),        // fires orch:ctx → route() re-runs
  });
  openMenu(box.left, box.bottom + 4, [
    { header: 'Work in' },
    entry('', 'All projects', 'globe'),
    ...inSight(getProjects(), active).map((p) => entry(p.id, p.name, 'folder')),
    '-',
    { label: 'Manage projects…', icon: icon('settings', 13), onClick: () => { location.hash = '#/projects'; } },
  ]);
}

function wireCtxSwitch() {
  const btn = document.getElementById('ctx-btn');
  if (!btn) return;
  btn.onclick = openCtxMenu;
  window.addEventListener('orch:ctx', () => {
    renderCtxSwitch();
    route({ switched: true });   // every view refetches under the new context
  });
}

// --------------------------------------------------------------------------- //
//  Navigation: five sections in the sidebar, the pages of a section as tabs
// --------------------------------------------------------------------------- //
function renderNav() {
  document.getElementById('nav').innerHTML = NAV.map((section) => `
    <a href="#/${section.pages[0].route}" data-section="${section.key}" title="${esc(section.label)}">
      <span class="ico">${icon(section.icon, 16)}</span><span class="nav-lbl">${esc(section.label)}</span>
      <span class="count" data-nav-count="${section.key}"></span></a>`).join('');
}

// A section opens on the page it was left on. Clicking the section you are already in
// goes to its first page (from a detail page: back to the list).
const PAGES_KEY = 'orch_section_pages';

function rememberPage(section, route) {
  let last = {};
  try { last = JSON.parse(localStorage.getItem(PAGES_KEY)) || {}; } catch { /* unreadable: start over */ }
  if (section && last[section.key] !== route) {
    last[section.key] = route;
    try { localStorage.setItem(PAGES_KEY, JSON.stringify(last)); } catch { /* private mode */ }
  }
  return last;
}

function paintNav(name, args) {
  const pinnedBtn = document.getElementById('pinned-btn');
  if (pinnedBtn) pinnedBtn.classList.toggle('on', name === 'pinned');
  const section = sectionOf(name);
  const page = section?.pages.find((p) => p.route === name)?.route || section?.pages[0].route;
  const last = rememberPage(section, page);
  document.querySelectorAll('#nav a').forEach((a) => {
    const on = a.dataset.section === section?.key;
    a.classList.toggle('active', on);
    const { pages } = NAV.find((s) => s.key === a.dataset.section);
    const target = on ? (args.length ? page : pages[0].route) : last[a.dataset.section];
    a.href = `#/${pages.some((p) => p.route === target) ? target : pages[0].route}`;
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  // The tabs belong to the lists of a section; a detail page gets a way back instead.
  // Chats keep their list next to the open chat, so they need neither.
  const back = document.getElementById('view-back');
  back.hidden = !args.length || section?.key === 'chats' || !(section || name === 'howto');
  back.href = `#/${name}`;
  back.onclick = null;               // a view with unsaved work puts its question here
  const subnav = document.getElementById('subnav');
  const tabs = section && section.pages.length > 1 && !args.length;
  subnav.hidden = !tabs;
  subnav.innerHTML = !tabs ? '' : section.pages.map((page) => `
    <a href="#/${page.route}" class="${page.route === name ? 'on' : ''}"${
      page.route === name ? ' aria-current="page"' : ''}>${esc(page.label)}</a>`).join('');
}

/** How many decisions wait for a human — next to Home, wherever you are. */
async function paintWaiting() {
  try {
    const id = currentProjectId();
    const waiting = await api.get(`/api/approvals/pending${id ? `?project_id=${encodeURIComponent(id)}` : ''}`);
    // The badge follows the project in view, a notification does not: it is about you.
    if (desktopNotifyOn()) tellAbout(id ? await api.get('/api/approvals/pending') : waiting);
    const el = document.querySelector('[data-nav-count="home"]');
    if (!el) return;
    el.textContent = waiting.length || '';
    el.title = waiting.length ? `${waiting.length} waiting for your approval` : '';
  } catch { /* no token yet, or offline: the badge stays as it is */ }
}

const FILTERED = ['pinned', 'archive'];
let shown = null;                       // the context of the page on the screen

/** The page again, where it was scrolled to. */
async function redraw() {
  const top = viewEl.scrollTop;
  const hash = location.hash;
  await route();
  if (location.hash === hash) viewEl.scrollTop = top;
}

/** The Refresh of the top bar: there on every page. */
async function refreshPage() {
  const btn = document.getElementById('refresh');
  if (btn.getAttribute('aria-busy') === 'true') return;
  btn.setAttribute('aria-busy', 'true');
  try {
    await (shown?.onRefresh ? shown.onRefresh() : redraw());
  } catch (err) {
    toast(err.message || 'Could not refresh', 'err');
  } finally {
    btn.removeAttribute('aria-busy');
  }
}

async function route({ switched = false } = {}) {
  const raw = (location.hash || '#/home').replace(/^#\/?/, '');
  const [name, ...args] = raw.split('/').filter(Boolean);
  const view = routes[name] || homeView;
  // The kind picked on Pinned and Archive is a filter of the page, not a page below it.
  paintNav(routes[name] ? name : 'home', FILTERED.includes(name) ? [] : args);
  paintWaiting();
  paintPinnedCount();
  closeAllSockets();
  const viewCtx = createViewContext();
  shown = viewCtx;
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
    const engines = await getEngines();
    const ready = (engines.engines || []).filter((e) => e.installed).map((e) => e.name);
    const dbLabel = info.is_sqlite ? 'sqlite' : 'postgres';
    const foot = document.getElementById('sysfoot');
    const summary = `${ready.join(', ') || 'no engines'} · ${info.limits.max_agents} slots · ${dbLabel} · ${info.version || 'dev'}`;
    foot.title = summary;
    foot.innerHTML =
      `<div class="sys-status"><span class="live-dot ${ready.length ? 'ok' : ''}"></span>` +
      `<span class="sys-label">${ready.length ? `${ready.length} engine${ready.length === 1 ? '' : 's'} ready` : 'no engines'}</span>` +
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
    try { localStorage.setItem(SIDEBAR_KEY, '0'); } catch { /* ignore */ }
  } else {
    document.documentElement.dataset.sidebar = 'collapsed';
    try { localStorage.setItem(SIDEBAR_KEY, '1'); } catch { /* ignore */ }
  }
  syncSidebarButton();
}

function wireSidebarToggle() {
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
renderNav();
document.getElementById('sidebar-toggle').innerHTML = icon('menu', 16);
document.getElementById('view-back').innerHTML = icon('arrowLeft', 16);
document.getElementById('help-link').innerHTML = icon('help', 16);
document.getElementById('pinned-btn').innerHTML = `${icon('pins', 16)}<span class="pinned-count" data-pinned-count></span>`;
document.getElementById('pinned-btn').onclick = openPinnedMenu;
document.getElementById('refresh').innerHTML = icon('refresh', 16);
document.getElementById('refresh').onclick = refreshPage;
document.getElementById('palette-open').innerHTML = icon('search', 16);
document.getElementById('palette-open').onclick = () => openPalette();
document.addEventListener('keydown', (event) => {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.key.toLowerCase() !== 'k') return;
  event.preventDefault();
  openPalette();
});
wireSidebarToggle();
// The buttons of the top bar appear before the data of their view: a click that comes
// first is kept and carried out once the view has wired the button.
['topbar-actions', 'view-state'].forEach((id) => {
  document.getElementById(id).addEventListener('click', (event) => {
    const btn = event.target.closest('button[id]');
    if (btn && !btn.onclick) pressWhenReady(`#${btn.id}`);
  });
});
document.getElementById('theme-toggle').addEventListener('click', () => toggleTheme());
wireCtxSwitch();
renderCtxSwitch();

window.addEventListener('hashchange', () => {
  document.getElementById('refresh').removeAttribute('aria-busy');   // that was the page before
  route();
});
// Opened without an address the app starts on Home, or on the Dashboard of somebody who
// chose that. Any link and every later click goes where it says.
(async () => {
  if (!location.hash) {
    const start = await api.get('/api/dashboard').then((d) => d.start_page, () => false);
    if (start && !location.hash) history.replaceState(null, '', '#/dashboard');
  }
  route();
})();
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
setInterval(paintWaiting, 15000);
window.addEventListener('orch:approvals', paintWaiting);
// Something was pinned or archived: the lists are drawn again where they stand. An open
// thing stays as it is, and so does the open chat (its list on the left redraws itself).
window.addEventListener('orch:marks', async (event) => {
  paintPinnedCount();
  if (event.detail.type === 'project') refreshProjects();
  const [name, ...args] = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  if (['sessions', 'chat'].includes(name) || (args.length && !FILTERED.includes(name))) return;
  await redraw();
});
window.addEventListener('orch:system-changed', bootFooter);
// The Projects view creates/deletes projects — keep the switcher's list fresh.
window.addEventListener('orch:projects', () => refreshProjects());
