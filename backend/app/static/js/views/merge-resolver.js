// Merge conflict resolver: a merge that stopped on conflicts stays in
// progress (MERGE_HEAD), and this window finishes it by hand. The user picks
// ours/theirs per file or edits the result; the helper only proposes, never
// writes. Closing with unresolved files asks for confirmation first.
import { api } from '../api.js';
import { copilotComplete, copilotFeature, loadCopilot } from '../copilot.js';
import { closeModal, confirmAction, esc, modal, toast } from '../ui.js';

const pane = (title, text) => `<div style="flex:1;min-width:200px">
  <div class="tiny faint" style="margin-bottom:4px">${esc(title)}</div>
  <pre class="mono" style="white-space:pre-wrap;font-size:11px;max-height:220px;overflow:auto">${esc(text || '(empty)')}</pre>
</div>`;

export async function openMergeResolver({ kind, id, onDone }) {
  const base = kind === 'plan' ? `/api/plan-runs/${id}/merge-conflict`
    : `/api/flow-runs/${id}/merge-conflict`;
  let state;
  try {
    state = await api.get(base);
  } catch (err) {
    toast(err.message || 'No open merge conflict', 'err');
    return;
  }
  if (!state.files?.length) {
    toast('Nothing to resolve — the merge is already finished', 'ok');
    onDone?.();
    return;
  }
  await loadCopilot();
  const helperOn = copilotFeature('merge_helper');
  let selected = state.files[0];
  let remaining = [...state.files];

  const render = (overlay) => {
    const versions = state.versions.find((v) => v.path === selected) || {};
    overlay.querySelector('.body').innerHTML = `
      <p class="tiny faint">Merging <span class="mono">${esc(state.branch)}</span> into
        <span class="mono">${esc(state.target)}</span>. Resolve each file, then complete the merge.</p>
      <div class="row wrap" style="gap:6px;margin:8px 0">
        ${state.files.map((name) => `<button class="btn small ${name === selected ? 'primary' : 'ghost'}"
          data-file="${esc(name)}">${remaining.includes(name) ? '● ' : '✓ '}${esc(name)}</button>`).join('')}
      </div>
      <div class="row" style="gap:10px;align-items:flex-start">
        ${pane('Base (common ancestor)', versions.base)}
        ${pane('Ours (target branch)', versions.ours)}
        ${pane('Theirs (run branch)', versions.theirs)}
      </div>
      <label class="field" style="margin-top:10px"><span class="lbl">Result — edit, or accept a side</span>
        <textarea id="mr-editor" class="mono" style="min-height:180px;width:100%">${esc(versions.current || '')}</textarea></label>
      <div class="row wrap" style="gap:6px">
        <button class="btn small" id="mr-ours">Accept ours</button>
        <button class="btn small" id="mr-theirs">Accept theirs</button>
        <button class="btn small primary" id="mr-save">Save file (stage)</button>
      </div>
      ${helperOn ? `<div style="margin-top:14px;border-top:1px solid var(--border);padding-top:10px">
        <div class="tiny faint" style="margin-bottom:6px">Helper — proposes only, never writes</div>
        <div class="row" style="gap:6px">
          <input type="text" id="mr-instruction" style="flex:1" placeholder="Describe what the merged file should contain (optional)">
          <button class="btn small" id="mr-resolve">Resolve by description</button>
          <button class="btn small" id="mr-propose">Propose</button>
          <button class="btn small ghost" id="mr-explain">Explain</button>
          <button class="btn small ghost" id="mr-translate">Translate</button>
        </div>
        <div id="mr-helper-out" class="tiny" style="margin-top:8px"></div>
      </div>` : ''}
      <div class="row wrap" style="gap:6px;margin-top:14px">
        <button class="btn small danger" id="mr-abort">Abort merge</button>
        <button class="btn small primary" id="mr-complete" ${remaining.length ? 'disabled' : ''}>Complete merge</button>
      </div>`;
    overlay.querySelectorAll('[data-file]').forEach((btn) => {
      btn.onclick = () => { selected = btn.dataset.file; render(overlay); };
    });
    const editor = overlay.querySelector('#mr-editor');
    overlay.querySelector('#mr-ours').onclick = () => { editor.value = versions.ours || ''; };
    overlay.querySelector('#mr-theirs').onclick = () => { editor.value = versions.theirs || ''; };
    overlay.querySelector('#mr-save').onclick = async () => {
      const result = await api.post(`${base}/file`, { path: selected, content: editor.value });
      remaining = result.remaining || [];
      toast(remaining.length ? `Saved — ${remaining.length} file(s) left` : 'All files resolved', 'ok');
      render(overlay);
    };
    overlay.querySelector('#mr-abort').onclick = async () => {
      if (!await confirmAction('Abort the merge? The repository returns to the target branch as it was.', 'Abort')) return;
      await api.post(`${base}/abort`, {});
      toast('Merge aborted', 'ok');
      closeModalSafe();
      onDone?.();
    };
    overlay.querySelector('#mr-complete').onclick = async () => {
      const result = await api.post(`${base}/complete`, {});
      toast(`Merged into ${result.target || 'the target branch'}`, 'ok');
      closeModalSafe();
      onDone?.();
    };
    if (helperOn) {
      const out = overlay.querySelector('#mr-helper-out');
      const ask = async (fn) => {
        out.textContent = 'Thinking…';
        try { out.innerHTML = `<pre class="mono" style="white-space:pre-wrap;font-size:12px">${esc(await fn())}</pre>`; }
        catch (err) { out.textContent = err.message || 'Helper failed'; }
      };
      overlay.querySelector('#mr-propose').onclick = () => ask(async () => {
        const proposal = await api.post(`${base}/propose`, { path: selected });
        editor.value = proposal.proposal;
        return 'Proposal placed in the editor — review, then Save file.';
      });
      overlay.querySelector('#mr-resolve').onclick = () => ask(async () => {
        const instruction = overlay.querySelector('#mr-instruction').value.trim();
        if (!instruction) return 'Describe what the merged file should contain first.';
        const proposal = await api.post(`${base}/propose`, { path: selected, instruction });
        editor.value = proposal.proposal;
        return 'Proposal placed in the editor — review, then Save file.';
      });
      overlay.querySelector('#mr-explain').onclick = () => ask(async () => {
        const reply = await copilotComplete('explain', {
          prompt: `Merge conflict in ${selected}. Base, ours (target) and theirs (run) versions are in the resolver. Explain why this conflict likely happened and what each side changed.`,
          status: 'conflict',
        });
        return reply.text || reply;
      });
      overlay.querySelector('#mr-translate').onclick = () => ask(async () => {
        const reply = await copilotComplete('translate', { text: editor.value });
        return reply.text || reply;
      });
    }
  };

  const overlay = modal({
    title: 'Resolve merge conflicts',
    body: '',
    wide: true,
    actions: [{ label: 'Close', kind: 'ghost' }],
    confirmClose: async () => {
      if (!remaining.length) return true;
      return confirmAction(
        `There are still ${remaining.length} unresolved file(s). Leave the merge in progress?`,
        'Leave anyway');
    },
    onMount: (overlay) => render(overlay),
  });
  return overlay;
}

function closeModalSafe() {
  closeModal();
}
