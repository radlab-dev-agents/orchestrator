// The project context: which project the browser is currently working in.
//
// '' (empty) = the Global context — agents, scripts, environments and chats
// without a project. A project id = the context flows/plans/runs/sessions are
// created in. Stored in localStorage, mirrored in the top bar switcher, and
// read by the views when they build their queries and create payloads.

const KEY = 'orch_project_ctx';

let projects = [];

export function getProjects() { return projects; }

export function setProjects(list) { projects = Array.isArray(list) ? list : []; }

export function currentProjectId() {
  try { return localStorage.getItem(KEY) || ''; } catch { return ''; }
}

export function currentProject() {
  const id = currentProjectId();
  return projects.find((p) => p.id === id) || null;
}

/** Switch the context. Fires `orch:ctx` so the switcher and the view reload. */
export function setProjectId(id) {
  const value = id || '';
  const changed = value !== currentProjectId();
  try {
    if (value) localStorage.setItem(KEY, value);
    else localStorage.removeItem(KEY);
  } catch { /* private mode — the context then lives for this page only */ }
  if (changed) window.dispatchEvent(new CustomEvent('orch:ctx', { detail: { project_id: value } }));
}

/** Query-string fragment for list endpoints: `project_id=<id|global>` or ''. */
export function ctxQuery() {
  const id = currentProjectId();
  return id ? `project_id=${encodeURIComponent(id)}` : 'project_id=global';
}

/** The query of a *list page*: a project sees its own things and the global ones it can
 *  use (the scope chip tells them apart); "All projects" sees everything. Pickers keep
 *  `ctxQuery()` — there a global thing must not reach for a project's. */
export function listQuery() {
  const id = currentProjectId();
  return id ? `project_id=${encodeURIComponent(id)}` : '';
}

const MINI_FOLDER = '<svg class="svg-ico" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
const MINI_GLOBE = '<svg class="svg-ico" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/></svg>';

/** The chip that marks an entity's scope — project folder or global globe. */
export function scopeChip(projectId, { projects: list } = {}) {
  if (!projectId) return `<span class="chip glob" title="global — usable in every project">${MINI_GLOBE}<span class="chip-lbl">global</span></span>`;
  const name = (list || projects).find((p) => p.id === projectId)?.name || 'project';
  // The chip itself truncates long names (see .chip in the CSS) — the full
  // name stays in the tooltip.
  return `<span class="chip proj" title="belongs to project ${esc(name)} — visible only in its context">${MINI_FOLDER}<span class="chip-lbl">${esc(name)}</span></span>`;
}

// Tiny local esc — ui.js exports one too, but context.js must stay import-free
// of the view layer so api/main can use it without a cycle.
function esc(text) {
  return String(text ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}
