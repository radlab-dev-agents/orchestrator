import { api } from '../api.js';
import { esc, h, icon, modal, statusBadge, approvalChip, triggerChip, toast, fmtTime, confirmAction, emptyState,
         viewMode, viewToggle, wireViewToggle, filterBox, wireFilter, closeModal, infoButton,
         bulkBarHtml, wireBulkBar, bulkReport } from '../ui.js';
import { currentProjectId, getProjects, scopeChip } from '../context.js';
import { inputKeys, kvEditor, readKv, wireKv } from '../kv.js';
import { runFilesHtml, wireRunFiles } from '../run-files.js';
import { flowFilesHtml, keysHtml, missingKeys, typedVars, wireRunForm } from '../run-form.js';
import { attachedFilesHtml, attachmentBoxes } from '../attached-files.js';
import { createFlowCanvas } from './flow-canvas.js';
import { FLOW_HIGHLIGHT_KEY } from './flow-diagram.js';
import { loadCopilot, copilotOn, copilotFeature, copilotComplete } from '../copilot.js';
import { openVersions } from './versions.js';
import { renewHookSecret, showHookSecret } from '../webhook.js';
import { fetchTags, mountTagPicker, renderTags, tagDotHtml } from '../tags.js';

// Tag filter (OR logic) for the list: kept across re-renders so toggling a
// chip refetches with the selection instead of losing it.
let flowTagFilter = [];

const tagFilterQuery = (ids) => ids.map((id) => `&tag_ids=${encodeURIComponent(id)}`).join('');
const sameIdSet = (a = [], b = []) => a.length === b.length && a.every((id) => b.includes(id));

/** Fill a `.tag-filter-bar` placeholder with one toggle chip per tag.
 *  A failed or empty tag load leaves the bar hidden and the list untouched. */
async function wireTagFilterBar(bar, { selected, onChange }) {
  let tags = [];
  try { tags = await fetchTags(); } catch { return; }
  if (!bar?.isConnected || !Array.isArray(tags) || !tags.length) {
    if (bar) bar.hidden = true;
    return;
  }
  const paint = (current) => {
    bar.innerHTML = `<span class="tiny faint">Tags</span>`
      + tags.map((t) => `<button type="button" class="chip tag-filter-chip${current.includes(t.id) ? ' on' : ''}" `
        + `data-tag-filter-id="${esc(t.id)}" aria-pressed="${current.includes(t.id)}" `
        + `title="Show only items with this tag">${tagDotHtml(t)}<span class="chip-lbl">${esc(t.name)}</span></button>`).join('')
      + (current.length ? `<button type="button" class="btn small ghost" data-tag-filter-clear>Clear</button>` : '');
    bar.querySelectorAll('[data-tag-filter-id]').forEach((btn) => {
      btn.onclick = () => {
        const id = btn.dataset.tagFilterId;
        onChange(current.includes(id) ? current.filter((x) => x !== id) : [...current, id]);
      };
    });
    const clear = bar.querySelector('[data-tag-filter-clear]');
    if (clear) clear.onclick = () => onChange([]);
  };
  paint(selected);
}

const KINDS = {
  agent: 'Agent',
  approval: 'Human approval',
  script: 'Script (command)',
  note: 'Note (skipped)',
};

// The run-preview double-click handoff: one-shot, five minutes at most — a
// stale pending highlight must not surprise an unrelated editor visit.
const FLOW_HIGHLIGHT_TTL_MS = 5 * 60 * 1000;

function consumeFlowHighlight(flowId, canvas) {
  let pending = null;
  try {
    pending = JSON.parse(sessionStorage.getItem(FLOW_HIGHLIGHT_KEY) || 'null');
    sessionStorage.removeItem(FLOW_HIGHLIGHT_KEY);   // one-shot, whatever happens next
  } catch { return; }
  if (!pending || pending.flow_id !== flowId) return;
  if (pending.ts && Date.now() - pending.ts > FLOW_HIGHLIGHT_TTL_MS) return;
  if (!canvas.highlightNode?.({ key: pending.node_key, agent_id: pending.agent_id })) {
    toast('The agent node from the run is no longer in this flow — it may have been removed or renamed', 'err');
  }
}

export async function flowsView(args, ctx) {
  const flowId = args[0];
  if (flowId) return editor(flowId, ctx);

  const projectId = currentProjectId();
  const inProject = !!projectId;
  // The list shows only the context's own flows (strict): a project lists its
  // own, Global lists the global ones. Runs/approvals keep the loose filter —
  // they only decorate the cards of the flows that are listed.
  const qs = inProject ? `?project_id=${encodeURIComponent(projectId)}` : '';
  const flowQs = `?project_id=${encodeURIComponent(projectId || 'global')}&strict=true${tagFilterQuery(flowTagFilter)}`;
  const mode = viewMode('flows', 'grid');
  ctx.setChrome('Flows', viewToggle('flows', mode)
    + '<button class="btn primary" id="new-flow">+ New flow</button>');
  wireViewToggle(() => flowsView(args, ctx));
  const [flows, runs, projects, pending] = await Promise.all([
    api.get(`/api/flows${flowQs}`), api.get(`/api/flow-runs${qs}`), api.get('/api/projects'),
    // everything still waiting on a human — grouped per flow for the chip
    api.get(`/api/approvals/pending${qs}`),
    loadCopilot(),
  ]);
  if (ctx.stale) return;
  const lastRun = {};
  runs.forEach((r) => { if (!lastRun[r.flow_id]) lastRun[r.flow_id] = r; });
  const pendingByFlow = {};
  pending.forEach((a) => {
    if (a.flow_id) (pendingByFlow[a.flow_id] = pendingByFlow[a.flow_id] || []).push(a);
  });
  const projectName = (id) => projects.find((p) => p.id === id)?.name || 'project';
  // The header tooltip names the current project, which needs the fetched
  // list — paint it now that the data is in (setChrome ran before the fetch).
  document.getElementById('view-info').innerHTML = infoButton(`A flow is a graph: when one agent node finishes, the next one starts. All nodes of a
      single run share the same working tree, so the reviewer sees the author's changes.
      ${inProject
        ? `Listed: the flows of <b>${esc(projectName(projectId))}</b> and the <b>global</b> ones,
           which run in whatever project you start them in.`
        : `A flow created here is <b>global</b> — it has no project of its own, you pick one
           when you run it.`}`);
  // Inside a project only the global flows need telling apart.
  const chip = (flow) => (inProject && flow.project_id ? ''
    : scopeChip(flow.project_id, { projects }));

  const gridHtml = `<div class="grid">${flows.map((flow) => {
      const run = lastRun[flow.id];
      const nodes = (flow.graph?.nodes || []).length;
      const edges = (flow.graph?.edges || []).length;
      return `<div class="card" data-filter-name="${esc(flow.name)}">
        <div class="row"><input type="checkbox" class="bulk-check" data-bulk-id="${flow.id}" title="Select flow"><b>${esc(flow.name)}</b>
          <span class="badge right">${nodes} nodes / ${edges} edges</span></div>
        <p class="muted tiny" style="min-height:32px;margin:8px 0">${esc(flow.description || 'no description')}</p>
        <div class="row wrap card-tags" style="margin-bottom:10px">
          ${chip(flow)}
          ${run ? `${statusBadge(run.status)}${approvalChip((pendingByFlow[flow.id] || []).length)}<span class="chip">${fmtTime(run.created_at)}</span>` : '<span class="chip">never run</span>'}
        </div>
        ${flow.tags?.length ? `<div style="margin:-2px 0 10px">${renderTags(flow.tags)}</div>` : ''}
        <div class="row wrap card-foot">
          <button class="btn small primary ico-only" data-run-flow="${flow.id}" title="Run this flow — no need to open the editor" aria-label="Run this flow">${icon('play', 12)}</button>
          <button class="btn small" data-open="${flow.id}">Edit</button>
          ${run ? `<button class="btn small" data-run="${run.id}">Last run</button>` : ''}
          <button class="btn small" data-triggers="${flow.id}">Triggers</button>
          <button class="btn small ico-only" data-versions="${flow.id}" title="Definition versions — what ran, what changed, roll back" aria-label="Definition versions">${icon('history', 12)}</button>
          <button class="btn small ico-only" data-dup="${flow.id}" title="Duplicate this flow" aria-label="Duplicate this flow">${icon('copy', 12)}</button>
          <button class="btn small danger right" data-del="${flow.id}">Delete</button>
        </div>
      </div>`;
    }).join('')}</div>`;

  // The same flows as one row each — same buttons, so every binding below
  // keeps working in either layout.
  const listHtml = `<table class="table">
    <thead><tr><th style="width:30px"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Flow</th><th>Status</th><th>Size</th><th></th></tr></thead>
    <tbody>${flows.map((flow) => {
      const run = lastRun[flow.id];
      const nodes = (flow.graph?.nodes || []).length;
      const edges = (flow.graph?.edges || []).length;
      return `<tr data-filter-name="${esc(flow.name)}">
        <td><input type="checkbox" class="bulk-check" data-bulk-id="${flow.id}" title="Select flow"></td>
        <td><b>${esc(flow.name)}</b>
          ${chip(flow)}
          <div class="tiny faint" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:440px">${esc(flow.description || '')}</div>
          ${flow.tags?.length ? `<div style="margin-top:4px">${renderTags(flow.tags)}</div>` : ''}</td>
        <td>${run
          ? `<div class="row" style="gap:6px">${statusBadge(run.status)}${approvalChip((pendingByFlow[flow.id] || []).length)}</div>
             <span class="tiny faint">${fmtTime(run.created_at)}</span>`
          : '<span class="chip">never run</span>'}</td>
        <td class="tiny" style="white-space:nowrap">${nodes} nodes / ${edges} edges</td>
        <td class="right" style="white-space:nowrap">
          <button class="btn small primary ico-only" data-run-flow="${flow.id}" title="Run this flow — no need to open the editor" aria-label="Run this flow">${icon('play', 12)}</button>
          <button class="btn small" data-open="${flow.id}">Edit</button>
          ${run ? `<button class="btn small" data-run="${run.id}">Last run</button>` : ''}
          <button class="btn small" data-triggers="${flow.id}">Triggers</button>
          <button class="btn small ico-only" data-versions="${flow.id}" title="Definition versions — what ran, what changed, roll back" aria-label="Definition versions">${icon('history', 12)}</button>
          <button class="btn small ico-only" data-dup="${flow.id}" title="Duplicate this flow" aria-label="Duplicate this flow">${icon('copy', 12)}</button>
          <button class="btn small danger" data-del="${flow.id}">Delete</button>
        </td>
      </tr>`;
    }).join('')}</tbody></table>`;

  ctx.view.innerHTML = `
    <div class="tag-filter-bar" id="tag-filter-bar" style="margin-bottom:10px"></div>
    ${flows.length
      ? filterBox('flows') + bulkBarHtml() + (mode === 'list' ? listHtml : gridHtml)
      : emptyState('No flows yet', 'Create a flow and chain agents into a sequence.')}
  `;
  const tagBar = ctx.view.querySelector('#tag-filter-bar');
  if (tagBar) wireTagFilterBar(tagBar, {
    selected: flowTagFilter,
    onChange: (ids) => { flowTagFilter = ids; flowsView(args, ctx); },
  });
  wireFilter(ctx.view, 'flows');
  wireBulkBar(ctx.view, {
    selected: new Set(), projects,
    onDelete: async (ids) => {
      if (!await confirmAction(`Delete ${ids.length} flow(s) together with their run history?`, 'Delete')) return;
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.del(`/api/flows/${id}`))), 'flow', () => flowsView(args, ctx));
    },
    onMove: async (ids, projectId) => {
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.patch(`/api/flows/${id}/project`, { project_id: projectId }))), 'flow',
        () => flowsView(args, ctx));
    },
  });

  const newFlowBtn = document.getElementById('new-flow');
  if (newFlowBtn) {
    newFlowBtn.onclick = async () => {
      const flow = await api.post('/api/flows', {
        name: 'New flow', description: '', nodes: [], edges: [],
        project_id: currentProjectId() || null,
      });
      ctx.navigate(`#/flows/${flow.id}`);
    };
  }
  ctx.view.querySelectorAll('[data-dup]').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      try {
        const copy = await api.post(`/api/flows/${b.dataset.dup}/duplicate`);
        toast(`Created “${copy.name}”`, 'ok');
      } catch (err) {
        toast(err.message || 'Could not duplicate the flow', 'err');
      }
      flowsView([], ctx);
    };
  });
  ctx.view.querySelectorAll('[data-open]').forEach((b) => {
    b.onclick = () => ctx.navigate(`#/flows/${b.dataset.open}`);
  });
  ctx.view.querySelectorAll('[data-triggers]').forEach((b) => {
    b.onclick = () => triggersModal(b.dataset.triggers, ctx);
  });
  ctx.view.querySelectorAll('[data-versions]').forEach((b) => {
    b.onclick = () => {
      const flow = flows.find((f) => f.id === b.dataset.versions);
      openVersions({ kind: 'flow', id: b.dataset.versions, name: flow?.name || '',
                     onChanged: () => flowsView([], ctx) });
    };
  });
  ctx.view.querySelectorAll('[data-run-flow]').forEach((b) => {
    b.onclick = () => runFlowModal(b.dataset.runFlow, flows, ctx);
  });
  ctx.view.querySelectorAll('[data-run]').forEach((b) => {
    b.onclick = () => ctx.navigate(`#/runs/${b.dataset.run}`);
  });
  ctx.view.querySelectorAll('[data-del]').forEach((b) => {
    b.onclick = async () => {
      if (!await confirmAction('Delete this flow together with its run history?', 'Delete')) return;
      await api.del(`/api/flows/${b.dataset.del}`);
      toast('Flow deleted', 'ok');
      flowsView([], ctx);
    };
  });
}

/**
 * The "Run flow" dialog — shared by the editor and the flow list, so a flow can also be
 * started straight from its card, without opening the editor first. The dialog either
 * starts a run now or saves an "after another flow finishes" trigger; both paths keep
 * the same inputs, so a triggered run sees exactly what was typed here.
 */
async function runFlowModal(flowId, allFlows, ctx) {
  const others = allFlows.filter((f) => f.id !== flowId);   // a flow cannot start after itself
  // Read the flow as it is saved now: the dialog offers one field per input it reads
  // and per [[KEY]] its steps need.
  let flow; let commands; let projects; let form;
  try {
    flow = await api.get(`/api/flows/${flowId}`);
    [commands, projects, form] = await Promise.all([
      (flow.graph?.nodes || []).some((n) => n.command_id) ? api.get('/api/commands') : [],
      flow.project_id ? [] : api.get('/api/projects'),
      api.post(`/api/flows/${flowId}/run-form`, {}),
    ]);
  } catch (err) {
    toast(err.message || 'Could not open the run dialog', 'err');
    return;
  }
  if (ctx.stale) return;
  const keys = inputKeys(flow.graph, commands);
  let files = null;
  let sending = false;              // closing must not drop the files of a run on its way
  modal({
    title: 'Run flow',
    body: `${keys.length ? `<div class="field">
        <span class="lbl">Inputs — available in templates as {{ inputs.… }}</span>
        ${kvEditor('run-inputs', { keys, typed: true, files: form.takes_files, add: false })}
        <span class="hint">One field per input the flow reads; empty ones are not sent.</span>
      </div>` : ''}
      <div id="r-keys">${keysHtml(form)}</div>
      <div class="notice warn" id="r-keys-note" style="margin-bottom:12px" hidden></div>
      ${flowFilesHtml(form)}
      ${form.takes_files ? `<div id="r-files">${runFilesHtml()}</div>` : ''}
      ${flow.project_id ? '' : `<label class="field" id="r-project-row">
        <span class="lbl">Project — where this global flow works</span>
        <select id="r-project">
          <option value="">— none (each agent uses its own working directory) —</option>
          ${projects.map((p) => `<option value="${esc(p.id)}" ${p.id === currentProjectId() ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select></label>`}
      <label class="field" style="display:flex;gap:9px;align-items:center">
        <input type="checkbox" id="r-isolate" style="width:auto">
        <span>Isolate the whole run in a git worktree <span class="muted tiny">(off by
          default — a chain of runs then never piles up worktrees)</span></span></label>
      <label class="field" style="display:flex;gap:9px;align-items:center">
        <input type="checkbox" id="r-isolate-agents" style="width:auto">
        <span>Isolate each agent node in its own worktree <span class="muted tiny">(implies
          whole-run isolation — each agent merges back into the run's worktree)</span></span></label>
      <label class="field" id="r-target-row">
        <span class="lbl">Target branch — fork from and merge back into</span>
        <input type="text" id="r-target-branch" placeholder="empty = flow default / current HEAD"></label>
      <label class="field" style="display:flex;gap:9px;align-items:center">
        <input type="checkbox" id="r-merge-on-finish" style="width:auto">
        <span>Merge into the target branch when the run succeeds <span class="muted tiny">(implies
          isolation; refused if the target moved or the repo is not on it — merge by hand then)</span></span></label>
      <div class="field">
        <span class="lbl">When should this flow start?</span>
        <select id="r-when">
          <option value="now">Now — start a run immediately</option>
          <option value="after">When a run of another flow finishes…</option>
        </select>
      </div>
      <div id="r-after" style="display:none">
        <div class="row wrap" style="gap:8px">
          <select id="r-src" style="flex:2;min-width:200px">
            <option value="">— pick the flow it waits for —</option>
            ${others.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join('')}
          </select>
          <select id="r-outcome">
            <option value="any">any finished run</option>
            <option value="succeeded">only when it succeeded</option>
            <option value="failed">only when it failed</option>
          </select>
        </div>
        <p class="muted tiny" id="r-after-hint" style="margin-top:6px"></p>
      </div>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'START', kind: 'primary',
        onClick: async (overlay) => {
          const inputs = readKv(overlay, 'run-inputs');
          if (overlay.querySelector('#r-when').value === 'after') {
            if (files.payload(inputs)?.for_fields.length) {
              throw new Error('A trigger cannot carry files — clear the picked file from the inputs');
            }
            // Not a run now — a trigger. It keeps the same inputs, so the run that
            // starts later sees exactly what you typed here.
            const sourceId = overlay.querySelector('#r-src').value;
            if (!sourceId) throw new Error('Pick the flow whose finished run starts this one');
            const trigger = await api.post(`/api/flows/${flowId}/triggers`, {
              kind: 'flow_run', name: `after ${allFlows.find((f) => f.id === sourceId)?.name || ''}`,
              inputs, source_flow_id: sourceId,
              source_outcome: overlay.querySelector('#r-outcome').value,
              isolate: overlay.querySelector('#r-isolate').checked,
            });
            toast(`Saved — this flow starts when a run of “${trigger.source_flow_name}” finishes`);
            return;
          }
          const body = {
            inputs, isolate: overlay.querySelector('#r-isolate').checked,
            isolate_agents: overlay.querySelector('#r-isolate-agents')?.checked || false,
            merge_on_finish: overlay.querySelector('#r-merge-on-finish')?.checked || false,
            target_branch: overlay.querySelector('#r-target-branch')?.value.trim() || '',
            project_id: overlay.querySelector('#r-project')?.value || null,
            files: files.payload(inputs), vars: typedVars(overlay),
          };
          sending = true;
          try {
            const run = await api.post(`/api/flows/${flowId}/runs`, body);
            files.keep();
            ctx.navigate(`#/runs/${run.id}`);
          } catch (err) {
            sending = false;
            if (!overlay.isConnected) files.discard();   // closed while on its way
            throw err;
          }
        },
      },
    ],
    onClose: () => { if (!sending) files?.discard(); },
    onMount: (overlay) => {
      files = wireRunFiles(overlay);
      // Per-agent isolation needs a run worktree to merge into, so it forces
      // whole-run isolation; unchecking it hands the decision back.
      const runIsolate = overlay.querySelector('#r-isolate');
      const agentIsolate = overlay.querySelector('#r-isolate-agents');
      if (runIsolate && agentIsolate) {
        agentIsolate.onchange = () => {
          runIsolate.checked = agentIsolate.checked || runIsolate.checked;
          runIsolate.disabled = agentIsolate.checked;
        };
      }
      const whenEl = overlay.querySelector('#r-when');
      const afterEl = overlay.querySelector('#r-after');
      const srcEl = overlay.querySelector('#r-src');
      const hint = overlay.querySelector('#r-after-hint');
      const projectRow = overlay.querySelector('#r-project-row');
      wireKv(overlay, 'run-inputs');
      // A triggered run gets no values typed here: say which keys would stop it.
      const note = overlay.querySelector('#r-keys-note');
      wireRunForm(overlay, `/api/flows/${flowId}/run-form`, form, () => ({
        inputs: readKv(overlay, 'run-inputs'),
        vars: whenEl.value === 'after' ? {} : typedVars(overlay),
      }), (fresh) => {
        const missing = whenEl.value === 'after' ? missingKeys(fresh) : [];
        note.hidden = !missing.length;
        note.textContent = missing.length ? `A triggered run would fail at once — no value for `
          + `${missing.join(', ')}. Set ${missing.length === 1 ? 'it on the step'
            : 'them on the steps'} in the editor.` : '';
      });
      // Does the watched flow have something running right now? That is what decides
      // between "it will start the moment this finishes" and "it waits for the next run".
      const explain = async () => {
        if (!srcEl.value) {
          hint.innerHTML = 'Pick a flow — this flow then waits for the end of its run.';
          return;
        }
        hint.innerHTML = 'checking…';
        let active = [];
        try {
          active = (await api.get(`/api/flow-runs?flow_id=${srcEl.value}&limit=5`))
            .filter((r) => ['pending', 'running', 'waiting'].includes(r.status));
        } catch { /* the hint is a nicety — never block the dialog on it */ }
        const name = esc(allFlows.find((f) => f.id === srcEl.value)?.name || 'that flow');
        hint.innerHTML = active.length
          ? `<b>${name}</b> is running now — this flow starts as soon as that run finishes.`
          : `<b>${name}</b> has nothing running right now, so this flow simply <b>waits</b> `
            + 'for its next finished run. Nothing breaks in the meantime — and you can '
            + 'still start this flow by hand whenever you want.';
      };
      whenEl.onchange = () => {
        const after = whenEl.value === 'after';
        afterEl.style.display = after ? '' : 'none';
        // a chained run takes the project of the run it follows
        if (projectRow) projectRow.hidden = after;
        overlay.querySelector('#r-keys').hidden = after;      // nor typed [[KEY]] values
        const extra = overlay.querySelector('#r-files');
        if (extra) extra.hidden = after;                      // a trigger takes no files
        if (after) explain();
      };
      srcEl.onchange = explain;
      explain();
    },
  });
}

const OUTCOME_LABEL = { any: 'any finished run', succeeded: 'only when it succeeded',
                        failed: 'only when it failed' };

/** How a trigger reads in a sentence — the same wording in the list and the run dialog. */
function describeTrigger(t) {
  if (t.kind === 'flow_run') {
    if (!t.source_flow_id) return 'when you start it by hand';
    return `when a run of “${esc(t.source_flow_name || 'a deleted flow')}” finishes `
      + `(${OUTCOME_LABEL[t.source_outcome] || 'any finished run'})`;
  }
  if (t.kind === 'cron') return `every ${esc(t.schedule)}`;
  return `on an HTTP call to ${`…/hooks/${t.id.slice(0, 8)}…`}`;
}

async function triggersModal(flowId, ctx) {
  const [triggers, flows] = await Promise.all([
    api.get(`/api/flows/${flowId}/triggers`), api.get('/api/flows'),
  ]);
  if (ctx.stale) return;
  const others = flows.filter((f) => f.id !== flowId);      // a flow cannot wait for itself
  const listHtml = triggers.length ? triggers.map((t) => `
    <div class="row" style="gap:8px;padding:8px 0;border-bottom:1px solid var(--border-soft)">
      <span class="badge">${t.kind === 'flow_run' ? 'after flow' : esc(t.kind)}</span>
      <a href="#/planned/${esc(t.id)}" title="Open this trigger"><b>${esc(t.name || t.id.slice(0, 8))}</b></a>
      <span class="muted tiny">${describeTrigger(t)}</span>
      ${triggerChip(t)}
      ${t.isolate ? '<span class="chip">worktree</span>' : ''}
      <span class="muted tiny right last-fired">${t.last_fired_at ? 'fired ' + fmtTime(t.last_fired_at) : 'never fired'}</span>
      <button class="btn small" data-fire="${t.id}">Fire</button>
      <button class="btn small" data-toggle="${t.id}" data-on="${t.enabled}">${t.enabled ? 'Disable' : 'Enable'}</button>
      ${t.kind === 'webhook' ? `<button class="btn small" data-secret="${t.id}"
        title="Replace the secret of this webhook">New secret</button>` : ''}
      <button class="btn small danger" data-del-t="${t.id}">×</button>
    </div>`).join('')
    : '<p class="muted tiny">No triggers yet — a cron schedule, a webhook, or another flow finishing its run.</p>';

  modal({
    title: 'Flow triggers',
    body: `
      <p class="muted tiny" style="margin-bottom:8px">
        Three ways to start this flow without pressing Run: on a schedule, from the outside,
        or <b>when a run of another flow finishes</b>. The third one is a trigger, not a lock —
        you can still start this flow by hand at any time, and while that other flow has
        nothing running the trigger just <b>waits</b> for its next finished run.
      </p>
      <div id="trig-list">${listHtml}</div>
      <h3 style="margin:16px 0 8px">Add trigger</h3>
      <div class="row wrap" style="gap:8px">
        <select id="trig-kind">
          <option value="flow_run">when another flow finishes</option>
          <option value="cron">cron (schedule)</option>
          <option value="webhook">webhook (HTTP)</option>
        </select>
        <input id="trig-name" placeholder="name" style="flex:1;min-width:120px">
      </div>
      <div class="row wrap" id="trig-flow-row" style="gap:8px;margin-top:8px">
        <select id="trig-src" style="flex:2;min-width:200px">
          <option value="">— pick the flow it waits for —</option>
          ${others.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join('')}
        </select>
        <select id="trig-outcome">
          <option value="any">any finished run</option>
          <option value="succeeded">only when it succeeded</option>
          <option value="failed">only when it failed</option>
        </select>
      </div>
      <div class="row wrap" id="trig-cron-row" style="gap:8px;margin-top:8px">
        <input id="trig-sched" placeholder="cron: */30 * * * *  (min hour dom mon dow)"
               style="flex:2;min-width:200px">
      </div>
      <label class="field" style="display:flex;gap:9px;align-items:center;margin-top:8px">
        <input type="checkbox" id="trig-isolate" style="width:auto">
        <span>Every run this trigger starts gets its own git worktree
          <span class="muted tiny">(off by default)</span></span></label>
      <p class="muted tiny" id="trig-hint" style="margin-top:6px"></p>`,
    actions: [
      { label: 'Add', kind: 'primary', onClick: async (overlay) => {
        const kind = overlay.querySelector('#trig-kind').value;
        const body = {
          kind,
          name: overlay.querySelector('#trig-name').value.trim(),
          schedule: overlay.querySelector('#trig-sched').value.trim(),
          source_flow_id: kind === 'flow_run' ? overlay.querySelector('#trig-src').value : null,
          source_outcome: overlay.querySelector('#trig-outcome').value,
          isolate: overlay.querySelector('#trig-isolate').checked,
        };
        try {
          const created = await api.post(`/api/flows/${flowId}/triggers`, body);
          if (created.secret) {
            showHookSecret({
              title: 'Webhook created — secret shown ONCE',
              hookPath: created.hook_path,
              secret: created.secret,
              onClose: () => triggersModal(flowId, ctx),
            });
            return false;      // the window holds the secret now — it must stay open
          } else if (kind === 'flow_run') {
            toast(`Saved — this flow starts when a run of “${created.source_flow_name}” finishes`);
          } else {
            toast('Trigger added');
          }
        } catch (err) { toast(err.message || 'Error', 'err'); }
        setTimeout(() => triggersModal(flowId, ctx), 100);
      } },
      { label: 'Close' },
    ],
    onMount: (overlay) => {
      const kindEl = overlay.querySelector('#trig-kind');
      const schedRow = overlay.querySelector('#trig-cron-row');
      const flowRow = overlay.querySelector('#trig-flow-row');
      const hint = overlay.querySelector('#trig-hint');
      const sync = () => {
        const kind = kindEl.value;
        schedRow.style.display = kind === 'cron' ? '' : 'none';
        flowRow.style.display = kind === 'flow_run' ? '' : 'none';
        hint.innerHTML = kind === 'cron'
          ? 'Five fields: minute hour day-of-month month day-of-week. 7 = Sunday.'
          : kind === 'webhook'
            ? 'After saving you get a URL + secret (shown once) for your git host.'
            : 'The flow above is only watched — its finished run starts <b>this</b> flow, '
              + 'with the inputs you give it (each finished run starts a new one).';
      };
      kindEl.onchange = sync; sync();
      overlay.addEventListener('click', (event) => {
        if (event.target.closest('a[href^="#"]')) closeModal();      // a link leaves the modal
      });
      overlay.querySelectorAll('[data-fire]').forEach((b) => {
        b.onclick = async () => {
          try { const r = await api.post(`/api/triggers/${b.dataset.fire}/fire`);
            if (r.status === 'failed') toast(r.error, 'err');    // missing [[KEY]] values
            else toast(`Flow run started: ${r.flow}`);
            const row = b.closest('.row');
            row.querySelector('.last-fired').textContent = `fired ${fmtTime(new Date().toISOString())}`;
            row.querySelector('.fired-run')?.remove();
            row.insertAdjacentHTML('beforeend',
              `<a class="fired-run tiny" href="#/runs/${esc(r.flow_run_id)}">open run →</a>`);
          } catch (err) { toast(err.message || 'Error', 'err'); }
        };
      });
      overlay.querySelectorAll('[data-secret]').forEach((b) => {
        b.onclick = () => renewHookSecret(triggers.find((t) => t.id === b.dataset.secret),
          { onClose: () => triggersModal(flowId, ctx) });
      });
      overlay.querySelectorAll('[data-toggle]').forEach((b) => {
        b.onclick = async () => {
          await api.patch(`/api/triggers/${b.dataset.toggle}`, { enabled: b.dataset.on !== 'true' });
          setTimeout(() => triggersModal(flowId, ctx), 100);
        };
      });
      overlay.querySelectorAll('[data-del-t]').forEach((b) => {
        b.onclick = async () => {
          if (!await confirmAction('Delete this trigger?')) return;
          await api.del(`/api/triggers/${b.dataset.delT}`);
          setTimeout(() => triggersModal(flowId, ctx), 100);
        };
      });
    },
  });
}

async function editor(flowId, ctx) {
  const flow = await api.get(`/api/flows/${flowId}`);
  await loadCopilot();   // the name sparkle + inspector buttons read it
  // The palette shows this project's library plus the global one — agents and
  // commands bound to another project never appear here (same rule as groups).
  // A global flow offers the global library (and keeps what its nodes already use).
  const flowProject = flow.project_id || '';
  const scope = flowProject ? `?project_id=${encodeURIComponent(flowProject)}` : '';
  const used = new Set((flow.graph?.nodes || []).flatMap((n) => [n.agent_id, n.command_id]));
  const usable = (item) => Boolean(flowProject) || !item.project_id || used.has(item.id);
  const [agents, projects, runs, commands, allFlows, allPlans, allRunners] = await Promise.all([
    api.get(`/api/agents${scope}`), api.get('/api/projects'),
    api.get(`/api/flow-runs?flow_id=${flowId}`), api.get(`/api/commands${scope}`),
    api.get('/api/flows'), api.get('/api/flow-chains'), api.get('/api/runners'),
  ]);
  const groupLibrary = flowProject
    ? await api.get(`/api/node-groups?project_id=${encodeURIComponent(flowProject)}`)
    : (await api.get('/api/node-groups')).filter((g) => !g.project_id);
  if (ctx.stale) return;
  const activeAgents = agents.filter((a) => !a.is_archived && usable(a));
  const usableCommands = (commands || []).filter(usable);
  const commandsById = Object.fromEntries(usableCommands.map((c) => [c.id, c]));
  let graph = JSON.parse(JSON.stringify(flow.graph || { nodes: [], edges: [] }));
  graph.nodes = graph.nodes || [];
  graph.edges = graph.edges || [];
  graph.groups = graph.groups || [];
  let groupTemplates = groupLibrary || [];
  // The definition is the source of truth — refresh the display snapshot of every
  // node that points at a predefined command (the text may have changed since).
  graph.nodes.forEach((n) => {
    if (n.kind === 'script' && n.command_id && commandsById[n.command_id]) {
      n.command = commandsById[n.command_id].command;
    }
  });

  ctx.setChrome(`Flow: ${flow.name}`, `
    <button class="btn small ghost" id="btn-example">Insert example</button>
    <label class="tiny faint layout-pick">Layout
      <select id="autolayout-mode" title="Arrange the nodes now — choosing a layout applies it (after a confirmation)">
        <option value="autolayout" selected>Autolayout</option>
        <option value="flow-right">Flow order (left → right)</option>
        <option value="flow-down">Flow order (top → bottom)</option>
        <option value="wrapped">Wrapped columns</option>
      </select>
    </label>
    <button class="btn small" id="btn-validate">Validate</button>
    <button class="btn small" id="btn-triggers">Triggers</button>
    <button class="btn small" id="btn-versions">Versions</button>
    <button class="btn small" id="btn-save">Save</button>
    <button class="btn small primary" id="btn-run">Run ▶</button>`,
    infoButton(`The canvas is the flow definition: drag nodes from the left palette, wire them with arrows — the arrow's condition decides when the next step starts — and click a node to edit it in the inspector. Dragging a node type, agent or command onto an arrow inserts it mid-chain. <b>Save</b> persists the graph as a new definition version; <b>Run</b> starts it in the current project (or one you pick, for a global flow). Node positions are geometry, not definition — dragging on the canvas does not burn a version.`));

  const usedIn = [
    ...(allPlans || []).filter((c) => (c.steps || []).some((s) => s.flow_id === flowId))
      .map((c) => `<a href="#/planned/chains/${esc(c.id)}">plan “${esc(c.name)}” →</a>`),
    ...(allFlows || []).filter((f) => f.id !== flowId && (f.graph?.nodes || [])
      .some((n) => ['subflow', 'foreach'].includes(n.kind) && n.flow_id === flowId))
      .map((f) => `<a href="#/flows/${esc(f.id)}">sub-flow of “${esc(f.name)}” →</a>`),
  ];

  let detailsOpen = true;
  try { detailsOpen = localStorage.getItem('orch_flow_details_open') !== 'false'; } catch { /* private mode */ }
  ctx.view.innerHTML = `
    <div class="fc-workspace">
    <details class="fc-details" id="fc-details"${detailsOpen ? ' open' : ''}>
      <summary><span class="fc-details-title">${icon('settings', 14)} Flow details</span>
        <span class="fc-details-hint">Name, project, description and files</span>
        <span class="fc-dirty" id="fc-dirty"></span>
        ${icon('chevronDown', 14, 'fc-details-chevron')}</summary>
    <div class="fc-meta">
      <label class="field"><span class="lbl">Name</span>
        <span class="row" style="gap:6px"><input type="text" id="f-name" style="flex:1" value="${esc(flow.name)}">${copilotFeature('names') ? `<button type="button" class="btn small ghost ico-only" id="f-name-ai" title="Helper: name this flow from its steps">${icon('sparkles', 12)}</button>` : ''}</span></label>
      <label class="field"><span class="lbl">Project</span>
        <select id="f-project">
          <option value="" ${flow.project_id ? '' : 'selected'}>Global — usable in every project</option>
          ${projects.map((p) => `<option value="${p.id}" ${flow.project_id === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select></label>
      <label class="field"><span class="lbl">Target branch</span>
        <input type="text" id="f-target-branch" style="flex:1" value="${esc(flow.target_branch || '')}" placeholder="e.g. main — empty = current HEAD">
        <span class="hint">Default branch an isolated run forks from and merges back into; a run may override it.</span></label>
      <label class="field fc-desc"><span class="lbl">Description</span>
        <span class="row" style="gap:6px;align-items:flex-start"><textarea id="f-desc" rows="2" style="flex:1" placeholder="What this flow does">${esc(flow.description || '')}</textarea>${copilotFeature('description') ? `<button type="button" class="btn small ghost ico-only" id="f-desc-ai" title="Helper: write a description from the flow name and steps">${icon('sparkles', 12)}</button>` : ''}</span></label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="f-tags"></div>
        <span class="hint">Colored labels shared by agents, flows, plans, sessions and chats —
          pick existing ones or type a new name to create it.</span></div>
      <div class="field fc-files"><span class="lbl">Files of the flow</span>
        ${attachedFilesHtml('flow-files')}
        <span class="hint" id="f-files-hint"></span></div>
      <label class="field"><span class="lbl">Properties panel</span>
        <span><input type="checkbox" id="f-hide-properties"> Hide the Properties panel while editing</span></label>
    </div>
    </details>
    <div class="fc-shell" id="fc-host"></div>
    </div>
    <div id="problems"></div>
    ${usedIn.length ? `<div class="row wrap tiny" style="margin-top:12px;gap:14px">
      <span class="faint">Used in:</span> ${usedIn.join('')}</div>` : ''}
    <div class="card" style="margin-top:14px">
      <div class="row" style="margin-bottom:8px"><b>Runs of this flow</b>
        <button class="btn small ghost right" id="refresh-runs">refresh</button></div>
      <div id="runs"></div>
    </div>
  `;

  const details = ctx.view.querySelector('#fc-details');
  details.addEventListener('toggle', () => {
    try { localStorage.setItem('orch_flow_details_open', String(details.open)); } catch { /* private mode */ }
  });

  let dirty = false;
  let stored = null;       // the flow as the server holds it: the JSON of what a save sends
  const badge = ctx.view.querySelector('#fc-dirty');
  const showDirty = () => { badge.textContent = dirty ? '● unsaved changes' : ''; };

  // Files saved with the flow: every run of it gets them.
  let flowFiles = [...(flow.files || [])];
  const flowBoxes = attachmentBoxes(ctx.view.querySelector('.fc-meta'));
  const sameFile = (a, b) => a.batch === b.batch && a.path === b.path;
  const agentsById = Object.fromEntries(agents.map((a) => [a.id, a]));
  const paintFilesHint = () => {
    const hint = ctx.view.querySelector('#f-files-hint');
    if (!hint) return;
    const takers = canvas.getGraph().nodes.some((n) => ['subflow', 'foreach'].includes(n.kind)
      || ((n.kind || 'agent') === 'agent' && agentsById[n.agent_id]?.capabilities?.ingest));
    const nobody = flowFiles.length > 0 && !takers;
    hint.classList.toggle('warn', nobody);
    hint.textContent = nobody
      ? '⚠ No step of this flow has an agent with “Attachments” — turn it on for an agent, '
        + 'or no agent gets these files.'
      : 'Every run gets them (Run, schedules, webhooks, after another flow): copied into the '
        + 'working directory for the agents with Attachments and for script steps. Remote '
        + 'machines do not receive them.';
  };

  const asStored = () => JSON.stringify({ ...payload(), files: flowFiles });
  const markDirty = () => {
    dirty = true;
    showDirty();
    queueMicrotask(() => {
      paintFilesHint();      // the graph may have gained or lost a taker
      // an undo may have brought the flow back to what is stored
      if (badge.isConnected && asStored() === stored) { dirty = false; showDirty(); }
    });
  };
  const wireFlowFiles = () => flowBoxes.wire('flow-files', {
    list: () => flowFiles,
    add: (refs) => { flowFiles = [...flowFiles, ...refs]; markDirty(); },
    remove: (gone) => { flowFiles = flowFiles.filter((ref) => !gone.includes(ref)); markDirty(); },
  });
  wireFlowFiles();
  ctx.view.querySelectorAll('#f-name, #f-desc, #f-project').forEach((el) => el.addEventListener('input', markDirty));
  // Both meta buttons spin while their helper call runs.
  const setMetaBtnBusy = (btn, on) => {
    if (!btn) return;
    if (on) {
      btn.dataset.copilotOrig = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span>';
    } else {
      btn.disabled = false;
      if (btn.dataset.copilotOrig) btn.innerHTML = btn.dataset.copilotOrig;
    }
  };
  const nameAiBtn = ctx.view.querySelector('#f-name-ai');
  if (nameAiBtn) nameAiBtn.onclick = async () => {
    const text = [
      ctx.view.querySelector('#f-desc')?.value || '',
      (graph.nodes || []).map((n) => n.label || n.key).join(' → '),
    ].filter(Boolean).join('\n');
    setMetaBtnBusy(nameAiBtn, true);
    try {
      const res = await copilotComplete('name', { text });
      const nameEl = ctx.view.querySelector('#f-name');
      if (res.name) {
        nameEl.value = res.name;
        nameEl.dispatchEvent(new Event('input', { bubbles: true }));
        toast('Helper named the flow', 'ok');
      }
    } catch (err) { toast(err.message || 'Helper failed', 'err'); }
    setMetaBtnBusy(nameAiBtn, false);
  };
  const descAiBtn = ctx.view.querySelector('#f-desc-ai');
  if (descAiBtn) descAiBtn.onclick = async () => {
    const text = [
      ctx.view.querySelector('#f-name')?.value || '',
      (graph.nodes || []).map((n) => n.label || n.key).join(' → '),
    ].filter(Boolean).join('\n');
    if (!text.trim()) { toast('Name the flow or add steps first', 'err'); return; }
    setMetaBtnBusy(descAiBtn, true);
    try {
      const res = await copilotComplete('description', { text });
      const descEl = ctx.view.querySelector('#f-desc');
      const description = (res.description || res.text || '').trim();
      if (description && descEl) {
        descEl.value = description;
        descEl.dispatchEvent(new Event('input', { bubbles: true }));
        toast('Helper described the flow', 'ok');
      } else {
        toast('Helper returned nothing', 'err');
      }
    } catch (err) { toast(err.message || 'Helper failed', 'err'); }
    setMetaBtnBusy(descAiBtn, false);
  };

  const canvas = createFlowCanvas({
    host: ctx.view.querySelector('#fc-host'),
    graph, agents: activeAgents, commands: usableCommands, onChange: markDirty,
    projectId: flow.project_id || null,
    flowId, flowName: flow.name || '', flowDescription: flow.description || '',
    runners: allRunners || [],
    // A sub-flow or fan-out node links to the flow it runs; leaving saves the draft.
    onOpenFlow: (id) => ctx.navigate(`#/flows/${id}`),
    templates: groupTemplates,
    // The inspector of an agent step can attach files to the agent itself.
    onAgentFiles: async (agentId, patch) => (
      await api.patch(`/api/agents/${agentId}/files`, patch)).files,
    // A pasted step (or a group saved by an earlier version) may bring files of its
    // own: they join the files of the flow.
    onStepFiles: (refs) => {
      const fresh = refs.filter((ref) => !flowFiles.some((known) => sameFile(known, ref)));
      if (!fresh.length) return;
      flowFiles = [...flowFiles, ...fresh];
      wireFlowFiles();                   // repaint
      markDirty();
      toast(`${fresh.length === 1 ? '1 file' : `${fresh.length} files`} of the pasted step `
        + 'added to the files of the flow');
    },
    // Every flow but this one — the sub-flow / fan-out picker in the inspector
    // must not offer the flow itself (validation refuses that too).
    flows: (allFlows || []).filter((f) => f.id !== flowId),
    // The group library: saving a selection, and keeping the palette in sync with it.
    // A plain save joins the flow's project (the global library when the flow
    // has none); a global share (global: true) goes to the shared library and
    // promotes project-local members — make_global carries the user's yes to
    // the warning the canvas shows first.
    onSaveGroup: async ({ name, nodes, edges, global: shareGlobally = false,
                          make_global = false }) => {
      const created = await api.post('/api/node-groups', {
        name, description: '', nodes, edges,
        project_id: shareGlobally ? null : (flow.project_id || null),
        make_global: shareGlobally ? make_global : false,
      });
      // A global share of an already-shared group returns the stored template
      // instead of a new one — do not list it twice in the palette.
      if (!groupTemplates.some((t) => t.id === created.id))
        groupTemplates = [...groupTemplates, created];
      canvas.setTemplates(groupTemplates);
      toast(created.already_global
        ? `Group “${created.name}” is already in the global library`
        : shareGlobally
          ? `Group “${created.name}” shared globally`
          : `Group “${created.name}” saved to the library`, 'ok');
      return created;
    },
    onRenameGroup: async (template, name) => {
      const updated = await api.patch(`/api/node-groups/${template.id}`, { name });
      const index = groupTemplates.findIndex((t) => t.id === template.id);
      if (index >= 0) groupTemplates[index] = updated;
      canvas.setTemplates(groupTemplates);
      toast('Group renamed', 'ok');
    },
    onDeleteGroup: async (template) => {
      if (!await confirmAction(`Delete the group “${template.name}” from the library? A flow that `
        + 'already holds it keeps its nodes.', 'Delete')) return;
      await api.del(`/api/node-groups/${template.id}`);
      groupTemplates = groupTemplates.filter((t) => t.id !== template.id);
      canvas.setTemplates(groupTemplates);
      toast('Group removed from the library', 'ok');
    },
  });
  // A double-click on an agent node in a run preview lands here: centre and
  // pulse that agent once the canvas is drawn.
  consumeFlowHighlight(flowId, canvas);
  paintFilesHint();

  // The Flow details choice: never show the Properties panel while editing
  // (the selection still works — the panel just stays closed). Remembered
  // across visits, like the details bar's own open state above.
  const hideProperties = ctx.view.querySelector('#f-hide-properties');
  if (hideProperties) {
    let blocked = false;
    try { blocked = localStorage.getItem('orch_flow_hide_properties') === 'true'; } catch { /* private mode */ }
    hideProperties.checked = blocked;
    canvas.setInspectorBlocked?.(blocked);
    hideProperties.onchange = () => {
      canvas.setInspectorBlocked?.(hideProperties.checked);
      try { localStorage.setItem('orch_flow_hide_properties', String(hideProperties.checked)); }
      catch { /* private mode */ }
    };
  }
  // Tags: the picker lives in Flow details; payload() sends tag_ids only
  // when the selection differs from what the server holds.
  let tagPicker = null;
  let originalTagIds = (flow.tags || []).map((t) => t.id);
  try {
    tagPicker = mountTagPicker(ctx.view.querySelector('#f-tags'), {
      initial: flow.tags || [], onChange: () => markDirty(),
    });
  } catch { tagPicker = null; }
  stored = asStored();
  const autosave = () => {
    if (dirty || flowBoxes.busy()) return save({ silent: true });
    return null;
  };

  function payload() {
    const data = canvas.getGraph();
    const out = {
      name: ctx.view.querySelector('#f-name').value.trim() || 'Flow',
      target_branch: ctx.view.querySelector('#f-target-branch')?.value.trim() || '',
      description: ctx.view.querySelector('#f-desc').value.trim(),
      project_id: ctx.view.querySelector('#f-project').value || null,   // null = global
      nodes: data.nodes,
      edges: data.edges,
      groups: data.groups,
    };
    // Omitted when unchanged — the server then leaves the saved tags alone.
    if (tagPicker && !sameIdSet(tagPicker.getIds(), originalTagIds)) {
      out.tag_ids = tagPicker.getIds();
    }
    return out;
  }

  async function save({ silent = false } = {}) {
    const body = payload();          // read now — the view may be gone after an await
    await flowBoxes.settle();        // files still uploading belong to the flow
    Object.assign(body, canvas.getGraph(), { files: flowFiles });
    await api.patch(`/api/flows/${flowId}`, body);
    if (Array.isArray(body.tag_ids)) originalTagIds = [...body.tag_ids];
    // Drop tag_ids from the stored snapshot: payload() omits it again once
    // the baseline above matches, so the two stay comparable.
    stored = JSON.stringify({ ...body, tag_ids: undefined });
    // something may have changed while the request was on its way
    dirty = badge.isConnected && asStored() !== stored;
    showDirty();
    if (!silent) toast('Flow saved', 'ok');
    return body;
  }

  function renderRuns() {
    const box = ctx.view.querySelector('#runs');
    box.innerHTML = runs.length ? runs.slice(0, 12).map((r) => `
      <div class="row" style="padding:6px 0;border-bottom:1px solid var(--border-soft);cursor:pointer" data-goto="${r.id}">
        ${statusBadge(r.status)}
        <span class="tiny faint">${fmtTime(r.started_at || r.created_at)}</span>
        <span class="tiny mono faint right">${esc((r.inputs?.task || '').slice(0, 34))}</span>
      </div>`).join('') : '<div class="tiny faint">no runs</div>';
    box.querySelectorAll('[data-goto]').forEach((row) => {
      row.onclick = () => ctx.navigate(`#/runs/${row.dataset.goto}`);
    });
  }
  renderRuns();

  ctx.view.querySelector('#refresh-runs').onclick = async () => {
    const fresh = await api.get(`/api/flow-runs?flow_id=${flowId}`);
    runs.length = 0;
    runs.push(...fresh);
    renderRuns();
  };

  // Picking a layout applies it right away (the canvas confirms first); when
  // the confirmation is declined the select goes back to the arrangement in effect.
  const layoutSelect = document.getElementById('autolayout-mode');
  let layoutInEffect = layoutSelect?.value || 'flow-right';
  if (layoutSelect) layoutSelect.onchange = async () => {
    const ok = await canvas.layout(layoutSelect.value);
    if (ok) layoutInEffect = layoutSelect.value;
    else layoutSelect.value = layoutInEffect;
  };
  document.getElementById('btn-save').onclick = () => save();

  document.getElementById('btn-example').onclick = () => {
    if (activeAgents.length < 2) {
      toast('The example needs two agents', 'err');
      return;
    }
    const pick = (i) => activeAgents[i % activeAgents.length].id;
    const example = {
      nodes: [
        { key: 'plan', kind: 'agent', label: 'Plan', agent_id: pick(0), position: { x: 60, y: 40 },
          prompt: 'Plan the work for this task:\n\n{{ inputs.task }}\n\nReturn a concise plan in the plan field.',
          output_schema: { type: 'object', properties: { plan: { type: 'string' } }, required: ['plan'] } },
        { key: 'gate', kind: 'approval', label: 'Plan approval', position: { x: 60, y: 190 },
          message: 'Approve the plan before implementation' },
        { key: 'code', kind: 'agent', label: 'Implementation', agent_id: pick(1), position: { x: 60, y: 340 },
          prompt: 'Implement this plan in the repository:\n\n{{ nodes.plan.output.plan }}\n\nBriefly describe what you changed.' },
        { key: 'test', kind: 'script', label: 'Tests', command: 'git status --short', position: { x: 340, y: 340 } },
        { key: 'review', kind: 'agent', label: 'Review', agent_id: pick(0), position: { x: 620, y: 340 },
          prompt: 'Review the changes. Put the result in the verdict field: "ok" or "changes".',
          output_schema: { type: 'object', properties: { verdict: { type: 'string' } }, required: ['verdict'] } },
      ],
      edges: [
        { from: 'plan', to: 'gate', condition: 'always' },
        { from: 'gate', to: 'code', condition: 'always' },
        { from: 'code', to: 'test', condition: 'always' },
        { from: 'test', to: 'review', condition: 'on_success' },
        { from: 'code', to: 'review', condition: 'on_failure' },
      ],
    };
    graph = example;
    canvas.reload(graph);
    markDirty();
    toast('Example inserted — check the agents and save', 'ok');
  };

  document.getElementById('btn-triggers').onclick = () => triggersModal(flowId, ctx);

  document.getElementById('btn-versions').onclick = () => openVersions({
    kind: 'flow', id: flowId, name: flow.name,
    onChanged: () => editor(flowId, ctx),
  });

  document.getElementById('btn-validate').onclick = async () => {
    await save({ silent: true });
    const result = await api.post(`/api/flows/${flowId}/validate`);
    const box = ctx.view.querySelector('#problems');
    if (result.ok) {
      box.innerHTML = '<div class="notice" style="margin:12px 0 0">The graph is valid.</div>';
      toast('Flow is valid', 'ok');
    } else {
      box.innerHTML = `<div class="notice err" style="margin:12px 0 0"><b>Problems:</b>
        <ul style="margin:6px 0 0">${result.problems.map((p) => `<li>${esc(p)}</li>`).join('')}</ul></div>`;
    }
  };

  document.getElementById('btn-run').onclick = async () => {
    await autosave();
    runFlowModal(flowId, allFlows, ctx);
  };

  // Ctrl+S saves the whole flow — whatever is being edited right now: the name, the
  // description or the project select (capture phase: before the canvas commits its
  // own inspector fields), and the node the user is typing into. Committing the field
  // re-renders the inspector, which replaces the focused input — so the caret's spot
  // is remembered and restored right after, and the canvas' own (bubble-phase)
  // Ctrl+S handler is skipped to avoid a second commit.
  const onCtrlS = (event) => {
    if (!((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's')) return;
    event.preventDefault();
    event.stopPropagation();
    const active = document.activeElement;
    let caret = null;
    if (active instanceof HTMLSelectElement) {
      active.blur();
    } else if (active instanceof HTMLTextAreaElement || active instanceof HTMLInputElement) {
      caret = { id: active.id, start: active.selectionStart, end: active.selectionEnd };
      active.dispatchEvent(new Event('change'));
    }
    const refocus = () => {
      if (!caret?.id) return;
      const el = ctx.view.querySelector(`#${CSS.escape(caret.id)}`);
      if (!el || el === document.activeElement) return;
      el.focus();
      try { el.setSelectionRange(caret.start, caret.end); } catch { /* no caret in this type */ }
    };
    refocus();
    save().finally(refocus);
  };
  document.addEventListener('keydown', onCtrlS, true);

  // Leaving the editor with unsaved changes would throw them away — the node layout the
  // user arranged above all — so the last state is written back as a silent draft.
  window.addEventListener('hashchange', () => {
    document.removeEventListener('keydown', onCtrlS, true);
    tagPicker?.destroy();
    canvas.destroy();
    if (dirty || flowBoxes.busy()) {
      save({ silent: true }).catch((err) => toast(err.message || 'Could not save the flow', 'err'));
    }
  }, { once: true });
}
