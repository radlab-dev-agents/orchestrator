import { api } from '../api.js';
import { esc, icon, modal, toast, confirmAction, emptyState, viewMode, viewToggle, wireViewToggle,
         filterBox, wireFilter, infoButton, bulkBarHtml, wireBulkBar } from '../ui.js';
import { currentProjectId, currentProject, ctxQuery, scopeChip } from '../context.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';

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
  return `<div class="card" data-prompt="${prompt.id}" data-filter-name="${esc(prompt.name)}">
    <div class="row">
      <input type="checkbox" class="bulk-check" data-bulk-id="${prompt.id}" title="Select prompt">
      <div class="agent-avatar">${icon('prompt', 18)}</div>
      <div class="flex1">
        <b>${esc(prompt.name)}</b>
        <div class="tiny faint" style="min-height:30px">${esc(prompt.description || 'no description')}</div>
      </div>
    </div>
    <div class="tiny faint prompt-body">${esc(bodyPreview(prompt.body))}</div>
    <div class="row wrap card-tags" style="margin-bottom:10px">
      ${scopeChip(prompt.project_id, { projects })}
      <span class="chip">${prompt.body.length} chars</span>
      ${prompt.tags?.length ? renderTags(prompt.tags) : ''}
    </div>
    <div class="row wrap card-foot">
      <button class="btn small" data-act="edit">Edit</button>
      <button class="btn small danger right" data-act="delete">Delete</button>
    </div>
  </div>`;
}

export async function promptsView(_args, ctx) {
  const mode = viewMode('prompts', 'grid');
  const projectId = currentProjectId();
  const projectName = currentProject()?.name || 'project';
  ctx.setChrome('Prompts', viewToggle('prompts', mode)
    + '<button class="btn primary" id="new-prompt">+ New prompt</button>', infoButton(`A prompt is a ready-made instruction for the chat's <b>Draft flow</b> mode: in the composer, while Draft flow is on, the <b>Prompts</b> button lists this library and the picked body lands in the message box — edit it, add your specifics, send.
      Good prompts describe the whole recipe: the shape of the flow, where decision nodes, loops, sub-flows, fan-out, shared maps and approval gates belong, which commands to run, and when to propose a new agent/command definition instead of forcing a catalog fit.
      ${projectId
        ? `Scope: only the prompts of <b>${esc(projectName)}</b> are listed here — global prompts are offered in every chat's picker.`
        : 'Scope: you are in <b>Global</b> context — only global prompts are listed; project prompts show up when that project is selected.'}`));
  wireViewToggle(() => promptsView(_args, ctx));
  // The list shows only the context's own prompts (strict), like agents:
  // a project lists its own, Global lists the global library only.
  const [prompts, projects] = await Promise.all([
    api.get(`/api/chat-prompts?${ctxQuery()}&strict=true${tagFilterQuery(promptTagFilter)}`), api.get('/api/projects'),
  ]);
  if (ctx.stale) return;

  // The same prompts as one row each — both data-act buttons live in the row,
  // so the bindings below work in either layout. The first column is the bulk
  // checkbox, matching the cards.
  const listRows = prompts.map((p) => `<tr data-prompt="${p.id}" data-filter-name="${esc(p.name)}">
    <td><input type="checkbox" class="bulk-check" data-bulk-id="${p.id}" title="Select prompt"></td>
    <td><b>${esc(p.name)}</b>
      <div class="tiny faint" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:240px">${esc(p.description || 'no description')}</div>
      ${p.tags?.length ? `<div style="margin-top:4px">${renderTags(p.tags)}</div>` : ''}</td>
    <td class="tiny faint" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
      title="${esc(bodyPreview(p.body))}">${esc(bodyPreview(p.body))}</td>
    <td class="tiny" style="white-space:nowrap">${scopeChip(p.project_id, { projects })}
      <span class="chip">${p.body.length} chars</span></td>
    <td class="right" style="white-space:nowrap">
      <button class="btn small" data-act="edit">Edit</button>
      <button class="btn small danger" data-act="delete">Delete</button>
    </td>
  </tr>`).join('');

  ctx.view.innerHTML = `
    <div class="tag-filter-bar" id="prompt-tag-filter" hidden></div>
    ${prompts.length ? filterBox('prompts') + bulkBarHtml({ movable: false }) : ''}
    ${prompts.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th style="width:30px"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Prompt</th><th>Body</th><th>Scope</th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${prompts.map((p) => promptCard(p, projects)).join('')}</div>`)
      : emptyState(promptTagFilter.length ? 'No matching prompts' : 'No prompts yet',
        promptTagFilter.length
          ? 'No prompts carry the selected tag(s).'
          : projectId
            ? `This project has no prompts of its own — global ones are offered in the chat picker. Create one that captures how this project likes its flows drafted.`
            : 'Create your first prompt — a recipe that drops into the chat while Draft flow is on.')}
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
    card.querySelector('[data-act="edit"]').onclick = () => openPromptForm(prompt, ctx, projects);
    card.querySelector('[data-act="delete"]').onclick = async () => {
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
        <input type="text" id="p-name" value="${esc(prompt?.name || '')}"
          placeholder="e.g. Bugfix pipeline">
        <span class="hint">Shown in the composer's Prompts menu.</span>
      </label>
      <label class="field"><span class="lbl">Scope</span>
        <select id="p-project">
          <option value="" ${scopeDefault ? '' : 'selected'}>Global — offered in every project</option>
          ${projects.map((p) => `<option value="${esc(p.id)}" ${scopeDefault === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select>
        <span class="hint">A <b>global</b> prompt is offered in every chat. One bound to a
          <b>project</b> appears only while that project is the context.</span>
      </label>
      <label class="field"><span class="lbl">Description</span>
        <input type="text" id="p-desc" value="${esc(prompt?.description || '')}"
          placeholder="One line saying when to pick this prompt"></label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="p-tags"></div>
        <span class="hint">Press Enter or a comma to add a tag; unknown names are created on the fly.</span></div>
      <label class="field"><span class="lbl">Prompt (the instruction)</span>
        <textarea id="p-body" style="min-height:260px"
          placeholder="Describe the recipe: the flow shape, gates, loops, commands, what to propose when the catalog lacks a fit...">${esc(prompt?.body || '')}</textarea>
        <span class="hint">Inserted into the message box while Draft flow is on — the user
          edits it before sending. Speak to the drafting agent: it already receives the
          catalog (agents, commands, flows, maps) in its system prompt.</span>
      </label>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: prompt ? 'Save' : 'Create',
        kind: 'primary',
        onClick: async (overlay) => {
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
      overlay.querySelector('#p-name').focus();
    },
    onClose: () => tagPicker?.destroy(),
  });
}
