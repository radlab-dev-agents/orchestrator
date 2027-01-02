// What each tile of the Dashboard shows, and the window with its options. A tile asks for
// its data with `need(url)`: within one refresh the same address is fetched only once.
import { api } from './api.js';
import { approvalRowHtml, wireApprovals } from './approvals.js';
import { loadHelper } from './helper.js';
import { getPins, inSight, markGroupOf, markHref, openMarked, pinnedFirst } from './marks.js';
import { md } from './md.js';
import { startBoxHtml, wireStartBox } from './start-box.js';
import { emptyState, esc, fmtTime, formRow, icon, modal, money, statusBadge, toast } from './ui.js';
import { runFlowModal } from './views/flows.js';
import { barChart } from './views/stats.js';
import {
  ACTIVE_RUN, activeRunRow, chatRow, endedRunRow, ownRuns, scoped, upcomingHtml, wireWhy,
} from './work-rows.js';

const ROWS = 5;
const METRICS = { turns: 'Answers', tokens_out: 'Tokens out', cost_usd: 'Cost' };
const byId = (rows) => Object.fromEntries(rows.map((row) => [row.id, row]));
const big = (value, sub) => `<div class="tile-big">${value}</div><div class="tiny muted">${sub}</div>`;
const dayAgo = (n) => new Date(Date.now() - n * 86400000).toISOString().slice(0, 10);
const chooseFirst = (title, hint) => `<div class="empty"><b>${title}</b><span>${hint}</span>
  <button type="button" class="btn small" data-tile-options>Choose</button></div>`;

/** Every request a tile makes, for the project in view. */
const urls = (projectId) => {
  const at = (url) => scoped(url, projectId);
  return {
    agents: at('/api/agents'), flows: at('/api/flows'), projects: '/api/projects',
    pending: at('/api/approvals/pending'), upcoming: at(`/api/upcoming?limit=${ROWS}`),
    running: at('/api/flow-runs?archived=false&progress=true&limit=30&status=pending&status=running&status=waiting'),
    runs: at('/api/flow-runs?archived=false&limit=30'),
    flowRuns: (id) => `/api/flow-runs?archived=false&limit=4&progress=true&flow_id=${encodeURIComponent(id)}`,
    chats: at('/api/sessions?archived=false&origin=chat&limit=30'),
    agentChats: (id) => at(`/api/sessions?archived=false&origin=chat&limit=${ROWS}&agent_id=${encodeURIComponent(id)}`),
    stats: (days) => at(`/api/stats/overview?from=${dayAgo(days - 1)}`),
  };
};

/** The body of each kind: `(tile, env) => html`, `env` = {need, url, projectId, width}. */
const BODY = {
  async needs(_tile, { need, url }) {
    const rows = await need(url.pending);
    return rows.length ? rows.map(approvalRowHtml).join('') : emptyState('Nothing waits for you', 'Approvals and questions of agents show up here.');
  },
  async running(_tile, { need, url }) {
    const [runs, flows, chats, agents] = await Promise.all([need(url.running), need(url.flows), need(url.chats), need(url.agents)]);
    const rows = [...ownRuns(runs).map((run) => activeRunRow(run, byId(flows))),
      ...chats.filter((s) => s.generating).map((s) => chatRow(s, byId(agents)))];
    return rows.join('') || emptyState('Nothing runs right now', 'Running flows and chats show up here.');
  },
  async upcoming(_tile, { need, url }) { return upcomingHtml(await need(url.upcoming)); },
  async cost(_tile, { need }) {
    const { month_spent: spent, month_limit: limit } = await need('/api/system/budgets');
    const part = limit ? Math.min(100, (spent / limit) * 100) : 0;
    return `${big(money(spent), limit ? `of ${money(limit)}, all projects` : 'all projects, no limit set')}
      ${limit ? `<div class="tile-meter${part >= 90 ? ' full' : ''}" role="img" aria-label="${Math.round(part)}% of the limit"><i style="width:${part}%"></i></div>` : ''}`;
  },
  async start(tile, { need, url }) {
    const flows = pinnedFirst(inSight(await need(url.flows)));
    const picked = tile.options.flows?.length ? tile.options.flows.map((id) => flows.find((f) => f.id === id)).filter(Boolean) : flows.slice(0, 4);
    if (!picked.length) return emptyState('No flows here', 'Flows you can run show up here.');
    return `<div class="tile-buttons">${picked.map((f) => `<button type="button" class="btn" data-run-flow="${esc(f.id)}">${icon('play', 12)} <span class="truncate">${esc(f.name)}</span></button>`).join('')}</div>`;
  },
  async box(_tile, { need, url, projectId }) {
    const [agents, projects, flows] = await Promise.all([need(url.agents), need(url.projects), need(url.flows), loadHelper()]);
    return { box: { agents: pinnedFirst(inSight(agents)), projects: inSight(projects), flows: pinnedFirst(inSight(flows)), projectId } };
  },
  async flow(tile, { need, url }) {
    const flow = (await need(url.flows)).find((f) => f.id === tile.options.flow);
    if (!flow) return chooseFirst(tile.options.flow ? 'This flow is not here' : 'Which flow?', 'Its last runs and the Run button.');
    const runs = await need(url.flowRuns(flow.id));
    const flows = { [flow.id]: flow };
    return `<div class="row mb-8"><a href="#/flows/${esc(flow.id)}" class="truncate"><b>${esc(flow.name)}</b></a>
        <button type="button" class="btn small primary right" data-run-flow="${esc(flow.id)}">${icon('play', 12)} Run</button></div>
      ${runs.map((run) => (ACTIVE_RUN.includes(run.status) ? activeRunRow(run, flows) : `<a class="line-row" href="#/runs/${esc(run.id)}">
        <span class="line-main tiny">${fmtTime(run.started_at || run.created_at)}</span>${statusBadge(run.status)}</a>`)).join('')
        || '<span class="tiny faint">never run</span>'}`;
  },
  async runs(_tile, { need, url }) {
    const [runs, flows] = await Promise.all([need(url.runs), need(url.flows), loadHelper()]);
    return ownRuns(runs).filter((run) => !ACTIVE_RUN.includes(run.status)).slice(0, ROWS)
      .map((run) => endedRunRow(run, byId(flows))).join('') || emptyState('No finished runs yet', 'Runs that ended show up here.');
  },
  async chats(tile, { need, url }) {
    const agents = byId(await need(url.agents));
    const rows = await need(tile.options.agent ? url.agentChats(tile.options.agent) : url.chats);
    return rows.slice(0, ROWS).map((s) => chatRow(s, agents)).join('') || emptyState('No chats yet', 'Chats with agents show up here.');
  },
  async agents(_tile, { need, url }) {
    const agents = pinnedFirst(inSight(await need(url.agents))).slice(0, 6);
    return agents.length ? `<div class="tile-buttons">${agents.map((a) => `<button type="button" class="btn" data-new-chat="${esc(a.id)}"
      title="New chat with ${esc(a.name)}">${esc(a.emoji || '')} <span class="truncate">${esc(a.name)}</span></button>`).join('')}</div>`
      : emptyState('No agents yet', 'Create one in Library → Agents.');
  },
  async pinned() {
    const rows = (await getPins({ fresh: true })).slice(0, ROWS);
    return rows.map((row) => {
      const inner = `<span class="line-ico">${row.emoji ? esc(row.emoji) : icon(markGroupOf(row.entity_type)?.icon || 'pin', 14)}</span>
        <span class="line-main"><b>${esc(row.title || '—')}</b><span class="faint tiny">${esc([markGroupOf(row.entity_type)?.label, row.sub].filter(Boolean).join(' · '))}</span></span>`;
      const href = markHref(row);
      return href ? `<a class="line-row" href="${esc(href)}">${inner}</a>`
        : `<button type="button" class="line-row line-btn" data-open-type="${esc(row.entity_type)}" data-open-id="${esc(row.id)}">${inner}</button>`;
    }).join('') || emptyState('Nothing pinned yet', 'Click the pin of a chat, a flow or anything else.');
  },
  async activity(tile, { need, url, width }) {
    const metric = METRICS[tile.options.metric] ? tile.options.metric : 'turns';
    const days = Number(tile.options.days) || 14;
    const { daily } = await need(url.stats(days));
    if (!daily.some((d) => d[metric])) return emptyState('Nothing to draw yet', `No ${METRICS[metric].toLowerCase()} in the last ${days} days.`);
    const total = daily.reduce((sum, d) => sum + (d[metric] || 0), 0);
    return `<div class="tiny muted mb-4">${METRICS[metric]}, last ${days} days: <b>${metric === 'cost_usd' ? money(total) : total.toLocaleString('en-US')}</b></div>
      ${barChart(daily, metric, width, { from: dayAgo(days - 1), to: dayAgo(0) }, 170)}`;
  },
  async success(_tile, { need, url }) {
    const { flow_runs: runs } = await need(url.stats(30));
    const ended = runs.succeeded + runs.failed;
    return ended ? big(`${Math.round(runs.success_rate * 100)}%`, `${runs.succeeded} of ${ended} ended well`)
      : emptyState('No finished runs', 'In the last 30 days.');
  },
  async by_agent(_tile, { need, url }) {
    const { by_agent: rows } = await need(url.stats(30));
    const paid = rows.filter((a) => a.cost_usd > 0).sort((a, b) => b.cost_usd - a.cost_usd).slice(0, ROWS);
    return paid.length ? paid.map((a) => `<div class="tile-bar"><span class="truncate">${esc(a.emoji || '')} ${esc(a.name)}</span>
      <span class="tile-track"><i style="width:${(a.cost_usd / paid[0].cost_usd) * 100}%"></i></span><span>${money(a.cost_usd)}</span></div>`).join('')
      : emptyState('No cost so far', 'In the last 30 days.');
  },
  async machines(_tile, { need }) {
    const [info, machines] = await Promise.all([need('/api/system'), need('/api/runners?archived=false')]);
    const row = (on, name, sub) => `<div class="line-row"><span class="line-ico"><span class="live-dot${on ? ' ok' : ''}"></span></span>
      <span class="line-main"><b>${esc(name)}</b><span class="faint tiny">${sub}</span></span></div>`;
    return row(true, 'This computer', `up to ${info.limits.max_agents} agent${info.limits.max_agents === 1 ? '' : 's'} at once`)
      + machines.map((m) => row(m.online, m.name, m.online ? `${m.busy} of ${m.max_concurrency} places taken` : esc(m.status))).join('');
  },
  async note(tile) {
    return tile.options.text ? `<div class="body-text tile-note">${md(tile.options.text)}</div>` : chooseFirst('An empty note', 'Your own text, links and lists.');
  },
};

/** What `need` and the addresses are for one refresh. */
export function tileEnv(projectId) {
  const asked = new Map();
  const need = (url) => {
    if (!asked.has(url)) asked.set(url, api.get(url));
    return asked.get(url);
  };
  return { need, url: urls(projectId), projectId };
}

export const tileBody = (tile, env) => BODY[tile.type](tile, env);

/** The name on a tile; some are named by what is picked in them. */
export function tileTitle(tile, kind) {
  return (tile.type === 'note' && tile.options.title) || (tile.type === 'chats' && tile.options.agent_name && `Chats with ${tile.options.agent_name}`) || kind.label;
}

/** Put a body into its tile and wire it. The same content twice is left alone. */
export function showBody(el, content, { ctx, env, refresh }) {
  const html = content.box ? startBoxHtml(content.box, { title: false }) : content;
  if (el.drawnHtml === html) return;
  if (content.box && el.querySelector('#start')) return;      // never under somebody typing
  el.drawnHtml = html;
  el.innerHTML = html;
  if (content.box) { wireStartBox(el, content.box, ctx); return; }
  wireApprovals(el, refresh);
  wireWhy(el);
  el.querySelectorAll('[data-run-flow]').forEach((btn) => {
    btn.onclick = async () => runFlowModal(btn.dataset.runFlow, await env.need(env.url.flows), ctx);
  });
  el.querySelectorAll('[data-open-id]').forEach((btn) => {
    btn.onclick = () => openMarked({ entity_type: btn.dataset.openType, id: btn.dataset.openId });
  });
  el.querySelectorAll('[data-new-chat]').forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        const agent = (await env.need(env.url.agents)).find((a) => a.id === btn.dataset.newChat);
        const session = await api.post('/api/sessions', { agent_id: agent.id, title: 'New chat',
          project_id: agent.project_id || env.projectId || null });
        ctx.navigate(`#/sessions/${session.id}`);
      } catch (err) {
        toast(err.message || 'Could not start the chat', 'err');
        btn.disabled = false;
      }
    };
  });
}

// --- options ----------------------------------------------------------------------------
const select = (id, rows, value) => `<select id="${id}">${rows.map(([key, label]) => `<option value="${esc(key)}"${
  String(key) === String(value ?? '') ? ' selected' : ''}>${esc(label)}</option>`).join('')}</select>`;

const OPTIONS = {
  start: {
    form: (o, { flows }) => `<div class="field"><span class="lbl">Flows</span><div class="tile-pick">${flows.map((f) => `<label class="row gap-8">
      <input type="checkbox" class="w-auto" value="${esc(f.id)}"${o.flows?.includes(f.id) ? ' checked' : ''}> ${esc(f.name)}</label>`).join('') || '<span class="tiny faint">No flows yet</span>'}</div>
      <span class="hint">None picked: the pinned ones come first, four in all.</span></div>`,
    read: (root) => ({ flows: [...root.querySelectorAll('.tile-pick input:checked')].map((el) => el.value) }),
  },
  flow: {
    form: (o, { flows }) => formRow({ label: 'Flow', control: select('o-flow', flows.map((f) => [f.id, f.name]), o.flow) }),
    read: (root) => ({ flow: root.querySelector('#o-flow').value }),
  },
  chats: {
    form: (o, { agents }) => formRow({ label: 'Chats of', control: select('o-agent', [['', 'All agents'], ...agents.map((a) => [a.id, a.name])], o.agent) }),
    read: (root, { agents }) => {
      const agent = agents.find((a) => a.id === root.querySelector('#o-agent').value);
      return agent ? { agent: agent.id, agent_name: agent.name } : {};
    },
  },
  activity: {
    form: (o) => formRow({ label: 'What', control: select('o-metric', Object.entries(METRICS), o.metric || 'turns') })
      + formRow({ label: 'Days', control: select('o-days', [[7, '7'], [14, '14'], [30, '30']], o.days || 14) }),
    read: (root) => ({ metric: root.querySelector('#o-metric').value, days: Number(root.querySelector('#o-days').value) }),
  },
  note: {
    form: (o) => formRow({ label: 'Title', control: `<input type="text" id="o-title" maxlength="80" value="${esc(o.title || '')}">` })
      + formRow({ label: 'Text', hint: 'Markdown: **bold**, lists, [links](https://…).', control: `<textarea id="o-text" rows="8" maxlength="4000">${esc(o.text || '')}</textarea>` }),
    read: (root) => ({ title: root.querySelector('#o-title').value.trim(), text: root.querySelector('#o-text').value.trim() }),
  },
};

/** The window with the options of a tile; `save(options)` gets the new ones. */
export async function openTileOptions(tile, kind, projectId, save) {
  let known = { flows: [], agents: [] };
  try {
    if (tile.type === 'start' || tile.type === 'flow') known.flows = pinnedFirst(inSight(await api.get(scoped('/api/flows', projectId))));
    if (tile.type === 'chats') known = { ...known, agents: inSight(await api.get(scoped('/api/agents', projectId)), tile.options.agent) };
  } catch (err) { toast(err.message || 'Could not load the choices', 'err'); return; }
  const { form, read } = OPTIONS[tile.type];
  modal({
    title: kind.label, body: form(tile.options, known),
    actions: [{ label: 'Cancel', kind: 'ghost' },
      { label: 'Save', kind: 'primary', onClick: (root) => save(read(root, known)) }],
  });
}
