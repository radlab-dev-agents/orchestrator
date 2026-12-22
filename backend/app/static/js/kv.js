// Variables as one field per name, instead of a JSON object typed by hand.
//
// `kvEditor()` renders the fields, `wireKv()` makes "add" / "remove" work and
// `readKv()` turns them back into the object the API takes.
import { esc, icon } from './ui.js';

// A [[KEY]] the server can bind: letters of any alphabet, digits, underscores.
const VAR_NAME = /^[\p{L}\p{N}_]+$/u;
const VAR_TOKEN = /\[\[([\p{L}\p{N}_]+)\]\]/gu;

/** Every [[KEY]] of a text, once each, in order of appearance. */
export const promptKeys = (text) => [...new Set(
  Array.from(String(text || '').matchAll(VAR_TOKEN), (match) => match[1]))];

/**
 * The names of `inputs.<name>` that a flow's templates read — the fields a run
 * dialog offers. `commands` are the predefined commands script nodes point at.
 */
export function inputKeys(graph, commands = []) {
  const found = new Set();
  const byId = Object.fromEntries((commands || []).map((c) => [c.id, c]));
  const expression = (text) => {
    for (const match of text.matchAll(
      /(?<![\p{L}\p{N}_.])inputs\s*\.\s*([\p{L}_][\p{L}\p{N}_]*)(\s*\()?/gu)) {
      if (!match[2]) found.add(match[1]);          // `inputs.items()` is a method call
    }
    for (const match of text.matchAll(
      /(?<![\p{L}\p{N}_.])inputs\s*(?:\[|\.get\()\s*(['"])(.+?)\1/gu)) {
      found.add(match[2]);
    }
  };
  // prose may mention "inputs.json": outside conditions only {{ }} / {% %} count
  const template = (value) => {
    if (typeof value === 'string') {
      (value.match(/\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\}/g) || []).forEach(expression);
    } else if (value && typeof value === 'object') {
      Object.values(value).forEach(template);
    }
  };
  // Only what the engine renders: a script written inline and a gate's message
  // are used as typed, so names in them would be fields that do nothing.
  for (const node of graph?.nodes || []) {
    // `node.command` = the copy of the definition kept on the node, for a command
    // the caller's list does not hold
    const script = node.command_id ? byId[node.command_id]?.command ?? node.command : null;
    [node.prompt, script, node.inputs, node.capabilities].forEach(template);
    if (typeof node.items === 'string') expression(node.items);
  }
  for (const edge of graph?.edges || []) {
    if (typeof edge.condition === 'string') expression(edge.condition);
  }
  found.delete('upstream');                 // a plan fills this one in itself
  return [...found];
}

const show = (value) => (typeof value === 'string' ? value : JSON.stringify(value));

/**
 * The value of one field. An untouched one keeps its stored type. With `typed`,
 * what reads as JSON ([…], {…}, true, 42) is passed as such — the rest is text.
 */
export function fieldValue(text, stored, known, typed) {
  if (known && text === show(stored)) return stored;
  if (!typed) return text;
  const trimmed = text.trim();
  if (!/^([[{]|true$|false$|null$|-?\d+(\.\d+)?$)/.test(trimmed)) return text;
  try {
    const value = JSON.parse(trimmed);
    // "1.50" or a long id would lose characters as a number: they stay text
    return typeof value === 'number' && String(value) !== trimmed ? text : value;
  } catch {
    return text;
  }
}

/** Fields -> object. `rows` are {name, text, fixed}: `fixed` = the text asks for it. */
export function collect(rows, stored = {}, { typed = false } = {}) {
  const entries = [];
  const seen = new Set();
  for (const { name, text, fixed } of rows) {
    const key = String(name).trim();
    if (!key) {
      if (text.trim()) throw new Error('Give the new variable a name');
      continue;
    }
    if (!typed && !VAR_NAME.test(key)) {
      throw new Error(`“${key}”: a variable name takes letters, digits and underscores`);
    }
    if (seen.has(key)) throw new Error(`“${key}” is listed twice`);
    seen.add(key);
    const known = Object.hasOwn(stored, key);
    // a field the text asks for, left (or made) empty, is not a value
    if (fixed && text === '' && !(known && stored[key] === '')) continue;
    entries.push([key, fieldValue(text, stored[key], known, typed)]);
  }
  return Object.fromEntries(entries);
}

const lines = (text) => Math.min(8, Math.max(1, text.split('\n').length));

// Buttons that fill a field with the path of an uploaded file (see run-files.js).
const fileButtons = () => `<span class="kv-files">
    <button type="button" class="btn small ghost" data-kv-file="file"
      title="Pick a file — the field gets its path">${icon('attach', 13)}</button>
    <button type="button" class="btn small ghost" data-kv-file="dir"
      title="Pick a folder — the field gets its path">${icon('folder', 13)}</button>
  </span>`;

function row(name, text, fixed, label, files) {
  const head = fixed
    ? `<span class="kv-key mono" data-kv-name="${esc(name)}" title="${esc(name)}">${esc(label(name))}</span>`
    : `<input type="text" class="kv-key mono" data-kv-key value="${esc(name)}" placeholder="name" autocomplete="off">`;
  return `<div class="kv-row${files ? ' with-files' : ''}" data-kv-row>${head}
    <textarea class="kv-value" data-kv-value rows="${lines(text)}" placeholder="value"
      aria-label="value of ${esc(name || 'the new variable')}">${esc(text)}</textarea>
    ${files ? fileButtons() : ''}
    ${fixed ? '<span class="kv-del"></span>'
    : '<button type="button" class="btn small ghost kv-del" data-kv-remove title="Remove">✕</button>'}
  </div>`;
}

/**
 * The editor. `keys` are the names the text asks for (always shown); `values` are
 * the stored ones — names beyond `keys` can be removed, and (with `add`) new ones added.
 */
export function kvEditor(id, {
  values = {}, keys = [], typed = false, label = (k) => k, files = false, add = true,
} = {}) {
  const stored = values && typeof values === 'object' && !Array.isArray(values) ? values : {};
  const names = [...new Set([...keys, ...Object.keys(stored)])];
  const rows = names.map((name) => row(
    name, Object.hasOwn(stored, name) ? show(stored[name]) : '', keys.includes(name), label,
    files));
  return `<div class="kv" data-kv="${esc(id)}" data-kv-typed="${typed ? 1 : ''}"
      data-kv-files="${files ? 1 : ''}" data-kv-stored="${esc(JSON.stringify(stored))}">
    <div class="kv-rows">${rows.join('')}</div>
    ${add ? '<button type="button" class="btn small ghost" data-kv-add>+ add variable</button>' : ''}
  </div>`;
}

const find = (root, id) => root.querySelector(`[data-kv="${id}"]`);

/** The object the fields describe; throws (with a readable reason) on a bad name. */
export function readKv(root, id) {
  const box = find(root, id);
  if (!box) return {};                          // no editor: nothing to read
  const rows = [...box.querySelectorAll('[data-kv-row]')].map((el) => {
    const fixed = el.querySelector('[data-kv-name]');
    return {
      name: fixed ? fixed.dataset.kvName : el.querySelector('[data-kv-key]').value,
      text: el.querySelector('[data-kv-value]').value,
      fixed: Boolean(fixed),
    };
  });
  return collect(rows, JSON.parse(box.dataset.kvStored), { typed: box.dataset.kvTyped === '1' });
}

/** Make the editor live. `onChange` runs after every committed edit. */
export function wireKv(root, id, onChange) {
  const box = find(root, id);
  if (!box) return;
  const list = box.querySelector('.kv-rows');
  const add = box.querySelector('[data-kv-add]');
  if (add) {
    add.onclick = () => {
      list.insertAdjacentHTML('beforeend',
        row('', '', false, (k) => k, box.dataset.kvFiles === '1'));
      list.lastElementChild.querySelector('[data-kv-key]').focus();
    };
  }
  box.addEventListener('click', (event) => {
    const remove = event.target.closest('[data-kv-remove]');
    if (!remove) return;
    remove.closest('[data-kv-row]').remove();
    onChange?.();
  });
  // capture: a `change` dispatched by hand (the flow inspector commits the
  // focused field that way) does not bubble
  box.addEventListener('change', () => onChange?.(), true);
}
