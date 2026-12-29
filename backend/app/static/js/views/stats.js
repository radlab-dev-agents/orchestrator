import { api } from '../api.js';
import { esc, icon, money, infoButton } from '../ui.js';
import { getProjects } from '../context.js';

// Read-only roll-ups, with a dependency-free SVG chart.
const state = { range: '30', from: '', to: '', project: '', metric: 'turns' };
let chartObserver;
const METRICS = [
  ['turns', 'Turns'],
  ['tokens_in', 'Tokens in'],
  ['tokens_out', 'Tokens out'],
  ['cost_usd', 'Cost'],
];
const DAY = 86400000;

function todayStr() {
  return new Date().toISOString().slice(0, 10);
}
function daysAgoStr(n) {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - n);
  return d.toISOString().slice(0, 10);
}
function fmtMetric(metric, value) {
  if (metric === 'cost_usd') return money(value);
  const unit = metric === 'turns' ? 'turn' : 'token';
  return `${(value || 0).toLocaleString()} ${unit}${value === 1 ? '' : 's'}`;
}
function fmtTick(metric, value) {
  const number = value.toLocaleString('en-US', {
    notation: 'compact', maximumFractionDigits: metric === 'cost_usd' && value < 0.01 ? 4 : 2,
  });
  return metric === 'cost_usd' ? '$' + number : number;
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
function emptyState(title, detail) {
  return `<div class="stat-empty">${icon('runs', 22)}<b>${esc(title)}</b><span>${esc(detail)}</span></div>`;
}

// Render at the container's actual width so fonts never shrink with a viewBox.
// Grid lines and text have separate classes: text must not inherit a stroke.
function barChart(daily, metric, width, range) {
  if (!daily.length) return emptyState('No activity in this range', 'Try a longer date range or another project.');
  const W = Math.max(280, Math.floor(width)), H = 252;
  const top = 14, base = H - 34, right = 12;
  const max = Math.max(0, ...daily.map((d) => d[metric] || 0));
  const rawStep = (max || 1) / 4;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const niceStep = [1, 2, 2.5, 5, 10].find((n) => n * magnitude >= rawStep) * magnitude;
  const step = metric === 'cost_usd' ? Math.max(0.0001, niceStep) : Math.max(1, Math.ceil(niceStep));
  const tickCount = Math.max(1, Math.ceil(max / step));
  const ceiling = step * tickCount;
  const left = Math.max(42, fmtTick(metric, ceiling).length * 7 + 16);
  const plotW = Math.max(1, W - left - right);
  const start = Date.parse((range?.from || daily[0].date).slice(0, 10));
  const end = Date.parse((range?.to || daily[daily.length - 1].date).slice(0, 10));
  const days = Math.max(1, Math.round((end - start) / DAY) + 1);
  const slot = plotW / days;
  const barW = Math.min(36, Math.max(1, slot * 0.68));
  const grid = Array.from({ length: tickCount + 1 }, (_, i) => {
    const y = base - i / tickCount * (base - top);
    return `<line x1="${left}" y1="${y}" x2="${W - right}" y2="${y}" class="stat-gridline${i === 0 ? ' baseline' : ''}"/>
      <text x="${left - 12}" y="${y + 4}" class="stat-tick" text-anchor="end">${esc(fmtTick(metric, i * step))}</text>`;
  }).join('');
  // Sparse activity keeps its actual position on the calendar axis.
  const bars = daily.map((d) => {
    const value = d[metric] || 0;
    const height = value / ceiling * (base - top);
    const x = left + ((Date.parse(d.date) - start) / DAY + 0.5) * slot - barW / 2;
    return `<rect x="${x.toFixed(2)}" y="${(base - height).toFixed(2)}" width="${barW.toFixed(2)}"
      height="${height.toFixed(2)}" rx="3" class="stat-bar"><title>${esc(d.date)} · ${esc(fmtMetric(metric, value))}</title></rect>`;
  }).join('');
  // A label every whole number of days, counted back from the last one, so the gaps are all
  // the same; a label that would run out of the chart on the left is left out.
  const short = (day) => new Date(start + day * DAY).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
  const LABEL_W = 48;
  const every = Math.max(1, Math.ceil((LABEL_W + 22) / slot));
  const labels = [];
  for (let day = days - 1; day >= 0; day -= every) {
    const x = left + (day + 0.5) * slot;
    if (x < LABEL_W / 2) break;
    // Only a very narrow last column has no room for a centred label.
    const spill = Math.max(0, x + LABEL_W / 2 - W);
    labels.push(`<text x="${(x - spill).toFixed(2)}" y="${H - 9}" class="stat-tick" text-anchor="middle">${short(day)}</text>`);
  }
  return `<svg class="stat-chart" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img"
    aria-label="Daily ${esc(metric)} from ${esc(range?.from?.slice(0, 10) || daily[0].date)} to ${esc(range?.to?.slice(0, 10) || daily[daily.length - 1].date)}">
    ${grid}${bars}${labels.join('')}</svg>`;
}

function agentTable(rows) {
  if (!rows.length) return emptyState('No agent activity yet', 'Agent usage will appear here after a turn runs.');
  const body = rows.map((a) => `<tr>
    <td><span class="stat-agent">${a.emoji ? `<span class="stat-avatar">${esc(a.emoji)}</span>` : icon('agent', 17)}<span>${esc(a.name)}</span></span></td>
    <td><span class="stat-engine">${esc(a.engine)}</span><span class="stat-model mono">${esc(a.model || 'Default model')}</span></td>
    <td class="right">${(a.turns || 0).toLocaleString()}</td>
    <td class="right stat-cost">${money(a.cost_usd)}</td>
    <td class="right">${(a.tokens_in || 0).toLocaleString()}</td>
    <td class="right">${(a.tokens_out || 0).toLocaleString()}</td>
    <td class="right">${rateBadge(a.success_rate)}</td>
  </tr>`).join('');
  return `<table class="table stat-agent-table"><thead><tr><th>Agent</th><th>Engine / model</th>
    <th class="right">Turns</th><th class="right">Cost</th><th class="right">Tokens in</th>
    <th class="right">Tokens out</th><th class="right">Success</th></tr></thead><tbody>${body}</tbody></table>`;
}
function projectTable(rows) {
  if (!rows.length) return emptyState('No project activity yet', 'Project totals will appear here as agents run.');
  return `<table class="table"><thead><tr><th>Project</th><th class="right">Turns</th>
    <th class="right">Cost</th><th class="right">Success</th></tr></thead><tbody>${rows.map((p) => `<tr>
    <td>${esc(p.name)}</td><td class="right">${(p.turns || 0).toLocaleString()}</td>
    <td class="right stat-cost">${money(p.cost_usd)}</td><td class="right">${rateBadge(p.success_rate)}</td>
  </tr>`).join('')}</tbody></table>`;
}
function engineTable(rows) {
  if (!rows.length) return emptyState('No engine activity yet', 'Compare engine and model usage here after a turn runs.');
  return `<table class="table"><thead><tr><th>Engine / model</th><th class="right">Turns</th>
    <th class="right">Cost</th><th class="right">Tokens in</th><th class="right">Tokens out</th></tr></thead>
    <tbody>${rows.map((e) => `<tr><td><span class="stat-engine">${esc(e.engine)}</span>
      <span class="stat-model mono">${esc(e.model || 'Default model')}</span></td>
      <td class="right">${(e.turns || 0).toLocaleString()}</td><td class="right stat-cost">${money(e.cost_usd)}</td>
      <td class="right">${(e.tokens_in || 0).toLocaleString()}</td><td class="right">${(e.tokens_out || 0).toLocaleString()}</td>
    </tr>`).join('')}</tbody></table>`;
}
function tableCard(title, subtitle, glyph, rows, table, extraClass = '') {
  return `<section class="card stat-table-card ${extraClass}"><header class="stat-card-head">
    <div class="stat-card-title"><span class="stat-section-icon">${icon(glyph, 16)}</span>
      <div><h3>${title} <span class="stat-count">${rows.length}</span></h3><p>${subtitle}</p></div></div>
    </header><div class="stat-table-scroll" tabindex="0" role="region" aria-label="${title}">${table(rows)}</div></section>`;
}
function kpiCard(label, value, sub, glyph, extraClass = '') {
  return `<div class="kpi ${extraClass}"><div class="kpi-head"><span>${label}</span>${icon(glyph, 16)}</div>
    <div class="kpi-val">${value}</div><div class="kpi-sub">${sub}</div></div>`;
}

export async function statsView(args, ctx) {
  chartObserver?.disconnect();
  const projects = getProjects().length ? getProjects() : await api.get('/api/projects');
  if (ctx.stale) return;
  if (!state.from) { state.from = daysAgoStr(30); state.to = todayStr(); }
  ctx.setChrome('Analytics', `<button class="btn sm" id="stat-refresh" title="Reload analytics">${icon('rerun', 13)} Reload</button>`,
    infoButton(`Usage and cost across all agent turns, aggregated over the chosen range (30 days by default): KPI cards, a daily chart, and breakdowns per agent, project and engine/model. This view has its own project filter, so the top-right switcher does not apply here. Read-only — it only summarizes recorded turns.`));
  ctx.view.classList.add('stats-dashboard');
  ctx.view.innerHTML = `<section class="stat-overview">
    <div class="stat-heading"><h2>Activity overview</h2><p>Monitor usage, spend and reliability across your agents.</p></div>
    <div class="stat-filters">
      <label class="stat-filter">Date range<select id="stat-range">
        ${[['7', 'Last 7 days'], ['30', 'Last 30 days'], ['90', 'Last 90 days'], ['custom', 'Custom range']].map(([value, label]) =>
          `<option value="${value}"${state.range === value ? ' selected' : ''}>${label}</option>`).join('')}
      </select></label>
      <label class="stat-filter">Project<select id="stat-project"><option value="">All projects</option>
        ${projects.map((p) => `<option value="${esc(p.id)}"${state.project === p.id ? ' selected' : ''}>${esc(p.name)}</option>`).join('')}
      </select></label>
    </div>
    <div id="stat-custom" class="stat-custom"${state.range === 'custom' ? '' : ' hidden'}>
      <label class="stat-filter">From<input type="date" id="stat-from" value="${esc(state.from)}"></label>
      <label class="stat-filter">To<input type="date" id="stat-to" value="${esc(state.to)}"></label>
      <button class="btn sm" id="stat-apply">${icon('check', 13)} Apply range</button>
    </div>
  </section><div id="stat-feedback" role="status"></div><div id="stat-results" class="stat-results"></div>`;

  const find = (selector) => ctx.view.querySelector(selector);
  const results = find('#stat-results');
  const feedback = find('#stat-feedback');
  const reload = document.getElementById('stat-refresh');
  let data, requestId = 0, chartWidth = 0;

  function drawChart() {
    const host = find('#stat-chart');
    if (!host || !data) return;
    chartWidth = host.clientWidth;
    host.innerHTML = barChart(data.daily || [], state.metric, chartWidth, data.range);
    find('#stat-chart-value').textContent = fmtMetric(state.metric, data.totals?.[state.metric]);
    find('#stat-chart-legend').textContent = METRICS.find(([key]) => key === state.metric)[1];
    find('#stat-metrics').querySelectorAll('[data-metric]').forEach((btn) => {
      const selected = btn.dataset.metric === state.metric;
      btn.classList.toggle('on', selected);
      btn.setAttribute('aria-pressed', String(selected));
    });
  }

  function render() {
    const t = data.totals || {}, fr = data.flow_runs || {};
    const totalTokens = (t.tokens_in || 0) + (t.tokens_out || 0);
    const hasCompleted = (t.succeeded || 0) + (t.failed || 0) > 0;
    results.innerHTML = `<div class="kpi-grid">
      ${kpiCard('Total turns', (t.turns || 0).toLocaleString(), `${(t.succeeded || 0).toLocaleString()} succeeded`, 'chat')}
      ${kpiCard('Total spend', money(t.cost_usd), 'USD across all turns', 'globe', 'kpi-spend')}
      ${kpiCard('Tokens used', totalTokens.toLocaleString(), `${(t.tokens_in || 0).toLocaleString()} in <span aria-hidden="true">·</span> ${(t.tokens_out || 0).toLocaleString()} out`, 'runs')}
      ${kpiCard('Success rate', hasCompleted ? `${Math.round((t.success_rate || 0) * 100)}<span class="kpi-unit">%</span>` : '—', hasCompleted ? `${(t.failed || 0).toLocaleString()} failed` : 'No completed turns', 'check')}
      ${kpiCard('Avg. turn time', t.turns ? esc(fmtSec(t.avg_duration_s)) : '—', 'Wall time per turn', 'clock')}
    </div>
    <section class="card stat-trend"><header class="stat-card-head">
      <div><h3>Daily activity</h3><p>Usage over the selected date range</p></div>
      <div class="seg stat-metrics" id="stat-metrics" role="group" aria-label="Chart metric">${METRICS.map(([key, label]) =>
        `<button class="seg-btn" data-metric="${key}" aria-pressed="false">${label}</button>`).join('')}</div>
      </header><div class="stat-chart-summary"><strong id="stat-chart-value"></strong><span>in selected range</span></div>
      <div class="stat-chart-wrap" id="stat-chart"></div>
      <footer class="stat-chart-footer"><span class="stat-legend"><i aria-hidden="true"></i><span id="stat-chart-legend"></span></span>
        <span>${esc(data.range?.from?.slice(0, 10) || state.from)} <span aria-hidden="true">→</span> ${esc(data.range?.to?.slice(0, 10) || state.to)} <span class="faint">(UTC)</span></span></footer>
    </section>
    ${tableCard('By agent', 'Usage and success across your agents', 'agent', data.by_agent || [], agentTable)}
    <div class="stat-breakdowns">
      ${tableCard('By project', 'Activity grouped by project', 'folder', data.by_project || [], projectTable, 'stat-projects')}
      ${tableCard('By engine', 'Token usage and spend by model', 'script', data.by_engine || [], engineTable, 'stat-engines')}
    </div>
    <section class="card stat-flows"><div class="stat-card-title"><span class="stat-section-icon">${icon('flow', 18)}</span>
      <div><h3>Flow runs</h3><p>Turn metrics above include chat and flow-node turns.</p></div></div>
      <dl class="stat-flow-totals"><div><dt>Total</dt><dd>${(fr.total || 0).toLocaleString()}</dd></div>
        <div><dt>Succeeded</dt><dd class="stat-success">${(fr.succeeded || 0).toLocaleString()}</dd></div>
        <div><dt>Failed</dt><dd>${(fr.failed || 0).toLocaleString()}</dd></div>
        <div><dt>Success rate</dt><dd>${fr.succeeded || fr.failed ? Math.round((fr.success_rate || 0) * 100) + '%' : '—'}</dd></div>
      </dl></section>`;
    find('#stat-metrics').querySelectorAll('[data-metric]').forEach((btn) => {
      btn.onclick = () => { state.metric = btn.dataset.metric; drawChart(); };
    });
    drawChart();
  }

  async function load() {
    // Invalidate earlier requests even when the new range fails validation.
    const currentRequest = ++requestId;
    feedback.innerHTML = '';
    if (!state.from || !state.to || state.from > state.to) {
      feedback.innerHTML = `<div class="notice err">Choose a valid date range with the start on or before the end.${data ? ' Showing the previous results.' : ''}</div>`;
      if (!data) results.innerHTML = '';
      results.setAttribute('aria-busy', 'false');
      reload.disabled = false;
      return;
    }
    const params = new URLSearchParams({ from: state.from, to: state.to });
    if (state.project) params.set('project_id', state.project);
    results.setAttribute('aria-busy', 'true');
    reload.disabled = true;
    if (!data) results.innerHTML = '<div class="stat-loading" role="status">Loading analytics…</div>';
    try {
      const response = await api.get(`/api/stats/overview?${params}`);
      if (ctx.stale || currentRequest !== requestId) return;
      data = response;
      render();
    } catch (err) {
      if (ctx.stale || currentRequest !== requestId) return;
      feedback.innerHTML = `<div class="notice err">Failed to load analytics: ${esc(err.message)}${data ? ' Showing the previous results.' : ''}</div>`;
      if (!data) results.innerHTML = '';
    } finally {
      if (!ctx.stale && currentRequest === requestId) {
        results.setAttribute('aria-busy', 'false');
        reload.disabled = false;
      }
    }
  }

  find('#stat-range').onchange = (event) => {
    state.range = event.target.value;
    find('#stat-custom').hidden = state.range !== 'custom';
    if (state.range !== 'custom') {
      state.from = daysAgoStr(Number(state.range));
      state.to = todayStr();
      find('#stat-from').value = state.from;
      find('#stat-to').value = state.to;
    }
    load();
  };
  find('#stat-project').onchange = (event) => { state.project = event.target.value; load(); };
  const applyDates = () => {
    state.from = find('#stat-from').value;
    state.to = find('#stat-to').value;
    load();
  };
  find('#stat-from').onchange = applyDates;
  find('#stat-to').onchange = applyDates;
  find('#stat-apply').onclick = applyDates;
  reload.onclick = load;
  const observer = new ResizeObserver(() => {
    if (ctx.stale || !ctx.view.isConnected) { observer.disconnect(); return; }
    if (find('#stat-chart')?.clientWidth !== chartWidth) drawChart();
  });
  chartObserver = observer;
  observer.observe(ctx.view);
  await load();
}
