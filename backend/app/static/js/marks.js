// Pinned, archived and (for definitions) read-only: the marks anything can carry.
// Every menu gets the same entries from here, and one click handler for the whole
// app saves them. Whoever shows marks listens to `orch:marks`
// ({type, ids, pinned?, archived?, readonly?}) and redraws.
import { api } from './api.js';
import { goAndPress } from './palette.js';
import { listQuery } from './context.js';
import { notifyItem } from './notify-rules.js';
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

const WORDS = { pinned: ['Pin', 'Unpin', 'pin'], archived: ['Archive', 'Unarchive', 'archive'],
  readonly: ['Read-only', 'Make editable', 'lock'] };
const markAttrs = (which, type, id, on) =>
  `data-mark="${which}" data-mark-type="${type}" data-mark-id="${esc(id)}" data-mark-on="${Boolean(on)}"`;

/** The kinds whose definition can be locked read-only — the same four the API guards. */
export const READONLY_TYPES = ['agent', 'command', 'flow', 'prompt'];
export const isReadonlyType = (type) => READONLY_TYPES.includes(type);

/** The entries for `moreMenu`; `row` is anything the API returned (`pinned`, `archived`, `readonly`).
 *  Read-only sits directly above Archive, and only for the kinds that can be locked. */
export function markItems(type, row) {
  const which = ['pinned', ...(isReadonlyType(type) ? ['readonly'] : []), 'archived'];
  return which.map((w) => ({
    label: WORDS[w][row[w] ? 1 : 0], icon: WORDS[w][2], attrs: markAttrs(w, type, row.id, row[w]),
  }));
}

/** The small lock badge list rows show next to the pinned indicator. */
export const readonlyBadge = (row) => row?.readonly
  ? `<span class="badge" title="Read-only — unlock it to edit">${icon('lock', 11)} Read-only</span>` : '';

/** The lock notice a read-only form opens with; the values stay visible as a preview. */
export const readonlyNotice = (kind = 'This definition') =>
  `<div class="notice warn mb-12" data-readonly-notice>${icon('lock', 13)} ${esc(kind)} is read-only — `
  + `unlock it to edit. Choose “Make editable” in the ⋯ menu.</div>`;

/** Disable every control of an open form modal (preview only), leaving Cancel and
 *  the modal's close button working. The Save/Create action stays disabled too. */
export function lockModalForm(overlay, kind = 'This definition') {
  const body = overlay.querySelector('.body');
  if (body && !body.querySelector('[data-readonly-notice]'))
    body.insertAdjacentHTML('afterbegin', readonlyNotice(kind));
  overlay.querySelectorAll('input, select, textarea, button').forEach((el) => {
    if (el.matches('[data-modal-close]')) return;
    el.disabled = true;
  });
  // Cancel (the first action) is the way out of a preview — keep it usable.
  overlay.querySelector('[data-action="0"]')?.removeAttribute('disabled');
}

/** A button that takes one mark off (or puts it on), as the rows of Pinned and Archive have. */
export const markButton = (which, type, row, { cls = 'small ghost' } = {}) =>
  `<button type="button" class="btn ${cls}" ${markAttrs(which, type, row.id, row[which])}>${WORDS[which][row[which] ? 1 : 0]}</button>`;

// The things with their own rule of what to tell (notify-rules.js).
const TELLS = { project: 'name', flow: 'name', plan: 'name', run: 'flow_name', session: 'title' };

/** `moreMenu` of a thing: its own entries, Notifications, Pin and Archive before the last (dangerous) part,
 *  and in front of it the small pin (`pin: false` — the top bar has `pinToggle` next to
 *  the name instead). `notify: false`: the page has its own way to them. */
export function thingMenu(type, row, items, { pin = true, notify = true } = {}) {
  const list = items.filter(Boolean);
  const at = list.lastIndexOf('-');
  list.splice(at < 0 ? list.length : at, 0, '-',
    ...(notify && type in TELLS ? [notifyItem(type, row.id, row[TELLS[type]] || '')] : []), ...markItems(type, row));
  return `${pin ? smallPin(type, row) : ''}${moreMenu(list)}`;
}

const pinHint = (on) => (on ? 'Pinned — click to unpin' : 'Pin');

/** The pin next to the name of an open thing: always there, filled while it is pinned. */
export const pinToggle = (type, row, { cls = '', size = 14 } = {}) =>
  `<button type="button" class="btn ghost ico-only pin-toggle${cls ? ` ${cls}` : ''}${row.pinned ? ' is-pinned' : ''}" ${markAttrs('pinned', type, row.id, row.pinned)}
    title="${pinHint(row.pinned)}" aria-label="Pin" aria-pressed="${Boolean(row.pinned)}">${icon('pin', size)}</button>`;

/** The same pin on a tile, in a table and in the list of chats. */
export const smallPin = (type, row) => pinToggle(type, row, { cls: 'small', size: 13 });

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
  const done = which === 'pinned' ? (on ? 'Pinned' : 'Unpinned')
    : which === 'readonly' ? (on ? 'Made read-only' : 'Made editable')
    : (on ? 'Archived' : 'Back from the archive');
  const count = updated.length > 1 ? ` (${updated.length})` : '';
  const where = !on ? '' : which === 'pinned' ? ' — see Pinned in the top bar'
    : which === 'archived' ? ' — see Home → Archive' : '';
  const refusedWhat = which === 'pinned' ? 'not pinned' : which === 'readonly' ? 'not changed' : 'not archived';
  if (refused.length) {
    toast(`${updated.length ? `${done}${count}. ` : ''}${refused.length > 1 ? `${refused.length} ${refusedWhat}: ` : `${refusedWhat[0].toUpperCase()}${refusedWhat.slice(1)}: `}${refused[0].reason}`, 'err');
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
    items.push({ label: 'Nothing pinned yet — click the pin of anything', disabled: true });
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
  // Read-only locks the surface the user is standing on (an open form or flow
  // editor, a list) — reload so every control picks the new state up at once.
  // The hash keeps them on the same page; toggling back works the same way.
  if (which === 'readonly') { location.reload(); return; }
  // A page that is not redrawn (an open flow, run or chat) keeps a truthful menu.
  document.querySelectorAll(`[data-mark="${which}"][data-mark-type="${type}"][data-mark-id="${CSS.escape(id)}"]`).forEach((el) => {
    el.dataset.markOn = String(on);
    if (el.classList.contains('pin-toggle')) {
      el.classList.toggle('is-pinned', on);
      el.title = pinHint(on);
      el.setAttribute('aria-pressed', String(on));
      return;
    }
    el.textContent = WORDS[which][on ? 1 : 0];
  });
});
