// Ready-made flows: pick one, open a link or a file, look at what it does, add it.
import { api } from '../api.js';
import { currentProjectId, getProjects } from '../context.js';
import { inSight } from '../marks.js';
import { PRESets } from '../templates/agents.js';
import { confirmAction, emptyState, esc, formRow, icon, infoButton, modal, moreOptions, toast } from '../ui.js';

export const KIND_ICON = { agent: 'agent', approval: 'approval', script: 'script', subflow: 'subflow',
  foreach: 'repeat', decision: 'decision', pull_request: 'pull' };

/** Show what a flow (`{id}` of the gallery, a link or a document) would bring, and offer to add it. */
export async function lookAtFlow(body, ctx, button = null) {
  if (button) button.disabled = true;
  try {
    await openLook(await api.post('/api/gallery/look', body), ctx, !body.id);
  } catch (err) {
    // A link to a computer of this network is read only once the user agreed to that one.
    const near = !body.near && err.detail?.near;
    if (near && await confirmAction(`This link leads to a computer in your own network (${near}). Open it only if somebody there shared a flow with you.`, 'Open', 'primary')) {
      await lookAtFlow({ ...body, near }, ctx);
    } else if (!near) toast(err.message || 'Could not read the flow', 'err');
  }
  if (button) button.disabled = false;
}

export async function galleryView(_args, ctx) {
  ctx.setChrome('Ready-made flows', '<button class="btn" id="gallery-file">Open a file</button>',
    infoButton('A flow to start from. Before it is added you see every command it runs. A flow from somebody else '
      + 'comes as a link or a file; to share yours, open its ⋯ menu and choose <b>Share…</b> (somebody on your network) or <b>Save as a file</b>.'));
  const flows = await api.get('/api/gallery');
  if (ctx.stale) return;
  ctx.view.innerHTML = `
    <form class="row gap-8 mb-16" id="gallery-link">
      <input type="url" class="flex1" id="gallery-url" required placeholder="Or paste a link to a shared flow"
        aria-label="Link to a shared flow" autocomplete="off" spellcheck="false">
      <button class="btn" type="submit">Look</button>
    </form>
    ${flows.length ? `<div class="grid">${flows.map((flow) => `
      <div class="card gallery-card">
        <b>${esc(flow.name)}</b>
        <p class="tiny muted">${esc(flow.description)}</p>
        <div class="gallery-steps">${flow.steps.map((step) => `<span class="chip">${icon(KIND_ICON[step.kind] || 'agent', 12)} ${esc(step.label)}</span>`)
    .join('<span class="faint">→</span>')}</div>
        <div class="row"><button type="button" class="btn small primary right" data-look="${esc(flow.id)}">Use</button></div>
      </div>`).join('')}</div>` : emptyState('The gallery is empty', 'Paste a link or open a file.')}`;

  const look = (body, button) => lookAtFlow(body, ctx, button);
  ctx.view.querySelectorAll('[data-look]').forEach((btn) => {
    btn.onclick = () => look({ id: btn.dataset.look }, btn);
  });
  ctx.view.querySelector('#gallery-link').onsubmit = (event) => {
    event.preventDefault();
    look({ url: ctx.view.querySelector('#gallery-url').value.trim() }, event.target.querySelector('button'));
  };
  document.getElementById('gallery-file').onclick = () => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.json,application/json';
    input.onchange = async () => {
      let content;
      try { content = JSON.parse(await input.files[0].text()); } catch { toast('This file is not a flow', 'err'); return; }
      look({ document: content });
    };
    input.click();
  };
}

function commandHtml(item) {
  return `<div class="gallery-command${item.warnings.length ? ' warn' : ''}">
    <div class="tiny"><b>${esc(item.step)}</b> ${esc(item.kind)}${item.flow ? ` <span class="faint">in “${esc(item.flow)}”</span>` : ''}</div>
    <pre>${esc(item.command)}</pre>
    ${item.warnings.length ? `<div class="tiny gallery-warning">${icon('warning', 12)} ${esc(item.warnings.join(', '))}</div>` : ''}</div>`;
}

async function openLook({ document: doc, commands, effects }, ctx, foreign) {
  const [allAgents] = await Promise.all([api.get('/api/agents')]);
  const projectId = currentProjectId();
  const projects = getProjects();
  const usable = (project) => inSight(allAgents).filter((a) => !a.project_id || a.project_id === project);
  const agentOptions = (project, chosen, index) => {
    const list = usable(project);
    const pick = list.some((a) => a.id === chosen) ? chosen : list[index % (list.length || 1)]?.id;
    return list.map((a) => `<option value="${esc(a.id)}" ${a.id === pick ? 'selected' : ''}>${esc(a.emoji || '')} ${esc(a.name)} (${
      esc(PRESets[a.permission_preset]?.label || a.permission_preset)})</option>`).join('') || `<option value="">${allAgents.length ? 'No agent here, choose another project' : 'Create an agent first'}</option>`;
  };
  const prompts = [doc, ...doc.flows].flatMap((flow) => flow.nodes).filter((n) => n.kind === 'agent' && n.prompt);
  const risky = commands.filter((c) => c.warnings.length).length;
  // With a command to answer for, its text is shown as it will run.
  const filled = (root, text) => doc.questions.reduce((out, q) => out.replaceAll(`<<${q.key}>>`,
    root?.querySelector(`[data-answer="${CSS.escape(q.key)}"]`)?.value.trim() || q.value), text);
  const commandsHtml = (root) => commands.map((c) => commandHtml({ ...c, command: filled(root, c.command) })).join('');

  modal({
    title: doc.name,
    wide: true,
    body: `
      ${doc.description ? `<p>${esc(doc.description)}</p>` : ''}
      ${doc.needs ? `<p class="tiny muted">Needs ${esc(doc.needs)}.</p>` : ''}
      ${foreign ? '<div class="notice warn">Somebody else made this flow. Read the commands and what the agents are told before you add it: a run does all of it on your computer.</div>' : ''}
      ${formRow({ label: 'Name', control: `<input type="text" id="g-name" maxlength="200" value="${esc(doc.name)}">` })}
      ${formRow({ label: 'Project', control: `<select id="g-project"><option value="">Every project</option>${projects.map((p) =>
    `<option value="${esc(p.id)}" ${p.id === projectId ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select>` })}
      ${doc.roles.map((role, n) => formRow({ label: role.name, hint: esc(role.about),
    control: `<select data-role="${esc(role.key)}" data-index="${n}">${agentOptions(projectId, null, n)}</select>` })).join('')}
      ${doc.questions.map((q) => formRow({ label: q.label,
    control: `<input type="text" class="mono" data-answer="${esc(q.key)}" value="${esc(q.value)}" spellcheck="false" autocomplete="off">` })).join('')}
      <div class="field"><span class="lbl">What it runs on your computer</span>
        <div id="g-commands">${commandsHtml(null)}</div>
        ${effects.map((text) => `<div class="tiny gallery-warning">${icon('pull', 12)} ${esc(text)}</div>`).join('')}
        <span class="hint">${commands.length ? `${risky ? `${risky} of ${commands.length} deserve a second look. ` : ''}` : 'No commands of its own. '}Agents
          also run commands, as far as their permissions (in brackets above) allow.</span></div>
      ${prompts.length ? moreOptions('What the agents are told', prompts.map((n) =>
    `<div class="gallery-command"><div class="tiny"><b>${esc(n.label || n.key)}</b></div><pre>${esc(n.prompt)}</pre></div>`).join('')) : ''}`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      // An error keeps the window open, with what was typed (see `modal`).
      { label: 'Add flow', kind: 'primary', onClick: async (root) => {
        const values = (attr) => Object.fromEntries([...root.querySelectorAll(`[data-${attr}]`)]
          .map((el) => [el.dataset[attr], el.value.trim()]));
        const flow = await api.post('/api/gallery/add', { document: doc, name: root.querySelector('#g-name').value.trim(),
          project_id: root.querySelector('#g-project').value || null, agents: values('role'), answers: values('answer') });
        toast('Flow added. Nothing runs until you press Run.', 'ok');
        ctx.navigate(`#/flows/${flow.id}`);
      } },
    ],
    onMount: (root) => {
      root.querySelector('#g-project').onchange = (event) => root.querySelectorAll('[data-role]').forEach((el) => {
        el.innerHTML = agentOptions(event.target.value || null, el.value, Number(el.dataset.index));
      });
      root.querySelectorAll('[data-answer]').forEach((el) => {
        el.oninput = () => { root.querySelector('#g-commands').innerHTML = commandsHtml(root); };
      });
    },
  });
}

/** A flow as a file for somebody else, without anything of this app in it. */
export async function saveFlowFile(flowId) {
  const document_ = await api.get(`/api/flows/${flowId}/share`);
  const url = URL.createObjectURL(new Blob([JSON.stringify(document_, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `${document_.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'flow'}.flow.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
  toast('Saved. Your agents, keys and files are not in it, but read the prompts before you share.', 'ok');
}
