import { api } from '../api.js';
import {
  esc, icon, modal, closeModal, confirmAction, emptyState, toast, viewMode, wireViewToggle,
  wireFilter, infoButton, listBar,
} from '../ui.js';
import { currentProjectId, getProjects } from '../context.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';
import { pinnedFirst, thingMenu } from '../marks.js';

let groupTagFilter = [];

// The "Groups" view — the library of reusable pieces of a flow.
//
// A group is created where it belongs: in the editor, from a selection (select a few
// nodes → right-click → *Save selection as a group*). This view is the shelf: it shows
// what is in the library, what a group contains, and lets you **rename** or **delete**
// it — the two things that need a home outside the canvas.
//
// Scope is dual: a group is either global (the shared library, shown to every
// project) or belongs to one project (saved from that project's editor). In a
// project context the shelf shows both; in Global it shows only the shared one.

const KIND_ICON = {
  agent: icon('agent', 11),
  approval: icon('approval', 11),
  script: icon('script', 11),
  note: icon('note', 11),
};

function when(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' });
}

/** The member nodes as small chips — enough to recognise the group without the canvas. */
function members(template) {
  const nodes = template.nodes || [];
  const shown = nodes.slice(0, 6);
  const rest = nodes.length - shown.length;
  return `<div class="row wrap card-tags mt-12 mb-8">${shown.map((node) => `
    <span class="chip" title="${esc(node.kind || 'agent')}">
      ${KIND_ICON[node.kind] || ''} ${esc((node.label || node.key || '').slice(0, 24))}
    </span>`).join('')}
    ${rest > 0 ? `<span class="chip">+${rest}</span>` : ''}
  </div>`;
}

function groupCard(template, projectName = null) {
  const scope = template.project_id
    ? `<span class="chip proj" title="Belongs to a project">${icon('folder', 11)}<span class="chip-lbl">${esc(projectName || 'project')}</span></span>`
    : `<span class="chip glob" title="Shared library — visible to every project">${icon('globe', 11)}<span class="chip-lbl">global</span></span>`;
  return `<div class="card" data-group="${esc(template.id)}" data-filter-name="${esc(template.name)}" data-card='[data-act="rename"]' tabindex="0">
    <div class="card-top">
      <div class="agent-avatar">${icon('flow', 18)}</div>
      <div class="flex1">
        <b>${esc(template.name)}</b>
        <div class="card-meta truncate">${template.node_count} ${template.node_count === 1 ? 'step' : 'steps'}${template.description ? ` · ${esc(template.description)}` : ''}</div>
      </div>
      ${groupMenu(template)}
    </div>
    ${members(template)}
    <div class="row wrap card-foot">
      <button class="btn small" data-act="insert" title="Pick a flow — the group waits in its left column">Use in a flow</button>
      <span class="row wrap card-tags">${scope}${template.tags?.length ? renderTags(template.tags) : ''}</span>
    </div>
  </div>`;
}

const groupMenu = (template) => thingMenu('group', template, [
  { label: 'Edit', attrs: 'data-act="rename"', icon: 'settings' },
  '-',
  { label: 'Delete', attrs: 'data-act="delete"', icon: 'x', danger: true },
]);

/**
 * "Use in a flow…" — pick the flow, land in its editor. There the group waits under
 * *Groups* in the left column (drag it in or double-click it); inserting for the user
 * would mean guessing where the nodes should land.
 */
async function openFlowPicker(template, ctx) {
  let flows = [];
  try {
    // Inside a project, only its flows and the global ones are offered. A global
    // group drops into any of them; a project group stays with its own project's
    // flows — the editor of any other flow does not list it.
    const projectId = currentProjectId();
    flows = await api.get(`/api/flows?archived=false${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ''}`);
    if (template.project_id) {
      flows = flows.filter((flow) => flow.project_id === template.project_id);
    }
  } catch (err) {
    toast(err.message || 'Error', 'err');
    return;
  }
  if (!flows.length) {
    toast('No flows yet — create one first', 'err');
    return;
  }
  const list = flows.map((flow) => `<button type="button" class="btn justify-start text-left mb-6 w-full" data-flow="${esc(flow.id)}">
      ${icon('flow', 13)} <span class="flex1">${esc(flow.name)}</span>
      <span class="tiny faint">${flow.nodes ?? ''}</span>
    </button>`).join('');
  modal({
    title: `Put “${template.name}” into a flow`,
    body: `<p class="hint mb-12">Pick the flow — its editor opens with the
      group waiting under <b>Groups</b> in the left column.</p>${list}`,
    actions: [{ label: 'Cancel', kind: 'ghost' }],
    onMount: (root) => {
      root.querySelectorAll('[data-flow]').forEach((btn) => {
        btn.onclick = () => {
          closeModal();
          ctx.navigate(`#/flows/${btn.dataset.flow}`);
        };
      });
    },
  });
}

export async function groupsView(_args, ctx) {
  const mode = viewMode('groups', 'grid');
  ctx.setChrome('Groups', '<button class="btn primary" id="to-flows">Open flows</button>',
    infoButton(`A group is a piece of a flow you can drop into any other flow. To make one, open a flow, select
      a few steps (Ctrl+click), right-click and choose <b>Save selection as a group</b>. A dropped group is a copy:
      changing or deleting it here leaves your flows alone.`));
  wireViewToggle(() => groupsView(_args, ctx));
  const projectId = currentProjectId();
  // The palette rule, mirrored: a project sees its own groups + the shared
  // library; Global shows the shared library only.
  const tagQs = tagFilterQuery(groupTagFilter);
  const groupsUrl = projectId
    ? `/api/node-groups?archived=false&project_id=${encodeURIComponent(projectId)}${tagQs}`
    : `/api/node-groups?archived=false${tagQs}`;
  const [found, projects] = await Promise.all([
    api.get(groupsUrl),
    api.get('/api/projects'),
  ]);
  if (ctx.stale) return;
  const templates = pinnedFirst(found);
  const projectName = (id) => (projects.length ? projects : getProjects())
    .find((p) => p.id === id)?.name || 'project';

  const listRows = templates.map((t) => {
    const scope = t.project_id
      ? `<span class="chip proj" title="Belongs to a project">${icon('folder', 11)}<span class="chip-lbl">${esc(projectName(t.project_id))}</span></span>`
      : `<span class="chip glob" title="Shared library — visible to every project">${icon('globe', 11)}<span class="chip-lbl">global</span></span>`;
    return `<tr data-group="${esc(t.id)}" data-filter-name="${esc(t.name)}" data-card='[data-act="rename"]' tabindex="0">
      <td><b>${esc(t.name)}</b>
        <div class="card-meta truncate maxw-260">${esc(t.description || '')}</div></td>
      <td class="tiny nowrap">${t.node_count} ${t.node_count === 1 ? 'step' : 'steps'}</td>
      <td><span class="row wrap card-tags">${scope}${t.tags?.length ? renderTags(t.tags) : ''}</span></td>
      <td class="tiny faint nowrap">${esc(when(t.created_at))}</td>
      <td class="right nowrap"><button class="btn small" data-act="insert">Use in a flow</button> ${groupMenu(t)}</td>
    </tr>`;
  }).join('');

  ctx.view.innerHTML = `
    ${listBar({ key: 'groups', mode, tags: 'group-tag-filter', archives: 'groups' })}
    ${templates.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th>Group</th><th>Size</th><th></th><th>Created</th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${templates.map((t) => groupCard(t, projectName(t.project_id))).join('')}</div>`)
      : groupTagFilter.length ? emptyState('No matching groups', 'No group carries the selected tags.')
        : emptyState('No groups yet', 'Open a flow, select a few steps, right-click and save them as a group. Then you can drop them into any other flow.',
          { label: 'Open flows', href: '#/flows' })}
  `;

  wireTagFilterBar(ctx.view.querySelector('#group-tag-filter'), {
    selected: groupTagFilter,
    onChange: (next) => { groupTagFilter = next; groupsView(_args, ctx); },
  });
  document.getElementById('to-flows').onclick = () => ctx.navigate('#/flows');
  wireFilter(ctx.view, 'groups');

  ctx.view.querySelectorAll('[data-group]').forEach((card) => {
    const template = templates.find((t) => t.id === card.dataset.group);
    if (!template) return;

    card.querySelector('[data-act="rename"]').onclick = () => {
      let tagPicker = null;
      modal({
        title: 'Edit group',
        body: `<label class="field"><span class="lbl">Group name</span>
            <input type="text" id="g-name" value="${esc(template.name)}">
            <span class="hint">Flows that already hold this group keep their own frame name.</span></label>
          <label class="field"><span class="lbl">Description</span>
            <input type="text" id="g-desc" value="${esc(template.description || '')}" placeholder="Optional description"></label>
          <div class="field"><span class="lbl">Tags</span>
            <div id="g-tags"></div>
            <span class="hint">Press Enter or a comma to add a tag; unknown names are created on the fly.</span></div>`,
        onMount: (overlay) => {
          const host = overlay.querySelector('#g-tags');
          if (host) tagPicker = mountTagPicker(host, { initial: template.tags || [] });
          overlay.querySelector('#g-name').focus();
        },
        onClose: () => tagPicker?.destroy(),
        actions: [
          { label: 'Cancel', kind: 'ghost' },
          {
            label: 'Save', kind: 'primary',
            onClick: async (overlay) => {
              const name = overlay.querySelector('#g-name').value.trim();
              if (!name) throw new Error('Group name is required');
              const description = overlay.querySelector('#g-desc').value.trim();
              const payload = { name, description };
              const tagIds = tagPicker ? tagPicker.getIds() : (template.tags || []).map((t) => t.id);
              if (!sameIdSet(tagIds, (template.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
              await api.patch(`/api/node-groups/${template.id}`, payload);
              toast('Group saved', 'ok');
              groupsView([], ctx);
            },
          },
        ],
      });
    };

    card.querySelector('[data-act="insert"]').onclick = () => openFlowPicker(template, ctx);

    card.querySelector('[data-act="delete"]').onclick = async () => {
      if (!await confirmAction(
        `Delete “${template.name}” from the library? Flows that already use it keep their nodes.`,
        'Delete')) return;
      try {
        await api.del(`/api/node-groups/${template.id}`);
        toast('Group deleted', 'ok');
      } catch (err) {
        toast(err.message || 'Error', 'err');
      }
      groupsView([], ctx);
    };
  });
}
