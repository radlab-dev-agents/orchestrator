import { api } from '../api.js';
import {
  esc, icon, modal, toast, confirmAction, emptyState, viewMode, wireViewToggle, wireFilter,
  infoButton, wireBulkBar, listBar, moreOptions,
} from '../ui.js';
import { currentProjectId, listQuery, scopeChip } from '../context.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';
import { lockModalForm, pinnedFirst, readonlyBadge, thingMenu } from '../marks.js';

let promptTagFilter = [];

// The "Prompts" view — a library of predefined instructions for the chat's
// Draft-flow mode. Picking one in the composer drops its body into the
// message box (the user edits it, then sends), so a prompt is a scenario
// recipe: how to shape the drafted flow, which mechanisms to reach for
// (decision nodes, loops, sub-flows, shared maps, approval gates...), and
// what to propose when the catalog lacks a fit. Scope follows the agents
// and commands: global prompts are offered everywhere, project prompts only
// in their project's context. A starter library ships as a JSON seed and
// loads on first start; from then on this tab is where it is managed.

function bodyPreview(body) {
  const text = (body || '').trim();
  return text.length > 240 ? `${text.slice(0, 240)}…` : text;
}

function promptCard(prompt, projects) {
  return `<div class="card" data-prompt="${prompt.id}" data-filter-name="${esc(prompt.name)}" data-card='[data-act="edit"]' tabindex="0">
    <div class="card-top">
      <input type="checkbox" class="bulk-check" data-bulk-id="${prompt.id}" title="Select prompt">
      <div class="agent-avatar">${icon('prompt', 18)}</div>
      <div class="flex1">
        <b>${esc(prompt.name)}</b>
        <div class="card-meta truncate">${esc(prompt.description || 'No description')}</div>
      </div>
      ${promptMenu(prompt)}
    </div>
    <div class="tiny faint prompt-body">${esc(bodyPreview(prompt.body))}</div>
    <div class="row wrap card-foot card-tags">
      ${readonlyBadge(prompt)}${scopeChip(prompt.project_id, { projects })}
      ${prompt.tags?.length ? renderTags(prompt.tags) : ''}
    </div>
  </div>`;
}

const promptMenu = (prompt) => thingMenu('prompt', prompt, [
  { label: 'Edit', attrs: 'data-act="edit"', icon: 'settings' },
  '-',
  { label: 'Delete', attrs: 'data-act="delete"', icon: 'x', danger: true },
]);

export async function promptsView(_args, ctx) {
  const mode = viewMode('prompts', 'grid');
  ctx.setChrome('Prompts', '<button class="btn primary" id="new-prompt">+ New prompt</button>',
    infoButton(`A ready-made instruction for designing flows in a chat: switch on <b>Draft flow</b> under the
      message box, press <b>Prompts</b>, pick one, add your specifics and send.`));
  wireViewToggle(() => promptsView(_args, ctx));
  const [found, projects] = await Promise.all([
    api.get(`/api/chat-prompts?archived=false&${listQuery()}${tagFilterQuery(promptTagFilter)}`), api.get('/api/projects'),
  ]);
  if (ctx.stale) return;
  const prompts = pinnedFirst(found);

  const listRows = prompts.map((p) => `<tr data-prompt="${p.id}" data-filter-name="${esc(p.name)}" data-card='[data-act="edit"]' tabindex="0">
    <td><input type="checkbox" class="bulk-check" data-bulk-id="${p.id}" title="Select prompt"></td>
    <td><b>${esc(p.name)}</b>
      <div class="card-meta truncate maxw-240">${esc(p.description || '')}</div></td>
    <td class="tiny faint maxw-340 truncate" title="${esc(bodyPreview(p.body))}">${esc(bodyPreview(p.body))}</td>
    <td><span class="row wrap card-tags">${readonlyBadge(p)}${scopeChip(p.project_id, { projects })}${p.tags?.length ? renderTags(p.tags) : ''}</span></td>
    <td class="right nowrap">${promptMenu(p)}</td>
  </tr>`).join('');

  ctx.view.innerHTML = `
    ${listBar({ key: 'prompts', mode, tags: 'prompt-tag-filter', select: true, movable: false,
      archive: 'prompt', archives: 'prompts' })}
    ${prompts.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th class="w-30"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Prompt</th><th>Text</th><th></th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${prompts.map((p) => promptCard(p, projects)).join('')}</div>`)
      : promptTagFilter.length ? emptyState('No matching prompts', 'No prompt carries the selected tags.')
        : emptyState('No prompts yet', 'A recipe you can drop into a chat when you design a flow.',
          { label: 'Create a prompt', click: '#new-prompt' })}
  `;

  wireTagFilterBar(ctx.view.querySelector('#prompt-tag-filter'), {
    selected: promptTagFilter,
    onChange: (next) => { promptTagFilter = next; promptsView(_args, ctx); },
  });
  document.getElementById('new-prompt').onclick = () => openPromptForm(null, ctx, projects);
  wireFilter(ctx.view, 'prompts');
  wireBulkBar(ctx.view, {
    selected: new Set(),
    onDelete: async (ids) => {
      if (!await confirmAction(
        `Delete ${ids.length} prompt(s) permanently? This cannot be undone.`,
        'Delete')) return;
      try {
        const r = await api.post('/api/chat-prompts/bulk-delete', { ids });
        toast(`Deleted ${r.deleted} prompt(s)`, 'ok');
      } catch (err) {
        toast(err.message || 'Could not delete the prompts', 'err');
        return;
      }
      promptsView([], ctx);
    },
  });

  ctx.view.querySelectorAll('[data-prompt]').forEach((card) => {
    const prompt = prompts.find((p) => p.id === card.dataset.prompt);
    // Read-only: Edit opens a locked preview; Delete is a definition edit.
    if (prompt.readonly) card.querySelector('[data-act="delete"]').disabled = true;
    card.querySelector('[data-act="edit"]').onclick = () => openPromptForm(prompt, ctx, projects);
    card.querySelector('[data-act="delete"]').onclick = async () => {
      if (prompt.readonly) { toast('This prompt is read-only — unlock it to edit', 'err'); return; }
      if (!await confirmAction(`Delete the prompt "${prompt.name}"?`, 'Delete')) return;
      try {
        await api.del(`/api/chat-prompts/${prompt.id}`);
        toast('Prompt deleted', 'ok');
      } catch (err) {
        toast(err.message || 'Error', 'err');
      }
      promptsView([], ctx);
    };
  });
}

export function openPromptForm(prompt, ctx, projects = []) {
  // A new prompt joins the current context; an existing one keeps its scope.
  const scopeDefault = prompt ? (prompt.project_id || '') : currentProjectId();
  let tagPicker = null;
  modal({
    title: prompt ? 'Edit prompt' : 'New prompt',
    body: `<label class="field"><span class="lbl">Name</span>
        <input type="text" id="p-name" value="${esc(prompt?.name || '')}" placeholder="e.g. Bugfix pipeline"></label>
      <label class="field"><span class="lbl">Prompt</span>
        <textarea id="p-body" class="minh-260 prose"
          placeholder="What kind of flow should the agent design? Which steps, approvals and commands should it use?">${esc(prompt?.body || '')}</textarea>
        <span class="hint">Lands in the message box when you pick it under Draft flow — you can still edit it there.</span>
      </label>
      ${moreOptions('Description, tags and project', `<label class="field"><span class="lbl">Description</span>
        <input type="text" id="p-desc" value="${esc(prompt?.description || '')}"
          placeholder="When to pick this prompt"></label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="p-tags"></div></div>
      <label class="field"><span class="lbl">Available in</span>
        <select id="p-project">
          <option value="" ${scopeDefault ? '' : 'selected'}>Every project</option>
          ${projects.map((p) => `<option value="${esc(p.id)}" ${scopeDefault === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select></label>`,
    [prompt?.description, ...(prompt?.tags || []).map((t) => t.name),
      scopeDefault && (projects.find((p) => p.id === scopeDefault)?.name || 'one project')])}`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: prompt ? 'Save' : 'Create',
        kind: 'primary',
        onClick: async (overlay) => {
          if (prompt?.readonly) throw new Error('This prompt is read-only — unlock it to edit');
          const name = overlay.querySelector('#p-name').value.trim();
          const body = overlay.querySelector('#p-body').value;
          if (!name) throw new Error('Name is required');
          if (!body.trim()) throw new Error('The prompt body is required');
          const payload = {
            name,
            description: overlay.querySelector('#p-desc').value.trim(),
            body,
            // null = global, an id = the one project this prompt belongs to
            project_id: overlay.querySelector('#p-project').value || null,
          };
          const tagIds = tagPicker ? tagPicker.getIds() : (prompt?.tags || []).map((t) => t.id);
          if (!prompt) payload.tag_ids = tagIds;
          else if (!sameIdSet(tagIds, (prompt?.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
          if (prompt) await api.patch(`/api/chat-prompts/${prompt.id}`, payload);
          else await api.post('/api/chat-prompts', payload);
          toast(prompt ? 'Prompt saved' : 'Prompt created', 'ok');
          promptsView([], ctx);
        },
      },
    ],
    onMount: (overlay) => {
      const host = overlay.querySelector('#p-tags');
      if (host) tagPicker = mountTagPicker(host, { initial: prompt?.tags || [] });
      if (prompt?.readonly) lockModalForm(overlay, 'This prompt');
      else overlay.querySelector('#p-name').focus();
    },
    onClose: () => tagPicker?.destroy(),
  });
}
