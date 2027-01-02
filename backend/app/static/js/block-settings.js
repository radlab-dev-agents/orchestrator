// The settings of a block of a plan: everything the Run window of its flow has, for this flow
// in this plan. What is not changed here is as in the flow. `step.settings` holds only what is
// (services/run_settings.py): {inputs, vars, files, safe_copy, notify}.
import { api } from './api.js';
import { attachedFilesHtml } from './attached-files.js';
import { inputKeys, kvEditor, readKv, wireKv } from './kv.js';
import { inForce, ruleFields, ruleWords, wireRule } from './notify-rules.js';
import { flowFilesHtml, keysHtml, missingKeys, typedVars, wireRunForm } from './run-form.js';
import { copyFields, copyFor, copyGap, copySaid, copyWords, wireCopy } from './safe-copy.js';
import { esc, moreOptions, toast } from './ui.js';

const empty = (value) => !value || !Object.keys(value).length;
const count = (n, word) => (n ? `${n} ${word}${n === 1 ? '' : 's'}` : '');

/** Which sections of a block say something of their own. */
export function ownParts(settings) {
  const own = settings || {};
  return { task: !empty(own.inputs) || !empty(own.vars) || Boolean(own.files?.length),
    copy: !empty(own.safe_copy), notify: !empty(own.notify) };
}

/** The gaps between the flows of a plan that do not share one copy: [{index, text}]. */
export function planGaps(steps, flowsById) {
  const copies = steps.map((step) => copyFor(flowsById[step.flow_id], step.settings?.safe_copy));
  return copies.flatMap((copy, index) => {
    const text = index ? copyGap(flowsById[steps[index - 1].flow_id]?.name || 'the flow before', copies[index - 1], copy) : '';
    return text ? [{ index, text }] : [];
  });
}

const SECTIONS = { task: 'What it works on', copy: 'Safe copy and merging', notify: 'Notifications' };
const PARTS = { task: ['inputs', 'vars', 'files'], copy: ['safe_copy'], notify: ['notify'] };
const open = new Set();                      // the folds stay as they were left
const back = (part) => `<button type="button" class="btn small ghost mt-4" data-block-back="${part}">Back to the settings of the flow</button>`;

/**
 * Draws the sections into `box` and keeps `step.settings` right. `flow` is the flow of the
 * block, `gap` why it would not see the changes of the one before, `oneCopy` whether the plan
 * shares one. `onChange(field)` after every edit; `boxes`: the canvas's `attachmentBoxes`.
 */
export async function mountBlockSettings(box, { step, flow, chain, first, gap, oneCopy, boxes, onChange }) {
  const url = '/api/flow-chains/block-form';
  const chainId = String(chain.id).startsWith('new:') ? null : chain.id;
  const ask = () => ({ flow_id: step.flow_id, chain_id: chainId, first,
    inputs: step.settings?.inputs || {}, vars: step.settings?.vars || {} });
  let form;
  try {
    form = await api.post(url, ask());
  } catch (err) {
    if (box.isConnected) box.innerHTML = `<p class="tiny faint">Could not read the settings of this flow: ${esc(err.message || '')}</p>`;
    return;
  }
  if (!box.isConnected) return;              // something else was picked meanwhile

  const own = () => step.settings || {};
  const set = (values, field = null) => {
    const next = { ...own(), ...values };
    if (Object.keys(values).every((key) => JSON.stringify(own()[key] ?? null) === JSON.stringify(next[key])
      || (empty(own()[key]) && empty(next[key])))) return;       // a field left as it was
    step.settings = next;
    onChange(field);
    paint();
  };
  const keys = inputKeys(flow?.graph);
  const above = copyFor(flow);
  const { inherited, alone, channels } = form.notify;
  const rule = () => inForce({ rule: own().notify || {}, inherited });
  const scope = `block:${step.flow_id}`;

  const words = {
    task: () => [count(Object.keys(own().inputs || {}).length, 'input'),
      count(Object.values(own().vars || {}).reduce((n, v) => n + Object.keys(v).length, 0), '[[KEY]] value'),
      count((own().files || []).length, 'file'),
      missingKeys(form).length ? '⚠ values missing' : ''].filter(Boolean).join(' · ')
      || (keys.length || form.steps.length ? 'nothing set here' : 'nothing to fill in'),
    copy: () => (oneCopy ? 'one copy for the whole plan' : copyWords(copyFor(flow, own().safe_copy))),
    notify: () => (channels.length ? ruleWords(rule(), channels, 'block') : 'no channel yet'),
  };
  const bodies = {
    task: () => `${keys.length || !empty(own().inputs) ? `<div class="field"><span class="lbl">Inputs</span>
          ${kvEditor('block-inputs', { keys, values: own().inputs || {}, typed: true, add: false })}
          <span class="hint">What is typed when the plan is run goes over it.</span></div>` : ''}
      <div data-block-keys>${keysHtml(form, 'Prefilled with the values set on the steps — what you change applies to this block only.')}</div>
      ${flowFilesHtml(form)}
      ${form.takes_files ? `<div class="field"><span class="lbl">More files for this block</span>${attachedFilesHtml(scope)}</div>` : ''}
      ${keys.length || form.steps.length || form.takes_files || !empty(own().inputs) ? '' : '<p class="tiny faint m-0">This flow asks for nothing, and none of its agents takes files.</p>'}`,
    copy: () => `${oneCopy ? `<p class="tiny faint mt-0">This plan has one copy for all its flows, so a run of the plan
        does not use this. It holds when the flow starts by itself: on a schedule, by a webhook or after another run.</p>` : ''}
      ${copyFields('block', copyFor(flow, own().safe_copy), { branch: own().safe_copy?.target_branch || '', placeholder: above.target_branch })}
      <p class="notice warn tiny" data-block-gap hidden></p>`,
    notify: () => ruleFields({ rule: own().notify || {}, inherited, channels }, 'block'),
  };
  const part = (name) => `<div data-block="${name}">${moreOptions(SECTIONS[name], `${bodies[name]()}<div data-block-own="${name}">${back(name)}</div>`, ['…'])}</div>`;

  /** What is written on the folds, and the way back where something is set. */
  function paint() {
    const parts = ownParts(step.settings);
    for (const name of Object.keys(SECTIONS)) {
      const fold = box.querySelector(`[data-block="${name}"]`);
      if (!fold) return;
      const said = `${parts[name] && name !== 'task' ? 'set here: ' : ''}${words[name]()}`;
      Object.assign(fold.querySelector('summary > small'), { textContent: said, title: said });
      fold.querySelector('[data-block-own]').hidden = !parts[name];
    }
    const note = box.querySelector('[data-block-gap]');
    const text = oneCopy ? '' : gap();
    note.hidden = !text;
    note.textContent = text;
  }

  function wire(name) {
    const root = box.querySelector(`[data-block="${name}"]`);
    const fold = root.querySelector('details');
    fold.open = open.has(name);
    fold.addEventListener('toggle', () => { open[fold.open ? 'add' : 'delete'](name); });
    root.querySelector('[data-block-back]').onclick = () => {
      const rest = { ...own() };
      PARTS[name].forEach((key) => delete rest[key]);
      step.settings = rest;
      onChange();
      draw(name);
      paint();
    };
    if (name === 'task') {
      let soon = () => {};
      wireKv(root, 'block-inputs', () => {
        try { set({ inputs: readKv(root, 'block-inputs') }); } catch (err) { toast(err.message, 'err'); }
      });
      const typed = own().vars || {};
      root.querySelectorAll('[data-run-step]').forEach((el) => el.querySelectorAll('[data-key]').forEach((field) => {
        const value = typed[el.dataset.runStep]?.[field.dataset.key];
        if (value !== undefined) field.value = value;
      }));
      const keyBox = root.querySelector('[data-block-keys]');
      keyBox.addEventListener('change', () => { set({ vars: typedVars(keyBox) }); soon(); }, true);
      soon = wireRunForm(root, url, form, () => ({ ...ask(), vars: typedVars(keyBox) }), (fresh) => { form = { ...form, steps: fresh.steps }; paint(); }, 'this block');
      boxes.wire(scope, {
        list: () => own().files || [],
        add: (refs) => set({ files: [...(own().files || []), ...refs] }),
        remove: (gone) => set({ files: (own().files || []).filter((ref) => !gone.some((g) => g.batch === ref.batch && g.path === ref.path)) }),
      });
    } else if (name === 'copy') {
      wireCopy(root, 'block', (copy) => {
        set({ safe_copy: copySaid(copy, above) }, document.activeElement?.type === 'text' ? document.activeElement : null);
      });
    } else {
      const fields = wireRule(root, { rule: own().notify || {}, inherited, channels }, 'block', () => {
        try {
          // What differs from the plan, and from the flow alone: a start outside the plan.
          set({ notify: { ...fields.read(alone), ...fields.read() } });
        } catch (err) { toast(err.message, 'err'); }
      });
    }
  }
  function draw(name) {
    box.querySelector(`[data-block="${name}"]`).outerHTML = part(name);
    wire(name);
  }
  box.innerHTML = `<p class="tiny faint mt-8 mb-4">For this flow in this plan. What you do not change is as in the flow.</p>
    ${Object.keys(SECTIONS).map(part).join('')}`;
  Object.keys(SECTIONS).forEach(wire);
  paint();
}
