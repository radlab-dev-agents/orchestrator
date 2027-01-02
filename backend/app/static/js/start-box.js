// "What do you want to do?" — one box with three ways to start: ask an agent, have a flow
// drafted from a description, or run a flow that is already there. Home opens with it and
// the Dashboard can hold it as a tile (one per page: the ids are fixed).
import { api } from './api.js';
import { helperFeature, helperStream, showWorking } from './helper.js';
import { esc, fmtTime, icon, statusBadge, toast } from './ui.js';
import { EFFORT_LEVELS } from './views/effort.js';
import { runFlowModal } from './views/flows.js';
import { scoped } from './work-rows.js';

const LAST_AGENT = 'orch_home_agent';
const LAST_MODE = 'orch_home_mode';
const LAST_FLOW = 'orch_home_flow';
const LAST_EFFORT = 'orch_home_effort';
const STEP_ICON = { agent: 'agent', approval: 'approval', script: 'script', subflow: 'subflow',
  foreach: 'repeat', decision: 'decision', pull_request: 'pull' };
const SHOWN_STEPS = 6;
const SHOWN_FLOWS = 5;
const HELPS = [['rewrite', 'Rewrite', 'Rewriting…'], ['expand', 'Add details', 'Adding details…'],
  ['translate', 'Translate PL ↔ EN', 'Translating…']];

export const MODES = [
  { key: 'ask', label: 'Ask an agent', icon: 'chat', button: 'Start',
    placeholder: 'e.g. Find out why the login test fails and fix it' },
  { key: 'draft', label: 'Draft a flow', icon: 'sparkles', button: 'Draft the flow',
    placeholder: 'e.g. Find bugs, show me the list, fix the ones I approve side by side, then open a pull request' },
  { key: 'run', label: 'Run a flow', icon: 'play', button: 'Run…' },
];

const EXAMPLES = {
  ask: [
    ['Fix a failing test', 'Find out why the tests fail and fix the cause, not the test.'],
    ['Explain this project', 'Explain what this project does, how it is built and where to start reading. Do not change anything.'],
    ['Review my changes', 'Review my changes that are not committed yet. List real problems first, each with its file and line. Do not change anything.'],
  ],
  draft: [
    ['Plan, approve, build, test', 'Plan the change described in the input "task", wait for my approval of the plan, build it, run the tests, and go back to fixing while they fail.'],
    ['Fix bugs side by side', 'Find bugs in the project and list them, wait for my approval, fix them side by side with one agent per bug, check the fixes together and open a pull request.'],
    ['Report of the week', 'Collect the commits of the last 7 days with a script, then have an agent write a short summary for people who do not read code.'],
  ],
};

let typed = '';                     // survives the page being drawn again

function remembered(key) {
  try { return localStorage.getItem(key) || ''; } catch { return ''; }
}
function remember(key, value) {
  try { localStorage.setItem(key, value); } catch { /* not remembered, still works */ }
}

/** The way it was used last; somebody new starts with what the app is for. */
export const startMode = () => (MODES.some((m) => m.key === remembered(LAST_MODE)) ? remembered(LAST_MODE) : 'draft');

// --- the picture on the right -----------------------------------------------------------
function sketch(nodes, edges, label) {
  const at = Object.fromEntries(nodes.map((n) => [n[0], n]));
  const W = 112; const H = 34;
  const line = ([a, b]) => {
    const [, x1, y1] = at[a]; const [, x2, y2] = at[b];
    const from = x1 + W; const to = x2 - 5; const mid = (from + to) / 2;
    return `<path class="sk-line" d="M${from} ${y1 + H / 2}C${mid} ${y1 + H / 2} ${mid} ${y2 + H / 2} ${to} ${y2 + H / 2}"/>
      <path class="sk-head" d="M${to - 1} ${y2 + H / 2 - 3.5}l6 3.5-6 3.5z"/>`;
  };
  const width = Math.max(...nodes.map((n) => n[1])) + W + 2;
  const height = Math.max(...nodes.map((n) => n[2])) + H + 2;
  return `<svg class="sketch" viewBox="-1 -1 ${width + 1} ${height + 1}" style="max-width:${width}px" role="img" aria-label="${esc(label)}">
    ${edges.map(line).join('')}
    ${nodes.map(([, x, y, ico, text]) => `<g transform="translate(${x} ${y})"><rect width="${W}" height="${H}" rx="6"/>
      <g transform="translate(9 10)">${icon(ico, 14)}</g><text x="29" y="21">${esc(text)}</text></g>`).join('')}</svg>`;
}

const PICTURES = {
  ask: () => `<b>One agent, one task, in a chat.</b>
    ${sketch([['a', 0, 0, 'chat', 'Your task'], ['b', 138, 0, 'agent', 'Agent works'], ['c', 276, 0, 'eye', 'You review']],
    [['a', 'b'], ['b', 'c']], 'Your task, then the agent works, then you review')}
    <span class="tiny muted">You watch it work and talk to it. In its own copy of the project your files stay untouched until you merge.</span>`,
  draft: () => `<b>Describe it. Get a flow like this, check it, run it.</b>
    ${sketch([['a', 0, 52, 'agent', 'Find bugs'], ['b', 138, 52, 'approval', 'You approve'], ['c', 276, 0, 'agent', 'Fix: login'],
    ['d', 276, 52, 'agent', 'Fix: search'], ['e', 276, 104, 'agent', 'Fix: export'], ['f', 414, 52, 'pull', 'Pull request']],
    [['a', 'b'], ['b', 'c'], ['b', 'd'], ['b', 'e'], ['c', 'f'], ['d', 'f'], ['e', 'f']],
    'Example: an agent finds bugs, you approve, three agents fix them side by side, a pull request opens')}
    <span class="tiny muted">Agents, scripts, approvals and conditions. Nothing is saved or run before you say so.</span>`,
  run: (flow) => {
    const steps = (flow?.graph?.nodes || []).filter((n) => n.kind !== 'note');
    if (!flow) return '<b>A flow is a set of steps you can run again and again.</b>';
    return `<b>${esc(flow.name)}</b>${flow.description ? `<span class="tiny muted start-about">${esc(flow.description)}</span>` : ''}
      <div class="gallery-steps">${steps.slice(0, SHOWN_STEPS).map((n) => `<span class="chip">${icon(STEP_ICON[n.kind || 'agent'] || 'agent', 12)} <span class="chip-lbl">${esc(n.label || n.key)}</span></span>`).join('')}
        ${steps.length > SHOWN_STEPS ? `<span class="tiny faint">and ${steps.length - SHOWN_STEPS} more</span>` : ''}</div>`;
  },
};

// --- the box ----------------------------------------------------------------------------
const option = (value, label, on = false) => `<option value="${esc(value)}"${on ? ' selected' : ''}>${esc(label)}</option>`;

/** `data` = {agents, projects, flows, projectId}: what can be picked, pinned first. */
export function startBoxHtml({ agents, projects, flows, projectId }, { title = true } = {}) {
  const chosen = agents.find((a) => a.id === remembered(LAST_AGENT)) || agents[0];
  const own = projects.find((p) => p.id === projectId);
  const helper = HELPS.filter(([key]) => helperFeature(key));
  return `<form class="card start" id="start"><div class="start-main">
      ${title ? '<h2>What do you want to do?</h2>' : ''}
      <div class="seg start-modes" role="group" aria-label="How to start">${MODES.map((m) => `
        <button type="button" class="seg-btn" data-start-mode="${m.key}">${icon(m.icon, 13)} ${m.label}</button>`).join('')}</div>
      <div data-for="ask draft">
        <textarea id="start-text" rows="3" aria-label="Task">${esc(typed)}</textarea>
        ${helper.length ? `<div class="row wrap gap-6 start-helper">
          <span class="tiny muted">${icon('sparkles', 12)} Helper</span>
          ${helper.map(([key, label]) => `<button type="button" class="chip" data-helper="${key}">${label}</button>`).join('')}
          <button type="button" class="btn tiny ghost" data-helper-undo hidden>Undo</button>
          <span class="row gap-6 tiny" data-helper-works role="status" hidden></span>
          <button type="button" class="btn tiny" data-helper-stop hidden>Stop</button></div>` : ''}
      </div>
      <div class="start-flows" data-for="run">
        ${flows.length > SHOWN_FLOWS ? '<input type="search" id="start-find" placeholder="Find a flow…" aria-label="Find a flow">' : ''}
        <div id="start-flow-list">${flows.length ? '' : '<p class="tiny muted">No flows yet. Draft one, or take a <a href="#/gallery">ready-made one</a>.</p>'}</div>
      </div>
      <div class="row wrap">
        <select id="start-agent" aria-label="Agent" data-for="ask draft" ${agents.length ? '' : 'disabled'}>
          ${agents.length ? agents.map((a) => option(a.id, `${a.emoji || ''} ${a.name}`.trim(), a.id === chosen?.id)).join('') : option('', 'No agents yet')}</select>
        ${projectId ? '' : `<select id="start-project" aria-label="Project" data-for="ask">
          ${projects.map((p) => option(p.id, `in ${p.name}`)).join('')}${option('', 'without a project')}</select>`}
        <select id="start-scope" aria-label="The flow is for" data-for="draft">
          ${(own ? [own] : projectId ? [] : projects).map((p) => option(p.id, `for ${p.name}`)).join('')}${option('', 'for every project')}</select>
        <select id="start-effort" aria-label="Effort of the flow" title="How hard the agents of this flow think" data-for="draft">
          ${option('', 'default effort')}${EFFORT_LEVELS.map((level) => option(level, `effort: ${level}`, level === remembered(LAST_EFFORT))).join('')}</select>
        <a class="tiny" href="#/flows" data-for="run">All flows</a>
        <button type="submit" class="btn primary right"></button>
      </div>
      ${Object.entries(EXAMPLES).map(([mode, list]) => `<div class="row wrap gap-6 start-examples" data-for="${mode}">
        <span class="tiny faint">Try:</span>${list.map(([label], i) => `<button type="button" class="chip" data-example="${i}">${label}</button>`).join('')}</div>`).join('')}
    </div><div class="start-side" data-picture></div></form>`;
}

export function wireStartBox(root, { agents, projects, flows, projectId }, ctx) {
  const form = root.querySelector('#start');
  const text = form.querySelector('#start-text');
  const submit = form.querySelector('[type=submit]');
  let flowId = flows.some((f) => f.id === remembered(LAST_FLOW)) ? remembered(LAST_FLOW) : flows[0]?.id;
  let lastRuns = null;              // flow -> its newest run, asked for when the list is first seen
  let mode = startMode();
  let busy = false;

  const paint = () => {
    const now = MODES.find((m) => m.key === mode);
    form.querySelectorAll('[data-start-mode]').forEach((btn) => {
      btn.classList.toggle('on', btn.dataset.startMode === mode);
      btn.setAttribute('aria-pressed', String(btn.dataset.startMode === mode));
    });
    form.querySelectorAll('[data-for]').forEach((el) => { el.hidden = !el.dataset.for.split(' ').includes(mode); });
    submit.textContent = now.button;
    submit.disabled = busy || !(mode === 'run' ? flows.length : agents.length);
    if (now.placeholder) text.placeholder = now.placeholder;
    form.querySelector('[data-picture]').innerHTML = PICTURES[mode](flows.find((f) => f.id === flowId));
    if (mode === 'run') paintFlows();
  };

  // --- which flow to run: pinned ones, then the ones used last ---
  const find = form.querySelector('#start-find');
  const paintFlows = () => {
    if (!flows.length) return;
    if (!lastRuns) {
      lastRuns = {};
      api.get(scoped('/api/flow-runs?archived=false&latest=true', projectId)).then((runs) => {
        lastRuns = Object.fromEntries(runs.map((run) => [run.flow_id, run]));
        if (form.isConnected && mode === 'run') paintFlows();
      }).catch(() => { /* the flows are there, only not when they ran */ });
    }
    const when = (flow) => lastRuns[flow.id]?.created_at || '';
    const words = (find?.value || '').trim().toLowerCase();
    const found = flows.filter((f) => !words || `${f.name} ${f.description || ''}`.toLowerCase().includes(words))
      .sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) || when(b).localeCompare(when(a)));
    const shown = found.slice(0, SHOWN_FLOWS);
    const chosen = found.find((f) => f.id === flowId);
    if (chosen && !shown.includes(chosen)) shown.splice(-1, 1, chosen);
    form.querySelector('#start-flow-list').innerHTML = shown.map((flow) => {
      const run = lastRuns[flow.id];
      return `<button type="button" class="line-row flow-pick${flow.id === flowId ? ' on' : ''}" data-pick-flow="${esc(flow.id)}" aria-pressed="${flow.id === flowId}">
        <span class="line-ico">${icon(flow.pinned ? 'pin' : 'flow', 14)}</span>
        <span class="line-main"><b>${esc(flow.name)}</b><span class="faint tiny">${run ? `last run ${fmtTime(run.started_at || run.created_at)}` : 'not run yet'}</span></span>
        ${run ? statusBadge(run.status) : ''}</button>`;
    }).join('') || '<p class="tiny muted">No flow with these words.</p>';
    form.querySelectorAll('[data-pick-flow]').forEach((btn) => {
      btn.onclick = () => {
        pickFlow(btn.dataset.pickFlow);
        form.querySelector(`[data-pick-flow="${CSS.escape(flowId)}"]`)?.focus();
      };
    });
    submit.disabled = busy || !found.length;
  };
  const pickFlow = (id) => { flowId = id; remember(LAST_FLOW, id); paint(); };
  if (find) {
    find.oninput = () => {
      const words = find.value.trim().toLowerCase();
      const fits = (f) => `${f.name} ${f.description || ''}`.toLowerCase().includes(words);
      const now = flows.find((f) => f.id === flowId);
      const next = words && !(now && fits(now)) ? flows.find(fits) : now;
      if (next) flowId = next.id;
      paint();
    };
  }
  form.querySelectorAll('[data-start-mode]').forEach((btn) => {
    btn.onclick = () => { mode = btn.dataset.startMode; remember(LAST_MODE, mode); paint(); };
  });
  text.oninput = () => { typed = text.value; };
  text.onkeydown = (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      if (!submit.disabled) form.requestSubmit();
    }
  };
  form.querySelectorAll('[data-example]').forEach((btn) => {
    btn.onclick = () => {
      text.value = EXAMPLES[mode][btn.dataset.example][1];
      text.oninput();
      text.focus();
    };
  });
  paint();

  // --- the Helper works on what is typed ---
  const undo = form.querySelector('[data-helper-undo]');
  const works = form.querySelector('[data-helper-works]');
  const stop = form.querySelector('[data-helper-stop]');
  const helps = form.querySelectorAll('[data-helper]');
  let before = '';
  const put = (value) => { text.value = value; text.oninput(); };
  // While it works its buttons give way to what it does, for how long, and Stop.
  const atWork = (on) => {
    busy = on;
    text.readOnly = on;
    helps.forEach((btn) => { btn.hidden = on; });
    works.hidden = !on;
    stop.hidden = !on;
    paint();
  };
  helps.forEach((btn) => {
    btn.onclick = async () => {
      if (busy) return;
      if (!text.value.trim()) { toast('Type something first', 'err'); text.focus(); return; }
      before = text.value;
      undo.hidden = true;
      const control = new AbortController();
      stop.onclick = () => control.abort();
      atWork(true);
      const work = showWorking(() => works, HELPS.find(([key]) => key === btn.dataset.helper)[2]);
      let out = '';
      try {
        await helperStream(btn.dataset.helper, { text: before }, (delta) => { out += delta; text.value = out; },
          null, control.signal);
        if (!out.trim()) throw new Error('The Helper gave no answer');
        if (text.isConnected) {          // else drawn again meanwhile, with the text as it was typed
          put(out.trim());
          undo.hidden = false;
        }
      } catch (err) {
        if (text.isConnected) {
          put(before);
          if (!control.signal.aborted) toast(err.message || 'Helper failed', 'err');
        }
      }
      work.stop();
      atWork(false);
    };
  });
  if (undo) undo.onclick = () => { put(before); undo.hidden = true; text.focus(); };

  // --- start ---
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (busy) return;
    if (mode === 'run') {
      if (flowId) { remember(LAST_FLOW, flowId); runFlowModal(flowId, flows, ctx); }
      return;
    }
    const prompt = text.value.trim();
    if (!prompt) { text.focus(); return; }
    const agent = agents.find((a) => a.id === form.querySelector('#start-agent').value);
    const scope = form.querySelector('#start-scope').value;
    // A flow for every project is drafted in the project in view, if there is one.
    const target = projectId || (mode === 'draft' ? scope : form.querySelector('#start-project').value);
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
    busy = true;
    paint();
    try {
      const session = await api.post('/api/sessions', {
        agent_id: agent.id, title: prompt.split('\n')[0].slice(0, 60),
        isolate_worktree: agent.isolate_worktree !== false, working_dir: cwd, project_id: target || null,
      });
      const effort = form.querySelector('#start-effort').value;
      const draft = mode === 'draft' && { flow_builder: true, draft_effort: effort, draft_scope: scope ? 'project' : 'global',
        ...(scope ? { draft_project_id: scope } : {}) };
      // The chat opens the way it was started: with Draft flow on, for the same project.
      if (draft) {
        remember(`orch_flowdraft_${session.id}`,
          JSON.stringify({ on: true, scope: draft.draft_scope, projectId: scope || null, effort }));
        remember(LAST_EFFORT, effort);
      }
      await api.post(`/api/sessions/${session.id}/turns`, { prompt, ...(draft || {}) });
      typed = '';
      remember(LAST_AGENT, agent.id);
      ctx.navigate(`#/sessions/${session.id}`);
    } catch (err) {
      toast(err.message || 'Could not start the chat', 'err');
      busy = false;
      paint();
    }
  };
}
