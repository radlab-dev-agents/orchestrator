import { api } from '../api.js';
import { esc, icon, statusBadge, toast, fmtTime, jsonBlock, emptyState,
         confirmAction, promptText } from '../ui.js';
import { mountFlowDiagram } from './flow-diagram.js';
import { createFlowCanvas } from './flow-canvas.js';

// Planned runs — every trigger across all flows in one place, and the *chains* drawn
// over them. Three views, one route:
//
//   * the list (`#/planned`) — every trigger with its flow, kind, next firing and
//     latest run, plus every chain: a named line of flows, each step with the trigger
//     that starts it. "Draw chains" opens the canvas of the flow editor, in planned
//     mode.
//   * the canvas (`#/planned/chains[/<chainId>]`) — the same canvas, drawing *flows*
//     instead of steps: drag flow after flow, drop one on another to connect, click
//     the arrow to say what starts it, name the line, save — the chain stores which
//     flow and which trigger each step points at, and every arrow is that trigger.
//   * the network (`#/planned/{triggerId}`) — the read-only diagram of the whole
//     schedule: the flows as nodes, the arrows as the triggers that start them, the
//     chains as frames around their lines.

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

/** The steps of a chain as one line: `A → B → C`, each step with what starts it. */
function chainLine(chain) {
  return (chain.steps || []).map((step, index) => {
    const name = step.flow_name || (step.missing ? '⚠ deleted flow' : '—');
    const said = step.trigger
      ? (step.trigger.kind === 'cron' ? `cron ${step.trigger.schedule || ''}`.trim()
        : step.trigger.kind === 'webhook' ? 'webhook'
          : step.trigger.kind === 'flow_run' ? `after ${step.trigger.source_outcome || 'any'}`
            : 'on demand')
      : 'on demand';
    return `${index ? `<span class="chain-arrow" title="${esc(said)}">→</span>` : ''}`
      + `<span class="chain-step" title="${esc(said)}">${esc(name)}</span>`;
  }).join('');
}

export async function plannedView(args, ctx) {
  // `#/planned` is the list, `#/planned/chains[/<id>]` the canvas, anything else the
  // network of one trigger. The canvas is a route of its own so that "← list" is a
  // real navigation — the hash was already `#/planned` while it was open, so setting
  // it again fired no `hashchange` and went nowhere.
  const [head, tail] = args;
  if (head === 'chains') return editor(ctx, tail || null);
  if (head) return detail(head, ctx);

  ctx.setChrome('Planned', `
    <button class="btn" id="btn-draw">Draw chains</button>
    <button class="btn" id="refresh">Refresh</button>`);
  const data = await api.get('/api/planned-runs');
  if (ctx.stale) return;
  const items = data.items || [];
  const chains = data.chains || [];

  ctx.view.innerHTML = `
    ${chains.length ? `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="margin-bottom:6px"><b>Chains</b>
        <span class="badge right">${chains.length}</span></div>
      <p class="tiny faint" style="margin:0 0 8px">
        Lines of flows you drew — every arrow is the trigger that starts the flow it
        leads into. Click a chain to draw it, rename it or switch it off.
      </p>
      ${chains.map((chain) => `
      <div class="row chain-row" style="gap:8px;padding:8px 0;border-bottom:1px solid var(--border-soft)">
        <span class="chain-ico">${icon('flow', 14)}</span>
        <b class="chain-title" data-draw="${esc(chain.id)}" style="cursor:pointer">${esc(chain.name)}</b>
        <span class="chain-line tiny">${chainLine(chain)}</span>
        ${chain.enabled ? '<span class="chip ok">on</span>' : '<span class="chip">off</span>'}
        <span class="right" style="display:flex;gap:6px">
          <button class="btn small" data-draw="${esc(chain.id)}">Draw</button>
          <button class="btn small ghost" data-rename="${esc(chain.id)}">Rename</button>
          <button class="btn small ghost" data-toggle="${esc(chain.id)}" data-on="${chain.enabled}">
            ${chain.enabled ? 'Switch off' : 'Switch on'}</button>
          <button class="btn small danger" data-del="${esc(chain.id)}">Delete</button>
        </span>
      </div>`).join('')}
    </div>` : ''}
    <div class="card">
      <div class="row" style="margin-bottom:6px"><b>Triggers</b>
        <span class="badge right">${items.length}</span></div>
      ${items.length ? `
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
        'Add a trigger to a flow — a cron schedule, a webhook, or “after another flow” — '
        + 'or draw a chain: flow after flow, each arrow saying what starts it.')}
    </div>`;

  const reload = () => plannedView([], ctx);
  document.getElementById('refresh').onclick = reload;
  document.getElementById('btn-draw').onclick = () => ctx.navigate('#/planned/chains');
  ctx.view.querySelectorAll('[data-draw]').forEach((el) => {
    el.onclick = () => ctx.navigate(`#/planned/chains/${el.dataset.draw}`);
  });
  ctx.view.querySelectorAll('[data-rename]').forEach((el) => {
    el.onclick = async () => {
      const chain = chains.find((c) => c.id === el.dataset.rename);
      const name = await promptText({ title: 'Rename the chain', label: 'Chain name',
                                      value: chain?.name || '', okLabel: 'Rename' });
      if (!name || !chain) return;
      await api.patch(`/api/flow-chains/${chain.id}`, { name });
      toast('Chain renamed', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-toggle]').forEach((el) => {
    el.onclick = async () => {
      const on = el.dataset.on === 'true';
      await api.patch(`/api/flow-chains/${el.dataset.toggle}`, { enabled: !on });
      toast(on ? 'Chain switched off — its triggers stay' : 'Chain switched on', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-del]').forEach((el) => {
    el.onclick = async () => {
      const chain = chains.find((c) => c.id === el.dataset.del);
      if (!await confirmAction(`Delete the chain “${chain?.name || ''}”? The triggers that `
        + 'started its flows stay — they are the schedule now. The drawing only goes away.',
      'Delete the chain')) return;
      await api.del(`/api/flow-chains/${el.dataset.del}`);
      toast('Chain deleted — its triggers stay', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-trigger]').forEach((row) => {
    row.onclick = () => ctx.navigate(`#/planned/${row.dataset.trigger}`);
  });
}

// --- the chain editor: the flow canvas in planned mode ----------------------------
async function editor(ctx, chainId = null) {
  const [flows, stored] = await Promise.all([
    api.get('/api/flows'), api.get('/api/flow-chains'),
  ]);
  if (ctx.stale) return;
  if (!flows.length) {
    toast('There are no flows to draw yet — add them in the Flows tab', 'err');
    ctx.navigate('#/planned');
    return;
  }
  ctx.setChrome('Planned — chains', `
    <button class="btn" id="btn-back">← list</button>
    <button class="btn primary" id="btn-save-chains">Save</button>`);
  ctx.view.innerHTML = `
    <div class="notice" style="margin-bottom:12px">
      Drag a flow onto the canvas. Drop it <b>on another flow</b> to connect them — the
      arrow says what starts the second one (after the first finishes, on a cron, on a
      webhook). Drop it on an empty spot to start a new line. Click the strip of a line
      to rename it; the canvas saves the whole drawing.
    </div>
    <div class="fc-shell planned" id="fc-host"></div>`;

  const canvas = createFlowCanvas({
    host: ctx.view.querySelector('#fc-host'),
    graph: { nodes: [], edges: [], groups: [] },
    flows,
    chains: stored,          // the lines already drawn — the canvas redraws them
    onChange: () => {
      const badge = ctx.view.querySelector('#fc-bar-dirty');
      if (badge) badge.textContent = '● unsaved changes';
    },
    // The name of a line lives on the canvas (its strip, its inspector) — the bar only
    // shows and sets it, so a rename is local until the save.
    onRenameChain: () => {},
    onNewChain: () => {},
    // The canvas already took the frame off; only the stored drawing goes with it —
    // the triggers that started its flows are the schedule now, and the list reads
    // them again when it is drawn next.
    onDeleteChain: async (id) => {
      if (String(id).startsWith('new:')) return;      // never stored — nothing to delete
      await api.del(`/api/flow-chains/${id}`);
      toast('Chain deleted — its triggers stay', 'ok');
    },
    onSaveChain: async (list) => {
      const saved = [];
      for (const chain of list) {
        const fresh = String(chain.id).startsWith('new:');
        const body = {
          name: chain.name || 'Chain',
          enabled: chain.enabled !== false,
          steps: (chain.steps || []).map((step) => ({
            flow_id: step.flow_id,
            trigger_id: step.trigger_id || null,
            // What the arrow says — on a line that is already stored too: the trigger
            // of the step is edited the way the arrow was set (a cron where there was
            // "after the previous flow", another outcome, another flow before it).
            kind: step.trigger?.kind || 'flow_run',
            schedule: step.trigger?.schedule || '',
            source_outcome: step.trigger?.source_outcome || 'any',
            from_port: step.from_port || null,
            to_port: step.to_port || null,
          })),
        };
        try {
          const savedChain = fresh
            ? await api.post('/api/flow-chains', body)
            : await api.patch(`/api/flow-chains/${chain.id}`, body);
          saved.push(savedChain);
        } catch (err) {
          toast(err.message || 'Could not save the chain', 'err');
          return null;
        }
      }
      // The canvas redraws itself from what came back — the ids are real now, every
      // arrow points at a real trigger, and the bar stops asking to be saved. Where
      // the flows were drawn is kept: a save is a stop on the way, not the end.
      canvas.setChains(saved.length ? saved : stored);
      canvas.clearBarDirty();
      toast(`Saved ${saved.length} ${saved.length === 1 ? 'chain' : 'chains'}`, 'ok');
      return saved;
    },
  });

  // --- leaving ----------------------------------------------------------------------
  // A drawing that is not saved would be thrown away, so every way out asks first.
  const LEAVING = 'Leave the canvas with unsaved changes? The drawing you arranged is '
    + 'not stored yet.';
  const nav = document.getElementById('nav');
  const quiet = () => {
    canvas.destroy();                       // its keys stop listening with the view
    nav.removeEventListener('click', guardNav, true);
  };
  function guardNav(event) {
    const link = event.target.closest?.('a[href^="#"]');
    if (!link || link.getAttribute('href') === location.hash) return;
    if (!canvas.barDirty()) return;
    event.preventDefault();
    leave(link.getAttribute('href'));
  }
  const leave = async (hash) => {
    if (canvas.barDirty() && !await confirmAction(LEAVING, 'Leave')) return;
    quiet();
    ctx.navigate(hash);
  };
  nav.addEventListener('click', guardNav, true);
  // The browser's own back button is not a click on a link: the router replaces the
  // view before anything could ask, so all that is left is to let the canvas go.
  window.addEventListener('hashchange', quiet, { once: true });

  // "← list": the canvas is a route of its own, so this is a real navigation back.
  document.getElementById('btn-back').onclick = () => leave('#/planned');
  document.getElementById('btn-save-chains').onclick = () => canvas.saveChains();

  // The list asked for one line: select it and bring its frame into view.
  if (chainId) canvas.selectChain(chainId);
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
        Nodes are coloured by their latest run${(data.chains || []).length
          ? `, the frames the chains were drawn with (${data.chains.length} ${data.chains.length === 1 ? 'line' : 'lines'})` : ''}.
      </div>
      <div id="fd-host"></div>
    </div>`;

  document.getElementById('back').onclick = () => ctx.navigate('#/planned');
  const diagram = mountFlowDiagram(document.getElementById('fd-host'), {
    graph: data.graph, nodeRuns: data.node_runs || [], onPick: () => {},
  });
  diagram?.pick(item.flow_id);
}
