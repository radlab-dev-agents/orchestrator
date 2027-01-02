// Merge conflict resolver: a 3-way workbench (Ours | » | Result | « | Theirs)
// for finishing a merge that stopped on conflicts (MERGE_HEAD).
//
// Left: every file the merge touches (conflict, resolved, auto-merged) with
// incoming commits. Right: aligned 3-way diff with base comparison, intra-line
// word diff highlights, non-conflicting change highlighting (never folded),
// directional transfer arrows (» / «) preserving insertion order, result line
// reordering/removal, inline hunk editing, Undo/Redo, and a conflict overview
// ruler. Auto-merged and resolved files open a read-only side-by-side diff.
// Confirmations stay inside the window (a second modal would close this one).
import { api, streamChat } from '../api.js';
import { helperFeature, loadHelper, showWorking } from '../helper.js';
import { md } from '../md.js';
import { closeModal, esc, helpLink, icon, modal, toast } from '../ui.js';
import {
  buildFileModel, buildResult, buildSideBySideDiff, clonePicks, countHunks,
  describePick, hunkResult, hunkResultSources, isDecided, lineDiff,
  moveResultLine, parseHunks, pickFor, pickForLines, removeResultLine, setManualHunk,
  toggleLine, toggleSide,
} from './merge-model.js';

const FOLD_OVER = 10; // truly unchanged runs longer than this fold
const FOLD_KEEP = 3;  // unchanged lines kept visible at each end
const MAX_UNDO = 60;
const STATUS_ORDER = { conflict: 0, resolved: 1, auto: 2 };

const STATE_LABEL = {
  open: 'Open',
  ours: 'Taken from ours',
  theirs: 'Taken from theirs',
  both: 'Both (ours + theirs)',
  'both-reverse': 'Both (theirs + ours)',
  base: 'Reverted to base',
  none: 'Dropped on purpose',
  manual: 'Edited inline',
  custom: 'Custom selection',
};

const SVG = {
  max: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>',
  min: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/></svg>',
  undo: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>',
  redo: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 14 20 9 15 4"/><path d="M4 20v-7a4 4 0 0 1 4-4h12"/></svg>',
  wrap: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M3 12h15a3 3 0 0 1 0 6h-4"/><polyline points="16 16 14 18 16 20"/><path d="M3 18h7"/></svg>',
  edit: '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>',
};

const basename = (path) => path.split('/').pop();
const dirname = (path) => (path.includes('/') ? path.slice(0, path.lastIndexOf('/') + 1) : '');
const stripCR = (text) => String(text ?? '').replace(/\r$/, '');

function fmtBytes(bytes) {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return 'unknown size';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

/** Escape code text (preserving indentation), optionally wrapping changed tokens in <mark>. */
function renderCode(text, parts = null, markCls = '') {
  if (text === null || text === undefined) return '';
  if (parts && parts.length) {
    return parts.map((p) => (p.changed
      ? `<mark class="mr-wd ${markCls}">${esc(stripCR(p.text))}</mark>`
      : esc(stripCR(p.text)))).join('');
  }
  const clean = stripCR(text);
  return clean ? esc(clean) : ' ';
}

/** Render a plain code cell with line number and optional word diff. */
function codeCell(lineNo, text, { cls = '', parts = null, markCls = '' } = {}) {
  const num = lineNo !== null && lineNo !== undefined ? lineNo : '';
  return `<div class="mr-cell${cls ? ` ${cls}` : ''}">
    <span class="mr-no">${num}</span>
    <span class="mr-code">${renderCode(text, parts, markCls)}</span>
  </div>`;
}

function emptyCell(cls = '') {
  return `<div class="mr-cell is-gap${cls ? ` ${cls}` : ''}"><span class="mr-no"></span><span class="mr-code"></span></div>`;
}

/** Opens the resolver for a plan, a flow run, or one node of a flow run
 *  that is waiting on a merge. `node` needs `nodeId` as well as the run id. */
export async function openMergeResolver({ kind, id, nodeId, onDone }) {
  const base = kind === 'plan' ? `/api/plan-runs/${id}/merge-conflict`
    : kind === 'node' ? `/api/flow-runs/${id}/nodes/${nodeId}/merge-conflict`
    : `/api/flow-runs/${id}/merge-conflict`;
  let state;
  try {
    [state] = await Promise.all([api.get(base), loadHelper()]);
  } catch (err) {
    toast(err.message || 'No open merge conflict', 'err');
    return;
  }
  if (!state.files?.length) {
    toast('Nothing to resolve — the merge is already finished', 'ok');
    onDone?.();
    return;
  }
  const helperOn = helperFeature('merge_helper');

  const S = {
    branch: '', target: '', entries: [], versions: {}, models: {},
    fileDiffs: {}, diffTab: 'result', loadingDiff: null,
    selected: null, filter: 'all',
    picks: {}, manual: {}, undo: {}, redo: {},
    notes: {},        // path -> conflict -> what the Helper said about it: { text, ask }
    outs: {},         // path -> the Helper's words under the file: { text, markdown }
    editHunk: null, editDraft: '',
    folded: {}, focus: null, currentHunk: null,
    showBase: true, wrap: true, maximized: false,
    message: '', instruction: '', helperOpen: true,
    busy: false, work: null, stop: null, confirm: null, resetScroll: false,
  };
  let root = null;
  let modalEl = null;
  let maxBtn = null;

  const isTextConflict = (e) => e && e.status === 'conflict' && !e.binary && !e.ours_missing && !e.theirs_missing;

  const load = (st) => {
    S.branch = st.branch || '';
    S.target = st.target || '';
    S.entries = [...(st.entries || [])].sort((a, b) =>
      (STATUS_ORDER[a.status] ?? 9) - (STATUS_ORDER[b.status] ?? 9) || a.path.localeCompare(b.path));
    S.versions = Object.fromEntries((st.versions || []).map((v) => [v.path, v]));
    S.models = {};
    S.fileDiffs = {};
    const conflicted = new Set(S.entries.filter((e) => e.status === 'conflict').map((e) => e.path));
    for (const store of [S.picks, S.manual, S.undo, S.redo, S.notes, S.outs]) {
      for (const path of Object.keys(store)) if (!conflicted.has(path)) delete store[path];
    }
    if (!S.message) S.message = `Merge branch '${S.branch}' into ${S.target || 'main'}`;
    if (!S.entries.some((e) => e.path === S.selected)) {
      const pick = S.entries.find(isTextConflict)
        || S.entries.find((e) => e.status === 'conflict')
        || S.entries[0];
      S.selected = pick ? pick.path : null;
    }
  };
  const refresh = async () => load(await api.get(base));

  const modelOf = (path) => {
    if (!S.versions[path]) return { blocks: [], hunkCount: 0, oursStat: { added: 0, removed: 0 }, theirsStat: { added: 0, removed: 0 } };
    if (!S.models[path]) S.models[path] = buildFileModel(S.versions[path]);
    return S.models[path];
  };
  const blocksOf = (path) => (S.versions[path] ? parseHunks(S.versions[path].current || '') : []);
  const conflictBlocksOf = (path) => modelOf(path).blocks.filter((b) => b.type === 'conflict');
  const picksOf = (path) => (S.picks[path] ||= {});
  const conflictsLeft = () => S.entries.filter((e) => e.status === 'conflict').length;
  const selectedEntry = () => S.entries.find((e) => e.path === S.selected) || null;

  // ----- undo / redo ------------------------------------------------------

  const snapshot = (path) => ({
    picks: clonePicks(S.picks[path] || {}),
    manual: S.manual[path] !== undefined ? S.manual[path] : null,
    notes: { ...S.notes[path] },
  });

  const pushUndo = (path) => {
    const stack = (S.undo[path] ||= []);
    stack.push(snapshot(path));
    if (stack.length > MAX_UNDO) stack.shift();
    S.redo[path] = [];
  };

  const applySnapshot = (path, snap) => {
    S.picks[path] = clonePicks(snap.picks);
    S.notes[path] = { ...snap.notes };
    if (snap.manual === null) delete S.manual[path];
    else S.manual[path] = snap.manual;
    S.editHunk = null;
  };

  const doUndo = () => {
    const path = S.selected;
    const stack = S.undo[path];
    if (!stack?.length) return;
    (S.redo[path] ||= []).push(snapshot(path));
    applySnapshot(path, stack.pop());
    redraw();
  };

  const doRedo = () => {
    const path = S.selected;
    const stack = S.redo[path];
    if (!stack?.length) return;
    (S.undo[path] ||= []).push(snapshot(path));
    applySnapshot(path, stack.pop());
    redraw();
  };

  const fileProgress = (path) => {
    const hunks = countHunks(blocksOf(path));
    if (S.manual[path] != null) return { hunks, decided: hunks };
    const picks = S.picks[path] || {};
    let decided = 0;
    for (let i = 0; i < hunks; i += 1) if (isDecided(picks[i])) decided += 1;
    return { hunks, decided };
  };

  const nextConflictAfter = (path) => {
    const list = S.entries.filter((e) => e.status === 'conflict').map((e) => e.path);
    if (!list.length) return path;
    const at = list.indexOf(path);
    return list[(at + 1) % list.length] ?? list[0];
  };

  /** Load read-only diff versions for auto-merged or resolved files on demand. */
  const ensureFileDiff = async (path) => {
    const entry = S.entries.find((e) => e.path === path);
    if (!entry || entry.status === 'conflict') return;
    if (S.fileDiffs[path] || S.loadingDiff === path) return;
    S.loadingDiff = path;
    try {
      const data = await api.get(`${base}/diff?path=${encodeURIComponent(path)}`);
      S.fileDiffs[path] = data;
    } catch (err) {
      S.fileDiffs[path] = { error: err.message || 'Could not load file diff' };
    } finally {
      if (S.loadingDiff === path) S.loadingDiff = null;
      if (S.selected === path) redraw();
    }
  };

  // ----- rendering --------------------------------------------------------

  const headerHtml = () => {
    const files = S.entries.filter((e) => e.status !== 'auto');
    const resolved = files.filter((e) => e.status === 'resolved').length;
    const pct = files.length ? Math.round((resolved / files.length) * 100) : 100;
    const openFiles = S.entries.filter((e) => e.status === 'conflict');
    const hunks = openFiles.reduce((sum, e) => sum + fileProgress(e.path).hunks, 0);
    const decided = openFiles.reduce((sum, e) => sum + fileProgress(e.path).decided, 0);
    const entry = selectedEntry();
    const canUndo = Boolean(entry && isTextConflict(entry) && S.undo[entry.path]?.length);
    const canRedo = Boolean(entry && isTextConflict(entry) && S.redo[entry.path]?.length);
    return `<div class="mr-top">
      <div class="mr-route">
        <span class="mr-route-ico">${icon('branch', 14)}</span>
        <span class="mono mr-branch mr-br-theirs" title="Incoming run branch: ${esc(S.branch)}">${esc(S.branch)}</span>
        <span class="mr-arrow">→</span>
        <span class="mono mr-branch mr-br-ours" title="Target branch: ${esc(S.target)}">${esc(S.target)}</span>
      </div>
      <div class="mr-progress" title="${resolved} of ${files.length} conflicted files resolved">
        <div class="mr-bar"><span style="width:${pct}%"></span></div>
        <span class="tiny mr-prog-txt">${resolved} of ${files.length} files · ${decided}/${hunks} conflicts decided</span>
      </div>
      <div class="mr-top-tools">
        <div class="mr-tool-grp" role="group" aria-label="History">
          <button class="btn tiny ghost" data-act="undo" ${canUndo ? '' : 'disabled'} title="Undo (Ctrl+Z)">${SVG.undo}</button>
          <button class="btn tiny ghost" data-act="redo" ${canRedo ? '' : 'disabled'} title="Redo (Ctrl+Y)">${SVG.redo}</button>
        </div>
        <div class="mr-tool-grp" role="group" aria-label="View options">
          <button class="btn tiny ghost${S.showBase ? ' on' : ''}" data-act="toggle-base" title="Show or hide common ancestor (Base) inside conflicts">Base</button>
          <button class="btn tiny ghost${S.wrap ? ' on' : ''}" data-act="toggle-wrap" title="Toggle line wrapping">${SVG.wrap} Wrap</button>
        </div>
        <div class="mr-tool-grp" role="group" aria-label="Navigate conflicts">
          <button class="btn tiny ghost" data-act="prev" title="Previous open conflict (Shift+F7)">← Prev</button>
          <button class="btn tiny ghost" data-act="next" title="Next open conflict (F7)">Next →</button>
        </div>
      </div>
    </div>`;
  };

  const filesHtml = () => {
    const conflictCount = S.entries.filter((e) => e.status === 'conflict').length;
    const rows = S.entries
      .filter((e) => S.filter === 'all' || e.status === 'conflict')
      .map((e) => {
        let meta = '';
        let readyCls = '';
        if (e.status === 'conflict') {
          if (e.binary) meta = 'binary conflict';
          else if (e.ours_missing) meta = 'deleted on target';
          else if (e.theirs_missing) meta = 'deleted on run';
          else {
            const { hunks, decided } = fileProgress(e.path);
            meta = decided === hunks && hunks > 0 ? `${decided}/${hunks} ready — save` : `${decided}/${hunks} decided`;
            if (decided === hunks && hunks > 0) readyCls = ' is-ready';
          }
        } else if (e.status === 'resolved') meta = 'resolved & staged';
        else meta = 'auto-merged';
        const label = { conflict: 'conflict', resolved: 'resolved', auto: 'auto-merged' }[e.status];
        const chgTitle = e.change === 'A' ? 'Added' : e.change === 'D' ? 'Deleted' : 'Modified';
        return `<li class="mr-row s-${e.status}${readyCls}${e.path === S.selected ? ' active' : ''}"
            data-select="${esc(e.path)}" title="${esc(e.path)} — ${label}">
          <span class="mr-dot" aria-hidden="true"></span>
          <span class="mr-name"><span class="mr-dir">${esc(dirname(e.path))}</span>${esc(basename(e.path))}</span>
          <span class="mr-chg chg-${esc(e.change)}" title="${chgTitle} on the run branch">${esc(e.change)}</span>
          <span class="mr-meta">${esc(meta)}</span>
        </li>`;
      }).join('');
    const selected = selectedEntry();
    const commits = selected?.commits || [];
    return `<aside class="mr-files">
      <div class="mr-pane-head">
        <span>Files</span>
        <span class="mr-seg">
          <button class="${S.filter === 'all' ? 'on' : ''}" data-filter="all">All (${S.entries.length})</button>
          <button class="${S.filter === 'conflicts' ? 'on' : ''}" data-filter="conflicts">Conflicts (${conflictCount})</button>
        </span>
      </div>
      <ul class="mr-files-list">${rows || '<li class="mr-empty">No files match this filter.</li>'}</ul>
      <div class="mr-pane-head">
        <span class="mr-pane-sub" title="${selected ? esc(selected.path) : ''}">Commits${selected ? ` · ${esc(basename(selected.path))}` : ''}</span>
        <span class="faint tiny">${commits.length}</span>
      </div>
      <ol class="mr-commits">${commits.length ? commits.map((c) => `
        <li>
          <span class="mono mr-sha">${esc(c.sha)}</span>
          <span class="mr-subject" title="${esc(c.subject)}">${esc(c.subject)}</span>
          <span class="faint tiny">${esc(c.author)} · ${esc(c.date)}</span>
        </li>`).join('')
        : '<li class="mr-empty">No incoming commits touch this file.</li>'}</ol>
    </aside>`;
  };

  /** Render an aligned unchanged line across all 5 grid tracks. */
  const renderEqRow = (item, resultNo) => `<div class="mr-grid-row is-eq">
    ${codeCell(item.oursNo, item.oursText ?? item.text)}
    <div class="mr-gut"></div>
    ${codeCell(resultNo, item.text)}
    <div class="mr-gut"></div>
    ${codeCell(item.theirsNo, item.theirsText ?? item.text)}
  </div>`;

  /** Render a non-conflicting auto-merged change run (NEVER folded!). */
  const renderAutoRun = (run, startResultNo) => {
    const label = run.origin === 'ours'
      ? `Auto-merged from ours (${esc(S.target)})`
      : run.origin === 'theirs'
        ? `Auto-merged from theirs (${esc(S.branch)})`
        : 'Changed identically on both branches';
    const rows = run.lines.map((item, idx) => {
      const rNo = startResultNo + idx;
      const oCls = run.origin === 'ours' ? 'is-ours-chg' : run.origin === 'both' ? 'is-both-chg' : '';
      const tCls = run.origin === 'theirs' ? 'is-theirs-chg' : run.origin === 'both' ? 'is-both-chg' : '';
      const rCls = run.origin === 'ours' ? 'res-from-ours' : run.origin === 'theirs' ? 'res-from-theirs' : 'res-from-both';
      return `<div class="mr-grid-row is-auto auto-${run.origin}">
        ${codeCell(item.oursNo, item.oursText ?? (run.origin === 'theirs' ? null : item.text), { cls: oCls, parts: item.oursParts, markCls: 'wd-ours' })}
        <div class="mr-gut is-auto-gut">${run.origin === 'ours' ? '<span class="mr-auto-mark m-ours" title="Already applied from ours">»</span>' : ''}</div>
        ${codeCell(rNo, item.text, { cls: rCls, parts: item.resultParts, markCls: run.origin === 'ours' ? 'wd-ours' : 'wd-theirs' })}
        <div class="mr-gut is-auto-gut">${run.origin === 'theirs' ? '<span class="mr-auto-mark m-theirs" title="Already applied from theirs">«</span>' : ''}</div>
        ${codeCell(item.theirsNo, item.theirsText ?? (run.origin === 'ours' ? null : item.text), { cls: tCls, parts: item.theirsParts, markCls: 'wd-theirs' })}
      </div>`;
    }).join('');
    return `<div class="mr-auto-run auto-${run.origin}" data-map="auto-${run.origin}">
      <div class="mr-auto-tag">${label}</div>
      ${rows}
    </div>`;
  };

  /** Render one plain-text block: truly unchanged runs fold; auto-changes stay visible. */
  const renderTextBlock = (path, block, startResultNo) => {
    let rNo = startResultNo;
    return block.runs.map((run, ri) => {
      if (run.isChange) {
        const html = renderAutoRun(run, rNo);
        rNo += run.lines.length;
        return html;
      }
      const key = `${path}#${block.blockIdx}#${ri}`;
      const long = run.lines.length > FOLD_OVER;
      const expanded = Boolean(S.folded[key]);
      const baseNo = rNo;
      rNo += run.lines.length;
      if (!long || expanded) {
        return `<div class="mr-plain">
          ${long ? `<button class="mr-fold" data-fold="${esc(key)}">▴ Fold ${run.lines.length} unchanged lines</button>` : ''}
          ${run.lines.map((item, i) => renderEqRow(item, baseNo + i)).join('')}
        </div>`;
      }
      const head = run.lines.slice(0, FOLD_KEEP);
      const tail = run.lines.slice(-FOLD_KEEP);
      const hidden = run.lines.length - FOLD_KEEP * 2;
      const tailStart = baseNo + run.lines.length - FOLD_KEEP;
      return `<div class="mr-plain">
        ${head.map((item, i) => renderEqRow(item, baseNo + i)).join('')}
        <button class="mr-fold" data-fold="${esc(key)}">⋯ ${hidden} unchanged lines — click to expand</button>
        ${tail.map((item, i) => renderEqRow(item, tailStart + i)).join('')}
      </div>`;
    }).join('');
  };

  /** Render the aligned ours side cell for one row inside a conflict hunk. */
  const hunkSideCell = (side, lineNo, idx, text, parts, vsBase, picked) => {
    if (idx === null || text === null || text === undefined) return emptyCell();
    const isOurs = side === 'ours';
    const baseCls = vsBase === 'add' ? (isOurs ? 'is-ours-add' : 'is-theirs-add')
      : vsBase === 'mod' ? (isOurs ? 'is-ours-chg' : 'is-theirs-chg') : '';
    const markCls = isOurs ? 'wd-ours' : 'wd-theirs';
    const cls = `${baseCls}${picked ? ' is-picked' : ''}`;
    const tag = vsBase === 'add' ? '+' : vsBase === 'mod' ? '~' : '';
    return `<div class="mr-cell mr-hunk-ln ${cls}" data-side="${side}" data-idx="${idx}">
      <span class="mr-no">${lineNo ?? ''}${tag ? `<i class="mr-sign s-${vsBase}">${tag}</i>` : ''}</span>
      <span class="mr-code">${renderCode(text, parts, markCls)}</span>
    </div>`;
  };

  /** Render the Base common-ancestor strip inside a conflict hunk. */
  const renderBaseBand = (block) => {
    if (!S.showBase || block.base === null) return '';
    const label = block.derivedBase ? 'BASE (common ancestor)' : 'BASE (diff3 common ancestor)';
    if (!block.base.length) {
      return `<div class="mr-base-band is-empty">
        <span class="mr-base-lbl">${label}</span>
        <span class="faint tiny italic">(empty — both branches inserted new lines here)</span>
      </div>`;
    }
    const content = block.base.map((text, idx) => `<div class="mr-base-ln">
      <span class="mr-no">${block.baseStart ? block.baseStart + idx : '·'}</span>
      <span class="mr-code">${renderCode(text)}</span>
    </div>`).join('');
    return `<div class="mr-base-band">
      <div class="mr-base-lbl">${label}</div>
      <div class="mr-base-lines">${content}</div>
    </div>`;
  };

  /** Render the Result cell content inside a conflict hunk. */
  const renderHunkResult = (h, block, pick, startResultNo, state) => {
    const editing = S.editHunk === h;
    if (editing) {
      return `<div class="mr-hunk-edit">
        <textarea id="mr-hunk-editor" class="mono" spellcheck="false">${esc(S.editDraft)}</textarea>
        <div class="mr-hunk-edit-bar">
          <span class="tiny faint">Ctrl+Enter to apply · Esc to cancel</span>
          <button class="btn tiny ghost" data-act="hunk-edit-cancel">Cancel</button>
          <button class="btn tiny primary" data-act="hunk-edit-apply" data-hunk="${h}">Apply edit</button>
        </div>
      </div>`;
    }
    const decided = isDecided(pick);
    if (!decided) {
      return `<div class="mr-res-open">
        <div class="mr-res-prompt">Unresolved conflict</div>
        <div class="mr-res-quick">
          <button class="btn tiny ghost q-ours" data-pick="ours" data-hunk="${h}" title="Accept target branch lines">Ours »</button>
          <button class="btn tiny ghost" data-pick="both" data-hunk="${h}" title="Keep ours, then theirs">Both</button>
          <button class="btn tiny ghost q-theirs" data-pick="theirs" data-hunk="${h}" title="Accept run branch lines">« Theirs</button>
          <button class="btn tiny ghost" data-pick="none" data-hunk="${h}" title="Drop this conflict intentionally">× Drop</button>
        </div>
      </div>`;
    }
    const sources = hunkResultSources(block, pick);
    if (!sources.length) {
      return `<div class="mr-res-removed">
        <span>(removed — ${esc(STATE_LABEL[state] || 'empty')})</span>
        <button class="btn tiny ghost" data-act="hunk-reopen" data-hunk="${h}" title="Clear this hunk decision">Re-open</button>
      </div>`;
    }
    return sources.map((line, i) => `<div class="mr-res-ln from-${line.from}">
      <span class="mr-no">${startResultNo + i}</span>
      <span class="mr-code">${renderCode(line.text)}</span>
      <span class="mr-res-acts">
        <button class="mr-mini-btn" data-act="res-up" data-hunk="${h}" data-ridx="${i}" ${i === 0 ? 'disabled' : ''} title="Move line up">↑</button>
        <button class="mr-mini-btn" data-act="res-down" data-hunk="${h}" data-ridx="${i}" ${i === sources.length - 1 ? 'disabled' : ''} title="Move line down">↓</button>
        <button class="mr-mini-btn is-del" data-act="res-rm" data-hunk="${h}" data-ridx="${i}" title="Remove this line from result">×</button>
      </span>
    </div>`).join('');
  };

  /** Render one conflict hunk block with aligned rows, word diff, and transfer gutters. */
  const renderHunk = (block, pick, startResultNo) => {
    const h = block.hunkIdx;
    const state = describePick(block, pick);
    const note = S.notes[S.selected]?.[h];
    const decided = isDecided(pick);
    const cls = !decided ? 'open' : (state === 'custom' || state === 'manual') ? 'custom' : 'done';
    const pickedSet = (side) => (decided && pick[side] ? pick[side] : new Set());
    const oursPicked = pickedSet('ours');
    const theirsPicked = pickedSet('theirs');
    const allOurs = block.ours.length > 0 && block.ours.every((_, i) => oursPicked.has(i));
    const allTheirs = block.theirs.length > 0 && block.theirs.every((_, i) => theirsPicked.has(i));

    const oursRows = block.rows.map((r) => {
      const no = r.oursIdx !== null ? block.oursStart + r.oursIdx : null;
      const isOn = r.oursIdx !== null && oursPicked.has(r.oursIdx);
      const arrow = r.oursIdx !== null
        ? `<button type="button" class="mr-xfer xfer-ours${isOn ? ' is-on' : ''}"
            data-line="ours" data-hunk="${h}" data-idx="${r.oursIdx}"
            title="${isOn ? 'Remove this line from result' : 'Move this line from ours to result'}"
            aria-label="${isOn ? 'Remove line from ours' : 'Accept line from ours'}">${isOn ? '✓' : '»'}</button>`
        : '<span class="mr-xfer-gap"></span>';
      return `<div class="mr-side-row">
        ${hunkSideCell('ours', no, r.oursIdx, r.oursText, r.oursParts, r.oursVsBase, isOn)}
        <div class="mr-gut">${arrow}</div>
      </div>`;
    }).join('') || '<div class="mr-side-row"><div class="mr-empty">(empty on target)</div><div class="mr-gut"></div></div>';

    const theirsRows = block.rows.map((r) => {
      const no = r.theirsIdx !== null ? block.theirsStart + r.theirsIdx : null;
      const isOn = r.theirsIdx !== null && theirsPicked.has(r.theirsIdx);
      const arrow = r.theirsIdx !== null
        ? `<button type="button" class="mr-xfer xfer-theirs${isOn ? ' is-on' : ''}"
            data-line="theirs" data-hunk="${h}" data-idx="${r.theirsIdx}"
            title="${isOn ? 'Remove this line from result' : 'Move this line from theirs to result'}"
            aria-label="${isOn ? 'Remove line from theirs' : 'Accept line from theirs'}">${isOn ? '✓' : '«'}</button>`
        : '<span class="mr-xfer-gap"></span>';
      return `<div class="mr-side-row is-theirs">
        <div class="mr-gut">${arrow}</div>
        ${hunkSideCell('theirs', no, r.theirsIdx, r.theirsText, r.theirsParts, r.theirsVsBase, isOn)}
      </div>`;
    }).join('') || '<div class="mr-side-row is-theirs"><div class="mr-gut"></div><div class="mr-empty">(empty on run)</div></div>';

    const isBtnOn = (choice) => state === choice;
    const baseBtn = block.base !== null
      ? `<button class="btn tiny ${isBtnOn('base') ? 'primary' : 'ghost'}" data-pick="base" data-hunk="${h}" title="Revert this conflict to the common ancestor (base)">Base</button>`
      : '';

    const mapKind = !decided ? 'open' : (state === 'custom' || state === 'manual') ? 'custom' : 'done';
    return `<section class="mr-hunk is-${cls}${S.focus === h ? ' flash' : ''}" data-hunk="${h}" data-map="hunk-${mapKind}">
      <header class="mr-hunk-bar">
        <span class="mr-hunk-no">Conflict ${h + 1}</span>
        <span class="mr-state s-${cls}">${esc(state === 'manual' && note ? 'Written by the Helper' : STATE_LABEL[state] || state)}</span>
        <span class="mr-grow"></span>
        <button class="btn tiny ${isBtnOn('ours') ? 'primary' : 'ghost'}" data-pick="ours" data-hunk="${h}" title="Take only the target branch (ours) lines">Ours »</button>
        <button class="btn tiny ${isBtnOn('both') ? 'primary' : 'ghost'}" data-pick="both" data-hunk="${h}" title="Keep ours first, then theirs">O + T</button>
        <button class="btn tiny ${isBtnOn('both-reverse') ? 'primary' : 'ghost'}" data-pick="both-reverse" data-hunk="${h}" title="Keep theirs first, then ours">T + O</button>
        <button class="btn tiny ${isBtnOn('theirs') ? 'primary' : 'ghost'}" data-pick="theirs" data-hunk="${h}" title="Take only the run branch (theirs) lines">« Theirs</button>
        ${baseBtn}
        <button class="btn tiny ${isBtnOn('none') ? 'primary' : 'ghost'}" data-pick="none" data-hunk="${h}" title="Drop this conflict entirely (deliberate removal)">× None</button>
        <button class="btn tiny ghost${S.editHunk === h ? ' on' : ''}" data-act="hunk-edit" data-hunk="${h}" title="Edit this conflict's result inline">${SVG.edit} Edit</button>
      </header>
      ${note ? `<div class="mr-note${note.ask ? ' is-ask' : ''}">${icon('sparkles', 12)} <span>${note.ask ? '<b>You decide:</b> ' : ''}${esc(note.text)}</span></div>` : ''}
      ${renderBaseBand(block)}
      <div class="mr-hunk-body">
        <div class="mr-hunk-side-wrap">
          <div class="mr-side-head-rail">
            <button type="button" class="mr-rail-btn rail-ours${allOurs ? ' is-on' : ''}" data-side-toggle="ours" data-hunk="${h}"
              title="${allOurs ? 'Remove all ours lines from result' : 'Apply all ours lines to result (appends if theirs is already applied)'}">
              ${allOurs ? '✓ All ours' : 'Apply ours »'}
            </button>
          </div>
          <div class="mr-side mr-side-ours">${oursRows}</div>
        </div>
        <div class="mr-side mr-side-res" data-res-hunk="${h}">
          ${renderHunkResult(h, block, pick, startResultNo, state)}
        </div>
        <div class="mr-hunk-side-wrap">
          <div class="mr-side-head-rail is-theirs">
            <button type="button" class="mr-rail-btn rail-theirs${allTheirs ? ' is-on' : ''}" data-side-toggle="theirs" data-hunk="${h}"
              title="${allTheirs ? 'Remove all theirs lines from result' : 'Apply all theirs lines to result (appends if ours is already applied)'}">
              ${allTheirs ? '✓ All theirs' : '« Apply theirs'}
            </button>
          </div>
          <div class="mr-side mr-side-theirs">${theirsRows}</div>
        </div>
      </div>
    </section>`;
  };

  /** Render a read-only side-by-side diff (for auto-merged, resolved, or modify/delete). */
  const renderDiffTable = (leftLabel, rightLabel, leftText, rightText) => {
    const cache = S.fileDiffs[S.selected] || {};
    const { rows, added, removed } = ((cache.tables ||= {})[S.diffTab] ||= buildSideBySideDiff(leftText, rightText));
    const one = (r) => {
      const lCls = r.kind === 'del' || r.kind === 'mod' ? 'is-diff-del' : '';
      const rCls = r.kind === 'add' || r.kind === 'mod' ? 'is-diff-add' : '';
      return `<div class="mr-sbs-row kind-${r.kind}">
        ${r.leftNo !== null ? codeCell(r.leftNo, r.leftText, { cls: lCls, parts: r.leftParts, markCls: 'wd-del' }) : emptyCell()}
        ${r.rightNo !== null ? codeCell(r.rightNo, r.rightText, { cls: rCls, parts: r.rightParts, markCls: 'wd-add' }) : emptyCell()}
      </div>`;
    };
    const runs = [];
    for (const r of rows) {
      const same = r.kind === 'eq';
      if (runs.at(-1)?.same === same) runs.at(-1).rows.push(r); else runs.push({ same, rows: [r] });
    }
    const body = runs.map((run, i) => {
      const key = `${S.selected}@${S.diffTab}#${i}`;
      if (!run.same || run.rows.length <= FOLD_OVER || S.folded[key]) return run.rows.map(one).join('');
      return `${run.rows.slice(0, FOLD_KEEP).map(one).join('')}
        <button class="mr-fold" data-fold="${esc(key)}">⋯ ${run.rows.length - FOLD_KEEP * 2} unchanged lines — click to expand</button>
        ${run.rows.slice(-FOLD_KEEP).map(one).join('')}`;
    }).join('') || '<div class="mr-empty-big mr-empty">Files are identical.</div>';
    return `<div class="mr-sbs-stat tiny">
        <span class="mr-stat-add">+${added}</span> <span class="mr-stat-del">−${removed}</span>
      </div>
      <div class="mr-sbs-head">
        <div>${leftLabel}</div>
        <div>${rightLabel}</div>
      </div>
      <div class="mr-scroll mr-sbs-scroll">${body}</div>`;
  };

  const renderBinaryView = (entry) => {
    const v = S.versions[entry.path] || {};
    return `<div class="mr-view-head"><div class="mr-view-title">
        <span class="mono mr-path" title="${esc(entry.path)}">${esc(entry.path)}</span>
        <span class="badge warn dot">Binary conflict</span>
      </div></div>
      <div class="mr-view-pad">
        <div class="mr-notice warn">
          <div class="mr-notice-title">Binary file — choose which version to keep</div>
          <div class="mr-notice-body">Git cannot merge binary content line by line.</div>
          <div class="mr-bin-grid">
            <div class="mr-bin-card card-ours">
              <div class="mr-bin-lbl">Ours <span class="mono faint">${esc(S.target)}</span></div>
              <div class="mr-bin-size">${esc(fmtBytes(v.ours_size))}</div>
              <div class="tiny faint">Base: ${esc(fmtBytes(v.base_size))}</div>
              <button class="btn small primary" data-act="take" data-side="ours">${icon('check', 12)} Keep target (ours)</button>
            </div>
            <div class="mr-bin-card card-theirs">
              <div class="mr-bin-lbl">Theirs <span class="mono faint">${esc(S.branch)}</span></div>
              <div class="mr-bin-size">${esc(fmtBytes(v.theirs_size))}</div>
              <div class="tiny faint">Base: ${esc(fmtBytes(v.base_size))}</div>
              <button class="btn small primary" data-act="take" data-side="theirs">${icon('check', 12)} Keep run (theirs)</button>
            </div>
          </div>
        </div>
      </div>`;
  };

  const renderModifyDeleteView = (entry) => {
    const v = S.versions[entry.path] || {};
    const oursDeleted = entry.ours_missing;
    const deletedOn = oursDeleted ? 'the target branch (ours)' : 'the run branch (theirs)';
    const keptText = oursDeleted ? (v.theirs || '') : (v.ours || '');
    const keptLines = keptText ? keptText.split('\n') : [];
    if (keptLines.length && keptLines[keptLines.length - 1] === '' && keptText.endsWith('\n')) {
      keptLines.pop();
    }
    const preview = keptLines.map((line, i) => codeCell(i + 1, line, { cls: oursDeleted ? 'is-theirs-add' : 'is-ours-add' })).join('');
    const deletedPanel = `<div class="mr-md-deleted">
      <div class="mr-md-del-badge">DELETED</div>
      <div class="tiny faint">Removed on ${esc(deletedOn)}</div>
    </div>`;
    return `<div class="mr-view-head"><div class="mr-view-title">
        <span class="mono mr-path" title="${esc(entry.path)}">${esc(entry.path)}</span>
        <span class="badge warn dot">Modify / delete conflict</span>
      </div></div>
      <div class="mr-md-bar">
        <span class="tiny faint">This file was deleted on <b>${esc(deletedOn)}</b> and modified on the other side. Choose whether to keep the file or delete it.</span>
        <div class="mr-md-actions">
          <button class="btn small ${oursDeleted ? 'danger' : 'primary'}" data-act="take" data-side="ours">
            ${icon(oursDeleted ? 'x' : 'check', 12)} ${oursDeleted ? 'Delete the file (ours)' : 'Keep target version (ours)'}
          </button>
          <button class="btn small ${oursDeleted ? 'primary' : 'danger'}" data-act="take" data-side="theirs">
            ${icon(oursDeleted ? 'check' : 'x', 12)} ${oursDeleted ? 'Keep run version (theirs)' : 'Delete the file (theirs)'}
          </button>
        </div>
      </div>
      <div class="mr-sbs-head">
        <div>Ours <span class="mono faint">${esc(S.target)}</span> <span class="tiny faint">${oursDeleted ? 'deleted' : 'modified'}</span></div>
        <div>Theirs <span class="mono faint">${esc(S.branch)}</span> <span class="tiny faint">${oursDeleted ? 'modified' : 'deleted'}</span></div>
      </div>
      <div class="mr-scroll mr-sbs-scroll">
        <div class="mr-md-grid">
          <div class="mr-md-col">${oursDeleted ? deletedPanel : preview}</div>
          <div class="mr-md-col">${oursDeleted ? preview : deletedPanel}</div>
        </div>
      </div>`;
  };

  const renderReadOnlyDiffView = (entry) => {
    const isAuto = entry.status === 'auto';
    const cached = S.fileDiffs[entry.path];
    if (!cached) {
      ensureFileDiff(entry.path);
      return `<div class="mr-view-head"><div class="mr-view-title">
          <span class="mono mr-path" title="${esc(entry.path)}">${esc(entry.path)}</span>
          <span class="badge ok dot">${isAuto ? 'Auto-merged' : 'Resolved & staged'}</span>
        </div></div>
        <div class="mr-empty-big mr-empty">Loading diff…</div>`;
    }
    if (cached.error) {
      return `<div class="mr-view-head"><div class="mr-view-title">
          <span class="mono mr-path" title="${esc(entry.path)}">${esc(entry.path)}</span>
          <span class="badge ok dot">${isAuto ? 'Auto-merged' : 'Resolved & staged'}</span>
        </div></div>
        <div class="mr-view-pad"><div class="mr-notice">${esc(cached.error)}</div></div>`;
    }
    const tabs = `<span class="mr-seg">
      <button class="${S.diffTab === 'result' ? 'on' : ''}" data-difftab="result">Base → Result</button>
      <button class="${S.diffTab === 'ours' ? 'on' : ''}" data-difftab="ours">Base → Ours</button>
      <button class="${S.diffTab === 'theirs' ? 'on' : ''}" data-difftab="theirs">Base → Theirs</button>
    </span>`;
    let body;
    if (cached.binary) {
      body = `<div class="mr-view-pad"><div class="mr-notice ok">
        <div class="mr-notice-title">Binary file (${isAuto ? 'auto-merged' : 'resolved'})</div>
        <div class="mr-notice-body">Base: ${esc(fmtBytes(cached.base_size))} · Ours: ${esc(fmtBytes(cached.ours_size))} · Theirs: ${esc(fmtBytes(cached.theirs_size))}</div>
      </div></div>`;
    } else if (S.diffTab === 'ours') {
      body = renderDiffTable('Base (common ancestor)', `Ours <span class="mono faint">${esc(S.target)}</span>`, cached.base, cached.ours);
    } else if (S.diffTab === 'theirs') {
      body = renderDiffTable('Base (common ancestor)', `Theirs <span class="mono faint">${esc(S.branch)}</span>`, cached.base, cached.theirs);
    } else {
      body = renderDiffTable('Base (common ancestor)', isAuto ? 'Auto-merged result' : 'Resolved & staged result', cached.base, cached.current);
    }
    return `<div class="mr-view-head">
        <div class="mr-view-title">
          <span class="mono mr-path" title="${esc(entry.path)}">${esc(entry.path)}</span>
          <span class="badge ok dot">${isAuto ? 'Auto-merged by git' : 'Resolved & staged'}</span>
        </div>
        <div class="mr-bulk">${tabs}</div>
      </div>
      <div class="mr-ro-note tiny faint">
        ${isAuto
          ? 'Only the incoming branch changed this file, so git applied it cleanly. Read-only diff preview.'
          : 'This file is staged as part of the merge commit. Read-only diff preview.'}
      </div>
      ${body}`;
  };

  const outHtml = (path) => {
    const out = S.outs[path];
    if (!out) return '';
    return `<button class="btn tiny ghost ico-only mr-out-x" data-act="helper-clear" title="Hide" aria-label="Hide the Helper's answer">${icon('x', 12)}</button>
      ${out.markdown ? `<div class="body-text">${md(out.text)}</div>` : `<p>${esc(out.text)}</p>`}`;
  };

  /** The parts of a conflicted text file, each drawn on its own (see `drawTextView`). */
  const textViewParts = (entry) => {
    const path = entry.path;
    const model = modelOf(path);
    const blocks = blocksOf(path);
    const picks = S.picks[path] || {};
    const manual = S.manual[path];
    const { text: result, open } = buildResult(blocks, picks);
    const diff = lineDiff(S.versions[path]?.base, manual ?? result);
    const { hunks, decided } = fileProgress(path);
    const canSave = manual != null || open === 0;
    const hasMarkers = manual != null && /^<<<<<<<|^>>>>>>>/m.test(manual);
    const hint = manual != null
      ? (hasMarkers ? 'Warning: conflict markers found in editor — remove them before saving.'
        : 'Manual full-file editor active — save writes the exact editor content.')
      : canSave
        ? 'Every conflict is decided. Save to write the file and stage it (Ctrl+S).'
        : `${hunks - decided} conflict(s) still open — use » / « arrows or hunk buttons to decide.`;

    let blocksHtml = null;
    let colsHtml = '';
    let manualHtml = '';
    if (manual != null) {
      const linesCount = manual ? manual.split('\n').length : 0;
      manualHtml = `<div class="mr-manual">
        <div class="mr-manual-head">
          <span class="tiny faint">Full result editor · ${linesCount} line${linesCount === 1 ? '' : 's'}${hasMarkers ? ' · <b class="mr-warn-txt">contains conflict markers</b>' : ''}</span>
          <button class="btn tiny ghost" data-act="manual-off">Discard edits, return to 3-way view</button>
        </div>
        <textarea id="mr-editor" class="mono" spellcheck="false">${esc(manual)}</textarea>
      </div>`;
    } else {
      let resultLineNo = 1;
      blocksHtml = model.blocks.map((b) => {
        if (b.type === 'text') {
          const out = renderTextBlock(path, b, resultLineNo);
          resultLineNo += b.lines.length;
          return out;
        }
        const out = renderHunk(b, picks[b.hunkIdx], resultLineNo);
        resultLineNo += isDecided(picks[b.hunkIdx]) ? hunkResult(b, picks[b.hunkIdx]).length : 0;
        return out;
      });
      if (!blocksHtml.length) blocksHtml = ['<p class="mr-empty mr-empty-big">No conflict markers in this file — it can be saved as it is.</p>'];

      colsHtml = `<div class="mr-cols-head">
          <div class="mr-ch-ours">Ours <span class="mono">${esc(S.target)}</span> <span class="tiny faint">target</span>
            <span class="mr-ch-stat"><b class="mr-stat-add">+${model.oursStat.added}</b> <b class="mr-stat-del">−${model.oursStat.removed}</b></span>
          </div>
          <div class="mr-ch-gut" title="Move changes from ours to result">»</div>
          <div class="mr-ch-res">Result <span class="tiny faint">merged output</span>
            <span class="mr-ch-stat"><b class="mr-stat-add">+${diff.added}</b> <b class="mr-stat-del">−${diff.removed}</b></span>
          </div>
          <div class="mr-ch-gut" title="Move changes from theirs to result">«</div>
          <div class="mr-ch-theirs">Theirs <span class="mono">${esc(S.branch)}</span> <span class="tiny faint">run</span>
            <span class="mr-ch-stat"><b class="mr-stat-add">+${model.theirsStat.added}</b> <b class="mr-stat-del">−${model.theirsStat.removed}</b></span>
          </div>
        </div>`;
    }

    const off = S.busy || manual != null ? 'disabled' : '';
    const helper = helperOn ? `
      <details class="mr-helper" id="mr-helper"${S.helperOpen ? ' open' : ''}>
        <summary>${icon('sparkles', 12)} AI helper <span class="faint tiny">— it knows what both sides were for; nothing is written until you save</span></summary>
        <div class="mr-helper-row">
          <input type="text" id="mr-instruction" value="${esc(S.instruction)}" aria-label="What should the result be?" placeholder="What should the result be? (optional)" ${S.busy ? 'disabled' : ''}>
          ${S.busy ? '<span id="mr-working" class="mr-working tiny" role="status"></span><button class="btn tiny" data-act="helper-stop">Stop</button>' : `
          <button class="btn tiny primary" data-act="propose" ${off} title="${manual != null ? 'Return to the 3-way view first' : 'Decide the open conflicts by what each side was for'}">${icon('sparkles', 12)} Propose</button>
          <button class="btn tiny" data-act="explain" title="Why it stopped and what each side wanted">${icon('info', 12)} Explain</button>`}
          ${helpLink('merge-conflicts', 'How it decides')}
        </div>
        <div id="mr-out" class="mr-out">${outHtml(path)}</div>
      </details>` : '';

    const head = `<div class="mr-view-head">
        <div class="mr-view-title">
          <span class="mono mr-path" title="${esc(path)}">${esc(path)}</span>
          <span class="badge ${open === 0 && hunks > 0 ? 'ok' : 'warn'} dot">${hunks} conflict${hunks === 1 ? '' : 's'}</span>
          <span class="tiny faint">result ${manual != null ? '(manual)' : open > 0 ? `(${open} open)` : ''} <span class="mr-stat-add">+${diff.added}</span> <span class="mr-stat-del">−${diff.removed}</span> vs base</span>
        </div>
        <div class="mr-bulk">
          <button class="btn tiny ghost" data-bulk="ours" ${manual != null ? 'disabled' : ''} title="Take ours for every conflict in this file">All ours »</button>
          <button class="btn tiny ghost" data-bulk="both" ${manual != null ? 'disabled' : ''} title="Keep ours then theirs for every conflict">All both</button>
          <button class="btn tiny ghost" data-bulk="theirs" ${manual != null ? 'disabled' : ''} title="Take theirs for every conflict in this file">« All theirs</button>
          <button class="btn tiny ghost" data-act="reset" ${manual != null ? 'disabled' : ''} title="Clear every decision in this file">Reset</button>
          ${manual == null
            ? `<button class="btn tiny ghost" data-act="manual-on" title="Edit the entire merged file by hand">Edit result…</button>`
            : ''}
        </div>
      </div>
`;
    const save = `<div class="mr-savebar">
        <span class="mr-hint${hasMarkers ? ' warn' : canSave ? ' ok' : ''}">${esc(hint)}</span>
        <button class="btn small primary" data-act="save" ${canSave ? '' : 'disabled'}
          title="${canSave ? 'Write the result to the file and stage it (git add)' : 'Decide every conflict first'}">${icon('download', 12)} Save file &amp; stage</button>
      </div>`;
    return { head, cols: colsHtml, manual: manualHtml, blocks: blocksHtml, save, helper };
  };

  const viewHtml = () => {
    const entry = selectedEntry();
    if (!entry) return '<div class="mr-empty mr-empty-big">Nothing to resolve.</div>';
    if (entry.status !== 'conflict') return renderReadOnlyDiffView(entry);
    if (entry.binary) return renderBinaryView(entry);
    if (entry.ours_missing || entry.theirs_missing) return renderModifyDeleteView(entry);
    return '';                                    // drawn in parts
  };

  const footerHtml = () => {
    const left = conflictsLeft();
    const files = S.entries.length;
    const autoCount = S.entries.filter((e) => e.status === 'auto').length;
    const resCount = S.entries.filter((e) => e.status === 'resolved').length;
    const summary = `${files} file${files === 1 ? '' : 's'} · ${autoCount} auto-merged · ${resCount} resolved · ${left} still conflicted`;
    const confirmBar = S.confirm ? `<div class="mr-confirm">
        <span>${esc(S.confirm.text)}</span>
        <button class="btn small ghost" data-act="confirm-no">Cancel</button>
        <button class="btn small ${S.confirm.tone === 'danger' ? 'danger' : 'primary'}" data-act="confirm-yes">${esc(S.confirm.ok)}</button>
      </div>` : '';
    return `${confirmBar}<footer class="mr-foot">
      <button class="btn small danger" data-act="abort" title="Discard the merge and return the repository to the target branch">${icon('x', 12)} Abort merge</button>
      <span class="mr-foot-sum tiny">${esc(summary)}</span>
      <input type="text" id="mr-msg" class="mr-msg" value="${esc(S.message)}" maxlength="500" placeholder="Merge commit message" title="Commit message of the merge">
      <button class="btn small primary" data-act="complete" ${left ? 'disabled' : ''}
        title="${left ? 'Resolve every conflicted file first' : 'Create the merge commit with both parents'}">${icon('play', 12)} Complete merge</button>
    </footer>`;
  };

  // The window is drawn in slots, and a slot is touched only when its HTML is another one:
  // a click in a file of thousands of lines redraws the one conflict it was about.
  const drawn = new WeakMap();
  const put = (el, html) => {
    if (drawn.get(el) === html) return false;
    el.innerHTML = html;
    drawn.set(el, html);
    return true;
  };
  const slot = (name) => `<div class="mr-slot" data-slot="${name}"></div>`;
  const slotEl = (name) => root.querySelector(`[data-slot="${name}"]`);

  const drawFrame = () => {
    root.innerHTML = `<div class="mr">${slot('top')}
      <div class="mr-main">${slot('files')}<section class="mr-view"></section></div>
      ${slot('foot')}</div>`;
  };

  /** A conflicted text file; says whether a line of it was drawn again. */
  const drawTextView = (view, entry) => {
    const parts = textViewParts(entry);
    const mode = parts.blocks ? 'blocks' : 'manual';
    put(view, `<!-- ${esc(entry.path)} ${mode} -->${slot('head')}${parts.blocks ? `${slot('cols')}
      <div class="mr-stage"><div class="mr-scroll"></div><div class="mr-minimap" id="mr-minimap" title="Overview ruler — click a marker to jump"></div></div>`
      : slot('manual')}${slot('save')}${slot('helper')}`);
    for (const name of ['head', 'save', 'helper']) put(slotEl(name), parts[name]);
    if (!parts.blocks) { put(slotEl('manual'), parts.manual); return false; }
    put(slotEl('cols'), parts.cols);
    const scroller = view.querySelector('.mr-scroll');
    let changed = scroller.classList.contains('is-wrap') !== S.wrap;
    scroller.classList.toggle('is-wrap', S.wrap);
    scroller.classList.toggle('is-nowrap', !S.wrap);
    if (scroller.children.length !== parts.blocks.length) {
      scroller.innerHTML = parts.blocks.map(() => '<div></div>').join('');
    }
    parts.blocks.forEach((html, i) => { if (put(scroller.children[i], html)) changed = true; });
    return changed;
  };

  /** Populate the clickable overview ruler next to the scrollbar. */
  const buildMinimap = () => {
    const scroller = root?.querySelector('.mr-scroll');
    const map = root?.querySelector('#mr-minimap');
    if (!scroller || !map) return;
    const total = Math.max(scroller.scrollHeight, 1);
    const items = [...scroller.querySelectorAll('[data-map]')];
    const ticks = items.map((el) => {
      const kind = el.dataset.map;
      const top = Math.min(98, Math.max(0, (el.offsetTop / total) * 100));
      const height = Math.max(1.2, (el.offsetHeight / total) * 100);
      const hunk = el.dataset.hunk !== undefined ? ` data-jump-hunk="${el.dataset.hunk}"` : '';
      return `<button type="button" class="mr-tick t-${kind}" style="top:${top.toFixed(2)}%;height:${Math.min(18, height).toFixed(2)}%" data-jump-top="${el.offsetTop}"${hunk} aria-label="Jump to change"></button>`;
    }).join('');
    map.innerHTML = `<div class="mr-map-vp"></div>${ticks}`;
    const syncVp = () => {
      const vp = map.querySelector('.mr-map-vp');
      if (!vp) return;
      const h = scroller.scrollHeight || 1;
      vp.style.top = `${(scroller.scrollTop / h) * 100}%`;
      vp.style.height = `${Math.min(100, (scroller.clientHeight / h) * 100)}%`;
    };
    syncVp();
    scroller.onscroll = syncVp;
  };

  const redraw = () => {
    if (!root) return;
    const prevHelper = root.querySelector('#mr-helper');
    if (prevHelper) S.helperOpen = prevHelper.open;
    const prevMsg = root.querySelector('#mr-msg');
    const prevInstr = root.querySelector('#mr-instruction');
    const activeId = document.activeElement?.id || '';
    const caret = ['mr-msg', 'mr-instruction', 'mr-hunk-editor'].includes(activeId)
      ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
    if (prevMsg) S.message = prevMsg.value;
    if (prevInstr) S.instruction = prevInstr.value;

    const scrollers = {
      main: root.querySelector('.mr-scroll')?.scrollTop || 0,
      files: root.querySelector('.mr-files-list')?.scrollTop || 0,
      commits: root.querySelector('.mr-commits')?.scrollTop || 0,
    };

    put(slotEl('top'), headerHtml());
    put(slotEl('files'), filesHtml());
    put(slotEl('foot'), footerHtml());
    const view = root.querySelector('.mr-view');
    const entry = selectedEntry();
    const lines = isTextConflict(entry) ? drawTextView(view, entry) : put(view, viewHtml());
    S.work?.paint();

    const mainSc = root.querySelector('.mr-scroll');
    const filesSc = root.querySelector('.mr-files-list');
    const commitsSc = root.querySelector('.mr-commits');
    if (mainSc) mainSc.scrollTop = S.resetScroll ? 0 : scrollers.main;
    if (filesSc) filesSc.scrollTop = scrollers.files;
    if (commitsSc) commitsSc.scrollTop = S.resetScroll ? 0 : scrollers.commits;
    S.resetScroll = false;

    if (lines) buildMinimap();

    if (S.editHunk !== null) {
      const ed = root.querySelector('#mr-hunk-editor');
      if (ed) {
        if (document.activeElement !== ed) ed.focus();
        const at = activeId === 'mr-hunk-editor' && caret ? caret : [ed.value.length, ed.value.length];
        ed.setSelectionRange(at[0], at[1]);
      }
    } else if (activeId === 'mr-msg' || activeId === 'mr-instruction') {
      const target = root.querySelector(`#${activeId}`);
      if (target && target !== document.activeElement) {
        target.focus();
        if (caret) target.setSelectionRange(caret[0], caret[1]);
      }
    }

    if (S.focus != null) {
      const el = root.querySelector(`.mr-hunk[data-hunk="${S.focus}"]`);
      el?.scrollIntoView({ block: 'center', behavior: 'smooth' });
      S.focus = null;
      setTimeout(() => root?.querySelector('.mr-hunk.flash')?.classList.remove('flash'), 900);
    }
  };

  const toggleMaximize = () => {
    if (!modalEl) return;
    S.maximized = !S.maximized;
    modalEl.classList.toggle('is-maximized', S.maximized);
    if (maxBtn) {
      maxBtn.innerHTML = S.maximized ? SVG.min : SVG.max;
      maxBtn.title = S.maximized ? 'Restore window size' : 'Maximize window';
    }
    buildMinimap();
  };

  // ----- actions ----------------------------------------------------------

  const selectPath = (path) => {
    S.selected = path;
    S.currentHunk = null;
    S.editHunk = null;
    S.resetScroll = true;
    redraw();
  };

  const jump = (dir) => {
    const order = [];
    for (const e of S.entries.filter(isTextConflict)) {
      const picks = S.picks[e.path] || {};
      const manual = S.manual[e.path] != null;
      for (const b of conflictBlocksOf(e.path)) {
        order.push({ path: e.path, idx: b.hunkIdx, open: !manual && !isDecided(picks[b.hunkIdx]) });
      }
    }
    const n = order.length;
    if (!n) return;
    let start = order.findIndex((o) => o.path === S.selected && o.idx === S.currentHunk);
    if (start < 0) start = dir > 0 ? -1 : n;
    for (let step = 1; step <= n; step += 1) {
      const k = (((start + dir * step) % n) + n) % n;
      if (order[k].open) {
        S.selected = order[k].path;
        S.currentHunk = order[k].idx;
        S.focus = order[k].idx;
        S.editHunk = null;
        S.resetScroll = false;
        redraw();
        return;
      }
    }
    toast('Every conflict is decided', 'ok');
  };

  const mutateHunk = (path, h, fn) => {
    const block = conflictBlocksOf(path)[h];
    if (!block) return;
    pushUndo(path);
    const next = fn(block, S.picks[path]?.[h]);
    if (next === null) delete picksOf(path)[h];
    else picksOf(path)[h] = next;
    if (S.notes[path]?.[h]) { S.notes[path] = { ...S.notes[path] }; delete S.notes[path][h]; }
    S.currentHunk = h;
    S.editHunk = null;
    redraw();
  };

  const pickChunk = (path, h, choice) => mutateHunk(path, h, (block) => pickFor(block, choice));
  const toggleHunkSide = (path, h, side) => mutateHunk(path, h, (block, cur) => toggleSide(block, cur, side));
  const toggleHunkLine = (path, h, side, idx) => mutateHunk(path, h, (block, cur) => toggleLine(block, cur, side, idx));

  const bulk = (choice) => {
    const path = S.selected;
    const hunks = conflictBlocksOf(path);
    if (!hunks.length) return;
    pushUndo(path);
    const picks = picksOf(path);
    hunks.forEach((block) => { picks[block.hunkIdx] = pickFor(block, choice); });
    S.notes[path] = {};
    S.editHunk = null;
    redraw();
  };

  const saveFile = async () => {
    const path = S.selected;
    const entry = selectedEntry();
    if (!entry || !isTextConflict(entry)) return;
    const manual = S.manual[path];
    const { text, open } = buildResult(blocksOf(path), S.picks[path] || {});
    if (manual == null && open > 0) { toast('Decide every conflict first', 'err'); return; }
    try {
      await api.post(`${base}/file`, { path, content: manual ?? text });
    } catch (err) {
      toast(err.message || 'Could not save the file', 'err');
      return;
    }
    for (const store of [S.picks, S.manual, S.undo, S.redo, S.notes, S.outs]) delete store[path];
    S.editHunk = null;
    await refresh();
    S.selected = S.entries.some((e) => e.path === path && e.status === 'conflict')
      ? path : nextConflictAfter(path);
    S.currentHunk = null;
    S.resetScroll = true;
    toast(`Saved ${basename(path)}`, 'ok');
    redraw();
  };

  const takeSide = async (side) => {
    const path = S.selected;
    try {
      await api.post(`${base}/side`, { path, side });
    } catch (err) {
      toast(err.message || 'Could not take that side', 'err');
      return;
    }
    await refresh();
    S.selected = S.entries.some((e) => e.path === path && e.status === 'conflict')
      ? path : nextConflictAfter(path);
    S.resetScroll = true;
    toast(`Took the ${side === 'ours' ? 'target' : 'run'} side of ${basename(path)}`, 'ok');
    redraw();
  };

  // ----- the Helper --------------------------------------------------------

  /** One request to the Helper: a spinner with the time, and Stop. Resolves to false when
   *  it was stopped or failed (the reason is then under the file). */
  const askHelper = async (what, path, words, body, handlers) => {
    const control = new AbortController();
    S.busy = true;
    S.stop = () => control.abort();
    delete S.outs[path];
    redraw();
    S.work = showWorking(() => root?.querySelector('#mr-working'), words);
    let failed = null;
    try {
      await streamChat(`${base}/${what}/stream`, { path, instruction: S.instruction.trim(), ...body },
        { ...handlers, signal: control.signal });
    } catch (err) {
      failed = err;
    }
    S.work.stop();
    S.work = null;
    S.stop = null;
    S.busy = false;
    if (!failed) return true;
    if (!control.signal.aborted) S.outs[path] = { text: failed.message || 'The Helper failed' };
    else if (!S.outs[path]) S.outs[path] = { text: 'Stopped.' };
    return false;
  };

  /** The Helper decides the open conflicts of the file (all of them when none is open). Its
   *  answers are ordinary decisions: one Undo takes them all back, nothing is saved. */
  const propose = async () => {
    const path = S.selected;
    if (S.busy || S.manual[path] != null) return;
    const blocks = conflictBlocksOf(path);
    const open = blocks.map((b) => b.hunkIdx).filter((h) => !isDecided(S.picks[path]?.[h]));
    const wanted = open.length ? open : blocks.map((b) => b.hunkIdx);
    if (!wanted.length) return;
    const before = { ...S.picks[path] };
    const count = wanted.length;
    const asks = [];
    let decided = 0;
    let answered = 0;
    let kept = false;
    const words = () => (count > 1 ? `Working out ${count} conflicts, ${answered} done…` : 'Working out what both sides wanted…');
    const ok = await askHelper('propose', path, words(), { hunks: wanted }, {
      onEvent: (event) => {
        if (event.type !== 'hunk') return;
        answered += 1;
        S.work?.say(words());
        const block = conflictBlocksOf(path)[event.index];
        // Gone, or decided by hand while the Helper was thinking: the human wins.
        if (!block || S.manual[path] != null || S.picks[path]?.[event.index] !== before[event.index]) return;
        if (!kept) { pushUndo(path); kept = true; }
        if (event.ask) asks.push(event.index);
        else {
          picksOf(path)[event.index] = pickForLines(block, event.lines);
          decided += 1;
        }
        S.notes[path] = { ...S.notes[path], [event.index]: { text: event.why || 'Both sides are kept.', ask: event.ask } };
        redraw();
      },
    });
    if (decided || asks.length) {
      const told = `${decided} of ${count} conflict${count === 1 ? '' : 's'} decided by the Helper${asks.length ? `, ${asks.length} left for you` : ''}. Read what it wrote, then save. Undo takes it back.`;
      S.outs[path] = { text: ok ? told : `${S.outs[path]?.text || ''} ${told}`.trim() };
      if (S.selected === path) S.focus = asks[0] ?? wanted[0];
    }
    redraw();
  };

  const explain = async () => {
    const path = S.selected;
    if (S.busy) return;
    let text = '';
    let waiting = false;
    const show = () => {
      waiting = false;
      const out = S.selected === path && root?.querySelector('#mr-out');
      if (out) out.innerHTML = outHtml(path);
    };
    await askHelper('explain', path, 'Reading what both sides wanted…', {}, {
      onDelta: (delta) => {
        text += delta;
        S.outs[path] = { text, markdown: true };
        if (!waiting) { waiting = true; requestAnimationFrame(show); }
      },
    });
    redraw();
  };

  const abortMerge = async () => {
    try {
      await api.post(`${base}/abort`, {});
    } catch (err) {
      toast(err.message || 'Could not abort the merge', 'err');
      return;
    }
    toast('Merge aborted', 'ok');
    closeModal();
    onDone?.();
  };

  const completeMerge = async () => {
    try {
      const result = await api.post(`${base}/complete`, { message: S.message.trim() });
      toast(`Merged into ${S.target || 'the target branch'}`, 'ok');
      closeModal();
      onDone?.(result);
    } catch (err) {
      toast(err.message || 'Could not complete the merge', 'err');
      S.confirm = null;
      redraw();
    }
  };

  const askLeave = () => {
    S.confirm = {
      tone: 'danger', ok: 'Leave anyway',
      text: `${conflictsLeft()} file(s) still conflicted. Leave the merge in progress?`,
      onYes: () => closeModal(),
    };
    redraw();
    return false;
  };

  // ----- events -----------------------------------------------------------

  const onClick = async (event) => {
    const el = event.target.closest(
      '[data-select],[data-filter],[data-difftab],[data-pick],[data-line],[data-side-toggle],[data-bulk],[data-act],[data-fold],[data-jump-top]',
    );
    if (!el || !root?.contains(el)) return;
    if (el.dataset.select !== undefined) return selectPath(el.dataset.select);
    if (el.dataset.filter !== undefined) { S.filter = el.dataset.filter; return redraw(); }
    if (el.dataset.difftab !== undefined) { S.diffTab = el.dataset.difftab; return redraw(); }
    if (el.dataset.jumpTop !== undefined) {
      const sc = root.querySelector('.mr-scroll');
      if (sc) sc.scrollTo({ top: Math.max(0, Number(el.dataset.jumpTop) - 24), behavior: 'smooth' });
      if (el.dataset.jumpHunk !== undefined) {
        const hEl = root.querySelector(`.mr-hunk[data-hunk="${el.dataset.jumpHunk}"]`);
        hEl?.classList.remove('flash');
        void hEl?.offsetWidth;
        hEl?.classList.add('flash');
        setTimeout(() => hEl?.classList.remove('flash'), 900);
      }
      return undefined;
    }
    if (el.dataset.pick !== undefined) return pickChunk(S.selected, Number(el.dataset.hunk), el.dataset.pick);
    if (el.dataset.sideToggle !== undefined) return toggleHunkSide(S.selected, Number(el.dataset.hunk), el.dataset.sideToggle);
    if (el.dataset.line !== undefined) return toggleHunkLine(S.selected, Number(el.dataset.hunk), el.dataset.line, Number(el.dataset.idx));
    if (el.dataset.bulk !== undefined) return bulk(el.dataset.bulk);
    if (el.dataset.fold !== undefined) {
      S.folded[el.dataset.fold] = !S.folded[el.dataset.fold];
      return redraw();
    }
    switch (el.dataset.act) {
      case 'prev': return jump(-1);
      case 'next': return jump(1);
      case 'undo': return doUndo();
      case 'redo': return doRedo();
      case 'toggle-base': S.showBase = !S.showBase; return redraw();
      case 'toggle-wrap': S.wrap = !S.wrap; return redraw();
      case 'save': return saveFile();
      case 'take': return takeSide(el.dataset.side);
      case 'reset':
        pushUndo(S.selected);
        S.picks[S.selected] = {};
        S.notes[S.selected] = {};
        S.currentHunk = null;
        S.editHunk = null;
        return redraw();
      case 'hunk-reopen':
        return mutateHunk(S.selected, Number(el.dataset.hunk), () => null);
      case 'hunk-edit': {
        const h = Number(el.dataset.hunk);
        if (S.editHunk === h) { S.editHunk = null; return redraw(); }
        const block = conflictBlocksOf(S.selected)[h];
        if (!block) return undefined;
        const cur = S.picks[S.selected]?.[h];
        S.editDraft = isDecided(cur) ? hunkResult(block, cur).join('\n') : (block.base || block.ours).join('\n');
        S.editHunk = h;
        return redraw();
      }
      case 'hunk-edit-cancel':
        S.editHunk = null;
        return redraw();
      case 'hunk-edit-apply': {
        const h = Number(el.dataset.hunk);
        const text = root.querySelector('#mr-hunk-editor')?.value ?? S.editDraft;
        return mutateHunk(S.selected, h, () => setManualHunk(text));
      }
      case 'res-up': {
        const h = Number(el.dataset.hunk);
        const idx = Number(el.dataset.ridx);
        return mutateHunk(S.selected, h, (block, cur) => moveResultLine(block, cur, idx, -1));
      }
      case 'res-down': {
        const h = Number(el.dataset.hunk);
        const idx = Number(el.dataset.ridx);
        return mutateHunk(S.selected, h, (block, cur) => moveResultLine(block, cur, idx, 1));
      }
      case 'res-rm': {
        const h = Number(el.dataset.hunk);
        const idx = Number(el.dataset.ridx);
        return mutateHunk(S.selected, h, (block, cur) => removeResultLine(block, cur, idx));
      }
      case 'manual-on': {
        pushUndo(S.selected);
        const { text } = buildResult(blocksOf(S.selected), S.picks[S.selected] || {});
        S.manual[S.selected] = text;
        S.editHunk = null;
        return redraw();
      }
      case 'manual-off':
        pushUndo(S.selected);
        delete S.manual[S.selected];
        return redraw();
      case 'propose': return propose();
      case 'helper-stop': return S.stop?.();
      case 'helper-clear': delete S.outs[S.selected]; return redraw();
      case 'explain': return explain();
      case 'abort':
        S.confirm = { tone: 'danger', ok: 'Abort merge', text: 'Abort the merge? The repository returns to the target branch as it was.', onYes: abortMerge };
        return redraw();
      case 'complete':
        S.confirm = { tone: 'primary', ok: 'Commit merge', text: `Create the merge commit for ${S.entries.length} file(s)?`, onYes: completeMerge };
        return redraw();
      case 'confirm-no': S.confirm = null; return redraw();
      case 'confirm-yes': {
        const action = S.confirm?.onYes;
        S.confirm = null;
        return action ? action() : redraw();
      }
      default: return undefined;
    }
  };

  const onDblClick = (event) => {
    const res = event.target.closest('[data-res-hunk]');
    if (!res || !root?.contains(res) || S.editHunk !== null) return;
    if (event.target.closest('button')) return;
    const h = Number(res.dataset.resHunk);
    const block = conflictBlocksOf(S.selected)[h];
    if (!block) return;
    const cur = S.picks[S.selected]?.[h];
    S.editDraft = isDecided(cur) ? hunkResult(block, cur).join('\n') : (block.base || block.ours).join('\n');
    S.editHunk = h;
    redraw();
  };

  const onInput = (event) => {
    if (event.target.id === 'mr-editor') {
      S.manual[S.selected] = event.target.value;
      const warn = /^<<<<<<<|^>>>>>>>/m.test(event.target.value);
      const hint = root.querySelector('.mr-savebar .mr-hint');
      if (hint) {
        hint.classList.toggle('warn', warn);
        hint.textContent = warn
          ? 'Warning: conflict markers found in editor — remove them before saving.'
          : 'Manual full-file editor active — save writes the exact editor content.';
      }
    }
    if (event.target.id === 'mr-hunk-editor') S.editDraft = event.target.value;
    if (event.target.id === 'mr-msg') S.message = event.target.value;
    if (event.target.id === 'mr-instruction') S.instruction = event.target.value;
  };

  const onKey = (event) => {
    const inField = event.target?.matches?.('input, textarea, select');
    if (event.key === 'F7') {
      event.preventDefault();
      jump(event.shiftKey ? -1 : 1);
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      saveFile();
      return;
    }
    if (event.target?.id === 'mr-hunk-editor') {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        mutateHunk(S.selected, S.editHunk, () => setManualHunk(event.target.value));
      } else if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        S.editHunk = null;
        redraw();
      }
      return;
    }
    if (!inField && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
      event.preventDefault();
      if (event.shiftKey) doRedo();
      else doUndo();
      return;
    }
    if (!inField && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'y') {
      event.preventDefault();
      doRedo();
      return;
    }
    if (event.key === 'Enter' && event.target?.id === 'mr-instruction') {
      event.preventDefault();
      propose();
      return;
    }
    if (event.key === 'Escape' && S.confirm) {
      event.preventDefault();
      event.stopPropagation();
      S.confirm = null;
      redraw();
    }
  };

  // ----- window -----------------------------------------------------------

  const overlay = modal({
    title: 'Resolve merge conflicts',
    body: '',
    size: 'xl',
    actions: [],
    confirmClose: async () => {
      if (S.editHunk !== null) { S.editHunk = null; redraw(); return false; }
      if (S.confirm) { S.confirm = null; redraw(); return false; }
      if (!conflictsLeft()) return true;
      askLeave();
      return false;
    },
    onClose: () => {
      document.removeEventListener('keydown', onKey, true);
      S.stop?.();
      root = null;
    },
    onMount: (el) => {
      modalEl = el.querySelector('.modal');
      const right = el.querySelector('header .right');
      if (right) {
        right.classList.add('mr-hdr-right');
        maxBtn = document.createElement('button');
        maxBtn.type = 'button';
        maxBtn.className = 'btn small ghost ico-only';
        maxBtn.title = 'Maximize window';
        maxBtn.setAttribute('aria-label', 'Maximize window');
        maxBtn.innerHTML = SVG.max;
        maxBtn.onclick = toggleMaximize;
        right.prepend(maxBtn);
      }
      root = document.createElement('div');
      root.className = 'mr-root';
      el.querySelector('.body').appendChild(root);
      root.addEventListener('click', onClick);
      root.addEventListener('dblclick', onDblClick);
      root.addEventListener('input', onInput);
      document.addEventListener('keydown', onKey, true);
    },
  });
  load(state);
  drawFrame();
  redraw();
  return overlay;
}
