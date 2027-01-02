// Small UI helpers: escaping, inline SVG icons, modal dialogs, toasts.
export function esc(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

const ICONS = {
  coin: '<circle cx="12" cy="12" r="9"/><path d="M15 9a3 2.2 0 0 0-3-1.6c-1.7 0-3 .9-3 2.3s1.3 2 3 2.3 3 1 3 2.3-1.3 2.3-3 2.3A3 2.2 0 0 1 9 15M12 5.8v12.4"/>',
  agent: '<rect x="5" y="7" width="14" height="11" rx="3"/><path d="M12 7V4"/><circle cx="12" cy="3" r="1"/><circle cx="9.5" cy="12" r="1" fill="currentColor" stroke="none"/><circle cx="14.5" cy="12" r="1" fill="currentColor" stroke="none"/><path d="M9.5 15h5"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  refresh: '<polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>',
  prompt: '<polyline points="4 6 9 12 4 18"/><line x1="12" y1="18" x2="20" y2="18"/><line x1="12" y1="12" x2="20" y2="12"/><line x1="12" y1="6" x2="20" y2="6"/>',
  flow: '<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="12" cy="18" r="2.5"/><path d="M8.5 6h7M7.2 8.2l3.6 7.6M16.8 8.2l-3.6 7.6"/>',
  runs: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
  machine: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
  bell: '<path d="M6 9a6 6 0 0 1 12 0c0 6 2.5 7.5 2.5 7.5h-17S6 15 6 9z"/><path d="M10 20a2.2 2.2 0 0 0 4 0"/>',
  env: '<rect x="4" y="11" width="16" height="9" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.09a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/>',
  moon: '<path d="M21 12.79A9 9 0 1 1 11.21 3a7 7 0 0 0 9.79 9.79z"/>',
  monitor: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
  approval: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="M9 12l2 2 4-4"/>',
  attach: '<path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
  script: '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
  backup: '<path d="M12 3v10"/><polyline points="8 9 12 13 16 9"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
  note: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/>',
  brain: '<path d="M9.5 2a3.5 3.5 0 0 0-3.3 4.6A3.5 3.5 0 0 0 4 10a3.5 3.5 0 0 0 1.4 2.8A3.5 3.5 0 0 0 8 19a3.5 3.5 0 0 0 4 1.5V2.5A3.5 3.5 0 0 0 9.5 2z"/><path d="M14.5 2a3.5 3.5 0 0 1 3.3 4.6A3.5 3.5 0 0 1 20 10a3.5 3.5 0 0 1-1.4 2.8A3.5 3.5 0 0 1 16 19a3.5 3.5 0 0 1-4 1.5V2.5A3.5 3.5 0 0 1 14.5 2z"/>',
  tool: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  user: '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
  check: '<polyline points="20 6 9 17 4 12"/>',
  x: '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
  clock: '<circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/>',
  // Versions of a definition: a clock turning back.
  history: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><polyline points="3 3 3 8 8 8"/><polyline points="12 7 12 12 15 14"/>',
  play: '<polygon points="6 4 20 12 6 20 6 4"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  skip: '<polygon points="5 4 15 12 5 20 5 4"/><line x1="19" y1="5" x2="19" y2="19"/>',
  rerun: '<polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/>',
  // A flow called from inside another flow: a box handing off to a smaller box.
  subflow: '<rect x="3" y="4" width="12" height="10" rx="2"/><rect x="9" y="10" width="12" height="10" rx="2"/><path d="M7 14v3a2 2 0 0 0 2 2h1"/>',
  // Fan-out: one line splitting into several (the repeat of a list).
  pull: '<circle cx="6" cy="5" r="2.5"/><circle cx="6" cy="19" r="2.5"/><circle cx="18" cy="19" r="2.5"/><path d="M6 7.5v9M18 16.5V9a3 3 0 0 0-3-3h-4M13.5 3.5 11 6l2.5 2.5"/>',
  repeat: '<path d="M4 12h4"/><path d="M8 12c4 0 5-6 8-6M8 12h8M8 12c4 0 5 6 8 6"/><circle cx="18" cy="6" r="1.6"/><circle cx="18" cy="12" r="1.6"/><circle cx="18" cy="18" r="1.6"/>',
  decision: '<path d="M12 3l8 9-8 9-8-9z"/><circle cx="12" cy="12" r="1.5"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
  link: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
  bolt: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
  sparkles: '<path d="M11 3l1.6 4.4L17 9l-4.4 1.6L11 15l-1.6-4.4L5 9l4.4-1.6z"/><path d="M18.5 12.5l.9 2.6 2.6.9-2.6.9-.9 2.6-.9-2.6-2.6-.9 2.6-.9z"/><path d="M5 15l.7 1.8L7.5 17.5l-1.8.7L5 20l-.7-1.8L2.5 17.5l1.8-.7z"/>',
  warning: '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
  eye: '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/>',
  list: '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3.5" y1="6" x2="3.51" y2="6"/><line x1="3.5" y1="12" x2="3.51" y2="12"/><line x1="3.5" y1="18" x2="3.51" y2="18"/>',
  chevronDown: '<polyline points="6 9 12 15 18 9"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  git: '<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><path d="M6 8.5v7M18 8.5c0 4-3 5.5-9.5 7"/>',
  branch: '<line x1="6" y1="3" x2="6" y2="15"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M18 9a9 9 0 0 1-9 9"/>',
  archive: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9M10 13h4"/>',
  lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  pin: '<path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/>',
  pins: '<path d="M16 21l-6-4-6 4V8a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2z"/><path d="M9 2.5h9a2 2 0 0 1 2 2V17"/>',
  search: '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
  chevronUp: '<polyline points="18 15 12 9 6 15"/>',
  // The GitHub mark — a filled glyph, so it opts out of the stroke styling.
  tag: '<path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><circle cx="7" cy="7" r="1.5"/>',
  home: '<path d="M3 11l9-8 9 8"/><path d="M5 9.5V20h14V9.5"/><path d="M10 20v-6h4v6"/>',
  library: '<rect x="4" y="4" width="4" height="16" rx="1"/><rect x="10" y="4" width="4" height="16" rx="1"/><path d="M16.5 5.2l3.8-1 3.7 15" transform="translate(-1.5 .5)"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 2.6-3 4"/><line x1="12" y1="17" x2="12" y2="17.01"/>',
  menu: '<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/>',
  arrowRight: '<path d="M4 12h15"/><polyline points="13 6 19 12 13 18"/>',
  arrowDown: '<path d="M12 4v15"/><polyline points="6 13 12 19 18 13"/>',
  columns: '<rect x="3" y="4" width="5" height="16" rx="1"/><rect x="9.5" y="4" width="5" height="16" rx="1"/><rect x="16" y="4" width="5" height="16" rx="1"/>',
  tidy: '<rect x="3" y="4" width="7" height="5" rx="1"/><rect x="14" y="4" width="7" height="5" rx="1"/><rect x="8.5" y="15" width="7" height="5" rx="1"/><path d="M6.5 9v3h11V9M12 12v3"/>',
  expand: '<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><path d="M21 3l-7 7M3 21l7-7"/>',
  panelClose: '<rect x="3" y="4" width="18" height="16" rx="2"/><line x1="15" y1="4" x2="15" y2="20"/><polyline points="8 9 11 12 8 15"/>',
  panelOpen: '<rect x="3" y="4" width="18" height="16" rx="2"/><line x1="15" y1="4" x2="15" y2="20"/><polyline points="11 9 8 12 11 15"/>',
  upload: '<path d="M12 16V4"/><polyline points="7 9 12 4 17 9"/><path d="M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><polyline points="14 3 14 8 19 8"/>',
  fit: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  arrowLeft: '<path d="M19 12H5"/><polyline points="12 19 5 12 12 5"/>',
  more: '<circle cx="5" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.6" fill="currentColor" stroke="none"/>',
  github: '<path fill="currentColor" stroke="none" d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"/>',
};

export function icon(name, size = 15, cls = '') {
  const body = ICONS[name] || ICONS.agent;
  return `<svg class="svg-ico ${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}

export function h(html) {
  const tpl = document.createElement('template');
  tpl.innerHTML = html.trim();
  return tpl.content.firstElementChild;
}

export function toast(message, kind = '') {
  const root = document.getElementById('toasts');
  const node = h(`<div class="toast ${kind}">${esc(message)}</div>`);
  root.appendChild(node);
  setTimeout(() => {
    node.style.opacity = '0';
    node.style.transition = 'opacity .2s';
    setTimeout(() => node.remove(), 220);
  }, kind === 'err' ? 6500 : 3200);
}

/** One word per state, everywhere: queued · running · needs approval · done · failed · cancelled. */
export function statusBadge(status) {
  const map = {
    queued: ['', 'queued'], pending: ['', 'queued'], running: ['run', 'running'],
    waiting: ['wait', 'needs approval'], waiting_approval: ['wait', 'needs approval'],
    'not-run': ['', 'not run'], 'in-progress': ['wait', 'in progress'],
    succeeded: ['ok', 'done'], done: ['ok', 'done'], failed: ['err', 'failed'],
    cancelled: ['', 'cancelled'], timeout: ['err', 'timed out'], skipped: ['', 'skipped'],
  };
  const [cls, label] = map[status] || ['', status || '—'];
  return `<span class="badge dot ${cls}">${esc(label)}</span>`;
}

/** A trigger's switch — or that it waits, because its plan is switched off (`plan_off`). */
export function triggerChip(trigger) {
  if (!trigger.enabled) return '<span class="chip">off</span>';
  const plans = trigger.plan_off || [];
  if (!plans.length) return '<span class="chip ok">on</span>';
  return `<span class="chip warn" title="Switched off with its plan “${esc(plans.join('”, “'))}” — `
    + 'it starts nothing by itself until the plan is on again">plan off</span>';
}

/**
 * The amber "needs approval" chip. One implementation for every level —
 * a project row, its detail page, a flow card, a run row — so the same
 * situation always reads the same way. Returns '' at zero: call sites drop it
 * in unconditionally.
 */
export function approvalChip(waiting) {
  const n = Number(waiting || 0);
  if (n <= 0) return '';
  const label = n > 1 ? `needs approval (${n})` : 'needs approval';
  return `<span class="chip approval" title="${n} item${n === 1 ? '' : 's'} waiting for approval">${icon('approval', 11)}<span class="chip-lbl">${label}</span></span>`;
}

// --------------------------------------------------------------------------- #
//  Shared markup helpers — the card, the form field and the action row
// --------------------------------------------------------------------------- #
// Views used to spell the same three shapes out over and over, each file with
// its own indentation and its own idea of spacing. These builders are the one
// place that knows what a `.card`, a `.field` and a `.row` of buttons look
// like; a view passes content, not markup. The output matches the markup the
// views used to hand-write, so styling and behaviour stay exactly as they were.

/**
 * The framed box every list and detail view is built from. `title` opens the
 * optional head bar (`headCls`, default `row mb-8`) — an icon, the escaped
 * title and whatever `actions` (raw HTML, e.g. a right-aligned button) sit at
 * its end. `body` is raw HTML. Pass `headCls: null` for a card whose title is
 * a bare `<b>` with no bar around it.
 */
export function card({ cls = '', id, hidden = false, title, icon: iconName,
                      actions = '', headCls = 'row mb-8', body = '' } = {}) {
  const bar = title
    ? `<b>${iconName ? `${icon(iconName, 14)}&nbsp;` : ''}${esc(title)}</b>${actions}`
    : '';
  const head = !title ? '' : headCls == null ? bar : `<div class="${headCls}">${bar}</div>`;
  return `<div class="card${cls ? ` ${cls}` : ''}"${id ? ` id="${id}"` : ''}`
    + `${hidden ? ' hidden' : ''}>${head}${body}</div>`;
}

/**
 * One `.field`: a label, its control (raw HTML) and an optional hint (raw
 * HTML). `label` is escaped text; `labelHtml` is raw markup — for a label with
 * an aside such as "(optional)". With neither, the `.lbl` span is left out
 * (a checkbox row that labels itself). `as: 'div'` closes a `div` instead of
 * a `label`, for content that is not a form control.
 */
export function formRow({ label = '', labelHtml, hint = '', control = '',
                         cls = '', id, as = 'label' } = {}) {
  const tag = as === 'div' ? 'div' : 'label';
  const lbl = labelHtml != null ? labelHtml : (label ? esc(label) : '');
  const lblHtml = lbl ? `<span class="lbl">${lbl}</span>` : '';
  const clsAttr = cls ? ` ${cls}` : '';
  const idAttr = id ? ` id="${id}"` : '';
  return `<${tag} class="field${clsAttr}"${idAttr}>${lblHtml}${control}`
    + `${hint ? `<span class="hint">${hint}</span>` : ''}</${tag}>`;
}

/**
 * Options most people never touch: folded, with what already differs from the default
 * written on the fold — so a hidden setting is never a surprise. `changed` is a list of
 * short texts (falsy ones are skipped).
 */
export function moreOptions(title, body, changed = []) {
  const notes = changed.filter(Boolean);
  return `<details class="options"><summary><span>${esc(title)}</span>${
    notes.length ? `<small>${notes.map(esc).join(' · ')}</small>` : ''}</summary><div class="options-body">${body}</div></details>`;
}

// The Clipboard API needs a secure context (https / localhost): over plain
// http on a LAN address navigator.clipboard is undefined, so a bare
// `if (navigator.clipboard)` silently copies nothing. Fall back to a
// temporary textarea + execCommand, and report whether anything landed.
export async function copyText(text) {
  if (navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(text); return true; }
    catch { /* permission denied or not focused — try the fallback */ }
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { /* unsupported */ }
  ta.remove();
  return ok;
}

/** A `.row` of buttons / actions — the same shape in every view. */
export function toolbar(children, cls = 'row') {
  return `<div class="${cls}">${children}</div>`;
}

/**
 * The "⋯" of a card, a row or a toolbar. One main action stays in sight, everything else
 * lives here. `items` are real buttons kept in the DOM, hidden: a view binds them by their
 * attribute (`attrs`) as if they were on the page, and the menu presses them. So a label,
 * a `disabled` or a `hidden` set later by the view shows up the next time the menu opens.
 * An item is `{label, attrs | href, icon, danger, title}`; `'-'` draws a line.
 * Neighbours with the same `sub` share one entry of that name and open next to it.
 */
export function moreMenu(items, { label = 'More actions', cls = 'small', ico = 'more', text = '' } = {}) {
  const buttons = items.filter(Boolean).map((item) => (item === '-' ? '<hr>'
    : `<button type="button" tabindex="-1" ${item.attrs || ''} ${item.href ? `data-href="${esc(item.href)}"` : ''} data-ico="${esc(item.icon || '')}"${
      item.danger ? ' data-danger' : ''}${item.title ? ` title="${esc(item.title)}"` : ''}${item.sub ? ` data-sub="${esc(item.sub)}"` : ''}>${esc(item.label)}</button>`)).join('');
  return `<span class="more"><button type="button" class="btn ${cls} ghost${text ? '' : ' ico-only'}" data-more-btn
    aria-haspopup="menu" title="${esc(label)}" aria-label="${esc(label)}">${icon(ico, text ? 13 : 15)}${text ? ` ${esc(text)}` : ''}</button><span
    class="more-items" hidden>${buttons}</span></span>`;
}

function openMoreMenu(btn) {
  const items = [...btn.parentElement.querySelector('.more-items').children]
    .filter((el) => !el.hidden && el.style.display !== 'none')
    .map((el) => (el.tagName === 'HR' ? '-' : {
      label: el.textContent.trim(), danger: el.hasAttribute('data-danger'), disabled: el.disabled,
      icon: el.dataset.ico ? icon(el.dataset.ico, 13) : '', onClick: () => el.click(), sub: el.dataset.sub,
    }))
    .reduce((all, item) => {
      const last = all.at(-1);
      if (item === '-' || !item.sub) all.push(item);
      else if (last?.submenu && last.label === item.sub) last.submenu.push(item);
      else all.push({ label: item.sub, icon: item.icon, submenu: [item] });
      return all;
    }, [])
    // Hidden entries may leave a line at an edge, or two in a row.
    .filter((item, i, all) => item !== '-' || (i > 0 && i < all.length - 1 && all[i - 1] !== '-'));
  const box = btn.getBoundingClientRect();
  openMenu(box.right, box.bottom + 4, items, { flip: true });
}

/**
 * The one bar on top of every list: search on the left, then the filters, and on the
 * right "Select" (for bulk actions), the tiles/list switch and the way to what is archived
 * (`archives` is the kind on the Archive page, `archive` the type "Select" can archive).
 */
export function listBar({ key, placeholder = 'Search by name…', mode = null, tags = '', filters = '',
                          select = false, movable = true, archive = '', archives = '' } = {}) {
  return `<div class="list-bar">
    ${filterBox(key, placeholder)}
    ${filters}
    ${tags ? `<div class="tag-filter-bar" id="${esc(tags)}" hidden></div>` : ''}
    <span class="right row gap-8">
      ${select ? '<button type="button" class="btn small ghost" data-select-toggle title="Pick several to archive, delete or move">Select</button>' : ''}
      ${mode ? viewToggle(key, mode) : ''}
      ${archives ? `<a class="btn small ghost ico-only" href="#/archive/${esc(archives)}" title="What is archived here" aria-label="Archived">${icon('archive', 14)}</a>` : ''}
    </span>
  </div>${select ? bulkBarHtml({ movable, archive }) : ''}`;
}

// --------------------------------------------------------------------------- #
//  Tiles ↔ list — one remembered layout per view
// --------------------------------------------------------------------------- #
const viewStorageKey = (key) => `orch_view_${key}`;

/** The layout a view last showed ('grid' | 'list'); `fallback` until first switch. */
export function viewMode(key, fallback = 'grid') {
  try {
    const stored = localStorage.getItem(viewStorageKey(key));
    return stored === 'grid' || stored === 'list' ? stored : fallback;
  } catch {
    return fallback;              // storage unavailable: behave like fresh
  }
}

export function setViewMode(key, mode) {
  try {
    localStorage.setItem(viewStorageKey(key), mode === 'list' ? 'list' : 'grid');
  } catch {
    // nothing to remember without storage — the switch still works for now
  }
}

/** The tiles/list control of a list bar; pair with wireViewToggle(). */
export function viewToggle(key, mode) {
  return `<span class="seg" role="group" aria-label="Layout">
    <button class="seg-btn${mode === 'grid' ? ' on' : ''}" data-view-key="${esc(key)}"
      data-view-mode="grid" title="Tiles" aria-label="Tiles">${icon('grid', 13)}</button>
    <button class="seg-btn${mode === 'list' ? ' on' : ''}" data-view-key="${esc(key)}"
      data-view-mode="list" title="List" aria-label="List">${icon('list', 13)}</button>
  </span>`;
}

let viewRerun = null;

/** Name the function that redraws the current view; the click itself is delegated below. */
export function wireViewToggle(reRender) { viewRerun = reRender; }

export function fmtTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay
    ? d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
    : d.toLocaleString('en-US', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

export function fmtDuration(fromIso, toIso) {
  if (!fromIso) return '—';
  const start = new Date(fromIso).getTime();
  const end = toIso ? new Date(toIso).getTime() : Date.now();
  const s = Math.max(0, Math.round((end - start) / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${s % 60} s`;
}

export function money(value) {
  const n = Number(value || 0);
  return n === 0 ? '$0' : `$${n.toFixed(n < 0.01 ? 4 : 2)}`;
}

let modalEsc = null;
let modalOnClose = null;

export function modal({ title, body, actions = [], onMount, onClose, wide = false,
                        size = '', confirmClose = null }) {
  closeModal();
  const root = document.getElementById('modal-root');
  const actionHtml = actions.map((a, i) =>
    `<button class="btn ${a.kind || ''}" data-action="${i}">${esc(a.label)}</button>`).join('');
  const overlay = h(`<div class="overlay">
    <div class="modal${size === 'xl' ? ' modal-xl' : ''}${wide ? ' maxw-960' : ''}" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <header><h2>${esc(title)}</h2><div class="right"></div>
        <button type="button" class="btn small ghost ico-only" data-modal-close title="Close (Esc)" aria-label="Close">${icon('x', 14)}</button></header>
      <div class="body"></div>
      <footer>${actionHtml}</footer>
    </div>
  </div>`);
  const bodyEl = overlay.querySelector('.body');
  if (typeof body === 'string') bodyEl.innerHTML = body;
  else bodyEl.appendChild(body);
  overlay.querySelectorAll('[data-action]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const action = actions[Number(btn.dataset.action)];
      if (!action) return;
      btn.disabled = true;
      try {
        const keep = await action.onClick?.(overlay);
        if (keep !== false) closeModal();
        else btn.disabled = false;              // the window stays: so does the button
      } catch (err) {
        toast(err.message || 'Error', 'err');
        btn.disabled = false;
      }
    });
  });
  // Only close when mousedown, mouseup and click all land on the backdrop —
  // dragging a selection between the modal and the backdrop synthesizes a
  // `click` event whose target is their common ancestor (`.overlay`).
  let pressedOnBackdrop = false;
  let releasedOnBackdrop = false;
  overlay.addEventListener('mousedown', (event) => {
    pressedOnBackdrop = event.target === overlay;
    releasedOnBackdrop = false;
  });
  overlay.addEventListener('mouseup', (event) => {
    releasedOnBackdrop = event.target === overlay;
  });
  overlay.addEventListener('click', async (event) => {
    if (pressedOnBackdrop && releasedOnBackdrop && event.target === overlay) {
      if (confirmClose && !(await confirmClose())) return;
      closeModal();
    }
    pressedOnBackdrop = false;
    releasedOnBackdrop = false;
  });
  overlay.querySelector('[data-modal-close]').addEventListener('click', async () => {
    if (confirmClose && !(await confirmClose())) return;
    closeModal();
  });
  modalOnClose = onClose || null;
  modalEsc = async (event) => {
    if (event.key !== 'Escape') return;
    if (confirmClose && !(await confirmClose())) return;
    closeModal();
  };
  document.addEventListener('keydown', modalEsc);
  root.appendChild(overlay);
  onMount?.(overlay);
  return overlay;
}

export function closeModal() {
  const onClose = modalOnClose;
  modalOnClose = null;
  document.getElementById('modal-root').innerHTML = '';
  if (modalEsc) document.removeEventListener('keydown', modalEsc);
  modalEsc = null;
  onClose?.();
}

export function confirmAction(message, okLabel = 'Delete', kind = 'danger') {
  return new Promise((resolve) => {
    let decided = false;
    const settle = (value) => {
      if (decided) return;
      decided = true;
      resolve(value);
    };
    modal({
      title: `${okLabel}?`,
      body: `<p class="m-0">${esc(message)}</p>`,
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => settle(false) },
        { label: okLabel, kind, onClick: () => settle(true) },
      ],
      onClose: () => settle(false),
    });
  });
}

// --- context menu ------------------------------------------------------------
// A right-click menu anywhere in the app. `items` is a list of
//   {label, icon, hint, danger, disabled, onClick}  a clickable entry
//   {label, submenu: [...items]}                    a flyout — the same shape, one level deeper
//   {header: 'text'}                               a caption, not clickable
//   '-'                                            a separator
// A submenu opens on hover (and on click, for touch), so a long list — every agent,
// every command, every group — fits behind one entry instead of flooding the menu.
let menuEls = [];                 // [root, submenu, sub-submenu…]
let menuCleanup = null;

function placeMenu(el, x, y, flip = false) {
  const rect = el.getBoundingClientRect();
  let left = flip ? x - rect.width : x;
  if (left + rect.width > window.innerWidth - 8) left = window.innerWidth - rect.width - 8;
  el.style.left = `${Math.max(6, left)}px`;
  el.style.top = `${Math.max(6, Math.min(y, window.innerHeight - rect.height - 8))}px`;
}

/** Closes every menu deeper than `depth` (depth 0 = the root menu stays). */
function closeDeeperThan(depth) {
  while (menuEls.length > depth) menuEls.pop()?.remove();
}

function buildMenu(items, depth) {
  const el = h('<div class="ctx-menu" role="menu"></div>');
  items.filter(Boolean).forEach((item) => {
    if (item === '-') {
      el.insertAdjacentHTML('beforeend', '<div class="ctx-sep"></div>');
      return;
    }
    if (item.header) {
      el.insertAdjacentHTML('beforeend', `<div class="ctx-head">${esc(item.header)}</div>`);
      return;
    }
    const arrow = item.submenu ? '<span class="ctx-arrow">›</span>' : '';
    const btn = h(`<button type="button" class="ctx-item${item.danger ? ' danger' : ''}${
      item.submenu ? ' has-submenu' : ''}" role="menuitem" aria-haspopup="${
      item.submenu ? 'true' : 'false'}">
      <span class="ctx-ico">${item.icon || ''}</span>
      <span class="ctx-label">${esc(item.label)}</span>
      ${item.hint ? `<span class="ctx-hint">${esc(item.hint)}</span>` : ''}
      ${arrow}
    </button>`);
    if (item.disabled) {
      btn.disabled = true;
    } else if (item.submenu) {
      const open = () => {
        const showing = menuEls[depth + 1];
        if (showing && showing.dataset.from === item.label) {
          closeDeeperThan(depth + 2);           // keep it, drop anything deeper
          return;
        }
        closeDeeperThan(depth + 1);
        const sub = buildMenu(item.submenu, depth + 1);
        sub.dataset.from = item.label;
        document.body.appendChild(sub);
        const box = btn.getBoundingClientRect();
        // No room on the right: open to the left, never over the menu it belongs to.
        const left = box.right - 4 + sub.offsetWidth > window.innerWidth - 8;
        placeMenu(sub, left ? box.left + 4 : box.right - 4, box.top - 6, left);
        menuEls.push(sub);
      };
      btn.onmouseenter = open;
      btn.onclick = (event) => { event.preventDefault(); open(); };
    } else {
      btn.onclick = (event) => { event.preventDefault(); closeMenu(); item.onClick?.(); };
      btn.onmouseenter = () => closeDeeperThan(depth + 1);
    }
    el.appendChild(btn);
  });
  return el;
}

export function openMenu(x, y, items, { flip = false } = {}) {
  closeMenu();
  const el = buildMenu(items, 0);
  document.body.appendChild(el);
  placeMenu(el, x, y, flip);
  menuEls = [el];

  const onDown = (event) => {
    if (!menuEls.some((menu) => menu.contains(event.target))) closeMenu();
  };
  const onKey = (event) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const entries = [...menuEls.at(-1).querySelectorAll('.ctx-item:not(:disabled)')];
      const at = entries.indexOf(document.activeElement);
      const step = event.key === 'ArrowDown' ? 1 : -1;
      entries[at < 0 ? (step > 0 ? 0 : entries.length - 1) : (at + step + entries.length) % entries.length]?.focus();
      return;
    }
    if (event.key === 'Escape') {
      event.stopPropagation();
      if (menuEls.length > 1) closeDeeperThan(1);       // Esc first closes the flyout
      else closeMenu();
    }
  };
  const onLeave = () => closeMenu();
  // the listener lands after this very pointerdown, so opening the menu with a right
  // click does not immediately close it again
  setTimeout(() => document.addEventListener('pointerdown', onDown), 0);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', onLeave);
  window.addEventListener('blur', onLeave);
  menuCleanup = () => {
    document.removeEventListener('pointerdown', onDown);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onLeave);
    window.removeEventListener('blur', onLeave);
  };
  return el;
}

export function closeMenu() {
  menuCleanup?.();
  menuCleanup = null;
  menuEls.forEach((menu) => menu.remove());
  menuEls = [];
}

/** A one-field modal — a group name, an expression, a title. Resolves to the text or null. */
export function promptText({ title, label = '', value = '', placeholder = '', hint = '',
                             okLabel = 'Save', mono = false }) {
  return new Promise((resolve) => {
    let decided = false;
    const settle = (result) => {
      if (decided) return;
      decided = true;
      resolve(result);
    };
    modal({
      title,
      body: `<label class="field"><span class="lbl">${esc(label)}</span>
        <input type="text" id="prompt-input" class="${mono ? 'mono' : ''}"
               value="${esc(value)}" placeholder="${esc(placeholder)}">
        ${hint ? `<span class="hint">${hint}</span>` : ''}</label>`,
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => settle(null) },
        {
          label: okLabel,
          kind: 'primary',
          onClick: (root) => {
            const input = root.querySelector('#prompt-input');
            const text = input.value.trim();
            if (!text) {
              toast('This field cannot be empty', 'err');
              return false;                       // keep the modal open
            }
            settle(text);
          },
        },
      ],
      onClose: () => settle(null),
      onMount: (root) => {
        const input = root.querySelector('#prompt-input');
        if (input) {
          input.focus();
          input.select();
          input.onkeydown = (event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              root.querySelector('[data-action="1"]')?.click();
            }
          };
        }
      },
    });
  });
}

export function jsonBlock(value) {
  if (value === null || value === undefined) return '';
  const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  return `<pre>${esc(text.length > 8000 ? `${text.slice(0, 8000)}\n…` : text)}</pre>`;
}

/**
 * What an empty list says: what belongs here and the one thing to do next. `action` is
 * `{label, click}` (the selector of a button on the page it presses) or `{label, href}`.
 */
export function emptyState(title, hint, action = null) {
  const button = !action ? '' : action.href
    ? `<a class="btn primary" href="${esc(action.href)}">${esc(action.label)}</a>`
    : `<button type="button" class="btn primary" data-press="${esc(action.click)}">${esc(action.label)}</button>`;
  return `<div class="empty"><b>${esc(title)}</b><span>${esc(hint || '')}</span>${button}</div>`;
}

// --- filter a list by name -----------------------------------------------------
// The text outlives re-renders (a delete or a live refresh redraws the view), and so
// does the focus of the box while you are typing in it.
const filterText = new Map();
let filterFocus = null;                 // {key, start, end}
globalThis.addEventListener?.('hashchange', () => { filterFocus = null; });

/** A name as it is compared: case, accents and the Polish "ł" make no difference. */
export function foldName(value) {
  return String(value ?? '').toLowerCase().normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '').replace(/ł/g, 'l');
}

export function filterBox(key, placeholder = 'Search by name…') {
  return `<div class="list-filter">
    <input type="search" data-list-filter="${esc(key)}" value="${esc(filterText.get(key) || '')}"
      placeholder="${esc(placeholder)}" aria-label="${esc(placeholder)}" autocomplete="off">
    <span class="tiny faint" data-filter-count></span></div>`;
}

/**
 * Wire the box of `filterBox(key)`: every `[data-filter-name]` element under `root`
 * whose name does not contain the typed text is hidden. A second row of the same
 * item carries `data-filter-extra` so it is not counted twice. Returns a function
 * that applies the filter again (after rows were removed).
 */
// --- bulk selection --------------------------------------------------------//
// List views (Agents / Flows / Runs / Projects) share one selection ritual: a
// checkbox per item (`data-bulk-id`), a select-all checkbox in the table head
// (`.bulk-check-all`), and a bar that appears while anything is selected —
// count, an optional move-to-project select, Delete and Cancel. The checkboxes only
// exist while "Select" is on (`.selecting` on the root), so a list you merely read
// carries none. The view owns
// the `selected` set and the callbacks; this wires the bar plus the checkbox
// delegation exactly once per root, so full re-renders keep working with
// fresh state. A checkbox click never opens the card/row it sits on.
const bulkRoots = new WeakMap();   // root element -> { current: {selected, sync} }

export function bulkBarHtml({ movable = true, archive = '' } = {}) {
  return `<div class="bulk-bar" hidden>
    <b class="bulk-count"></b>
    ${movable ? `<span class="tiny faint">Move to:</span>
    <select class="bulk-project"></select>
    <button type="button" class="btn small" data-bulk-move>Move</button>` : ''}
    ${archive ? `<button type="button" class="btn small" data-bulk-archive="${esc(archive)}">Archive</button>` : ''}
    <button type="button" class="btn small danger" data-bulk-delete>Delete</button>
    <button type="button" class="btn small ghost" data-bulk-clear>Cancel</button>
  </div>`;
}

export function wireBulkBar(root, { selected, projects = [], onDelete, onMove } = {}) {
  const visibleBoxes = () => [...root.querySelectorAll('.bulk-check')]
    .filter((c) => c.offsetParent !== null);
  const sync = () => {
    const bar = root.querySelector('.bulk-bar');
    if (!bar) return;
    bar.hidden = !root.classList.contains('selecting');
    bar.querySelectorAll('[data-bulk-archive]').forEach((b) => { b.dataset.ids = JSON.stringify([...selected]); });
    bar.querySelectorAll('[data-bulk-delete], [data-bulk-move], [data-bulk-archive]').forEach((b) => { b.disabled = !selected.size; });
    const toggle = root.querySelector('[data-select-toggle]');
    if (toggle) toggle.classList.toggle('on', root.classList.contains('selecting'));
    bar.querySelector('.bulk-count').textContent = `${selected.size} selected`;
    const all = root.querySelector('.bulk-check-all');
    if (all) {
      const boxes = visibleBoxes();
      all.checked = boxes.length > 0 && boxes.every((c) => c.checked);
      all.indeterminate = !all.checked && boxes.some((c) => c.checked);
    }
  };
  let entry = bulkRoots.get(root);
  if (!entry) {
    entry = { current: null };
    bulkRoots.set(root, entry);
    // Capture phase: toggling a checkbox must not also trigger the whole-card
    // click (runs/projects open on card click) — stop it before it reaches
    // the card, without preventing the checkbox's own toggle.
    root.addEventListener('click', (event) => {
      if (event.target.closest('.bulk-check, .bulk-check-all')) event.stopPropagation();
    }, true);
    root.addEventListener('change', (event) => {
      const cur = entry.current;
      const all = event.target.closest('.bulk-check-all');
      const cb = event.target.closest('.bulk-check');
      if (!cur || (!all && !cb)) return;
      const mark = (box, on) => {
        box.checked = on;
        box.closest('.card, tr, [data-bulk-row]')?.classList.toggle('bulk-on', on);
      };
      if (all) {
        visibleBoxes().forEach((box) => {
          mark(box, all.checked);
          if (all.checked) cur.selected.add(box.dataset.bulkId);
          else cur.selected.delete(box.dataset.bulkId);
        });
      } else {
        if (cb.checked) cur.selected.add(cb.dataset.bulkId);
        else cur.selected.delete(cb.dataset.bulkId);
        cb.closest('.card, tr, [data-bulk-row]')?.classList.toggle('bulk-on', cb.checked);
      }
      cur.sync();
    });
  }
  entry.current = { selected, sync };
  const bar = root.querySelector('.bulk-bar');
  if (bar) {
    const projSel = bar.querySelector('.bulk-project');
    if (projSel) {
      projSel.innerHTML = `<option value="">Global</option>`
        + projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
    }
    bar.querySelector('[data-bulk-clear]').onclick = () => {
      selected.clear();
      root.querySelectorAll('.bulk-check, .bulk-check-all').forEach((c) => { c.checked = false; });
      root.querySelectorAll('.bulk-on').forEach((el) => el.classList.remove('bulk-on'));
      root.classList.remove('selecting');
      sync();
    };
    bar.querySelector('[data-bulk-delete]').onclick = () => { if (onDelete) onDelete([...selected]); };
    const moveBtn = bar.querySelector('[data-bulk-move]');
    if (moveBtn) moveBtn.onclick = () => { if (onMove) onMove([...selected], projSel.value || null); };
  }
  const toggle = root.querySelector('[data-select-toggle]');
  if (toggle) toggle.onclick = () => {
    if (root.classList.contains('selecting')) bar?.querySelector('[data-bulk-clear]').click();
    else { root.classList.add('selecting'); sync(); }
  };
  sync();
  return { sync };
}

// The toast + reload after a bulk action settled with Promise.allSettled:
// "3 agents done" or "2 agents done · 1 failed: <first error>".
export function bulkReport(results, noun, reload) {
  const failed = results.filter((r) => r.status === 'rejected');
  const ok = results.length - failed.length;
  const label = `${ok} ${noun}${ok === 1 ? '' : 's'}`;
  if (!failed.length) toast(`${label} done`, 'ok');
  else toast(`${label} done · ${failed.length} failed: ${failed[0].reason?.message || 'error'}`, 'err');
  reload?.();
}

export function wireFilter(root, key, onChange) {
  const input = root.querySelector(`[data-list-filter="${key}"]`);
  if (!input) return;
  const counter = input.parentElement.querySelector('[data-filter-count]');
  const apply = () => {
    const wanted = foldName(input.value.trim());
    let shown = 0;
    let total = 0;
    root.querySelectorAll('[data-filter-name]').forEach((item) => {
      item.hidden = Boolean(wanted) && !foldName(item.dataset.filterName).includes(wanted);
      if (item.hasAttribute('data-filter-extra')) return;
      total += 1;
      if (!item.hidden) shown += 1;
    });
    if (counter) counter.textContent = wanted ? `${shown} of ${total}` : '';
    onChange?.();
  };
  const remember = () => {
    filterFocus = { key, start: input.selectionStart, end: input.selectionEnd };
  };
  input.addEventListener('input', () => {
    filterText.set(key, input.value);
    remember();
    apply();
  });
  input.addEventListener('focus', remember);
  // Left on purpose? A box that was removed by a re-render does not count.
  input.addEventListener('blur', () => queueMicrotask(() => {
    if (input.isConnected) filterFocus = null;
  }));
  if (filterFocus?.key === key) {
    input.focus();
    input.setSelectionRange(filterFocus.start, filterFocus.end);
  }
  apply();
  return apply;
}

/**
 * Grab-and-drag resizing for a side panel.
 *
 * Appends a thin drag handle to `panel` and lets the user drag it left/right
 * to set the panel's width to whatever they need (no fixed presets). The width
 * is remembered per `storageKey` in localStorage, so it survives reloads, and
 * is clamped to `[min, max]`.
 *
 * By default the handle sets `panel.style.width` in pixels — right for a flex
 * child like the chat list. For a grid item (the flow palette) pass `apply`
 * and it will be called with each new width instead; the handle still lives
 * on the panel and drags over its right edge.
 *
 * `edge: 'left'` puts the handle on the left side — for a panel docked on the right.
 *
 * The handle is inserted as the panel's last child and is absolutely
 * positioned over the panel's right edge, so it never shifts the layout.
 */
export function makeResizable(panel, { storageKey, min = 160, max = 720, apply, edge = 'right' }) {
  if (!panel) return;
  const handle = document.createElement('div');
  handle.className = `panel-resize-handle${edge === 'left' ? ' on-left' : ''}`;
  panel.appendChild(handle);

  const set = (w) => {
    const clamped = Math.max(min, Math.min(max, w));
    lastW = clamped;
    if (apply) apply(clamped);
    else panel.style.width = clamped + 'px';
    return clamped;
  };
  const persist = (w) => {
    try { localStorage.setItem(storageKey, String(Math.round(w))); } catch { /* private mode */ }
  };

  let dragging = false;
  let startX = 0;
  let startW = 0;
  let lastW = 0;

  const onMove = (e) => {
    if (!dragging) return;
    set(startW + (e.clientX - startX) * (edge === 'left' ? -1 : 1));
  };
  const onUp = () => {
    if (!dragging) return;
    dragging = false;
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
    handle.classList.remove('active');
    persist(lastW || startW);
  };
  handle.addEventListener('mousedown', (e) => {
    e.preventDefault();
    e.stopPropagation();
    dragging = true;
    startX = e.clientX;
    startW = panel.getBoundingClientRect().width;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    handle.classList.add('active');
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
  });

  // Restore the remembered width so a re-render that resets the DOM still
  // picks up the stored width.
  try {
    const saved = parseFloat(localStorage.getItem(storageKey));
    if (saved >= min && saved <= max) set(saved);
  } catch { /* ignore */ }
}

/**
 * The "about this view" tooltip: an info button for the top bar (passed to
 * `setChrome` as its third argument, rendered right after the title). The
 * text used to sit on top of every list view whether it was read or not; now
 * it opens as a tooltip under the header on click. One delegated listener
 * drives every copy — the top bar is re-rendered on each navigation, and
 * delegation survives that. Clicking the button again, clicking elsewhere,
 * or Escape closes the tip; clicking inside it (e.g. to select text) doesn't.
 */
/** A word that opens a help topic (`docs/howto/<slug>.md`), in a new tab: what is typed
 *  or decided in the window it stands in must not be lost. */
export const helpLink = (slug, label) => `<a class="tiny nowrap" href="#/howto/${slug}" target="_blank" rel="noopener">${esc(label)}</a>`;

export function infoButton(html) {
  return `<span class="info-wrap"><button type="button" class="btn small ghost info-btn" data-info-btn aria-expanded="false" aria-label="About this view" title="About this view">${icon('info', 14)}</button><span class="info-tip notice" hidden>${html}</span></span>`;
}

/**
 * `data-card="<selector>"` makes a whole card or row clickable: it presses the button the
 * selector finds inside. Controls in the card keep their own click; while "Select" is on
 * the card ticks its checkbox instead.
 */
function openCard(event) {
  const card = event.target.closest('[data-card]');
  if (!card) return;
  const control = event.target.closest('button, a, input, select, textarea, label, summary, .more');
  if (control && card.contains(control)) return;
  if (card.closest('.selecting')) { card.querySelector('.bulk-check')?.click(); return; }
  if (String(globalThis.getSelection?.() || '')) return;      // the user is copying text
  card.querySelector(card.dataset.card)?.click();
}

function closeInfoTips(except = null) {
  document.querySelectorAll('.info-tip').forEach((tip) => { if (tip !== except) tip.hidden = true; });
  document.querySelectorAll('[data-info-btn]').forEach((btn) => {
    if (btn.parentElement.querySelector('.info-tip') !== except) btn.setAttribute('aria-expanded', 'false');
  });
}

if (typeof document !== 'undefined') {
  // The shared behaviour of cards, "⋯" menus, the layout switch and empty states: one
  // listener for the whole app, so a view only writes markup.
  document.addEventListener('click', (event) => {
    const more = event.target.closest('[data-more-btn]');
    if (more) { event.preventDefault(); openMoreMenu(more); return; }
    const layout = event.target.closest('[data-view-mode]');
    if (layout) { setViewMode(layout.dataset.viewKey, layout.dataset.viewMode); viewRerun?.(); return; }
    const link = event.target.closest('[data-href]');
    if (link) { location.hash = link.dataset.href; return; }
    const press = event.target.closest('[data-press]');
    if (press) { document.querySelector(press.dataset.press)?.click(); return; }
    openCard(event);
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && event.target.matches?.('[data-card]')) openCard(event);
  });
  document.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-info-btn]');
    if (!btn) {
      if (!event.target.closest('.info-tip')) closeInfoTips();
      return;
    }
    const tip = btn.parentElement.querySelector('.info-tip');
    const open = tip.hidden;
    closeInfoTips(tip);
    tip.hidden = !open;
    btn.setAttribute('aria-expanded', String(open));
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeInfoTips();
  });
}
