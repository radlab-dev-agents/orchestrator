import { api } from '../api.js';
import { esc, h, md, modal, statusBadge, toast, fmtTime, confirmAction, emptyState } from '../ui.js';
import { createFlowCanvas } from './flow-canvas.js';

const KINDS = {
  agent: 'Agent',
  approval: 'Human approval',
  script: 'Script (command)',
  note: 'Note (skipped)',
};

export async function flowsView(args, ctx) {
  const flowId = args[0];
  if (flowId) return editor(flowId, ctx);

  ctx.setChrome('Flows', `<button class="btn primary" id="new-flow">+ New flow</button>`);
  const [flows, runs] = await Promise.all([api.get('/api/flows'), api.get('/api/flow-runs')]);
  if (ctx.stale) return;
  const lastRun = {};
  runs.forEach((r) => { if (!lastRun[r.flow_id]) lastRun[r.flow_id] = r; });

  ctx.view.innerHTML = `
    <div class="notice" style="margin-bottom:14px">
      A flow is a graph: when one agent node finishes, the next one starts. All nodes of a
      single run share the same working tree (git worktree), so the reviewer sees the author's
      changes. Node state lives in the database — restarting the app resumes the flow.
    </div>
    ${flows.length ? `<div class="grid">${flows.map((flow) => {
      const run = lastRun[flow.id];
      const nodes = (flow.graph?.nodes || []).length;
      const edges = (flow.graph?.edges || []).length;
      return `<div class="card">
        <div class="row"><b>${esc(flow.name)}</b>
          <span class="badge right">${nodes} nodes / ${edges} edges</span></div>
        <p class="muted tiny" style="min-height:32px;margin:8px 0">${esc(flow.description || 'no description')}</p>
        <div class="row wrap" style="margin-bottom:10px">
          ${run ? `${statusBadge(run.status)}<span class="chip">${fmtTime(run.created_at)}</span>` : '<span class="chip">never run</span>'}
        </div>
        <div class="row">
          <button class="btn small primary" data-open="${flow.id}">Edytor</button>
          ${run ? `<button class="btn small" data-run="${run.id}">Last run</button>` : ''}
          <button class="btn small" data-triggers="${flow.id}">Triggers</button>
          <button class="btn small danger right" data-del="${flow.id}">Delete</button>
        </div>
      </div>`;
    }).join('')}</div>` : emptyState('No flows yet', 'Create a flow and chain agents into a sequence.')}
  `;

  document.getElementById('new-flow').onclick = async () => {
    const projects = await api.get('/api/projects');
    const flow = await api.post('/api/flows', {
      name: 'New flow', description: '', nodes: [], edges: [],
      project_id: projects[0]?.id || null,
    });
    ctx.navigate(`#/flows/${flow.id}`);
  };
  ctx.view.querySelectorAll('[data-open]').forEach((b) => {
    b.onclick = () => ctx.navigate(`#/flows/${b.dataset.open}`);
  });
  ctx.view.querySelectorAll('[data-triggers]').forEach((b) => {
    b.onclick = () => triggersModal(b.dataset.triggers, ctx);
  });
  ctx.view.querySelectorAll('[data-run]').forEach((b) => {
    b.onclick = () => ctx.navigate(`#/runs/${b.dataset.run}`);
  });
  ctx.view.querySelectorAll('[data-del]').forEach((b) => {
    b.onclick = async () => {
      if (!await confirmAction('Delete this flow together with its run history?', 'Delete')) return;
      await api.del(`/api/flows/${b.dataset.del}`);
      toast('Flow deleted', 'ok');
      flowsView([], ctx);
    };
  });
}

async function triggersModal(flowId, ctx) {
  const triggers = await api.get(`/api/flows/${flowId}/triggers`);
  if (ctx.stale) return;
  const listHtml = triggers.length ? triggers.map((t) => `
    <div class="row" style="gap:8px;padding:8px 0;border-bottom:1px solid var(--line)">
      <span class="badge">${t.kind}</span>
      <b>${esc(t.name || t.id.slice(0, 8))}</b>
      <span class="muted tiny">${t.kind === 'cron' ? esc(t.schedule) : `…/hooks/${t.id.slice(0, 8)}…`}</span>
      ${t.enabled ? '<span class="chip">on</span>' : '<span class="chip muted">off</span>'}
      <span class="muted tiny right">${t.last_fired_at ? 'fired ' + fmtTime(t.last_fired_at) : 'never fired'}</span>
      <button class="btn small" data-fire="${t.id}">Fire</button>
      <button class="btn small" data-toggle="${t.id}" data-on="${t.enabled}">${t.enabled ? 'Disable' : 'Enable'}</button>
      <button class="btn small danger" data-del-t="${t.id}">×</button>
    </div>`).join('') : '<p class="muted tiny">No triggers yet — add a cron schedule or a webhook.</p>';

  modal({
    title: 'Flow triggers',
    body: `
      <div id="trig-list">${listHtml}</div>
      <h3 style="margin:16px 0 8px">Add trigger</h3>
      <div class="row wrap" style="gap:8px">
        <select id="trig-kind"><option value="cron">cron (schedule)</option><option value="webhook">webhook (HTTP)</option></select>
        <input id="trig-name" placeholder="name" style="flex:1;min-width:120px">
        <input id="trig-sched" placeholder="cron: */30 * * * *  (min hour dom mon dow)" style="flex:2;min-width:200px">
      </div>
      <p class="muted tiny" id="trig-hint" style="margin-top:6px"></p>`,
    actions: [
      { label: 'Add', kind: 'primary', onClick: async (overlay) => {
        const kind = overlay.querySelector('#trig-kind').value;
        const body = {
          kind,
          name: overlay.querySelector('#trig-name').value.trim(),
          schedule: overlay.querySelector('#trig-sched').value.trim(),
        };
        try {
          const created = await api.post(`/api/flows/${flowId}/triggers`, body);
          if (created.secret) {
            const url = `${location.origin}${created.hook_path}`;
            modal({
              title: 'Webhook created — secret shown ONCE',
              body: `<p class="muted tiny">Point your git host at this URL and pass the secret
                in <code>X-Trigger-Secret</code> (or <code>?secret=</code>):</p>
                <input readonly value="${esc(url)}" style="width:100%" onclick="this.select()">
                <input readonly value="${esc(created.secret)}" style="width:100%;margin-top:8px" onclick="this.select()">`,
              actions: [{ label: 'OK', kind: 'primary' }],
            });
          } else {
            toast('Trigger added');
          }
        } catch (err) { toast(err.message || 'Error', 'err'); }
        setTimeout(() => triggersModal(flowId, ctx), 100);
      } },
      { label: 'Close' },
    ],
    onMount: (overlay) => {
      const kindEl = overlay.querySelector('#trig-kind');
      const schedEl = overlay.querySelector('#trig-sched');
      const hint = overlay.querySelector('#trig-hint');
      const sync = () => {
        const cron = kindEl.value === 'cron';
        schedEl.style.display = cron ? '' : 'none';
        schedEl.placeholder = 'cron: */30 * * * *  (min hour dom mon dow)';
        hint.textContent = cron
          ? 'Five fields: minute hour day-of-month month day-of-week. 7 = Sunday.'
          : 'After saving you get a URL + secret (shown once) for your git host.';
      };
      kindEl.onchange = sync; sync();
      overlay.querySelectorAll('[data-fire]').forEach((b) => {
        b.onclick = async () => {
          try { const r = await api.post(`/api/triggers/${b.dataset.fire}/fire`);
            toast(`Flow run started: ${r.flow.slice(0, 12)}…`);
          } catch (err) { toast(err.message || 'Error', 'err'); }
        };
      });
      overlay.querySelectorAll('[data-toggle]').forEach((b) => {
        b.onclick = async () => {
          await api.patch(`/api/triggers/${b.dataset.toggle}`, { enabled: b.dataset.on !== 'true' });
          setTimeout(() => triggersModal(flowId, ctx), 100);
        };
      });
      overlay.querySelectorAll('[data-del-t]').forEach((b) => {
        b.onclick = async () => {
          if (!await confirmAction('Delete this trigger?')) return;
          await api.del(`/api/triggers/${b.dataset.delT}`);
          setTimeout(() => triggersModal(flowId, ctx), 100);
        };
      });
    },
  });
}

async function editor(flowId, ctx) {
  const [flow, agents, projects, runs, commands, groupLibrary] = await Promise.all([
    api.get(`/api/flows/${flowId}`), api.get('/api/agents'),
    api.get('/api/projects'), api.get(`/api/flow-runs?flow_id=${flowId}`),
    api.get('/api/commands'), api.get('/api/node-groups'),
  ]);
  if (ctx.stale) return;
  const activeAgents = agents.filter((a) => !a.is_archived);
  const commandsById = Object.fromEntries((commands || []).map((c) => [c.id, c]));
  let graph = JSON.parse(JSON.stringify(flow.graph || { nodes: [], edges: [] }));
  graph.nodes = graph.nodes || [];
  graph.edges = graph.edges || [];
  graph.groups = graph.groups || [];
  let groupTemplates = groupLibrary || [];
  // The definition is the source of truth — refresh the display snapshot of every
  // node that points at a predefined command (the text may have changed since).
  graph.nodes.forEach((n) => {
    if (n.kind === 'script' && n.command_id && commandsById[n.command_id]) {
      n.command = commandsById[n.command_id].command;
    }
  });

  ctx.setChrome(`Flow: ${flow.name}`, `
    <button class="btn small ghost" id="btn-example">Insert example</button>
    <button class="btn small" id="btn-autolayout">Auto layout</button>
    <button class="btn small" id="btn-validate">Validate</button>
    <button class="btn small" id="btn-save">Save</button>
    <button class="btn small primary" id="btn-run">Run ▶</button>`);

  ctx.view.innerHTML = `
    <div class="fc-meta">
      <label class="field"><span class="lbl">Name</span>
        <input type="text" id="f-name" value="${esc(flow.name)}"></label>
      <label class="field"><span class="lbl">Project (shared worktree)</span>
        <select id="f-project"><option value="">— none —</option>
          ${projects.map((p) => `<option value="${p.id}" ${flow.project_id === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select></label>
      <span class="fc-dirty" id="fc-dirty"></span>
      <label class="field fc-desc"><span class="lbl">Description</span>
        <textarea id="f-desc" rows="2" placeholder="What this flow does">${esc(flow.description || '')}</textarea></label>
    </div>
    <div class="fc-shell" id="fc-host"></div>
    <div id="problems"></div>
    <div class="card" style="margin-top:14px">
      <div class="row" style="margin-bottom:8px"><b>Runs of this flow</b>
        <button class="btn small ghost right" id="refresh-runs">refresh</button></div>
      <div id="runs"></div>
    </div>
  `;

  let dirty = false;

  const markDirty = () => {
    dirty = true;
    const badge = ctx.view.querySelector('#fc-dirty');
    if (badge) badge.textContent = '● unsaved changes';
  };
  ctx.view.querySelectorAll('#f-name, #f-desc, #f-project').forEach((el) => el.addEventListener('input', markDirty));

  const canvas = createFlowCanvas({
    host: ctx.view.querySelector('#fc-host'),
    graph, agents: activeAgents, commands: commands || [], onChange: markDirty,
    templates: groupTemplates,
    // The group library: saving a selection, and keeping the palette in sync with it.
    onSaveGroup: async ({ name, nodes, edges }) => {
      const created = await api.post('/api/node-groups', { name, description: '', nodes, edges });
      groupTemplates = [...groupTemplates, created];
      canvas.setTemplates(groupTemplates);
      toast(`Group “${created.name}” saved to the library`, 'ok');
      return created;
    },
    onRenameGroup: async (template, name) => {
      const updated = await api.patch(`/api/node-groups/${template.id}`, { name });
      const index = groupTemplates.findIndex((t) => t.id === template.id);
      if (index >= 0) groupTemplates[index] = updated;
      canvas.setTemplates(groupTemplates);
      toast('Group renamed', 'ok');
    },
    onDeleteGroup: async (template) => {
      if (!await confirmAction(`Delete the group “${template.name}” from the library? A flow that `
        + 'already holds it keeps its nodes.', 'Delete')) return;
      await api.del(`/api/node-groups/${template.id}`);
      groupTemplates = groupTemplates.filter((t) => t.id !== template.id);
      canvas.setTemplates(groupTemplates);
      toast('Group removed from the library', 'ok');
    },
  });
  const autosave = () => { if (dirty) return save({ silent: true }); return null; };

  function payload() {
    const data = canvas.getGraph();
    return {
      name: ctx.view.querySelector('#f-name').value.trim() || 'Flow',
      description: ctx.view.querySelector('#f-desc').value.trim(),
      project_id: ctx.view.querySelector('#f-project').value || null,
      nodes: data.nodes,
      edges: data.edges,
      groups: data.groups,
    };
  }

  async function save({ silent = false } = {}) {
    const body = payload();
    await api.patch(`/api/flows/${flowId}`, body);
    dirty = false;
    const badge = ctx.view.querySelector('#fc-dirty');
    if (badge) badge.textContent = '';
    if (!silent) toast('Flow saved', 'ok');
    return body;
  }

  function renderRuns() {
    const box = ctx.view.querySelector('#runs');
    box.innerHTML = runs.length ? runs.slice(0, 12).map((r) => `
      <div class="row" style="padding:6px 0;border-bottom:1px solid var(--border-soft);cursor:pointer" data-goto="${r.id}">
        ${statusBadge(r.status)}
        <span class="tiny faint">${fmtTime(r.started_at || r.created_at)}</span>
        <span class="tiny mono faint right">${esc((r.inputs?.task || '').slice(0, 34))}</span>
      </div>`).join('') : '<div class="tiny faint">no runs</div>';
    box.querySelectorAll('[data-goto]').forEach((row) => {
      row.onclick = () => ctx.navigate(`#/runs/${row.dataset.goto}`);
    });
  }
  renderRuns();

  ctx.view.querySelector('#refresh-runs').onclick = async () => {
    const fresh = await api.get(`/api/flow-runs?flow_id=${flowId}`);
    runs.length = 0;
    runs.push(...fresh);
    renderRuns();
  };

  document.getElementById('btn-autolayout').onclick = () => {
    canvas.layout();
    toast('Graph laid out', 'ok');
  };
  document.getElementById('btn-save').onclick = () => save();

  document.getElementById('btn-example').onclick = () => {
    if (activeAgents.length < 2) {
      toast('The example needs two agents', 'err');
      return;
    }
    const pick = (i) => activeAgents[i % activeAgents.length].id;
    const example = {
      nodes: [
        { key: 'plan', kind: 'agent', label: 'Plan', agent_id: pick(0), position: { x: 60, y: 40 },
          prompt: 'Plan the work for this task:\n\n{{ inputs.task }}\n\nReturn a concise plan in the plan field.',
          output_schema: { type: 'object', properties: { plan: { type: 'string' } }, required: ['plan'] } },
        { key: 'gate', kind: 'approval', label: 'Plan approval', position: { x: 60, y: 190 },
          message: 'Approve the plan before implementation' },
        { key: 'code', kind: 'agent', label: 'Implementation', agent_id: pick(1), position: { x: 60, y: 340 },
          prompt: 'Implement this plan in the repository:\n\n{{ nodes.plan.output.plan }}\n\nBriefly describe what you changed.' },
        { key: 'test', kind: 'script', label: 'Tests', command: 'git status --short', position: { x: 340, y: 340 } },
        { key: 'review', kind: 'agent', label: 'Review', agent_id: pick(0), position: { x: 620, y: 340 },
          prompt: 'Review the changes. Put the result in the verdict field: "ok" or "changes".',
          output_schema: { type: 'object', properties: { verdict: { type: 'string' } }, required: ['verdict'] } },
      ],
      edges: [
        { from: 'plan', to: 'gate', condition: 'always' },
        { from: 'gate', to: 'code', condition: 'always' },
        { from: 'code', to: 'test', condition: 'always' },
        { from: 'test', to: 'review', condition: 'on_success' },
        { from: 'code', to: 'review', condition: 'on_failure' },
      ],
    };
    graph = example;
    canvas.reload(graph);
    markDirty();
    toast('Example inserted — check the agents and save', 'ok');
  };

  document.getElementById('btn-validate').onclick = async () => {
    await save({ silent: true });
    const result = await api.post(`/api/flows/${flowId}/validate`);
    const box = ctx.view.querySelector('#problems');
    if (result.ok) {
      box.innerHTML = '<div class="notice" style="margin:12px 0 0">The graph is valid.</div>';
      toast('Flow is valid', 'ok');
    } else {
      box.innerHTML = `<div class="notice err" style="margin:12px 0 0"><b>Problems:</b>
        <ul style="margin:6px 0 0">${result.problems.map((p) => `<li>${esc(p)}</li>`).join('')}</ul></div>`;
    }
  };

  document.getElementById('btn-run').onclick = async () => {
    await autosave();
    modal({
      title: 'Run flow',
      body: `<label class="field"><span class="lbl">Inputs (JSON) — available in templates as {{ inputs.… }}</span>
          <textarea id="r-inputs" style="min-height:110px">{"task": "Briefly describe how this repository works"}</textarea></label>
        <label class="field" style="display:flex;gap:9px;align-items:center">
          <input type="checkbox" id="r-isolate" checked style="width:auto">
          <span>Isolate the whole run in a git worktree</span></label>`,
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'START', kind: 'primary',
          onClick: async (overlay) => {
            let inputs = {};
            try {
              inputs = JSON.parse(overlay.querySelector('#r-inputs').value || '{}');
            } catch {
              throw new Error('Inputs must be valid JSON');
            }
            const run = await api.post(`/api/flows/${flowId}/runs`, {
              inputs, isolate: overlay.querySelector('#r-isolate').checked,
            });
            ctx.navigate(`#/runs/${run.id}`);
          },
        },
      ],
    });
  };

  // Ctrl+S saves the whole flow — whatever is being edited right now: the name, the
  // description or the project select (capture phase: before the canvas commits its
  // own inspector fields), and the node the user is typing into. Committing the field
  // re-renders the inspector, which replaces the focused input — so the caret's spot
  // is remembered and restored right after, and the canvas' own (bubble-phase)
  // Ctrl+S handler is skipped to avoid a second commit.
  const onCtrlS = (event) => {
    if (!((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's')) return;
    event.preventDefault();
    event.stopPropagation();
    const active = document.activeElement;
    let caret = null;
    if (active instanceof HTMLSelectElement) {
      active.blur();
    } else if (active instanceof HTMLTextAreaElement || active instanceof HTMLInputElement) {
      caret = { id: active.id, start: active.selectionStart, end: active.selectionEnd };
      active.dispatchEvent(new Event('change'));
    }
    const refocus = () => {
      if (!caret?.id) return;
      const el = ctx.view.querySelector(`#${CSS.escape(caret.id)}`);
      if (!el || el === document.activeElement) return;
      el.focus();
      try { el.setSelectionRange(caret.start, caret.end); } catch { /* no caret in this type */ }
    };
    refocus();
    save().finally(refocus);
  };
  document.addEventListener('keydown', onCtrlS, true);

  // Leaving the editor with unsaved changes would throw them away — the node layout the
  // user arranged above all — so the last state is written back as a silent draft.
  window.addEventListener('hashchange', () => {
    document.removeEventListener('keydown', onCtrlS, true);
    canvas.destroy();
    if (dirty) save({ silent: true }).catch((err) => toast(err.message || 'Could not save the flow', 'err'));
  }, { once: true });
}
