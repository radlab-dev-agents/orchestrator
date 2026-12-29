// Ctrl+K: one box that goes anywhere — pages, the usual "new …" actions, projects,
// agents, flows, chats by title and, from three letters on, the text of the chats.
import { api } from './api.js';
import { currentProjectId, getProjects, setProjectId } from './context.js';
import { NAV } from './nav.js';
import { esc, foldName, h, icon } from './ui.js';

/** Press a button as soon as its view has given it a handler (gives up after a while). */
export function pressWhenReady(selector, tries = 80) {
  const btn = document.querySelector(selector);
  if (btn?.onclick) btn.click();
  else if (tries > 0) setTimeout(() => pressWhenReady(selector, tries - 1), 80);
}

/** Open a page and press its button once the page has wired it. */
export function goAndPress(route, selector) {
  if (location.hash !== `#/${route}`) location.hash = `#/${route}`;
  setTimeout(() => pressWhenReady(selector), 60);        // after the old view is gone
}

const go = (hash) => () => { location.hash = hash; };

function staticEntries() {
  const pages = NAV.flatMap((section) => section.pages.map((page) => ({
    group: 'Go to', icon: section.icon, label: page.label,
    hint: page.label === section.label ? '' : section.label, run: go(`#/${page.route}`),
  })));
  const actions = [
    ['New chat', 'chat', 'sessions', '#new-session'], ['New flow', 'flow', 'flows', '#new-flow'],
    ['New agent', 'agent', 'agents', '#new-agent'], ['New project', 'folder', 'projects', '#new-project'],
  ].map(([label, ico, route, selector]) => ({
    group: 'Create', icon: ico, label, run: () => goAndPress(route, selector),
  }));
  const active = currentProjectId();
  const projects = [{ id: '', name: 'All projects' }, ...getProjects().filter((p) => !p.archived || p.id === active)].map((p) => ({
    group: 'Work in', icon: p.id ? 'folder' : 'globe', label: p.name, hint: p.id === active ? 'current' : '',
    run: () => setProjectId(p.id),
  }));
  return [...actions, ...pages, { group: 'Go to', icon: 'help', label: 'Help', run: go('#/howto') }, ...projects];
}

async function loadedEntries() {
  const id = currentProjectId();
  const scope = `archived=false${id ? `&project_id=${encodeURIComponent(id)}` : ''}`;
  const get = (url) => api.get(url).catch(() => []);       // a missing part never breaks the box
  const [agents, flows, chats] = await Promise.all([
    get(`/api/agents?${scope}`), get(`/api/flows?${scope}`), get(`/api/sessions?limit=100&${scope}`),
  ]);
  return [
    ...flows.map((f) => ({ group: 'Flows', icon: 'flow', label: f.name, run: go(`#/flows/${f.id}`) })),
    ...agents.map((a) => ({
      group: 'Agents', icon: 'agent', label: a.name, run: () => goAndPress('agents', `[data-agent="${a.id}"] [data-act="edit"]`),
    })),
    ...chats.map((s) => ({ group: 'Chats', icon: 'chat', label: s.title || 'Chat', run: go(`#/sessions/${s.id}`) })),
  ];
}

let close = null;

export function openPalette() {
  if (close) { close(); return; }
  const before = document.activeElement;
  const box = h(`<div class="palette-overlay"><div class="palette" role="dialog" aria-modal="true" aria-label="Go to anything">
    <input type="text" placeholder="Search pages, flows, agents, chats…" aria-label="Search" autocomplete="off" spellcheck="false">
    <div class="palette-list" role="listbox"></div></div></div>`);
  const input = box.querySelector('input');
  const list = box.querySelector('.palette-list');
  let entries = staticEntries();
  let found = [];
  let shown = [];
  let at = 0;
  let searchTimer = null;

  const paint = () => {
    const words = foldName(input.value).split(/\s+/).filter(Boolean);
    const hit = (entry) => words.every((word) => foldName(`${entry.label} ${entry.hint || ''}`).includes(word));
    // Without a query only the short, fixed part shows: a menu, not a dump of the database.
    const pool = words.length ? entries.filter(hit) : staticEntries();
    const perGroup = {};
    shown = [...pool, ...(words.length ? found : [])].filter((entry) => {
      perGroup[entry.group] = (perGroup[entry.group] || 0) + 1;
      return !words.length || perGroup[entry.group] <= 6;
    });
    at = Math.min(at, Math.max(0, shown.length - 1));
    let group = '';
    list.innerHTML = shown.map((entry, i) => {
      const head = entry.group !== group ? `<div class="palette-group">${esc(entry.group)}</div>` : '';
      group = entry.group;
      return `${head}<button type="button" class="palette-item${i === at ? ' on' : ''}" role="option" tabindex="-1"
        aria-selected="${i === at}" data-i="${i}">${icon(entry.icon, 15)}<span>${esc(entry.label)}</span>
        ${entry.hint ? `<small>${esc(entry.hint)}</small>` : ''}</button>`;
    }).join('') || '<div class="empty">Nothing found</div>';
    list.querySelector('.on')?.scrollIntoView({ block: 'nearest' });
  };
  close = () => {
    clearTimeout(searchTimer);
    box.remove();
    close = null;
    if (before?.isConnected) before.focus?.();
  };
  const run = (i) => {
    const entry = shown[i];
    if (!entry) return;
    close();
    entry.run();
  };
  input.oninput = () => {
    at = 0;
    found = [];
    paint();
    clearTimeout(searchTimer);
    const query = input.value.trim();
    if (query.length < 3) return;
    searchTimer = setTimeout(async () => {
      const id = currentProjectId();
      const rows = await api.get(`/api/search?q=${encodeURIComponent(query)}&limit=6${
        id ? `&project_id=${encodeURIComponent(id)}` : ''}`).catch(() => []);
      if (!close || input.value.trim() !== query) return;
      found = rows.map((row) => ({
        group: 'In the text of chats', icon: 'search', label: row.session_title || 'Chat',
        hint: (row.snippet || '').slice(0, 60), run: go(`#/sessions/${row.session_id}`),
      }));
      paint();
    }, 250);
  };
  box.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { event.stopPropagation(); close(); return; }
    if (event.key === 'Enter') { event.preventDefault(); run(at); return; }
    if (event.key === 'Tab') { event.preventDefault(); return; }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    if (shown.length) at = (at + (event.key === 'ArrowDown' ? 1 : -1) + shown.length) % shown.length;
    paint();
  });
  box.addEventListener('mousedown', (event) => { if (event.target === box) close(); });
  list.addEventListener('click', (event) => {
    const item = event.target.closest('[data-i]');
    if (item) run(Number(item.dataset.i));
  });
  document.body.appendChild(box);
  paint();
  input.focus();
  loadedEntries().then((rows) => {
    if (!box.isConnected) return;
    entries = [...staticEntries(), ...rows];
    paint();
  });
}
