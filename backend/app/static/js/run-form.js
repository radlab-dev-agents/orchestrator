// The parts of a Run window (flow or plan) that the server works out, from
// POST …/run-form: the [[KEY]] values the steps need — marked as missing exactly
// where START would refuse them — and the files the flows bring along.
import { api } from './api.js';
import { fileEntries } from './attached-files.js';
import { esc, icon } from './ui.js';

const plural = (n) => `${n} file${n === 1 ? '' : 's'}`;

/** The files saved with the flow(s): every run gets them. */
export function flowFilesHtml(form, label = 'From the flow') {
  if (!form.files.length) return '';
  const chips = fileEntries(form.files.map((path) => ({ batch: '', path }))).map((entry) => `
    <span class="chip">${icon(entry.dir ? 'folder' : 'attach', 11)}<span class="chip-lbl">${
  esc(entry.name)}${entry.dir ? `/ · ${plural(entry.files.length)}` : ''}</span></span>`).join('');
  return `<div class="field" data-run-flow-files><span class="lbl">${esc(label)}</span>
    <div class="row wrap gap-6">${chips}</div>
    <span class="hint">${form.takes_files
    ? 'Saved with the flow — every run gets them: the agents with Attachments, and script steps.'
    : '⚠ No agent here has “Attachments”, so no agent gets them.'}</span></div>`;
}

const where = (step) => `${step.flow ? `«${step.flow}» → ` : ''}step «${step.node}»`;

/** One field per [[KEY]] a step needs, grouped by agent and step. */
export function keysHtml(form, hint = `Prefilled with the values set on the steps — what you change applies
      to this run only.`) {
  if (!form.steps.length) return '';
  return `<div class="field" data-run-keys><span class="lbl">[[KEY]] values</span>
    ${form.steps.map((step) => `<div class="run-step" data-run-step="${esc(step.step)}">
      <div class="run-step-head">${esc(step.emoji || '🤖')} <b>${esc(step.agent)}</b> ·
        ${esc(where(step))}</div>
      ${step.keys.map((item) => `<label class="run-key">
        <span class="mono run-key-name" title="[[${esc(item.key)}]]">[[${esc(item.key)}]]</span>
        <textarea rows="${Math.min(6, item.value.split('\n').length)}" data-key="${esc(item.key)}"
          data-own="${esc(item.value)}" placeholder="value">${esc(item.value)}</textarea>
        <span class="run-key-state" data-state></span>
      </label>`).join('')}
    </div>`).join('')}
    <span class="hint">${hint}</span></div>`;
}

/** The values changed in the window: `{step: {KEY: value}}`, the `vars` of the run. */
export function typedVars(root) {
  const out = {};
  for (const box of root.querySelectorAll('[data-run-step]')) {
    for (const field of box.querySelectorAll('[data-key]')) {
      if (field.value !== field.dataset.own) {
        (out[box.dataset.runStep] ||= {})[field.dataset.key] = field.value;
      }
    }
  }
  return out;
}

/** "[[PR]] of step «Review»" for every key a run would be refused for. */
export const missingKeys = (form) => form.steps.flatMap((step) => step.keys
  .filter((item) => item.missing).map((item) => `[[${item.key}]] of ${where(step)}`));

/** "summary (step «Plan», step «Review»)" for every input a step would get empty. */
export const emptyInputsText = (found) => (found || []).map((item) => `“${item.name}” (${
  item.steps.map((step) => `step «${step}»`).join(', ')})`).join(', ');

/**
 * Before START: are there inputs left empty? Then the window says which steps would get
 * a gap in their task, and the button becomes "Run anyway". True = go ahead. An empty
 * input is a question, not a refusal: a flow may well do without one.
 */
export async function inputsConfirmed(root, url, body) {
  const fresh = await api.post(url, body).catch(() => null);     // START itself has the last word
  const text = emptyInputsText(fresh?.empty_inputs);
  const box = root.querySelector('[data-empty-inputs]');
  if (!box || !text || box.dataset.seen === text) return true;
  box.dataset.seen = text;
  box.hidden = false;
  box.textContent = `Left empty: ${text}. The agent gets a gap in its task there and may make `
    + 'something up. Fill it in, or run it anyway.';
  const run = root.querySelector('footer .btn.primary');
  if (run) run.textContent = 'Run anyway';
  box.scrollIntoView({ block: 'nearest' });
  return false;
}

/** Where `inputsConfirmed` speaks; put it at the end of the window. */
export const EMPTY_INPUTS_BOX = '<div class="notice warn mt-12" data-empty-inputs role="alert" hidden></div>';

function paint(root, form, changed) {
  for (const step of form.steps) {
    const box = root.querySelector(`[data-run-step="${CSS.escape(step.step)}"]`);
    for (const item of step.keys) {
      const field = box?.querySelector(`[data-key="${CSS.escape(item.key)}"]`);
      const state = field?.parentElement.querySelector('[data-state]');
      if (!state) continue;
      let text = field.value === field.dataset.own ? 'from the flow' : changed;
      if (item.missing) text = '⚠ missing';
      else if (!field.value) text = '';
      state.textContent = text;
      state.classList.toggle('missing', item.missing);
    }
  }
}

/**
 * Keep the marks right while the window is filled in: the server answers as it will
 * on START. `body()` is what the window holds now; `onForm` gets every answer.
 */
export function wireRunForm(root, url, form, body, onForm, changed = 'this run') {
  paint(root, form, changed);
  onForm?.(form);
  if (!form.steps.length) return () => {};
  let timer = 0;
  let asked = 0;
  const refresh = async () => {
    let sent;
    try { sent = body(); } catch { return; }          // a half-typed input name
    const mine = ++asked;
    const fresh = await api.post(url, sent).catch(() => null);
    if (!fresh || mine !== asked || !root.isConnected) return;
    paint(root, fresh, changed);
    onForm?.(fresh);
  };
  const soon = () => { clearTimeout(timer); timer = setTimeout(refresh, 250); };
  root.addEventListener('input', soon);
  root.addEventListener('change', soon);
  return soon;
}
