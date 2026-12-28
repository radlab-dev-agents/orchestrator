import { api } from '../api.js';
import { esc, modal, toast, confirmAction, emptyState, fmtTime, statusBadge, icon, approvalChip, viewMode, viewToggle, wireViewToggle,
         filterBox, wireFilter, infoButton, bulkBarHtml, wireBulkBar, bulkReport } from '../ui.js';
import { setProjectId, currentProjectId } from '../context.js';
import { mountTagPicker, renderTags, tagFilterQuery, sameIdSet, wireTagFilterBar } from '../tags.js';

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
  return `<a class="proj-website tiny faint mono" href="${esc(website)}" target="_blank"
    rel="noopener noreferrer" title="Website: ${esc(website)}" style="text-decoration:none">${icon('globe', 11)} ${esc(website)}</a>`;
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
  ctx.setChrome('Projects', viewToggle('projects', mode)
    + '<button class="btn primary" id="new-project">+ New project</button>',
    infoButton(`A project is the basis of work: <b>plans live inside a project</b>, a flow belongs to
      one or is <b>global</b> (it then runs in the project you pick when you start it), and
      sessions are created in the project the switcher (top right) points at — or without
      one, as a global chat. Agents and commands are either <b>global</b> (usable everywhere)
      or <b>bound to one project</b> — visible only while that project is the context.
      Environments stay a global library.`));
  wireViewToggle(() => projectsView(args, ctx));
  const tagQs = projectTagFilter.length ? `?${tagFilterQuery(projectTagFilter).slice(1)}` : '';
  const projects = await api.get(`/api/projects${tagQs}`);
  if (ctx.stale) return;

  const active = currentProjectId();

  // Two layouts, one set of bindings: both carry data-open / data-ctx / data-del.
  const listHtml = `<div class="proj-list">${projects.map((p) => {
    const counts = p.counts || {};
    const firstRepo = (p.repos || [])[0];
    const isActive = p.id === active;
    return `<div class="proj-row${isActive ? ' active' : ''}" data-open="${esc(p.id)}" data-filter-name="${esc(p.name)}">
      <input type="checkbox" class="bulk-check" data-bulk-id="${esc(p.id)}" title="Select project">
      <div class="proj-row-ico">${icon('folder', 16)}</div>
        <div class="proj-row-main">
          <div class="proj-row-title">
            <b>${esc(p.name)}</b>
            ${isActive ? `<span class="chip proj">${icon('check', 10)}<span class="chip-lbl">in context</span></span>` : ''}
            ${runStatusChip(counts)}
            ${approvalChip(counts.waiting_approvals)}
            ${p.is_git ? '<span class="chip ok">git</span>' : '<span class="chip warn">no git</span>'}
            ${p.exists ? '' : '<span class="chip warn">path missing</span>'}
            ${p.tags?.length ? renderTags(p.tags) : ''}
          </div>
          ${p.description ? `<div class="proj-row-desc muted tiny">${esc(p.description)}</div>` : ''}
          <div class="proj-row-meta">
            <span class="proj-path" title="${esc(p.root_path)}">${esc(p.root_path)}</span>
            ${websiteHtml(p)}
            ${firstRepo && firstRepo.url ? `<span class="proj-row-repo">
              <span class="tiny faint mono proj-repo-url" title="${esc(firstRepo.url)}">${icon('link', 11)} ${esc(firstRepo.url)}</span>
              ${firstRepo.branch ? `<span class="chip">${esc(firstRepo.branch)}</span>` : ''}
              ${(p.repos || []).length > 1 ? `<span class="chip">+${p.repos.length - 1}</span>` : ''}
            </span>` : ''}
          </div>
        </div>
        <div class="proj-row-stats">
          <div><b>${counts.sessions ?? 0}</b><span>sessions</span></div>
          <div><b>${counts.flows ?? 0}</b><span>flows</span></div>
          <div><b>${counts.plans ?? 0}</b><span>plans</span></div>
          <div><b>${counts.runs ?? 0}</b><span>runs</span></div>
          <div><b>${counts.agents ?? 0}</b><span>agents</span></div>
        </div>
        <div class="proj-row-actions">
          ${isActive
            ? `<button class="btn small" disabled>${icon('check', 12)} Active</button>`
            : `<button class="btn small" data-ctx="${esc(p.id)}">Use as context</button>`}
          <button class="btn small ghost danger-ghost" data-del="${esc(p.id)}" title="Delete project">Delete</button>
        </div>
      </div>`;
  }).join('')}</div>`;

  const gridHtml = `<div class="grid">${projects.map((p) => {
    const counts = p.counts || {};
    const firstRepo = (p.repos || [])[0];
    const isActive = p.id === active;
    return `<div class="card" data-open="${esc(p.id)}" data-filter-name="${esc(p.name)}" style="cursor:pointer">
      <div class="row"><input type="checkbox" class="bulk-check" data-bulk-id="${esc(p.id)}" title="Select project"><b>${esc(p.name)}</b>
        ${isActive ? `<span class="chip proj right">${icon('check', 10)}<span class="chip-lbl">in context</span></span>` : ''}</div>
      <p class="muted tiny" style="margin:6px 0 8px;min-height:18px">${esc(p.description || 'no description')}</p>
      <div class="row wrap card-tags" style="margin-bottom:8px">
        ${runStatusChip(counts)}
        ${approvalChip(counts.waiting_approvals)}
        ${p.is_git ? '<span class="chip ok">git</span>' : '<span class="chip warn">no git</span>'}
        ${p.exists ? '' : '<span class="chip warn">path missing</span>'}
      </div>
      ${p.tags?.length ? `<div style="margin:-2px 0 8px">${renderTags(p.tags)}</div>` : ''}
      <div class="tiny faint mono" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
        title="${esc(p.root_path)}">${esc(p.root_path)}</div>
      ${websiteHtml(p) ? `<div class="row card-tags" style="margin:8px 0;min-width:0">${websiteHtml(p)}</div>` : ''}
      ${firstRepo && firstRepo.url ? `<div class="row card-tags" style="margin:8px 0;min-width:0">
        <span class="tiny faint mono proj-repo-url" title="${esc(firstRepo.url)}">${icon('link', 11)} ${esc(firstRepo.url)}</span>
        ${firstRepo.branch ? `<span class="chip">${esc(firstRepo.branch)}</span>` : ''}
        ${(p.repos || []).length > 1 ? `<span class="chip">+${p.repos.length - 1} repo</span>` : ''}
      </div>` : ''}
      <div class="row wrap card-tags">
        <span class="chip">${counts.sessions ?? 0} sessions</span>
        <span class="chip">${counts.flows ?? 0} flows</span>
        <span class="chip">${counts.plans ?? 0} plans</span>
        <span class="chip">${counts.runs ?? 0} runs</span>
        <span class="chip">${counts.agents ?? 0} agents</span>
      </div>
      <div class="row" style="margin-top:10px">
        ${isActive
          ? `<button class="btn small" disabled>${icon('check', 12)} Active</button>`
          : `<button class="btn small" data-ctx="${esc(p.id)}">Use as context</button>`}
        <button class="btn small ghost danger-ghost right" data-del="${esc(p.id)}" title="Delete project">Delete</button>
      </div>
    </div>`;
  }).join('')}</div>`;

  ctx.view.innerHTML = `
    <div class="tag-filter-bar" id="project-tag-filter" hidden></div>
    ${projects.length ? filterBox('projects') + bulkBarHtml({ movable: false }) + (mode === 'list' ? listHtml : gridHtml) : emptyState(
      projectTagFilter.length ? 'No matching projects' : 'No projects yet',
      projectTagFilter.length ? 'No projects carry the selected tag(s).' : 'Create the first one — a directory with a git repository the agents work in.')}`;

  wireTagFilterBar(ctx.view.querySelector('#project-tag-filter'), {
    selected: projectTagFilter,
    onChange: (next) => { projectTagFilter = next; projectsView(args, ctx); },
  });
  wireFilter(ctx.view, 'projects');
  wireBulkBar(ctx.view, {
    selected: new Set(),
    onDelete: async (ids) => {
      if (!await confirmAction(
        `Delete ${ids.length} project(s)? Their sessions become global chats; `
        + 'a project that still has flows or plans is refused.', 'Delete')) return;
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
  ctx.view.querySelectorAll('[data-open]').forEach((card) => {
    card.onclick = (event) => {
      if (event.target.closest('button') || event.target.closest('a')) return;
      open(card.dataset.open);
    };
  });
  ctx.view.querySelectorAll('[data-ctx]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();
      setProjectId(btn.dataset.ctx);
      toast('Context switched', 'ok');
    };
  });
  ctx.view.querySelectorAll('[data-del]').forEach((btn) => {
    btn.onclick = async (event) => {
      event.stopPropagation();
      const id = btn.dataset.del;
      if (!await confirmAction(
        'Delete this project? Its sessions become global chats; flows and plans '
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
    api.get(`/api/sessions?origin=chat&project_id=${encodeURIComponent(projectId)}&limit=8`),
    api.get(`/api/flow-runs?project_id=${encodeURIComponent(projectId)}&limit=8`),
    api.get(`/api/flow-chains?project_id=${encodeURIComponent(projectId)}`),
    // the global library plus this project's own agents
    api.get(`/api/agents?project_id=${encodeURIComponent(projectId)}`),
    // what is waiting for a human right now — the section below
    api.get(`/api/approvals/pending?project_id=${encodeURIComponent(projectId)}`),
  ]);
  if (ctx.stale) return;
  const counts = project.counts || {};
  const ownAgents = scopedAgents.filter((a) => !a.is_archived && a.project_id === projectId);
  const repos = (project.repos || []).length
    ? project.repos : [{ path: project.root_path, branch: '' }];
  const isCtx = currentProjectId() === projectId;

  // One row of the "Awaiting approval" section — reused by the live refresh.
  const approvalRow = (a) => `
    <div class="row" style="gap:8px;align-items:center;padding:8px 0;border-bottom:1px solid var(--border-soft)">
      <span class="badge wait">${a.kind === 'gate' ? 'gate' : 'tool'}</span>
      <span class="tiny" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
        title="${esc(a.kind === 'gate' ? `${a.flow_name || 'flow'} · ${a.label}` : (a.tool_name || ''))}">
        <b>${esc(a.kind === 'gate' ? (a.flow_name || 'flow') : (a.tool_name || 'tool call'))}</b>
        · ${esc(a.kind === 'gate' ? a.label : (a.session_title || a.flow_name || 'chat'))}
        ${a.kind === 'gate' && a.message ? ` <span class="faint">— ${esc(a.message)}</span>` : ''}
        ${a.kind === 'tool' && a.note ? ` <span class="faint">— ${esc(a.note)}</span>` : ''}
      </span>
      <span class="tiny faint">${fmtTime(a.created_at)}</span>
      ${a.run_id ? `<button class="btn small ghost" data-open-run="${esc(a.run_id)}">open run</button>` : ''}
      ${a.session_id ? `<button class="btn small ghost" data-open-chat="${esc(a.session_id)}">open chat</button>` : ''}
      ${a.kind === 'gate'
        ? `<button class="btn small primary" data-gate-ok="${esc(a.id)}">Approve</button>
           <button class="btn small danger" data-gate-no="${esc(a.id)}">Reject</button>`
        : `<button class="btn small primary" data-tool-ok="${esc(a.id)}">Allow</button>
           <button class="btn small danger" data-tool-no="${esc(a.id)}">Deny</button>`}
    </div>`;

  const flowsById = Object.fromEntries(flows.map((f) => [f.id, f]));
  // the list and its count are about the project's own flows (not the global ones)
  const ownFlows = flows.filter((f) => f.project_id === projectId);
  ctx.setChrome(`Project: ${project.name}`, `
    <button class="btn" id="p-ctx">${isCtx ? `${icon('check', 13)} In context` : 'Use as context'}</button>
    <button class="btn" id="p-edit">Edit</button>
    <button class="btn primary" id="p-new-flow">+ New flow</button>`,
    infoButton(`This project's home base: its working tree (root path) and git status, counts of sessions, flows, plans, runs and agents, pending approvals, and the project's own flows. <b>Use as context</b> makes it the project the top-right switcher points at — new chats, flows and plans are then created inside it, and lists narrow to it (plus the globals where they belong).`));

  ctx.view.innerHTML = `
    <div class="proj-hero">
      <div class="proj-ico">${icon('folder', 22)}</div>
      <div class="flex1">
        <h2>${esc(project.name)}</h2>
        ${project.description ? `<div class="muted tiny" style="margin-top:2px">${esc(project.description)}</div>` : ''}
        <div class="row wrap card-tags" style="margin-top:8px">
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
      <div class="tab" data-tab="sessions">Sessions <span class="n">${counts.chats ?? counts.sessions ?? 0}</span></div>
      <div class="tab" data-tab="flow-sessions">Flow Sessions <span class="n">${counts.flow_sessions ?? 0}</span></div>
      <div class="tab" data-tab="agents">Agents <span class="n">${ownAgents.length}</span></div>
      <div class="tab" data-tab="flows">Flows <span class="n">${counts.flows ?? 0}</span></div>
      <div class="tab" data-tab="plans">Plans <span class="n">${counts.plans ?? 0}</span></div>
      <div class="tab" data-tab="runs">Runs <span class="n">${counts.runs ?? 0}</span></div>
    </div>

    <div class="card" id="p-approvals" ${pending.length ? '' : 'hidden'}>
      <div class="row" style="margin-bottom:6px">
        <b>${icon('approval', 14)}&nbsp;Awaiting approval</b>
        <span class="tiny faint right">the work stops until a human decides</span>
      </div>
      <div id="p-approval-rows">${pending.map(approvalRow).join('')}</div>
    </div>

    <div class="proj-grid2">
      <div style="display:flex;flex-direction:column;gap:14px;min-width:0">
        <div class="card">
          <div class="row" style="margin-bottom:8px"><b>Repositories</b>
            <button class="btn small ghost right" id="p-repos">Edit</button></div>
          <table class="table"><tbody>
            ${repos.map((r) => `<tr>
              <td>${r.url ? `<b class="mono">${esc(r.url)}</b>` : '<b>local only</b>'}
                <div class="tiny mono faint">${esc(r.path || project.root_path)}</div></td>
              <td class="right">${r.branch ? `<span class="chip">${esc(r.branch)}</span>` : ''}</td>
            </tr>`).join('')}
          </tbody></table>
          ${(project.extra_paths || []).length ? `
            <div class="tiny faint" style="margin-top:8px">extra paths</div>
            <div class="row wrap card-tags" style="margin-top:4px">
              ${project.extra_paths.map((p) => `<span class="proj-path">${esc(p)}</span>`).join('')}
            </div>` : ''}
        </div>

        <div class="card">
          <div class="row" style="margin-bottom:6px"><b>Flows</b>
            <button class="btn small ghost right" id="p-all-flows">open in Flows →</button></div>
          ${ownFlows.length ? ownFlows.slice(0, 6).map((f) => `
            <div class="proj-list-row" data-flow="${esc(f.id)}">
              ${icon('flow', 14)} <b class="tiny">${esc(f.name)}</b>
              <span class="tiny faint right">${(f.graph?.nodes || []).length} nodes</span>
            </div>`).join('') : '<div class="tiny faint">no flows yet</div>'}
        </div>

        <div class="card">
          <div class="row" style="margin-bottom:6px"><b>Plans</b></div>
          ${chains.length ? chains.slice(0, 5).map((c) => `
            <div class="proj-list-row" style="cursor:default">
              ${icon('clock', 14)} <b class="tiny">${esc(c.name)}</b>
              <span class="tiny faint right">${(c.steps || []).length} steps</span>
            </div>`).join('') : '<div class="tiny faint">no plans yet</div>'}
        </div>
      </div>

      <div style="display:flex;flex-direction:column;gap:14px;min-width:0">
        <div class="card">
          <b>In this project</b>
          <div class="row wrap card-tags" style="margin-top:10px">
            <span class="chip">${counts.sessions ?? 0} sessions</span>
            <span class="chip">${counts.flows ?? 0} flows</span>
            <span class="chip">${counts.plans ?? 0} plans</span>
            <span class="chip">${counts.runs ?? 0} runs</span>
            <span class="chip">${counts.agents ?? 0} agents</span>
          </div>
          <div class="tiny faint" style="margin-top:10px">
            This project uses its own agents and commands plus every global one.
          </div>
        </div>

        <div class="card">
          <div class="row" style="margin-bottom:6px"><b>Agents of this project</b>
            <button class="btn small ghost right" id="p-all-agents">all →</button></div>
          ${ownAgents.length ? ownAgents.slice(0, 5).map((a) => `
            <div class="proj-list-row" data-agent="${esc(a.id)}">
              <span class="tiny">${a.emoji ? esc(a.emoji) : icon('agent', 13)}</span>
              <span class="tiny" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"><b>${esc(a.name)}</b></span>
              <span class="tiny faint">${esc(a.engine)}</span>
            </div>`).join('') : '<div class="tiny faint">no agents bound to this project</div>'}
          <div class="tiny faint" style="margin-top:8px">
            ${scopedAgents.length - ownAgents.length} global agent(s) available here as well.
          </div>
        </div>

        <div class="card">
          <div class="row" style="margin-bottom:6px"><b>Recent sessions</b>
            <button class="btn small ghost right" id="p-all-sessions">all →</button></div>
          ${sessions.length ? sessions.map((s) => `
            <div class="proj-list-row" data-session="${esc(s.id)}">
              <span class="tiny" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.title)}</span>
              <span class="tiny faint">${fmtTime(s.last_activity_at || s.created_at)}</span>
            </div>`).join('') : '<div class="tiny faint">no sessions</div>'}
        </div>

        <div class="card">
          <div class="row" style="margin-bottom:6px"><b>Recent runs</b>
            <button class="btn small ghost right" id="p-all-runs">all →</button></div>
          ${runs.length ? runs.map((r) => `
            <div class="proj-list-row" data-run="${esc(r.id)}">
              ${statusBadge(r.status)}
              <span class="tiny" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(flowsById[r.flow_id]?.name || 'flow')}</span>
              <span class="tiny faint">${fmtTime(r.started_at || r.created_at)}</span>
            </div>`).join('') : '<div class="tiny faint">no runs</div>'}
        </div>
      </div>
    </div>`;

  document.getElementById('p-ctx').onclick = () => {
    setProjectId(projectId);
    toast('Context switched', 'ok');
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
      localStorage.setItem('orch_chat_origin', 'chat');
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

  // ---- the "Awaiting approval" section: decide here, every chip follows ----
  const bindApprovalRows = () => {
    const box = document.getElementById('p-approvals');
    if (!box) return;
    box.querySelectorAll('[data-open-run]').forEach((b) => {
      b.onclick = () => ctx.navigate(`#/runs/${b.dataset.openRun}`);
    });
    box.querySelectorAll('[data-open-chat]').forEach((b) => {
      b.onclick = () => {
        localStorage.setItem('orch_chat_origin', 'chat');
        ctx.navigate(`#/chat/${b.dataset.openChat}`);
      };
    });
    box.querySelectorAll('[data-gate-ok]').forEach((b) => {
      b.onclick = async () => {
        await api.post(`/api/node-runs/${b.dataset.gateOk}/approve`, { decision: 'approved' });
        toast('Approved', 'ok');
        refreshApprovals();
      };
    });
    box.querySelectorAll('[data-gate-no]').forEach((b) => {
      b.onclick = async () => {
        await api.post(`/api/node-runs/${b.dataset.gateNo}/approve`, {
          decision: 'rejected', note: 'rejected from the project page',
        });
        toast('Rejected');
        refreshApprovals();
      };
    });
    box.querySelectorAll('[data-tool-ok]').forEach((b) => {
      b.onclick = async () => {
        await api.post(`/api/approvals/${b.dataset.toolOk}/decide`, { decision: 'allow' });
        toast('Allowed', 'ok');
        refreshApprovals();
      };
    });
    box.querySelectorAll('[data-tool-no]').forEach((b) => {
      b.onclick = async () => {
        await api.post(`/api/approvals/${b.dataset.toolNo}/decide`, { decision: 'deny' });
        toast('Denied');
        refreshApprovals();
      };
    });
  };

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
      rows.innerHTML = items.map(approvalRow).join('');
      bindApprovalRows();
    }
  };
  bindApprovalRows();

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
      <label class="field"><span class="lbl">Name *</span>
        <input type="text" id="p-name" value="${esc(project?.name || '')}" placeholder="My project"></label>
      <label class="field"><span class="lbl">Description</span>
        <input type="text" id="p-desc" value="${esc(project?.description || '')}" placeholder="What is this project about"></label>
      <div class="field"><span class="lbl">Tags</span>
        <div id="p-tags"></div>
        <span class="hint">Press Enter or a comma to add a tag; unknown names are created on the fly.</span></div>
      <label class="field"><span class="lbl">Website</span>
        <input type="text" id="p-website" class="mono" value="${esc(project?.website || '')}" placeholder="https://example.com">
        <span class="hint">The project's public site — not the repository URL below.</span></label>
      <label class="field"><span class="lbl">Local path *</span>
        <input type="text" id="p-path" class="mono" value="${esc(project?.root_path || '')}"
               placeholder="/home/you/repos/my-project">
        <span class="hint">A git repository works best — then runs work in isolated worktrees.</span></label>
      <div class="row" style="gap:8px;align-items:flex-start">
        <label class="field" style="flex:2"><span class="lbl">Repository URL</span>
          <input type="text" id="p-url" class="mono" value="${esc(repos.url || '')}"
                 placeholder="https://github.com/you/repo.git"></label>
        <label class="field" style="flex:1"><span class="lbl">Branch</span>
          <input type="text" id="p-branch" class="mono" value="${esc(repos.branch || '')}" placeholder="main"></label>
      </div>
      <label class="field"><span class="lbl">Default working directory</span>
        <input type="text" id="p-cwd" class="mono" value="${esc(project?.default_cwd || '')}"
               placeholder="empty = the local path above">
        <span class="hint">Sessions created in this project start here.</span></label>
      <label class="field"><span class="lbl">Extra paths (one per line)</span>
        <textarea id="p-extra" rows="2" class="mono"
                  placeholder="/var/data/fixtures">${esc((project?.extra_paths || []).join('\n'))}</textarea></label>`,
    onMount: (overlay) => {
      const host = overlay.querySelector('#p-tags');
      if (host) tagPicker = mountTagPicker(host, { initial: project?.tags || [] });
    },
    onClose: () => tagPicker?.destroy(),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      ...(editing ? [] : [{
        label: 'Create & open', kind: '',
        onClick: async (overlay) => { await saveProject(overlay); },
      }]),
      {
        label: editing ? 'Save' : 'Create & specify flows', kind: 'primary',
        onClick: async (overlay) => {
          const saved = await saveProject(overlay, { silent: !editing });
          if (editing) { if (onDone) onDone(); return; }
          // Straight into this project's planning session, where a
          // tutorial board (EN/PL) explains how to specify its flows.
          setProjectId(saved.id);
          const agents = await api.get('/api/agents').catch(() => []);
          const agent = (agents || []).find((a) => !a.is_archived
            && (!a.project_id || a.project_id === saved.id));
          if (!agent) {
            toast('Project created — add an agent first, then start a session here to plan its flows', 'ok');
            ctx.navigate(`#/projects/${saved.id}`);
            return;
          }
          const session = await api.post('/api/sessions', {
            agent_id: agent.id, project_id: saved.id,
            title: `Planning: ${saved.name}`.slice(0, 200),
          });
          try { sessionStorage.setItem(`orch_tutorial_${session.id}`, '1'); }
          catch { /* private mode: the board simply does not appear */ }
          toast('Project created — your planning session is ready', 'ok');
          ctx.navigate(`#/sessions/${session.id}`);
        },
      },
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
      <button class="btn small" id="repo-add" style="margin-top:8px">+ Add repository</button>
      <p class="tiny faint" style="margin-top:8px">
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
  return `<div class="repo-row card" style="padding:10px;margin-bottom:8px;display:flex;gap:8px;align-items:flex-end">
    <label class="field" style="flex:2;margin:0"><span class="lbl">URL</span>
      <input type="text" class="r-url mono" value="${esc(repo.url || '')}" placeholder="https://…"></label>
    <label class="field" style="flex:2;margin:0"><span class="lbl">Local path</span>
      <input type="text" class="r-path mono" value="${esc(repo.path || '')}" placeholder="/home/you/…"></label>
    <label class="field" style="flex:1;margin:0"><span class="lbl">Branch</span>
      <input type="text" class="r-branch mono" value="${esc(repo.branch || '')}" placeholder="main"></label>
    <button class="btn small danger" data-del-row="${i}" title="Remove" style="margin-bottom:1px">×</button>
  </div>`;
}
