import { api } from '../api.js';
import { esc, icon, statusBadge, toast, fmtTime, jsonBlock, emptyState } from '../ui.js';
import { mountFlowDiagram } from './flow-diagram.js';

// Planned runs — every trigger across all flows in one place: the list says *what*
// is scheduled and *when*; picking one opens the diagram of the scheduling network
// (the same read-only diagram as a run, but the nodes are flows and the arrows are
// `flow_run` triggers: "this flow starts when that one finishes").

const KIND_LABEL = { cron: 'cron', webhook: 'webhook', flow_run: 'after flow' };

/** When will it run next — the same wording as the trigger list in the flow editor. */
function describeNext(item) {
  if (item.kind === 'flow_run') {
    return `after “${item.source_flow_name || 'a deleted flow'}” ${item.source_outcome || 'any'}`;
  }
  if (item.kind === 'webhook') return 'on demand';
  const next = (item.next_times || [])[0];
  return next ? fmtTime(next) : (item.schedule ? `every ${item.schedule}` : '—');
}

export async function plannedView(args, ctx) {
  const triggerId = args[0];
  if (triggerId) return detail(triggerId, ctx);

  ctx.setChrome('Planned', '<button class="btn" id="refresh">Refresh</button>');
  const data = await api.get('/api/planned-runs');
  if (ctx.stale) return;
  const items = data.items || [];

  ctx.view.innerHTML = items.length ? `
    <table class="table">
      <thead><tr><th>Flow</th><th>Trigger</th><th>Next</th><th>Enabled</th><th>Last run</th><th>Last fired</th></tr></thead>
      <tbody>${items.map((item) => `
        <tr data-trigger="${item.id}" style="cursor:pointer">
          <td><b>${esc(item.flow_name || 'flow')}</b></td>
          <td><span class="badge">${KIND_LABEL[item.kind] || esc(item.kind)}</span>
              <span class="tiny faint" style="margin-left:6px">${esc(item.name || '')}</span></td>
          <td class="tiny">${esc(describeNext(item))}</td>
          <td>${item.enabled ? '<span class="chip ok">on</span>' : '<span class="chip">off</span>'}</td>
          <td>${item.last_run ? statusBadge(item.last_run.status) : '<span class="tiny faint">—</span>'}</td>
          <td class="tiny">${item.last_fired_at ? fmtTime(item.last_fired_at) : '<span class="faint">never</span>'}</td>
        </tr>`).join('')}</tbody>
    </table>` : emptyState('No planned runs yet',
      'Add a trigger to a flow — a cron schedule, a webhook, or “after another flow” — and it shows up here.');

  ctx.view.querySelectorAll('[data-trigger]').forEach((row) => {
    row.onclick = () => ctx.navigate(`#/planned/${row.dataset.trigger}`);
  });
  const refreshBtn = document.getElementById('refresh');
  if (refreshBtn) refreshBtn.onclick = () => plannedView([], ctx);
}

// --- detail: the trigger's card plus the scheduled network around it --------------
async function detail(triggerId, ctx) {
  const data = await api.get('/api/planned-runs');
  if (ctx.stale) return;
  const item = (data.items || []).find((t) => t.id === triggerId);
  if (!item) {
    toast('This trigger no longer exists', 'err');
    ctx.navigate('#/planned');
    return;
  }

  ctx.setChrome(`Planned · ${item.flow_name || 'flow'}`,
    '<button class="btn" id="back">← list</button>');

  const nextTimes = (item.next_times || []).slice(0, 3);
  ctx.view.innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center">
        <span class="badge">${KIND_LABEL[item.kind] || esc(item.kind)}</span>
        <b>${esc(item.name || item.flow_name || 'trigger')}</b>
        ${item.enabled ? '<span class="chip ok">on</span>' : '<span class="chip">off</span>'}
        ${item.isolate ? '<span class="chip">worktree</span>' : ''}
        <span class="muted tiny right">last fired: ${item.last_fired_at ? fmtTime(item.last_fired_at) : 'never'}</span>
      </div>
      <div class="tiny" style="margin-top:8px">
        ${item.kind === 'cron' ? `schedule <code>${esc(item.schedule)}</code>` : ''}
        ${item.kind === 'flow_run' ? `starts when a run of <b>${esc(item.source_flow_name || 'a deleted flow')}</b> finishes (${esc(item.source_outcome || 'any')})` : ''}
        ${item.kind === 'webhook' ? `called over HTTP at <code>…/hooks/${esc(item.id.slice(0, 8))}…</code>` : ''}
      </div>
      ${nextTimes.length ? `
      <div class="tiny" style="margin-top:6px">
        <span class="faint">next:</span> ${nextTimes.map((time) => `<span class="chip">${esc(fmtTime(time))}</span>`).join(' ')}
      </div>` : ''}
      ${item.last_run ? `
      <div class="tiny" style="margin-top:6px">
        <span class="faint">latest run:</span> ${statusBadge(item.last_run.status)}
        ${item.last_run.started_at ? `<span class="faint">${fmtTime(item.last_run.started_at)}</span>` : ''}
        <a href="#/runs/${esc(item.last_run.id)}" style="margin-left:6px">open run →</a>
      </div>` : ''}
      ${item.inputs && Object.keys(item.inputs).length ? `
      <details style="margin-top:8px"><summary class="tiny faint">inputs</summary>${jsonBlock(item.inputs)}</details>` : ''}
    </div>
    <div class="card">
      <div class="tiny faint" style="padding:10px 12px 0">
        The scheduled network — ${icon('flow', 12)} a flow, an arrow a trigger that starts one when the other finishes.
        Nodes are coloured by their latest run.
      </div>
      <div id="fd-host"></div>
    </div>`;

  document.getElementById('back').onclick = () => ctx.navigate('#/planned');
  const diagram = mountFlowDiagram(document.getElementById('fd-host'), {
    graph: data.graph, nodeRuns: data.node_runs || [], onPick: () => {},
  });
  diagram?.pick(item.flow_id);
}
