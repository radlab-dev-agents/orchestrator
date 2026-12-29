// A chat that went well becomes a flow: pick the messages worth repeating, get the steps.
import { api } from './api.js';
import { esc, formRow, modal, toast } from './ui.js';

export async function openChatFlow(sessionId) {
  const plan = await api.get(`/api/sessions/${sessionId}/flow`);
  if (!plan.steps.length) {
    toast('There is nothing to make a flow from yet: no message has a finished answer', 'err');
    return;
  }
  const steps = plan.steps.map((step, n) => `
    <div class="chat-flow-step">
      <input type="checkbox" data-use="${n}" checked aria-label="Use message ${n + 1}">
      <div class="flex1"><input type="text" data-label="${n}" maxlength="120" value="${esc(step.label)}" aria-label="Name of the step">
        <textarea data-prompt="${n}" rows="2" aria-label="What the agent does in the step">${esc(step.prompt)}</textarea></div>
    </div>`).join('');
  modal({
    title: 'Make a flow from this chat',
    wide: true,
    body: `${formRow({ label: 'Name', control: `<input type="text" id="cf-name" maxlength="200" value="${esc(plan.name)}">` })}
      <div class="field"><span class="lbl">Steps</span>
        <span class="hint">Each message is one step. Uncheck what was a detour. A step does not remember the chat,
          only the answer of the step before it, so write out words like “that file”.</span>${steps}</div>
      <label class="settings-feat-row"><input type="checkbox" id="cf-task">
        <span>The first step gets a new task every time <span class="tiny faint">(typed when the flow is run)</span></span></label>
      ${formRow({ label: 'Repeat the last step until this command passes', control: `<input type="text" id="cf-check" class="mono" list="cf-checks"
          value="${esc(plan.checks[0] || '')}" placeholder="e.g. npm test" spellcheck="false" autocomplete="off">
        <datalist id="cf-checks">${plan.checks.map((c) => `<option value="${esc(c)}">`).join('')}</datalist>`,
    hint: plan.checks.length ? 'The agent ran this in the chat. Empty = no check.' : 'Empty = no check.' })}`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      // An error keeps the window open, with what was typed (see `modal`).
      { label: 'Create flow', kind: 'primary', onClick: async (root) => {
        const picked = plan.steps.map((_, n) => n)
          .filter((n) => root.querySelector(`[data-use="${n}"]`).checked)
          .map((n) => ({ label: root.querySelector(`[data-label="${n}"]`).value.trim() || `Step ${n + 1}`,
            prompt: root.querySelector(`[data-prompt="${n}"]`).value.trim() }));
        if (!picked.length) { toast('Check at least one message', 'err'); return false; }
        const flow = await api.post(`/api/sessions/${sessionId}/flow`, {
          name: root.querySelector('#cf-name').value.trim() || plan.name, steps: picked,
          check: root.querySelector('#cf-check').value.trim(), ask_task: root.querySelector('#cf-task').checked });
        toast('Flow created', 'ok');
        location.hash = `#/flows/${flow.id}`;
        return true;
      } },
    ],
    onMount: (root) => {
      const redraw = () => root.querySelectorAll('.chat-flow-step').forEach((row, n) => {
        const on = root.querySelector(`[data-use="${n}"]`).checked;
        row.classList.toggle('off', !on);
      });
      root.querySelectorAll('[data-use]').forEach((box) => { box.onchange = redraw; });
    },
  });
}
