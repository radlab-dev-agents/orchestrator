// What is told about a run, a flow, a plan, a chat… and through which channels: one form for
// every level, its window, and the menu entry that opens it. A level stores only what differs
// from the one above it (services/notify_rules.py); the form shows what is really in force.
import { api } from './api.js';
import { closeModal, esc, modal, moreOptions, toast } from './ui.js';

const RUNS = ['start', 'end', 'step_start', 'step_end'];
/** What can be told at each level. */
export const TOLD = {
  settings: [...RUNS, 'chat_end'], project: [...RUNS, 'chat_end'], flow: RUNS, plan: RUNS,
  trigger: RUNS, block: RUNS, run: RUNS, plan_run: RUNS, session: ['chat_end'],
};
const WORDS = {
  start: 'When a run starts', end: 'When a run ends', step_start: 'When each step starts',
  step_end: 'When each step ends', chat_end: 'When an answer in a chat is ready',
};
const ONE = {
  run: { start: 'When the run starts', end: 'When the run ends' },
  block: { start: 'When the flow starts', end: 'When the flow ends' },
  plan: { start: 'When the plan starts', end: 'When the plan ends' },
  plan_run: { start: 'When the plan starts', end: 'When the plan ends' },
  session: { chat_end: 'When an answer is ready' },
};
const ABOVE = {
  project: 'Settings', flow: 'the project and Settings', plan: 'the project and Settings',
  trigger: 'the flow', block: 'the flow', run: 'the flow', plan_run: 'the plan', session: 'the project and Settings',
};
const SWITCHES = new Set(['start', 'step_start']);
const isOn = (value) => value === true || value === 'always' || value === 'failed';
const same = (a, b) => a.length === b.length && a.every((id) => b.includes(id));

/** The rule in force: what is said here over what holds above. */
export const inForce = ({ rule, inherited }) => ({ ...inherited, ...rule });

/**
 * The rule to save, from what the form says: only what differs from `inherited`.
 * `form` has every field; `step_channels` and `decision_channels` are null when switched off.
 */
export function said(form, inherited, channels) {
  const all = channels.map((c) => c.id);
  const fields = ['start', 'end', 'step_start', 'step_end', 'chat_end'].filter((f) => f in form);
  const rule = Object.fromEntries(fields.filter((f) => form[f] !== inherited[f]).map((f) => [f, form[f]]));
  if (!form.channels.length && fields.some((f) => isOn(form[f]))) {
    throw new Error('Pick at least one channel, or untick what you do not want to hear about');
  }
  if (form.channels.length && !same(form.channels, inherited.channels || all)) rule.channels = form.channels;
  for (const [name, off, what] of [['step_channels', form.channels, 'the steps'],
    ['decision_channels', all, 'the questions']]) {
    const own = form[name];
    if (own === undefined) continue;
    if (own && !own.length) throw new Error(`Pick at least one channel for ${what}`);
    if (own ? !same(own, inherited[name] || []) : inherited[name]) {
      const ids = own || off;
      if (ids.length) rule[name] = ids;
    }
  }
  return rule;
}

/** One line: what is told and where. */
export function ruleWords(rule, channels, kind) {
  const short = { start: 'start', end: 'end', step_start: 'start of steps', step_end: 'end of steps', chat_end: 'answers' };
  const parts = TOLD[kind].filter((f) => isOn(rule[f])).map((f) => `${short[f]}${rule[f] === 'failed' ? ' if it fails' : ''}`);
  if (!parts.length) return 'only questions';
  const names = (rule.channels || []).map((id) => channels.find((c) => c.id === id)?.name).filter(Boolean);
  const where = !names.length || names.length === channels.length ? (channels.length === 1 ? channels[0].name : 'all channels')
    : names.length > 2 ? `${names.slice(0, 2).join(', ')} +${names.length - 2}` : names.join(', ');
  return `${parts.join(', ')} → ${where}`;
}

const pick = (name, ids, channels) => `<div class="notify-pick" data-pick="${name}">${channels.map((c) => `
  <label><input type="checkbox" value="${esc(c.id)}" ${ids.includes(c.id) ? 'checked' : ''}>
    <span>${esc(c.name)}${c.enabled ? '' : ' <span class="faint">(off)</span>'}</span></label>`).join('')}</div>`;

const elsewhere = (name, label, hint, rule, channels) => `<label class="settings-feat-row">
    <input type="checkbox" data-else="${name}" ${rule[name] ? 'checked' : ''}><span>${label} <span class="muted tiny">${hint}</span></span></label>
  <div class="notify-sub" data-else-box="${name}" ${rule[name] ? '' : 'hidden'}>${pick(name, rule[name] || [], channels)}</div>`;

/** The fields of a rule. Without a channel there is only the way to add one. */
export function ruleFields(state, kind) {
  const { channels } = state;
  if (!channels.length) {
    return `<div class="notify-rule" data-empty><p class="tiny faint m-0">There is nowhere to send yet.
      <a href="#/settings" data-leave>Add a channel in Settings → Notifications</a>: ntfy on your phone, Slack, Discord or any webhook.</p></div>`;
  }
  const rule = inForce(state);
  const rows = TOLD[kind].map((f) => `<div class="notify-row">
      <label class="settings-feat-row"><input type="checkbox" data-told="${f}" ${isOn(rule[f]) ? 'checked' : ''}>
        <span>${ONE[kind]?.[f] || WORDS[f]}</span></label>
      ${SWITCHES.has(f) ? '' : `<select data-when="${f}" aria-label="${ONE[kind]?.[f] || WORDS[f]}" ${isOn(rule[f]) ? '' : 'hidden'}>
        <option value="always">always</option>
        <option value="failed" ${rule[f] === 'failed' ? 'selected' : ''}>only if it fails</option></select>`}
    </div>`).join('');
  return `<div class="notify-rule">
    ${rows}
    <div class="notify-where"><span class="lbl">Where</span>
      ${pick('channels', rule.channels || channels.map((c) => c.id), channels)}</div>
    ${kind === 'session' ? '' : elsewhere('step_channels', 'Messages about steps go elsewhere', '(they can be many)', rule, channels)}
    ${elsewhere('decision_channels', 'Questions go only to chosen channels', '(otherwise to every channel)', rule, channels)}
    <p class="tiny faint m-0">What waits for your decision is always sent.</p>
  </div>`;
}

/** What the fields say, as `said` wants it. */
function readFields(box) {
  const picked = (name) => [...box.querySelectorAll(`[data-pick="${name}"] input:checked`)].map((el) => el.value);
  const form = { channels: picked('channels') };
  box.querySelectorAll('[data-told]').forEach((el) => {
    const f = el.dataset.told;
    form[f] = SWITCHES.has(f) ? el.checked
      : el.checked ? box.querySelector(`[data-when="${f}"]`).value : 'never';
  });
  box.querySelectorAll('[data-else]').forEach((el) => {
    form[el.dataset.else] = el.checked ? picked(el.dataset.else) : null;
  });
  return form;
}

/** Makes the fields inside `root` work. Gives `{read, tick}`: the rule to save, and a way to
 *  suggest a value the person has not touched. `onChange(words)` after every change. */
export function wireRule(root, state, kind, onChange = () => {}) {
  const box = root.querySelector('.notify-rule');
  box?.querySelectorAll('[data-leave]').forEach((el) => { el.addEventListener('click', () => closeModal()); });
  if (!box || box.hasAttribute('data-empty')) return { read: () => ({}), tick: () => {} };
  const touched = new Set();
  const redraw = () => {
    box.querySelectorAll('[data-when]').forEach((el) => {
      el.hidden = !box.querySelector(`[data-told="${el.dataset.when}"]`).checked;
    });
    box.querySelectorAll('[data-else]').forEach((el) => {
      box.querySelector(`[data-else-box="${el.dataset.else}"]`).hidden = !el.checked;
    });
    onChange(ruleWords(readFields(box), state.channels, kind));
  };
  box.addEventListener('change', (event) => {
    if (event.target.dataset.told) touched.add(event.target.dataset.told);
    redraw();
  });
  return {
    read: (above = state.inherited) => said(readFields(box), above, state.channels),
    tick: (f, on) => {
      if (touched.has(f)) return;
      box.querySelector(`[data-told="${f}"]`).checked = on;
      redraw();
    },
  };
}

const ruleUrl = (kind, id) => `/api/notify-rules/${kind}/${encodeURIComponent(id)}`;

/** A rule as a folded section, what is in force written on the fold. */
const foldedRule = (state, level, id) => `<div id="${id}">${moreOptions('Notifications', ruleFields(state, level),
  [state.channels.length ? ruleWords(inForce(state), state.channels, level) : 'no channel yet'])}</div>`;

const wireFolded = (box, state, level) => wireRule(box, state, level, (words) => {
  box.querySelector(':scope > details > summary > small').textContent = words;
});

/** The section of a Run window: starts from what the flow or the plan says. */
export async function runRule(kind, id) {
  let out;
  try {
    out = await api.get(ruleUrl(kind, id));
  } catch (err) {                       // never a reason not to run
    console.warn('[notify] no rule', err);
    return { html: '', startsTold: false, wire: () => ({ read: () => ({}), tick: () => {} }) };
  }
  const level = kind === 'plan' ? 'plan_run' : 'run';
  const state = { rule: {}, inherited: inForce(out), channels: out.channels };
  return {
    startsTold: isOn(state.inherited.start),
    html: foldedRule(state, level, 'r-notify'),
    wire: (root) => wireFolded(root.querySelector('#r-notify'), state, level),
  };
}

/**
 * The section in the settings of a flow, saved together with it. `now()` is what the form says
 * as text, to tell whether something changed: `save(text)` stores that, `read()` throws when
 * it cannot be stored (nowhere to send).
 */
export async function flowRule(id) {
  let state;
  try {
    state = await api.get(ruleUrl('flow', id));
  } catch (err) {                       // never a reason not to edit
    console.warn('[notify] no rule', err);
    return { html: '', wire: () => {}, now: () => '{}', read: () => '{}',
      save: async () => {}, refresh: async () => {} };
  }
  let fields = null;
  let box = null;
  const read = () => JSON.stringify(fields.read());
  return {
    html: foldedRule(state, 'flow', 'f-notify'),
    wire: (root, onChange) => {
      box = root.querySelector('#f-notify');
      fields = wireFolded(box, state, 'flow');
      box.onchange = onChange;
    },
    /** The flow moved to another project: what holds above it is different now. */
    refresh: async () => {
      state = await api.get(ruleUrl('flow', id));
      if (!box?.isConnected) return;
      const { open } = box.querySelector(':scope > details');
      box.innerHTML = new DOMParser().parseFromString(foldedRule(state, 'flow', 'f-notify'), 'text/html').body.firstChild.innerHTML;
      box.querySelector(':scope > details').open = open;
      fields = wireFolded(box, state, 'flow');
    },
    read,
    now: () => { try { return read(); } catch (err) { return err.message; } },
    save: (text) => api.put(ruleUrl('flow', id), JSON.parse(text)),
  };
}

/** The window of one thing: its own rule. */
export async function openNotifyRule(kind, id, title) {
  const url = ruleUrl(kind, id);
  let state;
  try {
    state = await api.get(url);
  } catch (err) {
    toast(err.message || 'Could not open the notifications', 'err');
    return;
  }
  const save = async (rule) => {
    await api.put(url, rule);
    toast('Notifications saved', 'ok');
  };
  let fields;
  const own = Object.keys(state.rule).length;
  modal({
    title: title ? `Notifications: ${title}` : 'Notifications',
    body: `${state.channels.length ? `<p class="tiny faint mt-0">${own ? 'Set here, different from' : 'Now as in'} ${ABOVE[kind]}.
      ${own ? '' : 'Change anything and it holds only here.'}</p>` : ''}${ruleFields(state, kind)}`,
    actions: [
      own && { label: `As in ${ABOVE[kind]}`, kind: 'ghost', onClick: () => save({}) },
      { label: 'Cancel', kind: 'ghost' },
      state.channels.length && { label: 'Save', kind: 'primary', onClick: () => save(fields.read()) },
    ].filter(Boolean),
    onMount: (overlay) => { fields = wireRule(overlay, state, kind); },
  });
}

// --- one step of a flow (the panel of the editor) ------------------------------------
const STEPS = new Set(['agent', 'script', 'subflow', 'foreach', 'pull_request']);
const ownChannels = (node, channels) => (node.notify?.channels || []).filter((id) => channels.some((c) => c.id === id));

/** The fields of a step: what it tells whatever the run says, and where. */
export function stepNotify(node, channels) {
  const kind = node.kind || 'agent';
  if (!channels.length || !(STEPS.has(kind) || kind === 'approval')) return '';
  const own = node.notify || {};
  const option = (value, label, now) => `<option value="${value}" ${String(now ?? '') === value ? 'selected' : ''}>${label}</option>`;
  const times = kind === 'approval' ? '' : `<div class="two">
      <label class="field"><span class="lbl">Tell me when it starts</span><select id="fc-tell-start">
        ${option('', 'as the run says', own.start)}${option('true', 'yes', own.start)}${option('false', 'no', own.start)}</select></label>
      <label class="field"><span class="lbl">Tell me when it ends</span><select id="fc-tell-end">
        ${option('', 'as the run says', own.end)}${option('always', 'always', own.end)}${option('failed', 'only if it fails', own.end)}${option('never', 'no', own.end)}</select></label>
    </div>`;
  return `${times}<div class="field" id="fc-tell-where"><span class="lbl">${kind === 'approval' ? 'Ask through' : 'Send it to'}</span>
      ${pick('step', ownChannels(node, channels), channels)}
      <span class="hint">Nothing ticked: ${kind === 'approval' ? 'as the run says, otherwise every channel' : 'where the run sends its steps'}.</span></div>`;
}

/** What to write on the fold of the step's options. */
export function stepNotifyNotes(node, channels) {
  return [node.notify?.start != null || node.notify?.end ? 'own notifications' : '',
    ownChannels(node, channels).length ? 'own channel' : ''];
}

export function wireStepNotify(root, node, onChange) {
  const save = () => {
    const start = root.querySelector('#fc-tell-start')?.value;
    const end = root.querySelector('#fc-tell-end')?.value;
    const ids = [...root.querySelectorAll('#fc-tell-where input:checked')].map((el) => el.value);
    const own = { ...(start ? { start: start === 'true' } : {}), ...(end ? { end } : {}), ...(ids.length ? { channels: ids } : {}) };
    if (Object.keys(own).length) node.notify = own;
    else delete node.notify;
    onChange();
  };
  root.querySelectorAll('#fc-tell-start, #fc-tell-end, #fc-tell-where input').forEach((el) => { el.onchange = save; });
}

/** The entry of a "⋯" menu (ui.js `moreMenu`) that opens the window. */
export const notifyItem = (kind, id, title = '') => ({
  label: 'Notifications…', icon: 'bell',
  attrs: `data-notify-rule="${esc(kind)}" data-notify-id="${esc(id)}" data-notify-title="${esc(title)}"`,
});

if (typeof document !== 'undefined') {
  document.addEventListener('click', (event) => {
    const el = event.target.closest?.('[data-notify-rule]');
    if (!el) return;
    event.stopPropagation();
    openNotifyRule(el.dataset.notifyRule, el.dataset.notifyId, el.dataset.notifyTitle);
  });
}
