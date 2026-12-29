import { api, openSocket } from '../api.js';
import { esc, h, icon, modal, statusBadge, toast, fmtTime, fmtDuration, jsonBlock, emptyState,
         money, confirmAction, viewMode, viewToggle, wireViewToggle, filterBox,
         wireFilter, infoButton, bulkBarHtml, wireBulkBar, bulkReport } from '../ui.js';
import { currentProjectId, getProjects } from '../context.js';
import { mountFlowDiagram, FLOW_HIGHLIGHT_KEY } from './flow-diagram.js';
import { openVersions } from './versions.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';

let runTagFilter = [];

function openRunTagsModal(run, onSaved) {
  let tagPicker = null;
  modal({
    title: 'Edit run tags',
    body: `<div class="field"><span class="lbl">Tags</span>
      <div id="r-tags"></div>
      <span class="hint">Press Enter or a comma to add a tag; unknown names are created on the fly.</span></div>`,
    onMount: (overlay) => {
      const host = overlay.querySelector('#r-tags');
      if (host) tagPicker = mountTagPicker(host, { initial: run.tags || [] });
    },
    onClose: () => tagPicker?.destroy(),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Save', kind: 'primary',
        onClick: async () => {
          const tagIds = tagPicker ? tagPicker.getIds() : (run.tags || []).map((t) => t.id);
          if (!sameIdSet(tagIds, (run.tags || []).map((t) => t.id))) {
            await api.patch(`/api/flow-runs/${run.id}`, { tag_ids: tagIds });
            toast('Tags saved', 'ok');
          }
          onSaved?.();
        },
      },
    ],
  });
}

// --- flows picker -----------------------------------------------------------
// Which flows the runs list shows, kept between visits in localStorage. An
// empty choice means "all flows" (the request carries no flow_id at all);
// otherwise the runs are fetched filtered on the server, one repeated
// `flow_id` parameter per chosen flow.
const FLOW_PICK_KEY = 'orch_run_flows';

function readFlowPick() {
  try {
    const saved = JSON.parse(localStorage.getItem(FLOW_PICK_KEY) || '[]');
    return Array.isArray(saved) ? saved.filter((id) => typeof id === 'string') : [];
  } catch { return []; }
}

function writeFlowPick(ids) {
  try {
    if (ids.length) localStorage.setItem(FLOW_PICK_KEY, JSON.stringify(ids));
    else localStorage.removeItem(FLOW_PICK_KEY);
  } catch { /* storage unavailable — the picker just won't stick */ }
}

// --- run marks --------------------------------------------------------------
// The hand-set mark of a run (models.MARK_STATUSES) — not the execution
// status the engine owns. One mark per run, persisted server-side; the filter
// on top of the list narrows to one mark and shows how many runs carry it.
const MARK_STATUSES = [
  { key: 'not-run', label: 'Not run' },
  { key: 'in-progress', label: 'In progress' },
  { key: 'running', label: 'Running' },
  { key: 'done', label: 'Done' },
  { key: 'failed', label: 'Failed' },
];
const MARK_PICK_KEY = 'orch_run_mark_status';

function normalizeMark(value) {
  return MARK_STATUSES.some((mark) => mark.key === value) ? value : 'not-run';
}

function readMarkPick() {
  try {
    const saved = localStorage.getItem(MARK_PICK_KEY);
    return saved === 'all' || MARK_STATUSES.some((mark) => mark.key === saved) ? saved : 'all';
  } catch { return 'all'; }
}

function writeMarkPick(value) {
  try {
    if (value === 'all') localStorage.removeItem(MARK_PICK_KEY);
    else localStorage.setItem(MARK_PICK_KEY, value);
  } catch { /* storage unavailable — the filter just won't stick */ }
}

// The git/merge state of a run's worktree (models.GIT_STATUSES) — set
// automatically by the engine and the merge endpoints, changeable by hand
// through the same tag menu as the mark.
const GIT_STATUSES = [
  { key: 'not-merged', label: 'Not merged' },
  { key: 'ready-to-merge', label: 'Ready to merge' },
  { key: 'merged', label: 'Merged' },
  { key: 'merge-conflict', label: 'Merge conflict' },
];

function normalizeGitStatus(value) {
  return GIT_STATUSES.some((item) => item.key === value) ? value : 'not-merged';
}

/** One git state as a coloured tag. */
function gitTag(key) {
  const item = GIT_STATUSES.find((entry) => entry.key === key) || GIT_STATUSES[0];
  return `<span class="git-tag git-tag--${item.key}" title="Git status: ${item.label}">${item.label}</span>`;
}

function markTag(key) {
  const mark = MARK_STATUSES.find((item) => item.key === key) || MARK_STATUSES[0];
  return `<span class="mark-tag mark-tag--${mark.key}">${mark.label}</span>`;
}

// The two hand-settable run states share one picker: a button wearing the
// current value as a tag and a popover of every value as a tag. A native
// <select> cannot show the tags, so the menu is hand-rolled — choosing an
// option PATCHes the value, then the view reloads.
const TAG_MENUS = {
  mark: { statuses: MARK_STATUSES, tag: markTag, endpoint: 'mark-status',
          field: 'mark_status', title: 'Mark this run',
          saved: 'Run marked', failed: 'Could not mark the run' },
  git: { statuses: GIT_STATUSES, tag: gitTag, endpoint: 'git-status',
         field: 'git_status', title: 'Set the git status',
         saved: 'Git status updated', failed: 'Could not set the git status' },
};

function tagMenu(kind, runId, current) {
  const config = TAG_MENUS[kind];
  return `<div class="tag-menu" data-tag-menu="${kind}" data-run="${runId}" data-current="${current}">
    <button type="button" class="tag-menu-btn" aria-haspopup="listbox"
      aria-expanded="false" title="${config.title}" aria-label="${config.title}">
      ${config.tag(current)}${icon('chevronDown', 12)}
    </button>
    <div class="tag-menu-list" role="listbox" hidden>
      ${config.statuses.map((item) => `
        <button type="button" class="tag-menu-option" role="option"
          data-tag-value="${item.key}" aria-selected="${item.key === current}">
          ${config.tag(item.key)}${item.key === current ? icon('check', 12) : ''}
        </button>`).join('')}
    </div>
  </div>`;
}

function markMenu(run) {
  return tagMenu('mark', run.id, normalizeMark(run.mark_status));
}

function gitMenu(run) {
  return tagMenu('git', run.id, normalizeGitStatus(run.git_status));
}

function closeTagMenus(except) {
  document.querySelectorAll('.tag-menu.open').forEach((menu) => {
    if (menu === except) return;
    menu.classList.remove('open');
    menu.querySelector('.tag-menu-list').hidden = true;
    menu.querySelector('.tag-menu-btn').setAttribute('aria-expanded', 'false');
  });
}

let tagMenuDocWired = false;

/** Wire every tag picker on the page: open/close the popovers, save a choice. */
function wireTagMenus(root, reload) {
  if (!tagMenuDocWired) {
    tagMenuDocWired = true;
    document.addEventListener('click', (event) => {
      if (!event.target.closest('.tag-menu')) closeTagMenus();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') closeTagMenus();
    });
  }
  root.querySelectorAll('[data-tag-menu]').forEach((menu) => {
    const config = TAG_MENUS[menu.dataset.tagMenu];
    const btn = menu.querySelector('.tag-menu-btn');
    const list = menu.querySelector('.tag-menu-list');
    btn.onclick = (event) => {
      event.stopPropagation();
      const opening = !menu.classList.contains('open');
      closeTagMenus();
      menu.classList.toggle('open', opening);
      list.hidden = !opening;
      btn.setAttribute('aria-expanded', String(opening));
    };
    menu.querySelectorAll('[data-tag-value]').forEach((option) => {
      option.onclick = async (event) => {
        event.stopPropagation();
        const value = option.dataset.tagValue;
        closeTagMenus();
        if (value === menu.dataset.current) return;
        try {
          await api.patch(`/api/flow-runs/${menu.dataset.run}/${config.endpoint}`,
            { [config.field]: value });
          toast(config.saved, 'ok');
        } catch (err) {
          toast(err.message || config.failed, 'err');
        }
        reload();
      };
    });
  });
}

const EXECUTION_FILTERS = {
  all: 'All', running: 'Running', waiting: 'Needs approval', failed: 'Failed',
  pending: 'Queued', succeeded: 'Succeeded', cancelled: 'Cancelled',
};

function execution(run, pending) {
  if (pending.length || ['waiting', 'waiting_approval'].includes(run.status)) return 'waiting';
  return run.status === 'queued' ? 'pending' : run.status;
}

function executionHtml(status, count) {
  return `<span class="run-execution">${statusBadge(status === 'pending' ? 'queued' : status)}${count > 1 ? ` (${count})` : ''}</span>`;
}

function runDuration(run) {
  return run.finished_at || run.status === 'running' ? fmtDuration(run.started_at, run.finished_at) : '—';
}

export async function runsView(args, ctx) {
  const [runId, action] = args;
  if (runId && runId !== 'filter') return detail(runId, ctx, action);
  const selected = Object.hasOwn(EXECUTION_FILTERS, action) ? action : 'all';
  const reload = () => runsView(args, ctx);

  const projectId = currentProjectId();
  const qs = projectId ? `&project_id=${encodeURIComponent(projectId)}` : '';
  const mode = viewMode('runs', 'list');
  ctx.setChrome('Runs', viewToggle('runs', mode)
    + '<button class="btn" id="refresh">Refresh</button>',
    infoButton(`Execution filters count recent runs after flow, tag and manual mark filters. Runs awaiting a decision appear under <b>Needs approval</b> instead of Running. <b>Review</b> opens the decision; <b>Retry</b> lets you choose a failed step. Manual marks and Git state do not change execution. Duration counts from the last start.`));
  wireViewToggle(reload);
  const [flows, projects, pending] = await Promise.all([
    api.get(`/api/flows${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
    api.get('/api/projects'),
    // what is still waiting on a human, grouped per run for the status cell
    api.get(`/api/approvals/pending${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`)]);
  if (ctx.stale) return;
  const flowsById = Object.fromEntries(flows.map((f) => [f.id, f]));
  // Ids from another scope (a project switch since the pick was made) drop out.
  const selectedFlows = readFlowPick().filter((id) => flowsById[id]);
  const flowQs = selectedFlows.map((id) => `&flow_id=${encodeURIComponent(id)}`).join('');
  const limit = selectedFlows.length ? 200 : 80;
  const selectedMark = readMarkPick();
  const markQs = selectedMark === 'all' ? '' : `&mark_status=${encodeURIComponent(selectedMark)}`;
  const tagQs = tagFilterQuery(runTagFilter);
  const countsQs = `${qs}${flowQs}${tagQs}`.replace(/^&/, '?');
  const [recent, counts] = await Promise.all([
    api.get(`/api/flow-runs?limit=${limit}${qs}${flowQs}${markQs}${tagQs}`),
    api.get(`/api/flow-runs/mark-status-counts${countsQs}`),
  ]);
  if (ctx.stale) return;
  const pendingByRun = {};
  pending.forEach((a) => {
    if (a.run_id) (pendingByRun[a.run_id] = pendingByRun[a.run_id] || []).push(a);
  });
  const state = (run) => execution(run, pendingByRun[run.id] || []);
  const runs = recent.filter((run) => selected === 'all' || state(run) === selected);
  const runStatus = (run) => executionHtml(state(run), pendingByRun[run.id]?.length);
  const runAction = (run) => {
    const status = state(run);
    if (!['waiting', 'failed'].includes(status)) return '';
    const review = status === 'waiting';
    return `<a class="btn small ${review ? 'primary' : ''}" href="#/runs/${esc(run.id)}/${review ? 'review' : 'retry'}">${review ? 'Review' : 'Retry'}</a>`;
  };
  const projectName = (id) => (projects.length ? projects : getProjects())
    .find((p) => p.id === id)?.name || 'project';
  // Where a run worked: its own project (a global flow has none), else the flow's.
  const runChip = (run, cls = '', style = '') => {
    const id = run.project_id || flowsById[run.flow_id]?.project_id;
    return id
      ? `<span class="chip proj ${cls}" style="${style}">${icon('folder', 11)}<span class="chip-lbl">${esc(projectName(id))}</span></span>`
      : `<span class="chip glob ${cls}" style="${style}">${icon('globe', 11)}<span class="chip-lbl">global</span></span>`;
  };
  // Execution counts cover the loaded page. Manual mark totals are server-wide
  // within the selected project, flows and tags.
  const filtersHtml = `<div class="run-filters">
      <nav class="run-states" aria-label="Execution status">
        ${Object.entries(EXECUTION_FILTERS).map(([key, label]) => {
          const count = key === 'all' ? recent.length : recent.filter((run) => state(run) === key).length;
          return `<a href="${key === 'all' ? '#/runs' : `#/runs/filter/${key}`}" class="chip run-state" data-state="${key}"
            ${selected === key ? 'aria-current="page"' : ''}>${label} <span class="chip-count">${count}</span></a>`;
        }).join('')}
        ${recent.length === limit ? `<span class="tiny faint">Latest ${limit} runs</span>` : ''}
      </nav>
      <div class="run-filters-group">
        <span class="run-filters-label">Manual mark</span>
        <div class="run-filters-chips">
          <button type="button" class="chip mark-chip mark-chip--all ${selectedMark === 'all' ? 'on' : ''}" data-mark-filter="all">All <span class="chip-count">${counts.all ?? runs.length}</span></button>
          ${MARK_STATUSES.map((mark) => `<button type="button" class="chip mark-chip mark-chip--${mark.key} ${selectedMark === mark.key ? 'on' : ''}" data-mark-filter="${mark.key}">${mark.label} <span class="chip-count">${counts[mark.key] ?? 0}</span></button>`).join('')}
        </div>
      </div>
      ${flows.length > 1 ? `<div class="run-filters-group">
        <span class="run-filters-label">Flow</span>
        <div class="run-filters-chips">
          <button type="button" class="chip flow-chip ${selectedFlows.length ? '' : 'on'}" data-pick="">All flows</button>
          ${flows.map((f) => `<button type="button" class="chip flow-chip ${selectedFlows.includes(f.id) ? 'on' : ''}" data-pick="${f.id}" title="${esc(f.name)}"><span class="chip-lbl">${esc(f.name)}</span></button>`).join('')}
        </div>
      </div>` : ''}
      <div class="tag-filter-bar" id="run-tag-filter" hidden></div>
    </div>`;

  const listTable = `
    <table class="table runs-table">
      <thead><tr><th class="w-30"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Flow</th><th>Execution</th><th>Git</th><th>Manual mark</th><th>Start</th><th>Duration</th><th></th></tr></thead>
      <tbody>${runs.map((run) => `
        <tr data-run="${run.id}" data-filter-name="${esc(flowsById[run.flow_id]?.name || 'flow')}" class="pointer">
          <td><input type="checkbox" class="bulk-check" data-bulk-id="${run.id}" title="Select run"></td>
          <td><a href="#/runs/${esc(run.id)}"><b>${esc(flowsById[run.flow_id]?.name || 'flow')}</b></a>
            ${projectId ? '' : runChip(run, '', 'margin-left:6px')}
            ${run.context?.plan_run_id
              ? `<span class="chip ml-6" title="This run is one step of a plan">plan ${Number(run.context?.plan_step?.position ?? 0) + 1}/${run.context?.plan_step?.total ?? '?'}</span>`
              : ''}
            ${run.inputs?.task ? `<div class="tiny faint">${esc(String(run.inputs.task).slice(0, 60))}</div>` : ''}
            ${run.tags?.length ? `<div class="mt-4">${renderTags(run.tags)}</div>` : ''}</td>
          <td>${runStatus(run)}</td>
          <td>${gitMenu(run)}</td>
          <td>${markMenu(run)}</td>
          <td class="tiny">${fmtTime(run.started_at || run.created_at)}</td>
          <td class="tiny">${runDuration(run)}</td>
          <td class="tiny text-right nowrap">${runAction(run)} <button class="btn small ghost" data-edit-tags="${run.id}" title="Edit tags">Tags</button> <button class="btn small ghost" data-del="${run.id}" title="Delete this run">${icon('x', 13)}</button></td>
        </tr>`).join('')}</tbody>
    </table>`;

  // Tiles: the same runs as cards — data-run opens, data-del deletes, exactly
  // like the rows above (the delete handler stops the propagation itself).
  const gridHtml = `<div class="grid">${runs.map((run) => `
    <div class="card pointer" data-run="${run.id}" data-filter-name="${esc(flowsById[run.flow_id]?.name || 'flow')}">
      <div class="row"><input type="checkbox" class="bulk-check" data-bulk-id="${run.id}" title="Select run"><a href="#/runs/${esc(run.id)}"><b>${esc(flowsById[run.flow_id]?.name || 'flow')}</b></a>
        ${projectId ? '' : runChip(run, 'right')}
        ${run.context?.plan_run_id
          ? `<span class="chip right" title="This run is one step of a plan">plan ${Number(run.context?.plan_step?.position ?? 0) + 1}/${run.context?.plan_step?.total ?? '?'}</span>`
          : ''}</div>
      <div class="row wrap card-tags mt-8 mb-10">
        ${runStatus(run)}
        <span class="chip">${fmtTime(run.started_at || run.created_at)}</span>
        <span class="chip">${runDuration(run)}</span>
      </div>
      <div class="row wrap tiny faint">
        Git ${gitMenu(run)} Manual mark ${markMenu(run)}
        ${run.tags?.length ? renderTags(run.tags) : ''}
      </div>
      <p class="tiny faint mt-0 mb-10 minh-30">${esc((run.inputs?.task || '').slice(0, 140))}</p>
      <div class="row wrap card-foot">
        ${runAction(run)}
        <button class="btn small ghost right" data-edit-tags="${run.id}" title="Edit tags">Tags</button>
        <button class="btn small ghost" data-del="${run.id}" title="Delete this run">Delete</button>
      </div>
    </div>`).join('')}</div>`;

  ctx.view.innerHTML = filtersHtml +
    (runs.length
      ? filterBox('runs', 'Filter by flow name…') + bulkBarHtml() + (mode === 'list' ? listTable : gridHtml)
      : selected !== 'all' || runTagFilter.length
        ? emptyState('No matching runs', 'Select All or change the filters above.')
        : selectedMark !== 'all'
          ? emptyState(`No runs marked “${MARK_STATUSES.find((m) => m.key === selectedMark)?.label || selectedMark}”`,
            'Pick another manual mark above, or mark a run from the All list.')
          : selectedFlows.length
            ? emptyState('No runs for these flows yet', 'Pick other flows above, or run one of them.')
            : emptyState('No runs yet', 'Run a flow to see its history node by node.'));

  wireTagFilterBar(ctx.view.querySelector('#run-tag-filter'), {
    selected: runTagFilter,
    onChange: (next) => { runTagFilter = next; reload(); },
  });
  ctx.view.querySelectorAll('[data-edit-tags]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();
      const run = runs.find((r) => r.id === btn.dataset.editTags);
      if (run) openRunTagsModal(run, reload);
    };
  });
  wireFilter(ctx.view, 'runs');
  wireBulkBar(ctx.view, {
    selected: new Set(), projects,
    onDelete: async (ids) => {
      if (!await confirmAction(
        `Delete ${ids.length} run(s)? Their node runs, turns and chat sessions will be removed.`,
        'Delete')) return;
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.del(`/api/flow-runs/${id}`))), 'run', reload);
    },
    onMove: async (ids, projectId) => {
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.patch(`/api/flow-runs/${id}`, { project_id: projectId }))), 'run',
        reload);
    },
  });
  // Flow chips: toggle the flow in the server-side filter and reload. The
  // text filter survives on its own (filterBox keeps its text, wireFilter
  // re-applies it to the fresh rows).
  ctx.view.querySelectorAll('[data-pick]').forEach((chip) => {
    chip.onclick = () => {
      const id = chip.dataset.pick;          // '' = "All flows"
      const next = !id ? []
        : selectedFlows.includes(id)
          ? selectedFlows.filter((x) => x !== id)
          : [...selectedFlows, id];
      writeFlowPick(next);
      reload();
    };
  });
  // Mark-filter chips: narrow the server-side list and reload (the pick is
  // remembered, like the flow pick).
  ctx.view.querySelectorAll('[data-mark-filter]').forEach((chip) => {
    chip.onclick = () => {
      writeMarkPick(chip.dataset.markFilter);
      reload();
    };
  });
  wireTagMenus(ctx.view, reload);
  ctx.view.querySelectorAll('[data-run][data-filter-name]').forEach((row) => {
    row.onclick = (event) => {
      if (event.target.closest('select, input, button, a')) return;   // controls act on themselves
      ctx.navigate(`#/runs/${row.dataset.run}`);
    };
  });
  ctx.view.querySelectorAll('[data-del]').forEach((btn) => {
    btn.onclick = async (event) => {
      event.stopPropagation();                     // delete, not navigate
      if (!await confirmAction('Delete this run? Its node runs, turns and chat sessions will be removed.', 'Delete')) return;
      try {
        await api.del(`/api/flow-runs/${btn.dataset.del}`);
        toast('Run deleted', 'ok');
        reload();
      } catch (err) {
        toast(err.message || 'Delete failed', 'err');
      }
    };
  });
  const refreshBtn = document.getElementById('refresh');
  if (refreshBtn) refreshBtn.onclick = reload;
}

// --- rerun helpers -----------------------------------------------------------
// Which nodes run again when we start at `key`: the node itself and everything that
// (directly or not) depends on it. Mirrors `flows/order.py` on the server — the
// server is the authority, this only builds the confirmation text.
function isExecutable(kind) {
  return !['note'].includes(kind || 'agent');
}

function downstreamOf(graph, key, order = []) {
  const nodes = (graph?.nodes || []).filter((node) => node.key);
  const kindOf = Object.fromEntries(nodes.map((node) => [node.key, node.kind]));
  const next = Object.fromEntries(nodes.map((node) => [node.key, []]));
  // Only transitions, like `flow_edges` on the server: an edge touching a
  // note (or a self-loop / unknown endpoint) never carries the flow, so the
  // confirmation must not walk through a note to nodes behind it.
  (graph?.edges || []).filter(Boolean).forEach((edge) => {
    if (edge.from === edge.to || next[edge.from] === undefined
        || next[edge.to] === undefined) return;
    if (!isExecutable(kindOf[edge.from]) || !isExecutable(kindOf[edge.to])) return;
    next[edge.from].push(edge.to);
  });
  const seen = new Set();
  const stack = [key];
  while (stack.length) {
    const current = stack.pop();
    if (seen.has(current)) continue;
    seen.add(current);
    (next[current] || []).forEach((nodeKey) => stack.push(nodeKey));
  }
  const index = Object.fromEntries(order.map((nodeKey, position) => [nodeKey, position]));
  return nodes.map((node) => node.key)
    .filter((nodeKey) => seen.has(nodeKey) && isExecutable(kindOf[nodeKey]))
    // listed in the order they will actually run, like the server does it
    .sort((a, b) => (index[a] ?? Number.MAX_SAFE_INTEGER) - (index[b] ?? Number.MAX_SAFE_INTEGER));
}

function askRerun(label, keys, labels = {}) {
  return new Promise((resolve) => {
    let decided = false;
    const settle = (value) => {
      if (decided) return;
      decided = true;
      resolve(value);
    };
    modal({
      title: 'Run again from here?',
      body: `<p>Start <b>${esc(label)}</b> again. These steps will run, in this order:</p>
        <ol class="rerun-list">${keys.map((key) => `<li>${esc(labels[key] || key)}
          <span class="mono faint">${esc(key)}</span></li>`).join('')}</ol>
        <p class="tiny faint">Every step above stays as it is — its output is reused, so the
        rerun costs only the part that actually depends on this node.</p>`,
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => settle(false) },
        { label: 'Rerun', kind: 'primary', onClick: () => settle(true) },
      ],
      onClose: () => settle(false),
    });
  });
}

function shortText(value, limit = 220) {
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  if (text === undefined) return '—';
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

/** The leaf-by-leaf changes of one definition, rendered like the versions view. */
function diffRowsHtml(changes) {
  if (!changes.length) {
    return '<p class="hint">No differences in the definition '
      + '(node positions on the canvas do not count).</p>';
  }
  const badge = { added: '<span class="badge ok">added</span>',
                  removed: '<span class="badge err">removed</span>',
                  changed: '<span class="badge warn">changed</span>' };
  return changes.map((c) => `
    <div class="ver-diff-row">
      <span class="mono tiny">${esc(c.path)}</span>
      ${badge[c.op] || esc(c.op)}
      ${c.op !== 'added' ? `<span class="tiny faint" title="${esc(shortText(c.before, 4000))}">${esc(shortText(c.before))}</span>` : ''}
      ${c.op !== 'added' && c.op !== 'removed' ? '<span class="faint">→</span>' : ''}
      ${c.op !== 'removed' ? `<span class="tiny" title="${esc(shortText(c.after, 4000))}">${esc(shortText(c.after))}</span>` : ''}
    </div>`).join('');
}

/** The diff of one agent's stamped version against its current one. */
async function agentDiff(agent_id, entry) {
  const before = entry?.version, after = entry?.current_version;
  if (!before?.id || !after?.id || before.id === after.id) return [];
  const res = await api.get(
    `/api/agents/${agent_id}/versions/${before.id}/diff?against=${encodeURIComponent(after.id)}`);
  return res.changes || [];
}

// What a timeline node actually is, as a preview you can open by clicking its row:
// the prompt an agent node sends, the command a script node runs. The engine stores
// the rendered prompt in `outputs.prompt`, so a finished node shows the real text
// and a queued one shows the template it will render.
function previewBlocks(node, definition, agent, cmdsById) {
  const blocks = [];
  const kind = node.kind || 'agent';
  if (kind === 'agent') {
    const sent = ((node.outputs || {}).prompt || '').trim();
    const template = (definition.prompt || '').trim();
    const own = agent
      ? ((agent.system_prompt || '').trim() || (agent.skill_prompt || '').trim()) : '';
    if (sent) blocks.push({ label: 'Prompt sent to the agent', body: sent });
    else if (template) blocks.push({
      label: 'Node prompt', note: 'template — variables are filled in when it runs',
      body: template,
    });
    if (own) blocks.push({ label: `Agent prompt — ${agent.name}`, body: own });
    if (!sent && !template && !own) {
      blocks.push({ label: 'Prompt', note: 'none set', body: 'This node has no prompt.' });
    }
  } else if (kind === 'script') {
    const def = definition.command_id ? cmdsById[definition.command_id] : null;
    const command = (def ? def.command : (definition.command || '')).trim();
    const meta = [
      def ? `from the “${def.name}” command in the library`
        : definition.command_id ? '⚠ the referenced command no longer exists'
          : 'typed inline in this node',
      def?.runner_id ? `remote machine · ${def.runner_name || 'unknown'}` : 'this machine',
      `timeout ${def ? def.timeout_s : (definition.timeout_s || 900)}s`,
    ];
    blocks.push({
      label: def ? 'Command — from the command definition' : 'Command',
      body: command || '(empty)', meta: meta.join(' · '),
    });
  } else if (kind === 'approval') {
    blocks.push({ label: 'Approval message', body: (definition.message || '').trim() || '(none)' });
  } else if (kind === 'decision') {
    const cases = (definition.cases || []).map((c) => `${c.label}: ${c.when || ''}`).join('\n');
    blocks.push({ label: 'Decision cases', body: cases || '(none)' });
  } else if (kind === 'note') {
    blocks.push({ label: 'Note', body: (definition.note || '').trim() || '(none)' });
  }
  return blocks;
}

function previewHtml(blocks) {
  return blocks.map((block) => `<div class="tl-pv">
      <div class="tl-pv-label">${esc(block.label)}${
        block.note ? ` <span class="faint">${esc(block.note)}</span>` : ''}</div>
      <pre>${esc(block.body)}</pre>
      ${block.meta ? `<div class="tl-pv-meta">${esc(block.meta)}</div>` : ''}
    </div>`).join('');
}

/** What started a run by itself — a link to the trigger, when there is one to open. */
function triggerChip({ trigger, upstream, plan_step: planStep }) {
  const what = trigger.kind === 'flow_run'
    ? `after a run of “${esc(upstream?.flow_name || 'another flow')}”`
    : trigger.kind === 'plan'
      ? `step ${Number(planStep?.position ?? 0) + 1} of a plan`
      : `started by a ${esc(trigger.kind)} trigger`;
  return trigger.id
    ? `<a class="chip" href="#/planned/${esc(trigger.id)}" title="Open the trigger">${what} →</a>`
    : `<span class="chip" title="This run was not started by hand">${what}</span>`;
}

/** The runs a sub-flow or fan-out step started (one per item), known from their start. */
function childRuns({ outputs }) {
  if (outputs?.child_run_id) return [{ id: outputs.child_run_id }];
  const done = new Map((outputs?.structured?.results || [])
    .map((result) => [result.flow_run_id, result.status]));
  return [...(outputs?.children || [])].filter((child) => child?.id)
    .sort((a, b) => a.index - b.index)
    .map((child) => ({ id: child.id, index: child.index, status: done.get(child.id) }));
}

function reviewPanel(waiting, tools, byKey) {
  if (!waiting.length && !tools.length) return '';
  return `<section class="card run-review mb-14" tabindex="-1" aria-label="Needs review">
    <b>Needs review</b>
    ${waiting.map((node) => {
      const definition = byKey[node.node_key] || {};
      const conflict = node.outputs?.merge_conflict;
      const id = esc(node.id);
      return `<div class="run-decision">
        <div><b>${esc(definition.label || node.node_key)}</b>
          <div>${esc(conflict ? 'Merge conflict' : definition.message || 'Continue this flow?')}</div></div>
        ${conflict ? (conflict.pending_merge ? '<span>Waiting for merge</span>'
          : `<button class="btn primary" data-resolve-merge="${id}">Resolve merge conflict</button>`)
          : `<button class="btn primary" data-approve="${id}">Approve</button>
             <button class="btn danger" data-reject="${id}">Reject</button>`}
      </div>`;
    }).join('')}
    ${tools.map((tool) => `<div class="run-decision">
      <div><b>${esc(tool.tool_name)}</b><div>${esc(tool.note || '')}</div></div>
      <button class="btn primary" data-review-tool="${esc(tool.id)}">Review tool call</button>
    </div>`).join('')}
  </section>`;
}

async function detail(runId, ctx, action) {
  let socket = null;
  let diagram = null;

  async function load() {
    const data = await api.get(`/api/flow-runs/${runId}`);
    if (ctx.stale) return;            // the view changed in the meantime — leave the DOM alone
    const { flow_run: run, flow } = data;
    // A node whose turn still waits for a free slot is "queued", not "running".
    const nodes = data.node_runs.map((n) => (n.queued ? { ...n, status: 'queued' } : n));
    const graph = flow?.graph || {};
    const stepOf = data.steps || {};          // node key -> step number, from the server
    const orderIndex = Object.fromEntries((data.execution_order || [])
      .map((key, index) => [key, index]));
    // The timeline follows the execution order, not `created_at`: a row is created
    // when `_prepare` runs, which says nothing about when the node will run.
    const orderedNodes = [...nodes].sort((a, b) =>
      (orderIndex[a.node_key] ?? Number.MAX_SAFE_INTEGER)
      - (orderIndex[b.node_key] ?? Number.MAX_SAFE_INTEGER));
    const graphNodes = (graph.nodes || []);
    const byKey = Object.fromEntries(graphNodes.map((n) => [n.key, n]));
    const [agentCache, cmdCache, pending, runDefinition] = await Promise.all([
      api.get('/api/agents'), api.get('/api/commands'),
      api.get(`/api/approvals/pending?run_id=${runId}`),
      // the definition versions this run was launched with (null for old runs)
      api.get(`/api/flow-runs/${runId}/definition`).catch(() => null),
    ]);
    const agentDefs = Object.fromEntries(
      (runDefinition?.agents || []).map((entry) => [entry.entity_id, entry]));
    // A finished run may re-stamp its agents at the current definitions; a
    // running one must not — refreshing mid-flight would split the run
    // between two versions of the same agent.
    const terminal = ['succeeded', 'failed', 'cancelled'].includes(run.status);
    const staleEntries = Object.values(agentDefs).filter((entry) => entry.stale);
    if (ctx.stale) return;
    const agentsById = Object.fromEntries(agentCache.map((a) => [a.id, a]));
    const cmdsById = Object.fromEntries(cmdCache.map((c) => [c.id, c]));
    const ctxInfo = run.context || {};
    const waiting = terminal ? [] : orderedNodes.filter((node) => node.status === 'waiting');
    const tools = pending.filter((item) => item.kind === 'tool');
    const decisions = [...waiting, ...tools];

    ctx.setChrome(`Run · ${flow?.name || ''}`,
      `<button class="btn" id="back">← list</button>
       ${['running', 'pending'].includes(run.status) ? '<button class="btn danger" id="cancel-run">Stop</button>' : ''}
       <button class="btn danger" id="delete-run">Delete</button>`,
      infoButton(`The diagram is drawn exactly like the editor — the graph this run was launched with, in status colours. Click a node to jump to its step on the timeline below; double-click an agent node to open that agent in the flow editor. Rerunning from a node replays that node and everything downstream of it; the earlier steps keep their results, so a fix in step 3 does not cost steps 1–2. When a version chip is shown, it opens the exact definition snapshot this run was launched with.`));

    const diagramView = diagram?.view();    // read before the redraw drops the old one
    ctx.view.innerHTML = `
      <div class="card mb-14">
        <div class="row wrap">
          ${executionHtml(execution(run, decisions), decisions.length)}
          <span class="tiny faint">Git</span>${gitMenu(run)}
          <span class="tiny faint">Manual mark</span>${markMenu(run)}
          ${run.tags?.length ? renderTags(run.tags) : ''}
          <button class="btn small ghost" id="edit-run-tags" title="Edit tags">Tags</button>
          <span class="chip">start ${fmtTime(run.started_at)}</span>
          <span class="chip">Duration ${runDuration(run)}</span>
          <span class="chip">${Object.keys(run.inputs || {}).length} inputs</span>
          ${runDefinition?.flow?.version
            ? `<button class="btn small ghost" id="run-flow-version" title="The flow definition this run was launched with — view it, compare it with today's, roll back">${icon('history', 11)} flow v${runDefinition.flow.version.version_no}${runDefinition.flow.current_version && runDefinition.flow.version.id !== runDefinition.flow.current_version.id ? ' · changed since' : ''}</button>` : ''}
          ${terminal && staleEntries.length
            ? `<button class="btn small" id="update-all-agents" title="Re-stamp every agent that changed since this run launched — the graph and the versions already executed stay untouched">${icon('refresh', 11)} Update all agents (${staleEntries.length})</button>` : ''}
          ${ctxInfo.trigger ? triggerChip(ctxInfo) : ''}
          ${ctxInfo.worktree_path ? `<span class="chip mono" title="${esc(ctxInfo.worktree_path)}">worktree: …${esc(ctxInfo.worktree_path.slice(-28))}</span>` : ''}
          ${ctxInfo.worktree_path && run.status === 'succeeded'
            ? `<input type="text" id="merge-target" class="mono w-150"
                 value="${esc(ctxInfo.target_branch || '')}" placeholder="target branch"
                 title="Branch to merge into — prefilled from the run's start; empty = flow default / main">
               <button class="btn small" id="merge-run" title="Merge the worktree of this run into the typed target branch">merge into →</button>` : ''}
          <div class="right row">
            ${ctxInfo.diff_stat ? `<button class="btn small" id="diff-btn">diff</button>` : ''}
            ${run.parent_run_id
              ? `<a class="btn small ghost" href="#/runs/${esc(run.parent_run_id)}"
                  title="The run whose step “${esc(run.parent_node_id || '')}” runs this one">↑ parent run</a>`
              : ''}
            ${ctxInfo.upstream?.flow_run_id
              ? '<button class="btn small ghost" id="upstream-run" title="The run whose finish started this one">↑ upstream run</button>'
              : ''}
            ${ctxInfo.plan_run_id
              ? '<button class="btn small ghost" id="plan-run-btn" title="The plan this run is one step of">↑ plan</button>'
              : ''}
            ${flow ? `<a class="btn small ghost" href="#/flows/${esc(flow.id)}"
              title="Open “${esc(flow.name)}” in the flow editor">open flow →</a>` : ''}
            <button class="btn small ghost" id="reload-btn">Refresh</button>
          </div>
        </div>
        ${run.error ? `<div class="notice err mt-10">${esc(run.error)}</div>` : ''}
        ${data.waiting_for ? `<div class="notice warn mt-10">${esc(data.waiting_for)}</div>` : ''}
        ${Object.keys(run.inputs || {}).length ? `<details class="tool mt-10">
            <summary>flow inputs</summary><div class="tools-body">${esc(JSON.stringify(run.inputs, null, 2))}</div></details>` : ''}
        ${ctxInfo.worktree_error ? `<div class="notice warn mt-10">Worktree unavailable: ${esc(ctxInfo.worktree_error)}</div>` : ''}
      </div>

      ${reviewPanel(waiting, tools, byKey)}
      <div class="card mb-14">
        <div class="row wrap mb-8">
          <b class="fs-13">Flow timeline</b>
          <span class="tiny faint">steps in execution order — click a node to jump to it, click a row to see its prompt or command; scroll over the diagram to zoom, drag it to pan, double-click an agent node to open it in the flow editor</span>
          <div class="right row wrap gap-10">
            ${Object.entries({
              succeeded: icon('check', 12), running: icon('runs', 12),
              waiting: icon('approval', 12), failed: icon('x', 12),
              pending: icon('clock', 12), skipped: icon('skip', 12),
            })
              .filter(([key]) => nodes.some((node) => node.status === key
                || (key === 'pending' && node.status === 'queued')))
              .map(([key, ico]) => `<span class="tiny faint row gap-4">${ico} ${key === 'pending' ? 'queued' : key === 'running' ? 'running' : key === 'waiting' ? 'waiting for approval' : key === 'succeeded' ? 'succeeded' : key === 'failed' ? 'failed' : 'skipped'}</span>`)
              .join('')}
          </div>
        </div>
        <div id="fd-host"></div>
      </div>

      <div class="timeline">
        ${orderedNodes.map((node) => {
          const definition = byKey[node.node_key] || {};
          const agent = definition.agent_id ? agentsById[definition.agent_id] : null;
          const agentDef = definition.agent_id ? agentDefs[definition.agent_id] : null;
          const outputs = node.outputs || {};
          const text = outputs.text || '';
          const structured = outputs.structured;
          const step = stepOf[node.node_key];
          const preview = previewHtml(previewBlocks(node, definition, agent, cmdsById));
          const children = childRuns(node);
          return `<div class="tl-item" data-tl="${esc(node.node_key)}">
            <div class="tl-ico">${
              node.kind === 'approval' ? icon('approval', 16) : node.kind === 'script' ? icon('script', 16)
                : node.kind === 'subflow' ? icon('subflow', 16) : node.kind === 'foreach' ? icon('repeat', 16)
                  : (agent?.emoji ? esc(agent.emoji) : icon('agent', 16))
            }${step ? `<span class="tl-step" title="step ${step}">${step}</span>` : ''}</div>
            <div class="flex1">
              <div class="row wrap">
                <span class="key">${esc(definition.label || node.node_key)}</span>
                <span class="tiny faint mono">${esc(node.node_key)}</span>
                ${statusBadge(node.status)}
                <span class="tiny faint">${node.attempt > 1 ? `attempt ${node.attempt}` : ''}</span>
                <div class="right row">
                  ${node.kind === 'subflow' && children.length
                    ? `<a class="btn small ghost" href="#/runs/${esc(children[0].id)}"
                        title="The run of the sub-flow">sub-flow run →</a>` : ''}
                  ${agentDef?.version
                    ? `<button class="btn small ghost" data-agent-version="${esc(definition.agent_id)}" title="The agent definition this node ran with — view it, compare with today's, roll back">${icon('history', 12)} agent v${agentDef.version.version_no}${agentDef.stale ? ' · changed since' : ''}</button>` : ''}
                  ${agentDef?.stale && terminal
                    ? `<button class="btn small" data-refresh-agent="${esc(definition.agent_id)}" data-refresh-node="${esc(node.node_key)}" title="This agent changed since the run launched — update the run's stamp to the current definition and rerun from here">${icon('refresh', 12)} update</button>` : ''}
                  ${node.turn_id ? `<button class="btn small ghost" data-turn="${node.turn_id}">transcript</button>` : ''}
                  ${node.session_id ? `<button class="btn small ghost" data-chat="${node.session_id}" title="Open this session in Chats">open in chats</button>` : ''}
                  ${waiting.includes(node) ? '<button class="btn small primary" data-review>Review</button>' : ''}
                  ${['failed', 'cancelled', 'skipped'].includes(node.status)
                    ? `<button class="btn small" data-retry="${node.id}">Retry</button>` : ''}
                  ${isExecutable(node.kind)
                    ? `<button class="btn small ghost" data-rerun-node="${esc(node.node_key)}"
                        title="Run again from this node: it and everything that depends on it">${icon('rerun', 12)} rerun from here</button>` : ''}
                </div>
              </div>
              <div class="meta">
                ${agent ? `${esc(agent.name)} · ${esc(agent.engine)}` : esc(node.kind)}
                ${node.started_at && node.status !== 'queued'
                  ? ` · ${fmtDuration(node.started_at, node.finished_at)}` : ''}
                ${node.session_id ? ` · session <span class="mono">${esc(node.session_id.slice(0, 8))}</span>` : ''}
              </div>
              ${node.waiting_for ? `<div class="tiny faint">waiting: ${esc(node.waiting_for)}</div>` : ''}
              ${node.kind === 'foreach' && children.length ? `<div class="row wrap tiny faint gap-4 mt-6">
                item runs: ${children.map((child) => `<a class="chip" href="#/runs/${esc(child.id)}"
                  title="The run of item ${child.index + 1}">#${child.index + 1}${
                    child.status ? ` · ${esc(child.status)}` : ''} →</a>`).join('')}
              </div>` : ''}
              ${preview ? `<div class="tl-preview" hidden>${preview}</div>` : ''}
              ${definition.message && node.kind === 'approval' ? `<div class="notice warn mt-8">${esc(definition.message)}</div>` : ''}
              ${structured ? `<details class="tool mt-8"><summary>structured output</summary><div class="tools-body">${esc(JSON.stringify(structured, null, 2))}</div></details>` : ''}
              ${text ? `<details class="tool mt-8"><summary>answer (${text.length} characters)</summary><div class="tools-body">${esc(text.slice(0, 6000))}</div></details>` : ''}
              ${node.error ? `<div class="notice err mt-8">${esc(node.error)}</div>` : ''}
            </div>
          </div>`;
        }).join('') || '<div class="tiny faint">no nodes</div>'}
      </div>`;

    // Double-clicking an agent node jumps to that agent in the flow editor:
    // the pending highlight is one-shot (sessionStorage) and the editor
    // consumes it once its canvas is drawn. Anything that cannot be opened
    // says so instead of navigating somewhere wrong.
    function openAgentInFlow(key) {
      const definition = byKey[key];
      if (!definition || (definition.kind || 'agent') !== 'agent' || !definition.agent_id) {
        toast(`“${definition?.label || key}” is not an agent node — double-click an agent step to open it in the flow`, 'err');
        return;
      }
      if (!flow?.id) {
        toast('This run has no source flow to open', 'err');
        return;
      }
      try {
        sessionStorage.setItem(FLOW_HIGHLIGHT_KEY, JSON.stringify({
          flow_id: flow.id, node_key: key, agent_id: definition.agent_id, ts: Date.now(),
        }));
      } catch { /* storage unavailable — the flow still opens, just without the highlight */ }
      const target = `#/flows/${flow.id}`;
      if (location.hash === target) {
        // Setting the same hash fires no hashchange — step aside first so
        // the route actually re-runs and the pending highlight is consumed.
        history.replaceState(null, '', '#/flows');
      }
      ctx.navigate(target);
    }

    diagram = mountFlowDiagram(document.getElementById('fd-host'), {
      view: diagramView,
      graph,
      nodeRuns: nodes,
      agents: agentCache,
      steps: stepOf,
      over: ['succeeded', 'failed', 'cancelled'].includes(run.status),
      onDoublePick: (key) => openAgentInFlow(key),
      onPick: (key) => {
        const row = ctx.view.querySelector(`.tl-item[data-tl="${key}"]`);
        if (!row) return;
        row.scrollIntoView({ block: 'center', behavior: 'smooth' });
        row.classList.add('hl');
        setTimeout(() => row.classList.remove('hl'), 1600);
        const pv = row.querySelector('.tl-preview');
        if (pv && pv.hidden) togglePreview(row);
      },
      onRerun: (key) => rerunFrom(key),
      // same handler as the timeline's update buttons — one modal, one POST
      onRefreshAgent: terminal ? (agent_id, node_key) => refreshAgent(agent_id, node_key) : null,
      staleAgents: new Set(staleEntries.map((entry) => entry.entity_id)),
    });

    // Clicking a timeline row toggles its preview (prompt / command). Clicks on the
    // row's own controls — buttons, the transcript/chat links, output <details> — pass through.
    function togglePreview(row) {
      const pv = row.querySelector('.tl-preview');
      if (!pv) return;
      pv.hidden = !pv.hidden;
      row.classList.toggle('sel', !pv.hidden);
    }
    ctx.view.querySelectorAll('.tl-item[data-tl]').forEach((row) => {
      row.onclick = (event) => {
        if (event.target.closest('button, a, details, summary')) return;
        togglePreview(row);
      };
    });

    // "what exactly ran then?" — the definition versions pinned to this run
    const flowVersionBtn = document.getElementById('run-flow-version');
    if (flowVersionBtn) {
      flowVersionBtn.onclick = () => openVersions({
        kind: 'flow', id: run.flow_id, name: flow?.name || '',
        versionId: runDefinition?.flow?.version?.id || null,
      });
    }
    ctx.view.querySelectorAll('[data-agent-version]').forEach((b) => {
      b.onclick = () => openVersions({
        kind: 'agent', id: b.dataset.agentVersion,
        name: agentsById[b.dataset.agentVersion]?.name || '',
        versionId: agentDefs[b.dataset.agentVersion]?.version?.id || null,
      });
    });

    async function rerunFrom(key) {
      const keys = downstreamOf(graph, key, data.execution_order || []);
      const label = byKey[key]?.label || key;
      if (!keys.length) {
        toast(`“${label}” has nothing to rerun — it is not an executable node, or it is not in this run's graph`, 'err');
        return;
      }
      const labels = Object.fromEntries(graphNodes.map((node) => [node.key, node.label || node.key]));
      if (!await askRerun(label, keys, labels)) return;
      try {
        const result = await api.post(`/api/flow-runs/${runId}/rerun`, { node_key: key });
        toast(`Rerun started from ${label} — ${result.rerun.length} step(s) go again`, 'ok');
        await load();
      } catch (err) {
        toast(err.message || 'Rerun failed', 'err');
      }
    }

    // Re-stamp one agent of this run at its current definition. The diff is
    // shown first — the user confirms the change before the stamp moves.
    // Already-queued turns keep their pin; only the next rerun uses the new one.
    async function refreshAgent(agent_id, node_key) {
      const entry = agentDefs[agent_id];
      const name = agentsById[agent_id]?.name || 'agent';
      let changes;
      try {
        changes = await agentDiff(agent_id, entry);
      } catch (err) {
        toast(err.message || 'Could not load the difference', 'err');
        return;
      }
      modal({
        title: `Update agent in this run · ${name}`,
        wide: true,
        body: `<p class="hint mt-0 mb-12">The run launched with
          <b>v${entry?.version?.version_no ?? '?'}</b>; the current definition is
          <b>v${entry?.current_version_no ?? entry?.current_version?.version_no ?? '?'}</b>.
          Updating moves this run's stamp to the current definition — the graph,
          the flow version and everything already executed stay as they are.</p>
          ${diffRowsHtml(changes)}`,
        actions: [
          { label: 'Cancel', kind: 'ghost' },
          { label: 'Update agent in this run', kind: 'primary', onClick: async () => {
            const res = await api.post(`/api/flow-runs/${runId}/agents/${agent_id}/refresh`);
            toast(res.updated
              ? `${name} updated — the run now launches with v${res.version?.version_no}`
              : `${name} is already up to date`, 'ok');
            // A refresh alone changes only the stamp; restart the work from
            // the refreshed node (and everything downstream of it) so the new
            // definition actually runs. The rerun's own confirmation lists
            // exactly what will go again — if there is nothing downstream,
            // fall back to a plain reload instead of a silent no-op.
            if (res.updated) {
              const target = node_key
                || graphNodes.find((node) => node.agent_id === agent_id)?.key;
              if (target && downstreamOf(graph, target, data.execution_order || []).length) {
                await rerunFrom(target);
              }
            }
            await load();
          } },
        ],
      });
    }

    // Re-stamp every stale agent of this run at once. Up-to-date agents are
    // skipped server-side; a deleted or archived one is reported, not fatal.
    async function refreshAllAgents() {
      const diffs = await Promise.all(staleEntries.map(async (entry) => {
        try {
          return [entry.entity_id, await agentDiff(entry.entity_id, entry)];
        } catch { return [entry.entity_id, null]; }
      }));
      const byAgent = Object.fromEntries(diffs);
      modal({
        title: 'Update all agents in this run',
        wide: true,
        body: `<p class="hint mt-0 mb-12">${staleEntries.length} agent(s)
          changed since this run launched. Updating moves each of their stamps to
          the current definition; the graph and everything already executed stay
          as they are.</p>
          ${staleEntries.map((entry) => `<details class="tool mb-8">
            <summary><b>${esc(agentsById[entry.entity_id]?.name || 'agent')}</b>
              <span class="mono tiny">v${entry.version?.version_no ?? '?'} → v${
                entry.current_version_no ?? entry.current_version?.version_no ?? '?'}</span></summary>
            <div class="tools-body">${byAgent[entry.entity_id] === null
              ? '<p class="hint">The difference could not be loaded.</p>'
              : diffRowsHtml(byAgent[entry.entity_id])}</div></details>`).join('')}`,
        actions: [
          { label: 'Cancel', kind: 'ghost' },
          { label: `Update ${staleEntries.length} agent(s)`, kind: 'primary', onClick: async () => {
            const res = await api.post(`/api/flow-runs/${runId}/agents/refresh-all`);
            const parts = ['updated', 'current', 'missing', 'archived']
              .map((status) => {
                const names = (res.results || []).filter((r) => r.status === status)
                  .map((r) => r.name || r.agent_id.slice(0, 8));
                return names.length ? `${names.length} ${status}: ${names.join(', ')}` : '';
              }).filter(Boolean);
            toast(parts.join(' · ') || 'Nothing to refresh',
                  (res.results || []).some((r) => r.status === 'updated') ? 'ok' : '');
            await load();
          } },
        ],
      });
    }

    const panel = ctx.view.querySelector('.run-review');
    ctx.view.querySelectorAll('[data-review]').forEach((btn) => {
      btn.onclick = () => panel.focus();
    });
    if (action === 'review') panel?.focus();
    if (action === 'retry') {
      const failed = orderedNodes.find((node) => node.status === 'failed');
      if (failed) ctx.view.querySelector(`[data-retry="${CSS.escape(failed.id)}"]`)?.focus();
    }
    action = null;
    document.getElementById('back').onclick = () => ctx.navigate('#/runs');
    document.getElementById('reload-btn').onclick = () => load();
    const editRunTagsBtn = document.getElementById('edit-run-tags');
    if (editRunTagsBtn) editRunTagsBtn.onclick = () => openRunTagsModal(run, load);
    wireTagMenus(ctx.view, load);
    const upstreamBtn = document.getElementById('upstream-run');
    if (upstreamBtn) {
      upstreamBtn.onclick = () => ctx.navigate(`#/runs/${ctxInfo.upstream.flow_run_id}`);
    }
    const planBtn = document.getElementById('plan-run-btn');
    if (planBtn) {
      planBtn.onclick = () => ctx.navigate(`#/planned/runs/${ctxInfo.plan_run_id}`);
    }

    const mergeBtn = document.getElementById('merge-run');
    if (mergeBtn) {
      mergeBtn.onclick = async () => {
        const typed = document.getElementById('merge-target')?.value.trim() || '';
        if (!await confirmAction(`Merge the branch of this run into “${esc(typed || ctxInfo.target_branch || 'its target branch')}”? The repository will be switched to that branch first.`, 'Merge')) return;
        try {
          const result = await api.post(`/api/flow-runs/${runId}/merge`,
            typed ? { target_branch: typed } : {});
          if (result.conflict) {
            const { openMergeResolver } = await import('./merge-resolver.js');
            await openMergeResolver({ kind: 'flow', id: runId, onDone: () => location.reload() });
            return;
          }
          toast('Changes from the flow merged', 'ok');
          modal({
            title: 'Merged into the repository',
            wide: true,
            body: `<p class="tiny faint mono">${esc(result.repo)} (${esc(result.target || 'target')}) ← ${esc(result.branch)}</p>
              <pre class="prewrap fs-12">${esc(result.output || 'done')}</pre>`,
            actions: [{ label: 'Close', kind: 'ghost' }],
          });
        } catch (err) {
          modal({
            title: 'Merge failed',
            wide: true,
            body: `<p class="tiny faint">The repository was left untouched — resolve the conflicts and merge again.</p>
              <pre class="prewrap fs-12">${esc(err.message || 'Merge failed')}</pre>`,
            actions: [{ label: 'Close', kind: 'ghost' }],
          });
        }
      };
    }
    const cancelBtn = document.getElementById('cancel-run');
    if (cancelBtn) cancelBtn.onclick = async () => {
      if (!await confirmAction('Stop this run? The step in progress is terminated and the flow will not continue.', 'Stop')) return;
      try {
        await api.post(`/api/flow-runs/${runId}/cancel`);
        toast('Flow stopped');
        load();
      } catch (err) {
        toast(err.message || 'Could not stop the flow', 'err');
      }
    };
    const deleteBtn = document.getElementById('delete-run');
    if (deleteBtn) deleteBtn.onclick = async () => {
      if (!await confirmAction('Delete this run? Its node runs, turns and chat sessions will be removed.', 'Delete')) return;
      try {
        await api.del(`/api/flow-runs/${runId}`);
        socket?.close();
        socket = null;
        toast('Run deleted', 'ok');
        ctx.navigate('#/runs');
      } catch (err) {
        toast(err.message || 'Delete failed', 'err');
      }
    };
    const diffBtn = document.getElementById('diff-btn');
    if (diffBtn) diffBtn.onclick = async () => {
      const diff = await api.get(`/api/flow-runs/${runId}/diff`);
      modal({
        title: 'Run diff', wide: true,
        body: `<pre class="prewrap fs-11-5">${esc(diff.stat || '')}</pre>
          <pre class="prewrap fs-11-5">${esc(diff.patch || 'no changes')}</pre>`,
        actions: [{ label: 'Close', kind: 'ghost' }],
      });
    };
    ctx.view.querySelectorAll('[data-turn]').forEach((btn) => {
      btn.onclick = () => showTurn(btn.dataset.turn);
    });
    ctx.view.querySelectorAll('[data-chat]').forEach((btn) => {
      btn.onclick = () => {
        localStorage.setItem('orch_chat_origin', 'flow');   // so the session shows in the sidebar
        ctx.navigate(`#/chat/${btn.dataset.chat}`);
      };
    });
    ctx.view.querySelectorAll('[data-resolve-merge]').forEach((btn) => {
      btn.onclick = async () => {
        const { openMergeResolver } = await import('./merge-resolver.js');
        await openMergeResolver({ kind: 'node', id: runId, nodeId: btn.dataset.resolveMerge,
          onDone: () => setTimeout(load, 400) });
      };
    });
    ctx.view.querySelectorAll('[data-review-tool]').forEach((btn) => {
      btn.onclick = async () => {
        const path = `/api/approvals/${btn.dataset.reviewTool}`;
        try {
          const tool = await api.get(path);
          if (ctx.stale) return;
          if (tool.status !== 'pending') {
            toast(`Request is already ${tool.status}`);
            return load();
          }
          const decide = async (decision) => {
            const result = await api.post(`${path}/decide`, { decision, remember: false });
            toast(`Tool call: ${result.status}`);
            if (!ctx.stale) await load();
          };
          modal({
            title: `Review tool call: ${tool.tool_name}`,
            body: `<p>${esc(tool.note || '')}</p><pre class="prewrap">${esc(JSON.stringify(tool.tool_input, null, 2))}</pre>`,
            actions: [
              { label: 'Cancel', kind: 'ghost' },
              { label: 'Deny', kind: 'danger', onClick: () => decide('deny') },
              { label: 'Allow once', kind: 'primary', onClick: () => decide('allow') },
            ],
          });
        } catch (err) { toast(err.message, 'err'); }
      };
    });
    ctx.view.querySelectorAll('[data-approve], [data-reject]').forEach((btn) => {
      btn.onclick = async () => {
        const approve = !!btn.dataset.approve;
        const id = btn.dataset.approve || btn.dataset.reject;
        const message = approve ? 'Approve this step? The flow continues from it.'
          : 'Reject this step? The flow will not continue past it.';
        if (!await confirmAction(message, approve ? 'Approve' : 'Reject') || ctx.stale) return;
        const buttons = btn.closest('.run-decision').querySelectorAll('button');
        buttons.forEach((button) => { button.disabled = true; });
        try {
          await api.post(`/api/node-runs/${id}/approve`, approve ? { decision: 'approved' }
            : { decision: 'rejected', note: 'rejected in the UI' });
          toast(approve ? 'Approved' : 'Rejected', 'ok');
          setTimeout(load, 400);
        } catch (err) {
          toast(err.message || 'Could not save the decision', 'err');
          buttons.forEach((button) => { button.disabled = false; });
        }
      };
    });
    ctx.view.querySelectorAll('[data-retry]').forEach((btn) => {
      btn.onclick = async () => {
        if (!await confirmAction('Retry this step? It goes back to the queue and runs again.', 'Retry')) return;
        btn.disabled = true;
        try {
          await api.post(`/api/node-runs/${btn.dataset.retry}/retry`);
          toast('The node went back to the queue');
        } catch (err) {
          toast(err.message || 'Retry failed', 'err');
        }
        setTimeout(load, 400);
      };
    });
    ctx.view.querySelectorAll('[data-rerun-node]').forEach((btn) => {
      btn.onclick = () => rerunFrom(btn.dataset.rerunNode);
    });
    ctx.view.querySelectorAll('[data-refresh-agent]').forEach((btn) => {
      btn.onclick = () => refreshAgent(btn.dataset.refreshAgent, btn.dataset.refreshNode);
    });
    const updateAllBtn = document.getElementById('update-all-agents');
    if (updateAllBtn) updateAllBtn.onclick = () => refreshAllAgents();

    if (['running', 'pending'].includes(run.status)) {
      if (!socket) {
        socket = openSocket(`/ws/flows/${runId}`);
        socket.onmessage = (message) => {
          const data = JSON.parse(message.data);
          if (data.kind && data.kind !== 'ping') setTimeout(load, 500);
        };
        socket.onclose = () => { socket = null; };
      }
    } else {
      socket?.close();
      socket = null;
    }
  }

  async function showTurn(turnId) {
    const turn = await api.get(`/api/turns/${turnId}`);
    // Same 5000-event page cap as the chat: walk the pages so long
    // turns are not cut off in the debug view either.
    const events = [];
    let since = 0;
    while (true) {
      const page = await api.get(`/api/turns/${turnId}/events?since=${since}&limit=5000`);
      if (!page.length) break;
      events.push(...page);
      const lastSeq = Math.max(...page.map((e) => e.seq || 0));
      if (lastSeq <= since || page.length < 5000) break;
      since = lastSeq;
    }
    const lines = events.map((e) => {
      const payload = e.payload || {};
      const body = payload.text ? payload.text
        : payload.message ? payload.message
          : payload.input ? JSON.stringify(payload.input)
            : JSON.stringify(payload).slice(0, 500);
      return `[${e.seq}] ${e.type}\n${body}\n`;
    }).join('\n');
    modal({
      title: `Turn ${turnId.slice(0, 8)} — ${turn.status}`,
      wide: true,
      body: `<pre class="prewrap fs-11-5">${esc(lines || 'no events')}</pre>`,
      actions: [{ label: 'Close', kind: 'ghost' }],
    });
  }

  await load();
}
