import { api } from '../api.js';
import { esc, icon, modal, closeModal, promptText, confirmAction, emptyState, toast, viewMode, viewToggle, wireViewToggle,
         filterBox, wireFilter } from '../ui.js';
import { currentProjectId, getProjects } from '../context.js';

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
  return `<div class="row wrap card-tags" style="margin:10px 0 8px">${shown.map((node) => `
    <span class="chip" title="${esc(node.kind || 'agent')}">
      ${KIND_ICON[node.kind] || ''} ${esc((node.label || node.key || '').slice(0, 24))}
    </span>`).join('')}
    ${rest > 0 ? `<span class="chip">+${rest}</span>` : ''}
  </div>`;
}

function groupCard(template, projectName = null) {
  const kinds = (template.kinds || []).join(' · ') || 'agent';
  const scope = template.project_id
    ? `<span class="chip proj" title="Belongs to a project">${icon('folder', 11)}<span class="chip-lbl">${esc(projectName || 'project')}</span></span>`
    : `<span class="chip glob" title="Shared library — visible to every project">${icon('globe', 11)}<span class="chip-lbl">global</span></span>`;
  return `<div class="card" data-group="${esc(template.id)}" data-filter-name="${esc(template.name)}">
    <div class="row">
      <div class="agent-avatar">${icon('flow', 18)}</div>
      <div class="flex1">
        <b>${esc(template.name)}</b>
        <div class="tiny faint">${esc(template.description || 'no description')}</div>
      </div>
    </div>
    ${members(template)}
    <div class="row wrap card-tags" style="margin-bottom:10px">
      ${scope}
      <span class="chip">${template.node_count} node(s)</span>
      <span class="chip">${template.edge_count} edge(s)</span>
      <span class="chip">${esc(kinds)}</span>
      <span class="chip" title="Created">${esc(when(template.created_at))}</span>
    </div>
    <div class="row card-foot">
      <button class="btn small" data-act="rename">Rename</button>
      <button class="btn small" data-act="insert" title="Open the flow editor and pick it from the palette">Use in a flow…</button>
      <button class="btn small danger right" data-act="delete">Delete</button>
    </div>
  </div>`;
}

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
    flows = await api.get(projectId
      ? `/api/flows?project_id=${encodeURIComponent(projectId)}` : '/api/flows');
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
  const list = flows.map((flow) => `<button type="button" class="btn" data-flow="${esc(flow.id)}"
      style="justify-content:flex-start;text-align:left;margin-bottom:6px;width:100%">
      ${icon('flow', 13)} <span class="flex1">${esc(flow.name)}</span>
      <span class="tiny faint">${flow.nodes ?? ''}</span>
    </button>`).join('');
  modal({
    title: `Put “${template.name}” into a flow`,
    body: `<p class="hint" style="margin-bottom:10px">Pick the flow — its editor opens with the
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
  ctx.setChrome('Groups', viewToggle('groups', mode)
    + '<button class="btn primary" id="to-flows">Create one in the flow editor</button>');
  wireViewToggle(() => groupsView(_args, ctx));
  const projectId = currentProjectId();
  // The palette rule, mirrored: a project sees its own groups + the shared
  // library; Global shows the shared library only.
  const [templates, projects] = await Promise.all([
    api.get(projectId ? `/api/node-groups?project_id=${encodeURIComponent(projectId)}` : '/api/node-groups'),
    api.get('/api/projects'),
  ]);
  if (ctx.stale) return;
  const projectName = (id) => (projects.length ? projects : getProjects())
    .find((p) => p.id === id)?.name || 'project';

  // The same groups as one row each — all three data-act buttons the bindings
  // below expect, so either layout wires up identically.
  const listRows = templates.map((t) => {
    const scope = t.project_id
      ? `<span class="chip proj" title="Belongs to a project">${icon('folder', 11)}<span class="chip-lbl">${esc(projectName(t.project_id))}</span></span>`
      : `<span class="chip glob" title="Shared library — visible to every project">${icon('globe', 11)}<span class="chip-lbl">global</span></span>`;
    return `<tr data-group="${esc(t.id)}" data-filter-name="${esc(t.name)}">
      <td><b>${esc(t.name)}</b>
        <div class="tiny faint" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:260px">${esc(t.description || 'no description')}</div></td>
      <td class="tiny" style="white-space:nowrap">${esc((t.kinds || []).join(' · ') || 'agent')}
        <span class="chip">${t.node_count} node(s)</span>
        <span class="chip">${t.edge_count} edge(s)</span></td>
      <td class="tiny" style="white-space:nowrap">${scope}
        <span class="chip" title="Created">${esc(when(t.created_at))}</span></td>
      <td class="right" style="white-space:nowrap">
        <button class="btn small" data-act="rename">Rename</button>
        <button class="btn small" data-act="insert" title="Open the flow editor and pick it from the palette">Use in a flow…</button>
        <button class="btn small danger" data-act="delete">Delete</button>
      </td>
    </tr>`;
  }).join('');

  ctx.view.innerHTML = `
    <div class="notice" style="margin-bottom:14px">
      A group is a piece of a flow you build once and drop into any other flow.
      You make one in the editor: select a few nodes (Ctrl+click or Shift+drag) →
      right-click → <b>Save selection as a group</b>. A group saved in a project
      belongs to it (global groups form the shared library). From here you can
      <b>rename</b> it or <b>delete</b> it. Deleting removes it from this shelf only —
      flows that already use those nodes keep them, because an inserted group is
      copied, not linked.
    </div>
    ${projectId ? '' : '<div class="notice warn" style="margin-bottom:14px"><b>Global library</b> — project groups are visible inside their project.</div>'}
    ${templates.length ? filterBox('groups') : ''}
    ${templates.length
      ? (mode === 'list'
        ? `<table class="table">
            <thead><tr><th>Group</th><th>Contents</th><th>Scope</th><th></th></tr></thead>
            <tbody>${listRows}</tbody></table>`
        : `<div class="grid">${templates.map((t) => groupCard(t, projectName(t.project_id))).join('')}</div>`)
      : emptyState('The group library is empty',
        'Open a flow, select a few nodes, right-click and save them as a group — it lands here and becomes insertable into every other flow.')}
  `;

  document.getElementById('to-flows').onclick = () => ctx.navigate('#/flows');
  wireFilter(ctx.view, 'groups');

  ctx.view.querySelectorAll('[data-group]').forEach((card) => {
    const template = templates.find((t) => t.id === card.dataset.group);
    if (!template) return;

    card.querySelector('[data-act="rename"]').onclick = async () => {
      const name = await promptText({
        title: 'Rename group',
        label: 'Group name',
        value: template.name,
        hint: 'Flows that already hold this group keep their own frame name.',
        okLabel: 'Rename',
      });
      if (!name || name === template.name) return;
      try {
        await api.patch(`/api/node-groups/${template.id}`, { name });
        toast('Group renamed', 'ok');
      } catch (err) {
        toast(err.message || 'Error', 'err');
      }
      groupsView([], ctx);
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
