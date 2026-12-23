import { api } from '../api.js';
import { esc, icon, money, toast } from '../ui.js';
import { getProjects } from '../context.js';

// The Analytics view — cost, token and reliability roll-ups.
// Read-only: it only GETs /api/stats/overview and draws. No chart library —
// the trend chart is hand-built SVG so the app stays dependency-free.

// State survives re-renders (a refresh must not reset the range the user picked).
let state = { range: '30', from: '', to: '', project: '', metric: 'turns' };

// Module-level so both the view and load() can reference it.
// Order matches the toggle: Turns first, Cost last.
const METRICS = [
  ['turns', 'Turns'],
  ['tokens_in', 'Tokens in'],
  ['tokens_out', 'Tokens out'],
  ['cost_usd', 'Cost'],
];

function todayStr() {
  return new Date().toISOString().slice(0, 10);
}
function daysAgoStr(n) {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return d.toISOString().slice(0, 10);
}

function fmtMetric(metric, v) {
  if (metric === 'cost_usd') return money(v);
  if (metric === 'turns') return `${v} turn${v === 1 ? '' : 's'}`;
  return `${(v || 0).toLocaleString()} tok`;
}

// Compact form for the Y-axis tick labels (no units, no decimals).
function fmtTick(metric, v) {
  if (metric === 'cost_usd') return '$' + Number(v || 0).toFixed(2);
  if (metric === 'turns') return String(Math.round(v || 0));
  return Math.round(v || 0).toLocaleString();
}

function fmtSec(s) {
  s = Math.round(Number(s) || 0);
  if (s < 60) return `${s} s`;
  return `${Math.floor(s / 60)} min ${s % 60} s`;
}

function rateBadge(rate) {
  const pct = Math.round((rate || 0) * 100);
  const cls = pct >= 90 ? 'ok' : pct >= 70 ? 'warn' : 'err';
  return `<span class="badge dot ${cls}">${pct}%</span>`;
}

// ---------------------------------------------------------------------------
//  Daily trend — a bare SVG bar chart, no dependencies.
//  Emitted at its real pixel size (no viewBox scaling) so axis labels stay
//  at their CSS font-size instead of growing with the container width.
//  yAxisW leaves room on the left for the Y scale labels (max / mid / 0).
// ---------------------------------------------------------------------------
function barChart(daily, metric, containerW) {
  if (!daily.length) return '<p class="empty">No activity in this range.</p>';
  const H = 160, yAxisW = 44, pad = 6, base = H - 22;
  const W = Math.max(yAxisW + 40, Math.min(containerW || 700, 1400));
  const max = Math.max(1, ...daily.map((d) => d[metric] || 0));
  const bw = (W - yAxisW - pad * 2) / daily.length;
  // Fewer, wider-spaced ticks so full dates (YYYY-MM-DD) never collide.
  const labelEvery = Math.max(1, Math.ceil(daily.length / 4));
  const bars = daily.map((d, i) => {
    const v = d[metric] || 0;
    const h = Math.round((v / max) * (base - pad));
    const x = yAxisW + pad + i * bw;
    const y = base - h;
    return `<rect x="${x.toFixed(1)}" y="${y}" width="${Math.max(1, bw - 2).toFixed(1)}" `
      + `height="${h}" rx="1.5" class="bar"><title>${esc(d.date)} · ${esc(fmtMetric(metric, v))}</title></rect>`;
  }).join('');
  const labels = daily.map((d, i) => {
    if (i % labelEvery !== 0 && i !== daily.length - 1) return '';
    const x = yAxisW + pad + i * bw + bw / 2;
    return `<text x="${x.toFixed(1)}" y="${H - 6}" class="axis" text-anchor="middle">${esc(d.date)}</text>`;
  }).join('');
  const yLabels = [0, max / 2, max].map((val, idx) =>
    `<text x="${yAxisW - 6}" y="${(base - idx * (base - pad) / 2 + 4).toFixed(1)}" class="axis ytick" text-anchor="end">${esc(fmtTick(metric, val))}</text>`
  ).join('');
  return `<svg class="stat-chart" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" `
    + `aria-label="daily ${metric} trend">`
    + `<line x1="${yAxisW}" y1="${pad}" x2="${yAxisW}" y2="${base}" class="axis"/>`
    + `<line x1="${yAxisW}" y1="${base}" x2="${W - pad}" y2="${base}" class="axis"/>`
    + `${yLabels}${bars}${labels}</svg>`;
}

// ---------------------------------------------------------------------------
//  Tables
// ---------------------------------------------------------------------------
function agentTable(rows) {
  if (!rows.length) return '<p class="empty">No agent activity yet.</p>';
  const body = rows.map((a) => `<tr>
    <td><span class="dot" style="background:${esc(a.color || '#888')}"></span> ${esc(a.emoji || '')} ${esc(a.name)}</td>
    <td class="mono tiny">${esc(a.engine)}${a.model ? ':' + esc(a.model) : ''}</td>
    <td class="right">${a.turns}</td>
    <td class="right">${money(a.cost_usd)}</td>
    <td class="right">${(a.tokens_in || 0).toLocaleString()}</td>
    <td class="right">${(a.tokens_out || 0).toLocaleString()}</td>
    <td class="right">${rateBadge(a.success_rate)}</td>
  </tr>`).join('');
  return `<table class="table">
    <thead><tr><th>Agent</th><th>Engine</th><th class="right">Turns</th><th class="right">Cost</th>
      <th class="right">Tok in</th><th class="right">Tok out</th><th class="right">Success</th></tr></thead>
    <tbody>${body}</tbody></table>`;
}

function projectTable(rows) {
  if (!rows.length) return '<p class="empty">No activity yet.</p>';
  const body = rows.map((p) => `<tr>
    <td>${esc(p.name)}</td>
    <td class="right">${p.turns}</td>
    <td class="right">${money(p.cost_usd)}</td>
    <td class="right">${rateBadge(p.success_rate)}</td>
  </tr>`).join('');
  return `<table class="table">
    <thead><tr><th>Project</th><th class="right">Turns</th><th class="right">Cost</th><th class="right">Success</th></tr></thead>
    <tbody>${body}</tbody></table>`;
}

function engineTable(rows) {
  if (!rows.length) return '<p class="empty">No activity yet.</p>';
  const body = rows.map((e) => `<tr>
    <td class="mono">${esc(e.engine)}${e.model ? ':' + esc(e.model) : ''}</td>
    <td class="right">${e.turns}</td>
    <td class="right">${money(e.cost_usd)}</td>
    <td class="right">${(e.tokens_in || 0).toLocaleString()}</td>
    <td class="right">${(e.tokens_out || 0).toLocaleString()}</td>
  </tr>`).join('');
  return `<table class="table">
    <thead><tr><th>Engine</th><th class="right">Turns</th><th class="right">Cost</th>
      <th class="right">Tok in</th><th class="right">Tok out</th></tr></thead>
    <tbody>${body}</tbody></table>`;
}

function kpiCard(label, value, sub) {
  return `<div class="kpi"><div class="kpi-lbl">${esc(label)}</div>
    <div class="kpi-val">${value}</div>${sub ? `<div class="kpi-sub">${sub}</div>` : ''}</div>`;
}

// ---------------------------------------------------------------------------
//  View
// ---------------------------------------------------------------------------
export async function statsView(args, ctx) {
  const projects = getProjects() || [];

  const actions = `
    <label class="mini">Range
      <select id="stat-range">
        <option value="7">7 days</option>
        <option value="30"${state.range === '30' ? ' selected' : ''}>30 days</option>
        <option value="90">90 days</option>
        <option value="custom"${state.range === 'custom' ? ' selected' : ''}>Custom</option>
      </select>
    </label>
    <span id="stat-custom" class="mini"${state.range === 'custom' ? '' : ' hidden'}>
      <input type="date" id="stat-from" value="${esc(state.from)}"> –
      <input type="date" id="stat-to" value="${esc(state.to)}">
      <button class="btn ghost sm" id="stat-apply" title="Apply custom range">${icon('check', 13)} Apply</button>
    </span>
    <label class="mini">Project
      <select id="stat-project">
        <option value="">All projects</option>
        ${projects.map((p) => `<option value="${esc(p.id)}"${state.project === p.id ? ' selected' : ''}>${esc(p.name)}</option>`).join('')}
      </select>
    </label>
    <button class="btn ghost sm" id="stat-refresh" title="Reload">${icon('rerun', 13)} Reload</button>`;
  ctx.setChrome('Analytics', actions);

  // The toolbar lives in the top bar — wire it once, then only re-fetch on change.
  const rangeSel = document.getElementById('stat-range');
  const custom = document.getElementById('stat-custom');
  const projectSel = document.getElementById('stat-project');
  const reload = document.getElementById('stat-refresh');
  if (rangeSel) {
    rangeSel.onchange = () => {
      state.range = rangeSel.value;
      if (state.range === 'custom') {
        custom.hidden = false;
        if (!state.from) state.from = daysAgoStr(30);
        if (!state.to) state.to = todayStr();
      } else {
        custom.hidden = true;
        state.to = todayStr();
        state.from = daysAgoStr(Number(state.range));
      }
      document.getElementById('stat-from').value = state.from;
      document.getElementById('stat-to').value = state.to;
      load(ctx);
    };
  }
  if (projectSel) projectSel.onchange = () => { state.project = projectSel.value; load(ctx); };
  if (reload) reload.onclick = () => load(ctx);
  // Custom range: re-fetch whenever either date changes.
  const fromInput = document.getElementById('stat-from');
  const toInput = document.getElementById('stat-to');
  if (fromInput) fromInput.onchange = () => { state.from = fromInput.value; load(ctx); };
  if (toInput) toInput.onchange = () => { state.to = toInput.value; load(ctx); };
  // Explicit Apply button as a deterministic fallback (some date pickers
  // only commit on blur; this always re-runs the query with current values).
  const applyBtn = document.getElementById('stat-apply');
  if (applyBtn) applyBtn.onclick = () => {
    if (fromInput) state.from = fromInput.value;
    if (toInput) state.to = toInput.value;
    load(ctx);
  };

  if (!state.from) { state.from = daysAgoStr(30); state.to = todayStr(); }
  await load(ctx);
}

async function load(ctx) {
  const params = new URLSearchParams();
  params.set('from', state.from);
  params.set('to', state.to);
  if (state.project) params.set('project_id', state.project);

  ctx.view.innerHTML = '<div class="empty">loading…</div>';
  let data;
  try {
    data = await api.get(`/api/stats/overview?${params.toString()}`);
  } catch (err) {
    if (!ctx.stale) ctx.view.innerHTML = `<div class="notice err">Failed to load analytics: ${esc(err.message)}</div>`;
    return;
  }
  if (ctx.stale) return;

  const t = data.totals || {};
  const fr = data.flow_runs || {};
  const kpis = `<div class="kpi-grid">
    ${kpiCard('Turns', (t.turns || 0).toLocaleString(), `${(t.succeeded || 0)} succeeded`)}
    ${kpiCard('Cost', money(t.cost_usd || 0), 'total spend')}
    ${kpiCard('Tokens', `${(t.tokens_in || 0).toLocaleString()}<span class="tiny faint"> in</span> / ${(t.tokens_out || 0).toLocaleString()}<span class="tiny faint"> out</span>`)}
    ${kpiCard('Success rate', rateBadge(t.success_rate), `${(t.failed || 0)} failed`)}
    ${kpiCard('Avg turn', fmtSec(t.avg_duration_s), 'wall time')}
  </div>`;

  const metricToggle = `<div class="seg" id="stat-metrics">${METRICS.map(([key, label]) =>
    `<button class="seg-btn${state.metric === key ? ' on' : ''}" data-metric="${key}">${esc(label)}</button>`).join('')}</div>`;

  const metricLabel = (METRICS.find((m) => m[0] === state.metric) || [state.metric, state.metric])[1];
  const containerW = (ctx.view && ctx.view.clientWidth) || 700;
  const chartCard = `<section class="card">
    <header class="card-head"><h3>Daily trend · ${esc(metricLabel)}</h3>${metricToggle}</header>
    ${barChart(data.daily || [], state.metric, containerW)}
  </section>`;

  const cols = `<div class="stat-cols">
    <section class="card"><header class="card-head"><h3>By agent</h3></header>${agentTable(data.by_agent || [])}</section>
    <section class="card"><header class="card-head"><h3>By project</h3></header>${projectTable(data.by_project || [])}</section>
    <section class="card"><header class="card-head"><h3>By engine</h3></header>${engineTable(data.by_engine || [])}</section>
  </div>`;

  const flowNote = `<div class="notice tiny">
    Flow runs: <b>${fr.total || 0}</b> total ·
    <b>${(fr.succeeded || 0)}</b> succeeded · <b>${(fr.failed || 0)}</b> failed
    (${Math.round((fr.success_rate || 0) * 100)}% success).
    Turn-based KPIs above include both chat and flow-node turns.</div>`;

  ctx.view.innerHTML = `${kpis}${chartCard}${cols}${flowNote}`;

  const metricBox = document.getElementById('stat-metrics');
  if (metricBox) metricBox.querySelectorAll('[data-metric]').forEach((btn) => {
    btn.onclick = () => { state.metric = btn.dataset.metric; load(ctx); };
  });
}
