import { api } from '../api.js';
import {
  esc, icon, modal, toast, confirmAction, viewMode, wireViewToggle, wireFilter, infoButton,
  listBar, emptyState,
} from '../ui.js';
import { pinnedFirst, thingMenu } from '../marks.js';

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

const UNREADABLE = 'Saved with another encryption key, so agents do not get it. Enter the value again.';

function varRow(v, setId) {
  const badges = [
    v.is_secret ? '<span class="chip">secret</span>' : '<span class="chip">plain</span>',
    v.reserved ? `<span class="chip warn" title="Key used by the orchestrator itself — the agent does not need it">${icon('warning', 11)} reserved</span>` : '',
    v.readable === false ? `<span class="chip warn" title="${UNREADABLE}">${icon('warning', 11)} enter it again</span>` : '',
  ].join(' ');
  const value = v.is_secret
    ? `<span class="mono dim">${esc(v.preview)}</span>`
    : `<span class="mono">${esc(v.value ?? '')}</span>`;
  return `<tr data-card="[data-edit-var]" tabindex="0" title="Click to change">
    <td class="mono">${esc(v.key)}</td>
    <td>${value}</td>
    <td>${badges}</td>
    <td class="right w-88">
      <button class="btn ghost sm ico-only" data-edit-var="${v.id}" data-var-key="${esc(v.key)}" data-set-id="${setId}" title="Edit value" aria-label="Edit value">${icon('settings', 13)}</button>
      <button class="btn ghost sm ico-only" data-del-var="${v.id}" title="Delete variable" aria-label="Delete variable">${icon('x', 13)}</button>
    </td>
  </tr>`;
}

const TILE_ROWS = 6;            // a longer set shows the rest on request

/** One set as a tile: its variables line by line, a click on a line edits the value. */
function setCard(set, folded) {
  const vars = set.vars || [];
  return `<section class="card env-set${folded ? ' collapsed' : ''}" data-set="${set.id}" data-filter-name="${esc(set.name)}">
    <div class="card-top" data-card="[data-collapse-set]">
      <button type="button" class="btn ghost sm ico-only env-chev" data-collapse-set="${set.id}" aria-expanded="${!folded}"
        title="Fold or unfold" aria-label="Fold or unfold ${esc(set.name)}">${icon('chevronDown', 14)}</button>
      <div class="flex1"><b>${esc(set.name)}</b>
        <div class="card-meta truncate" title="${esc(set.description || '')}">${vars.length} ${vars.length === 1 ? 'variable' : 'variables'} · used by ${set.agents} ${set.agents === 1 ? 'agent' : 'agents'}${set.description ? ` · ${esc(set.description)}` : ''}</div></div>
      ${setMenu(set)}
    </div>
    <div class="env-body"><div class="env-lines">${vars.length ? vars.map((v) => `<div class="env-line">
        <button type="button" class="env-pair" data-edit-var="${v.id}" data-var-key="${esc(v.key)}" data-set-id="${set.id}"
          title="${esc(v.key)} — click to change"><span class="mono">${esc(v.key)}</span><span class="mono dim">${
            v.is_secret ? esc(v.preview) : esc(v.value ?? '')}</span></button>
        ${v.reserved ? `<span class="text-amber" title="Syqenza uses this key itself — the agent does not need it">${icon('warning', 12)}</span>` : ''}
        ${v.readable === false ? `<span class="chip warn" title="${UNREADABLE}">enter it again</span>` : ''}
        <button type="button" class="btn ghost sm ico-only" data-del-var="${v.id}" title="Delete ${esc(v.key)}" aria-label="Delete ${esc(v.key)}">${icon('x', 12)}</button>
      </div>`).join('') : '<p class="tiny faint m-0">Empty — add the first variable.</p>'}</div>
    ${vars.length > TILE_ROWS ? `<button type="button" class="btn small ghost env-all" data-env-all>Show all ${vars.length}</button>` : ''}
    <div class="row card-foot"><button class="btn small" data-add-var="${set.id}">+ Variable</button></div></div>
  </section>`;
}

const setMenu = (set) => thingMenu('env', set, [
  { label: 'Edit', attrs: `data-edit-set="${set.id}"`, icon: 'settings' },
  '-',
  { label: 'Delete', attrs: `data-del-set="${set.id}"`, icon: 'x', danger: true },
]);

export async function envsView(args, ctx) {
  const mode = viewMode('envs', 'grid');
  const collapsed = collapsedSets();
  ctx.setChrome('Environments', '<button class="btn primary" id="new-env-set">+ New set</button>',
    infoButton(`Sets of environment variables — keys, addresses, model settings. Attach a set to an agent and it gets them on
      every run. Values are stored encrypted and secret ones never come back to the browser.
      For engine settings see <a href="#/howto/principles">Help → Principles</a>.`));
  wireViewToggle(() => envsView(args, ctx));
  const sets = pinnedFirst(await api.get('/api/env-sets?archived=false'));
  if (ctx.stale) return;

  // One row per set with its variables in the row below; both layouts fold the same sets.
  const listHtml = `<table class="table">
    <thead><tr><th>Set</th><th>Variables</th><th>Used by</th><th></th></tr></thead>
    <tbody>${sets.map((set) => {
      const vars = set.vars || [];
      const folded = collapsed.has(set.id);
      return `<tr class="env-row${folded ? ' collapsed' : ''}" data-set="${set.id}" data-filter-name="${esc(set.name)}" data-card="[data-collapse-set]">
        <td><div class="row gap-6"><button type="button" class="btn ghost sm ico-only env-chev" data-collapse-set="${set.id}" aria-expanded="${!folded}"
            title="Fold or unfold" aria-label="Fold or unfold ${esc(set.name)}">${icon('chevronDown', 14)}</button>
          <div><b>${esc(set.name)}</b><div class="card-meta">${esc(set.description || '')}</div></div></div></td>
        <td class="tiny nowrap">${vars.length}</td>
        <td class="tiny nowrap">${set.agents} ${set.agents === 1 ? 'agent' : 'agents'}</td>
        <td class="right nowrap">
          <button class="btn small" data-add-var="${set.id}">+ Variable</button> ${setMenu(set)}
        </td>
      </tr>
      <tr class="env-vars" data-filter-name="${esc(set.name)}" data-filter-extra><td colspan="4">${vars.length ? `
          <table class="table"><thead><tr><th>Key</th><th>Value</th><th>Kind</th><th></th></tr></thead>
            <tbody>${vars.map((v) => varRow(v, set.id)).join('')}</tbody></table>`
        : '<p class="tiny faint m-0">Empty — add the first variable.</p>'}</td></tr>`;
    }).join('')}</tbody></table>`;

  ctx.view.innerHTML = `
    ${listBar({ key: 'envs', mode, filters: sets.length > 1 ? `<button type="button" class="btn small ghost" id="env-toggle-all">${
      sets.every((s) => collapsed.has(s.id)) ? 'Unfold all' : 'Fold all'}</button>` : '', archives: 'envs' })}
    ${sets.length ? (mode === 'list' ? listHtml : `<div class="env-grid">${sets.map((set) => setCard(set, collapsed.has(set.id))).join('')}</div>`)
      : emptyState('No environments yet', 'Keep keys and settings in one place and attach them to the agents that need them.',
        { label: 'Create a set', click: '#new-env-set' })}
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
    btn.onclick = () => openEditVarForm(btn.dataset.setId,
      sets.flatMap((set) => set.vars || []).find((v) => v.id === btn.dataset.editVar), ctx);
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

  const toggleAll = document.getElementById('env-toggle-all');
  const setFolded = (ids, on) => {
    const known = collapsedSets();
    ids.forEach((id) => {
      if (on) known.add(id); else known.delete(id);
      const el = ctx.view.querySelector(`[data-set="${id}"]`);
      el?.classList.toggle('collapsed', on);
      el?.querySelector('[data-collapse-set]').setAttribute('aria-expanded', String(!on));
    });
    rememberCollapsed(known);
    if (toggleAll) toggleAll.textContent = sets.every((s) => known.has(s.id)) ? 'Unfold all' : 'Fold all';
  };
  ctx.view.querySelectorAll('[data-collapse-set]').forEach((btn) => {
    btn.onclick = () => setFolded([btn.dataset.collapseSet], !collapsedSets().has(btn.dataset.collapseSet));
  });
  if (toggleAll) {
    toggleAll.onclick = () => setFolded(sets.map((s) => s.id), !sets.every((s) => collapsedSets().has(s.id)));
  }

  ctx.view.querySelectorAll('[data-env-all]').forEach((btn) => {
    btn.onclick = () => {
      const all = btn.closest('.env-set').classList.toggle('show-all');
      btn.textContent = all ? 'Show less' : `Show all ${btn.closest('.env-set').querySelectorAll('.env-line').length}`;
    };
  });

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

/** The value is dotted while "Secret" is ticked, and readable when it is not. */
function dotsOnlyForSecrets(overlay) {
  const box = overlay.querySelector('#v-secret');
  box.onchange = () => { overlay.querySelector('#v-value').type = box.checked ? 'password' : 'text'; };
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
      <label class="field flex gap-8 items-center">
        <input type="checkbox" id="v-secret" checked class="w-auto">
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
    onMount: (overlay) => {
      dotsOnlyForSecrets(overlay);
      overlay.querySelector('#v-key').focus();
    },
  });
}

// Edit an existing variable's value (or flip it to/from secret). The key is
// read-only here — changing it would silently orphan the old row; delete and
// re-add for that. An empty value on save keeps the stored one.
export function openEditVarForm(setId, variable, ctx) {
  const { key } = variable;
  modal({
    title: `Edit variable · ${key}`,
    body: `<label class="field"><span class="lbl">Key</span>
        <input type="text" id="v-key" class="mono" value="${esc(key)}" readonly>
        <span class="hint">The key can't be renamed — delete the variable and add a new one to change it.</span>
      </label>
      <label class="field"><span class="lbl">Value</span>
        <input type="${variable.is_secret ? 'password' : 'text'}" id="v-value" class="mono" value="${esc(variable.value ?? '')}"
          placeholder="${variable.is_secret ? '••••••' : ''}" autocomplete="new-password" spellcheck="false">
        <span class="hint">${variable.readable === false ? UNREADABLE : variable.is_secret ? 'Leave empty to keep the current value.' : ''}</span>
      </label>
      <label class="field flex gap-8 items-center">
        <input type="checkbox" id="v-secret" class="w-auto" ${variable.is_secret ? 'checked' : ''}>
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
    onMount: (overlay) => {
      dotsOnlyForSecrets(overlay);
      overlay.querySelector('#v-value').focus();
    },
  });
}
