// The way from a finished run to a pull request: see what would go out, then send it.
import { api } from './api.js';
import { esc, formRow, icon, modal, toast } from './ui.js';

/** The link of a request that exists, and the button for one that does not (yet). */
export function pullRequestHtml(run) {
  const ctx = run.context || {};
  const done = ctx.pull_request;
  const ended = ['succeeded', 'failed', 'cancelled'].includes(run.status);
  const newer = done && run.finished_at && new Date(run.finished_at) > new Date(done.at);
  const link = done?.url ? `<a class="btn small" href="${esc(done.url)}" target="_blank" rel="noopener noreferrer"
      title="${done.created ? 'Open the pull request' : 'The branch is pushed — finish the pull request on the web'}">${icon('pull', 13)} ${
    done.created ? 'Pull request' : 'Finish the pull request'}</a>`
    : done ? `<span class="badge" title="${esc(done.note)}">pushed as ${esc(done.branch)}</span>` : '';
  // Shown without recorded changes too: older runs did not record what agents committed.
  // With nothing to propose the click says why.
  const button = ended && ctx.worktree_branch && (!done || newer)
    ? `<button type="button" class="btn small" id="pull-request">${icon('pull', 13)} ${done ? 'Update the pull request' : 'Create pull request'}</button>` : '';
  return link + button;
}

export function wirePullRequest(root, runId, onDone) {
  const button = root.querySelector('#pull-request');
  if (!button) return;
  button.onclick = async () => {
    button.disabled = true;
    let plan;
    try {
      plan = await api.get(`/api/flow-runs/${runId}/pull-request`);
    } catch (err) {
      toast(err.message || 'Could not prepare the pull request', 'err');
      return;
    } finally { button.disabled = false; }
    openWindow(plan, runId, onDone);
  };
}

function openWindow(plan, runId, onDone) {
  const update = plan.existing?.created;
  const body = update
    ? `<p>The new changes go to the branch <span class="mono">${esc(plan.branch)}</span>, so the pull request shows them by itself.</p>`
    : `${formRow({ label: 'Title', control: `<input type="text" id="pr-title" maxlength="250" value="${esc(plan.title)}">` })}
      ${formRow({ label: 'Description', control: `<textarea id="pr-body" rows="12" class="mono">${esc(plan.body)}</textarea>` })}
      ${formRow({ label: 'Into branch', control: `<input type="text" id="pr-base" class="mono" value="${esc(plan.base)}">` })}
      <label class="settings-feat-row"><input type="checkbox" id="pr-draft"> <span>As a draft</span></label>`;
  modal({
    title: update ? 'Update the pull request' : 'Create a pull request',
    wide: !update,
    body: `${body}
      <p class="tiny faint">Pushes the branch <span class="mono">${esc(plan.branch)}</span> to <span class="mono">${esc(plan.address)}</span>.${
        plan.gh || update ? '' : ' <b>gh</b> is not installed, so you will get a link to finish it on the web.'}</p>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      // A failure keeps the window open, with what was typed (see `modal`).
      { label: update ? 'Push' : 'Create', kind: 'primary', onClick: async (root) => {
        const value = (id) => root.querySelector(id)?.value.trim() || '';
        const done = await api.post(`/api/flow-runs/${runId}/pull-request`, {
          title: value('#pr-title'), body: value('#pr-body'), base: value('#pr-base'),
          draft: !!root.querySelector('#pr-draft')?.checked });
        toast(done.created ? 'The pull request is ready' : 'The branch is pushed — finish it on the web', 'ok');
        onDone();
      } },
    ],
  });
}
