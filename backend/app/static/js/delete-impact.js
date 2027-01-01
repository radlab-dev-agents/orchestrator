// Delete-impact dialog for manual deletes (flows, runs, chats).
//
// The backend's `delete-impact` endpoints report the disk artefacts a delete
// would leave behind (worktrees, branches, files, merge conflicts) before
// anything is removed. With no artefacts the caller keeps its plain
// `confirmAction`; with artefacts one dialog lists them and offers an
// opt-in purge checkbox, starting unchecked — matching the backend's
// default (`purge` off, the record goes, artefacts stay). The purge flag
// only reaches the DELETE / bulk-delete call when the box is checked.

import { api } from './api.js';
import { confirmAction, esc, icon, modal } from './ui.js';

// The shape every `delete-impact` endpoint returns (services/run_cleanup.py):
// { worktrees: [{path, branch, repo, skipped, exists, shared_with, …}],
//   branches: [{name, repo, deletable, skipped, shared_with, …}],
//   files: [{path, exists, …}], merge_conflicts: [{branch, files, …}],
//   shared_with: [], warnings: [], skipped: [], … }
export function hasArtefacts(impact) {
  if (!impact || typeof impact !== 'object') return false;
  return ['worktrees', 'branches', 'files', 'merge_conflicts']
    .some((key) => Array.isArray(impact[key]) && impact[key].length > 0);
}

function union(cur, extra) {
  for (const value of extra || []) if (!cur.includes(value)) cur.push(value);
}

function mergeBy(items, key, into) {
  for (const entry of items || []) {
    const id = entry[key];
    if (!id) continue;
    const cur = into.get(id);
    if (!cur) { into.set(id, { ...entry }); continue; }
    cur.skipped = cur.skipped || !!entry.skipped;
    for (const field of ['sources', 'owners', 'shared_with']) union(cur[field] ??= [], entry[field]);
  }
}

/** Merge several impacts (bulk deletes) into one, de-duplicated by path/name. */
export function mergeImpacts(impacts) {
  const merged = { worktrees: [], branches: [], files: [], merge_conflicts: [],
                   shared_with: [], warnings: [], skipped: [] };
  const worktrees = new Map(), branches = new Map();
  const filePaths = new Set();
  for (const impact of impacts.filter(Boolean)) {
    mergeBy(impact.worktrees, 'path', worktrees);
    mergeBy(impact.branches, 'name', branches);
    for (const file of impact.files || []) {
      if (file.path && !filePaths.has(file.path)) { filePaths.add(file.path); merged.files.push(file); }
    }
    for (const conflict of impact.merge_conflicts || []) {
      if (!merged.merge_conflicts.includes(conflict)) merged.merge_conflicts.push(conflict);
    }
    union(merged.shared_with, impact.shared_with);
    union(merged.warnings, impact.warnings);
    union(merged.skipped, impact.skipped);
  }
  merged.worktrees = [...worktrees.values()];
  merged.branches = [...branches.values()];
  return merged;
}

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** What ticking the box really removes: not what is kept, nor what is already gone. */
export function removable(impact) {
  const count = (key, test) => (impact?.[key] || []).filter(test).length;
  return {
    worktrees: count('worktrees', (w) => !w.skipped && w.exists !== false),
    branches: count('branches', (b) => !b.skipped && b.deletable !== false),
    files: count('files', (f) => f.exists !== false),
  };
}

function removableText({ worktrees, branches, files }) {
  return [worktrees && plural(worktrees, 'worktree'), branches && plural(branches, 'branch', 'branches'),
    files && plural(files, 'file')].filter(Boolean).join(', ');
}

/** One line of a list: the name, where it is, and why it stays (if it does). */
function row({ name, where = '', title = '', badge = '', why = '' }) {
  return `<li title="${esc(title || name)}">
    <span class="impact-name">${esc(name)}</span>
    <span class="impact-where">${esc(where)}</span>
    ${badge ? `<span class="badge${badge === 'kept' ? ' warn' : ''}" title="${esc(why)}">${esc(badge)}</span>` : ''}
  </li>`;
}

function pathRow(path, extra = {}) {
  const clean = String(path || '').replace(/\/+$/, '');
  const cut = clean.lastIndexOf('/');
  return row({ name: clean.slice(cut + 1), where: cut > 0 ? clean.slice(0, cut) : '', title: path, ...extra });
}

const OPEN_UP_TO = 5;      // a longer list starts folded: its header says how many there are

function section(title, glyph, rows, { warn = false } = {}) {
  if (!rows.length) return '';
  return `<details class="impact-group${warn ? ' warn' : ''}"${rows.length <= OPEN_UP_TO ? ' open' : ''}>
    <summary>${icon(glyph, 14)}<span>${esc(title)}</span><span class="impact-count">${rows.length}</span></summary>
    <ul>${rows.join('')}</ul>
  </details>`;
}

const GONE = { badge: 'already gone', why: 'No longer on the disk' };
const SHARED = { badge: 'kept', why: 'Still used by another run or message' };

export function impactBody(message, impact) {
  const worktrees = (impact.worktrees || []).map((w) =>
    pathRow(w.path, w.skipped ? SHARED : (w.exists === false ? GONE : {})));
  const branches = (impact.branches || []).map((b) => row({
    name: b.name, where: b.repo || '', title: [b.name, b.repo].filter(Boolean).join('\n'),
    ...(b.skipped ? SHARED
      : (b.deletable === false ? { badge: 'kept', why: 'Not a branch made by the app' } : {})),
  }));
  const files = (impact.files || []).map((f) => pathRow(f.path, f.exists === false ? GONE : {}));
  const conflicts = (impact.merge_conflicts || []).map((c) => row({
    name: c.branch || c.agent_branch || c.target || 'merge conflict',
    where: (c.files || []).length ? plural(c.files.length, 'file') : '',
    title: (c.files || []).join('\n'),
    badge: c.pending_merge ? 'merge pending' : '',
  }));
  const warnings = (impact.warnings || []).map((w) => `<li class="impact-text">${esc(w)}</li>`);
  const removed = removableText(removable(impact));
  // The list scrolls on its own, so the choice under it is always in sight.
  return `<div class="impact">
    <p class="m-0">${esc(message)}</p>
    <div class="impact-list" tabindex="0" role="group" aria-label="Left on the disk">
      ${section('Worktrees', 'folder', worktrees)}${section('Branches', 'branch', branches)}
      ${section('Files', 'file', files)}${section('Merge conflicts', 'git', conflicts)}
      ${section('Warnings', 'warning', warnings, { warn: true })}
    </div>
    ${removed ? `<label class="impact-purge">
      <input type="checkbox" id="purge-artifacts">
      <span><b>Also delete from the disk: ${esc(removed)}</b>
        <small>This cannot be undone. Unticked, they stay where they are.</small></span>
    </label>` : '<p class="m-0 small faint">Nothing of this can be deleted from the disk here.</p>'}
  </div>`;
}

function impactDialog(message, impact, okLabel) {
  return new Promise((resolve) => {
    let decided = false;
    const settle = (value) => {
      if (decided) return;
      decided = true;
      resolve(value);
    };
    modal({
      title: `${okLabel}?`,
      body: impactBody(message, impact),
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => settle({ confirmed: false, purge: false }) },
        {
          label: okLabel, kind: 'danger',
          onClick: (overlay) => settle({
            confirmed: true,
            purge: !!overlay.querySelector('#purge-artifacts')?.checked,
          }),
        },
      ],
      onClose: () => settle({ confirmed: false, purge: false }),
      onMount: (overlay) => {
        // The button says what it is about to do.
        const box = overlay.querySelector('#purge-artifacts');
        const ok = overlay.querySelector('[data-action="1"]');
        box?.addEventListener('change', () => {
          ok.textContent = box.checked ? `${okLabel} with disk data` : okLabel;
        });
      },
    });
  });
}

/**
 * Confirm a delete, upgrading to the impact dialog when artefacts exist.
 * `fetchImpact` fetches (and, for bulk deletes, aggregates) the impact;
 * on fetch failure or with no artefacts the old single confirm is used.
 * Resolves `{ confirmed, purge }` — `purge` is only true when the user
 * ticked the dialog's checkbox.
 */
export async function confirmDeleteWithImpact({ message, okLabel = 'Delete', fetchImpact }) {
  let impact = null;
  try { impact = await fetchImpact(); } catch { impact = null; }
  if (!hasArtefacts(impact)) {
    return { confirmed: await confirmAction(message, okLabel), purge: false };
  }
  return impactDialog(message, impact, okLabel);
}

/** Fetch impacts for many ids and merge them into a single dialog's worth. */
export async function fetchBulkDeleteImpact(urlForId, ids) {
  const results = await Promise.allSettled(ids.map((id) => api.get(urlForId(id))));
  const impacts = results.filter((r) => r.status === 'fulfilled').map((r) => r.value);
  if (!impacts.length) throw new Error('delete-impact unavailable');
  return mergeImpacts(impacts);
}

/** `?purge=true` when the dialog's checkbox was checked, else ''. */
export const purgeQuery = (purge) => (purge ? '?purge=true' : '');
