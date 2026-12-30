// Pinned and archived: the two marks anything can carry. Every menu gets the same two
// entries from here, and one click handler for the whole app saves them. Whoever shows
// marks listens to `orch:marks` ({type, ids, pinned?, archived?}) and redraws.
import { api } from './api.js';
import { goAndPress } from './palette.js';
import { listQuery } from './context.js';
import { esc, icon, moreMenu, openMenu, toast } from './ui.js';

/** The kinds of things, in the order Pinned and Archive show them. */
export const MARK_GROUPS = [
  { key: 'messages', label: 'Messages', icon: 'chat', types: ['turn', 'message'] },
  { key: 'chats', label: 'Chats', icon: 'chat', types: ['session', 'chat'] },
  { key: 'flows', label: 'Flows', icon: 'flow', types: ['flow'] },
  { key: 'runs', label: 'Runs', icon: 'runs', types: ['run'] },
  { key: 'plans', label: 'Plans', icon: 'clock', types: ['plan'] },
  { key: 'agents', label: 'Agents', icon: 'agent', types: ['agent'] },
  { key: 'projects', label: 'Projects', icon: 'folder', types: ['project'] },
  { key: 'prompts', label: 'Prompts', icon: 'prompt', types: ['prompt'] },
  { key: 'commands', label: 'Commands', icon: 'script', types: ['command'] },
  { key: 'groups', label: 'Groups', icon: 'grid', types: ['group'] },
  { key: 'machines', label: 'Machines', icon: 'machine', types: ['machine'] },
  { key: 'envs', label: 'Environments', icon: 'env', types: ['env'] },
  { key: 'providers', label: 'Providers', icon: 'brain', types: ['provider'] },
];

export const markGroupOf = (type) => MARK_GROUPS.find((group) => group.types.includes(type));

/** Where a thing lives, when it has a page of its own. */
export function markHref({ entity_type: type, id, parent_id: parent }) {
  return {
    session: `#/sessions/${id}`, chat: `#/sessions/chats/${id}`,
    turn: `#/sessions/${parent}/${id}`, message: `#/sessions/chats/${parent}/${id}`,
    flow: `#/flows/${id}`, run: `#/runs/${id}`, plan: `#/planned/chains/${id}`, project: `#/projects/${id}`,
  }[type] || '';
}

/** Open a thing that has no page: its list, with its window already open. */
export function openMarked({ entity_type: type, id }) {
  const [route, selector] = {
    agent: ['agents', `[data-agent="${id}"] [data-act="edit"]`],
    prompt: ['prompts', `[data-prompt="${id}"] [data-act="edit"]`],
    command: ['commands', `[data-command="${id}"] [data-act="edit"]`],
    group: ['groups', `[data-group="${id}"] [data-act="rename"]`],
    provider: ['providers', `[data-edit="${id}"]`],
    machine: ['machines', `[data-info="${id}"]`],
    env: ['envs', `[data-edit-set="${id}"]`],
  }[type] || [];
  if (route) goAndPress(route, selector);
}

/** What a picker offers: nothing archived, except what is in use already (`keep` ids). */
export const inSight = (rows, ...keep) => (rows || [])
  .filter((row) => !(row.archived || row.is_archived) || keep.includes(row.id));

/** Pinned things first; otherwise the order stays as it came. */
export const pinnedFirst = (rows) => [...rows.filter((row) => row.pinned), ...rows.filter((row) => !row.pinned)];

const WORDS = { pinned: ['Pin', 'Unpin', 'pin'], archived: ['Archive', 'Unarchive', 'archive'] };
const markAttrs = (which, type, id, on) =>
  `data-mark="${which}" data-mark-type="${type}" data-mark-id="${esc(id)}" data-mark-on="${Boolean(on)}"`;

/** The two entries for `moreMenu`; `row` is anything the API returned (`pinned`, `archived`). */
export function markItems(type, row) {
  return ['pinned', 'archived'].map((which) => ({
    label: WORDS[which][row[which] ? 1 : 0], icon: WORDS[which][2], attrs: markAttrs(which, type, row.id, row[which]),
  }));
}

/** A button that takes one mark off (or puts it on), as the rows of Pinned and Archive have. */
export const markButton = (which, type, row, { cls = 'small ghost' } = {}) =>
  `<button type="button" class="btn ${cls}" ${markAttrs(which, type, row.id, row[which])}>${WORDS[which][row[which] ? 1 : 0]}</button>`;

/** `moreMenu` of a thing: its own entries, Pin and Archive before the last (dangerous) part,
 *  and in front of it a small pin while the thing is pinned. */
export function thingMenu(type, row, items) {
  const list = items.filter(Boolean);
  const at = list.lastIndexOf('-');
  list.splice(at < 0 ? list.length : at, 0, '-', ...markItems(type, row));
  return `${row.pinned ? `<button type="button" class="btn small ghost ico-only is-pinned" ${markAttrs('pinned', type, row.id, true)}
    title="Pinned — click to unpin" aria-label="Unpin">${icon('pin', 13)}</button>` : ''}${moreMenu(list)}`;
}

/** Saves a mark on one thing or several and says how it went. */
export async function setMarks(type, ids, marks) {
  let answer;
  try {
    answer = await api.post('/api/marks', { entity_type: type, ids, ...marks });
  } catch (err) {
    toast(err.message || 'Could not save', 'err');
    return [];
  }
  const { updated, refused } = answer;
  const [which, on] = Object.entries(marks)[0];
  const done = which === 'pinned' ? (on ? 'Pinned' : 'Unpinned') : (on ? 'Archived' : 'Back from the archive');
  const count = updated.length > 1 ? ` (${updated.length})` : '';
  const where = !on ? '' : which === 'pinned' ? ' — see the pin in the top bar' : ' — see Home → Archive';
  if (refused.length) {
    toast(`${updated.length ? `${done}${count}. ` : ''}${refused.length > 1 ? `${refused.length} not archived: ` : 'Not archived: '}${refused[0].reason}`, 'err');
  } else toast(`${done}${count}${where}`, 'ok');
  if (updated.length) window.dispatchEvent(new CustomEvent('orch:marks', { detail: { type, ids: updated, ...marks } }));
  return updated;
}

// The top-bar Pinned button: the newest pins, scoped like the Pinned page.
// The last GET /api/pins answer is cached; marks and context changes drop it,
// and opening the menu always fetches fresh.
let pinsCache = null;
let pinsMenuToken = 0;

export async function getPins({ fresh = false } = {}) {
  if (!fresh && pinsCache) return pinsCache;
  const query = listQuery();
  const rows = await api.get(`/api/pins${query ? `?${query}` : ''}`);
  pinsCache = rows;
  return rows;
}

if (typeof window !== 'undefined') {
  window.addEventListener('orch:marks', () => { pinsCache = null; });
  window.addEventListener('orch:ctx', () => { pinsCache = null; });
}

/** The count pill on the top-bar pin button: hidden when there is nothing pinned. */
export async function paintPinnedCount() {
  try {
    const rows = await getPins();
    const el = document.querySelector('[data-pinned-count]');
    if (el) el.textContent = rows.length || '';
  } catch { /* offline or no token yet: the badge stays as it is */ }
}

/** The top-bar pin menu: up to 8 newest pins, then the full Pinned page. */
export async function openPinnedMenu() {
  const btn = document.getElementById('pinned-btn');
  if (!btn) return;
  const token = ++pinsMenuToken;
  let rows;
  try {
    rows = await getPins({ fresh: true });
  } catch { return; } // open nothing, keep the previous badge
  if (token !== pinsMenuToken) return; // a newer open superseded this fetch
  paintPinnedCount();
  const items = [{ header: 'Pinned' }];
  if (!rows.length) {
    items.push({ label: 'Nothing pinned yet — choose Pin in a more-menu', disabled: true });
  } else {
    rows.slice(0, 8).forEach((row) => {
      const group = markGroupOf(row.entity_type);
      const href = markHref(row);
      items.push({
        label: row.title || '—',
        icon: icon(group?.icon || 'pin', 13),
        hint: [group?.label, row.sub].filter(Boolean).join(' · '),
        onClick: () => { if (href) location.hash = href; else openMarked(row); },
      });
    });
  }
  items.push('-', {
    label: 'See all pinned', icon: icon('pin', 13), onClick: () => { location.hash = '#/pinned'; },
  });
  const box = btn.getBoundingClientRect();
  openMenu(box.right, box.bottom + 4, items, { flip: true });
}

globalThis.document?.addEventListener('click', async (event) => {
  const bulk = event.target.closest('[data-bulk-archive]');
  if (bulk) {
    const ids = JSON.parse(bulk.dataset.ids || '[]');
    if (ids.length) await setMarks(bulk.dataset.bulkArchive, ids, { archived: true });
    return;
  }
  const btn = event.target.closest('[data-mark]');
  if (!btn || btn.disabled) return;
  const { mark: which, markType: type, markId: id } = btn.dataset;
  const on = btn.dataset.markOn !== 'true';
  btn.disabled = true;
  const updated = await setMarks(type, [id], { [which]: on });
  btn.disabled = false;
  if (!updated.length) return;
  // A page that is not redrawn (an open flow, run or chat) keeps a truthful menu.
  document.querySelectorAll(`[data-mark="${which}"][data-mark-type="${type}"][data-mark-id="${CSS.escape(id)}"]`).forEach((el) => {
    if (el.classList.contains('is-pinned')) { el.remove(); return; }
    el.dataset.markOn = String(on);
    el.textContent = WORDS[which][on ? 1 : 0];
  });
});
