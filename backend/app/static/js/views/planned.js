import { api, openSocket } from '../api.js';
import { esc, icon, statusBadge, triggerChip, toast, fmtTime, fmtDuration, jsonBlock, emptyState,
         confirmAction, promptText, modal, filterBox, wireFilter, infoButton } from '../ui.js';
import { currentProjectId, getProjects, setProjectId } from '../context.js';
import { inputKeys, kvEditor, readKv, wireKv } from '../kv.js';
import { runFilesHtml, wireRunFiles } from '../run-files.js';
import { flowFilesHtml, keysHtml, typedVars, wireRunForm } from '../run-form.js';
import { mountFlowDiagram, nodeDoublePickTarget } from './flow-diagram.js';
import { renewHookSecret } from '../webhook.js';
import { createFlowCanvas } from './flow-canvas.js';
import { fetchTags, mountTagPicker, renderTags, tagDotHtml } from '../tags.js';

// Tag filter (OR logic) for the Plans section: kept across re-renders. The
// list is one combined payload (/api/planned-runs) with no tag_ids of its
// own, so the filter applies locally to the plans' embedded tags.
let plannedTagFilter = [];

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
        + `title="Show only plans with this tag">${tagDotHtml(t)}<span class="chip-lbl">${esc(t.name)}</span></button>`).join('')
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

// Planned runs — every trigger across all flows in one place, and the *chains* drawn
// over them. Four views, one route:
//
//   * the list (`#/planned`) — every trigger with its flow, kind, next firing and
//     latest run, plus every chain (plan): a named line of flows, each step with the
//     trigger that starts it. "+ New plan" opens the block canvas for a new plan.
//   * the canvas (`#/planned/chains`, `#/planned/chains/new`, `#/planned/chains/<id>`)
//     — the same canvas as the flow editor, drawing *flows* instead of steps: drag flow
//     after flow, drop one on another or drag dots to connect, click the arrow to say
//     what starts it, name the line, save — the chain stores which flow and which
//     trigger each step points at, and every arrow is that trigger.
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

/** Confirmation copy for deleting a trigger — flags plans that reference it. */
function triggerDeleteConfirm(item, chains) {
  const label = item.name || KIND_LABEL[item.kind] || item.kind || 'trigger';
  const flowName = item.flow_name || 'flow';
  const usedBy = (chains || [])
    .filter((chain) => (chain.steps || []).some((step) => step.trigger_id === item.id))
    .map((chain) => `“${chain.name}”`);
  if (usedBy.length) {
    return `Delete trigger “${label}” for “${flowName}”? It is used by `
      + `${usedBy.length === 1 ? 'plan' : 'plans'} ${usedBy.join(', ')} — `
      + 'the step will stay in the plan without this trigger until saved again.';
  }
  return `Delete trigger “${label}” for “${flowName}”?`;
}

/** When will it run next — the same wording as the trigger list in the flow editor. */
function describeNext(item) {
  if (item.kind === 'flow_run') {
    if (!item.source_flow_id) return 'by hand';      // a head that waits for nothing
    return `after “${item.source_flow_name || 'a deleted flow'}” ${item.source_outcome || 'any'}`;
  }
  if (item.kind === 'webhook') return 'on demand';
  if (item.plan_off?.length) return '—';              // its plan is switched off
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
          <tr data-plan="${esc(plan.id)}" data-filter-name="${esc(plan.chain_name || 'a deleted plan')}"
              style="cursor:pointer">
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

/**
 * The dialog behind "Run": the plan's inputs, [[KEY]] values and files, and whether it
 * gets its own worktree. It starts the run itself, so a refusal (a missing value) keeps
 * what was typed; resolves to the server's answer, or null when cancelled.
 */
async function runChainDialog(chain) {
  // One field per input any flow of the line reads (script steps read them too,
  // from their predefined command) and per [[KEY]] its steps need.
  let keys = [];
  let listed = false;                       // could the input names be read?
  let form = { steps: [], files: [], takes_files: true };
  const formUrl = `/api/flow-chains/${chain.id}/run-form`;
  try {
    const [flows, commands, answer] = await Promise.all([
      api.get('/api/flows'), api.get('/api/commands'), api.post(formUrl, {})]);
    const onLine = new Set((chain.steps || []).map((step) => step.flow_id));
    keys = [...new Set(flows.filter((flow) => onLine.has(flow.id))
      .flatMap((flow) => inputKeys(flow.graph, commands)))];
    listed = true;
    form = answer;
  } catch (err) {
    console.warn('[planned] no run form', err);      // inputs stay addable by hand
  }
  return new Promise((resolve) => {
    let decided = false;
    let sending = false;
    let files = null;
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
        ${keys.length || !listed ? `<div class="field"><span class="lbl">Inputs (optional)</span>
          ${kvEditor('plan-run-inputs', {
    keys, typed: true, files: form.takes_files, add: !listed })}
          <span class="hint">Given to every flow of the plan; empty ones are not sent.</span></div>` : ''}
        ${keysHtml(form)}
        ${flowFilesHtml(form, 'From the flows of the plan')}
        ${form.takes_files ? runFilesHtml() : ''}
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
          onClick: async (root) => {
            // a bad name or a refusal throws: the dialog shows it and stays open
            const inputs = readKv(root, 'plan-run-inputs');
            const body = {
              inputs, isolate: Boolean(root.querySelector('#plan-run-isolate')?.checked),
              files: files.payload(inputs), vars: typedVars(root),
            };
            sending = true;
            try {
              const started = await api.post(`/api/flow-chains/${chain.id}/run`, body);
              files.keep();
              settle(started);
            } catch (err) {
              sending = false;
              if (!root.isConnected) {                   // closed while on its way
                files.discard();
                settle(null);
              }
              throw err;
            }
          },
        },
      ],
      onMount: (root) => {
        wireKv(root, 'plan-run-inputs');
        files = wireRunFiles(root);
        wireRunForm(root, formUrl, form,
          () => ({ inputs: readKv(root, 'plan-run-inputs'), vars: typedVars(root) }));
      },
      onClose: () => { if (!sending) { files?.discard(); settle(null); } },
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
    <td>${step.flow_id && !step.missing
      ? `<a href="#/flows/${esc(step.flow_id)}" title="Open the flow"><b>${esc(name)}</b></a>`
      : `<b>${esc(name)}</b>`}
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
          `Merge ${branch} into the target branch? The whole line goes in as one branch — `
          + 'one commit for every change the plan made. The repository will be switched to the target branch first.', 'Merge')) return;
        mergeBtn.disabled = true;
        try {
          const result = await api.post(`/api/plan-runs/${planRunId}/merge`, {});
          if (result.conflict) {
            const { openMergeResolver } = await import('./merge-resolver.js');
            await openMergeResolver({ kind: 'plan', id: planRunId, onDone: () => load() });
            return;
          }
          toast(`Merged ${result.branch} into ${result.target || result.repo}`, 'ok');
          load();
        } catch (err) {
          modal({
            title: 'Merge failed',
            wide: true,
            body: `<p class="tiny faint">The repository was left untouched — resolve the conflicts and merge again.</p>
              <pre style="white-space:pre-wrap;font-size:12px">${esc(err.message || 'Merge failed')}</pre>`,
            actions: [{ label: 'Close', kind: 'ghost' }],
          });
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
            vars: state.plan.vars || {},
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

  const projectId = currentProjectId();
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
  ctx.setChrome('Planned', `
    ${projectId ? '<button class="btn primary" id="btn-new-plan">+ New plan</button>' : ''}
    <button class="btn ghost" id="refresh">Refresh</button>`,
    infoButton(`A <b>plan</b> is a line of flows: each step starts when its arrow's condition fires — after success, after failure, always, or on a cron/webhook trigger. Plans live inside a project: pick one in the switcher (top right) to draw or run them; with no project picked, this page is an index of what exists where. <b>+ New plan</b> opens the canvas editor. Below your plans are the standalone triggers and recent plan runs.`));
  const [data, projects] = await Promise.all([
    api.get(`/api/planned-runs${qs}`), api.get('/api/projects'),
  ]);
  if (ctx.stale) return;
  const items = data.items || [];
  const chains = data.chains || [];
  const planRuns = data.plan_runs || [];
  const projectName = (id) => (projects.length ? projects : getProjects())
    .find((p) => p.id === id)?.name || 'project';

  ctx.view.innerHTML = `
    ${projectId ? '' : `
    <div class="notice warn" style="margin-bottom:14px">
      <b>Global index</b> — plans live inside projects. Pick a project in the
      switcher (top right) to draw, run or edit one; this page shows what exists where.
    </div>`}
    ${chains.length || items.length || planRuns.length ? filterBox('planned') : ''}
    <div class="tag-filter-bar" id="tag-filter-bar" style="margin-bottom:10px"></div>
    ${chains.length ? `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="margin-bottom:6px"><b>Plans</b>
        <span class="badge right">${chains.length}</span></div>
      <p class="tiny faint" style="margin:0 0 8px">
        Lines of flows, flow after flow — every arrow is the trigger that starts the flow
        it leads into. <b>Run</b> executes the whole line now (watch it in <i>Plan runs</i>
        below); the triggers keep doing the scheduled half, until you switch the plan off.
        Click a plan or <b>Draw</b> to edit it on the canvas — where you leave the flows is
        where they come back.
      </p>
      ${chains.map((chain) => `
      <div class="chain-row" data-chain="${esc(chain.id)}" data-filter-name="${esc(chain.name)}"
        style="padding:8px 0;border-bottom:1px solid var(--border-soft)">
        <div class="row" style="gap:8px">
          <span class="chain-ico">${icon('flow', 14)}</span>
          <b class="chain-title" ${projectId ? `data-draw="${esc(chain.id)}" style="cursor:pointer"` : ''}>${esc(chain.name)}</b>
          ${projectId ? '' : `<span class="chip proj">${icon('folder', 11)}<span class="chip-lbl">${esc(projectName(chain.project_id))}</span></span>`}
          <span class="chain-line tiny">${chainLine(chain)}</span>
          ${chain.enabled ? '<span class="chip ok">on</span>'
            : '<span class="chip" title="Its triggers start nothing — Run still works">off</span>'}
          ${planProgress(chain)}
          ${projectId ? `
          <span class="right" style="display:flex;gap:6px">
            <button class="btn small primary" data-run="${esc(chain.id)}"
              title="Run this line now: its flows, top to bottom">${icon('play', 11)} Run</button>
            <button class="btn small" data-draw="${esc(chain.id)}">Draw</button>
            <button class="btn small ghost" data-rename="${esc(chain.id)}">Rename</button>
            <button class="btn small ghost" data-toggle="${esc(chain.id)}" data-on="${chain.enabled}">
              ${chain.enabled ? 'Switch off' : 'Switch on'}</button>
            <button class="btn small danger" data-del="${esc(chain.id)}">Delete</button>
          </span>` : ''}
        </div>
        ${chain.description
          ? `<div class="tiny faint" style="margin:4px 0 0 22px;white-space:pre-line">${esc(chain.description)}</div>`
          : ''}
        ${chain.tags?.length
          ? `<div style="margin:4px 0 0 22px">${renderTags(chain.tags)}</div>` : ''}
      </div>`).join('')}
    </div>` : `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="margin-bottom:6px"><b>Plans</b></div>
      ${emptyState('No plans yet', projectId
        ? 'A plan is a line of flows: flow → flow → … Press “+ New plan” to draw one with '
          + 'blocks on the canvas.'
        : 'Plans live inside projects — pick a project first.')}
    </div>`}
    ${plansCard(planRuns)}
    <div class="card">
      <div class="row" style="margin-bottom:6px"><b>Triggers</b>
        <span class="badge right">${items.length}</span></div>
      ${items.length ? `
      <table class="table">
        <thead><tr><th>Flow</th><th>Trigger</th><th>Next</th><th>Enabled</th><th>Last run</th><th>Last fired</th><th></th></tr></thead>
        <tbody>${items.map((item) => `
          <tr data-trigger="${esc(item.id)}" data-filter-name="${esc(`${item.flow_name || 'flow'} ${item.name || ''}`)}"
              style="cursor:pointer">
            <td><b>${esc(item.flow_name || 'flow')}</b></td>
            <td><span class="badge">${KIND_LABEL[item.kind] || esc(item.kind)}</span>
                <span class="tiny faint" style="margin-left:6px">${esc(item.name || '')}</span></td>
            <td class="tiny">${esc(describeNext(item))}</td>
            <td>${triggerChip(item)}</td>
            <td>${item.last_run ? statusBadge(item.last_run.status) : '<span class="tiny faint">—</span>'}</td>
            <td class="tiny">${item.last_fired_at ? fmtTime(item.last_fired_at) : '<span class="faint">never</span>'}</td>
            <td style="text-align:right;white-space:nowrap">
              ${item.kind === 'webhook' ? `<button class="btn small" data-secret="${esc(item.id)}"
                title="Replace the secret of this webhook">New secret</button>` : ''}
              <button class="btn small danger" data-del-trigger="${esc(item.id)}"
                title="Delete this trigger">Delete</button>
            </td>
          </tr>`).join('')}</tbody>
      </table>` : emptyState('No planned runs yet',
        'Add a trigger to a flow — a cron schedule, a webhook, or “after another flow” — '
        + 'or draw a plan: flow after flow, each arrow saying what starts it.')}
    </div>`;

  const reload = () => plannedView([], ctx);
  // Tag filter: hide plan rows that carry none of the selected tags (OR).
  const applyPlannedTagFilter = () => {
    ctx.view.querySelectorAll('[data-chain]').forEach((row) => {
      const chain = chains.find((c) => c.id === row.dataset.chain);
      const ok = !plannedTagFilter.length
        || (chain?.tags || []).some((t) => plannedTagFilter.includes(t.id));
      row.style.display = ok ? '' : 'none';
    });
  };
  const tagBar = ctx.view.querySelector('#tag-filter-bar');
  if (tagBar) wireTagFilterBar(tagBar, {
    selected: plannedTagFilter,
    onChange: (ids) => { plannedTagFilter = ids; applyPlannedTagFilter(); },
  });
  applyPlannedTagFilter();
  wireFilter(ctx.view, 'planned');
  document.getElementById('refresh').onclick = reload;
  const newPlanBtn = document.getElementById('btn-new-plan');
  if (newPlanBtn) newPlanBtn.onclick = () => ctx.navigate('#/planned/chains/new');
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
      const started = await runChainDialog(chain);
      if (!started) return;
      toast(`Plan started — ${started.steps} ${started.steps === 1 ? 'flow' : 'flows'}`, 'ok');
      ctx.navigate(`#/planned/runs/${started.plan_run_id}`);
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
      toast(on ? 'Plan switched off — its triggers start nothing now' : 'Plan switched on', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-del]').forEach((el) => {
    el.onclick = async () => {
      const chain = chains.find((c) => c.id === el.dataset.del);
      if (!await confirmAction(`Delete the plan “${chain?.name || ''}”? Its triggers will `
        + 'also be deleted (past plan run history stays).',
      'Delete the plan')) return;
      const deleted = await api.del(`/api/flow-chains/${el.dataset.del}`);
      const n = deleted?.deleted_triggers || 0;
      toast(n ? `Plan deleted — ${n} ${n === 1 ? 'trigger' : 'triggers'} removed`
        : 'Plan deleted', 'ok');
      reload();
    };
  });
  ctx.view.querySelectorAll('[data-secret]').forEach((el) => {
    el.onclick = () => renewHookSecret(items.find((t) => t.id === el.dataset.secret));
  });
  ctx.view.querySelectorAll('[data-del-trigger]').forEach((el) => {
    el.onclick = async (event) => {
      event.stopPropagation();
      const item = items.find((t) => t.id === el.dataset.delTrigger);
      if (!item) return;
      if (!await confirmAction(triggerDeleteConfirm(item, chains), 'Delete trigger')) return;
      try {
        await api.del(`/api/triggers/${item.id}`);
        toast('Trigger deleted', 'ok');
        reload();
      } catch (err) {
        toast(err.message || 'Could not delete the trigger', 'err');
      }
    };
  });
  ctx.view.querySelectorAll('[data-trigger]').forEach((row) => {
    row.onclick = (event) => {
      if (event.target.closest?.('button, a')) return;
      ctx.navigate(`#/planned/${row.dataset.trigger}`);
    };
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
  // A plan is drawn from its project's flows: filter both lists by the context
  // so a new plan starts out inside the right project.
  const projectId = currentProjectId();
  if (chainId && chainId !== 'new' && !ctx.switched) {
    // A link may lead into another project (from a run, a flow, a bookmark): follow it
    // there — but never fight a switch the user has just made.
    const target = await api.get(`/api/flow-chains/${chainId}`).catch(() => null);
    if (ctx.stale) return;
    if (target?.project_id && target.project_id !== projectId) {
      const name = getProjects().find((p) => p.id === target.project_id)?.name;
      toast(`Switched to ${name ? `the project “${name}”` : 'the project of this plan'}`);
      setProjectId(target.project_id);            // redraws this route in that context
      return;
    }
  }
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
  const [flows, stored] = await Promise.all([
    api.get(`/api/flows${qs}`), api.get(`/api/flow-chains${qs}`),
  ]);
  if (ctx.stale) return;
  if (!projectId) {
    toast('Pick a project first — plans live inside a project.', 'err');
    ctx.navigate('#/planned');
    return;
  }
  if (!flows.length) {
    toast('There are no flows to draw yet — add them in the Flows tab', 'err');
    ctx.navigate('#/planned');
    return;
  }
  const isNew = chainId === 'new';
  const singleId = chainId && !isNew ? chainId : null;
  const singlePlan = isNew || Boolean(singleId);
  let targetChain = null;
  if (singleId) {
    targetChain = stored.find((c) => c.id === singleId) || null;
    if (!targetChain) {
      toast('This plan no longer exists', 'err');
      ctx.navigate('#/planned');
      return;
    }
  }
  let currentId = singleId;
  let saving = false;
  const initialChains = isNew ? [] : (targetChain ? [targetChain] : stored);
  const origLenById = new Map(stored.map((c) => [c.id, (c.steps || []).length]));

  const title = isNew ? 'Planned — new plan'
    : targetChain ? `Planned · ${targetChain.name}` : 'Planned — canvas';
  ctx.setChrome(title, `
    <button class="btn" id="btn-back">← list</button>
    ${singlePlan ? '<button class="btn ghost" id="btn-all-plans">All plans</button>' : ''}
    <button class="btn primary" id="btn-save-chains">Save</button>`, infoButton(singlePlan
        ? 'Drag flows from the left onto the canvas (or double-click a flow to add it). '
          + 'Drop one <b>on another flow</b> or drag from a dot to a dot to connect them — '
          + 'click an arrow to set its trigger (after success, failure, any, cron, or webhook). '
          + 'Drop a flow on another one of this plan to move it there, or on an arrow to '
          + 'insert it between two — drag a block already here onto an arrow for the same. '
          + 'Press <b>Save</b> (or Ctrl+S) to keep the plan and its connections.'
        : 'Drag a flow onto the canvas. Drop it <b>on another flow</b> (or drag from a dot '
          + 'to a dot) to connect them — the arrow says what starts the second one. '
          + 'Drop it on an empty spot to start a new plan. Click the strip of a plan to '
          + 'rename it or <b>Run</b> it, and <b>Save</b> to keep the whole drawing. Drop a '
          + 'flow on another one of its plan to reorder it, or on an arrow to insert it '
          + '(a block already on the canvas goes between the two the same way).'));
  ctx.view.innerHTML = `
    ${singlePlan ? `<div class="card" style="margin-bottom:10px">
      <div class="field" style="margin:0"><span class="lbl">Tags</span>
        <div id="plan-tags"></div>
        <span class="hint">Colored labels shared by agents, flows, plans, sessions and chats —
          pick existing ones or type a new name to create it. Saved with the plan.</span>
      </div>
    </div>` : ''}
    <div class="fc-shell planned" id="fc-host"></div>`;

  // Tags for the single plan being drawn (the all-plans canvas edits several
  // lines at once and has no per-plan form). Sent with the chain save below:
  // always on create, only when changed on edit.
  let tagPicker = null;
  let planTagIds = (targetChain?.tags || []).map((t) => t.id);
  if (singlePlan) {
    try {
      tagPicker = mountTagPicker(ctx.view.querySelector('#plan-tags'), {
        initial: targetChain?.tags || [],
        onChange: () => {
          const badge = ctx.view.querySelector('#fc-bar-dirty');
          if (badge) badge.textContent = '● unsaved changes';
        },
      });
    } catch { tagPicker = null; }
  }

  const canvas = createFlowCanvas({
    host: ctx.view.querySelector('#fc-host'),
    graph: { nodes: [], edges: [], groups: [] },
    flows,
    projectId: projectId || null,
    chains: initialChains,
    singleChain: singlePlan,
    onNewPlan: singlePlan ? () => leave('#/planned/chains/new') : null,
    onOpenFlow: (flowId) => leave(`#/flows/${flowId}`),
    onChange: () => {
      const badge = ctx.view.querySelector('#fc-bar-dirty');
      if (badge) badge.textContent = '● unsaved changes';
    },
    onRenameChain: () => {},
    onNewChain: () => {},
    onDeleteChain: async (id) => {
      if (String(id).startsWith('new:')) return;
      const deleted = await api.del(`/api/flow-chains/${id}`);
      const n = deleted?.deleted_triggers || 0;
      toast(n ? `Plan deleted — ${n} ${n === 1 ? 'trigger' : 'triggers'} removed`
        : 'Plan deleted', 'ok');
      origLenById.delete(id);
      if (singlePlan) {
        queueMicrotask(() => {
          canvas.clearBarDirty();
          quiet();
          ctx.navigate('#/planned');
        });
      }
    },
    onRunChain: async (chain, state) => {
      if (state?.dirty && !await confirmAction(
        `Run “${chain.name}” as it was last saved? The changes you just drew are `
        + 'not stored yet — leave them and run the saved plan, or cancel and press Save '
        + 'first.', 'Run the saved plan')) return;
      const started = await runChainDialog(chain);
      if (!started) return;
      toast(`Plan started — ${started.steps} ${started.steps === 1 ? 'flow' : 'flows'}`, 'ok');
      canvas.clearBarDirty();
      quiet();
      ctx.navigate(`#/planned/runs/${started.plan_run_id}`);
    },
    onSaveChain: async (list, removedIds = [], meta = {}) => {
      if (saving) return null;
      if (singlePlan && meta.looseNodes?.length) {
        toast('Connect every flow block with an arrow (or remove extra blocks) before saving',
              'err');
        return null;
      }
      const toDelete = [...new Set(removedIds.filter((id) => !String(id).startsWith('new:')))];
      if (!list.length) {
        if (toDelete.length) {
          saving = true;
          try {
            for (const id of toDelete) {
              await api.del(`/api/flow-chains/${id}`);
              origLenById.delete(id);
            }
          } catch (err) {
            toast(err.message || 'Could not delete the plan', 'err');
            return null;
          } finally {
            saving = false;
          }
          canvas.clearRemovedChainIds();
          canvas.setChains([]);
          canvas.clearBarDirty();
          toast('Plan deleted', 'ok');
          if (singlePlan) {
            quiet();
            ctx.navigate('#/planned');
          }
          return [];
        }
        toast('Drag at least one flow onto the canvas before saving', 'err');
        return null;
      }

      saving = true;
      const saveButtons = [
        document.getElementById('btn-save-chains'),
        ctx.view.querySelector('#fc-bar-save'),
      ].filter(Boolean);
      saveButtons.forEach((b) => { b.disabled = true; });
      try {
        // Order saves so chains that claim triggers (POSTs and growing PATCHes) persist
        // before chains that drop triggers (shrinking PATCHes) and DELETEs run last.
        // That prevents a trigger moved across plans during a split/merge from being
        // deleted as an orphan mid-save.
        const orderRank = (chain) => {
          if (String(chain.id).startsWith('new:')) return -100000;
          const prev = origLenById.get(chain.id) ?? (chain.steps || []).length;
          return prev - (chain.steps || []).length;   // growing = negative (earlier)
        };
        const ordered = [...list].sort((a, b) => orderRank(a) - orderRank(b));
        const savedByOldId = new Map();
        const savedList = [];

        for (const chain of ordered) {
          const fresh = String(chain.id).startsWith('new:');
          if (fresh && !currentProjectId()) {
            toast('Pick a project first — plans live inside a project.', 'err');
            return null;
          }
          const body = {
            name: (chain.name || '').trim() || 'Plan',
            description: chain.description ?? '',
            enabled: chain.enabled !== false,
            // New plans join the current project (PATCH keeps the one it has).
            ...(fresh ? { project_id: currentProjectId() || null } : {}),
            steps: (chain.steps || []).map((step) => ({
              flow_id: step.flow_id,
              trigger_id: step.trigger_id || null,
              kind: step.trigger?.kind || 'flow_run',
              schedule: step.trigger?.schedule || '',
              source_outcome: step.trigger?.source_outcome || 'any',
              from_port: step.from_port || null,
              to_port: step.to_port || null,
              position: step.position || null,
            })),
          };
          if (singlePlan && tagPicker) {
            const pickerIds = tagPicker.getIds();
            if (fresh) body.tag_ids = pickerIds;
            else if (!sameIdSet(pickerIds, planTagIds)) body.tag_ids = pickerIds;
          }
          try {
            const savedChain = fresh
              ? await api.post('/api/flow-chains', body)
              : await api.patch(`/api/flow-chains/${chain.id}`, body);
            if (singlePlan && tagPicker && Array.isArray(body.tag_ids)) {
              planTagIds = [...body.tag_ids];
            }
            meta.applySavedChain?.(chain.id, savedChain);
            origLenById.set(savedChain.id, (savedChain.steps || []).length);
            savedByOldId.set(chain.id, savedChain);
            savedList.push(savedChain);
          } catch (err) {
            toast(err.message || 'Could not save the plan', 'err');
            return null;
          }
        }

        const survivingIds = new Set(savedList.map((c) => c.id));
        for (const id of toDelete) {
          if (survivingIds.has(id)) continue;
          try {
            await api.del(`/api/flow-chains/${id}`);
            origLenById.delete(id);
          } catch (err) {
            toast(err.message || 'Could not delete the removed plan', 'err');
            return null;
          }
        }

        const saved = list.map((chain) => savedByOldId.get(chain.id)).filter(Boolean);
        canvas.clearRemovedChainIds();
        canvas.setChains(saved);
        canvas.clearBarDirty();
        showWebhookSecrets(...saved.filter((chain) => chain.webhook_secrets));
        toast(`Saved ${saved.length} ${saved.length === 1 ? 'plan' : 'plans'}`, 'ok');

        if (singlePlan && !currentId && saved[0]) {
          currentId = saved[0].id;
          history.replaceState(null, '', `#/planned/chains/${currentId}`);
          const h = document.getElementById('view-title');
          if (h) h.textContent = `Planned · ${saved[0].name}`;
        } else if (singlePlan && saved[0]) {
          const h = document.getElementById('view-title');
          if (h) h.textContent = `Planned · ${saved[0].name}`;
        }
        return saved;
      } finally {
        saving = false;
        saveButtons.forEach((b) => { b.disabled = false; });
      }
    },
  });

  // --- leaving & Ctrl/Cmd+S ---------------------------------------------------------
  const LEAVING = 'Leave the canvas with unsaved changes? The drawing you arranged is '
    + 'not stored yet.';
  const nav = document.getElementById('nav');
  const onKeyDown = (event) => {
    if (document.querySelector('#modal-root .overlay')) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      canvas.saveChains();
    }
  };
  const quiet = () => {
    tagPicker?.destroy();
    canvas.destroy();
    nav.removeEventListener('click', guardNav, true);
    document.removeEventListener('keydown', onKeyDown);
    window.removeEventListener('hashchange', quiet);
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
  document.addEventListener('keydown', onKeyDown);
  window.addEventListener('hashchange', quiet, { once: true });

  document.getElementById('btn-back').onclick = () => leave('#/planned');
  const allBtn = document.getElementById('btn-all-plans');
  if (allBtn) allBtn.onclick = () => leave('#/planned/chains');
  document.getElementById('btn-save-chains').onclick = () => canvas.saveChains();

  if (singleId) canvas.selectChain(singleId);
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

  ctx.setChrome(`Planned · ${item.flow_name || 'flow'}`, `
    <button class="btn" id="back">← list</button>
    ${item.kind === 'webhook' ? '<button class="btn" id="btn-new-secret">New secret</button>' : ''}
    <button class="btn danger" id="btn-del-trigger">Delete</button>`);

  const nextTimes = (item.next_times || []).slice(0, 3);
  const plans = (data.chains || [])
    .filter((chain) => (chain.steps || []).some((step) => step.trigger_id === item.id));
  const source = esc(item.source_flow_name || 'a deleted flow');
  ctx.view.innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center">
        <span class="badge">${KIND_LABEL[item.kind] || esc(item.kind)}</span>
        <b>${esc(item.name || item.flow_name || 'trigger')}</b>
        ${triggerChip(item)}
        ${item.isolate ? '<span class="chip">worktree</span>' : ''}
        <span class="muted tiny right">last fired: ${item.last_fired_at ? fmtTime(item.last_fired_at) : 'never'}</span>
      </div>
      <div class="tiny" style="margin-top:8px">
        ${item.kind === 'cron' ? `schedule <code>${esc(item.schedule)}</code>` : ''}
        ${item.kind === 'flow_run'
          ? (item.source_flow_id
            ? `starts when a run of ${item.source_flow_name
              ? `<a href="#/flows/${esc(item.source_flow_id)}"><b>${source}</b></a>`
              : `<b>${source}</b>`} finishes (${esc(item.source_outcome || 'any')})`
            : 'starts when you start it by hand — this arrow waits for nothing')
          : ''}
        ${item.kind === 'webhook' ? `called with <code>POST ${esc(location.origin)}/hooks/${esc(item.id)}</code>` : ''}
      </div>
      ${item.enabled && item.plan_off?.length ? `
      <div class="tiny" style="margin-top:6px">Its plan “${esc(item.plan_off.join('”, “'))}” is
        switched off, so this trigger starts nothing by itself until the plan is on again.</div>` : ''}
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
      <div class="row wrap tiny" style="margin-top:10px;gap:14px">
        ${item.flow_name
          ? `<a href="#/flows/${esc(item.flow_id)}">open flow “${esc(item.flow_name)}” →</a>` : ''}
        ${plans.map((chain) =>
          `<a href="#/planned/chains/${esc(chain.id)}">plan “${esc(chain.name)}” →</a>`).join('')}
      </div>
    </div>
    <div class="card">
      <div class="tiny faint" style="padding:10px 12px 0">
        The scheduled network — ${icon('flow', 12)} a flow, an arrow a trigger that starts one when the other finishes.
        Nodes are coloured by their latest run${(data.chains || []).length
          ? `, the frames the chains were drawn with (${data.chains.length} ${data.chains.length === 1 ? 'line' : 'lines'})` : ''}.
        Scroll zooms, drag pans. Double-click a flow to open its latest run —
        or the flow itself when it has not run yet.
      </div>
      <div class="tiny" id="fd-picked" style="padding:6px 12px 0"></div>
      <div id="fd-host"></div>
    </div>`;

  document.getElementById('back').onclick = () => ctx.navigate('#/planned');
  const secretBtn = document.getElementById('btn-new-secret');
  if (secretBtn) secretBtn.onclick = () => renewHookSecret(item);
  document.getElementById('btn-del-trigger').onclick = async () => {
    if (!await confirmAction(triggerDeleteConfirm(item, data.chains || []),
      'Delete trigger')) return;
    try {
      await api.del(`/api/triggers/${item.id}`);
      toast('Trigger deleted', 'ok');
      ctx.navigate('#/planned');
    } catch (err) {
      toast(err.message || 'Could not delete the trigger', 'err');
    }
  };
  // The nodes of the network are flows: a picked one can be opened (the card above
  // already links the flow of this trigger).
  const showPicked = (key) => {
    const node = key !== item.flow_id && (data.graph?.nodes || []).find((n) => n.key === key);
    ctx.view.querySelector('#fd-picked').innerHTML = node
      ? `<a href="#/flows/${esc(key)}">open flow “${esc(node.label || key)}” →</a>` : '';
  };
  // Double-clicking a flow node jumps to that flow's latest run (the same
  // onDoublePick the run preview uses for its agent nodes); a flow with no
  // run yet opens its editor instead. Single clicks, pan and zoom are
  // untouched — the diagram still reports every pick through onPick.
  const diagram = mountFlowDiagram(document.getElementById('fd-host'), {
    graph: data.graph, nodeRuns: data.node_runs || [], onPick: showPicked,
    onDoublePick: (key) => {
      const target = nodeDoublePickTarget(data.graph?.nodes, data.node_runs, key);
      if (!target) {
        toast('This node has no run or flow to open', 'err');
        return;
      }
      ctx.navigate(target.kind === 'run' ? `#/runs/${target.id}` : `#/flows/${target.id}`);
    },
  });
  diagram?.pick(item.flow_id);
}
