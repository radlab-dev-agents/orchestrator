import { api, openSocket } from '../api.js';
import { esc, icon, statusBadge, toast, fmtTime, fmtDuration, jsonBlock, emptyState,
         confirmAction, promptText, modal } from '../ui.js';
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
//   * a plan run (`#/planned/runs/<planRunId>`) — one *execution* of a chain: the
//     flows of the line, top to bottom, each with its status and its flow run. This is
//     what "Run" on a chain produces; it updates live over `/ws/plan-runs/<id>`.
//
// The view says **plan** everywhere the user reads: a chain (the word the API, the
// tables and the canvas code keep) is a plan — a line of flows — and a plan run is one
// execution of it. Same row, two names: the API's `flow-chains` is the plan.

const KIND_LABEL = { cron: 'cron', webhook: 'webhook', flow_run: 'after flow' };

// The list re-reads itself while a plan is in flight — a plan runs on the server, so a
// page left open would otherwise show "running" long after it finished. One timer for
// the view: a re-render replaces the previous one, and a stale view stops its own.
let listTimer = null;

function stopListTimer() {
  if (listTimer) {
    clearInterval(listTimer);
    listTimer = null;
  }
}

/** When will it run next — the same wording as the trigger list in the flow editor. */
function describeNext(item) {
  if (item.kind === 'flow_run') {
    if (!item.source_flow_id) return 'by hand';      // a head that waits for nothing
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
          : step.trigger.kind === 'flow_run'
            ? (step.trigger.source_flow_id ? `after ${step.trigger.source_outcome || 'any'}` : 'by hand')
            : 'on demand')
      : 'on demand';
    return `${index ? `<span class="chain-arrow" title="${esc(said)}">→</span>` : ''}`
      + `<span class="chain-step" title="${esc(said)}">${esc(name)}</span>`;
  }).join('');
}


/** How far the line got: the plan in flight, otherwise the last one that ran. */
function planProgress(chain) {
  const plan = chain.active_plan_run || chain.last_plan_run;
  if (!plan) return '<span class="chip" title="this line has never been run">never run</span>';
  const step = plan.total ? `${Math.min(plan.position + 1, plan.total)}/${plan.total}` : '';
  const title = [plan.current ? `on “${plan.current}”` : '', plan.error || '']
    .filter(Boolean).join(' — ');
  return `<span class="tiny" data-plan="${esc(plan.id)}" style="cursor:pointer"
                 title="${esc(title)}">${statusBadge(plan.status)}
    <span class="faint">${esc(step)}${plan.current ? ` · ${esc(plan.current)}` : ''}</span></span>`;
}

/** Every run of every chain — what "Run" produced, and where it is now. */
function plansCard(plans) {
  if (!plans.length) return '';
  return `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="margin-bottom:6px"><b>Plan runs</b>
        <span class="badge right">${plans.length}</span></div>
      <p class="tiny faint" style="margin:0 0 8px">
        Plans that were executed — the flows of the line, top to bottom, each with its own
        run. Click one to watch it; a run in flight keeps going on its own.
      </p>
      <table class="table">
        <thead><tr><th>Plan</th><th>Status</th><th>Progress</th><th>Started</th>
          <th>Duration</th></tr></thead>
        <tbody>${plans.map((plan) => `
          <tr data-plan="${esc(plan.id)}" style="cursor:pointer">
            <td><b>${esc(plan.chain_name || 'a deleted plan')}</b>
              ${plan.isolated ? '<span class="chip" style="margin-left:6px">worktree</span>' : ''}</td>
            <td>${statusBadge(plan.status)}</td>
            <td class="tiny">${plan.total
              ? `${Math.min(plan.position + 1, plan.total)} / ${plan.total}` : '—'}
              ${plan.current ? `<span class="faint"> · ${esc(plan.current)}</span>` : ''}</td>
            <td class="tiny">${plan.started_at ? fmtTime(plan.started_at)
              : '<span class="faint">—</span>'}</td>
            <td class="tiny">${plan.finished_at
              ? fmtDuration(plan.started_at, plan.finished_at) : '—'}</td>
          </tr>`).join('')}</tbody>
      </table>
    </div>`;
}

/** The dialog behind "Run": the plan's inputs, and whether it gets its own worktree. */
function runChainDialog(chain) {
  return new Promise((resolve) => {
    let decided = false;
    const settle = (value) => {
      if (decided) return;
      decided = true;
      resolve(value);
    };
    modal({
      title: `Run “${chain.name}”`,
      wide: true,
      body: `
        <p class="tiny faint" style="margin-top:0">
          The ${(chain.steps || []).length} flows of this line run one after another. Every
          arrow decides whether the next one starts, and the result of the flow that
          finished is handed to the next one as <code>inputs.upstream</code>.
        </p>
        <label class="field"><span class="lbl">Inputs (JSON, optional)</span>
          <textarea id="plan-run-inputs" class="mono" rows="4"
            style="width:100%;min-height:80px"
            placeholder='{"task": "what this plan is about"}'></textarea>
          <span class="hint">Given to every flow of the plan. Empty = none.</span></label>
        <label class="row" style="gap:8px;align-items:center;margin-top:8px">
          <input type="checkbox" id="plan-run-isolate">
          <span class="tiny">Isolate the whole plan in one git worktree
            <span class="faint">— every flow works in the same tree, so the second one
            sees what the first one changed; the plan is one branch to merge.</span></span>
        </label>`,
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => settle(null) },
        {
          label: 'Run the plan',
          kind: 'primary',
          onClick: (root) => {
            const raw = (root.querySelector('#plan-run-inputs')?.value || '').trim();
            let inputs = {};
            if (raw) {
              try {
                inputs = JSON.parse(raw);
              } catch {
                toast('The inputs have to be JSON', 'err');
                return false;
              }
              if (!inputs || typeof inputs !== 'object' || Array.isArray(inputs)) {
                toast('The inputs have to be a JSON object', 'err');
                return false;
              }
            }
            settle({ inputs, isolate: Boolean(root.querySelector('#plan-run-isolate')?.checked) });
          },
        },
      ],
      onClose: () => settle(null),
    });
  });
}

/** What the arrow into a step says, in the words of the arrow. */
function arrowLabel(step, index) {
  if (!index) return 'when you run the plan';
  return `previous ${step.condition || 'any'}`;
}

/** One step of a plan: the flow, what let it start, what it did. */
function stepRow(step, index) {
  const name = step.flow_name || (step.missing ? '⚠ deleted flow' : '—');
  return `<tr>
    <td class="tiny faint">${index + 1}</td>
    <td><b>${esc(name)}</b>
      ${step.status === 'running' ? '<span class="live-dot ok" style="margin-left:6px"></span>' : ''}</td>
    <td class="tiny">${esc(arrowLabel(step, index))}</td>
    <td>${statusBadge(step.status)}
      ${step.error ? `<div class="tiny faint" style="margin-top:2px">${esc(step.error)}</div>` : ''}</td>
    <td class="tiny">${step.flow_run_id
      ? `<span data-open="${esc(step.flow_run_id)}" style="cursor:pointer">open run →</span>`
      : '<span class="faint">—</span>'}</td>
    <td class="tiny faint">${step.started_at ? fmtTime(step.started_at) : '—'}
      ${step.finished_at ? `<br>${fmtDuration(step.started_at, step.finished_at)}` : ''}</td>
  </tr>`;
}

// --- one plan run: the line as it happens -----------------------------------------
async function planRunView(planRunId, ctx) {
  if (!planRunId) {
    ctx.navigate('#/planned');
    return;
  }
  ctx.setChrome('Planned — plan run', `
    <button class="btn" id="btn-back">← list</button>
    <button class="btn" id="btn-refresh">Refresh</button>`);

  const state = { plan: null, busy: false, again: false };
  let timer = null;

  const load = async () => {
    if (state.busy) {                       // a burst of socket messages = one reload
      state.again = true;
      return;
    }
    state.busy = true;
    try {
      state.plan = await api.get(`/api/plan-runs/${planRunId}`);
    } catch (err) {
      if (!ctx.stale) {
        toast(err.message || 'This plan run is gone', 'err');
        ctx.navigate('#/planned');
      }
      return;
    } finally {
      state.busy = false;
    }
    if (ctx.stale) return;
    draw();
    if (state.again) { state.again = false; await load(); }
  };

  const draw = () => {
    const plan = state.plan;
    const active = plan.status === 'pending' || plan.status === 'running';
    const done = Math.min(plan.position + 1, plan.total || 0);
    ctx.view.innerHTML = `
      <div class="card" style="margin-bottom:14px">
        <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center">
          <b>${esc(plan.chain_name || 'chain')}</b>
          ${statusBadge(plan.status)}
          <span class="chip">${plan.total ? `${done} / ${plan.total}` : '0'} steps</span>
          ${plan.isolated ? '<span class="chip">one worktree</span>' : ''}
          <span class="right tiny faint">
            ${plan.started_at ? `started ${fmtTime(plan.started_at)}` : 'not started'}
            ${plan.finished_at ? ` · took ${fmtDuration(plan.started_at, plan.finished_at)}` : ''}
          </span>
        </div>
        ${plan.error ? `<div class="notice err" style="margin-top:8px">${esc(plan.error)}</div>` : ''}
        ${plan.worktree?.worktree_error
          ? `<div class="notice" style="margin-top:8px">No worktree: ${esc(plan.worktree.worktree_error)}</div>` : ''}
        <div class="row" style="gap:8px;margin-top:10px;flex-wrap:wrap">
          ${active ? '<button class="btn small danger" id="btn-cancel">Cancel the plan</button>' : ''}
          ${!active && plan.chain_id
            ? '<button class="btn small" id="btn-rerun" title="Run the same line again, with the same inputs">↻ Run again</button>'
            : ''}
          ${plan.chain_id
            ? '<button class="btn small ghost" id="btn-draw" title="Open the drawing of this plan">Draw the plan</button>'
            : ''}
          ${plan.worktree?.worktree_path
            ? '<button class="btn small" id="btn-diff">Show the diff</button>' : ''}
          ${plan.worktree?.worktree_branch && !active
            ? '<button class="btn small" id="btn-merge">Merge the branch</button>' : ''}
          ${plan.worktree?.worktree_branch
            ? `<span class="tiny faint mono">${esc(plan.worktree.worktree_branch)}</span>` : ''}
        </div>
        <div id="plan-diff"></div>
        ${plan.inputs && Object.keys(plan.inputs).length ? `
        <details style="margin-top:10px"><summary class="tiny faint">inputs</summary>
          ${jsonBlock(plan.inputs)}</details>` : ''}
      </div>
      <div class="card">
        <div class="row" style="margin-bottom:6px"><b>Steps</b>
          <span class="badge right">${(plan.steps || []).length}</span></div>
        <p class="tiny faint" style="margin:0 0 8px">
          The flows of the line in order. A step starts only after the one before it
          finished the way its arrow asked; when it does not, the rest is skipped and the
          plan says which arrow held it.
        </p>
        ${(plan.steps || []).length ? `
        <table class="table">
          <thead><tr><th>#</th><th>Flow</th><th>Starts when</th><th>Status</th>
            <th>Run</th><th>Time</th></tr></thead>
          <tbody>${plan.steps.map(stepRow).join('')}</tbody>
        </table>` : emptyState('This plan has no flows',
          'The plan was empty when the run started — draw it in the canvas first.')}
      </div>`;
    bind();
  };

  const bind = () => {
    ctx.view.querySelectorAll('[data-open]').forEach((el) => {
      el.onclick = () => ctx.navigate(`#/runs/${el.dataset.open}`);
    });
    const diffBtn = ctx.view.querySelector('#btn-diff');
    if (diffBtn) {
      diffBtn.onclick = async () => {
        diffBtn.disabled = true;
        try {
          const diff = await api.get(`/api/plan-runs/${planRunId}/diff`);
          const host = ctx.view.querySelector('#plan-diff');
          if (host) {
            host.innerHTML = `<details open style="margin-top:10px">
              <summary class="tiny faint">diff of the whole plan</summary>
              <pre class="tiny">${esc(diff.stat || 'no changes')}</pre>
              ${diff.patch ? `<details><summary class="tiny faint">patch</summary>
                <pre class="tiny">${esc(diff.patch.slice(0, 60000))}</pre></details>` : ''}
            </details>`;
          }
        } catch (err) {
          toast(err.message || 'Could not read the diff', 'err');
        } finally {
          diffBtn.disabled = false;
        }
      };
    }
    const mergeBtn = ctx.view.querySelector('#btn-merge');
    if (mergeBtn) {
      mergeBtn.onclick = async () => {
        const branch = state.plan?.worktree?.worktree_branch || 'the plan branch';
        if (!await confirmAction(
          `Merge ${branch} into the repository? The whole line goes in as one branch — `
          + 'one commit for every change the plan made.', 'Merge')) return;
        mergeBtn.disabled = true;
        try {
          const result = await api.post(`/api/plan-runs/${planRunId}/merge`, {});
          toast(`Merged ${result.branch} into ${result.repo}`, 'ok');
          load();
        } catch (err) {
          toast(err.message || 'Merge failed', 'err');
          mergeBtn.disabled = false;
        }
      };
    }
    const rerunBtn = ctx.view.querySelector('#btn-rerun');
    if (rerunBtn) {
      rerunBtn.onclick = async () => {
        rerunBtn.disabled = true;
        try {
          const again = await api.post(`/api/flow-chains/${state.plan.chain_id}/run`, {
            inputs: state.plan.inputs || {}, isolate: Boolean(state.plan.isolated),
          });
          toast('Plan started again', 'ok');
          ctx.navigate(`#/planned/runs/${again.plan_run_id}`);
        } catch (err) {
          toast(err.message || 'Could not start the plan again', 'err');
          rerunBtn.disabled = false;
        }
      };
    }
    const drawBtn = ctx.view.querySelector('#btn-draw');
    if (drawBtn) {
      drawBtn.onclick = () => ctx.navigate(`#/planned/chains/${state.plan.chain_id}`);
    }
    const cancelBtn = ctx.view.querySelector('#btn-cancel');
    if (cancelBtn) {
      cancelBtn.onclick = async () => {
        if (!await confirmAction(
          'Cancel this plan? The flow that is running is stopped and the rest of the '
          + 'line never starts.', 'Cancel the plan')) return;
        cancelBtn.disabled = true;
        try {
          await api.post(`/api/plan-runs/${planRunId}/cancel`, {});
          toast('Plan cancelled', 'ok');
          load();
        } catch (err) {
          toast(err.message || 'Could not cancel the plan', 'err');
          cancelBtn.disabled = false;
        }
      };
    }
  };

  document.getElementById('btn-back').onclick = () => ctx.navigate('#/planned');
  document.getElementById('btn-refresh').onclick = () => load();

  await load();
  // Live progress: the socket only says "something changed", the page re-reads.
  const socket = openSocket(`/ws/plan-runs/${planRunId}`);
  socket.addEventListener('message', (event) => {
    let message = null;
    try { message = JSON.parse(event.data); } catch { return; }
    if (!message || message.kind === 'ping' || message.kind === 'hello') return;
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => { timer = null; load(); }, 120);
  });
}


// --- a new plan, without the canvas -----------------------------------------------
// A plan is a line of flows; the canvas is one way to draw it, this is the other. The
// dialog writes the same chain the canvas does (`POST /api/flow-chains`): the flows in
// order, the arrow into every step, and what starts the head of the line.
const CONDITIONS = [
  ['any', 'after any finish'],
  ['succeeded', 'after success'],
  ['failed', 'after a failure'],
];

/**
 * What a plan's head means — the difference matters: only **Run** executes the line as one
 * *plan run*; a cron or a webhook fires the trigger of the first flow and the arrows of the
 * line carry it on as ordinary runs of the flows (`Runs`), which is the schedule the flow
 * editor already knows.
 */
function headHint(head) {
  if (head === 'cron') {
    return 'The cron fires the first flow; every arrow then carries the line on, step by '
      + 'step (the runs show up in Runs). Press Run to execute the whole line as one plan.';
  }
  if (head === 'webhook') {
    return 'A call to the hook fires the first flow; the arrows carry the line on. The '
      + 'secret is shown once, after the plan is created.';
  }
  return 'Nothing starts it by itself: the line runs when you press Run.';
}

function newPlanDialog(flows) {
  return new Promise((resolve) => {
    let decided = false;
    const settle = (value) => {
      if (decided) return;
      decided = true;
      resolve(value);
    };
    const state = {
      name: '',
      head: 'manual',                  // manual | cron | webhook
      schedule: '0 3 * * *',
      isolate: false,
      steps: [{ flow_id: (flows[0] || {}).id || '', condition: 'any' }],
    };

    const stepsHtml = () => state.steps.map((step, index) => `
      <div class="row" style="gap:6px;align-items:center;margin-bottom:6px">
        <span class="tiny faint" style="width:16px">${index + 1}</span>
        <select data-flow="${index}" style="flex:1;min-width:140px">
          ${flows.map((flow) => `<option value="${esc(flow.id)}" ${
            flow.id === step.flow_id ? 'selected' : ''}>${esc(flow.name)}</option>`).join('')}
        </select>
        ${index
          ? `<select data-cond="${index}" title="what lets this flow start">
              ${CONDITIONS.map(([value, label]) => `<option value="${value}" ${
                step.condition === value ? 'selected' : ''}>${esc(label)}</option>`).join('')}
            </select>`
          : '<span class="tiny faint" style="width:132px">starts the plan</span>'}
        <button class="btn small ghost" data-up="${index}" ${index ? '' : 'disabled'}
          title="Move up">↑</button>
        <button class="btn small ghost" data-down="${index}"
          ${index < state.steps.length - 1 ? '' : 'disabled'} title="Move down">↓</button>
        <button class="btn small danger" data-remove="${index}"
          ${state.steps.length > 1 ? '' : 'disabled'} title="Remove this flow">✕</button>
      </div>`).join('');

    const bodyHtml = () => `
      <label class="field"><span class="lbl">Plan name</span>
        <input type="text" id="np-name" value="${esc(state.name)}"
               placeholder="Nightly release"></label>
      <label class="field"><span class="lbl">What starts it</span>
        <select id="np-head">
          <option value="manual" ${state.head === 'manual' ? 'selected' : ''}>nothing — you press Run</option>
          <option value="cron" ${state.head === 'cron' ? 'selected' : ''}>a cron schedule</option>
          <option value="webhook" ${state.head === 'webhook' ? 'selected' : ''}>a webhook</option>
        </select></label>
      <p class="hint" id="np-head-hint" style="margin:2px 0 10px">${headHint(state.head)}</p>
      <div id="np-cron" style="${state.head === 'cron' ? '' : 'display:none'}">
        <label class="field"><span class="lbl">Cron</span>
          <input type="text" id="np-schedule" value="${esc(state.schedule)}"
                 placeholder="0 3 * * *" class="mono"></label>
        <span class="hint" style="display:block;margin-top:4px">minute hour day month weekday
          — e.g. <code>0 3 * * 1-5</code></span>
      </div>
      ${state.head === 'webhook'
        ? '<p class="hint">The secret is shown once, when the plan is created.</p>' : ''}
      <div class="field" style="margin-top:4px">
        <span class="lbl">Flows, top to bottom</span>
        <div id="np-steps">${stepsHtml()}</div>
        <button class="btn small" id="np-add">+ Add flow</button>
        <span class="hint">The arrow into each flow decides whether the plan moves on to it.</span>
      </div>
      <label class="row" style="gap:8px;align-items:center;margin-top:10px">
        <input type="checkbox" id="np-isolate">
        <span class="tiny">Give every run of this plan its own git worktree
          <span class="faint">— one tree for the whole line, so the second flow sees what
          the first one changed.</span></span>
      </label>`;

    modal({
      title: 'New plan',
      wide: true,
      body: bodyHtml(),
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => settle(null) },
        {
          label: 'Create the plan',
          kind: 'primary',
          onClick: (root) => {
            const name = (root.querySelector('#np-name')?.value || '').trim();
            if (!name) {
              toast('Give the plan a name', 'err');
              return false;
            }
            const head = root.querySelector('#np-head')?.value || 'manual';
            const schedule = (root.querySelector('#np-schedule')?.value || '').trim();
            if (head === 'cron' && !schedule) {
              toast('A cron plan needs a schedule', 'err');
              return false;
            }
            const ids = state.steps.map((step) => step.flow_id);
            if (new Set(ids).size !== ids.length) {
              toast('Every flow may appear once in a plan', 'err');
              return false;
            }
            settle({
              name,
              isolate: Boolean(root.querySelector('#np-isolate')?.checked),
              steps: state.steps.map((step, index) => (index === 0
                ? { flow_id: step.flow_id,
                    ...(head === 'cron' ? { kind: 'cron', schedule }
                      : head === 'webhook' ? { kind: 'webhook' } : {}) }
                : { flow_id: step.flow_id, source_outcome: step.condition })),
            });
          },
        },
      ],
      onClose: () => settle(null),
      onMount: (root) => {
        const bind = () => {
          root.querySelectorAll('[data-flow]').forEach((el) => {
            el.onchange = () => {
              state.steps[Number(el.dataset.flow)].flow_id = el.value;
            };
          });
          root.querySelectorAll('[data-cond]').forEach((el) => {
            el.onchange = () => {
              state.steps[Number(el.dataset.cond)].condition = el.value;
            };
          });
          root.querySelectorAll('[data-remove]').forEach((el) => {
            el.onclick = () => {
              state.steps.splice(Number(el.dataset.remove), 1);
              if (!state.steps.length) state.steps.push({ flow_id: flows[0]?.id || '', condition: 'any' });
              redrawSteps();
            };
          });
          root.querySelectorAll('[data-up]').forEach((el) => {
            el.onclick = () => {
              const at = Number(el.dataset.up);
              [state.steps[at - 1], state.steps[at]] = [state.steps[at], state.steps[at - 1]];
              redrawSteps();
            };
          });
          root.querySelectorAll('[data-down]').forEach((el) => {
            el.onclick = () => {
              const at = Number(el.dataset.down);
              [state.steps[at + 1], state.steps[at]] = [state.steps[at], state.steps[at + 1]];
              redrawSteps();
            };
          });
        };
        const redrawSteps = () => {
          root.querySelector('#np-steps').innerHTML = stepsHtml();
          bind();
        };
        bind();
        root.querySelector('#np-add').onclick = () => {
          state.steps.push({ flow_id: flows[0]?.id || '', condition: 'succeeded' });
          redrawSteps();
        };
        root.querySelector('#np-head').onchange = (event) => {
          state.head = event.target.value;
          const cron = root.querySelector('#np-cron');
          if (cron) cron.style.display = state.head === 'cron' ? '' : 'none';
          const hint = root.querySelector('#np-head-hint');
          if (hint) hint.textContent = headHint(state.head);
        };
        root.querySelector('#np-name').focus();
      },
    });
  });
}


/**
 * The secrets of the webhooks a save just made — shown once, because only their hashes
 * are stored. The Triggers modal does the same for a trigger it creates.
 */
function showWebhookSecrets(...chains) {
  const steps = [];
  chains.forEach((chain) => {
    const secrets = chain?.webhook_secrets || {};
    (chain?.steps || []).forEach((step) => {
      if (secrets[step.trigger_id]) steps.push({ ...step, secret: secrets[step.trigger_id] });
    });
  });
  if (!steps.length) return;
  const rows = steps.map((step) => `
    <p class="tiny" style="margin:10px 0 2px"><b>${esc(step.flow_name || step.flow_id)}</b></p>
    <p class="tiny mono faint" style="margin:0 0 4px">POST ${esc(location.origin)}/hooks/${esc(
      step.trigger_id)} · X-Trigger-Secret: ${esc(step.secret)}</p>`).join('');
  modal({
    title: 'The webhook of this plan',
    wide: true,
    body: `<p class="tiny faint" style="margin-top:0">Copy it now — it is shown once,
      only a hash of it is stored. Call the hook with the <code>X-Trigger-Secret</code>
      header (or <code>?secret=</code>) and whatever JSON the flow should get as its
      inputs.</p>${rows}`,
    actions: [{ label: 'Done', kind: 'primary' }],
  });
}

export async function plannedView(args, ctx) {
  stopListTimer();
  // `#/planned` is the list, `#/planned/chains[/<id>]` the canvas, anything else the
  // network of one trigger. The canvas is a route of its own so that "← list" is a
  // real navigation — the hash was already `#/planned` while it was open, so setting
  // it again fired no `hashchange` and went nowhere.
  const [head, tail] = args;
  if (head === 'chains') return editor(ctx, tail || null);
  if (head === 'runs') return planRunView(tail, ctx);
  if (head) return detail(head, ctx);

  ctx.setChrome('Planned', `
    <button class="btn primary" id="btn-new-plan">+ New plan</button>
    <button class="btn" id="btn-draw" title="Draw plans on the canvas: drag flows, connect them">Draw on canvas</button>
    <button class="btn ghost" id="refresh">Refresh</button>`);
  const data = await api.get('/api/planned-runs');
  if (ctx.stale) return;
  const items = data.items || [];
  const chains = data.chains || [];
  const planRuns = data.plan_runs || [];

  ctx.view.innerHTML = `
    ${chains.length ? `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="margin-bottom:6px"><b>Plans</b>
        <span class="badge right">${chains.length}</span>
        <button class="btn small primary right" id="btn-new-plan-2">+ New plan</button></div>
      <p class="tiny faint" style="margin:0 0 8px">
        Lines of flows, flow after flow — every arrow is the trigger that starts the flow
        it leads into. <b>Run</b> executes the whole line now (watch it in <i>Plan runs</i>
        below); the triggers keep doing the scheduled half. <b>Draw on canvas</b> to move
        the flows around — where you leave them is where they come back.
      </p>
      ${chains.map((chain) => `
      <div class="row chain-row" style="gap:8px;padding:8px 0;border-bottom:1px solid var(--border-soft)">
        <span class="chain-ico">${icon('flow', 14)}</span>
        <b class="chain-title" data-draw="${esc(chain.id)}" style="cursor:pointer">${esc(chain.name)}</b>
        <span class="chain-line tiny">${chainLine(chain)}</span>
        ${chain.enabled ? '<span class="chip ok">on</span>' : '<span class="chip">off</span>'}
        ${planProgress(chain)}
        <span class="right" style="display:flex;gap:6px">
          <button class="btn small primary" data-run="${esc(chain.id)}"
            title="Run this line now: its flows, top to bottom">▶ Run</button>
          <button class="btn small" data-draw="${esc(chain.id)}">Draw</button>
          <button class="btn small ghost" data-rename="${esc(chain.id)}">Rename</button>
          <button class="btn small ghost" data-toggle="${esc(chain.id)}" data-on="${chain.enabled}">
            ${chain.enabled ? 'Switch off' : 'Switch on'}</button>
          <button class="btn small danger" data-del="${esc(chain.id)}">Delete</button>
        </span>
      </div>`).join('')}
    </div>` : `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="margin-bottom:6px"><b>Plans</b>
        <button class="btn small primary right" id="btn-new-plan-2">+ New plan</button></div>
      ${emptyState('No plans yet',
        'A plan is a line of flows: flow → flow → … Press “+ New plan” to compose one from '
        + 'the flows you have, or draw one on the canvas.')}
    </div>`}
    ${plansCard(planRuns)}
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
        + 'or draw a plan: flow after flow, each arrow saying what starts it.')}
    </div>`;

  const reload = () => plannedView([], ctx);
  document.getElementById('refresh').onclick = reload;
  document.getElementById('btn-draw').onclick = () => ctx.navigate('#/planned/chains');
  const newPlan = async () => {
    let flows = [];
    try {
      flows = await api.get('/api/flows');
    } catch (err) {
      toast(err.message || 'Could not read the flows', 'err');
      return;
    }
    if (!flows.length) {
      toast('There are no flows to plan yet — add them in the Flows tab', 'err');
      return;
    }
    const answer = await newPlanDialog(flows);
    if (!answer) return;
    try {
      const created = await api.post('/api/flow-chains', answer);
      toast(`Plan “${created.name}” created — ${(created.steps || []).length} `
        + `${(created.steps || []).length === 1 ? 'flow' : 'flows'}`, 'ok');
      showWebhookSecrets(created);
      reload();
    } catch (err) {
      toast(err.message || 'Could not create the plan', 'err');
    }
  };
  document.querySelectorAll('#btn-new-plan, #btn-new-plan-2').forEach((el) => {
    el.onclick = newPlan;
  });
  ctx.view.querySelectorAll('[data-draw]').forEach((el) => {
    el.onclick = () => ctx.navigate(`#/planned/chains/${el.dataset.draw}`);
  });
  ctx.view.querySelectorAll('[data-run]').forEach((el) => {
    el.onclick = async (event) => {
      event.stopPropagation();
      const chain = chains.find((c) => c.id === el.dataset.run);
      if (!chain) return;
      if (chain.active_plan_run) {
        ctx.navigate(`#/planned/runs/${chain.active_plan_run.id}`);   // watch, do not double it
        return;
      }
      if (!(chain.steps || []).length) {
        toast('This plan has no flows to run — draw it first', 'err');
        return;
      }
      const answer = await runChainDialog(chain);
      if (!answer) return;
      try {
        const started = await api.post(`/api/flow-chains/${chain.id}/run`, answer);
        toast(`Plan started — ${started.steps} ${started.steps === 1 ? 'flow' : 'flows'}`,
              'ok');
        ctx.navigate(`#/planned/runs/${started.plan_run_id}`);
      } catch (err) {
        toast(err.message || 'Could not start the plan', 'err');
      }
    };
  });
  ctx.view.querySelectorAll('[data-plan]').forEach((el) => {
    el.onclick = () => ctx.navigate(`#/planned/runs/${el.dataset.plan}`);
  });
  ctx.view.querySelectorAll('[data-rename]').forEach((el) => {
    el.onclick = async () => {
      const chain = chains.find((c) => c.id === el.dataset.rename);
      const name = await promptText({ title: 'Rename the plan', label: 'Plan name',
                                      value: chain?.name || '', okLabel: 'Rename' });
      if (!name || !chain) return;
      await api.patch(`/api/flow-chains/${chain.id}`, { name });
      toast('Plan renamed', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-toggle]').forEach((el) => {
    el.onclick = async () => {
      const on = el.dataset.on === 'true';
      await api.patch(`/api/flow-chains/${el.dataset.toggle}`, { enabled: !on });
      toast(on ? 'Plan switched off — its triggers stay' : 'Plan switched on', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-del]').forEach((el) => {
    el.onclick = async () => {
      const chain = chains.find((c) => c.id === el.dataset.del);
      if (!await confirmAction(`Delete the plan “${chain?.name || ''}”? The triggers that `
        + 'started its flows stay — they are the schedule now. The drawing only goes away.',
      'Delete the plan')) return;
      await api.del(`/api/flow-chains/${el.dataset.del}`);
      toast('Plan deleted — its triggers stay', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-trigger]').forEach((row) => {
    row.onclick = () => ctx.navigate(`#/planned/${row.dataset.trigger}`);
  });

  // Something is running right now — keep the list honest without a refresh click.
  const inFlight = chains.some((chain) => chain.active_plan_run)
    || (planRuns || []).some((plan) => plan.status === 'pending' || plan.status === 'running');
  if (inFlight) {
    listTimer = setInterval(() => {
      if (ctx.stale) {
        stopListTimer();
        return;
      }
      plannedView([], ctx);
    }, 4000);
  }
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
  ctx.setChrome('Planned — canvas', `
    <button class="btn" id="btn-back">← list</button>
    <button class="btn primary" id="btn-save-chains">Save</button>`);
  ctx.view.innerHTML = `
    <div class="notice" style="margin-bottom:12px">
      Drag a flow onto the canvas. Drop it <b>on another flow</b> to connect them — the
      arrow says what starts the second one (after the first finishes, on a cron, on a
      webhook). Drop it on an empty spot to start a new plan. Click the strip of a plan
      to rename it or <b>▶ Run</b> it, and <b>Save</b> to keep the whole drawing —
      every flow stays where you left it.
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
      toast('Plan deleted — its triggers stay', 'ok');
    },
    // A plan can be started right where it was drawn: the stored line runs (a drawing
    // that is not saved yet is not part of it, and the dialog says so).
    onRunChain: async (chain, state) => {
      if (state?.dirty && !await confirmAction(
        `Run “${chain.name}” as it was last saved? The changes you just drew are `
        + 'not stored yet — leave them and run the saved plan, or cancel and press Save '
        + 'first.', 'Run the saved plan')) return;
      const answer = await runChainDialog(chain);
      if (!answer) return;
      try {
        const started = await api.post(`/api/flow-chains/${chain.id}/run`, answer);
        toast(`Plan started — ${started.steps} ${started.steps === 1 ? 'flow' : 'flows'}`,
              'ok');
        canvas.clearBarDirty();
        quiet();
        ctx.navigate(`#/planned/runs/${started.plan_run_id}`);
      } catch (err) {
        toast(err.message || 'Could not start the plan', 'err');
      }
    },
    onSaveChain: async (list) => {
      const saved = [];
      for (const chain of list) {
        const fresh = String(chain.id).startsWith('new:');
        const body = {
          name: chain.name || 'Plan',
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
            // Where the flow sits on the canvas — the drawing comes back where it was.
            position: step.position || null,
          })),
        };
        try {
          const savedChain = fresh
            ? await api.post('/api/flow-chains', body)
            : await api.patch(`/api/flow-chains/${chain.id}`, body);
          saved.push(savedChain);
        } catch (err) {
          toast(err.message || 'Could not save the plan', 'err');
          return null;
        }
      }
      // The canvas redraws itself from what came back — the ids are real now, every
      // arrow points at a real trigger, and the bar stops asking to be saved. Where
      // the flows were drawn is kept: a save is a stop on the way, not the end.
      canvas.setChains(saved.length ? saved : stored);
      canvas.clearBarDirty();
      showWebhookSecrets(...saved.filter((chain) => chain.webhook_secrets));
      toast(`Saved ${saved.length} ${saved.length === 1 ? 'plan' : 'plans'}`, 'ok');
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
        ${item.kind === 'flow_run'
          ? (item.source_flow_id
            ? `starts when a run of <b>${esc(item.source_flow_name || 'a deleted flow')}</b> finishes (${esc(item.source_outcome || 'any')})`
            : 'starts when you start it by hand — this arrow waits for nothing')
          : ''}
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
