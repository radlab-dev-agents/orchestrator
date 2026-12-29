import { api } from './api.js';
import { getProjects, setProjectId } from './context.js';
import { closeModal, esc, icon, modal } from './ui.js';
import { toggleTheme } from './theme.js';

function openSearch() {
  if (document.querySelector('.overlay, .onb-overlay')) return;
  const pages = [...document.querySelectorAll('#nav a')].map((a) => [a.title, a.hash]);
  pages.push(['Backup', '#/backup'], ['Definitions', '#/definitions']);
  const commands = [
    ...pages.map(([label, hash]) => ({ label, group: 'Page', run: () => { location.hash = hash; } })),
    { label: 'Toggle theme', group: 'Action', run: toggleTheme },
    { label: 'Switch to Global', group: 'Context', run: () => setProjectId('') },
    ...getProjects().map((p) => ({ label: p.name, group: 'Switch project', run: () => setProjectId(p.id) })),
  ];
  let timer;
  const root = modal({
    title: 'Quick search', onClose: () => clearTimeout(timer),
    body: `<input type="search" aria-label="Search pages, actions, projects and conversations"
      placeholder="Pages, actions, projects and conversations…" autocomplete="off">
      <div class="search-results"></div><small class="muted" role="status"></small>`,
  });
  const input = root.querySelector('input');
  const results = root.querySelector('.search-results');
  const status = root.querySelector('[role=status]');
  function add(item) {
    const button = document.createElement('button');
    button.className = 'btn ghost';
    button.innerHTML = `<span>${esc(item.label)}</span><small>${esc(item.group)}</small>`;
    button.onclick = () => { closeModal(); item.run(); };
    results.append(button);
  }
  input.oninput = () => {
    clearTimeout(timer);
    const query = input.value.trim().toLowerCase();
    results.replaceChildren();
    commands.filter((item) => item.label.toLowerCase().includes(query)).forEach(add);
    status.textContent = results.childElementCount ? '' : 'No matches';
    if (query.length < 2) return;
    status.textContent = 'Searching all conversations…';
    timer = setTimeout(async () => {
      const current = () => root.isConnected && input.value.trim().toLowerCase() === query;
      try {
        const hits = await api.get(`/api/search?q=${encodeURIComponent(query)}&limit=8`);
        if (!current()) return;
        for (const hit of hits) add({ label: `${hit.session_title} — ${hit.snippet}`, group: 'Session',
          run: () => { location.hash = `#/sessions/${hit.session_id}`; } });
        status.textContent = results.childElementCount ? '' : 'No matches';
      } catch {
        if (current()) status.textContent = 'Conversation search unavailable';
      }
    }, 250);
  };
  input.oninput();
  root.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && event.target === input) {
      event.preventDefault();
      results.firstElementChild?.click();
    }
    if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    event.preventDefault();
    const items = [input, ...results.children];
    const step = event.key === 'ArrowDown' ? 1 : -1;
    items[(items.indexOf(event.target) + step + items.length) % items.length].focus();
  });
}

export function wireSearch() {
  const button = document.getElementById('quick-search');
  button.innerHTML = `${icon('search')} <span>Search</span><kbd>Ctrl K</kbd>`;
  button.onclick = openSearch;
  document.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      openSearch();
    }
  });
}