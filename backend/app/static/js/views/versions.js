// Definition versions of an agent or a flow: what ran then, what changed
// since, and rolling back — shared by the agents list, the flow editor and
// the run view (which opens it pinned to the version its run launched with).
import { api } from '../api.js';
import { esc, icon, modal, toast, confirmAction, fmtTime } from '../ui.js';
import { mountFlowDiagram } from './flow-diagram.js';

const SOURCE_LABEL = {
  create: 'created', save: 'edited', rollback: 'rollback',
  run: 'run snapshot', backfill: 'backfilled',
};

const AGENT_FIELDS = [
  ['name', 'Name'], ['description', 'Description'], ['emoji', 'Emoji'],
  ['color', 'Color'], ['engine', 'Engine'], ['model', 'Model'],
  ['effort', 'Effort'], ['system_prompt', 'System prompt'],
  ['skill_prompt', 'Skill prompt'], ['workspace', 'Workspace'],
  ['working_dir', 'Working directory'], ['permission_preset', 'Permission preset'],
  ['engine_opts', 'Engine options'], ['capabilities', 'Capabilities'],
  ['files', 'Files'], ['env_set_ids', 'Env sets'],
  ['runner_id', 'Machine (runner)'], ['approval_bridge', 'Approval bridge'],
  ['isolate_worktree', 'Isolate worktree'], ['max_turns', 'Max turns'],
  ['max_budget_usd', 'Max budget (USD)'], ['turn_timeout_s', 'Turn timeout (s)'],
  ['concurrency_limit', 'Concurrency limit'],
];

function isEmpty(value) {
  return value === null || value === undefined || value === ''
    || (Array.isArray(value) && !value.length)
    || (typeof value === 'object' && !Array.isArray(value) && !Object.keys(value).length);
}

function valueText(value) {
  if (typeof value === 'string') return value;
  return JSON.stringify(value, null, 2);
}

function shortText(value, limit = 220) {
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  if (text === undefined) return '—';
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

function agentPayloadHtml(payload) {
  const seen = new Set();
  const rows = [];
  const field = (key, label) => {
    if (!(key in payload) || key === 'system_prompt' && isEmpty(payload[key])
        || key === 'skill_prompt' && isEmpty(payload[key])) {
      if (key === 'system_prompt' || key === 'skill_prompt') {
        rows.push(`<div class="ver-field"><div class="ver-label">${esc(label)}</div>
          <div class="tiny faint">(empty)</div></div>`);
      }
      return;
    }
    seen.add(key);
    rows.push(`<div class="ver-field"><div class="ver-label">${esc(label)}</div>
      <pre>${esc(valueText(payload[key]))}</pre></div>`);
  };
  AGENT_FIELDS.forEach(([key, label]) => field(key, label));
  Object.keys(payload).filter((key) => !seen.has(key) && !isEmpty(payload[key]))
    .sort().forEach((key) => field(key, key));
  return rows.join('') || '<p class="hint">An empty definition.</p>';
}

function flowPayloadHtml(payload) {
  const graph = payload.graph || {};
  const nodes = (graph.nodes || []).length;
  const edges = (graph.edges || []).length;
  return `
    ${(payload.description || '').trim()
      ? `<p class="muted" style="font-size:12.5px;margin:0 0 8px">${esc(payload.description)}</p>` : ''}
    <div class="tiny faint" style="margin-bottom:8px">
      ${nodes} node${nodes === 1 ? '' : 's'} · ${edges} edge${edges === 1 ? '' : 's'}
      · ${(payload.files || []).length} file(s)${payload.project_id ? ' · in a project' : ' · global'}
    </div>
    <div class="ver-diagram" id="ver-diagram"></div>`;
}

export async function openVersions({ kind, id, name = '', versionId = null, onChanged = null }) {
  const base = kind === 'agent' ? `/api/agents/${id}/versions` : `/api/flows/${id}/versions`;
  let listing;
  try {
    listing = await api.get(base);
  } catch (err) {
    toast(err.message || 'Could not load the versions', 'err');
    return;
  }
  const versions = listing.versions || [];
  const currentNo = listing.current_version_no;
  let selected = versions.find((v) => v.id === versionId)
    || versions.find((v) => v.version_no === currentNo) || versions[0] || null;
  let agents = [];
  if (kind === 'flow') {
    try { agents = await api.get('/api/agents'); } catch { agents = []; }
  }

  const itemHtml = (v) => `
    <button class="ver-item ${selected && v.id === selected.id ? 'sel' : ''}" data-ver="${esc(v.id)}">
      <span class="row wrap" style="gap:6px">
        <span class="ver-no">v${v.version_no}</span>
        ${v.current ? '<span class="badge ok">current</span>' : ''}
        ${versionId && v.id === versionId ? '<span class="badge accent">this run</span>' : ''}
        ${v.runs ? `<span class="badge" title="${v.runs} run(s) launched with this version — it is kept while they exist">${icon('play', 10)} ${v.runs} run${v.runs === 1 ? '' : 's'}</span>` : ''}
      </span>
      <span class="tiny faint">${esc(fmtTime(v.created_at))} · ${esc(SOURCE_LABEL[v.source] || v.source)}${v.label ? ` · ${esc(v.label)}` : ''}</span>
    </button>`;

  const options = versions.map((v) =>
    `<option value="${esc(v.id)}">v${v.version_no}${v.version_no === currentNo ? ' (current)' : ''}</option>`).join('');
  const selectHtml = (idAttr, value) =>
    `<select id="${idAttr}" class="ver-select">${options}</select>`;

  modal({
    title: `Versions · ${name || (kind === 'agent' ? 'agent' : 'flow')}`,
    wide: true,
    body: `
      <p class="hint" style="margin:0 0 12px">Every change to this definition is kept —
        the last <b>${listing.keep || 10}</b>, plus any version a run was launched with.
        Rolling back applies the old definition as a new version; history is never rewritten.</p>
      <div class="ver-layout">
        <div class="ver-list" id="ver-list">${versions.map(itemHtml).join('')}</div>
        <div class="ver-detail" id="ver-detail"><p class="hint">Loading…</p></div>
      </div>
      <div class="ver-diff">
        <div class="row wrap" style="gap:8px;align-items:center">
          <b style="font-size:13px">Compare</b>
          ${selectHtml('ver-a')} <span class="faint">→</span> ${selectHtml('ver-b')}
          <button class="btn small" id="ver-compare">Compare</button>
        </div>
        <div id="ver-diff-out" style="margin-top:6px"></div>
      </div>`,
    onMount: async (overlay) => {
      const listEl = overlay.querySelector('#ver-list');
      const detailEl = overlay.querySelector('#ver-detail');
      const diffOut = overlay.querySelector('#ver-diff-out');
      const selA = overlay.querySelector('#ver-a');
      const selB = overlay.querySelector('#ver-b');

      async function showDetail(version) {
        if (!version) { detailEl.innerHTML = '<p class="hint">No versions yet.</p>'; return; }
        selected = version;
        listEl.querySelectorAll('.ver-item').forEach((el) =>
          el.classList.toggle('sel', el.dataset.ver === version.id));
        if (selA) selA.value = version.id;
        if (selB && selB.value === version.id) {
          const current = versions.find((v) => v.version_no === currentNo);
          selB.value = current && current.id !== version.id ? current.id
            : (versions.find((v) => v.id !== version.id)?.id || version.id);
        }
        let full;
        try {
          full = await api.get(`${base}/${version.id}`);
        } catch (err) {
          detailEl.innerHTML = `<p class="hint">${esc(err.message || 'Could not load this version')}</p>`;
          return;
        }
        const payload = full.payload || {};
        const isCurrent = version.version_no === currentNo;
        detailEl.innerHTML = `
          <div class="row wrap" style="gap:8px;margin-bottom:10px;align-items:center">
            <b>v${full.version_no}</b>
            ${isCurrent ? '<span class="badge ok">current</span>' : ''}
            ${versionId && full.id === versionId ? '<span class="badge accent">this run</span>' : ''}
            ${full.runs ? `<span class="badge">${icon('play', 10)} ${full.runs} run${full.runs === 1 ? '' : 's'}</span>` : ''}
            <span class="tiny faint mono">#${esc(full.hash || '')}</span>
            <span class="tiny faint">${esc(fmtTime(full.created_at))} · ${esc(SOURCE_LABEL[full.source] || full.source)}${full.label ? ` · ${esc(full.label)}` : ''}</span>
            <span class="right">
              ${isCurrent ? '' : `<button class="btn small" id="ver-rollback">${icon('rerun', 12)} Roll back to v${full.version_no}</button>`}
            </span>
          </div>
          ${kind === 'agent' ? agentPayloadHtml(payload) : flowPayloadHtml(payload)}
          <details class="tool" style="margin-top:10px"><summary>raw definition (JSON)</summary>
            <div class="tools-body">${esc(JSON.stringify(payload, null, 2))}</div></details>`;
        if (kind === 'flow') {
          const host = detailEl.querySelector('#ver-diagram');
          if (host) mountFlowDiagram(host, { graph: payload.graph || {}, agents });
        }
        const rollbackBtn = detailEl.querySelector('#ver-rollback');
        if (rollbackBtn) {
          rollbackBtn.onclick = async () => {
            const label = kind === 'agent' ? 'agent' : 'flow';
            if (!await confirmAction(
              `Roll back this ${label} to v${full.version_no}? The current definition `
              + 'is kept as its own version — nothing is rewritten, and runs that '
              + 'already launched are untouched.', 'Roll back')) return;
            try {
              const res = await api.post(`${base}/${full.id}/rollback`);
              toast(`Rolled back — the ${label} is now v${res.version.version_no}`, 'ok');
              onChanged?.();
              openVersions({ kind, id, name, onChanged });
            } catch (err) {
              toast(err.message || 'The rollback was refused', 'err');
            }
          };
        }
      }

      listEl.querySelectorAll('.ver-item').forEach((el) => {
        el.onclick = () => {
          const version = versions.find((v) => v.id === el.dataset.ver);
          if (version) showDetail(version);
        };
      });
      const compareBtn = overlay.querySelector('#ver-compare');
      if (compareBtn) {
        compareBtn.onclick = async () => {
          if (!selA.value || !selB.value || selA.value === selB.value) {
            diffOut.innerHTML = '<p class="hint">Pick two different versions.</p>';
            return;
          }
          diffOut.innerHTML = '<p class="hint">Comparing…</p>';
          try {
            const res = await api.get(`${base}/${selA.value}/diff?against=${encodeURIComponent(selB.value)}`);
            const changes = res.changes || [];
            if (!changes.length) {
              diffOut.innerHTML = '<p class="hint">No differences in the definition '
                + '(node positions on the canvas do not count).</p>';
              return;
            }
            const badge = { added: '<span class="badge ok">added</span>',
                            removed: '<span class="badge err">removed</span>',
                            changed: '<span class="badge warn">changed</span>' };
            diffOut.innerHTML = changes.map((c) => `
              <div class="ver-diff-row">
                <span class="mono tiny">${esc(c.path)}</span>
                ${badge[c.op] || esc(c.op)}
                ${c.op !== 'added' ? `<span class="tiny faint" title="${esc(shortText(c.before, 4000))}">${esc(shortText(c.before))}</span>` : ''}
                ${c.op !== 'added' && c.op !== 'removed' ? '<span class="faint">→</span>' : ''}
                ${c.op !== 'removed' ? `<span class="tiny" title="${esc(shortText(c.after, 4000))}">${esc(shortText(c.after))}</span>` : ''}
              </div>`).join('');
          } catch (err) {
            diffOut.innerHTML = `<p class="hint">${esc(err.message || 'The comparison failed')}</p>`;
          }
        };
      }
      if (selB && selected) {
        const current = versions.find((v) => v.version_no === currentNo);
        selB.value = current && current.id !== selected.id ? current.id
          : (versions.find((v) => v.id !== selected.id)?.id || selected.id);
      }
      await showDetail(selected);
    },
  });
}
