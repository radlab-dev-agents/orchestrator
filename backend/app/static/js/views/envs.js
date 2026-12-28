import { api } from '../api.js';
import { esc, icon, modal, toast, confirmAction, viewMode, viewToggle, wireViewToggle,
         filterBox, wireFilter, infoButton } from '../ui.js';

// The "Environments" view — the library of environment variable sets.
// Secret values never come back from the API: we only show a "••••abc" preview.

// Which sets are currently folded up. Remembered across reloads so the layout
// the user chose comes back the way they left it.
function collapsedSets() {
  try { return new Set(JSON.parse(localStorage.getItem('orch_env_collapsed') || '[]')); }
  catch { return new Set(); }
}
function rememberCollapsed(set) {
  try { localStorage.setItem('orch_env_collapsed', JSON.stringify([...set])); } catch { /* ignore */ }
}

function varRow(v, setId) {
  const badges = [
    v.is_secret ? '<span class="chip">secret</span>' : '<span class="chip">plain</span>',
    v.reserved ? `<span class="chip warn" title="Key used by the orchestrator itself — the agent does not need it">${icon('warning', 11)} reserved</span>` : '',
  ].join(' ');
  const value = v.is_secret
    ? `<span class="mono dim">${esc(v.preview)}</span>`
    : `<span class="mono">${esc(v.value ?? '')}</span>`;
  return `<tr>
    <td class="mono">${esc(v.key)}</td>
    <td>${value}</td>
    <td>${badges}</td>
    <td class="right" style="width:88px">
      <button class="btn ghost sm ico-only" data-edit-var="${v.id}" data-var-key="${esc(v.key)}" data-set-id="${setId}" title="Edit value" aria-label="Edit value">${icon('settings', 13)}</button>
      <button class="btn ghost sm ico-only" data-del-var="${v.id}" title="Delete variable" aria-label="Delete variable">${icon('x', 13)}</button>
    </td>
  </tr>`;
}

function setCard(set, collapsed) {
  const vars = set.vars || [];
  return `<section class="card env-set${collapsed ? ' collapsed' : ''}" data-set="${set.id}" data-filter-name="${esc(set.name)}">
    <header class="card-head">
      <div>
        <h3 class="row" style="gap:7px">
          <button class="btn ghost sm ico-only env-chev" data-collapse-set="${set.id}" title="${collapsed ? 'Expand' : 'Collapse'} set" aria-label="${collapsed ? 'Expand' : 'Collapse'} set">${icon('chevronDown', 14)}</button>
          ${icon('env', 15)} ${esc(set.name)}
        </h3>
        <p class="dim">${esc(set.description || 'no description')} · ${vars.length} var.
          · used by ${set.agents} agent(s)</p>
      </div>
      <div class="row">
        <button class="btn ghost sm" data-edit-set="${set.id}" title="Edit set">Edit</button>
        <button class="btn ghost sm" data-add-var="${set.id}">+ variable</button>
        <button class="btn ghost sm danger" data-del-set="${set.id}">Delete set</button>
      </div>
    </header>
    <div class="env-set-body">
    ${vars.length ? `<table class="table">
      <thead><tr><th>Key</th><th>Value</th><th>Kind</th><th></th></tr></thead>
      <tbody>${vars.map((v) => varRow(v, set.id)).join('')}</tbody>
    </table>` : '<p class="empty">This set is empty — add the first variable.</p>'}
    </div>
  </section>`;
}

export async function envsView(args, ctx) {
  const mode = viewMode('envs', 'grid');
  const collapsed = collapsedSets();
  ctx.setChrome('Environments', viewToggle('envs', mode)
    + `<button class="btn ghost sm" id="env-collapse-all">Zwin wszystkie</button>`
    + `<button class="btn ghost sm" id="env-expand-all">Rozwin wszystkie</button>`
    + `<button class="btn primary" id="new-env-set">+ New set</button>`, infoButton(`Environment variable library. You attach a set to an agent in the agent form —\n      on every run its process receives these variables. Values are encrypted\n      (key: <span class="mono">SYQENZA_SECRET_KEY</span> or <span class="mono">data/secret.key</span>)\n      and never travel back to the browser in plain text. For engine\n      variables (local models, gateways), see <a href="#/howto/principles">Help → Principles</a>.`));
  wireViewToggle(() => envsView(args, ctx));
  const sets = await api.get('/api/env-sets');
  if (ctx.stale) return;

  // One row per set, its variables folded into a <details> underneath — the
  // same varRow (and the same data-del-var binding) as inside the card.
  const listHtml = `<table class="table">
    <thead><tr><th>Set</th><th>Variables</th><th>Used by</th><th></th></tr></thead>
    <tbody>${sets.map((set) => {
      const vars = set.vars || [];
      const isCollapsed = collapsed.has(set.id);
      return `<tr data-set="${set.id}" data-filter-name="${esc(set.name)}">
        <td><b><span class="env-chev" data-collapse-set="${set.id}" title="${isCollapsed ? 'Expand' : 'Collapse'} set" role="button" tabindex="0">${icon('chevronDown', 13)}</span> ${icon('env', 13)} ${esc(set.name)}</b>
          <div class="tiny faint">${esc(set.description || 'no description')}</div></td>
        <td class="tiny" style="white-space:nowrap">${vars.length} var.
          <button class="btn small ghost" data-add-var="${set.id}" style="margin-left:6px">+ variable</button></td>
        <td class="tiny">${set.agents} agent(s)</td>
        <td class="right">
          <button class="btn small ghost" data-edit-set="${set.id}" title="Edit set">Edit</button>
          <button class="btn small danger" data-del-set="${set.id}">Delete set</button>
        </td>
      </tr>
      ${vars.length ? `<tr data-filter-name="${esc(set.name)}" data-filter-extra><td colspan="4" style="padding-top:0">
        <details style="margin:0 0 8px"${isCollapsed ? '' : ' open'}>
          <summary class="tiny faint" style="cursor:pointer">${isCollapsed ? 'show' : 'hide'} ${vars.length} variable(s)</summary>
          <table class="table" style="margin-top:6px">
            <thead><tr><th>Key</th><th>Value</th><th>Kind</th><th></th></tr></thead>
            <tbody>${vars.map((v) => varRow(v, set.id)).join('')}</tbody>
          </table>
        </details>
      </td></tr>` : ''}`;
    }).join('')}</tbody></table>`;

  ctx.view.innerHTML = `
    ${sets.length
      ? filterBox('envs') + (mode === 'list' ? listHtml : sets.map((set) => setCard(set, collapsed.has(set.id))).join(''))
      : '<p class="empty">No sets yet. Start with "+ New set".</p>'}
  `;

  ctx.view.querySelectorAll('[data-del-var]').forEach((btn) => {
    btn.onclick = async () => {
      if (!await confirmAction('Delete this variable?')) return;
      await api.del(`/api/env-vars/${btn.dataset.delVar}`);
      toast('Variable deleted', 'ok');
      envsView([], ctx);
    };
  });

  ctx.view.querySelectorAll('[data-edit-var]').forEach((btn) => {
    btn.onclick = () => openEditVarForm(btn.dataset.setId, btn.dataset.varKey, ctx);
  });

  ctx.view.querySelectorAll('[data-del-set]').forEach((btn) => {
    btn.onclick = async () => {
      if (!await confirmAction('Delete the whole set? It will be detached from the agents.')) return;
      await api.del(`/api/env-sets/${btn.dataset.delSet}`);
      toast('Set deleted', 'ok');
      envsView([], ctx);
    };
  });

  ctx.view.querySelectorAll('[data-edit-set]').forEach((btn) => {
    btn.onclick = () => {
      const set = sets.find((s) => s.id === btn.dataset.editSet);
      if (set) openSetForm(ctx, set);
    };
  });

  ctx.view.querySelectorAll('[data-collapse-set]').forEach((btn) => {
    const toggle = () => {
      const id = btn.dataset.collapseSet;
      const next = collapsedSets();
      if (next.has(id)) next.delete(id); else next.add(id);
      rememberCollapsed(next);
      const card = btn.closest('.env-set');
      if (card) {
        card.classList.toggle('collapsed', next.has(id));
      } else {
        const details = ctx.view.querySelector(`[data-set="${id}"] + tr details`);
        if (details) {
          details.open = !next.has(id);
          details.querySelector('summary').textContent =
            `${next.has(id) ? 'show' : 'hide'} ${details.querySelectorAll('tbody tr').length} variable(s)`;
        }
      }
      btn.title = (next.has(id) ? 'Expand' : 'Collapse') + ' set';
    };
    btn.onclick = toggle;
    btn.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } };
  });

  const collapseAll = document.getElementById('env-collapse-all');
  if (collapseAll) {
    collapseAll.onclick = () => {
      const next = collapsedSets();
      sets.forEach((s) => next.add(s.id));
      rememberCollapsed(next);
      envsView([], ctx);
    };
  }
  const expandAll = document.getElementById('env-expand-all');
  if (expandAll) {
    expandAll.onclick = () => {
      const next = collapsedSets();
      sets.forEach((s) => next.delete(s.id));
      rememberCollapsed(next);
      envsView([], ctx);
    };
  }

  ctx.view.querySelectorAll('[data-add-var]').forEach((btn) => {
    btn.onclick = () => openVarForm(btn.dataset.addVar, ctx);
  });

  wireFilter(ctx.view, 'envs');
  const newBtn = document.getElementById('new-env-set');
  if (newBtn) newBtn.onclick = () => openSetForm(ctx);
}

export function openSetForm(ctx, existing = null) {
  const editing = !!existing;
  modal({
    title: editing ? 'Edit variable set' : 'New variable set',
    body: `<label class="field"><span class="lbl">Name</span>
        <input type="text" id="s-name" placeholder="e.g. ACME client (staging)" value="${existing ? esc(existing.name) : ''}">
        <span class="hint">The name is visible next to the agent — keep it tidy.</span>
      </label>
      <label class="field"><span class="lbl">Description</span>
        <input type="text" id="s-desc" placeholder="What these variables are for" value="${existing ? esc(existing.description || '') : ''}">
      </label>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: editing ? 'Save' : 'Create',
        kind: 'primary',
        onClick: async (overlay) => {
          const name = overlay.querySelector('#s-name').value.trim();
          if (!name) throw new Error('Name is required');
          const description = overlay.querySelector('#s-desc').value.trim();
          if (editing) {
            await api.patch(`/api/env-sets/${existing.id}`, { name, description });
            toast('Set updated', 'ok');
          } else {
            await api.post('/api/env-sets', { name, description });
            toast('Set created', 'ok');
          }
          envsView([], ctx);
        },
      },
    ],
  });
}

export function openVarForm(setId, ctx) {
  modal({
    title: 'Environment variable',
    body: `<div class="two">
        <label class="field"><span class="lbl">Key</span>
          <input type="text" id="v-key" placeholder="OPENAI_API_KEY" class="mono">
        </label>
        <label class="field"><span class="lbl">Value</span>
          <input type="password" id="v-value" placeholder="••••••" class="mono" autocomplete="new-password">
        </label>
      </div>
      <label class="field" style="display:flex;gap:9px;align-items:center">
        <input type="checkbox" id="v-secret" checked style="width:auto">
        <span>Secret (value hidden, never returned by the API)</span>
      </label>
      <p class="hint">Saving the same key again overwrites it.
        An empty value next to an existing key = keep the current value.</p>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Save',
        kind: 'primary',
        onClick: async (overlay) => {
          const key = overlay.querySelector('#v-key').value.trim();
          if (!key) throw new Error('Key is required');
          await api.post(`/api/env-sets/${setId}/vars`, {
            key,
            value: overlay.querySelector('#v-value').value,
            is_secret: overlay.querySelector('#v-secret').checked,
          });
          toast('Variable saved', 'ok');
          envsView([], ctx);
        },
      },
    ],
    onMount: (overlay) => overlay.querySelector('#v-key').focus(),
  });
}

// Edit an existing variable's value (or flip it to/from secret). The key is
// read-only here — changing it would silently orphan the old row; delete and
// re-add for that. An empty value on save keeps the stored one.
export function openEditVarForm(setId, key, ctx) {
  modal({
    title: `Edit variable · ${key}`,
    body: `<label class="field"><span class="lbl">Key</span>
        <input type="text" id="v-key" class="mono" value="${esc(key)}" readonly>
        <span class="hint">The key can't be renamed — delete the variable and add a new one to change it.</span>
      </label>
      <label class="field"><span class="lbl">Value</span>
        <input type="password" id="v-value" class="mono" placeholder="••••••" autocomplete="new-password">
        <span class="hint">Leave empty to keep the current value.</span>
      </label>
      <label class="field" style="display:flex;gap:9px;align-items:center">
        <input type="checkbox" id="v-secret" style="width:auto">
        <span>Secret (value hidden, never returned by the API)</span>
      </label>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Save',
        kind: 'primary',
        onClick: async (overlay) => {
          const value = overlay.querySelector('#v-value').value;
          await api.post(`/api/env-sets/${setId}/vars`, {
            key,
            value,
            is_secret: overlay.querySelector('#v-secret').checked,
          });
          toast('Variable updated', 'ok');
          envsView([], ctx);
        },
      },
    ],
    onMount: (overlay) => overlay.querySelector('#v-value').focus(),
  });
}
