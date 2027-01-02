import { api } from '../api.js';
import { approvalRowHtml, wireApprovals } from '../approvals.js';
import { currentProjectId } from '../context.js';
import { helperOn, loadHelper } from '../helper.js';
import { inSight, pinnedFirst } from '../marks.js';
import { goAndPress } from '../palette.js';
import { startBoxHtml, wireStartBox } from '../start-box.js';
import { card, emptyState, esc, icon } from '../ui.js';
import {
  ACTIVE_RUN, activeRunRow, chatRow, endedRunRow, ownRuns, scoped, upcomingHtml, wireWhy,
} from '../work-rows.js';
import { KIND_ICON, lookAtFlow } from './gallery.js';

// Home: start something, see what the app can do, decide what waits for you, get back to
// what you were doing. It owns no data of its own — every row leads to the page that does.

const HIDDEN = 'orch_home_more_hidden';
const SOON = 5000;                  // something moves
const LATER = 30000;
let timer = null;

const moreHidden = () => { try { return localStorage.getItem(HIDDEN) === '1'; } catch { return false; } };

/** The first steps of an empty installation, in the order they are needed. */
function firstSteps(projects, agents) {
  const step = (n, done, title, text, press) => `<div class="first-step">
      <span class="step-n${done ? ' done' : ''}">${done ? icon('check', 13) : n}</span>
      <span class="line-main"><b>${title}</b><span class="faint tiny">${text}</span></span>
      ${done || !press ? '' : `<button type="button" class="btn small" data-go="${press}">${title}</button>`}</div>`;
  return card({ title: 'First steps', body: `<div class="tile-cols">
    ${step(1, projects.length > 0, 'Add a project', projects.length ? esc(projects[0].name) : 'The folder with your code', 'projects:#new-project')}
    ${step(2, agents.length > 0, 'Create an agent', agents.length ? esc(agents[0].name) : 'A name, an engine, an instruction', 'agents:#new-agent')}
    ${step(3, false, 'Draft your first flow', 'In the box above, or take a ready-made one', '')}</div>` });
}

const readyMade = (flows) => card({ title: 'Ready-made flows', actions: '<a class="right tiny" href="#/gallery">All ready-made</a>',
  body: `<div class="tile-cols">${flows.slice(0, 3).map((flow) => `<div class="mini-card">
    <b>${esc(flow.name)}</b><span class="tiny muted">${esc(flow.description)}</span>
    <div class="gallery-steps">${flow.steps.map((step) => `<span class="chip">${icon(KIND_ICON[step.kind] || 'agent', 12)} ${esc(step.label)}</span>`)
    .join('<span class="faint">→</span>')}</div>
    <button type="button" class="btn small" data-look="${esc(flow.id)}">Look and add</button></div>`).join('')}</div>` });

/** What people do not find by themselves, each with the way to it. */
function features() {
  const item = (ico, title, text, label, go) => `<div class="feature">${icon(ico, 18)}<div><b>${title}</b>
    <span class="tiny muted">${text}</span>
    ${go.startsWith('#') ? `<a class="tiny" href="${go}">${label} →</a>` : `<button type="button" class="link-btn tiny" data-go="${go}">${label} →</button>`}</div></div>`;
  return `<div class="tile-cols features">
    ${item('clock', 'Run on a schedule', 'Every night, from a webhook, or after another flow.', 'Open Schedule', '#/planned')}
    ${item('columns', 'Join flows into a plan', 'One ends, the next starts with its result.',
    currentProjectId() ? 'New plan' : 'See plans', currentProjectId() ? '#/planned/chains/new' : '#/planned')}
    ${item('agent', 'Let agents compete', 'Give one step of a flow to several agents and keep the best result.', 'See a ready-made one', '#/gallery')}
    ${item('sparkles', 'Helper', 'Writes prompts, explains errors, settles merge conflicts.', helperOn() ? 'Its settings' : 'Turn it on', 'settings:#helper-card')}
    ${item('machine', 'Use another machine', 'Send a step to a computer with more power.', 'Machines', '#/machines')}
    ${item('approval', 'Stay in control', 'Approvals, limits on money, a separate copy for each agent.', 'Set limits', 'settings:#budget-card')}
  </div>`;
}

export async function homeView(_args, ctx) {
  clearTimeout(timer);
  const projectId = currentProjectId();
  const at = (url) => scoped(url, projectId);
  ctx.setChrome('Home', '');
  const live = () => Promise.all([
    api.get(at('/api/sessions?archived=false&origin=chat&limit=12')),
    api.get(at('/api/flow-runs?archived=false&progress=true&limit=30&status=pending&status=running&status=waiting')),
    api.get(at('/api/flow-runs?archived=false&limit=30')),
    api.get(at('/api/approvals/pending')),
    api.get(at('/api/upcoming?limit=5')),
  ]);
  const [allAgents, allProjects, allFlows, first] = await Promise.all([
    api.get(at('/api/agents')), api.get('/api/projects'), api.get(at('/api/flows')), live(), loadHelper(),
  ]);
  const gallery = allFlows.length ? [] : await api.get('/api/gallery').catch(() => []);
  if (ctx.stale) return;
  const box = { agents: pinnedFirst(inSight(allAgents)), projects: inSight(allProjects),
    flows: pinnedFirst(inSight(allFlows)), projectId };
  const agentsById = Object.fromEntries(allAgents.map((a) => [a.id, a]));
  const flowsById = Object.fromEntries(allFlows.map((f) => [f.id, f]));
  const fresh = !box.agents.length || !box.projects.length || !allFlows.length;

  ctx.view.innerHTML = `<div class="page page-wide">
    ${startBoxHtml(box)}
    ${fresh ? firstSteps(box.projects, box.agents) : ''}
    ${gallery.length ? readyMade(gallery) : ''}
    <div id="home-live"></div>
    <div id="home-more"></div></div>`;
  wireStartBox(ctx.view, box, ctx);
  const wireGo = (root) => root.querySelectorAll('[data-go]').forEach((btn) => {
    const [route, selector] = btn.dataset.go.split(':');
    btn.onclick = () => {
      if (route !== 'settings') { goAndPress(route, selector); return; }
      ctx.navigate('#/settings');
      showCard(selector);
    };
  });
  wireGo(ctx.view);
  ctx.view.querySelectorAll('[data-look]').forEach((btn) => { btn.onclick = () => lookAtFlow({ id: btn.dataset.look }, ctx, btn); });

  const more = ctx.view.querySelector('#home-more');
  const paintMore = () => {
    const hidden = moreHidden();
    more.innerHTML = hidden ? '<button type="button" class="link-btn tiny" data-more>Show what Syqenza can do</button>'
      : card({ title: fresh ? 'What Syqenza can do' : 'More you can do',
        actions: '<button type="button" class="link-btn tiny right" data-more>Hide</button>', body: features() });
    wireGo(more);
    more.querySelector('[data-more]').onclick = () => {
      try { localStorage.setItem(HIDDEN, hidden ? '0' : '1'); } catch { /* for this visit only */ }
      paintMore();
    };
  };
  paintMore();

  const area = ctx.view.querySelector('#home-live');
  let moving = false;
  let drawn = '';
  const paint = ([sessions, running, runs, pending, upcoming]) => {
    const active = ownRuns(running);
    const talking = sessions.filter((s) => s.generating);
    const chats = sessions.filter((s) => !s.generating).slice(0, 4);
    const ended = ownRuns(runs).filter((run) => !ACTIVE_RUN.includes(run.status)).slice(0, 4);
    const now = active.length + talking.length;
    moving = Boolean(now || pending.length);
    const html = `
      ${pending.length ? card({ cls: 'attention', title: 'Needs you', icon: 'approval',
        actions: `<span class="badge right">${pending.length}</span>`, body: pending.map(approvalRowHtml).join('') }) : ''}
      ${now || upcoming.length || !fresh ? `<div class="page-cols">
        ${card({ title: 'Running now', actions: `${now ? `<span class="badge">${now}</span>` : ''}<a class="right tiny" href="#/runs">All runs</a>`,
          body: now ? active.map((run) => activeRunRow(run, flowsById)).join('') + talking.map((s) => chatRow(s, agentsById)).join('')
            : emptyState('Nothing runs right now', 'Start something above.') })}
        ${card({ title: 'Up next', actions: '<a class="right tiny" href="#/planned">Schedule</a>', body: upcomingHtml(upcoming) })}</div>` : ''}
      ${chats.length || ended.length ? `<div class="page-cols">
        ${card({ title: 'Recent chats', actions: '<a class="right tiny" href="#/sessions">All chats</a>',
          body: chats.length ? chats.map((s) => chatRow(s, agentsById)).join('') : emptyState('No chats yet', 'Ask an agent above.') })}
        ${card({ title: 'Recent runs', actions: '<a class="right tiny" href="#/runs">All runs</a>',
          body: ended.length ? ended.map((run) => endedRunRow(run, flowsById)).join('')
            : emptyState('No finished runs yet', 'A flow is a set of steps you can run again and again.') })}</div>` : ''}`;
    if (drawn === html) return;             // nothing new: leave the page alone
    drawn = html;
    area.innerHTML = html.trim();
    wireApprovals(area, () => refresh(true));
    wireWhy(area);
  };
  // Only what moves is drawn again: the box above keeps what is typed and picked.
  const next = () => {
    clearTimeout(timer);
    if (!ctx.stale) timer = setTimeout(() => refresh(), moving ? SOON : LATER);
  };
  async function refresh(now = false) {
    if (ctx.stale) return;
    // Never under a keyboard focus, an open window, or for nobody.
    const busy = document.hidden || area.querySelector(':focus-visible') || document.querySelector('#modal-root .overlay');
    if (now || !busy) {
      try {
        const data = await live();
        if (ctx.stale) return;
        paint(data);
      } catch { /* offline for a moment: what is shown stays */ }
    }
    next();
  }
  paint(first);
  next();
}

/** Scroll to a card of Settings once the page is there, unfolded. */
function showCard(selector, tries = 60) {
  const target = document.querySelector(selector);
  if (target) {
    if (target.classList.contains('is-collapsed')) target.querySelector('.settings-card-head')?.click();
    target.scrollIntoView({ block: 'start', behavior: 'smooth' });
  } else if (tries > 0) setTimeout(() => showCard(selector, tries - 1), 80);
}
