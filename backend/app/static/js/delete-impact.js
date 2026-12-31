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
import { confirmAction, esc, modal } from './ui.js';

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

function section(title, rows) {
  if (!rows.length) return '';
  return `<section><h3>${esc(title)} (${rows.length})</h3><ul class="m-0">${rows.join('')}</ul></section>`;
}

function impactBody(message, impact) {
  const kept = (entry) => entry.skipped ? ' — kept (still used by another run)' : '';
  const worktrees = (impact.worktrees || []).map((w) => {
    const meta = [w.branch, w.repo].filter(Boolean).join(' · ');
    return `<li><code>${esc(w.path)}</code>${meta ? ` <span class="small">${esc(meta)}</span>` : ''}`
      + (w.exists === false ? ' <span class="small">(already gone)</span>' : '') + kept(w) + '</li>';
  });
  const branches = (impact.branches || []).map((b) => {
    const note = b.skipped ? kept(b) : (!b.deletable ? ' — kept (not an agent/flow/node/plan branch)' : '');
    return `<li><code>${esc(b.name)}</code>${b.repo ? ` <span class="small">${esc(b.repo)}</span>` : ''}${note}</li>`;
  });
  const files = (impact.files || []).map((f) =>
    `<li><code>${esc(f.path)}</code>${f.exists === false ? ' <span class="small">(already gone)</span>' : ''}</li>`);
  const conflicts = (impact.merge_conflicts || []).map((c) => {
    const label = c.branch || c.agent_branch || c.target || 'merge conflict';
    const files = (c.files || []).length ? ` — ${(c.files || []).length} file(s)` : '';
    return `<li>${esc(label)}${esc(files)}${c.pending_merge ? ' (merge pending)' : ''}</li>`;
  });
  const warnings = (impact.warnings || []).map((w) => `<li>${esc(w)}</li>`);
  return `<p class="m-0">${esc(message)}</p>`
    + section('Worktrees', worktrees) + section('Branches', branches)
    + section('Files', files) + section('Merge conflicts', conflicts)
    + section('Warnings', warnings)
    + `<label class="row" style="gap:8px;align-items:flex-start;margin-top:12px">
         <input type="checkbox" id="purge-artifacts">
         <span><strong>Also delete disk artefacts</strong> — worktrees, branches and files
         listed above. Unchecked (the default): only the record is removed and the
         artefacts are kept. Artefacts marked “kept” stay either way.</span>
       </label>`;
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
