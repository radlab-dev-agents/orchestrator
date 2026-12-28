import { api } from '../api.js';
import { esc, icon, modal, toast, confirmAction, emptyState, infoButton,
         viewMode, viewToggle, wireViewToggle, filterBox, wireFilter,
         bulkBarHtml, wireBulkBar } from '../ui.js';
import { currentProjectId } from '../context.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';

let providerTagFilter = [];

// The "Providers" view — model endpoints chats talk to directly (no agent, no
// CLI runner): a local Ollama server, or any OpenAI-compatible API. Providers
// are global; the conversations live under Sessions -> Chats.

const KIND_LABELS = { ollama: 'Ollama', openai: 'OpenAI-compatible' };

function card(p) {
  return `<div class="card provider" data-provider="${p.id}" data-filter-name="${esc(p.name)}">
    <div class="row">
      <input type="checkbox" class="bulk-check" data-bulk-id="${p.id}" title="Select provider">
      <div class="agent-avatar">${icon('brain', 18)}</div>
      <div class="flex1">
        <b>${esc(p.name)}</b>
        <div class="tiny faint mono">${esc(p.base_url || 'no host')}</div>
      </div>
      <span class="chip">${esc(KIND_LABELS[p.kind] || p.kind)}</span>
      <span data-status-for="${p.id}"><span class="badge warn dot">checking…</span></span>
    </div>
    <div class="row wrap card-tags" style="margin:10px 0">
      <span class="chip ${p.api_key ? 'ok' : 'dim'}">${p.api_key ? 'API key set' : 'no API key'}</span>
      <span class="chip" data-default-for="${p.id}" style="${p.default_model ? '' : 'display:none'}">default: ${esc(p.default_model || '')}</span>
      ${p.timeout_s ? `<span class="chip">timeout ${Math.round(p.timeout_s)}s</span>` : ''}
      <span class="chip">${p.chats || 0} chat(s)</span>
      ${p.tags?.length ? renderTags(p.tags) : ''}
    </div>
    <div class="row wrap card-foot">
      <button class="btn small ico-only" data-new-chat="${p.id}" title="New chat with the default model">${icon('chat', 14)}</button>
      <button class="btn small ghost" data-test="${p.id}">Test connection</button>
      <button class="btn small ghost" data-models="${p.id}">Models</button>
      <button class="btn small ghost" data-edit="${p.id}">Edit</button>
      <button class="btn small danger right" data-del="${p.id}">Delete</button>
    </div>
  </div>`;
}

function providerForm(p) {
  const editing = Boolean(p);
  return `
  <label class="field"><span class="lbl">Name</span>
    <input type="text" id="p-name" value="${esc(p?.name || '')}" placeholder="e.g. Ollama (GPU server)" autofocus></label>
  <label class="field"><span class="lbl">Type</span>
    <select id="p-kind">
      <option value="ollama" ${!p || p.kind === 'ollama' ? 'selected' : ''}>Ollama</option>
      <option value="openai" ${p?.kind === 'openai' ? 'selected' : ''}>OpenAI-compatible</option>
    </select></label>
  <label class="field"><span class="lbl">Host</span>
    <input type="text" id="p-url" class="mono" value="${esc(p?.base_url || '')}"
      placeholder="http://localhost:11434">
    <span class="hint">Ollama: http://host:11434. OpenAI-compatible: https://api.openai.com
      (the /v1 is added for you) or your gateway's address. A bare host:port works too.</span></label>
  <label class="field"><span class="lbl">API key / token
    ${editing ? '<span class="tiny faint">(blank = keep the current one)</span>' : '<span class="tiny faint">(optional)</span>'}</span>
    <input type="password" id="p-key" class="mono" value="" autocomplete="off"
      placeholder="${editing && p.api_key ? '••••••••' : ''}"></label>
  ${editing && p.api_key ? `<label class="field" style="display:flex;gap:9px;align-items:center">
      <input type="checkbox" id="p-key-clear" style="width:auto"> <span>Clear the stored key</span></label>` : ''}
  <label class="field"><span class="lbl">Request timeout <span class="tiny faint">(seconds; 0 = the Settings default)</span></span>
    <input type="number" id="p-timeout" class="mono" min="0" step="1" value="${esc(p?.timeout_s || 0)}"></label>
  <div class="field">
    <span class="lbl">Connection</span>
    <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap">
      <button type="button" class="btn small" id="p-test">Test connection</button>
      <button type="button" class="btn small ghost" id="p-fetch">Fetch models</button>
      <span class="tiny faint" id="p-test-result"></span>
    </div>
  </div>
  <label class="field"><span class="lbl">Default model <span class="tiny faint">(preselected for new chats)</span></span>
    <select id="p-default-model">
      <option value="">— none —</option>
      ${p?.default_model ? `<option value="${esc(p.default_model)}" selected>${esc(p.default_model)}</option>` : ''}
    </select>
    <span class="hint">Fetch the models above (or run the connection test) to pick from the host's list.</span>
  </label>
  <div class="field"><span class="lbl">Tags</span>
    <div id="p-tags"></div>
    <span class="hint">Press Enter or a comma to add a tag; unknown names are created on the fly.</span>
  </div>`;
}

function openProviderModal(ctx, p) {
  const editing = Boolean(p);
  let tagPicker = null;
  modal({
    title: editing ? `Edit provider — ${p.name}` : 'New model provider',
    body: providerForm(p),
    onClose: () => tagPicker?.destroy(),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: editing ? 'Save' : 'Create', kind: 'primary',
        onClick: async (overlay) => {
          const name = overlay.querySelector('#p-name').value.trim();
          const kind = overlay.querySelector('#p-kind').value;
          const base_url = overlay.querySelector('#p-url').value.trim();
          const key = overlay.querySelector('#p-key').value.trim();
          const clear = overlay.querySelector('#p-key-clear')?.checked;
          if (!name) { toast('Give the provider a name', 'err'); return false; }
          if (!base_url) { toast('Give the host address', 'err'); return false; }
          const timeout_s = Math.max(0, Number(overlay.querySelector('#p-timeout').value) || 0);
          const default_model = overlay.querySelector('#p-default-model').value;
          const tagIds = tagPicker ? tagPicker.getIds() : (p?.tags || []).map((t) => t.id);
          if (editing) {
            const body = { name, kind, base_url, timeout_s, default_model };
            if (clear) body.api_key = '';
            else if (key) body.api_key = key;
            if (!sameIdSet(tagIds, (p?.tags || []).map((t) => t.id))) body.tag_ids = tagIds;
            await api.patch(`/api/model-providers/${p.id}`, body);
            toast('Saved', 'ok');
          } else {
            await api.post('/api/model-providers',
              { name, kind, base_url, api_key: key, timeout_s, default_model, tag_ids: tagIds });
            toast('Provider created', 'ok');
          }
          providersView([], ctx);
        },
      },
    ],
    onMount: (overlay) => {
      const host = overlay.querySelector('#p-tags');
      if (host) tagPicker = mountTagPicker(host, { initial: p?.tags || [] });
      if (!editing) {
        // a fresh provider starts from the Settings-wide request timeout
        api.get('/api/system').then((info) => {
          const inp = overlay.querySelector('#p-timeout');
          if (inp && inp.value === '0') inp.value = info.provider_timeout_s ?? 30;
        }).catch(() => {});
      }
      const btn = overlay.querySelector('#p-test');
      const fetchBtn = overlay.querySelector('#p-fetch');
      const result = overlay.querySelector('#p-test-result');
      const modelSel = overlay.querySelector('#p-default-model');
      const fillModels = (models) => {
        const current = modelSel.value;
        const seen = new Set(['']);
        const opts = ['<option value="">— none —</option>'];
        for (const m of models) {
          if (seen.has(m.id)) continue;
          seen.add(m.id);
          opts.push(`<option value="${esc(m.id)}" ${m.id === current ? 'selected' : ''}>${esc(m.label || m.id)}</option>`);
        }
        if (current && !seen.has(current)) {
          opts.push(`<option value="${esc(current)}" selected>${esc(current)}</option>`);
        }
        modelSel.innerHTML = opts.join('');
        modelSel.title = modelSel.value;
      };
      const runTest = async (fill) => {
        const base_url = overlay.querySelector('#p-url').value.trim();
        const key = overlay.querySelector('#p-key').value.trim();
        const cleared = overlay.querySelector('#p-key-clear')?.checked;
        const timeout_s = Math.max(0, Number(overlay.querySelector('#p-timeout').value) || 0);
        if (!base_url) { result.textContent = 'enter the host first'; return; }
        btn.disabled = true;
        fetchBtn.disabled = true;
        result.style.color = '';
        result.textContent = 'testing…';
        try {
          const r = await api.post('/api/model-providers/test-connection', {
            provider_id: editing ? p.id : null,
            kind: overlay.querySelector('#p-kind').value,
            base_url,
            timeout_s,
            // blank in the edit form = keep the stored key (null); "clear" = ''
            api_key: editing && !key && !cleared ? null : (cleared ? '' : key),
          });
          if (r.ok) {
            result.style.color = 'var(--ok-text, #1a7f37)';
            result.textContent = `connected — ${r.models.length} model(s)`;
            if (fill) fillModels(r.models);
          } else {
            result.style.color = 'var(--err-text, #c0392b)';
            result.textContent = r.error || 'connection failed';
          }
        } catch (err) {
          result.style.color = 'var(--err-text, #c0392b)';
          result.textContent = err.message || 'connection failed';
        }
        btn.disabled = false;
        fetchBtn.disabled = false;
      };
      btn.onclick = () => runTest(true);   // the probe returns the models — land them in the picker
      fetchBtn.onclick = () => runTest(true);
      modelSel.onchange = () => { modelSel.title = modelSel.value; };
    },
  });
}

async function showModels(p) {
  let models = [];
  try {
    models = (await api.get(`/api/model-providers/${p.id}/models`)).models || [];
  } catch (err) {
    toast(err.message || 'Could not fetch the models', 'err');
    return;
  }
  const renderList = () => (models.length
    ? `<div class="model-list">${models.map((m) => {
        const isDefault = p.default_model === m.id;
        return `<div class="model-row ${isDefault ? 'is-default' : ''}">
          <span class="mono">${esc(m.label || m.id)}</span>
          ${isDefault
            ? '<span class="chip ok">default</span>'
            : `<button type="button" class="btn small ghost" data-set-default="${esc(m.id)}">Set as default</button>`}
        </div>`;
      }).join('')}</div>`
    : '<div class="empty tiny">the provider returned no models</div>');
  const overlay = modal({
    title: `Models — ${p.name} (${models.length})`,
    body: `<div id="model-list-wrap">${renderList()}</div>
      <p class="tiny faint" style="margin-top:8px">The default model is preselected when you
        create a chat with this provider (in Sessions → Chats).</p>`,
    actions: [{ label: 'Close', kind: 'primary' }],
  });
  overlay.querySelector('#model-list-wrap').addEventListener('click', async (event) => {
    const btn = event.target.closest('[data-set-default]');
    if (!btn) return;
    const id = btn.dataset.setDefault;
    try {
      await api.patch(`/api/model-providers/${p.id}`, { default_model: id });
    } catch (err) {
      toast(err.message || 'Could not save the default model', 'err');
      return;
    }
    p.default_model = id;
    paintDefaultChip(p.id, id);
    overlay.querySelector('#model-list-wrap').innerHTML = renderList();
    toast(`Default model: ${id}`, 'ok');
  });
}

function rowHtml(p) {
  return `<tr data-provider="${p.id}" data-filter-name="${esc(p.name)}">
    <td><input type="checkbox" class="bulk-check" data-bulk-id="${p.id}" title="Select provider"></td>
    <td><b>${esc(p.name)}</b>
      <div class="tiny faint mono">${esc(p.base_url || 'no host')}${p.api_key ? ' · key set' : ''}</div>
      ${p.tags?.length ? `<div style="margin-top:4px">${renderTags(p.tags)}</div>` : ''}</td>
    <td><span class="chip">${esc(KIND_LABELS[p.kind] || p.kind)}</span></td>
    <td><span data-status-for="${p.id}"><span class="badge warn dot">checking…</span></span></td>
    <td><span data-default-for="${p.id}">${p.default_model
      ? `<span class="chip mono">${esc(p.default_model)}</span>`
      : '<span class="tiny faint">—</span>'}</span></td>
    <td class="tiny">${p.chats || 0}</td>
    <td class="right" style="white-space:nowrap">
      <button class="btn small ico-only" data-new-chat="${p.id}" title="New chat with the default model">${icon('chat', 14)}</button>
      <button class="btn small ghost" data-test="${p.id}">Test</button>
      <button class="btn small ghost" data-models="${p.id}">Models</button>
      <button class="btn small ghost" data-edit="${p.id}">Edit</button>
      <button class="btn small danger" data-del="${p.id}">Delete</button>
    </td>
  </tr>`;
}

function paintDefaultChip(id, model) {
  document.querySelectorAll(`[data-default-for="${id}"]`).forEach((el) => {
    if (el.classList.contains('chip')) {
      el.style.display = model ? '' : 'none';
      el.textContent = model ? `default: ${model}` : '';
    } else {
      el.innerHTML = model
        ? `<span class="chip mono">${esc(model)}</span>`
        : '<span class="tiny faint">—</span>';
    }
  });
}

function setStatusPill(pill, state, title) {
  if (!pill) return;
  pill.innerHTML = state === 'online'
    ? '<span class="badge ok dot">online</span>'
    : state === 'offline'
      ? `<span class="badge err dot" title="${esc(title || '')}">offline</span>`
      : '<span class="badge warn dot">checking…</span>';
}

async function probeProvider(p) {
  const pill = document.querySelector(`[data-status-for="${p.id}"]`);
  if (!pill) return;
  try {
    const r = await api.post(`/api/model-providers/${p.id}/test?timeout=4`, {});
    if (pill.isConnected) setStatusPill(pill, r.ok ? 'online' : 'offline', r.error || '');
  } catch (err) {
    if (pill.isConnected) setStatusPill(pill, 'offline', err.message || '');
  }
}

// The delegated click handler attaches once per view element (a re-render
// after create/edit/delete must not stack copies with stale closures).
let liveProviders = {};
let liveCtx = null;

export async function providersView(_args, ctx) {
  const mode = viewMode('providers', 'grid');
  ctx.setChrome('Providers', viewToggle('providers', mode)
    + '<button class="btn primary" id="new-provider">+ New provider</button>',
    infoButton(`A <b>provider</b> is an LLM endpoint chats talk to directly — no agent, no CLI runner.
      <b>Ollama</b> points at a local (or LAN) Ollama server; <b>OpenAI-compatible</b> at any API
      speaking the OpenAI chat format (OpenAI itself, a gateway, a local server). Providers are
      global; a conversation with one of their models lives under <b>Sessions → Chats</b>, global or
      inside a project. <b>Test connection</b> fetches the model list from the host; <b>Models</b>
      shows it — and in that list you can also pick the provider's <b>default model</b>, preselected
      for new chats. Deleting a provider also deletes its chats. The grid/list toggle switches the
      layout; ticking several providers brings up a bar to delete them together.
      Providers are for chats only — engine CLIs never read them; for local
      engine setups see <a href="#/howto">Help</a>.`));
  wireViewToggle(() => providersView([], ctx));
  const tagQs = providerTagFilter.length ? `?${tagFilterQuery(providerTagFilter).slice(1)}` : '';
  const providers = await api.get(`/api/model-providers${tagQs}`);
  if (ctx.stale) return;
  ctx.view.innerHTML = `<div class="tag-filter-bar" id="provider-tag-filter" hidden></div>`
    + (providers.length
      ? `${filterBox('providers') + bulkBarHtml({ movable: false })}
         ${mode === 'list'
           ? `<table class="table">
               <thead><tr><th style="width:30px"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Provider</th><th>Type</th><th>Status</th><th>Default model</th><th>Chats</th><th></th></tr></thead>
               <tbody>${providers.map(rowHtml).join('')}</tbody></table>`
           : `<div class="grid">${providers.map(card).join('')}</div>`}`
      : emptyState(providerTagFilter.length ? 'No matching providers' : 'No model providers yet',
          providerTagFilter.length
            ? 'No providers carry the selected tag(s).'
            : 'Add an Ollama or OpenAI-compatible endpoint — nothing is created by default.'));
  wireTagFilterBar(ctx.view.querySelector('#provider-tag-filter'), {
    selected: providerTagFilter,
    onChange: (next) => { providerTagFilter = next; providersView([], ctx); },
  });
  wireFilter(ctx.view, 'providers');
  wireBulkBar(ctx.view, {
    selected: new Set(),
    onDelete: async (ids) => {
      if (!await confirmAction(
        `Delete ${ids.length} provider(s) permanently? Their chats go with them — `
        + 'this cannot be undone.', 'Delete')) return;
      try {
        const r = await api.post('/api/model-providers/bulk-delete', { ids });
        toast(`Deleted ${r.deleted} provider(s)${r.chats ? ` and ${r.chats} chat(s)` : ''}`, 'ok');
      } catch (err) {
        toast(err.message || 'Could not delete the providers', 'err');
        return;
      }
      providersView([], ctx);
    },
  });
  liveProviders = Object.fromEntries(providers.map((p) => [p.id, p]));
  liveCtx = ctx;
  providers.forEach(probeProvider);
  document.getElementById('new-provider').onclick = () => openProviderModal(ctx, null);
  if (ctx.view.dataset.providersWired) return;
  ctx.view.dataset.providersWired = '1';
  ctx.view.addEventListener('click', async (event) => {
    const testBtn = event.target.closest('[data-test]');
    const modelsBtn = event.target.closest('[data-models]');
    const editBtn = event.target.closest('[data-edit]');
    const delBtn = event.target.closest('[data-del]');
    const chatBtn = event.target.closest('[data-new-chat]');
    const byId = liveProviders;
    if (testBtn) {
      const p = byId[testBtn.dataset.test];
      testBtn.disabled = true;
      const pill = document.querySelector(`[data-status-for="${p.id}"]`);
      try {
        const r = await api.post(`/api/model-providers/${p.id}/test`, {});
        if (r.ok) { toast(`Connected — ${r.models.length} model(s) available`, 'ok'); setStatusPill(pill, 'online'); }
        else { toast(r.error || 'Connection failed', 'err'); setStatusPill(pill, 'offline', r.error || ''); }
      } catch (err) {
        toast(err.message || 'Connection failed', 'err');
        setStatusPill(pill, 'offline', err.message || '');
      }
      testBtn.disabled = false;
    } else if (chatBtn) {
      const p = byId[chatBtn.dataset.newChat];
      chatBtn.disabled = true;
      try {
        let model = p.default_model || '';
        if (!model) {   // no default picked yet — start from the first model the host offers
          const models = await api.get(`/api/model-providers/${p.id}/models`);
          model = models?.models?.[0]?.id || '';
        }
        if (!model) {
          toast('This provider has no models — set a default model there first', 'err');
          chatBtn.disabled = false;
          return;
        }
        const chat = await api.post('/api/provider-chats', {
          provider_id: p.id, model, project_id: currentProjectId() || null });
        liveCtx.navigate(`#/sessions/chats/${chat.id}`);
      } catch (err) {
        toast(err.message || 'Could not start the chat', 'err');
      }
      chatBtn.disabled = false;
    } else if (modelsBtn) {
      showModels(byId[modelsBtn.dataset.models]);
    } else if (editBtn) {
      openProviderModal(liveCtx, byId[editBtn.dataset.edit]);
    } else if (delBtn) {
      const p = byId[delBtn.dataset.del];
      if (!await confirmAction(
        `Delete provider “${p.name}”? Its ${p.chats || 0} chat(s) are deleted with it.`,
        'Delete')) return;
      await api.del(`/api/model-providers/${p.id}`);
      toast(`Deleted ${p.name}`, 'ok');
      providersView([], liveCtx);
    }
  });
}
