import { api } from '../api.js';
import { currentProjectId, getProjects, listQuery } from '../context.js';
import { markHref, setMarks, smallPin } from '../marks.js';
import { renderTags, tagFilterQuery, wireTagFilterBar } from '../tags.js';
import { confirmDeleteWithImpact } from '../delete-impact.js';
import { esc, filterBox, fmtTime, icon, makeResizable, statusBadge, toast, wireFilter } from '../ui.js';

// The left column of Chats: every conversation in one list, newest first — with an agent
// or straight with a model, or opened by a flow run — each kind in a section of its own that
// folds. One search box covers the titles and, from three letters on, the text of the messages.

const KIND_KEY = 'orch_chat_origin';
const KINDS = [
  ['all', 'All chats'], ['chat', 'With agents'], ['chats', 'With models'], ['flow', 'From flow runs'],
];
let tagFilter = [];              // kept across re-renders, applied by the server
let liveTimer = null;

// The pinned chats and messages stay on top of the list, whatever is filtered below them.
const PINS_FOLD_KEY = 'orch_chat_pins_folded';
let marksChanged = null;         // the handler of the list that is on the screen
globalThis.window?.addEventListener('orch:marks', (event) => marksChanged?.(event.detail));
const pinsFolded = () => { try { return localStorage.getItem(PINS_FOLD_KEY) === '1'; } catch { return false; } };

// The runs folded in "From flow runs", by id — the list comes back the way it was left.
const FOLD_KEY = 'orch_run_groups_folded';
function foldedRuns() {
  try { return new Set(JSON.parse(localStorage.getItem(FOLD_KEY) || '[]')); } catch { return new Set(); }
}
function rememberFolded(set) {
  try { localStorage.setItem(FOLD_KEY, JSON.stringify([...set].slice(-500))); } catch { /* not remembered */ }
}

// "All chats" in parts, by the kind above. What was folded stays folded; the chats of flow
// runs, which nobody opened by hand, start that way.
const SECTIONS = KINDS.slice(1);
const SECTION_FOLD_KEY = 'orch_chat_sections_folded';
export function foldedSections() {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(SECTION_FOLD_KEY)); } catch { /* unreadable: as at first */ }
  return { flow: true, ...(saved && typeof saved === 'object' ? saved : {}) };
}
function rememberSection(kind, folded) {
  try {
    localStorage.setItem(SECTION_FOLD_KEY, JSON.stringify({ ...foldedSections(), [kind]: folded }));
  } catch { /* not remembered */ }
}

/** Which chats the list shows: all, chat (agents), chats (models) or flow. */
export function savedKind() {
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

const LIMIT = 150;                // as many of a kind as one request brings

/** What the list shows, every kind in one shape: `{kind, type, id, title, sub, when, …}`. */
async function fetchRows(kind, agentsById) {
  const query = `archived=false&${listQuery()}&limit=${LIMIT}${tagFilterQuery(tagFilter)}`;
  const wanted = (part) => kind === 'all' || kind === part;
  const [chats, flowChats, models] = await Promise.all([
    wanted('chat') ? api.get(`/api/sessions?origin=chat&${query}`) : [],
    wanted('flow') ? api.get(`/api/sessions?origin=flow&${query}`) : [],
    wanted('chats') ? api.get(`/api/provider-chats?${query}`) : [],
  ]);
  const project = (id) => (currentProjectId() || !id ? '' : getProjects().find((p) => p.id === id)?.name || '');
  const sessionRows = (sessions, part) => sessions.map((s) => ({
    raw: s, kind: part, type: 'session', id: s.id, title: s.title, tags: s.tags, generating: s.generating,
    ico: agentsById[s.agent_id]?.emoji, sub: [agentsById[s.agent_id]?.name || 'agent', project(s.project_id)],
    when: s.last_activity_at || s.created_at,
  }));
  const rows = [
    ...sessionRows(chats, 'chat'),
    ...sessionRows(flowChats, 'flow'),
    ...models.map((c) => ({
      raw: c, kind: 'chats', type: 'pchat', id: c.id, title: c.title, tags: c.tags, generating: c.generating,
      ico: '', sub: [c.model || c.provider_name || 'model', project(c.project_id)], when: c.updated_at || c.created_at,
    })),
  ];
  return rows.sort((a, b) => time(b.when) - time(a.when));
}

const markType = (row) => (row.type === 'pchat' ? 'chat' : row.type);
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
    ${smallPin(markType(row), row.raw)}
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

/** "All chats": a section per kind, folded the way it was left. */
function sectionsHtml(rows, activeId) {
  const folded = foldedSections();
  return SECTIONS.map(([kind, label]) => {
    const part = rows.filter((row) => row.kind === kind);
    if (!part.length) return '';
    const fold = Boolean(folded[kind]);
    return `<div class="run-group chat-section${fold ? ' collapsed' : ''}" data-chat-section="${kind}">
      <div class="run-group-head" data-section-toggle role="button" tabindex="0" aria-expanded="${!fold}" title="Fold or unfold">
        <span class="run-group-chevron">${icon('chevronDown', 12)}</span><span>${label}</span><small class="run-group-time" data-section-count>${part.length}${part.length >= LIMIT ? '+' : ''}</small></div>
      <div class="run-group-body">${kind === 'flow' ? runGroupsHtml(part, activeId)
        : part.map((row) => rowHtml(row, activeId)).join('')}</div></div>`;
  }).join('');
}

const isMessage = (pin) => ['turn', 'message'].includes(pin.entity_type);

function pinsHtml(pins, activeId) {
  if (!pins.length) return '';
  const folded = pinsFolded();
  return `<div class="run-group${folded ? ' collapsed' : ''}">
    <div class="run-group-head" id="pins-toggle" role="button" tabindex="0" aria-expanded="${!folded}" title="Fold or unfold">
      <span class="run-group-chevron">${icon('chevronDown', 12)}</span><span>Pinned</span><small class="run-group-time">${pins.length}</small></div>
    <div class="run-group-body">${pins.map((pin) => `<div class="item pin-item${!isMessage(pin) && pin.id === activeId ? ' active' : ''}" tabindex="0"
        data-pin="${esc(pin.id)}" data-filter-name="${esc(`${pin.title} ${isMessage(pin) ? `${pin.sub} ${pin.note}` : ''}`)}" data-filter-extra>
      <b><span class="chat-item-ico">${isMessage(pin) ? icon('pin', 12) : pin.emoji ? esc(pin.emoji) : icon(pin.entity_type === 'chat' ? 'brain' : 'chat', 13)}</span>
        <span class="chat-item-title">${esc(pin.title)}</span></b>
      <small>${isMessage(pin) ? `in “${esc(pin.sub)}”` : esc(pin.sub)}</small>
      ${smallPin(pin.entity_type, { ...pin, pinned: true })}</div>`).join('')}</div></div>`;
}

/**
 * Draw the list into `listEl` and wire it. `list.activeId` is the open chat; `list.reload`
 * redraws the whole list (another kind or tag was picked). The open chat may set
 * `list.openMessage(id)`: a pinned message of it is then scrolled to, not opened again.
 */
export async function mountChatList(listEl, list) {
  const { ctx, agentsById, activeId, reload } = list;
  clearInterval(liveTimer);
  const kind = savedKind();
  const fetchPins = async () => {
    try {
      const query = listQuery();
      return (await api.get(`/api/pins${query ? `?${query}` : ''}`))
        .filter((pin) => ['session', 'chat', 'turn', 'message'].includes(pin.entity_type));
    } catch { return []; }               // the chats are worth more than their pins
  };
  const [rows, firstPins] = await Promise.all([fetchRows(kind, agentsById), fetchPins()]);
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
        <button type="button" class="btn small ghost" id="pick-all" title="Every chat in sight: not the ones in a folded part or hidden by the search">All</button>
        <button type="button" class="btn small right" id="pick-archive" disabled>Archive</button>
        <button type="button" class="btn small danger" id="pick-delete" disabled>Delete (0)</button>
      </div>
      <div class="chat-pins" id="chat-pins" hidden></div>
    </div>
    ${kind === 'flow' && rows.some((row) => row.raw.flow_run_id) ? `<div class="fold-bar"><span class="tiny faint">${
      new Set(rows.map((row) => row.raw.flow_run_id).filter(Boolean)).size} runs</span><button type="button" class="btn tiny ghost" id="fold-all"></button></div>` : ''}
    <div class="run-group-head pins-end" id="pins-end" hidden>Chats</div>
    <div id="session-items">${rows.length
      ? kind === 'all' ? sectionsHtml(rows, activeId)
        : kind === 'flow' ? runGroupsHtml(rows, activeId) : rows.map((row) => rowHtml(row, activeId)).join('')
      : `<div class="empty tiny p-24">${tagFilter.length ? 'No chat carries these tags' : 'No chats here yet'}</div>`}</div>
    <div id="chat-search-hits"></div>`;
  // After the innerHTML above: that assignment would wipe the drag handle.
  makeResizable(listEl, { storageKey: 'orch_chat_list_w', min: 220, max: 560 });

  const itemsEl = listEl.querySelector('#session-items');
  const items = () => [...itemsEl.querySelectorAll('[data-row]')];
  // Neither hidden by the search nor inside something folded.
  const inSightRow = (row) => row.getClientRects().length > 0;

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
    // A search looks into the folded parts too; they fold back once it is cleared.
    listEl.classList.toggle('searching', Boolean(listEl.querySelector('[data-list-filter="chats"]').value.trim()));
    listEl.querySelectorAll('[data-run-group], [data-chat-section]').forEach((group) => {
      const inside = [...group.querySelectorAll('[data-row]')];
      group.hidden = inside.length > 0 && inside.every((row) => row.hidden);
    });
  });

  // --- pinned: on top and always there ---
  const pinsEl = listEl.querySelector('#chat-pins');
  let pins = [];
  const paintPins = (next) => {
    pins = next;
    const top = pinsEl.scrollTop;
    pinsEl.innerHTML = pinsHtml(pins, activeId);
    pinsEl.hidden = !pins.length;
    listEl.querySelector('#pins-end').hidden = !pins.length || ['all', 'flow'].includes(kind);   // these have heads of their own
    pinsEl.scrollTop = top;
    refilter?.();
    const head = pinsEl.querySelector('#pins-toggle');
    if (!head) return;
    head.onclick = () => {
      const on = !pinsFolded();
      try { localStorage.setItem(PINS_FOLD_KEY, on ? '1' : '0'); } catch { /* not remembered */ }
      paintPins(pins);
      pinsEl.querySelector('#pins-toggle').focus();
    };
    head.onkeydown = (event) => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); head.onclick(); }
    };
    pinsEl.querySelectorAll('[data-pin]').forEach((item) => {
      item.onclick = (event) => {
        if (event.target.closest('button')) return;
        const pin = pins.find((p) => p.id === item.dataset.pin);
        if (isMessage(pin) && pin.parent_id === activeId && list.openMessage) list.openMessage(pin.id);
        else ctx.navigate(markHref(pin));
      };
    });
  };
  paintPins(firstPins);
  marksChanged = async (change) => {
    if (ctx.stale || !listEl.isConnected) return;
    if ('archived' in change) { reload(); return; }
    const next = await fetchPins();
    if (!ctx.stale && listEl.isConnected) paintPins(next);
  };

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
  const archiveBtn = listEl.querySelector('#pick-archive');
  const paint = () => {
    items().forEach((row) => {
      const on = picked.has(row.dataset.row);
      row.classList.toggle('picked', on);
      row.querySelector('.pick').checked = on;
    });
    deleteBtn.textContent = `Delete (${picked.size})`;
    deleteBtn.disabled = !picked.size;
    archiveBtn.disabled = !picked.size;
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
    items().filter(inSightRow).forEach((row) => picked.add(row.dataset.row));
    paint();
  };
  items().forEach((item) => {
    item.onclick = (event) => {
      if (event.target.closest('button')) return;              // the pin
      const id = item.dataset.row;
      if (!picking) { ctx.navigate(hashOf(byId[id])); return; }
      const listed = items().filter(inSightRow);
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
  archiveBtn.onclick = async () => {
    archiveBtn.disabled = true;
    const ids = [...picked];
    for (const [mark, type] of [['session', 'session'], ['chat', 'pchat']]) {
      const some = ids.filter((id) => byId[id]?.type === type);
      if (some.length) await setMarks(mark, some, { archived: true });
    }
    if (listEl.isConnected) paint();
  };
  deleteBtn.onclick = async () => {
    const ids = [...picked];
    const unseen = items().filter((row) => !inSightRow(row) && picked.has(row.dataset.row)).length;
    const of = (type) => ids.filter((id) => byId[id]?.type === type);
    // Only agent chats (sessions) carry disk artefacts; model chats have no
    // impact endpoint, so the aggregated dialog covers the session ids only.
    const sessionIds = of('session');
    const { confirmed, purge } = await confirmDeleteWithImpact({
      message: `Delete ${ids.length} ${ids.length === 1 ? 'chat' : 'chats'} for good? `
        + (unseen ? `${unseen} of them ${unseen === 1 ? 'is' : 'are'} not in sight now (folded or hidden by the search). ` : '')
        + 'Answers still being written are stopped.',
      fetchImpact: () => sessionIds.length
        ? api.post('/api/sessions/delete-impact', { ids: sessionIds })
        : Promise.resolve(null),
    });
    if (!confirmed) return;
    const jobs = [
      ['/api/sessions/bulk-delete', sessionIds, purge ? { purge: true } : {}],
      ['/api/provider-chats/bulk-delete', of('pchat'), {}],
    ].filter(([, list]) => list.length);
    const results = await Promise.allSettled(
      jobs.map(([url, list, extra]) => api.post(url, { ids: list, ...extra })));
    const failed = results.find((r) => r.status === 'rejected');
    if (failed) toast(failed.reason?.message || 'Could not delete the chats', 'err');
    else toast(`Deleted ${ids.length} ${ids.length === 1 ? 'chat' : 'chats'}`, 'ok');
    if (failed) { reload(); return; }
    if (ids.includes(activeId)) { ctx.navigate('#/sessions'); return; }
    // Only the list changes: the open chat, and what is typed in it, stays put.
    items().filter((row) => ids.includes(row.dataset.row)).forEach((row) => row.remove());
    itemsEl.querySelectorAll('[data-run-group], [data-chat-section]').forEach((group) => {
      const left = group.querySelectorAll('[data-row]').length;
      const count = group.querySelector('[data-section-count]');
      if (count) count.textContent = left;
      if (!left) group.remove();
    });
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

  listEl.querySelectorAll('[data-section-toggle]').forEach((head) => {
    head.onclick = () => {
      const section = head.closest('[data-chat-section]');
      const folded = section.classList.toggle('collapsed');
      head.setAttribute('aria-expanded', String(!folded));
      rememberSection(section.dataset.chatSection, folded);
    };
    head.onkeydown = (event) => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); head.onclick(); }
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
