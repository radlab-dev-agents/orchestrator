// The rows of Home and of the Dashboard: what runs, what starts next, what was done last.
// Both pages draw the same row for the same thing.
import { api } from './api.js';
import { helperComplete, helperFeature } from './helper.js';
import { startWords, untilWords } from './schedule-words.js';
import { emptyState, esc, fmtDuration, fmtTime, icon, modal, statusBadge } from './ui.js';

export const ACTIVE_RUN = ['pending', 'running', 'waiting'];
const ENDED_STEP = ['succeeded', 'failed', 'skipped', 'cancelled'];
const MAX_BARS = 24;

/** The address of a list narrowed to the project in view. */
export const scoped = (url, projectId) => (projectId
  ? `${url}${url.includes('?') ? '&' : '?'}project_id=${encodeURIComponent(projectId)}` : url);

/** A run another run started is a step of that one, not a thing of its own. */
export const ownRuns = (runs) => runs.filter((run) => !run.parent_run_id);

/** How far a run got, in words and as one small bar per step. */
export function runProgress(run) {
  const steps = run.steps || [];
  const ended = steps.filter((s) => ENDED_STEP.includes(s.status)).length;
  const now = steps.filter((s) => s.status === 'running');
  const waiting = steps.filter((s) => s.status === 'waiting');
  const names = (list) => list.slice(0, 2).map((s) => s.label).join(' and ') + (list.length > 2 ? ` and ${list.length - 2} more` : '');
  const words = [];
  if (steps.length) words.push(`Step ${Math.min(ended + 1, steps.length)} of ${steps.length}`);
  if (run.status === 'pending' && !now.length) words.push('waits for its turn');
  if (now.length) words.push(names(now));
  if (waiting.length) words.push(`${names(waiting)} waits for you`);
  const bars = !steps.length || steps.length > MAX_BARS ? ''
    : `<span class="steps-bar" role="img" aria-label="${ended} of ${steps.length} steps ended">${
      steps.map((s) => `<i class="${esc(s.status)}" title="${esc(s.label)}"></i>`).join('')}</span>`;
  return { words: words.join(' · '), bars, waits: waiting.length > 0 };
}

export function activeRunRow(run, flows) {
  const { words, bars, waits } = runProgress(run);
  const since = run.started_at ? fmtDuration(run.started_at).replace(/ \d+ s$/, '') : '';
  return `<a class="line-row" href="#/runs/${esc(run.id)}">
    <span class="line-ico">${icon('flow', 14)}</span>
    <span class="line-main"><b>${esc(flows[run.flow_id]?.name || 'Flow')}</b>
      <span class="tiny ${waits ? 'waits' : 'faint'}">${esc([words, since].filter(Boolean).join(' · '))}</span></span>
    ${bars || statusBadge(run.status)}</a>`;
}

export function chatRow(session, agents) {
  const agent = agents[session.agent_id] || {};
  return `<a class="line-row" href="#/sessions/${esc(session.id)}">
    <span class="line-ico">${agent.emoji ? esc(agent.emoji) : icon('chat', 14)}</span>
    <span class="line-main"><b>${esc(session.title || 'Chat')}</b>
      <span class="faint tiny">${esc(agent.name || 'agent')} · ${fmtTime(session.last_activity_at || session.created_at)}</span></span>
    ${session.generating ? statusBadge('running') : ''}</a>`;
}

/** A run that ended. A failed one can be explained by the Helper, when there is one. */
export function endedRunRow(run, flows) {
  const task = run.inputs?.task ? `${esc(String(run.inputs.task).slice(0, 80))} · ` : '';
  const why = run.status === 'failed' && helperFeature('explain_errors');
  return `<div class="line-row line-more"><a class="line-link" href="#/runs/${esc(run.id)}">
    <span class="line-ico">${icon('flow', 14)}</span>
    <span class="line-main"><b>${esc(flows[run.flow_id]?.name || 'Flow')}</b>
      <span class="faint tiny">${task}${fmtTime(run.started_at || run.created_at)}</span></span></a>
    ${why ? `<button type="button" class="btn small" data-why="${esc(run.id)}">${icon('sparkles', 12)} Why?</button>` : ''}
    ${statusBadge(run.status)}</div>`;
}

export const upcomingRow = (item) => `<a class="line-row" href="${item.plan ? `#/planned/chains/${esc(item.plan.id)}` : `#/planned/${esc(item.id)}`}">
    <span class="line-ico">${icon(item.plan ? 'columns' : { cron: 'clock', webhook: 'link' }[item.kind] || 'arrowRight', 14)}</span>
    <span class="line-main"><b>${esc(item.plan?.name || item.flow_name)}</b>
      <span class="faint tiny">${item.plan ? `${item.plan.flows} flow${item.plan.flows === 1 ? '' : 's'} in a line · ` : ''}${esc(startWords(item))}</span></span>
    ${item.next ? `<span class="tiny nowrap" title="${esc(new Date(item.next).toLocaleString())}">${esc(untilWords(item.next))}</span>` : ''}</a>`;

export const upcomingHtml = (items) => (items.length ? items.map(upcomingRow).join('')
  : emptyState('Nothing starts by itself yet', 'A flow can start at a set time, after another flow or from a webhook.',
    { label: 'Open Schedule', href: '#/planned' }));

/** The Helper's word on why a run failed: it reads the error of the first step that did. */
async function explainRun(runId) {
  modal({
    title: 'Why did it fail?', wide: true,
    body: '<div id="why-body" aria-live="polite"><span class="row gap-8"><span class="spinner"></span><span class="tiny faint">Helper is looking at what went wrong…</span></span></div>',
    actions: [{ label: 'Close', kind: 'ghost' },
      { label: 'Open the run', kind: 'primary', onClick: () => { location.hash = `#/runs/${runId}`; } }],
    onMount: async (root) => {
      const body = root.querySelector('#why-body');
      try {
        const data = await api.get(`/api/flow-runs/${runId}`);
        const failed = (data.node_runs || []).filter((n) => n.status === 'failed')
          .sort((a, b) => String(a.finished_at || '').localeCompare(String(b.finished_at || '')))[0];
        const error = failed?.error || data.flow_run.error || 'no error was recorded';
        const node = (data.flow?.graph?.nodes || []).find((n) => n.key === failed?.node_key) || {};
        const res = await helperComplete('error_help', {
          prompt: node.prompt || node.command || `Step "${node.label || failed?.node_key || 'unknown'}" of the flow "${data.flow?.name || ''}"`,
          answer: String(failed?.outputs?.text || '').slice(-1500), error,
        });
        body.innerHTML = `${failed ? `<p class="tiny muted">Step “${esc(node.label || failed.node_key)}”</p>` : ''}
          <p class="preline">${esc(res.explanation || 'The Helper had nothing to say.')}</p>
          <details class="options"><summary><span>The error itself</span></summary><div class="options-body"><pre class="prewrap">${esc(error)}</pre></div></details>`;
      } catch (err) {
        body.innerHTML = `<div class="notice err">${esc(err.message || 'The Helper did not answer')}</div>`;
      }
    },
  });
}

export function wireWhy(root) {
  root.querySelectorAll('[data-why]').forEach((btn) => { btn.onclick = () => explainRun(btn.dataset.why); });
}
