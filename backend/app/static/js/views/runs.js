import { approvalRowHtml, wireApprovals } from '../approvals.js';
import { duelHtml, wireDuel } from '../agent-duel.js';
import { pullRequestHtml, wirePullRequest } from '../pull-request.js';
import { api, openSocket } from '../api.js';
import {
  esc, icon, modal, statusBadge, approvalChip, toast, fmtTime, fmtDuration, emptyState,
  confirmAction, money, viewMode, wireViewToggle, wireFilter, infoButton, wireBulkBar, bulkReport,
  listBar, makeResizable, moreMenu,
} from '../ui.js';
import { confirmDeleteWithImpact, fetchBulkDeleteImpact, purgeQuery } from '../delete-impact.js';
import { currentProjectId, getProjects } from '../context.js';
import { md } from '../md.js';
import { diffHtml, statHtml } from '../diff-view.js';
import { mountFlowDiagram, FLOW_HIGHLIGHT_KEY } from './flow-diagram.js';
import { openVersions } from './versions.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';
import { inSight, pinToggle, thingMenu } from '../marks.js';
import { emptyInputsText } from '../run-form.js';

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
  { key: 'not-run', label: 'No mark' },
  { key: 'in-progress', label: 'In progress' },
  { key: 'running', label: 'Running' },
  { key: 'done', label: 'Done' },
  { key: 'failed', label: 'Failed' },
];
const MARK_PICK_KEY = 'orch_run_mark_status';

// The state the engine gives a run. "Needs approval" is not one of its own: it is an
// unfinished run with a decision pending, so it is told apart here.
const RUN_STATES = {
  waiting: { label: 'Needs approval', status: ['pending', 'running', 'waiting'] },
  running: { label: 'Running', status: ['pending', 'running', 'waiting'] },
  succeeded: { label: 'Done', status: ['succeeded'] },
  failed: { label: 'Failed', status: ['failed'] },
  cancelled: { label: 'Cancelled', status: ['cancelled'] },
};
let runStateFilter = '';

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

const STEP_ICONS = { approval: 'approval', script: 'script', subflow: 'subflow', foreach: 'repeat',
  decision: 'decision', pull_request: 'pull', note: 'note' };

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

/** One git state as a coloured tag — same dot-and-label language as the marks. */
function gitTag(key) {
  const item = GIT_STATUSES.find((entry) => entry.key === key) || GIT_STATUSES[0];
  return `<span class="git-tag git-tag--${item.key}" title="Git status: ${item.label}">${item.label}</span>`;
}

/** One mark as a coloured tag — the same visual language as the status badges. */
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

export async function runsView(args, ctx) {
  const runId = args[0];
  if (runId) return detail(runId, ctx);

  const projectId = currentProjectId();
  const qs = projectId ? `&project_id=${encodeURIComponent(projectId)}` : '';
  const mode = viewMode('runs', 'list');
  ctx.setChrome('Runs', '',
    infoButton(`A <b>run</b> is one execution of a flow. Open one to see its diagram, the answer of every step and
      the changes it made. A <b>mark</b> is your own note on a run (done, failed, in progress…) — it changes nothing in the run itself.`));
  wireViewToggle(() => runsView(args, ctx));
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
  const countsQs = `&archived=false${qs}${flowQs}${tagQs}`.replace(/^&/, '?');
  const stateQs = (RUN_STATES[runStateFilter]?.status || []).map((s) => `&status=${s}`).join('');
  const [found, counts] = await Promise.all([
    api.get(`/api/flow-runs?archived=false&limit=${limit}${qs}${flowQs}${markQs}${tagQs}${stateQs}`),
    api.get(`/api/flow-runs/mark-status-counts${countsQs}`),
  ]);
  if (ctx.stale) return;
  const pendingByRun = {};
  pending.forEach((a) => {
    if (a.run_id) (pendingByRun[a.run_id] = pendingByRun[a.run_id] || []).push(a);
  });
  const waits = (run) => (pendingByRun[run.id] || []).length > 0;
  const runs = runStateFilter === 'waiting' ? found.filter(waits)
    : runStateFilter === 'running' ? found.filter((run) => !waits(run)) : found;
  const projectName = (id) => (projects.length ? projects : getProjects())
    .find((p) => p.id === id)?.name || 'project';
  // Where a run worked: its own project (a global flow has none), else the flow's.
  const runChip = (run, cls = '', style = '') => {
    const id = run.project_id || flowsById[run.flow_id]?.project_id;
    return id
      ? `<span class="chip proj ${cls}" style="${style}">${icon('folder', 11)}<span class="chip-lbl">${esc(projectName(id))}</span></span>`
      : `<span class="chip glob ${cls}" style="${style}">${icon('globe', 11)}<span class="chip-lbl">global</span></span>`;
  };
  // The filters: by flow and by the hand-set mark, each with how many runs carry it.
  const filtersHtml = `
      ${flows.length > 1 ? `<select data-flow-filter aria-label="Flow">
        <option value="">All flows</option>
        ${inSight(flows, ...selectedFlows).map((f) => `<option value="${f.id}" ${selectedFlows.includes(f.id) ? 'selected' : ''}>${esc(f.name)}</option>`).join('')}
      </select>` : ''}
      <select data-state-filter aria-label="Status">
        <option value="">Any status</option>
        ${Object.entries(RUN_STATES).map(([key, state]) => `<option value="${key}" ${key === runStateFilter ? 'selected' : ''}>${state.label}</option>`).join('')}
      </select>
      <select data-mark-filter aria-label="Mark">
        <option value="all">Any mark (${counts.all ?? runs.length})</option>
        ${MARK_STATUSES.map((mark) => `<option value="${mark.key}" ${selectedMark === mark.key ? 'selected' : ''}>${mark.label} (${counts[mark.key] ?? 0})</option>`).join('')}
      </select>`;
  const runMenu = (run) => thingMenu('run', run, [
    { label: 'Open', attrs: `data-open-run="${run.id}"`, icon: 'runs' },
    { label: 'Edit tags', attrs: `data-edit-tags="${run.id}"`, icon: 'tag' },
    '-',
    { label: 'Delete', attrs: `data-del="${run.id}"`, icon: 'x', danger: true },
  ]);
  const runState = (run) => {
    const waiting = (pendingByRun[run.id] || []).length;
    return waiting ? approvalChip(waiting) : statusBadge(run.status);
  };
  const runName = (run) => esc(flowsById[run.flow_id]?.name || 'flow');
  const runPlan = (run) => (run.context?.plan_run_id
    ? `<span class="chip" title="This run is one step of a plan">plan ${Number(run.context?.plan_step?.position ?? 0) + 1}/${run.context?.plan_step?.total ?? '?'}</span>` : '');
  // Git says something only about a run that worked on its own branch.
  const runGit = (run) => (run.context?.worktree_path || run.context?.isolate ? gitMenu(run) : '');

  const listTable = `
    <table class="table">
      <thead><tr><th class="w-30"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Flow</th><th>Status</th><th>Mark</th><th>Git</th><th>Started</th><th>Duration</th><th></th></tr></thead>
      <tbody>${runs.map((run) => `
        <tr data-run="${run.id}" data-filter-name="${runName(run)}" data-card="[data-open-run]" tabindex="0">
          <td><input type="checkbox" class="bulk-check" data-bulk-id="${run.id}" title="Select run"></td>
          <td><div class="row wrap gap-6"><b>${runName(run)}</b>${projectId ? '' : runChip(run)}${runPlan(run)}${run.tags?.length ? renderTags(run.tags) : ''}</div>
            ${run.inputs?.task ? `<div class="card-meta truncate maxw-440">${esc(String(run.inputs.task).slice(0, 140))}</div>` : ''}</td>
          <td>${runState(run)}</td>
          <td>${markMenu(run)}</td>
          <td>${runGit(run)}</td>
          <td class="tiny nowrap">${fmtTime(run.started_at || run.created_at)}</td>
          <td class="tiny nowrap">${run.finished_at ? fmtDuration(run.started_at, run.finished_at) : '—'}</td>
          <td class="right nowrap">${runMenu(run)}</td>
        </tr>`).join('')}</tbody>
    </table>`;

  const gridHtml = `<div class="grid">${runs.map((run) => `
    <div class="card" data-run="${run.id}" data-filter-name="${runName(run)}" data-card="[data-open-run]" tabindex="0">
      <div class="card-top"><input type="checkbox" class="bulk-check" data-bulk-id="${run.id}" title="Select run">
        <div class="flex1"><b>${runName(run)}</b>
          <div class="card-meta">${fmtTime(run.started_at || run.created_at)}${run.finished_at ? ` · ${fmtDuration(run.started_at, run.finished_at)}` : ''}</div></div>
        ${runMenu(run)}</div>
      <p class="card-desc">${esc(String(run.inputs?.task || '').slice(0, 140))}</p>
      <div class="row wrap card-foot card-tags">${runState(run)}${markMenu(run)}${runGit(run)}${projectId ? '' : runChip(run)}${runPlan(run)}${run.tags?.length ? renderTags(run.tags) : ''}</div>
    </div>`).join('')}</div>`;

  const narrowed = runTagFilter.length || selectedMark !== 'all' || selectedFlows.length || runStateFilter;
  ctx.view.innerHTML = listBar({ key: 'runs', mode, placeholder: 'Search by flow name…', filters: filtersHtml,
    tags: 'run-tag-filter', select: true, archive: 'run', archives: 'runs' })
    + (runs.length ? (mode === 'list' ? listTable : gridHtml)
      : narrowed ? emptyState('No matching runs', 'Change the filters above to see more.')
        : emptyState('No runs yet', 'Run a flow and follow it here, step by step.', { label: 'Open flows', href: '#/flows' }));

  wireTagFilterBar(ctx.view.querySelector('#run-tag-filter'), {
    selected: runTagFilter,
    onChange: (next) => { runTagFilter = next; runsView([], ctx); },
  });
  ctx.view.querySelectorAll('[data-edit-tags]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();
      const run = runs.find((r) => r.id === btn.dataset.editTags);
      if (run) openRunTagsModal(run, () => runsView([], ctx));
    };
  });
  wireFilter(ctx.view, 'runs');
  wireBulkBar(ctx.view, {
    selected: new Set(), projects,
    onDelete: async (ids) => {
      const { confirmed, purge } = await confirmDeleteWithImpact({
        message: `Delete ${ids.length} run(s)? Their steps and chats go with them.`,
        fetchImpact: () => fetchBulkDeleteImpact((id) => `/api/flow-runs/${id}/delete-impact`, ids),
      });
      if (!confirmed) return;
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.del(`/api/flow-runs/${id}${purgeQuery(purge)}`))), 'run', () => runsView([], ctx));
    },
    onMove: async (ids, projectId) => {
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.patch(`/api/flow-runs/${id}`, { project_id: projectId }))), 'run',
        () => runsView([], ctx));
    },
  });
  const flowFilter = ctx.view.querySelector('[data-flow-filter]');
  if (flowFilter) flowFilter.onchange = () => {
    writeFlowPick(flowFilter.value ? [flowFilter.value] : []);
    runsView([], ctx);
  };
  ctx.view.querySelector('[data-state-filter]').onchange = (event) => {
    runStateFilter = event.target.value;
    runsView([], ctx);
  };
  const markFilter = ctx.view.querySelector('[data-mark-filter]');
  markFilter.onchange = () => {
    writeMarkPick(markFilter.value);
    runsView([], ctx);
  };
  wireTagMenus(ctx.view, () => runsView([], ctx));
  ctx.view.querySelectorAll('[data-open-run]').forEach((btn) => {
    btn.onclick = () => ctx.navigate(`#/runs/${btn.dataset.openRun}`);
  });
  ctx.view.querySelectorAll('[data-del]').forEach((btn) => {
    btn.onclick = async (event) => {
      event.stopPropagation();                     // delete, not navigate
      const { confirmed, purge } = await confirmDeleteWithImpact({
        message: 'Delete this run? Its steps and chats go with it.',
        fetchImpact: () => api.get(`/api/flow-runs/${btn.dataset.del}/delete-impact`),
      });
      if (!confirmed) return;
      try {
        await api.del(`/api/flow-runs/${btn.dataset.del}${purgeQuery(purge)}`);
        toast('Run deleted', 'ok');
        runsView([], ctx);
      } catch (err) {
        toast(err.message || 'Delete failed', 'err');
      }
    };
  });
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

/** Can the run go on without this step? Not while steps after it still wait for it. */
function canLeaveOut(graph, node, nodes) {
  if (!['failed', 'cancelled', 'pending'].includes(node.status)) return false;
  const after = new Set(downstreamOf(graph, node.node_key));
  return !nodes.some((other) => other !== node && after.has(other.node_key)
    && ['pending', 'queued', 'running', 'waiting'].includes(other.status));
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
    if (definition.until) blocks.push({ label: 'Repeats until this passes', body: definition.until,
      meta: `at most ${definition.until_tries || 5} answers` });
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

/** What the run cost so far, out of its limit when it has one. */
function costHtml(cost) {
  if (!cost || (!cost.cost_usd && !cost.unpriced && !cost.limit)) return '';
  const notes = [cost.estimated && 'Partly an estimate: tokens at the prices from Settings.',
    cost.unpriced && 'Some steps ran on an engine that names no price, so it cost more. Set prices in Settings → Spending.'].filter(Boolean);
  const sum = !cost.cost_usd && cost.unpriced ? 'cost not known'
    : `${cost.estimated ? '≈ ' : ''}${money(cost.cost_usd)}${cost.unpriced ? '+' : ''}`;
  return `<span class="tiny faint" id="run-cost" title="${esc(notes.join(' ') || 'What the agents of this run cost')}">${
    sum}${cost.limit ? ` of ${money(cost.limit)}` : ''}</span>`;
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

// The list of steps can shrink to a strip of icons, leaving the room to the diagram.
const MINI_KEY = 'orch_run_side_mini';
function sideIsMini() { try { return localStorage.getItem(MINI_KEY) === '1'; } catch { return false; } }
function rememberMini(on) { try { localStorage.setItem(MINI_KEY, on ? '1' : '0'); } catch { /* not remembered */ } }
// Pinned, the strip stays a strip: a click marks the step and only the panel button unfolds it.
const MINI_PIN_KEY = 'orch_run_side_mini_pin';
function miniIsPinned() { try { return localStorage.getItem(MINI_PIN_KEY) === '1'; } catch { return false; } }
function rememberMiniPin(on) { try { localStorage.setItem(MINI_PIN_KEY, on ? '1' : '0'); } catch { /* not remembered */ } }

async function detail(runId, ctx) {
  let socket = null;
  let diagram = null;
  // The step open in the list. Until the user picks one it follows the run: what waits,
  // failed or runs right now, else the last answer.
  let openStep = null;
  let picked = false;
  ctx.flush(true);

  // What the last fetch brought: opening another step redraws from it, without the server.
  let last = null;

  async function load({ reuse = false } = {}) {
    if (!reuse || !last) last = { data: await api.get(`/api/flow-runs/${runId}`), more: null };
    const mine = last;
    const { data } = mine;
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
    mine.more = mine.more || await Promise.all([
      api.get('/api/agents'), api.get('/api/commands'),
      api.get(`/api/approvals/pending?run_id=${runId}`),
      // the definition versions this run was launched with (null for old runs)
      api.get(`/api/flow-runs/${runId}/definition`).catch(() => null),
    ]);
    const [agentCache, cmdCache, pending, runDefinition] = mine.more;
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

    const flowVersion = runDefinition?.flow?.version;
    const flowChanged = flowVersion && runDefinition.flow.current_version
      && flowVersion.id !== runDefinition.flow.current_version.id;
    ctx.setChrome(`Run of ${flow?.name || 'a deleted flow'}`, `
       ${['running', 'pending'].includes(run.status) ? '<button class="btn danger" id="cancel-run">Stop</button>' : ''}
       ${thingMenu('run', run, [
    { label: 'Edit tags', attrs: 'id="edit-run-tags"', icon: 'tag' },
    flowVersion && { label: `The flow as it was (v${flowVersion.version_no}${flowChanged ? ', changed since' : ''})`, attrs: 'id="run-flow-version"', icon: 'history' },
    '-',
    run.parent_run_id && { label: 'The run that started this one', href: `#/runs/${run.parent_run_id}`, icon: 'subflow' },
    ctxInfo.upstream?.flow_run_id && { label: 'The run before this one', attrs: 'id="upstream-run"', icon: 'runs' },
    ctxInfo.plan_run_id && { label: 'The plan of this run', attrs: 'id="plan-run-btn"', icon: 'clock' },
    '-',
    { label: 'Delete', attrs: 'id="delete-run"', icon: 'x', danger: true },
  ], { pin: false })}`,
      infoButton(`The diagram shows the flow as it was started, coloured by how each step went. Click a step — there or on
        the list — to read its answer. <b>Run again from here</b> repeats a step and everything after it; the steps before keep their results.
        <b>Finish without this step</b> ends the run as if a step that failed at the end were not there, so its changes can be merged.`),
      `${pinToggle('run', run)}${pending.length ? approvalChip(pending.length) : statusBadge(run.status)}
       ${flow ? `<a class="badge source-link" href="#/flows/${esc(flow.id)}" title="This is a run of the flow “${esc(flow.name)}” — click to open it">${icon('flow', 11)} Open the flow</a>` : ''}`);

    const follow = () => {
      const latest = (test) => orderedNodes.filter(test).at(-1)?.node_key;
      return orderedNodes.find((n) => n.status === 'waiting')?.node_key
        || orderedNodes.find((n) => n.status === 'failed')?.node_key
        || latest((n) => n.status === 'running') || latest((n) => (n.outputs || {}).text)
        || orderedNodes[0]?.node_key || null;
    };
    if (!picked || (openStep && !orderedNodes.some((n) => n.node_key === openStep))) openStep = follow();

    // A redraw keeps the place: the scroll of the list and the folds opened in the step.
    const oldList = ctx.view.querySelector('.run-steps');
    const kept = oldList && {
      top: oldList.scrollTop,
      folds: [...oldList.querySelectorAll('.tl-item.sel details')].map((d) => d.open),
    };
    const doneCount = nodes.filter((n) => n.status === 'succeeded').length;
    const stepCount = nodes.filter((n) => (byKey[n.node_key]?.kind || n.kind) !== 'note').length;

    /** One step: a single line that says how it went; its details only when it is open. */
    const stepHtml = (node) => {
      const definition = byKey[node.node_key] || {};
      const agent = definition.agent_id ? agentsById[definition.agent_id] : null;
      const agentDef = definition.agent_id ? agentDefs[definition.agent_id] : null;
      const outputs = node.outputs || {};
      const text = outputs.text || '';
      const structured = outputs.structured;
      const step = stepOf[node.node_key];
      const children = childRuns(node);
      const open = node.node_key === openStep;
      const actions = [
        node.status === 'waiting' && outputs.merge_conflict && !outputs.merge_conflict.pending_merge
          && `<button class="btn small primary" data-resolve-merge="${node.id}"
              title="The changes of this step clash with the run — choose what stays">Resolve the conflict</button>`,
        node.status === 'waiting' && !outputs.merge_conflict && !outputs.duel
          && `<button class="btn small primary" data-approve="${node.id}">Approve</button>
              <button class="btn small" data-reject="${node.id}">Reject</button>`,
        ['failed', 'cancelled', 'skipped'].includes(node.status)
          && `<button class="btn small" data-retry="${node.id}">Try again</button>`,
        ['failed', 'cancelled'].includes(node.status) && canLeaveOut(graph, node, nodes)
          && `<button class="btn small" data-leave-out="${esc(node.node_key)}">Finish without this step</button>`,
        agentDef?.stale && terminal
          && `<button class="btn small" data-refresh-agent="${esc(definition.agent_id)}" data-refresh-node="${esc(node.node_key)}" title="This agent changed after the run started — use it as it is now and run again from here">${icon('refresh', 12)} Use the current agent</button>`,
      ].filter(Boolean).join('');
      const preview = open ? previewHtml(previewBlocks(node, definition, agent, cmdsById)) : '';
      return `<div class="tl-item${open ? ' sel' : ''}" data-tl="${esc(node.node_key)}">
        <div class="tl-head" data-st="${esc(node.status)}" role="button" tabindex="0" aria-expanded="${open}"
            title="${esc(`${step ? `${step}. ` : ''}${definition.label || node.node_key}`)}">
          <span class="tl-n">${step || ''}</span>
          <span class="tl-ico">${
            STEP_ICONS[node.kind] ? icon(STEP_ICONS[node.kind], 14) : agent?.emoji ? esc(agent.emoji) : icon('agent', 14)}</span>
          <span class="key">${esc(definition.label || node.node_key)}</span>
          <span class="tl-time">${node.attempt > 1 ? `${node.attempt}× · ` : ''}${node.started_at && node.status !== 'queued'
            ? fmtDuration(node.started_at, node.finished_at) : ''}</span>
          ${node.status === 'succeeded' ? `<span class="tl-ok" title="done">${icon('check', 14)}</span>` : statusBadge(node.status)}
        </div>
        ${open || (node.status === 'waiting' && actions) ? `<div class="tl-body">
          ${actions ? `<div class="row wrap gap-6">${actions}</div>` : ''}
          ${open ? `
          <div class="row"><span class="meta flex1">${agent ? `${esc(agent.name)} · ${esc(agent.engine)}` : esc(node.kind)}
            · <span class="mono">${esc(node.node_key)}</span></span>
            ${moreMenu([
    node.session_id && { label: 'Open the chat', attrs: `data-chat="${node.session_id}"`, icon: 'chat' },
    node.kind === 'subflow' && children.length && { label: 'Open the run of the flow', href: `#/runs/${children[0].id}`, icon: 'subflow' },
    isExecutable(node.kind) && { label: 'Run again from here', attrs: `data-rerun-node="${esc(node.node_key)}"`, icon: 'rerun' },
    node.status === 'pending' && canLeaveOut(graph, node, nodes)
      && { label: 'Leave this step out', attrs: `data-leave-out="${esc(node.node_key)}"`, icon: 'skip' },
    '-',
    node.turn_id && { label: 'Technical log', attrs: `data-turn="${node.turn_id}"`, icon: 'script' },
    agentDef?.version && { label: `The agent as it was (v${agentDef.version.version_no}${agentDef.stale ? ', changed since' : ''})`,
      attrs: `data-agent-version="${esc(definition.agent_id)}"`, icon: 'history' },
  ])}</div>
          ${node.waiting_for ? `<div class="tiny faint">waiting: ${esc(node.waiting_for)}</div>` : ''}
          ${definition.message && node.kind === 'approval' ? `<div class="notice warn">${esc(definition.message)}</div>` : ''}
          ${node.error ? `<div class="notice err">${esc(node.error)}</div>` : ''}
          ${outputs.left_out ? `<div class="notice">You left this step out. ${outputs.left_out.error
    ? `It had failed: ${esc(outputs.left_out.error)}` : 'It did not run.'}</div>` : ''}
          ${node.kind === 'foreach' && children.length ? `<div class="row wrap tiny faint gap-4">
            ${children.map((child) => `<a class="chip" href="#/runs/${esc(child.id)}"
              title="The run of item ${child.index + 1}">#${child.index + 1}${
                child.status ? ` · ${esc(child.status)}` : ''}</a>`).join('')}</div>` : ''}
          ${duelHtml(node)}
          ${text ? `<div class="tl-answer body-text">${node.kind === 'script' ? `<pre>${esc(text.slice(0, 20000))}</pre>` : md(text.slice(0, 20000))}</div>` : ''}
          ${outputs.until ? `<details class="tool" ${outputs.until.passed ? '' : 'open'}><summary>${outputs.until.passed ? 'Check passed' : 'Check did not pass'}: ${esc(outputs.until.command)}
            · try ${outputs.until.tries} of ${outputs.until.limit}</summary><div class="tools-body">${esc(outputs.until.text || outputs.until.error || '(it printed nothing)')}</div></details>` : ''}
          ${structured ? `<details class="tool"${text ? '' : ' open'}><summary>Result as data</summary><div class="tools-body">${esc(JSON.stringify(structured, null, 2))}</div></details>` : ''}
          ${preview ? `<details class="tool"><summary>${node.kind === 'script' ? 'The script' : 'What it was told'}</summary><div class="tl-preview tools-body">${preview}</div></details>` : ''}
          ` : ''}
        </div>` : ''}
      </div>`;
    };

    const diagramView = diagram?.view();    // read before the redraw drops the old one
    ctx.view.innerHTML = `<div class="run-page">
      <div class="run-bar">
        <span class="tiny faint">${fmtTime(run.started_at || run.created_at)}${run.finished_at ? ` · ${fmtDuration(run.started_at, run.finished_at)}`
          : run.status === 'pending' ? ' · waiting to start' : ''}</span>
        ${ctxInfo.trigger ? triggerChip(ctxInfo) : ''}
        ${run.tags?.length ? renderTags(run.tags) : ''}
        ${markMenu(run)}${ctxInfo.worktree_path ? `<span title="On a separate copy: ${esc(ctxInfo.worktree_path)}">${gitMenu(run)}</span>` : ''}
        ${costHtml(data.cost)}
        <div class="right row wrap">
          ${terminal && staleEntries.length
            ? `<button class="btn small" id="update-all-agents" title="Some agents changed after this run started. The steps already done stay as they are.">${icon('refresh', 11)} Use the current agents (${staleEntries.length})</button>` : ''}
          ${ctxInfo.diff_stat ? '<button class="btn small" id="diff-btn">Changes</button>' : ''}
          ${pullRequestHtml(run)}
          ${ctxInfo.worktree_path && run.status === 'succeeded'
            ? `<button class="btn small" id="merge-run" title="Merge the changes of this run into this branch">Merge into</button>
               <input type="text" id="merge-target" class="mono w-150"
                 value="${esc(ctxInfo.target_branch || '')}" placeholder="main" aria-label="Branch to merge into">` : ''}
        </div>
      </div>
      ${run.error ? `<div class="notice err">${esc(run.error)}</div>` : ''}
      ${data.cost?.question ? `<div class="notice warn" id="run-budget">${approvalRowHtml({ kind: 'budget', scope: 'run',
    id: data.cost.question, spent: data.cost.cost_usd, limit: data.cost.limit, step: data.cost.step, flow_name: flow?.name })}</div>` : ''}
      ${data.waiting_for ? `<div class="notice warn">${esc(data.waiting_for)}</div>` : ''}
      ${data.empty_inputs?.length ? `<div class="notice warn">Started without a value for ${esc(emptyInputsText(data.empty_inputs))}. What is written there may be made up.</div>` : ''}
      ${ctxInfo.worktree_error ? `<div class="notice warn">Could not make a separate copy: ${esc(ctxInfo.worktree_error)}</div>` : ''}
      <div class="run-split">
        <div class="run-map" id="fd-host"></div>
        <aside class="run-side${sideIsMini() ? ' mini' : ''}">
          <div class="run-side-head"><b>Steps</b><span class="tiny faint">${doneCount} of ${stepCount} done</span>
            <button type="button" class="btn small ghost ico-only" id="run-side-pin">${icon('env', 15)}</button>
            <button type="button" class="btn small ghost ico-only" id="run-side-toggle"></button></div>
          <div class="run-steps timeline">
            ${Object.keys(run.inputs || {}).length ? `<details class="tool run-given"><summary>What it was given</summary>
              <div class="tools-body">${esc(JSON.stringify(run.inputs, null, 2))}</div></details>` : ''}
            ${orderedNodes.map(stepHtml).join('') || '<div class="tiny faint">No steps</div>'}
          </div>
        </aside>
      </div></div>`;
    const listEl = ctx.view.querySelector('.run-steps');
    if (kept) {
      listEl.querySelectorAll('.tl-item.sel details').forEach((d, n) => { if (kept.folds[n] !== undefined) d.open = kept.folds[n]; });
      listEl.scrollTop = kept.top;
    } else if (openStep) {
      // First look: the open step at the top of the list, not somewhere below its edge.
      const row = listEl.querySelector('.tl-item.sel');
      if (row && row.getBoundingClientRect().bottom > listEl.getBoundingClientRect().bottom) {
        listEl.scrollTop = row.offsetTop - listEl.offsetTop - 8;
      }
    }
    makeResizable(ctx.view.querySelector('.run-side'), {
      storageKey: 'orch_run_side_w', min: 320, max: Math.max(480, Math.round(window.innerWidth * 0.6)), edge: 'left',
    });

    const side = ctx.view.querySelector('.run-side');
    const sideBtn = ctx.view.querySelector('#run-side-toggle');
    const setMini = (on) => {
      side.classList.toggle('mini', on);
      rememberMini(on);
      sideBtn.innerHTML = icon(on ? 'panelOpen' : 'panelClose', 15);
      sideBtn.title = on ? 'Show the steps' : 'Shrink to icons';
      sideBtn.setAttribute('aria-label', sideBtn.title);
    };
    setMini(sideIsMini());
    sideBtn.onclick = () => setMini(!side.classList.contains('mini'));
    const pinBtn = ctx.view.querySelector('#run-side-pin');
    const setPin = (on) => {
      rememberMiniPin(on);
      pinBtn.setAttribute('aria-pressed', String(on));
      pinBtn.title = on ? 'Shrunk steps stay icons when you click one — click to let them unfold'
        : 'Keep shrunk steps as icons when you click one';
      pinBtn.setAttribute('aria-label', 'Keep shrunk steps as icons when you click one');
    };
    setPin(miniIsPinned());
    pinBtn.onclick = () => setPin(!miniIsPinned());

    /** Open one step (again: close it) and bring it into view in the list — only there. */
    const showStep = (key, { toggle = false } = {}) => {
      picked = true;
      // From the strip a click means "show me this one", so the list comes back — unless it
      // is pinned: then the step is only marked, and is the open one once the list unfolds.
      const wasMini = side.classList.contains('mini');
      if (wasMini && !miniIsPinned()) rememberMini(false);
      openStep = toggle && !wasMini && openStep === key ? null : key;
      if (openStep) diagram?.pick(openStep);
      const top = listEl.scrollTop;
      load({ reuse: true }).then(() => {
        const list = ctx.view.querySelector('.run-steps');
        const row = openStep && list?.querySelector(`.tl-item[data-tl="${CSS.escape(openStep)}"]`);
        if (!list) return;
        list.scrollTop = top;
        if (!row) return;
        const over = row.offsetTop - list.offsetTop - 8;
        if (over < list.scrollTop || row.getBoundingClientRect().bottom > list.getBoundingClientRect().bottom) {
          list.scrollTo({ top: over, behavior: 'smooth' });
        }
        row.querySelector('.tl-head').focus({ preventScroll: true });
        row.classList.add('hl');
        setTimeout(() => row.classList.remove('hl'), 1200);
      });
    };
    listEl.querySelectorAll('.tl-head').forEach((head) => {
      const key = head.parentElement.dataset.tl;
      head.onclick = () => showStep(key, { toggle: true });
      head.onkeydown = (event) => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); showStep(key, { toggle: true }); }
      };
    });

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
      onPick: (key) => showStep(key),
      fill: true,
      onRerun: (key) => rerunFrom(key),
      // same handler as the timeline's update buttons — one modal, one POST
      onRefreshAgent: terminal ? (agent_id, node_key) => refreshAgent(agent_id, node_key) : null,
      staleAgents: new Set(staleEntries.map((entry) => entry.entity_id)),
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

    async function leaveOut(key) {
      const name = (k) => byKey[k]?.label || k;
      const after = downstreamOf(graph, key, data.execution_order || [])
        .filter((k) => nodes.some((n) => n.node_key === k && k !== key && n.status === 'skipped'));
      const broken = nodes.filter((n) => n.node_key !== key && ['failed', 'cancelled'].includes(n.status));
      const merges = ctxInfo.merge_on_finish && !broken.length;
      if (!await confirmAction(`Finish this run without “${esc(name(key))}”? What the step should do stays undone.`
        + (after.length ? ` These steps after it did not run either: ${esc(after.map(name).join(', '))}.` : '')
        + (broken.length ? ` The run still ends as failed because of: ${esc(broken.map((n) => name(n.node_key)).join(', '))}.` : '')
        + (merges ? ' This run merges its changes by itself when it succeeds.' : ''), 'Finish without it', 'primary')) return;
      try {
        const result = await api.post(`/api/flow-runs/${runId}/leave-out`, { node_key: key });
        toast(result.finishes ? `The run finishes without “${name(key)}”` : `“${name(key)}” is left out`, 'ok');
      } catch (err) {
        toast(err.message || 'Could not leave the step out', 'err');
      }
      await load();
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

    ctx.onRefresh = () => load();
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

    wirePullRequest(ctx.view, runId, load);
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
              ${statHtml(result.output || 'done')}`,
            actions: [{ label: 'Close', kind: 'ghost' }],
          });
        } catch (err) {
          modal({
            title: 'Merge failed',
            wide: true,
            body: `<p class="tiny faint">The repository was left untouched — resolve the conflicts and merge again.</p>
              <pre class="prewrap fs-1">${esc(err.message || 'Merge failed')}</pre>`,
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
      const { confirmed, purge } = await confirmDeleteWithImpact({
        message: 'Delete this run? Its steps and chats go with it.',
        fetchImpact: () => api.get(`/api/flow-runs/${runId}/delete-impact`),
      });
      if (!confirmed) return;
      try {
        await api.del(`/api/flow-runs/${runId}${purgeQuery(purge)}`);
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
        body: diffHtml(diff),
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
    wireDuel(ctx.view, () => setTimeout(load, 400));
    const budgetNotice = ctx.view.querySelector('#run-budget');
    if (budgetNotice) wireApprovals(budgetNotice, () => setTimeout(load, 400));
    ctx.view.querySelectorAll('[data-approve]').forEach((btn) => {
      btn.onclick = async () => {
        await api.post(`/api/node-runs/${btn.dataset.approve}/approve`, { decision: 'approved' });
        toast('Approved', 'ok');
        setTimeout(load, 400);
      };
    });
    ctx.view.querySelectorAll('[data-reject]').forEach((btn) => {
      btn.onclick = async () => {
        if (!await confirmAction('Reject this step? The flow will not continue past it.', 'Reject')) return;
        await api.post(`/api/node-runs/${btn.dataset.reject}/approve`, {
          decision: 'rejected', note: 'rejected in the UI',
        });
        toast('Rejected');
        setTimeout(load, 400);
      };
    });
    ctx.view.querySelectorAll('[data-retry]').forEach((btn) => {
      btn.onclick = async () => {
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
    ctx.view.querySelectorAll('[data-leave-out]').forEach((btn) => {
      btn.onclick = () => leaveOut(btn.dataset.leaveOut);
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
      body: `<pre class="prewrap fs-1">${esc(lines || 'no events')}</pre>`,
      actions: [{ label: 'Close', kind: 'ghost' }],
    });
  }

  await load();
}
