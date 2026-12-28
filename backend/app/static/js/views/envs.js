import { api } from '../api.js';
import { esc, icon, modal, toast, confirmAction, viewMode, viewToggle, wireViewToggle,
         filterBox, wireFilter, infoButton } from '../ui.js';

// The "Environments" view — the library of environment variable sets.
// Secret values never come back from the API: we only show a "••••abc" preview.

function varRow(v) {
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
    <td class="right" style="width:44px"><button class="btn ghost sm ico-only" data-del-var="${v.id}" title="Delete variable" aria-label="Delete variable">${icon('x', 13)}</button></td>
  </tr>`;
}

function setCard(set) {
  const vars = set.vars || [];
  return `<section class="card env-set" data-set="${set.id}" data-filter-name="${esc(set.name)}">
    <header class="card-head">
      <div>
        <h3 class="row" style="gap:7px">${icon('env', 15)} ${esc(set.name)}</h3>
        <p class="dim">${esc(set.description || 'no description')} · ${vars.length} var.
          · used by ${set.agents} agent(s)</p>
      </div>
      <div class="row">
        <button class="btn ghost sm" data-add-var="${set.id}">+ variable</button>
        <button class="btn ghost sm danger" data-del-set="${set.id}">Delete set</button>
      </div>
    </header>
    ${vars.length ? `<table class="table">
      <thead><tr><th>Key</th><th>Value</th><th>Kind</th><th></th></tr></thead>
      <tbody>${vars.map(varRow).join('')}</tbody>
    </table>` : '<p class="empty">This set is empty — add the first variable.</p>'}
  </section>`;
}

export async function envsView(args, ctx) {
  const mode = viewMode('envs', 'grid');
  ctx.setChrome('Environments', viewToggle('envs', mode)
    + '<button class="btn primary" id="new-env-set">+ New set</button>', infoButton(`Environment variable library. You attach a set to an agent in the agent form —
      on every run its process receives these variables. Values are encrypted
      (key: <span class="mono">SYQENZA_SECRET_KEY</span> or <span class="mono">data/secret.key</span>)
      and never travel back to the browser in plain text. For engine
      variables (local models, gateways), see <a href="#/howto/principles">Help → Principles</a>.`));
  wireViewToggle(() => envsView(args, ctx));
  const sets = await api.get('/api/env-sets');
  if (ctx.stale) return;

  // One row per set, its variables folded into a <details> underneath — the
  // same varRow (and the same data-del-var binding) as inside the card.
  const listHtml = `<table class="table">
    <thead><tr><th>Set</th><th>Variables</th><th>Used by</th><th></th></tr></thead>
    <tbody>${sets.map((set) => {
      const vars = set.vars || [];
      return `<tr data-set="${set.id}" data-filter-name="${esc(set.name)}">
        <td><b>${icon('env', 13)} ${esc(set.name)}</b>
          <div class="tiny faint">${esc(set.description || 'no description')}</div></td>
        <td class="tiny" style="white-space:nowrap">${vars.length} var.
          <button class="btn small ghost" data-add-var="${set.id}" style="margin-left:6px">+ variable</button></td>
        <td class="tiny">${set.agents} agent(s)</td>
        <td class="right"><button class="btn small danger" data-del-set="${set.id}">Delete set</button></td>
      </tr>
      ${vars.length ? `<tr data-filter-name="${esc(set.name)}" data-filter-extra><td colspan="4" style="padding-top:0">
        <details style="margin:0 0 8px">
          <summary class="tiny faint" style="cursor:pointer">show ${vars.length} variable(s)</summary>
          <table class="table" style="margin-top:6px">
            <thead><tr><th>Key</th><th>Value</th><th>Kind</th><th></th></tr></thead>
            <tbody>${vars.map(varRow).join('')}</tbody>
          </table>
        </details>
      </td></tr>` : ''}`;
    }).join('')}</tbody></table>`;

  ctx.view.innerHTML = `
    ${sets.length
      ? filterBox('envs') + (mode === 'list' ? listHtml : sets.map(setCard).join(''))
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

  ctx.view.querySelectorAll('[data-del-set]').forEach((btn) => {
    btn.onclick = async () => {
      if (!await confirmAction('Delete the whole set? It will be detached from the agents.')) return;
      await api.del(`/api/env-sets/${btn.dataset.delSet}`);
      toast('Set deleted', 'ok');
      envsView([], ctx);
    };
  });

  ctx.view.querySelectorAll('[data-add-var]').forEach((btn) => {
    btn.onclick = () => openVarForm(btn.dataset.addVar, ctx);
  });

  wireFilter(ctx.view, 'envs');
  const newBtn = document.getElementById('new-env-set');
  if (newBtn) newBtn.onclick = () => openSetForm(ctx);
}

export function openSetForm(ctx) {
  modal({
    title: 'New variable set',
    body: `<label class="field"><span class="lbl">Name</span>
        <input type="text" id="s-name" placeholder="e.g. ACME client (staging)">
        <span class="hint">The name is visible next to the agent — keep it tidy.</span>
      </label>
      <label class="field"><span class="lbl">Description</span>
        <input type="text" id="s-desc" placeholder="What these variables are for">
      </label>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Create',
        kind: 'primary',
        onClick: async (overlay) => {
          const name = overlay.querySelector('#s-name').value.trim();
          if (!name) throw new Error('Name is required');
          await api.post('/api/env-sets', {
            name, description: overlay.querySelector('#s-desc').value.trim(),
          });
          toast('Set created', 'ok');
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
