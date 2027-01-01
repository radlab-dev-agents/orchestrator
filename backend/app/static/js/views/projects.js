import { api } from '../api.js';
import { dirPickerButton, dirPickerPanel, wireDirPicker } from '../dir-picker.js';
import { approvalRowHtml, wireApprovals } from '../approvals.js';
import {
  esc, modal, toast, confirmAction, emptyState, fmtTime, statusBadge, icon, approvalChip,
  viewMode, wireViewToggle, wireFilter, infoButton, wireBulkBar, bulkReport, card, listBar,
   moreOptions,
} from '../ui.js';
import { setProjectId, currentProjectId } from '../context.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';
import { inSight, pinnedFirst, pinToggle, thingMenu } from '../marks.js';

let projectTagFilter = [];

/**
 * Projects — the unit of work. The list shows every project with its
 * repositories, paths and counters; the detail page is the home of one project
 * (sessions, flows, plans and runs live inside it). Creating a project also
 * switches the context, so the next thing you make already belongs to it.
 */
let pollTimer = null;

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

// The project's website — distinct from the repository URL in `repos`. An
// external link, shown only when set.
function websiteHtml(p) {
  const website = (p?.website || '').trim();
  if (!website) return '';
  return `<a class="proj-website tiny faint mono no-underline" href="${esc(website)}" target="_blank"
    rel="noopener noreferrer" title="Website: ${esc(website)}">${icon('globe', 11)} ${esc(website)}</a>`;
}

function runStatusChip(counts = {}) {
  const activeRuns = Number(counts.active_runs || 0);
  if (activeRuns > 0) {
    const label = activeRuns > 1 ? `running (${activeRuns})` : 'running';
    return `<span class="chip running" title="${activeRuns} active run${activeRuns === 1 ? '' : 's'} in this project">${icon('runs', 11)}<span class="chip-lbl">${label}</span></span>`;
  }
  return `<span class="chip idle" title="No active runs in this project">${icon('clock', 11)}<span class="chip-lbl">not running</span></span>`;
}

export async function projectsView(args, ctx) {
  stopPoll();
  const projectId = args[0];
  if (projectId) return projectDetail(projectId, ctx);

  const mode = viewMode('projects', 'list');
  ctx.setChrome('Projects', '<button class="btn primary" id="new-project">+ New project</button>',
    infoButton(`A project is a folder with your code. Chats, flows and runs belong to the project picked at the top of the
      sidebar; <b>global</b> agents and flows can be used in every one.`));
  wireViewToggle(() => projectsView(args, ctx));
  const projects = pinnedFirst(await api.get(`/api/projects?archived=false${tagFilterQuery(projectTagFilter)}`));
  if (ctx.stale) return;

  const active = currentProjectId();

  const projectMenu = (p) => thingMenu('project', p, [
    { label: 'Open', attrs: `data-open="${esc(p.id)}"`, icon: 'folder' },
    p.id !== active && { label: 'Work in this project', attrs: `data-ctx="${esc(p.id)}"`, icon: 'check' },
    '-',
    { label: 'Delete', attrs: `data-del="${esc(p.id)}"`, icon: 'x', danger: true },
  ]);
  // Only what needs attention or is happening right now earns a chip.
  const projectState = (p) => {
    const counts = p.counts || {};
    return `${p.id === active ? `<span class="chip proj">${icon('check', 10)}<span class="chip-lbl">current</span></span>` : ''}
      ${approvalChip(counts.waiting_approvals)}
      ${Number(counts.active_runs || 0) ? runStatusChip(counts) : ''}
      ${p.exists ? (p.is_git ? '' : '<span class="chip warn" title="Without git an agent works directly on your files">no git</span>') : '<span class="chip err">folder missing</span>'}
      ${p.tags?.length ? renderTags(p.tags) : ''}`;
  };
  const projectCounts = (p) => {
    const c = p.counts || {};
    return [[c.sessions, 'chat'], [c.flows, 'flow'], [c.runs, 'run']]
      .map(([n, word]) => `${n ?? 0} ${word}${n === 1 ? '' : 's'}`).join(' · ');
  };

  const listHtml = `<table class="table">
    <thead><tr><th class="w-30"><input type="checkbox" class="bulk-check-all" title="Select all"></th><th>Project</th><th></th><th></th><th></th></tr></thead>
    <tbody>${projects.map((p) => `<tr data-filter-name="${esc(p.name)}" data-card="[data-open]" tabindex="0">
      <td><input type="checkbox" class="bulk-check" data-bulk-id="${esc(p.id)}" title="Select project"></td>
      <td><b>${esc(p.name)}</b>
        <div class="card-meta mono truncate maxw-440" title="${esc(p.root_path)}">${esc(p.root_path)}</div></td>
      <td><span class="row wrap card-tags">${projectState(p)}</span></td>
      <td class="tiny faint nowrap">${projectCounts(p)}</td>
      <td class="right nowrap">${projectMenu(p)}</td></tr>`).join('')}</tbody></table>`;

  const gridHtml = `<div class="grid">${projects.map((p) => `
    <div class="card" data-filter-name="${esc(p.name)}" data-card="[data-open]" tabindex="0">
      <div class="card-top"><input type="checkbox" class="bulk-check" data-bulk-id="${esc(p.id)}" title="Select project">
        <div class="agent-avatar">${icon('folder', 18)}</div>
        <div class="flex1"><b>${esc(p.name)}</b><div class="card-meta">${projectCounts(p)}</div></div>
        ${projectMenu(p)}</div>
      <p class="card-desc">${esc(p.description || 'No description')}</p>
      <div class="card-meta mono truncate mb-8" title="${esc(p.root_path)}">${esc(p.root_path)}</div>
      <div class="row wrap card-foot card-tags">${projectState(p)}</div>
    </div>`).join('')}</div>`;

  ctx.view.innerHTML = `
    ${listBar({ key: 'projects', mode, tags: 'project-tag-filter', select: true, movable: false,
      archive: 'project', archives: 'projects' })}
    ${projects.length ? (mode === 'list' ? listHtml : gridHtml)
      : projectTagFilter.length ? emptyState('No matching projects', 'No project carries the selected tags.')
        : emptyState('No projects yet', 'Add the folder with your code — a git repository works best.',
          { label: 'Add a project', click: '#new-project' })}`;

  wireTagFilterBar(ctx.view.querySelector('#project-tag-filter'), {
    selected: projectTagFilter,
    onChange: (next) => { projectTagFilter = next; projectsView(args, ctx); },
  });
  wireFilter(ctx.view, 'projects');
  wireBulkBar(ctx.view, {
    selected: new Set(),
    onDelete: async (ids) => {
      if (!await confirmAction(
        `Delete ${ids.length} project(s)? Their chats stay, without a project. `
        + 'A project that still has flows or plans is not deleted.', 'Delete')) return;
      const wasCurrent = ids.includes(currentProjectId());
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.del(`/api/projects/${id}`))), 'project', () => {
          window.dispatchEvent(new Event('orch:projects'));
          if (wasCurrent) setProjectId('');
          projectsView([], ctx);
        });
    },
  });
  const open = (id) => { setProjectId(id); ctx.navigate(`#/projects/${id}`); };
  ctx.view.querySelectorAll('[data-open]').forEach((btn) => {
    btn.onclick = () => open(btn.dataset.open);
  });
  ctx.view.querySelectorAll('[data-ctx]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();
      setProjectId(btn.dataset.ctx);
      toast('Now working in this project', 'ok');
    };
  });
  ctx.view.querySelectorAll('[data-del]').forEach((btn) => {
    btn.onclick = async (event) => {
      event.stopPropagation();
      const id = btn.dataset.del;
      if (!await confirmAction(
        'Delete this project? Your files and its chats stay; its flows and plans '
        + 'must be deleted or moved first.', 'Delete')) return;
      try {
        await api.del(`/api/projects/${id}`);
        toast('Project deleted', 'ok');
        window.dispatchEvent(new Event('orch:projects'));
        if (currentProjectId() === id) setProjectId('');
        projectsView([], ctx);
      } catch (err) {
        toast(err.message || 'Could not delete the project', 'err');
      }
    };
  });
  document.getElementById('new-project').onclick = () => projectFormModal(null, ctx);

  if (projects.some((p) => (p.counts?.active_runs || 0) > 0 || (p.counts?.waiting_approvals || 0) > 0)) {
    pollTimer = setInterval(() => {
      if (ctx.stale) { stopPoll(); return; }
      if (document.querySelector('#modal-root .overlay')) return;
      projectsView([], ctx);
    }, 5000);
  }
}

// --------------------------------------------------------------------------- //
//  Detail
// --------------------------------------------------------------------------- //
async function projectDetail(projectId, ctx) {
  stopPoll();                     // this view runs its own poll while something waits
  const project = await api.get(`/api/projects/${projectId}`);
  if (ctx.stale) return;
  const [flows, sessions, runs, chains, scopedAgents, pending] = await Promise.all([
    api.get(`/api/flows?project_id=${encodeURIComponent(projectId)}`),
    api.get(`/api/sessions?archived=false&origin=chat&project_id=${encodeURIComponent(projectId)}&limit=8`),
    api.get(`/api/flow-runs?archived=false&project_id=${encodeURIComponent(projectId)}&limit=8`),
    api.get(`/api/flow-chains?archived=false&project_id=${encodeURIComponent(projectId)}`),
    // the global library plus this project's own agents
    api.get(`/api/agents?archived=false&project_id=${encodeURIComponent(projectId)}`),
    // what is waiting for a human right now — the section below
    api.get(`/api/approvals/pending?project_id=${encodeURIComponent(projectId)}`),
  ]);
  if (ctx.stale) return;
  const counts = project.counts || {};
  const ownAgents = scopedAgents.filter((a) => !a.is_archived && a.project_id === projectId);
  const repos = (project.repos || []).length
    ? project.repos : [{ path: project.root_path, branch: '' }];
  const isCtx = currentProjectId() === projectId;

  const flowsById = Object.fromEntries(flows.map((f) => [f.id, f]));
  // the list and its count are about the project's own flows (not the global ones)
  const ownFlows = inSight(flows).filter((f) => f.project_id === projectId);
  ctx.setChrome(`${project.name}`, `
    <button class="btn" id="p-ctx">${isCtx ? `${icon('check', 13)} Working here` : 'Work here'}</button>
    <button class="btn" id="p-edit">Edit</button>
    <button class="btn primary" id="p-new-flow">+ New flow</button>
    ${thingMenu('project', project, [], { pin: false })}`,
    infoButton(`Everything about this project in one place. <b>Work here</b> makes it the current project: new chats, flows and runs will belong to it.`),
    pinToggle('project', project));

  ctx.view.innerHTML = `
    <div class="proj-hero">
      <div class="proj-ico">${icon('folder', 22)}</div>
      <div class="flex1">
        <h2>${esc(project.name)}</h2>
        ${project.description ? `<div class="muted tiny mt-2">${esc(project.description)}</div>` : ''}
        <div class="row wrap card-tags mt-8">
          <span class="proj-path" title="${esc(project.root_path)}">${esc(project.root_path)}</span>
          ${websiteHtml(project)}
          ${runStatusChip(counts)}
          <span id="p-approval-chip">${approvalChip(counts.waiting_approvals)}</span>
          ${project.is_git ? '<span class="chip ok">git</span>' : '<span class="chip warn">no git</span>'}
          ${project.exists ? '' : '<span class="chip warn">path missing</span>'}
          ${project.default_cwd ? `<span class="chip">cwd: ${esc(project.default_cwd)}</span>` : ''}
          ${project.tags?.length ? renderTags(project.tags) : ''}
        </div>
      </div>
    </div>

    <div class="proj-tabs" id="proj-tabs">
      <div class="tab on" data-tab="overview">Overview</div>
      <div class="tab" data-tab="sessions">Chats <span class="n">${counts.chats ?? counts.sessions ?? 0}</span></div>
      <div class="tab" data-tab="flow-sessions">Flow chats <span class="n">${counts.flow_sessions ?? 0}</span></div>
      <div class="tab" data-tab="agents">Agents <span class="n">${ownAgents.length}</span></div>
      <div class="tab" data-tab="flows">Flows <span class="n">${counts.flows ?? 0}</span></div>
      <div class="tab" data-tab="plans">Plans <span class="n">${counts.plans ?? 0}</span></div>
      <div class="tab" data-tab="runs">Runs <span class="n">${counts.runs ?? 0}</span></div>
    </div>

    ${card({ id: 'p-approvals', cls: 'attention mb-16', hidden: !pending.length, icon: 'approval', title: 'Needs your approval',
      actions: '<span class="tiny faint right">the work stops until a human decides</span>',
      body: `<div id="p-approval-rows">${pending.map(approvalRowHtml).join('')}</div>` })}

    <div class="proj-grid2">
      <div class="flex flex-col gap-16 minw-0">
        ${card({ title: 'Repositories', headCls: 'row mb-8',
          actions: '<button class="btn small ghost right" id="p-repos">Edit</button>',
          body: `<table class="table"><tbody>
            ${repos.map((r) => `<tr>
              <td>${r.url ? `<b class="mono">${esc(r.url)}</b>` : '<b>local only</b>'}
                <div class="tiny mono faint">${esc(r.path || project.root_path)}</div></td>
              <td class="right">${r.branch ? `<span class="chip">${esc(r.branch)}</span>` : ''}</td>
            </tr>`).join('')}
          </tbody></table>
          ${(project.extra_paths || []).length ? `
            <div class="tiny faint mt-8">extra paths</div>
            <div class="row wrap card-tags mt-4">
              ${project.extra_paths.map((p) => `<span class="proj-path">${esc(p)}</span>`).join('')}
            </div>` : ''}` })}

        ${card({ title: 'Flows',
          actions: '<button class="btn small ghost right" id="p-all-flows">Open in Flows</button>',
          body: ownFlows.length ? ownFlows.slice(0, 6).map((f) => `
            <div class="proj-list-row" data-flow="${esc(f.id)}">
              ${icon('flow', 14)} <b class="tiny">${esc(f.name)}</b>
              <span class="tiny faint right">${(f.graph?.nodes || []).length} nodes</span>
            </div>`).join('') : '<div class="tiny faint">no flows yet</div>' })}

        ${card({ title: 'Plans',
          body: chains.length ? chains.slice(0, 5).map((c) => `
            <div class="proj-list-row cursor-default">
              ${icon('clock', 14)} <b class="tiny">${esc(c.name)}</b>
              <span class="tiny faint right">${(c.steps || []).length} steps</span>
            </div>`).join('') : '<div class="tiny faint">no plans yet</div>' })}
      </div>

      <div class="flex flex-col gap-16 minw-0">
        ${card({ title: 'In this project', headCls: null,
          body: `<div class="row wrap card-tags mt-12">
            <span class="chip">${counts.sessions ?? 0} chats</span>
            <span class="chip">${counts.flows ?? 0} flows</span>
            <span class="chip">${counts.plans ?? 0} plans</span>
            <span class="chip">${counts.runs ?? 0} runs</span>
            <span class="chip">${counts.agents ?? 0} agents</span>
          </div>
          <div class="tiny faint mt-12">
            It uses its own agents and commands plus every global one.
          </div>` })}

        ${card({ title: 'Agents of this project',
          actions: '<button class="btn small ghost right" id="p-all-agents">All</button>',
          body: `${ownAgents.length ? ownAgents.slice(0, 5).map((a) => `
            <div class="proj-list-row" data-agent="${esc(a.id)}">
              <span class="tiny">${a.emoji ? esc(a.emoji) : icon('agent', 13)}</span>
              <span class="tiny flex1 truncate"><b>${esc(a.name)}</b></span>
              <span class="tiny faint">${esc(a.engine)}</span>
            </div>`).join('') : '<div class="tiny faint">no agents bound to this project</div>'}
          <div class="tiny faint mt-8">
            ${scopedAgents.length - ownAgents.length} global agent(s) available here as well.
          </div>` })}

        ${card({ title: 'Recent chats',
          actions: '<button class="btn small ghost right" id="p-all-sessions">All</button>',
          body: sessions.length ? sessions.map((s) => `
            <div class="proj-list-row" data-session="${esc(s.id)}">
              <span class="tiny flex1 truncate">${esc(s.title)}</span>
              <span class="tiny faint">${fmtTime(s.last_activity_at || s.created_at)}</span>
            </div>`).join('') : '<div class="tiny faint">No chats yet</div>' })}

        ${card({ title: 'Recent runs',
          actions: '<button class="btn small ghost right" id="p-all-runs">All</button>',
          body: runs.length ? runs.map((r) => `
            <div class="proj-list-row" data-run="${esc(r.id)}">
              ${statusBadge(r.status)}
              <span class="tiny flex1 truncate">${esc(flowsById[r.flow_id]?.name || 'flow')}</span>
              <span class="tiny faint">${fmtTime(r.started_at || r.created_at)}</span>
            </div>`).join('') : '<div class="tiny faint">no runs</div>' })}
      </div>
    </div>`;

  document.getElementById('p-ctx').onclick = () => {
    setProjectId(projectId);
    toast('Now working in this project', 'ok');
    projectDetail(projectId, ctx);
  };
  document.getElementById('p-edit').onclick = () => projectFormModal(project, ctx, () => projectDetail(projectId, ctx));
  document.getElementById('p-repos').onclick = () => reposModal(project, ctx, () => projectDetail(projectId, ctx));
  document.getElementById('p-new-flow').onclick = async () => {
    setProjectId(projectId);
    const flow = await api.post('/api/flows', {
      name: 'New flow', description: '', project_id: projectId, nodes: [], edges: [],
    });
    ctx.navigate(`#/flows/${flow.id}`);
  };
  document.getElementById('p-all-flows').onclick = () => { setProjectId(projectId); ctx.navigate('#/flows'); };
  document.getElementById('p-all-sessions').onclick = () => { setProjectId(projectId); ctx.navigate('#/sessions'); };
  document.getElementById('p-all-runs').onclick = () => { setProjectId(projectId); ctx.navigate('#/runs'); };
  document.getElementById('p-all-agents').onclick = () => { setProjectId(projectId); ctx.navigate('#/agents'); };
  ctx.view.querySelectorAll('[data-agent]').forEach((el) => {
    el.onclick = () => { setProjectId(projectId); ctx.navigate('#/agents'); };
  });

  // The tabs jump to the matching view — always inside this project's context,
  // so every list opens pre-filtered (Sessions / Flow Sessions switch the
  // session kind the same way the tabs inside Sessions do).
  const TABS = {
    'flow-sessions': () => {
      localStorage.setItem('orch_chat_origin', 'flow');
      ctx.navigate('#/sessions');
    },
    sessions: () => {
      localStorage.setItem('orch_chat_origin', 'all');
      ctx.navigate('#/sessions');
    },
    agents: () => ctx.navigate('#/agents'),
    flows: () => ctx.navigate('#/flows'),
    plans: () => ctx.navigate('#/planned'),
    runs: () => ctx.navigate('#/runs'),
    overview: () => projectDetail(projectId, ctx),
  };
  ctx.view.querySelectorAll('#proj-tabs [data-tab]').forEach((tab) => {
    tab.onclick = () => {
      const key = tab.dataset.tab;
      if (key === 'overview') { TABS.overview(); return; }
      setProjectId(projectId);   // every tab opens inside this project
      TABS[key]();
    };
  });

  ctx.view.querySelectorAll('[data-flow]').forEach((el) => {
    el.onclick = () => ctx.navigate(`#/flows/${el.dataset.flow}`);
  });
  ctx.view.querySelectorAll('[data-session]').forEach((el) => {
    el.onclick = () => ctx.navigate(`#/sessions/${el.dataset.session}`);
  });
  ctx.view.querySelectorAll('[data-run]').forEach((el) => {
    el.onclick = () => ctx.navigate(`#/runs/${el.dataset.run}`);
  });

  const refreshApprovals = async () => {
    const [items, fresh] = await Promise.all([
      api.get(`/api/approvals/pending?project_id=${encodeURIComponent(projectId)}`),
      api.get(`/api/projects/${projectId}`),
    ]);
    if (ctx.stale) return;
    const chip = document.getElementById('p-approval-chip');
    if (chip) chip.innerHTML = approvalChip(fresh.counts?.waiting_approvals);
    const box = document.getElementById('p-approvals');
    const rows = document.getElementById('p-approval-rows');
    if (box && rows) {
      box.hidden = !items.length;
      rows.innerHTML = items.map(approvalRowHtml).join('');
      wireApprovals(rows, refreshApprovals);
    }
  };
  wireApprovals(document.getElementById('p-approvals'), refreshApprovals);

  // While something waits or runs, keep the section honest — the same rhythm
  // as the list page's poll, and it dies with the view.
  if ((counts.active_runs || 0) > 0 || (counts.waiting_approvals || 0) > 0) {
    pollTimer = setInterval(() => {
      if (ctx.stale) { stopPoll(); return; }
      if (document.querySelector('#modal-root .overlay')) return;
      refreshApprovals();
    }, 5000);
  }
}

// --------------------------------------------------------------------------- //
//  Forms
// --------------------------------------------------------------------------- //
function projectFormModal(project, ctx, onDone = null) {
  const editing = !!project;
  const repos = (project?.repos || [])[0] || {};
  let tagPicker = null;
  // One save path for every action of this dialog; `silentToast` defers the
  // toast/navigation to callers that continue somewhere else (the
  // "Create & specify flows" path lands in a planning session instead).
  const saveProject = async (overlay, { silent = false } = {}) => {
    const name = overlay.querySelector('#p-name').value.trim();
    const rootPath = overlay.querySelector('#p-path').value.trim();
    if (!name || !rootPath) throw new Error('Name and path are required');
    const url = overlay.querySelector('#p-url').value.trim();
    const branch = overlay.querySelector('#p-branch').value.trim();
    const website = overlay.querySelector('#p-website').value.trim();
    if (website && !/^https?:\/\//.test(website)) throw new Error('Website must be an http(s) URL or empty');
    const payload = {
      name,
      description: overlay.querySelector('#p-desc').value.trim(),
      website,
      root_path: rootPath,
      default_cwd: overlay.querySelector('#p-cwd').value.trim(),
      git_user_name: (overlay.querySelector('#p-git-name')?.value || '').trim(),
      git_user_email: (overlay.querySelector('#p-git-email')?.value || '').trim(),
      commit_template: overlay.querySelector('#p-commit-template')?.value || '',
      extra_paths: overlay.querySelector('#p-extra').value
        .split('\n').map((s) => s.trim()).filter(Boolean),
      repos: url ? [{ url, path: rootPath, branch }] : (project?.repos || []),
    };
    const tagIds = tagPicker ? tagPicker.getIds() : (project?.tags || []).map((t) => t.id);
    if (!editing) payload.tag_ids = tagIds;
    else if (!sameIdSet(tagIds, (project?.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
    const saved = editing
      ? await api.patch(`/api/projects/${project.id}`, payload)
      : await api.post('/api/projects', payload);
    window.dispatchEvent(new Event('orch:projects'));
    if (!silent) {
      toast(editing ? 'Project saved' : 'Project created', 'ok');
      if (!editing) {
        setProjectId(saved.id);
        ctx.navigate(`#/projects/${saved.id}`);
      }
    }
    return saved;
  };
  modal({
    title: editing ? 'Edit project' : 'New project',
    body: `
      <label class="field"><span class="lbl">Name</span>
        <input type="text" id="p-name" value="${esc(project?.name || '')}" placeholder="My project"></label>
      <div class="field"><span class="lbl">Folder</span>
        <div class="row gap-6">
          <input type="text" id="p-path" class="mono flex1" value="${esc(project?.root_path || '')}"
                 placeholder="/home/you/repos/my-project" aria-label="Folder">
          ${dirPickerButton()}
        </div>
        ${dirPickerPanel()}
        <span class="hint">Where your code is. With a git repository agents can work on a separate copy.</span></div>
      ${moreOptions('Description and tags', `<label class="field"><span class="lbl">Description</span>
        <input type="text" id="p-desc" value="${esc(project?.description || '')}" placeholder="What is this project about"></label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="p-tags"></div></div>
      <label class="field"><span class="lbl">Website</span>
        <input type="text" id="p-website" class="mono" value="${esc(project?.website || '')}" placeholder="https://example.com"></label>`,
    [project?.description, ...(project?.tags || []).map((t) => t.name), project?.website])}
      ${moreOptions('Repository and folders', `<div class="row gap-8 items-start">
        <label class="field flex2"><span class="lbl">Repository URL</span>
          <input type="text" id="p-url" class="mono" value="${esc(repos.url || '')}"
                 placeholder="https://github.com/you/repo.git"></label>
        <label class="field flex1"><span class="lbl">Branch</span>
          <input type="text" id="p-branch" class="mono" value="${esc(repos.branch || '')}" placeholder="main"></label>
      </div>
      <label class="field"><span class="lbl">Chats start in</span>
        <input type="text" id="p-cwd" class="mono" value="${esc(project?.default_cwd || '')}"
               placeholder="the folder above"></label>
      <label class="field"><span class="lbl">Other folders (one per line)</span>
        <textarea id="p-extra" rows="2" class="mono"
                  placeholder="/var/data/fixtures">${esc((project?.extra_paths || []).join('\n'))}</textarea></label>`,
    [repos.url, repos.branch, project?.default_cwd, (project?.extra_paths || []).length && `${project.extra_paths.length} more folders`])}
      ${moreOptions('Git identity and commit messages', `
      <div class="field"><span class="lbl">Commit author</span>
        <div class="row gap-8">
          <label class="field flex1"><span class="lbl">Name</span>
            <input type="text" id="p-git-name" value="${esc(project?.git_user_name || '')}"
                   placeholder="from git config"></label>
          <label class="field flex1"><span class="lbl">Email</span>
            <input type="text" id="p-git-email" value="${esc(project?.git_user_email || '')}"
                   placeholder="from git config"></label>
        </div>
        <span class="hint" id="p-git-hint"></span>
        <button type="button" class="btn tiny mt-8" id="p-git-use">Use detected identity</button>
        <span class="hint">Empty = the git identity that git config user.name / user.email returns here (repo config, ~/.gitconfig or system). Syqenza &lt;syqenza@local&gt; is always the committer.</span>
      </div>
      <label class="field"><span class="lbl">Commit message template (optional)</span>
        <textarea id="p-commit-template" rows="3" class="mono"
                  placeholder="{flow}: {node} ({agent})

{summary}">${esc(project?.commit_template || '')}</textarea>
        <span class="hint">Placeholders: {flow} {node} {agent} {run} {files} {summary}. Syqenza trailers are added automatically.</span>
      </label>`,
    [project?.git_user_name, project?.git_user_email, project?.commit_template])}`,
    onMount: (overlay) => {
      const host = overlay.querySelector('#p-tags');
      if (host) tagPicker = mountTagPicker(host, { initial: project?.tags || [] });
      const name = overlay.querySelector('#p-name');
      const pathInput = overlay.querySelector('#p-path');
      const gitName = overlay.querySelector('#p-git-name');
      const gitEmail = overlay.querySelector('#p-git-email');
      const hint = overlay.querySelector('#p-git-hint');
      // The backend runs `git config user.name/user.email` with cwd = this folder:
      // that reads .git/config, ~/.gitconfig and system config (and includes).
      let detected = { name: project?.git_detected_name || '', email: project?.git_detected_email || '',
        exists: !!editing, is_git: false, name_from: '', email_from: '', checked: false };
      const setHint = (text, warn = false) => {
        if (!hint) return;
        hint.textContent = text;
        hint.className = warn ? 'hint warn' : 'hint';
      };
      const showDetected = () => {
        const has = !!(detected.name || detected.email);
        if (has) {
          const from = [detected.name_from, detected.email_from].filter(Boolean);
          setHint(`Detected: ${detected.name || '(no name)'} <${detected.email || '(no email)'}>${
            from.length ? ` (git config: ${[...new Set(from)].join(', ')})` : ''}. Empty fields use this identity.`);
        } else if (detected.checked && detected.exists && detected.is_git) {
          setHint('Git repository found, but git has no user.name / user.email. Set them with '
            + 'git config --global user.name "Your Name" and git config --global user.email "you@example.com" '
            + '(or without --global, inside this repository). Syqenza <syqenza@local> is used until then.', true);
        } else if (detected.checked && detected.exists) {
          setHint('Not a git repository, and no global git identity either. '
            + 'A project folder needs its own git repo; ~/.git is not required.', true);
        } else if (detected.checked) {
          setHint('Folder not found on the machine running Syqenza.', true);
        } else {
          setHint('Checking git config for this folder…');
        }
        if (gitName) gitName.placeholder = detected.name || 'from git config';
        if (gitEmail) gitEmail.placeholder = detected.email || 'from git config';
      };
      let timer = null;
      const detect = async (fill = false) => {
        const path = pathInput.value.trim();
        if (!path) { setHint('Pick a folder first to read its git identity.'); return; }
        try {
          detected = { ...(await api.get(`/api/projects/git-identity?path=${encodeURIComponent(path)}`) || {}),
            checked: true };
          showDetected();
          if (!fill) return;
          if (detected.name || detected.email) {
            if (gitName) gitName.value = detected.name || '';
            if (gitEmail) gitEmail.value = detected.email || '';
            toast('Git identity filled in', 'ok');
          } else {
            toast('git has no user.name / user.email here — set them in the repo or in ~/.gitconfig', 'err');
          }
        } catch (err) {
          setHint(`Could not read git config: ${err.message || err}`, true);
        }
      };
      const scheduleDetect = () => {
        clearTimeout(timer);
        timer = setTimeout(() => detect(false), 350);
      };
      wireDirPicker(overlay, pathInput, (path) => {
        if (!name.value.trim()) name.value = path.split('/').filter(Boolean).pop() || '';
        detect(false);
      });
      pathInput.addEventListener('change', () => detect(false));
      pathInput.addEventListener('input', scheduleDetect);
      const use = overlay.querySelector('#p-git-use');
      if (use) use.onclick = () => { clearTimeout(timer); detect(true); };
      showDetected();
      if (pathInput.value.trim()) detect(false);
    },
    onClose: () => tagPicker?.destroy(),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      ...(editing ? [{
        label: 'Save', kind: 'primary',
        onClick: async (overlay) => { await saveProject(overlay); onDone?.(); },
      }] : [{
        label: 'Create and plan flows', kind: '',
        onClick: async (overlay) => {
          const saved = await saveProject(overlay, { silent: true });
          // Straight into this project's planning session, where a
          // tutorial board (EN/PL) explains how to specify its flows.
          setProjectId(saved.id);
          const agents = await api.get('/api/agents').catch(() => []);
          const agent = (agents || []).find((a) => !a.is_archived
            && (!a.project_id || a.project_id === saved.id));
          if (!agent) {
            toast('Project created — add an agent, then start a chat to plan its flows', 'ok');
            ctx.navigate(`#/projects/${saved.id}`);
            return;
          }
          const session = await api.post('/api/sessions', {
            agent_id: agent.id, project_id: saved.id,
            title: `Planning: ${saved.name}`.slice(0, 200),
          });
          try { sessionStorage.setItem(`orch_tutorial_${session.id}`, '1'); }
          catch { /* private mode: the board simply does not appear */ }
          toast('Project created — plan its flows in this chat', 'ok');
          ctx.navigate(`#/sessions/${session.id}`);
        },
      }, {
        label: 'Create', kind: 'primary',
        onClick: async (overlay) => { await saveProject(overlay); },
      }]),
    ],
  });
}

function reposModal(project, ctx, onDone) {
  const repos = (project.repos || []).slice();
  if (!repos.length) repos.push({ url: '', path: project.root_path, branch: '' });
  modal({
    title: `Repositories — ${project.name}`,
    body: `
      <div id="repo-rows">${repos.map((r, i) => repoRow(r, i)).join('')}</div>
      <button class="btn small mt-8" id="repo-add">+ Add repository</button>
      <p class="tiny faint mt-8">
        The first repository is the primary working tree (the local path above).</p>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Save', kind: 'primary',
        onClick: async (overlay) => {
          const rows = [...overlay.querySelectorAll('.repo-row')];
          const next = rows.map((row) => ({
            url: row.querySelector('.r-url').value.trim(),
            path: row.querySelector('.r-path').value.trim(),
            branch: row.querySelector('.r-branch').value.trim(),
          })).filter((r) => r.url || r.path);
          await api.patch(`/api/projects/${project.id}`, { repos: next });
          toast('Repositories saved', 'ok');
          window.dispatchEvent(new Event('orch:projects'));
          if (onDone) onDone();
        },
      },
    ],
    onMount: (overlay) => {
      const wire = () => {
        overlay.querySelectorAll('[data-del-row]').forEach((btn) => {
          btn.onclick = () => btn.closest('.repo-row').remove();
        });
      };
      wire();
      overlay.querySelector('#repo-add').onclick = () => {
        const index = overlay.querySelectorAll('.repo-row').length;
        overlay.querySelector('#repo-rows').insertAdjacentHTML('beforeend',
          repoRow({ url: '', path: '', branch: '' }, index));
        wire();
      };
    },
  });
}

function repoRow(repo, i) {
  return `<div class="repo-row card p-12 mb-8 flex gap-8 items-end">
    <label class="field flex2 m-0"><span class="lbl">URL</span>
      <input type="text" class="r-url mono" value="${esc(repo.url || '')}" placeholder="https://…"></label>
    <label class="field flex2 m-0"><span class="lbl">Local path</span>
      <input type="text" class="r-path mono" value="${esc(repo.path || '')}" placeholder="/home/you/…"></label>
    <label class="field flex1 m-0"><span class="lbl">Branch</span>
      <input type="text" class="r-branch mono" value="${esc(repo.branch || '')}" placeholder="main"></label>
    <button class="btn small danger mb-2" data-del-row="${i}" title="Remove">×</button>
  </div>`;
}
