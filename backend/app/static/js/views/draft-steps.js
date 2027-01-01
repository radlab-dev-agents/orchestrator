// The list of steps on a draft flow card: one line per step, in the order the flow runs them,
// under the same groups as on the diagram. A click opens a step: its prompt and its full
// conditions. What is open is kept by the caller (`folds`), so a redrawn chat stays as it was.
import { esc, icon } from '../ui.js';
import { cycleGroups, draftExecutionOrder } from './draft-validate.js';

/** More steps than this and the card starts with the list folded. */
export const FOLD_ABOVE = 8;

const BOOLEAN = { true: true, True: true, false: false, False: false };

/** A condition in plain words. What is not a simple check of the step's own result stays as typed. */
export function conditionWords(condition, from = '') {
  const text = String(condition || '').trim();
  const fixed = { '': '', always: '', on_success: 'if done', on_failure: 'if failed', default: 'otherwise' }[text];
  if (fixed !== undefined) return fixed;
  const match = /^(not\s+)?nodes\.([\w-]+)\.outputs?\.(?:structured\.)?(\w+)(?:\s*(==|!=|>=|<=|>|<)\s*(\w+|-?\d+(?:\.\d+)?|'[^']*'|"[^"]*"))?$/.exec(text);
  if (!match || match[2] !== String(from)) return text;
  const [, not, , field, sign, raw] = match;
  const name = field.replace(/_/g, ' ');
  if (!sign) return `if ${not ? 'not ' : ''}${name}`;
  if (not) return text;
  if (raw in BOOLEAN) {
    if (sign !== '==' && sign !== '!=') return text;
    return `if ${BOOLEAN[raw] === (sign === '==') ? '' : 'not '}${name}`;
  }
  const value = raw.replace(/^['"]|['"]$/g, '');
  return `if ${name} ${{ '==': 'is', '!=': 'is not' }[sign] || sign} ${value}`;
}

/**
 * Steps in the order they run, notes left out. A way back (a repair that returns to its check)
 * does not count as "before", and a repair comes right after the check that asks for it. A
 * branch is listed to its end before the next one starts.
 */
export function runOrder(draft) {
  const { order: keys, edges } = draftExecutionOrder(draft);
  const declared = (draft?.nodes || []).map((n, i) => String(n?.key || `step${i + 1}`))
    .filter((key, i, all) => keys.includes(key) && all.indexOf(key) === i);
  const out = new Map(declared.map((key) => [key, []]));
  const entered = new Set();
  edges.forEach((e) => { out.get(String(e.from)).push(e); entered.add(String(e.to)); });
  // Where the flow starts; a loop nothing leads to starts at its first declared step.
  const starts = [];

  const back = new Set();
  const state = new Map();                       // 1 = on the way down, 2 = finished
  const findBack = (key) => {
    state.set(key, 1);
    for (const e of out.get(key)) {
      const to = String(e.to);
      if (state.get(to) === 1) back.add(e);
      else if (!state.has(to)) findBack(to);
    }
    state.set(key, 2);
  };
  [...declared.filter((key) => !entered.has(key)), ...declared].forEach((key) => {
    if (!state.has(key)) { starts.push(key); findBack(key); }
  });

  const loop = new Map();
  cycleGroups(draft?.nodes || [], edges).forEach((keysOf, i) => keysOf.forEach((key) => loop.set(key, i)));
  const seen = new Set();
  const order = [];
  // Depth first, each step put in front of what follows it: the last way out visited is listed first.
  const walk = (key) => {
    seen.add(key);
    const ways = out.get(key).filter((e) => !back.has(e)).map((e) => String(e.to)).reverse();
    const inLoop = (to) => loop.has(key) && loop.get(key) === loop.get(to);
    // A repair (it only goes back) is visited last, so it is listed right after its check.
    const rank = (to) => (!inLoop(to) ? 0 : out.get(to).every((e) => back.has(e)) ? 2 : 1);
    ways.sort((a, b) => rank(a) - rank(b)).forEach((to) => { if (!seen.has(to)) walk(to); });
    order.unshift(key);
  };
  starts.reverse().forEach((key) => { if (!seen.has(key)) walk(key); });
  return { order, edges, back };
}

/** [{ name, keys }]: neighbours of one group together; `name` is '' for steps without a group. */
export function stepSections(order, groups) {
  const groupOf = new Map();
  (Array.isArray(groups) ? groups : []).forEach((group, i) => {
    (group?.nodes || []).forEach((key) => { if (!groupOf.has(String(key))) groupOf.set(String(key), i); });
  });
  const sections = [];
  for (const key of order) {
    const id = groupOf.has(key) ? groupOf.get(key) : -1;
    const last = sections.at(-1);
    if (last && last.id === id) last.keys.push(key);
    else sections.push({ id, name: id < 0 ? '' : String(groups[id].name || 'Group'), keys: [key] });
  }
  return sections;
}

/** Problems of the draft check that name one step: key -> messages. */
export function stepProblems(order, messages) {
  const found = new Map();
  for (const key of order) {
    const own = messages.filter((text) => text.includes(`'${key}'`));
    if (own.length) found.set(key, own);
  }
  return found;
}

export const newFolds = (count) => ({ open: count <= FOLD_ABOVE, steps: new Set(), closed: new Set() });

const MANY = 2;

/**
 * `labelOf`, `metaOf` (icon and colour), `refOf` (the agent or command) and `bodyOf` (prompt and
 * the rest, as HTML) come from the card, which knows the catalogue.
 */
export function stepsHtml({ run, groups, folds, problems, labelOf, metaOf, refOf, bodyOf }) {
  const { order, edges, back } = run;
  const arrow = (e) => (back.has(e) ? '↩' : '→');
  const routeHtml = (key) => {
    const outs = edges.filter((e) => String(e.from) === key);
    const words = outs.map((e) => conditionWords(e.condition, key));
    // "if done" is the ordinary way on; it is worth a word only beside another way out.
    const plain = words.every((w) => !w || w === 'if done');
    if (outs.length > MANY && plain) return `→ ${outs.length} steps`;
    return outs.map((e, i) => `${plain || !words[i] ? '' : `<span class="faint">${esc(words[i])}</span> `}${arrow(e)} ${esc(labelOf(String(e.to)))}`).join(', ');
  };
  const waysHtml = (key) => edges.filter((e) => String(e.from) === key).map((e) => {
    const words = conditionWords(e.condition, key);
    const typed = String(e.condition || '');
    return `<div class="draft-way">${arrow(e)} <button type="button" class="linklike" data-step-go="${esc(e.to)}">${esc(labelOf(String(e.to)))}</button>${
      words ? ` <span class="faint">${esc(words)}</span>` : ''}${
      words && words !== typed && typed.startsWith('n') ? ` <code class="tiny">${esc(typed)}</code>` : ''}</div>`;
  }).join('');
  let n = 0;
  const rowHtml = (key) => {
    n += 1;
    const meta = metaOf(key);
    const wrong = problems.get(key);
    const route = routeHtml(key);
    return `<li class="draft-row${wrong ? ' has-issue' : ''}"><details class="draft-step" data-draft-step="${esc(key)}"${folds.steps.has(key) ? ' open' : ''}>
      <summary>
        <span class="draft-step-n">${n}</span>
        <span class="draft-step-kind" style="color:${meta.color}" title="${esc(meta.kind)}">${icon(meta.icon, 13)}</span>
        <b class="draft-step-name" title="${esc(labelOf(key))}">${esc(labelOf(key))}</b>
        ${wrong ? `<span class="draft-step-wrong" title="${esc(wrong.join('\n'))}">⚠</span>` : ''}
        <span class="draft-step-ref">${esc(refOf(key))}</span>
        <span class="draft-step-route">${route}</span>
      </summary>
      <div class="draft-step-body">${waysHtml(key)}${bodyOf(key)}</div>
    </details></li>`;
  };
  const sections = stepSections(order, groups).map(({ id, name, keys }) => {
    const rows = keys.map(rowHtml).join('');
    if (!name) return rows;
    const wrong = keys.some((key) => problems.has(key));
    return `<li class="draft-group${wrong ? ' has-issue' : ''}"><details data-draft-group="${id}"${folds.closed.has(String(id)) ? '' : ' open'}>
      <summary><span class="draft-group-name">${esc(name)}</span> <span class="faint">${keys.length} step${keys.length === 1 ? '' : 's'}</span></summary>
      <ol class="draft-steps">${rows}</ol></details></li>`;
  }).join('');
  return `<div class="draft-list${folds.open ? '' : ' folded'}" data-draft-list>
    <div class="draft-list-head">
      <button type="button" class="draft-list-toggle" data-steps-toggle aria-expanded="${folds.open}">Steps <span class="faint">${order.length}</span></button>
      <button type="button" class="btn tiny ghost right" data-steps-all></button>
    </div>
    <ol class="draft-steps">${sections}</ol>
  </div>`;
}

/** Folding, kept in `folds`. Returns `show(key)`, which opens a step and brings it into sight. */
export function wireSteps(card, folds, { onOpen } = {}) {
  const list = card.querySelector('[data-draft-list]');
  if (!list) return { show() {} };
  const steps = [...list.querySelectorAll('[data-draft-step]')];
  const groups = [...list.querySelectorAll('[data-draft-group]')];
  const toggle = list.querySelector('[data-steps-toggle]');
  const all = list.querySelector('[data-steps-all]');
  const allOpen = () => folds.open && steps.every((el) => el.open) && groups.every((el) => el.open);
  const paint = () => {
    list.classList.toggle('folded', !folds.open);
    toggle.setAttribute('aria-expanded', String(folds.open));
    all.textContent = allOpen() ? 'Collapse all' : 'Expand all';
  };
  const note = (set, key, on) => { if (on) set.add(key); else set.delete(key); };
  // `toggle` comes a moment later and also for a step opened from code, so it only records.
  steps.forEach((el) => {
    el.addEventListener('toggle', () => { note(folds.steps, el.dataset.draftStep, el.open); paint(); });
    el.querySelector('summary').addEventListener('click', () => { if (!el.open) onOpen?.(el.dataset.draftStep); });
  });
  groups.forEach((el) => el.addEventListener('toggle', () => {
    // Two parts of one group share a number and are folded together.
    groups.filter((other) => other.dataset.draftGroup === el.dataset.draftGroup).forEach((other) => { other.open = el.open; });
    note(folds.closed, el.dataset.draftGroup, !el.open);
    paint();
  }));
  toggle.onclick = () => { folds.open = !folds.open; paint(); };
  all.onclick = () => {
    const open = !allOpen();
    if (open) folds.open = true;
    steps.forEach((el) => { el.open = open; note(folds.steps, el.dataset.draftStep, open); });
    groups.forEach((el) => { if (open) el.open = true; });
    if (open) folds.closed.clear();
    paint();
  };
  const show = (key) => {
    const el = steps.find((step) => step.dataset.draftStep === String(key));
    if (!el) return;
    folds.open = true;
    const group = el.closest('[data-draft-group]');
    if (group) group.open = true;
    el.open = true;
    paint();
    el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    steps.forEach((step) => step.classList.toggle('shown', step === el));
  };
  list.addEventListener('click', (event) => {
    const go = event.target.closest('[data-step-go]');
    if (go) { show(go.dataset.stepGo); onOpen?.(go.dataset.stepGo); }
  });
  paint();
  return { show };
}
