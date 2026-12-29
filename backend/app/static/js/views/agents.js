import { api } from '../api.js';
import { esc, icon, modal, toast, confirmAction, viewMode, viewToggle, wireViewToggle, wireFilter, infoButton, wireBulkBar, bulkReport } from '../ui.js';
import { currentProjectId, currentProject, ctxQuery } from '../context.js';
import { openVersions } from './versions.js';
import { mountTagPicker, sameIdSet, tagFilterQuery, wireTagFilterBar } from '../tags.js';
import { attachmentBoxes } from '../attached-files.js';
import { agentsListHtml, agentFormBodyHtml } from '../templates/agents.js';

// Tag filter (OR logic) for the list: kept across re-renders so toggling a
// chip refetches with the selection instead of losing it.
let agentTagFilter = [];

const filters = { engine: '', permission: '', status: '' };

function wireAgentFilters(root, engines, bulk, selected, reload) {
  const search = root.querySelector('[data-list-filter="agents"]');
  if (!search) return;
  const selects = root.querySelectorAll('[data-agent-filter]');
  const items = root.querySelectorAll('[data-filter-name]');
  const reset = root.querySelector('[data-agent-reset]');
  const apply = wireFilter(root, 'agents', () => {
    let active = 0;
    let archived = 0;
    for (const item of items) {
      const { engine, permission, agent } = item.dataset;
      const status = engines[engine]?.installed ? 'ready' : 'missing';
      if ((filters.engine && filters.engine !== engine) || (filters.permission && filters.permission !== permission)
          || (filters.status && filters.status !== status)) item.hidden = true;
      if (item.hidden) {
        if (selected.delete(agent)) {
          item.querySelector('.bulk-check').checked = false;
          item.classList.remove('bulk-on');
        }
      } else if (agent) active++;
      else archived++;
    }
    root.querySelector('[data-agent-results]').hidden = !active;
    root.querySelector('.agent-archive').hidden = !archived;
    root.querySelector('[data-archive-count]').textContent = archived;
    root.querySelector('[data-agent-empty]').hidden = Boolean(active || archived);
    root.querySelector('[data-filter-count]').textContent = `${active + archived} of ${items.length}`;
    reset.disabled = !agentTagFilter.length && !search.value && !Object.values(filters).some(Boolean);
    bulk.sync();
  });
  selects.forEach((select) => {
    const key = select.dataset.agentFilter;
    select.value = filters[key];
    select.onchange = () => { filters[key] = select.value; apply(); };
  });
  reset.onclick = () => {
    selects.forEach((select) => { filters[select.dataset.agentFilter] = select.value = ''; });
    search.value = '';
    search.dispatchEvent(new Event('input'));
    if (agentTagFilter.length) {
      agentTagFilter = [];
      reload();
    }
  };
}

export async function agentsView(_args, ctx) {
  const mode = viewMode('agents', 'grid');
  const projectId = currentProjectId();
  const projectName = currentProject()?.name || 'project';
  ctx.setChrome('Agents', viewToggle('agents', mode)
    + `<button class="btn primary" id="new-agent" disabled>+ New agent</button>`,
    infoButton(`An agent is a definition: engine (Claude Code / Codex), model, role prompt and a permission set.
      Every session and every flow run creates its own session inside that agent.
      ${projectId
        ? `Showing only the agents of <b>${esc(projectName)}</b> — global agents are offered in the flow editor, not listed here.`
        : 'You are in <b>Global</b> context — only global agents are listed here; project agents show up when that project is selected in the switcher (top right).'}`));
  wireViewToggle(() => agentsView(_args, ctx));
  // The list shows only the context's own agents: a project lists its own
  // (strict), Global lists the global ones. Global agents are offered where
  // they are used — in the flow editor's panel, not here.
  const [agents, projects, engineInfo, envSets, runners] = await Promise.all([
    api.get(`/api/agents?${ctxQuery()}&strict=true${tagFilterQuery(agentTagFilter)}`), api.get('/api/projects'),
    api.get('/api/system/engines'), api.get('/api/env-sets'), api.get('/api/runners'),
  ]);
  if (ctx.stale) return;
  const engines = {};
  (engineInfo.engines || []).forEach((e) => { engines[e.name] = e; });

  ctx.view.innerHTML = agentsListHtml({ agents, mode, engines, projects, runners, filtering: agentTagFilter.length });

  if (ctx.stale) return;
  const create = document.getElementById('new-agent');
  create.onclick = () => openAgentForm(null, projects, engines, ctx, envSets, runners);
  create.disabled = false;
  const tagBar = ctx.view.querySelector('#tag-filter-bar');
  if (tagBar) wireTagFilterBar(tagBar, {
    selected: agentTagFilter,
    onChange: (ids) => { agentTagFilter = ids; agentsView(_args, ctx); },
  });
  ctx.view.querySelectorAll('[data-unarchive]').forEach((chip) => {
    chip.onclick = async () => {
      const agent = agents.find((a) => a.id === chip.dataset.unarchive);
      if (!await confirmAction(
        `Unarchive agent "${agent.name}"? It returns to the active list.`, 'Unarchive')) return;
      try {
        await api.post(`/api/agents/${agent.id}/unarchive`);
        toast('Agent unarchived', 'ok');
      } catch (err) {
        toast(err.message || 'Could not unarchive the agent', 'err');
        return;
      }
      agentsView(_args, ctx);
    };
  });
  const selected = new Set();
  const bulk = wireBulkBar(ctx.view, {
    selected, projects,
    onDelete: async (ids) => {
      if (!await confirmAction(
        `Delete ${ids.length} agent(s) permanently? Their sessions and history go with them — `
        + 'this cannot be undone. A flow that still uses an agent must be edited first.',
        'Delete')) return;
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.del(`/api/agents/${id}?permanent=true`))), 'agent',
        () => agentsView(_args, ctx));
    },
    onMove: async (ids, projectId) => {
      bulkReport(await Promise.allSettled(
        ids.map((id) => api.patch(`/api/agents/${id}/project`, { project_id: projectId }))), 'agent',
        () => agentsView(_args, ctx));
    },
  });

  wireAgentFilters(ctx.view, engines, bulk, selected, () => agentsView(_args, ctx));

  ctx.view.querySelectorAll('[data-agent]').forEach((card) => {
    const agent = agents.find((a) => a.id === card.dataset.agent);
    card.querySelector('[data-act="edit"]').onclick = () => openAgentForm(agent, projects, engines, ctx, envSets, runners);
    card.querySelector('[data-act="versions"]').onclick = () => openVersions({
      kind: 'agent', id: agent.id, name: agent.name,
      onChanged: () => agentsView(_args, ctx),
    });
    card.querySelector('[data-act="duplicate"]').onclick = async (event) => {
      event.currentTarget.disabled = true;
      try {
        const copy = await api.post(`/api/agents/${agent.id}/duplicate`);
        toast(`Created “${copy.name}”`, 'ok');
      } catch (err) {
        toast(err.message || 'Could not duplicate the agent', 'err');
      }
      agentsView(_args, ctx);
    };
    card.querySelector('[data-act="archive"]').onclick = async () => {
      if (!await confirmAction(`Archive agent "${agent.name}"?`, 'Archive')) return;
      await api.del(`/api/agents/${agent.id}`);
      toast('Agent archived', 'ok');
      agentsView(_args, ctx);
    };
    card.querySelector('[data-act="delete"]').onclick = async () => {
      const sessions = agent.sessions || 0;
      if (!await confirmAction(
        `Delete agent "${agent.name}" permanently? `
        + (sessions ? `${sessions} session(s) and their history go with it — ` : '')
        + 'this cannot be undone. A flow that still uses the agent must be '
        + 'edited first (the API refuses while it does).', 'Delete')) return;
      try {
        await api.del(`/api/agents/${agent.id}?permanent=true`);
        toast('Agent deleted', 'ok');
      } catch (err) {
        toast(err.message || 'Could not delete the agent', 'err');
        return;
      }
      agentsView(_args, ctx);
    };
    card.querySelector('[data-act="chat"]').onclick = async () => {
      // The session lands in the current context (project or global), same as
      // "+ New session" in the Sessions view.
      const session = await api.post('/api/sessions', {
        agent_id: agent.id, title: 'New session',
        project_id: currentProjectId() || null,
      });
      ctx.navigate(`#/sessions/${session.id}`);
    };
    card.querySelector('[data-act="test"]').onclick = async () => {
      const res = await api.post(`/api/agents/${agent.id}/smoke`);
      toast('Test started — opening the session', 'ok');
      ctx.navigate(`#/sessions/${res.session_id}`);
    };
  });
}

function wireAgentTabs(overlay) {
  const tabs = [...overlay.querySelectorAll('.agent-tabs [role="tab"]')];
  tabs.forEach((tab, i) => {
    tab.onclick = () => {
      for (const button of tabs) {
        button.setAttribute('aria-selected', button === tab);
        button.tabIndex = button === tab ? 0 : -1;
        overlay.querySelector(`#${button.getAttribute('aria-controls')}`).hidden = button !== tab;
      }
      overlay.querySelector('.body').scrollTop = 0;
      tab.focus();
    };
    tab.onkeydown = (event) => {
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      tabs[(next + tabs.length) % tabs.length].click();
    };
  });
}

function fieldError(overlay, selector, message) {
  const field = overlay.querySelector(selector);
  const panel = field.closest('[role="tabpanel"]');
  overlay.querySelector(`#${panel.getAttribute('aria-labelledby')}`).click();
  field.focus();
  throw new Error(message);
}

export function openAgentForm(agent, projects, engines, ctx, envSets = [], runners = []) {
  const isNew = !agent;
  const a = agent || {
    name: '', description: '', emoji: '🤖', engine: 'claude', model: '', effort: '',
    // project_id: null = global; the form's Scope select picks the project
    // (defaults to the current context for a new agent).
    system_prompt: '', skill_prompt: '', project_id: null, working_dir: '',
    permission_preset: 'safe-edit', isolate_worktree: true, max_turns: 40,
    max_budget_usd: null, turn_timeout_s: 1800, concurrency_limit: 1, engine_opts: {},
    env_sets: [], runner_id: null, capabilities: {},
  };
  const attached = new Set((a.env_sets || []).map((e) => e.id));
  // A new agent joins the context you are working in (the switcher, top
  // right); an existing one keeps the scope it was saved with.
  const scopeDefault = isNew ? currentProjectId() : (a.project_id || '');
  const body = agentFormBodyHtml(a, { projects, engines, envSets, runners, attached, scopeDefault });

  const savedFiles = a.files || [];
  let files = [...savedFiles];
  let fileBoxes = null;
  let tagPicker = null;

  modal({
    title: isNew ? 'New agent' : `Edit: ${a.name}`,
    body,
    drawer: true,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: isNew ? 'Create agent' : 'Save',
        kind: 'primary',
        onClick: async (overlay) => {
          if (!overlay.querySelector('#f-name').value.trim()) fieldError(overlay, '#f-name', 'Name is required');
          await fileBoxes.settle();          // files still uploading belong to the agent
          if (!overlay.isConnected) return;  // cancelled while they were on their way
          // Attachments unticked: nothing new is attached; the saved files stay saved.
          const attach = overlay.querySelector('#f-cap-ingest').checked
            ? files : files.filter((ref) => savedFiles.includes(ref));
          const payload = {
            files: attach,
            name: overlay.querySelector('#f-name').value.trim(),
            emoji: overlay.querySelector('#f-emoji').value.trim() || '🤖',
            description: overlay.querySelector('#f-desc').value.trim(),
            engine: overlay.querySelector('#f-engine').value,
            model: overlay.querySelector('#f-model').value.trim(),
            effort: overlay.querySelector('#f-effort').value,
            // Scope: null = global (every project), an id = the one project
            // this agent belongs to and is visible in.
            project_id: overlay.querySelector('#f-project').value || null,
            working_dir: overlay.querySelector('#f-cwd').value.trim(),
            permission_preset: overlay.querySelector('input[name="preset"]:checked').value,
            system_prompt: overlay.querySelector('#f-system').value,
            skill_prompt: overlay.querySelector('#f-skill').value,
            max_turns: overlay.querySelector('#f-unlimited').checked
              ? 0 : (Number(overlay.querySelector('#f-maxturns').value) || 40),
            max_budget_usd: Number(overlay.querySelector('#f-budget').value) || null,
            turn_timeout_s: Number(overlay.querySelector('#f-timeout').value) || 1800,
            isolate_worktree: overlay.querySelector('#f-isolate').checked,
            approval_bridge: overlay.querySelector('#f-bridge').checked,
            concurrency_limit: Math.min(100, Math.max(1, Math.round(
              Number(overlay.querySelector('#f-concurrency').value) || 1))),
            engine_opts: overlay.querySelector('#f-engine').value === 'custom'
              ? { ...(a.engine_opts || {}),
                  command: overlay.querySelector('#f-command').value.trim() }
              : (a.engine_opts || {}),
            env_set_ids: [...overlay.querySelectorAll('.env-opt input:checked')]
              .map((input) => input.value),
            runner_id: overlay.querySelector('#f-runner').value || null,
            // Capabilities — an absent key means the behaviour is off.
            capabilities: (() => {
              const built = {};
              if (overlay.querySelector('#f-cap-vars').checked) built.input_vars = true;
              if (overlay.querySelector('#f-cap-ingest').checked) {
                built.ingest = { folder: overlay.querySelector('#f-ingest-folder').value.trim() };
              }
              if (overlay.querySelector('#f-cap-review').checked) {
                built.review = { base: overlay.querySelector('#f-review-base').value.trim() || 'main' };
              }
              if (overlay.querySelector('#f-cap-output').checked) {
                const raw = overlay.querySelector('#f-output-schema').value.trim();
                let schema = null;
                try { schema = JSON.parse(raw); } catch (err) {
                  fieldError(overlay, '#f-output-schema', `Output schema is not valid JSON — ${err.message}`);
                }
                if (!schema || typeof schema !== 'object' || Array.isArray(schema)) {
                  fieldError(overlay, '#f-output-schema', 'Output schema must be a JSON object');
                }
                built.output = { schema };
              }
              return built;
            })(),
          };
          // tag_ids is sent on create; on edit only when the selection changed,
          // so an untouched picker leaves the saved tags alone.
          const tagIds = tagPicker?.getIds() || [];
          if (isNew) payload.tag_ids = tagIds;
          else if (!sameIdSet(tagIds, (agent?.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
          if (isNew) await api.post('/api/agents', payload);
          else await api.patch(`/api/agents/${a.id}`, payload);
          toast(isNew ? 'Agent created' : 'Saved', 'ok');
          agentsView([], ctx);
        },
      },
    ],
    onClose: () => tagPicker?.destroy(),
    onMount: (overlay) => {
      wireAgentTabs(overlay);
      const markChanged = () => overlay.querySelector('.agent-form').dispatchEvent(new Event('change', { bubbles: true }));
      const tagHost = overlay.querySelector('#f-tags');
      if (tagHost) {
        try {
          tagPicker = mountTagPicker(tagHost, { initial: agent?.tags || [], onChange: markChanged });
        } catch { tagPicker = null; }
      }
      fileBoxes = attachmentBoxes(overlay);
      fileBoxes.wire('agent-form', {
        list: () => files,
        add: (refs) => { files = [...files, ...refs]; markChanged(); },
        remove: (gone) => { files = files.filter((ref) => !gone.includes(ref)); markChanged(); },
      });
      // --- custom engine: the command field follows the engine select ---
      const engineSel = overlay.querySelector('#f-engine');
      const customField = overlay.querySelector('#custom-engine-field');
      if (engineSel && customField) {
        engineSel.onchange = () => {
          customField.style.display = engineSel.value === 'custom' ? '' : 'none';
        };
      }
      // --- capabilities: each detail field follows its checkbox ---
      for (const [boxSel, fieldSel] of [
        ['#f-cap-ingest', '#ingest-fields'],
        ['#f-cap-review', '#review-base-field'],
        ['#f-cap-output', '#output-schema-field'],
      ]) {
        const box = overlay.querySelector(boxSel);
        const field = overlay.querySelector(fieldSel);
        if (box && field) {
          box.onchange = () => { field.style.display = box.checked ? '' : 'none'; };
        }
      }
      // --- emoji: the picker panel ---
      const emojiPanel = overlay.querySelector('#emoji-panel');
      const emojiInput = overlay.querySelector('#f-emoji');
      overlay.querySelector('#emoji-open').onclick = () => {
        emojiPanel.hidden = !emojiPanel.hidden;
        if (!emojiPanel.hidden) emojiPanel.scrollIntoView({ block: 'nearest' });
      };
      emojiPanel.querySelectorAll('[data-emoji]').forEach((btn) => {
        btn.onclick = () => {
          emojiInput.value = btn.dataset.emoji;
          markChanged();
          emojiPanel.hidden = true;
          emojiPanel.querySelectorAll('.sel').forEach((el) => el.classList.remove('sel'));
          btn.classList.add('sel');
        };
      });
      emojiPanel.querySelectorAll('[data-emoji]').forEach((btn) => {
        if (btn.dataset.emoji === emojiInput.value.trim()) btn.classList.add('sel');
      });

      // --- working directory: the browser ---
      const picker = overlay.querySelector('#dir-picker');
      const cwdInput = overlay.querySelector('#f-cwd');
      const listEl = overlay.querySelector('#dir-list');
      const pathEl = overlay.querySelector('#dir-path');
      const statusEl = overlay.querySelector('#dir-status');
      const shortcutsEl = overlay.querySelector('#dir-shortcuts');
      let current = '';
      let showHidden = false;

      const load = async (path) => {
        listEl.innerHTML = '<p class="hint p-8">loading…</p>';
        try {
          const data = await api.get(`/api/fs/browse?path=${encodeURIComponent(path || '')}`
            + `&show_hidden=${showHidden ? 'true' : 'false'}`);
          current = data.path;
          pathEl.value = data.path;
          shortcutsEl.innerHTML = data.shortcuts.map((sc) =>
            `<button type="button" class="chip" data-goto="${esc(sc.path)}">${esc(sc.label)}</button>`).join('');
          shortcutsEl.querySelectorAll('[data-goto]').forEach((chip) => {
            chip.onclick = () => load(chip.dataset.goto);
          });
          listEl.innerHTML = data.entries.length
            ? data.entries.map((entry) => `<div class="dir-row" data-dir="${esc(entry.path)}">
                <span class="chat-item-ico">${entry.is_git ? icon('git', 13) : icon('folder', 13)}</span>
                <span class="flex1 mono">${esc(entry.name)}</span>
                ${entry.is_git ? '<span class="badge ok dot tiny">git</span>' : ''}
              </div>`).join('')
            : '<p class="hint p-8">no subdirectories</p>';
          listEl.querySelectorAll('[data-dir]').forEach((row) => {
            row.onclick = () => load(row.dataset.dir);
            row.ondblclick = () => { cwdInput.value = row.dataset.dir; picker.hidden = true; markChanged(); };
          });
          overlay.querySelector('#dir-up').disabled = !data.parent;
          overlay.querySelector('#dir-up').onclick = () => data.parent && load(data.parent);
          statusEl.textContent = [data.is_git ? 'git repository' : 'no git (worktree isolation will not work)',
            data.writable ? 'writable' : 'not writable'].join(' · ');
          statusEl.className = `tiny flex1 ${data.is_git && data.writable ? 'faint' : 'warn'}`;
        } catch (err) {
          listEl.innerHTML = `<p class="notice err m-8">${esc(err.message || 'failed to load')}</p>`;
        }
      };

      overlay.querySelector('#cwd-open').onclick = () => {
        picker.hidden = !picker.hidden;
        if (!picker.hidden) load(cwdInput.value.trim() || a.working_dir || '');
      };
      overlay.querySelector('#dir-pick').onclick = () => {
        cwdInput.value = current;
        markChanged();
        picker.hidden = true;
        toast('Working directory set', 'ok');
      };
      overlay.querySelector('#dir-go').onclick = () => load(pathEl.value.trim());
      pathEl.onkeydown = (event) => { if (event.key === 'Enter') { event.preventDefault(); load(pathEl.value.trim()); } };
      overlay.querySelector('#dir-hidden').onclick = (event) => {
        showHidden = !showHidden;
        event.target.classList.toggle('on', showHidden);
        load(current);
      };

      // --- max turns: unlimited ---
      const unlimited = overlay.querySelector('#f-unlimited');
      const maxTurns = overlay.querySelector('#f-maxturns');
      unlimited.onchange = () => {
        maxTurns.disabled = unlimited.checked;
        if (unlimited.checked) {
          maxTurns.dataset.prev = maxTurns.value;
          maxTurns.value = '';
          maxTurns.placeholder = '∞';
        } else {
          maxTurns.value = maxTurns.dataset.prev || 40;
          maxTurns.placeholder = '';
        }
      };

      overlay.querySelectorAll('.env-opt').forEach((opt) => {
        opt.addEventListener('click', () => {
          const box = opt.querySelector('input');
          setTimeout(() => opt.classList.toggle('sel', box.checked), 0);
        });
      });
      overlay.querySelectorAll('.preset').forEach((preset) => {
        preset.addEventListener('change', () => {
          overlay.querySelectorAll('.preset').forEach((p) => p.classList.remove('sel'));
          preset.classList.add('sel');
        });
      });
    },
  });
}
