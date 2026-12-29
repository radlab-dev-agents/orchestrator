import { api } from '../api.js';
import { approvalRowHtml, wireApprovals } from '../approvals.js';
import { currentProjectId } from '../context.js';
import { goAndPress } from '../palette.js';
import { card, emptyState, esc, fmtTime, icon, statusBadge, toast } from '../ui.js';
import { inSight, pinnedFirst } from '../marks.js';

// Home: start something, decide what waits for you, get back to what you were doing.
// It owns no data of its own — every row leads to the page that does.

const ACTIVE_RUN = ['pending', 'running', 'waiting'];
const LAST_AGENT = 'orch_home_agent';
let timer = null;
let draft = '';                     // what was typed survives the refresh of the page

function lastAgent() {
  try { return localStorage.getItem(LAST_AGENT) || ''; } catch { return ''; }
}

const chatRow = (session, agents) => {
  const agent = agents[session.agent_id] || {};
  return `<a class="line-row" href="#/sessions/${esc(session.id)}">
    <span class="line-ico">${agent.emoji ? esc(agent.emoji) : icon('chat', 14)}</span>
    <span class="line-main"><b>${esc(session.title || 'Chat')}</b>
      <span class="faint tiny">${esc(agent.name || 'agent')} · ${fmtTime(session.last_activity_at || session.created_at)}</span></span>
    ${session.generating ? statusBadge('running') : ''}</a>`;
};

const runRow = (run, flows) => `<a class="line-row" href="#/runs/${esc(run.id)}">
    <span class="line-ico">${icon('flow', 14)}</span>
    <span class="line-main"><b>${esc(flows[run.flow_id]?.name || 'Flow')}</b>
      <span class="faint tiny">${run.inputs?.task ? `${esc(String(run.inputs.task).slice(0, 80))} · ` : ''}${fmtTime(run.started_at || run.created_at)}</span></span>
    ${statusBadge(run.status)}</a>`;

/** The first steps of an empty installation, in the order they are needed. */
function firstSteps(projects, agents) {
  const step = (n, done, title, text, press) => `<div class="line-row">
      <span class="step-n${done ? ' done' : ''}">${done ? icon('check', 13) : n}</span>
      <span class="line-main"><b>${title}</b><span class="faint tiny">${text}</span></span>
      ${done ? '' : `<button type="button" class="btn small" data-go="${press}">${title}</button>`}</div>`;
  return card({ title: 'First steps', body:
    step(1, projects.length > 0, 'Add a project', 'The folder with your code — agents work inside it.', 'projects:#new-project')
    + step(2, agents.length > 0, 'Create an agent', 'A name, an engine and an instruction is enough.', 'agents:#new-agent')
    + step(3, false, 'Say what you want', 'Type a task in the box above and press Start.', '')
      .replace(/<button.*?<\/button>/, '') });
}

export async function homeView(_args, ctx) {
  if (timer) { clearInterval(timer); timer = null; }
  const projectId = currentProjectId();
  const scope = projectId ? `project_id=${encodeURIComponent(projectId)}` : '';
  ctx.setChrome('Home', '');
  const [allAgents, allProjects, sessions, runs, flowList, pending] = await Promise.all([
    api.get(`/api/agents${scope ? `?${scope}` : ''}`),
    api.get('/api/projects'),
    api.get(`/api/sessions?archived=false&origin=chat&limit=6${scope ? `&${scope}` : ''}`),
    api.get(`/api/flow-runs?archived=false&limit=20${scope ? `&${scope}` : ''}`),
    api.get(`/api/flows${scope ? `?${scope}` : ''}`),
    api.get(`/api/approvals/pending${scope ? `?${scope}` : ''}`),
  ]);
  if (ctx.stale) return;
  const agents = pinnedFirst(inSight(allAgents));
  const projects = inSight(allProjects);
  const agentsById = Object.fromEntries(allAgents.map((a) => [a.id, a]));
  const flowsById = Object.fromEntries(flowList.map((f) => [f.id, f]));
  const active = runs.filter((run) => ACTIVE_RUN.includes(run.status));
  const recent = runs.filter((run) => !ACTIVE_RUN.includes(run.status)).slice(0, 6);
  const fresh = !agents.length || !projects.length;
  const chosen = agents.find((a) => a.id === lastAgent()) || agents[0];

  ctx.view.innerHTML = `<div class="page">
    <form class="card start" id="start">
      <h2>What do you want to do?</h2>
      <textarea id="start-text" rows="3" placeholder="e.g. Find out why the login test fails and fix it"
        aria-label="Task">${esc(draft)}</textarea>
      <div class="row wrap">
        <select id="start-agent" aria-label="Agent" ${agents.length ? '' : 'disabled'}>
          ${agents.length ? agents.map((a) => `<option value="${esc(a.id)}" ${a.id === chosen?.id ? 'selected' : ''}>${esc(a.emoji || '')} ${esc(a.name)}</option>`).join('')
            : '<option>No agents yet</option>'}
        </select>
        ${projectId ? '' : `<select id="start-project" aria-label="Project">
          ${projects.map((p) => `<option value="${esc(p.id)}">in ${esc(p.name)}</option>`).join('')}
          <option value="">without a project</option></select>`}
        <button type="submit" class="btn primary right" ${agents.length ? '' : 'disabled'}>Start</button>
      </div>
    </form>
    <div class="row wrap quick">
      <button type="button" class="btn small" data-go="flows:#new-flow">${icon('flow', 13)} New flow</button>
      <a class="btn small" href="#/flows">${icon('play', 13)} Run a flow</a>
      <button type="button" class="btn small" data-go="agents:#new-agent">${icon('agent', 13)} New agent</button>
    </div>
    ${fresh ? firstSteps(projects, agents) : ''}
    ${pending.length ? card({ cls: 'attention', title: 'Needs your approval', icon: 'approval',
      actions: `<span class="badge right">${pending.length}</span>`,
      body: `<div id="home-approvals">${pending.map(approvalRowHtml).join('')}</div>` }) : ''}
    ${active.length ? card({ title: 'Running now',
      actions: `<span class="badge right">${active.length}</span>`,
      body: active.map((run) => runRow(run, flowsById)).join('') }) : ''}
    <div class="page-cols">
      ${card({ title: 'Recent chats', actions: '<a class="right tiny" href="#/sessions">All chats</a>',
        body: sessions.length ? sessions.map((s) => chatRow(s, agentsById)).join('')
          : emptyState('No chats yet', 'Describe a task above and press Start.') })}
      ${card({ title: 'Recent runs', actions: '<a class="right tiny" href="#/runs">All runs</a>',
        body: recent.length ? recent.map((run) => runRow(run, flowsById)).join('')
          : emptyState('No finished runs yet', 'A flow is a set of steps you can run again and again.') })}
    </div></div>`;

  const text = ctx.view.querySelector('#start-text');
  text.oninput = () => { draft = text.value; };
  text.onkeydown = (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      ctx.view.querySelector('#start').requestSubmit();
    }
  };
  ctx.view.querySelectorAll('[data-go]').forEach((btn) => {
    const [route, selector] = btn.dataset.go.split(':');
    btn.onclick = () => goAndPress(route, selector);
  });
  wireApprovals(ctx.view, () => homeView(_args, ctx));

  ctx.view.querySelector('#start').onsubmit = async (event) => {
    event.preventDefault();
    const prompt = text.value.trim();
    if (!prompt) { text.focus(); return; }
    const agent = agentsById[ctx.view.querySelector('#start-agent').value];
    const target = projectId || ctx.view.querySelector('#start-project')?.value || '';
    if (agent.project_id && agent.project_id !== target) {
      toast(`${agent.name} works only in its own project — pick that project`, 'err');
      return;
    }
    const project = projects.find((p) => p.id === target);
    const cwd = project ? (project.default_cwd || project.root_path) : (agent.working_dir || '');
    if (!cwd) {
      toast('Pick a project, or set a working directory for this agent', 'err');
      return;
    }
    const button = ctx.view.querySelector('#start [type=submit]');
    button.disabled = true;
    try {
      const session = await api.post('/api/sessions', {
        agent_id: agent.id, title: prompt.split('\n')[0].slice(0, 60),
        isolate_worktree: agent.isolate_worktree !== false, working_dir: cwd, project_id: target || null,
      });
      await api.post(`/api/sessions/${session.id}/turns`, { prompt });
      draft = '';
      try { localStorage.setItem(LAST_AGENT, agent.id); } catch { /* not remembered, still works */ }
      ctx.navigate(`#/sessions/${session.id}`);
    } catch (err) {
      toast(err.message || 'Could not start the chat', 'err');
      button.disabled = false;
    }
  };

  // Something moves: refresh quietly, but never under the hands of someone typing.
  if (active.length || pending.length || sessions.some((s) => s.generating)) {
    timer = setInterval(() => {
      if (ctx.stale) { clearInterval(timer); timer = null; return; }
      if (ctx.view.contains(document.activeElement) || document.querySelector('#modal-root .overlay')) return;
      homeView(_args, ctx);
    }, 5000);
  }
}
