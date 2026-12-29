import { api } from '../api.js';
import { currentProjectId, getProjects, listQuery } from '../context.js';
import { renderTags, tagFilterQuery, wireTagFilterBar } from '../tags.js';
import { confirmAction, esc, filterBox, fmtTime, icon, makeResizable, statusBadge, toast, wireFilter } from '../ui.js';

// The left column of Chats: every conversation in one list, newest first — with an agent
// or straight with a model — plus the ones flow runs open, behind their own filter. One
// search box covers the titles and, from three letters on, the text of the messages.

const KIND_KEY = 'orch_chat_origin';
const KINDS = [
  ['all', 'All chats'], ['chat', 'With agents'], ['chats', 'With models'], ['flow', 'From flow runs'],
];
let tagFilter = [];              // kept across re-renders, applied by the server
let liveTimer = null;

// The runs folded in "From flow runs", by id — the list comes back the way it was left.
const FOLD_KEY = 'orch_run_groups_folded';
function foldedRuns() {
  try { return new Set(JSON.parse(localStorage.getItem(FOLD_KEY) || '[]')); } catch { return new Set(); }
}
function rememberFolded(set) {
  try { localStorage.setItem(FOLD_KEY, JSON.stringify([...set].slice(-500))); } catch { /* not remembered */ }
}

function savedKind() {
  try {
    const kind = localStorage.getItem(KIND_KEY);
    return KINDS.some(([key]) => key === kind) ? kind : 'all';
  } catch { return 'all'; }
}

const time = (iso) => { const t = Date.parse(iso || ''); return Number.isNaN(t) ? 0 : t; };

/** Flow chats grouped by their own run: newest run first, chats without a run last. */
export function groupFlowSessions(sessions) {
  const byRun = new Map();
  const ungrouped = [];
  for (const s of sessions || []) {
    if (!s.flow_run_id) { ungrouped.push(s); continue; }
    const group = byRun.get(s.flow_run_id);
    if (group) group.sessions.push(s);
    else byRun.set(s.flow_run_id, { run: s, sessions: [s] });
  }
  const byNewest = (a, b) => time(b.updated_at || b.created_at) - time(a.updated_at || a.created_at);
  const groups = [...byRun.values()];
  for (const group of groups) group.sessions.sort(byNewest);
  groups.sort((a, b) =>
    time(b.run.run_started_at) - time(a.run.run_started_at)
    || time(b.sessions[0].updated_at || b.sessions[0].created_at)
       - time(a.sessions[0].updated_at || a.sessions[0].created_at));
  ungrouped.sort(byNewest);
  return { groups, ungrouped };
}

/** What the list shows, both kinds in one shape: `{key, type, id, title, sub, when, …}`. */
async function fetchRows(kind, agentsById) {
  const query = `${listQuery()}&limit=150${tagFilterQuery(tagFilter)}`;
  const [sessions, models] = await Promise.all([
    kind === 'chats' ? [] : api.get(`/api/sessions?origin=${kind === 'flow' ? 'flow' : 'chat'}&${query}`),
    kind === 'all' || kind === 'chats' ? api.get(`/api/provider-chats?${query}`) : [],
  ]);
  const project = (id) => (currentProjectId() || !id ? '' : getProjects().find((p) => p.id === id)?.name || '');
  const rows = [
    ...sessions.map((s) => ({
      raw: s, type: 'session', id: s.id, title: s.title, tags: s.tags, generating: s.generating,
      ico: agentsById[s.agent_id]?.emoji, sub: [agentsById[s.agent_id]?.name || 'agent', project(s.project_id)],
      when: s.last_activity_at || s.created_at,
    })),
    ...models.map((c) => ({
      raw: c, type: 'pchat', id: c.id, title: c.title, tags: c.tags, generating: c.generating,
      ico: '', sub: [c.model || c.provider_name || 'model', project(c.project_id)], when: c.updated_at || c.created_at,
    })),
  ];
  return rows.sort((a, b) => time(b.when) - time(a.when));
}

const hashOf = (row) => (row.type === 'pchat' ? `#/sessions/chats/${row.id}` : `#/sessions/${row.id}`);

function rowHtml(row, activeId, title = row.title || 'Chat') {
  return `<div class="item${row.id === activeId ? ' active' : ''}${row.generating ? ' is-generating' : ''}"
      data-row="${esc(row.id)}" ${row.type === 'pchat' ? `data-pchat="${esc(row.id)}"` : `data-session="${esc(row.id)}"`}
      data-filter-name="${esc(row.title || 'Chat')}" tabindex="0">
    <input type="checkbox" class="pick" tabindex="-1" aria-label="Select this chat">
    <b><span class="gen-dot" title="Working…"></span><span class="chat-item-ico">${
      row.ico ? esc(row.ico) : icon(row.type === 'pchat' ? 'brain' : 'chat', 13)}</span><span class="chat-item-title">${esc(title)}</span></b>
    <small>${[...row.sub.filter(Boolean).map(esc), fmtTime(row.when)].join(' · ')}</small>
    ${row.tags?.length ? `<div class="item-tags">${renderTags(row.tags)}</div>` : ''}
  </div>`;
}

/** Flow chats sit under the run that opened them; a run folds with a click. */
function runGroupsHtml(rows, activeId) {
  const byId = Object.fromEntries(rows.map((row) => [row.id, row]));
  const { groups, ungrouped } = groupFlowSessions(rows.map((row) => row.raw));
  const folded = foldedRuns();
  // The run is named above its chats: "flow 1a2b3c4d / step" would only repeat it.
  const step = (s) => (s.title || 'Chat').replace(/^flow [0-9a-f]{8} \/ /, '');
  const body = (sessions) => `<div class="run-group-body">${sessions.map((s) => rowHtml(byId[s.id], activeId, step(s))).join('')}</div>`;
  return groups.map((group) => {
    const first = group.sessions[0];
    const id = esc(group.run.flow_run_id);
    const fold = folded.has(group.run.flow_run_id);
    return `<div class="run-group${fold ? ' collapsed' : ''}" data-run-group="${id}">
      <div class="run-group-head" data-run-toggle="${id}" role="button" tabindex="0" aria-expanded="${!fold}" title="Fold or unfold">
        <span class="run-group-chevron">${icon('chevronDown', 12)}</span>
        <a class="run-group-link" href="#/runs/${id}" title="Open this run">${esc(first.flow_name || 'Run')}</a>
        ${first.run_status ? statusBadge(first.run_status) : ''}
        <small class="run-group-time">${fmtTime(first.run_started_at)}</small>
      </div>${body(group.sessions)}</div>`;
  }).join('') + (ungrouped.length ? `<div class="run-group" data-run-group="">
      <div class="run-group-head run-group-ungrouped-head"><span class="run-group-chevron"></span><span>Without a run</span></div>
      ${body(ungrouped)}</div>` : '');
}

/**
 * Draw the list into `listEl` and wire it. `activeId` is the open chat; `reload` redraws
 * the whole view (another kind or tag was picked).
 */
export async function mountChatList(listEl, { ctx, agentsById, activeId, reload }) {
  clearInterval(liveTimer);
  const kind = savedKind();
  const rows = await fetchRows(kind, agentsById);
  if (ctx.stale) return;
  const byId = Object.fromEntries(rows.map((row) => [row.id, row]));

  listEl.innerHTML = `
    <div class="chat-list-bar">
      ${filterBox('chats', 'Search chats…')}
      <div class="row gap-6">
        <select id="chat-kind" aria-label="Which chats">${KINDS.map(([key, label]) =>
          `<option value="${key}" ${key === kind ? 'selected' : ''}>${label}</option>`).join('')}</select>
        <div class="tag-filter-bar" hidden></div>
        <button type="button" class="btn small ghost right" id="pick-toggle" ${rows.length ? '' : 'hidden'}>Select</button>
      </div>
      <div class="row gap-6" id="pick-actions" hidden>
        <button type="button" class="btn small ghost" id="pick-all" title="Every chat listed (the search applies)">All</button>
        <button type="button" class="btn small danger right" id="pick-delete" disabled>Delete (0)</button>
      </div>
    </div>
    ${kind === 'flow' && rows.some((row) => row.raw.flow_run_id) ? `<div class="fold-bar"><span class="tiny faint">${
      new Set(rows.map((row) => row.raw.flow_run_id).filter(Boolean)).size} runs</span><button type="button" class="btn tiny ghost" id="fold-all"></button></div>` : ''}
    <div id="session-items">${rows.length
      ? (kind === 'flow' ? runGroupsHtml(rows, activeId) : rows.map((row) => rowHtml(row, activeId)).join(''))
      : `<div class="empty tiny p-24">${tagFilter.length ? 'No chat carries these tags' : 'No chats here yet'}</div>`}</div>
    <div id="chat-search-hits"></div>`;
  // After the innerHTML above: that assignment would wipe the drag handle.
  makeResizable(listEl, { storageKey: 'orch_chat_list_w', min: 220, max: 560 });

  const itemsEl = listEl.querySelector('#session-items');
  const items = () => [...itemsEl.querySelectorAll('[data-row]')];

  listEl.querySelector('#chat-kind').onchange = (event) => {
    try { localStorage.setItem(KIND_KEY, event.target.value); } catch { /* not remembered */ }
    reload();
  };
  wireTagFilterBar(listEl.querySelector('.tag-filter-bar'), {
    selected: tagFilter,
    onChange: (next) => { tagFilter = next; reload(); },
  });

  // --- search: titles at once, the text of the messages after a pause ---
  const refilter = wireFilter(listEl, 'chats', () => {
    listEl.querySelectorAll('[data-run-group]').forEach((group) => {
      const inside = [...group.querySelectorAll('[data-row]')];
      group.hidden = inside.length > 0 && inside.every((row) => row.hidden);
    });
  });
  const search = listEl.querySelector('[data-list-filter="chats"]');
  const hits = listEl.querySelector('#chat-search-hits');
  let searchTimer = null;
  const searchText = () => {
    clearTimeout(searchTimer);
    const query = search.value.trim();
    if (query.length < 3) { hits.innerHTML = ''; return; }
    searchTimer = setTimeout(async () => {
      const id = currentProjectId();
      let found = [];
      try {
        found = await api.get(`/api/search?q=${encodeURIComponent(query)}&limit=30${
          id ? `&project_id=${encodeURIComponent(id)}` : ''}`);
      } catch (err) {
        toast(err.message || 'Search failed', 'err');
        return;
      }
      if (ctx.stale || search.value.trim() !== query) return;
      hits.innerHTML = `<div class="run-group-head">In messages</div>${found.length ? found.map((row) => `
        <div class="item" data-hit="${esc(row.session_id)}" tabindex="0"><b>${esc(row.session_title || 'Chat')}</b>
          <small>${esc(row.snippet || '')}</small></div>`).join('')
        : '<div class="empty tiny p-16">Nothing found in messages</div>'}`;
      hits.querySelectorAll('[data-hit]').forEach((item) => {
        item.onclick = () => ctx.navigate(`#/sessions/${item.dataset.hit}`);
      });
    }, 300);
  };
  search.addEventListener('input', searchText);
  searchText();

  // --- the rows: a click opens; while selecting it picks, Shift picks a range ---
  const picked = new Set();
  let picking = false;
  let anchor = null;
  const deleteBtn = listEl.querySelector('#pick-delete');
  const paint = () => {
    items().forEach((row) => {
      const on = picked.has(row.dataset.row);
      row.classList.toggle('picked', on);
      row.querySelector('.pick').checked = on;
    });
    deleteBtn.textContent = `Delete (${picked.size})`;
    deleteBtn.disabled = !picked.size;
  };
  const setPicking = (on) => {
    picking = on;
    anchor = null;
    picked.clear();
    listEl.classList.toggle('picking', on);
    listEl.querySelector('#pick-toggle').textContent = on ? 'Cancel' : 'Select';
    listEl.querySelector('#pick-actions').hidden = !on;
    paint();
  };
  listEl.querySelector('#pick-toggle').onclick = () => setPicking(!picking);
  listEl.querySelector('#pick-all').onclick = () => {
    items().filter((row) => !row.hidden).forEach((row) => picked.add(row.dataset.row));
    paint();
  };
  items().forEach((item) => {
    item.onclick = (event) => {
      const id = item.dataset.row;
      if (!picking) { ctx.navigate(hashOf(byId[id])); return; }
      const listed = items().filter((row) => !row.hidden);
      const from = listed.findIndex((row) => row.dataset.row === anchor);
      if (event.shiftKey && from >= 0) {
        const to = listed.indexOf(item);
        listed.slice(Math.min(from, to), Math.max(from, to) + 1).forEach((row) => picked.add(row.dataset.row));
      } else if (picked.has(id)) picked.delete(id);
      else picked.add(id);
      anchor = id;
      paint();
    };
  });
  listEl.onkeydown = (event) => {
    if (event.key === 'Enter' && event.target.matches('.item')) event.target.click();
  };
  deleteBtn.onclick = async () => {
    const ids = [...picked];
    const unseen = items().filter((row) => row.hidden && picked.has(row.dataset.row)).length;
    if (!await confirmAction(`Delete ${ids.length} ${ids.length === 1 ? 'chat' : 'chats'} for good? `
      + (unseen ? `${unseen} of them ${unseen === 1 ? 'is' : 'are'} hidden by the search. ` : '')
      + 'Answers still being written are stopped.', 'Delete')) return;
    const of = (type) => ids.filter((id) => byId[id]?.type === type);
    const jobs = [['/api/sessions/bulk-delete', of('session')], ['/api/provider-chats/bulk-delete', of('pchat')]]
      .filter(([, list]) => list.length);
    const results = await Promise.allSettled(jobs.map(([url, list]) => api.post(url, { ids: list })));
    const failed = results.find((r) => r.status === 'rejected');
    if (failed) toast(failed.reason?.message || 'Could not delete the chats', 'err');
    else toast(`Deleted ${ids.length} ${ids.length === 1 ? 'chat' : 'chats'}`, 'ok');
    if (failed) { reload(); return; }
    if (ids.includes(activeId)) { ctx.navigate('#/sessions'); return; }
    // Only the list changes: the open chat, and what is typed in it, stays put.
    items().filter((row) => ids.includes(row.dataset.row)).forEach((row) => row.remove());
    setPicking(false);
    refilter?.();
    if (!items().length) {
      itemsEl.innerHTML = '<div class="empty tiny p-24">No chats here yet</div>';
      listEl.querySelector('#pick-toggle').hidden = true;
    }
  };

  const groups = () => [...listEl.querySelectorAll('.run-group[data-run-group]:not([data-run-group=""])')];
  const foldAll = listEl.querySelector('#fold-all');
  const paintFoldAll = () => {
    if (!foldAll) return;
    const open = groups().some((group) => !group.classList.contains('collapsed'));
    foldAll.innerHTML = `${icon(open ? 'chevronUp' : 'chevronDown', 13)} ${open ? 'Fold all' : 'Unfold all'}`;
  };
  const setFolded = (list, on) => {
    const known = foldedRuns();
    list.forEach((group) => {
      group.classList.toggle('collapsed', on);
      group.querySelector('.run-group-head').setAttribute('aria-expanded', String(!on));
      known.delete(group.dataset.runGroup);
      if (on) known.add(group.dataset.runGroup);
    });
    rememberFolded(known);
    paintFoldAll();
  };
  paintFoldAll();
  if (foldAll) foldAll.onclick = () => setFolded(groups(), groups().some((g) => !g.classList.contains('collapsed')));
  listEl.querySelectorAll('[data-run-toggle]').forEach((head) => {
    const flip = () => {
      const group = head.closest('[data-run-group]');
      setFolded([group], !group.classList.contains('collapsed'));
    };
    head.onclick = (event) => { if (!event.target.closest('a')) flip(); };
    head.onkeydown = (event) => {
      if (event.target === head && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); flip(); }
    };
  });

  // The dot of a chat that is being written to: re-checked quietly, classes only, so the
  // scroll position and the selection survive.
  liveTimer = setInterval(async () => {
    if (ctx.stale) { clearInterval(liveTimer); return; }
    try {
      const live = new Set((await fetchRows(kind, agentsById)).filter((row) => row.generating).map((row) => row.id));
      items().forEach((row) => row.classList.toggle('is-generating', live.has(row.dataset.row)));
    } catch { /* the next tick retries */ }
  }, 3000);
}
