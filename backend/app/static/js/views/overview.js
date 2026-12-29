import { api } from '../api.js';
import { currentProject, currentProjectId, ctxQuery } from '../context.js';
import { esc, fmtDuration, fmtTime, icon, modal, statusBadge, toast } from '../ui.js';

const RUN_LIMIT = 80;
const DECISION_LIMIT = 100;

// Like Runs and Scheduled, Global includes all projects. Only Sessions uses
// the literal project_id=global for conversations without a project.
function scope(id) {
  return id ? `?project_id=${encodeURIComponent(id)}` : '';
}

function pending(id) {
  const query = scope(id);
  return api.get(`/api/approvals/pending${query}${query ? '&' : '?'}limit=${DECISION_LIMIT}`);
}

function decisionCount(items) {
  return items.length === DECISION_LIMIT ? `${DECISION_LIMIT}+` : items.length;
}

export async function getDecisionCount(projectId = currentProjectId()) {
  return decisionCount(await pending(projectId));
}

function panel(title, content, route = '') {
  return `<section class="ov-panel"><header><h2>${title}</h2>
    ${route ? `<a href="#/${route}" aria-label="View all ${title.toLowerCase()}">View all →</a>` : ''}</header>
    ${content}</section>`;
}

function note(message, error = false) {
  return `<p class="ov-note${error ? ' ov-error' : ''}">${esc(message)}</p>`;
}

function row(route, title, subtitle, end) {
  return `<a class="ov-row" href="#/${esc(route)}">
    <span class="ov-copy"><strong>${esc(title)}</strong>${subtitle ? `<small>${esc(subtitle)}</small>` : ''}</span>
    ${end}</a>`;
}

function attention(items, failed, name) {
  const reviews = items?.map((item) => {
    const chat = item.kind === 'tool' && item.session_id;
    const route = chat ? `sessions/${item.session_id}` : item.run_id ? `runs/${item.run_id}/review` : 'sessions';
    return row(route, item.flow_name || item.session_title || 'Session', item.label || item.tool_name,
      '<span class="badge warn dot">Approval</span><span class="btn small">Review</span>');
  }) || [note('Could not load approvals.', true)];
  const errors = failed?.map((run) => row(`runs/${run.id}`, name(run), fmtTime(run.started_at || run.created_at),
    `${statusBadge(run.status)}<span class="btn small">Inspect</span>`)) || [note('Could not load failures.', true)];
  const rows = [...reviews, ...errors];
  if (!rows.length) return note('No pending approvals or recent failures.');
  return rows.slice(0, 4).join('') + (rows.length > 4
    ? `<details><summary>Show ${rows.length - 4} more</summary>${rows.slice(4).join('')}</details>` : '');
}

function schedule(plans) {
  if (!plans) return note('Could not load the schedule.', true);
  return plans.items.filter((item) => item.enabled && !item.plan_off?.length && item.next_times?.length)
    .sort((a, b) => Date.parse(a.next_times[0]) - Date.parse(b.next_times[0]))
    .slice(0, 4).map((item) => row(`planned/${item.id}`, item.flow_name || item.name,
      fmtTime(item.next_times[0]), icon('clock', 16))).join('') || note('No upcoming timed runs.');
}

function metric(label, value, tone) {
  return `<a class="ov-metric" href="#/runs/filter/${label.toLowerCase()}"><span><i style="background:var(--${tone})"></i>${label}</span>
    <strong>${value ?? '—'}</strong></a>`;
}

function dashboard(runs, flows, decisions, sessions, plans) {
  const names = new Map(flows?.map((flow) => [flow.id, flow.name]));
  const name = (run) => names.get(run.flow_id) || `Run ${run.id.slice(0, 8)}`;
  const failed = runs?.filter((run) => run.status === 'failed');
  const recent = runs?.slice(0, 5).map((run) => row(`runs/${run.id}`, name(run),
    fmtTime(run.started_at || run.created_at), `${statusBadge(run.status)}
      <small class="ov-duration">${fmtDuration(run.started_at, run.finished_at)}</small>`)).join('');
  const chats = sessions?.map((s) => row(`sessions/${s.id}`, s.title || 'Untitled session',
    fmtTime(s.updated_at), s.generating ? statusBadge('running') : icon('chat', 16))).join('');
  return `<div class="ov-metrics">
      ${metric('Running', runs?.filter((run) => run.status === 'running').length, 'blue')}
      ${metric('Waiting', decisions && decisionCount(decisions), 'amber')}
      ${metric('Failed', failed?.length, 'red')}
    </div>
    ${panel('Requires attention', attention(decisions, failed, name))}
    ${panel('Recent runs', recent || (runs ? note('No runs yet.') : note('Could not load runs.', true)), 'runs')}
    <div class="ov-pair">
      ${panel('Recent sessions', chats || (sessions ? note('No sessions yet.') : note('Could not load sessions.', true)), 'sessions')}
      ${panel('Scheduled runs', schedule(plans), 'planned')}
    </div>`;
}

async function newSession(ctx, projectId) {
  const agents = (await api.get(`/api/agents?${ctxQuery()}`)).filter((a) => !a.is_archived);
  if (ctx.stale) return;
  if (!agents.length) {
    toast('Create an agent first');
    ctx.navigate('#/agents');
    return;
  }
  modal({
    title: 'New session',
    body: `<label class="field">Agent<select id="ov-agent">${agents.map((a) =>
      `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join('')}</select></label>`,
    actions: [{ label: 'Cancel', kind: 'ghost' }, {
      label: 'Start session', kind: 'primary', onClick: async (overlay) => {
        const session = await api.post('/api/sessions', {
          agent_id: overlay.querySelector('#ov-agent').value, title: 'New session', project_id: projectId || null,
        });
        if (!ctx.stale) ctx.navigate(`#/sessions/${session.id}`);
      },
    }],
  });
}

export async function renderOverview(ctx) {
  const projectId = currentProjectId();
  const query = scope(projectId);
  ctx.setChrome('Overview', `
    <button class="btn ghost" id="ov-refresh" aria-label="Refresh overview">${icon('refresh', 16)}</button>
    <button class="btn primary" popovertarget="ov-new">+ New ${icon('chevronDown', 13)}</button>
    <div popover id="ov-new">
      <button data-create="session">${icon('chat', 16)} New session</button>
      <button data-create="flow">${icon('flow', 16)} New flow</button>
      ${projectId ? `<a href="#/planned/chains/new">${icon('clock', 16)} New plan</a>` : ''}
    </div>`);
  const menu = document.getElementById('ov-new');
  menu.onclick = async (event) => {
    const button = event.target.closest('button');
    if (!button) return;
    menu.hidePopover();
    button.disabled = true;
    try {
      if (button.dataset.create === 'session') return await newSession(ctx, projectId);
      const flow = await api.post('/api/flows', {
        name: 'New flow', description: '', nodes: [], edges: [], project_id: projectId || null,
      });
      if (!ctx.stale) ctx.navigate(`#/flows/${flow.id}`);
    } catch (err) {
      if (!ctx.stale) toast(err.message, 'err');
    } finally {
      button.disabled = false;
    }
  };
  const refresh = document.getElementById('ov-refresh');
  async function load() {
    refresh.disabled = true;
    const results = await Promise.allSettled([
      api.get(`/api/flow-runs${query}${query ? '&' : '?'}limit=${RUN_LIMIT}`),
      api.get(`/api/flows${query}`), pending(projectId),
      api.get(`/api/sessions?${ctxQuery()}&limit=4`), api.get(`/api/planned-runs${query}`),
    ]);
    if (ctx.stale) return;
    refresh.disabled = false;
    const unauthorized = results.find((result) => result.reason?.status === 401);
    if (unauthorized) throw unauthorized.reason;
    const title = projectId ? currentProject()?.name || 'Project' : 'Global';
    ctx.view.innerHTML = `<div class="overview">
      <div class="ov-context">${icon(projectId ? 'folder' : 'globe', 16)} <strong>${esc(title)}</strong>
        <small>Running and failed: latest ${RUN_LIMIT} runs · Waiting: pending decisions</small></div>
      ${dashboard(...results.map((result) => result.value))}</div>`;
  }
  refresh.onclick = () => load().catch((err) => toast(err.message, 'err'));
  ctx.view.innerHTML = '<div class="empty" role="status">Loading overview…</div>';
  await load();
}