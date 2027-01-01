import { saveFlowFile } from './gallery.js';
import { api, token } from '../api.js';
import {
  esc, icon, modal, statusBadge, approvalChip, triggerChip, toast, fmtTime, confirmAction,
  emptyState, viewMode, wireViewToggle, wireFilter, closeModal, infoButton, wireBulkBar,
  bulkReport, listBar, moreOptions, copyText,
} from '../ui.js';
import { confirmDeleteWithImpact, fetchBulkDeleteImpact, purgeQuery } from '../delete-impact.js';
import { currentProjectId, listQuery, scopeChip } from '../context.js';
import { inputKeys, kvEditor, readKv, wireKv } from '../kv.js';
import { runFilesHtml, wireRunFiles } from '../run-files.js';
import { flowFilesHtml, keysHtml, missingKeys, typedVars, wireRunForm } from '../run-form.js';
import { attachedFilesHtml, attachmentBoxes } from '../attached-files.js';
import { createFlowCanvas } from './flow-canvas.js';
import { FLOW_HIGHLIGHT_KEY } from './flow-diagram.js';
import { loadCopilot, copilotFeature, copilotComplete } from '../copilot.js';
import { openVersions } from './versions.js';
import { renewHookSecret, showHookSecret } from '../webhook.js';
import { mountTagPicker, renderTags, sameIdSet, tagFilterQuery, wireTagFilterBar } from '../tags.js';
import { inSight, pinnedFirst, pinToggle, readonlyBadge, setMarks, thingMenu } from '../marks.js';

// Tag filter (OR logic) for the list: kept across re-renders so toggling a
// chip refetches with the selection instead of losing it.
let flowTagFilter = [];

// The state of a flow is the state of its last run; a decision it waits for goes first.
const FLOW_STATES = [
  ['waiting', 'Needs approval'], ['running', 'Running'], ['succeeded', 'Done'], ['failed', 'Failed'],
  ['cancelled', 'Cancelled'], ['never', 'Never run'],
];
let flowStateFilter = '';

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
    toast('This step of the run is no longer in this flow — it may have been removed or renamed', 'err');
  }
}

export async function flowsView(args, ctx) {
  const flowId = args[0];
  if (flowId) return editor(flowId, ctx);

  const projectId = currentProjectId();
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
  const flowQs = `?archived=false&${listQuery()}${tagFilterQuery(flowTagFilter)}`;
  const mode = viewMode('flows', 'grid');
  ctx.setChrome('Flows', '<button class="btn primary" id="new-flow">+ New flow</button>',
    infoButton(`A flow is a set of steps you can run again and again: one agent finishes, the next one starts.
      A <b>global</b> flow has no project of its own — you pick one when you run it.`));
  wireViewToggle(() => flowsView(args, ctx));
  const [found, runs, projects, pending, systemInfo] = await Promise.all([
    api.get(`/api/flows${flowQs}`), api.get(`/api/flow-runs?latest=true${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ''}`), api.get('/api/projects'),
    // everything still waiting on a human — grouped per flow for the chip
    api.get(`/api/approvals/pending${qs}`),
    loadCopilot(),
    // LAN mode gates the Share entry (a loopback link helps nobody else);
    // a failed probe just hides it, never the list.
    api.get('/api/system').catch(() => null),
  ]);
  const lanOn = Boolean(systemInfo?.lan);
  if (ctx.stale) return;
  const allFlows = pinnedFirst(found);
  const lastRun = {};
  runs.forEach((r) => { if (!lastRun[r.flow_id]) lastRun[r.flow_id] = r; });
  const pendingByFlow = {};
  pending.forEach((a) => {
    if (a.flow_id) (pendingByFlow[a.flow_id] = pendingByFlow[a.flow_id] || []).push(a);
  });
  const stateOf = (flow) => {
    const status = lastRun[flow.id]?.status;
    if ((pendingByFlow[flow.id] || []).length) return 'waiting';
    if (!status) return 'never';
    return ['pending', 'running', 'waiting'].includes(status) ? 'running' : status;
  };
  const perState = {};
  allFlows.forEach((flow) => { perState[stateOf(flow)] = (perState[stateOf(flow)] || 0) + 1; });
  const flows = flowStateFilter ? allFlows.filter((flow) => stateOf(flow) === flowStateFilter) : allFlows;
  const stateFilterHtml = `<select data-state-filter aria-label="Status">
    <option value="">Any status (${allFlows.length})</option>
    ${FLOW_STATES.filter(([key]) => perState[key] || key === flowStateFilter).map(([key, label]) =>
      `<option value="${key}" ${key === flowStateFilter ? 'selected' : ''}>${label} (${perState[key] || 0})</option>`).join('')}</select>`;
  const flowMenu = (flow, run) => thingMenu('flow', flow, [
    { label: 'Edit', attrs: `data-open="${flow.id}"`, icon: 'settings' },
    run && { label: 'Open the last run', attrs: `data-run="${run.id}"`, icon: 'runs' },
    { label: 'Start automatically…', attrs: `data-triggers="${flow.id}"`, icon: 'clock' },
    { label: 'Versions', attrs: `data-versions="${flow.id}"`, icon: 'history' },
    { label: 'Duplicate', attrs: `data-dup="${flow.id}"`, icon: 'copy' },
    lanOn && { label: 'Share…', attrs: `data-share-link="${flow.id}"`, icon: 'link' },
    { label: 'Save as a file', attrs: `data-share="${flow.id}"`, icon: 'download' },
    '-',
    { label: 'Delete', attrs: `data-del="${flow.id}"`, icon: 'x', danger: true },
  ]);
  const size = (flow) => {
    const n = (flow.graph?.nodes || []).filter((node) => node.kind !== 'note').length;
    return `${n} ${n === 1 ? 'step' : 'steps'}`;
  };
  // A decision to take says more than "running": it replaces the status, never doubles it.
  const state = (flow, run) => {
    const waiting = (pendingByFlow[flow.id] || []).length;
    return waiting ? approvalChip(waiting) : run ? statusBadge(run.status) : '';
  };

  const gridHtml = `<div class="grid">${flows.map((flow) => {
      const run = lastRun[flow.id];
      return `<div class="card" data-filter-name="${esc(flow.name)}" data-card="[data-open]" tabindex="0">
        <div class="card-top"><input type="checkbox" class="bulk-check" data-bulk-id="${flow.id}" title="Select flow">
          <div class="flex1"><b>${esc(flow.name)}</b>
            <div class="card-meta">${size(flow)} · ${run ? `last run ${fmtTime(run.created_at)}` : 'never run'}</div></div>
          ${flowMenu(flow, run)}</div>
        <p class="card-desc">${esc(flow.description || 'No description')}</p>
        <div class="row wrap card-foot">
          <button class="btn small primary" data-run-flow="${flow.id}">${icon('play', 12)} Run</button>
          <span class="row wrap card-tags">${readonlyBadge(flow)}${state(flow, run)}${scopeChip(flow.project_id, { projects })}${flow.tags?.length ? renderTags(flow.tags) : ''}</span>
        </div>
      </div>`;
    }).join('')}</div>`;

  const listHtml = `<table class="table">
    <thead><tr><th class="w-30"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Flow</th><th>Last run</th><th></th><th></th></tr></thead>
    <tbody>${flows.map((flow) => {
      const run = lastRun[flow.id];
      return `<tr data-filter-name="${esc(flow.name)}" data-card="[data-open]" tabindex="0">
        <td><input type="checkbox" class="bulk-check" data-bulk-id="${flow.id}" title="Select flow"></td>
        <td><b>${esc(flow.name)}</b>
          <div class="card-meta truncate maxw-440">${size(flow)}${flow.description ? ` · ${esc(flow.description)}` : ''}</div></td>
        <td class="nowrap">${run ? `${state(flow, run)} <span class="tiny faint">${fmtTime(run.created_at)}</span>` : '<span class="tiny faint">never run</span>'}</td>
        <td><span class="row wrap card-tags">${readonlyBadge(flow)}${scopeChip(flow.project_id, { projects })}${flow.tags?.length ? renderTags(flow.tags) : ''}</span></td>
        <td class="right nowrap"><button class="btn small" data-run-flow="${flow.id}">${icon('play', 12)} Run</button> ${flowMenu(flow, run)}</td>
      </tr>`;
    }).join('')}</tbody></table>`;

  ctx.view.innerHTML = `
    ${listBar({ key: 'flows', mode, filters: stateFilterHtml, tags: 'tag-filter-bar', select: true,
      archive: 'flow', archives: 'flows' })}
    ${flows.length ? (mode === 'list' ? listHtml : gridHtml)
      : flowTagFilter.length || flowStateFilter ? emptyState('No matching flows', 'Change the filters above to see more.')
        : emptyState('No flows yet', 'Chain agents, scripts and approvals into something you can run again and again, or start from a ready-made one.',
          { label: 'Create a flow', click: '#new-flow' })}
  `;
  ctx.view.querySelector('[data-state-filter]').onchange = (event) => {
    flowStateFilter = event.target.value;
    flowsView(args, ctx);
  };
  const tagBar = ctx.view.querySelector('#tag-filter-bar');
  if (tagBar) wireTagFilterBar(tagBar, {
    selected: flowTagFilter,
    onChange: (ids) => { flowTagFilter = ids; flowsView(args, ctx); },
  });
  wireFilter(ctx.view, 'flows');
  wireBulkBar(ctx.view, {
    selected: new Set(), projects,
    onDelete: async (ids) => {
      const { confirmed, purge } = await confirmDeleteWithImpact({
        message: `Delete ${ids.length} flow(s) together with their run history?`,
        fetchImpact: () => fetchBulkDeleteImpact((id) => `/api/flows/${id}/delete-impact`, ids),
      });
      if (!confirmed) return;
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.del(`/api/flows/${id}${purgeQuery(purge)}`))), 'flow', () => flowsView(args, ctx));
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
  // Read-only flows: Edit opens the view-only editor and Run stays allowed;
  // Duplicate, Delete and trigger editing are definition edits.
  const flowById = Object.fromEntries(flows.map((f) => [f.id, f]));
  ctx.view.querySelectorAll('[data-dup], [data-del], [data-triggers]').forEach((b) => {
    if (flowById[b.dataset.dup || b.dataset.del || b.dataset.triggers]?.readonly) b.disabled = true;
  });
  ctx.view.querySelectorAll('[data-share]').forEach((b) => {
    b.onclick = () => saveFlowFile(b.dataset.share).catch((err) => toast(err.message || 'Could not save the flow', 'err'));
  });
  ctx.view.querySelectorAll('[data-share-link]').forEach((b) => {
    b.onclick = () => openShareDialog(b.dataset.shareLink,
      flows.find((f) => f.id === b.dataset.shareLink)?.name || '');
  });
  ctx.view.querySelectorAll('[data-dup]').forEach((b) => {
    b.onclick = async () => {
      if (flowById[b.dataset.dup]?.readonly) { toast('This flow is read-only — unlock it to edit', 'err'); return; }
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
    b.onclick = () => triggersModal(b.dataset.triggers, ctx, { readonly: !!flowById[b.dataset.triggers]?.readonly });
  });
  ctx.view.querySelectorAll('[data-versions]').forEach((b) => {
    b.onclick = () => {
      const flow = flows.find((f) => f.id === b.dataset.versions);
      openVersions({ kind: 'flow', id: b.dataset.versions, name: flow?.name || '',
                     onChanged: () => flowsView([], ctx) });
    };
  });
  ctx.view.querySelectorAll('[data-run-flow]').forEach((b) => {
    b.onclick = () => runFlowModal(b.dataset.runFlow, allFlows, ctx);
  });
  ctx.view.querySelectorAll('[data-run]').forEach((b) => {
    b.onclick = () => ctx.navigate(`#/runs/${b.dataset.run}`);
  });
  ctx.view.querySelectorAll('[data-del]').forEach((b) => {
    b.onclick = async () => {
      if (flowById[b.dataset.del]?.readonly) { toast('This flow is read-only — unlock it to edit', 'err'); return; }
      const { confirmed, purge } = await confirmDeleteWithImpact({
        message: 'Delete this flow together with its run history?',
        fetchImpact: () => api.get(`/api/flows/${b.dataset.del}/delete-impact`),
      });
      if (!confirmed) return;
      await api.del(`/api/flows/${b.dataset.del}${purgeQuery(purge)}`);
      toast('Flow deleted', 'ok');
      flowsView([], ctx);
    };
  });
}

/**
 * A ready link to the flow's share document, for another machine on the LAN.
 * Host and port come from the address this page was opened with (as in
 * machines.js), so the link works from whatever address the user reached
 * this instance by — never a guessed loopback. The token travels in the
 * query string because the guard accepts `?token=` like the header.
 */
function shareLinkUrl(flowId) {
  const host = window.location.hostname || 'localhost';
  const port = window.location.port ? `:${window.location.port}` : '';
  return `http://${host}${port}/api/flows/${flowId}/share?token=${encodeURIComponent(token())}`;
}

/**
 * The Share dialog: read-only link plus a Copy button, modelled on the
 * New machine / secret dialog in machines.js. Shown only in LAN mode
 * (the menus gate on `GET /api/system` → `lan`).
 */
function openShareDialog(flowId, flowName) {
  modal({
    title: flowName ? `Share “${flowName}”` : 'Share flow',
    wide: true,
    body: `<div class="notice warn mb-12">
        This link carries the instance token (<span class="mono">APP_TOKEN</span>).
        Anyone who has it can access <b>this whole instance</b>, not just this flow —
        treat it like a password and share it only with people you trust on your network.
      </div>
      <label class="field"><span class="lbl">Link to this flow</span>
        <input type="text" id="share-link" readonly class="mono" value="${esc(shareLinkUrl(flowId))}">
        <span class="hint">Open it on another machine on the same network to look at and import this flow.</span>
      </label>`,
    actions: [
      {
        label: 'Copy link', kind: 'primary',
        onClick: async (overlay) => {
          const field = overlay.querySelector('#share-link');
          field.select();
          if (await copyText(field.value)) toast('Copied to clipboard', 'ok');
          else toast('Copy failed — select the link and copy it by hand', 'err');
          return false;   // the window stays open, like the machine secret dialog
        },
      },
      { label: 'Close', kind: 'ghost' },
    ],
  });
}

/**
 * The "Run flow" dialog — shared by the editor and the flow list, so a flow can also be
 * started straight from its card, without opening the editor first. The dialog either
 * starts a run now or saves an "after another flow finishes" trigger; both paths keep
 * the same inputs, so a triggered run sees exactly what was typed here.
 */
async function runFlowModal(flowId, allFlows, ctx) {
  const others = inSight(allFlows).filter((f) => f.id !== flowId);   // a flow cannot start after itself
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
    title: `Run “${flow.name}”`,
    body: `${keys.length ? `<div class="field">
        <span class="lbl">What should it work on?</span>
        ${kvEditor('run-inputs', { keys, typed: true, files: form.takes_files, add: false })}
      </div>` : ''}
      <div id="r-keys">${keysHtml(form)}</div>
      <div class="notice warn mb-12" id="r-keys-note" hidden></div>
      ${flowFilesHtml(form)}
      ${flow.project_id ? '' : `<label class="field" id="r-project-row">
        <span class="lbl">Project</span>
        <select id="r-project">
          <option value="">No project — each agent uses its own folder</option>
          ${projects.map((p) => `<option value="${esc(p.id)}" ${p.id === currentProjectId() ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select></label>`}
      ${form.takes_files ? `<div id="r-files">${runFilesHtml()}</div>` : ''}
      ${moreOptions('Safe copy and merging', `<label class="field flex gap-8 items-center">
        <input type="checkbox" id="r-isolate" class="w-auto">
        <span>Work on a separate copy <span class="muted tiny">(git worktree — your files stay untouched)</span></span></label>
      <label class="field flex gap-8 items-center">
        <input type="checkbox" id="r-isolate-agents" class="w-auto">
        <span>Give every agent its own copy <span class="muted tiny">(joined after each step)</span></span></label>
      <label class="field flex gap-8 items-center">
        <input type="checkbox" id="r-merge-on-finish" class="w-auto">
        <span>Merge the result when the run succeeds <span class="muted tiny">(only if the branch has not moved)</span></span></label>
      <label class="field" id="r-target-row">
        <span class="lbl">Branch to start from and merge into</span>
        <input type="text" id="r-target-branch" placeholder="${esc(flow.target_branch || 'the current one')}"></label>`)}
      ${moreOptions('Start later', `      <div class="field">
        <span class="lbl">When</span>
        <select id="r-when">
          <option value="now">Now</option>
          <option value="after">When another flow finishes</option>
        </select>
      </div>
      <div id="r-after" style="display:none">
        <div class="row wrap gap-8">
          <select id="r-src" class="flex2 minw-200">
            <option value="">— pick the flow it waits for —</option>
            ${others.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join('')}
          </select>
          <select id="r-outcome">
            <option value="any">any finished run</option>
            <option value="succeeded">only when it succeeded</option>
            <option value="failed">only when it failed</option>
          </select>
        </div>
        <p class="muted tiny mt-6" id="r-after-hint"></p>
      </div>`)}`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Run', kind: 'primary',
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
  if (t.kind === 'cron') {
    return `every ${esc(t.schedule)} ${t.timezone ? `(in ${esc(t.timezone)})` : '(local time)'}`;
  }
  return `on an HTTP call to ${`…/hooks/${t.id.slice(0, 8)}…`}`;
}

async function triggersModal(flowId, ctx, { readonly = false } = {}) {
  const [triggers, flows, zones] = await Promise.all([
    api.get(`/api/flows/${flowId}/triggers`), api.get('/api/flows'),
    api.get('/api/system/timezones').catch(() => ({ timezones: [] })),
  ]);
  if (ctx.stale) return;
  const others = inSight(flows).filter((f) => f.id !== flowId);      // a flow cannot wait for itself
  const listHtml = triggers.length ? triggers.map((t) => `
    <div class="row gap-8 py-8 border-b-soft">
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
      ${readonly ? '<div class="notice warn mb-12">This flow is read-only — triggers can be viewed and fired, but not added, changed or deleted. Unlock it to edit.</div>' : ''}
      <p class="muted tiny mb-8">
        Three ways to start this flow without pressing Run: on a schedule, from the outside,
        or <b>when a run of another flow finishes</b>. The third one is a trigger, not a lock —
        you can still start this flow by hand at any time, and while that other flow has
        nothing running the trigger just <b>waits</b> for its next finished run.
      </p>
      <div id="trig-list">${listHtml}</div>
      <h3 class="mt-16 mb-8">Add trigger</h3>
      <div class="row wrap gap-8">
        <select id="trig-kind">
          <option value="flow_run">when another flow finishes</option>
          <option value="cron">cron (schedule)</option>
          <option value="webhook">webhook (HTTP)</option>
        </select>
        <input id="trig-name" placeholder="name" class="flex1 minw-120">
      </div>
      <div class="row wrap gap-8 mt-8" id="trig-flow-row">
        <select id="trig-src" class="flex2 minw-200">
          <option value="">— pick the flow it waits for —</option>
          ${others.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join('')}
        </select>
        <select id="trig-outcome">
          <option value="any">any finished run</option>
          <option value="succeeded">only when it succeeded</option>
          <option value="failed">only when it failed</option>
        </select>
      </div>
      <div class="row wrap gap-8 mt-8" id="trig-cron-row">
        <input id="trig-sched" placeholder="cron: */30 * * * *  (min hour dom mon dow)"
               class="flex2 minw-200">
        <input id="trig-zone" list="trig-zones" class="flex1 minw-160"
               placeholder="timezone (blank = this computer)">
        <datalist id="trig-zones">
          ${(zones.timezones || []).map((z) => `<option value="${esc(z)}"></option>`).join('')}
        </datalist>
      </div>
      <label class="field flex gap-8 items-center mt-8">
        <input type="checkbox" id="trig-isolate" class="w-auto">
        <span>Every run this trigger starts gets its own git worktree
          <span class="muted tiny">(off by default)</span></span></label>
      <p class="muted tiny mt-6" id="trig-hint"></p>`,
    actions: [
      { label: 'Add', kind: 'primary', onClick: async (overlay) => {
        if (readonly) { toast('This flow is read-only — unlock it to edit', 'err'); return; }
        const kind = overlay.querySelector('#trig-kind').value;
        const body = {
          kind,
          name: overlay.querySelector('#trig-name').value.trim(),
          schedule: overlay.querySelector('#trig-sched').value.trim(),
          source_flow_id: kind === 'flow_run' ? overlay.querySelector('#trig-src').value : null,
          source_outcome: overlay.querySelector('#trig-outcome').value,
          timezone: kind === 'cron' ? overlay.querySelector('#trig-zone').value.trim() : '',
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
      if (readonly) {
        overlay.querySelectorAll('#trig-kind, #trig-name, #trig-src, #trig-outcome, #trig-sched, #trig-zone, #trig-isolate, [data-toggle], [data-del-t], [data-secret], [data-action="0"]')
          .forEach((el) => { el.disabled = true; });
      }
      const kindEl = overlay.querySelector('#trig-kind');
      const schedRow = overlay.querySelector('#trig-cron-row');
      const flowRow = overlay.querySelector('#trig-flow-row');
      const hint = overlay.querySelector('#trig-hint');
      const sync = () => {
        const kind = kindEl.value;
        schedRow.style.display = kind === 'cron' ? '' : 'none';
        flowRow.style.display = kind === 'flow_run' ? '' : 'none';
        hint.innerHTML = kind === 'cron'
          ? 'Five fields: minute hour day-of-month month day-of-week. 7 = Sunday. '
            + 'Pick a timezone (e.g. Europe/Warsaw) or leave it blank for this computer.'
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
  const readonly = !!flow.readonly;   // view-only: no saving, no canvas or settings edits
  await loadCopilot();   // the name sparkle + inspector buttons read it
  // The palette shows this project's library plus the global one — agents and
  // commands bound to another project never appear here (same rule as groups).
  // A global flow offers the global library (and keeps what its nodes already use).
  const flowProject = flow.project_id || '';
  const scope = flowProject ? `?project_id=${encodeURIComponent(flowProject)}` : '';
  const used = new Set((flow.graph?.nodes || []).flatMap((n) => [n.agent_id, n.command_id, ...(n.rivals || [])]));
  const usable = (item) => used.has(item.id)
    || (!item.archived && (Boolean(flowProject) || !item.project_id));
  const [agents, projects, runs, commands, allFlows, allPlans, allRunners, systemInfo] = await Promise.all([
    api.get(`/api/agents${scope}`), api.get('/api/projects'),
    api.get(`/api/flow-runs?flow_id=${flowId}`), api.get(`/api/commands${scope}`),
    api.get('/api/flows'), api.get('/api/flow-chains'), api.get('/api/runners'),
    // LAN mode gates the Share entry in the top-bar menu (see flowsView).
    api.get('/api/system').catch(() => null),
  ]);
  const lanOn = Boolean(systemInfo?.lan);
  const groupLibrary = flowProject
    ? await api.get(`/api/node-groups?project_id=${encodeURIComponent(flowProject)}`)
    : (await api.get('/api/node-groups')).filter((g) => !g.project_id);
  if (ctx.stale) return;
  const activeAgents = agents.filter((a) => (!a.is_archived || used.has(a.id)) && usable(a));
  const usableCommands = (commands || []).filter(usable);
  const commandsById = Object.fromEntries(usableCommands.map((c) => [c.id, c]));
  let graph = JSON.parse(JSON.stringify(flow.graph || { nodes: [], edges: [] }));
  graph.nodes = graph.nodes || [];
  graph.edges = graph.edges || [];
  graph.groups = graph.groups || [];
  let groupTemplates = inSight(groupLibrary);
  // The definition is the source of truth — refresh the display snapshot of every
  // node that points at a predefined command (the text may have changed since).
  graph.nodes.forEach((n) => {
    if (n.kind === 'script' && n.command_id && commandsById[n.command_id]) {
      n.command = commandsById[n.command_id].command;
    }
  });

  ctx.setChrome(flow.name, `
    <button class="btn ghost ico-only" id="btn-flow-settings" aria-expanded="false" title="Settings of the flow: name, project, description, tags and files" aria-label="Settings of the flow">${icon('settings', 15)}</button>
    ${readonly ? '' : '<button class="btn" id="btn-save" title="Ctrl+S">Save</button>'}
    <button class="btn primary" id="btn-run">${icon('play', 12)} Run</button>
    ${thingMenu('flow', flow, [
    { label: 'Start automatically…', attrs: 'id="btn-triggers"', icon: 'clock' },
    { label: 'Check for problems', attrs: 'id="btn-validate"', icon: 'check' },
    { label: 'Versions', attrs: 'id="btn-versions"', icon: 'history' },
    lanOn && { label: 'Share…', attrs: 'id="btn-share-link"', icon: 'link' },
    { label: 'Save as a file', attrs: 'id="btn-share"', icon: 'download' },
    '-',
    { label: 'Autolayout', attrs: 'data-layout="autolayout"', icon: 'flow', sub: 'Arrange the steps' },
    { label: 'Tidy up the steps', attrs: 'data-layout="tidy"', icon: 'tidy', sub: 'Arrange the steps' },
    { label: 'Arrange left to right', attrs: 'data-layout="flow-right"', icon: 'arrowRight', sub: 'Arrange the steps' },
    { label: 'Arrange top to bottom', attrs: 'data-layout="flow-down"', icon: 'arrowDown', sub: 'Arrange the steps' },
    { label: 'Arrange in columns', attrs: 'data-layout="wrapped"', icon: 'columns', sub: 'Arrange the steps' },
    '-',
    { label: 'Insert an example', attrs: 'id="btn-example"', icon: 'flow' },
  ], { pin: false })}`,
    infoButton(`Drag steps from the left and join them by pulling an arrow from one step to another; click a step or an
      arrow to change it. Drop something <b>on an arrow</b> to put it in between. Right-click anything for more, Ctrl+Z undoes.`),
    `${pinToggle('flow', flow)}${readonly ? `<button type="button" class="state-btn" id="btn-unlock" title="It cannot be changed — click to make it editable"><span class="badge">${icon('lock', 11)} Read-only</span></button>` : ''}
    ${flow.source_chat ? `<a class="badge source-chat" href="#/sessions/${esc(flow.source_chat.id)}" title="This flow was made in the chat “${esc(flow.source_chat.title || 'Chat')}” — click to open it">${icon('chat', 11)} From a chat</a>` : ''}
    <button type="button" class="state-btn" id="flow-state" title="Is this flow ready to run?"></button>`);

  const usedIn = [
    ...(allPlans || []).filter((c) => (c.steps || []).some((s) => s.flow_id === flowId))
      .map((c) => `<a href="#/planned/chains/${esc(c.id)}">plan “${esc(c.name)}” →</a>`),
    ...(allFlows || []).filter((f) => f.id !== flowId && (f.graph?.nodes || [])
      .some((n) => ['subflow', 'foreach'].includes(n.kind) && n.flow_id === flowId))
      .map((f) => `<a href="#/flows/${esc(f.id)}">a step of “${esc(f.name)}” →</a>`),
  ];

  ctx.view.innerHTML = `
    <div id="problems"></div>
    <div class="fc-workspace">
    <aside class="fc-details" id="fc-details" aria-label="Settings of the flow" hidden>
      <header><b>Settings of the flow</b><span class="fc-dirty" id="fc-dirty"></span>
        <button type="button" class="btn small ghost ico-only" id="fc-details-close" title="Close (Esc)" aria-label="Close">${icon('x', 15)}</button></header>
    <div class="fc-meta">
      <label class="field"><span class="lbl">Name</span>
        <span class="row gap-6"><input type="text" id="f-name" value="${esc(flow.name)}" class="flex1">${copilotFeature('names') ? `<button type="button" class="btn small ghost ico-only" id="f-name-ai" title="Helper: name this flow from its steps">${icon('sparkles', 12)}</button>` : ''}</span></label>
      <label class="field"><span class="lbl">Project</span>
        <select id="f-project">
          <option value="" ${flow.project_id ? '' : 'selected'}>Every project</option>
          ${projects.map((p) => `<option value="${p.id}" ${flow.project_id === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select></label>
      <label class="field"><span class="lbl">Branch</span>
        <input type="text" id="f-target-branch" value="${esc(flow.target_branch || '')}" placeholder="the current one" class="flex1">
        <span class="hint">Runs on a separate copy start from it and merge into it.</span></label>
      <label class="field"><span class="lbl">Cost limit of one run (USD)</span>
        <input type="number" id="f-max-cost" min="0" step="any" value="${flow.max_cost_usd ?? ''}" placeholder="as in Settings" class="flex1">
        <span class="hint">At the limit the run waits and asks you. 0 = no limit.</span></label>
      <label class="field fc-desc"><span class="lbl">Description</span>
        <span class="row gap-6 items-start"><textarea id="f-desc" rows="4" placeholder="What this flow does" class="flex1">${esc(flow.description || '')}</textarea>${copilotFeature('description') ? `<button type="button" class="btn small ghost ico-only" id="f-desc-ai" title="Helper: write a description from the flow name and steps">${icon('sparkles', 12)}</button>` : ''}</span></label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="f-tags"></div></div>
      <div class="field fc-files"><span class="lbl">Files</span>
        ${attachedFilesHtml('flow-files')}
        <span class="hint" id="f-files-hint"></span></div>
      <label class="field"><span class="lbl">Settings of a step</span>
        <span><input type="checkbox" id="f-hide-properties"> Do not open them when a step is clicked</span></label>
    </div>
    </aside>
    <div class="fc-shell" id="fc-host"></div>
    </div>
    ${usedIn.length ? `<div class="row wrap tiny mt-12 gap-16">
      <span class="faint">Used in:</span> ${usedIn.join('')}</div>` : ''}
    <div class="card mt-16">
      <div class="row mb-8"><b>Runs of this flow</b>
        <button class="btn small ghost right" id="refresh-runs">Refresh</button></div>
      <div id="runs"></div>
    </div>
  `;

  // The settings slide over the canvas and leave when you go back to drawing.
  const details = ctx.view.querySelector('#fc-details');
  const settingsBtn = document.getElementById('btn-flow-settings');
  const showDetails = (open) => {
    details.hidden = !open;
    settingsBtn.classList.toggle('on', open);
    settingsBtn.setAttribute('aria-expanded', String(open));
    if (open) details.querySelector('#f-name').focus({ preventScroll: true });
  };
  settingsBtn.onclick = () => showDetails(details.hidden);
  details.querySelector('#fc-details-close').onclick = () => showDetails(false);
  details.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !details.querySelector('.tag-picker-list')?.hidden) return;
    showDetails(false);
    settingsBtn.focus();
  });
  ctx.view.querySelector('#fc-host').addEventListener('pointerdown', () => { if (!details.hidden) showDetails(false); }, true);
  details.querySelector('#f-name').addEventListener('input', (event) => {
    if (!ctx.stale) document.getElementById('view-title').textContent = event.target.value.trim() || 'Flow';
  });

  let dirty = false;
  let stored = null;       // the flow as the server holds it: the JSON of what a save sends
  const badge = ctx.view.querySelector('#fc-dirty');
  // One word on how the flow stands: what is wrong with it, or what is left to do.
  let problems = null;
  const showDirty = () => {
    badge.textContent = '';
    const el = document.getElementById('flow-state');
    if (!el || ctx.stale) return;
    const wrong = problems?.length || 0;
    el.innerHTML = wrong ? `<span class="badge warn dot">${wrong} ${wrong === 1 ? 'problem' : 'problems'}</span>`
      : dirty ? '<span class="badge dot">Not saved yet</span>'
        : problems ? '<span class="badge ok dot">Ready to run</span>' : '';
  };
  const showProblems = (open) => {
    const box = ctx.view.querySelector('#problems');
    box.innerHTML = open && problems?.length ? `<div class="notice warn mb-12"><b>Before it can run:</b>
      <ul class="mt-6 mb-0">${problems.map((p) => `<li>${esc(p)}</li>`).join('')}</ul></div>` : '';
  };
  /** Ask the server about the saved flow. Quiet by default: it only updates the word above. */
  async function check() {
    try {
      problems = (await api.post(`/api/flows/${flowId}/validate`)).problems || [];
    } catch { return false; }                    // no answer is not a problem of the flow
    if (ctx.stale) return false;
    if (ctx.view.querySelector('#problems').innerHTML) showProblems(true);
    showDirty();
    return !problems.length;
  }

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
      : 'Every run gets them: agents with Attachments and script steps. Other machines do not.';
  };

  const asStored = () => JSON.stringify({ ...payload(), files: flowFiles });
  const markDirty = () => {
    if (readonly) return;   // a read-only editor never becomes dirty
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
    readonly,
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
    flows: inSight(allFlows, ...(graph.nodes || []).map((n) => n.flow_id)).filter((f) => f.id !== flowId),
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
  if (readonly) {
    // Settings are a preview too: the definition fields go disabled (the
    // hide-properties preference and the panel's close button stay usable).
    details.querySelectorAll('input, select, textarea, button').forEach((el) => {
      if (!el.matches('#f-hide-properties, #fc-details-close')) el.disabled = true;
    });
  }
  const autosave = () => {
    if (readonly || dirty || flowBoxes.busy()) return readonly ? null : save({ silent: true });
    return null;
  };

  function payload() {
    const data = canvas.getGraph();
    const limit = ctx.view.querySelector('#f-max-cost')?.value.trim() ?? '';
    const out = {
      name: ctx.view.querySelector('#f-name').value.trim() || 'Flow',
      target_branch: ctx.view.querySelector('#f-target-branch')?.value.trim() || '',
      max_cost_usd: limit === '' ? null : Number(limit),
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
    if (readonly) { if (!silent) toast('This flow is read-only — unlock it to edit', 'err'); return null; }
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
    if (!ctx.stale) check();
    return body;
  }

  function renderRuns() {
    const box = ctx.view.querySelector('#runs');
    box.innerHTML = runs.length ? runs.slice(0, 12).map((r) => `
      <div class="row py-6 border-b-soft pointer" data-goto="${r.id}">
        ${statusBadge(r.status)}
        <span class="tiny faint">${fmtTime(r.started_at || r.created_at)}</span>
        <span class="tiny mono faint right">${esc((r.inputs?.task || '').slice(0, 34))}</span>
      </div>`).join('') : '<div class="tiny faint">Not run yet</div>';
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

  document.querySelectorAll('#topbar-actions [data-layout]').forEach((btn) => {
    if (readonly) btn.disabled = true;
    btn.onclick = () => { if (!readonly) canvas.layout(btn.dataset.layout); };   // the canvas asks first
  });
  document.getElementById('flow-state').onclick = () => {
    showProblems(!ctx.view.querySelector('#problems').innerHTML);
  };
  const saveBtn = document.getElementById('btn-save');          // a read-only flow has none
  if (saveBtn) saveBtn.onclick = () => save();
  const unlockBtn = document.getElementById('btn-unlock');
  if (unlockBtn) unlockBtn.onclick = async () => {
    if (!await confirmAction('This flow is read-only, so nobody changes it by accident. Make it editable?', 'Unlock', 'primary')) return;
    if ((await setMarks('flow', [flowId], { readonly: false })).length) location.reload();
  };

  document.getElementById('btn-share').onclick = async () => {
    try {
      await autosave();              // the file holds what is on the screen
      await saveFlowFile(flowId);
    } catch (err) { toast(err.message || 'Could not save the flow', 'err'); }
  };
  const shareBtn = document.getElementById('btn-share-link');
  if (shareBtn) shareBtn.onclick = () => openShareDialog(flowId, flow.name);
  document.getElementById('btn-example').onclick = async () => {
    if (readonly) { toast('This flow is read-only — unlock it to edit', 'err'); return; }
    if (activeAgents.length < 2) {
      toast('The example needs two agents', 'err');
      return;
    }
    if (canvas.getGraph().nodes.length && !await confirmAction(
      'Replace the steps of this flow with the example?', 'Replace')) return;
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

  document.getElementById('btn-triggers').onclick = () => triggersModal(flowId, ctx, { readonly });

  document.getElementById('btn-versions').onclick = () => openVersions({
    kind: 'flow', id: flowId, name: flow.name,
    onChanged: () => editor(flowId, ctx),
  });

  document.getElementById('btn-validate').onclick = async () => {
    await save({ silent: true });
    const fine = await check();
    showProblems(true);
    if (fine) toast('No problems — the flow is ready to run', 'ok');
  };
  if (canvas.getGraph().nodes.length) check();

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
    if (readonly) { event.preventDefault(); return; }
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
    if (!readonly && (dirty || flowBoxes.busy())) {
      save({ silent: true }).catch((err) => toast(err.message || 'Could not save the flow', 'err'));
    }
  }, { once: true });
}
