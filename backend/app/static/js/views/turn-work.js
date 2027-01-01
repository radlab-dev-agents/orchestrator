// What an agent did between its words, in plain language: "Ran 11 commands, read 6 files"
// instead of a box of JSON per call. Every engine names its tools its own way.
import { esc, icon } from '../ui.js';

const KINDS = {
  command: { verb: 'Ran', now: 'Running', icon: 'script' },
  read: { verb: 'Read', now: 'Reading', icon: 'note' },
  change: { verb: 'Changed', now: 'Changing', icon: 'settings' },
  search: { verb: 'Searched', now: 'Searching', icon: 'search' },
  web: { verb: 'Looked up', now: 'Looking up', icon: 'globe' },
  agent: { verb: 'Asked an agent', now: 'Asking an agent', icon: 'agent' },
  plan: { verb: 'Updated its plan', now: 'Updating its plan', icon: 'list' },
  other: { verb: 'Used', now: 'Using', icon: 'tool' },
};

const NAMES = {
  command: ['bash', 'shell', 'run_shell_command', 'execute', 'exec', 'local_shell', 'powershell', 'terminal'],
  read: ['read', 'read_file', 'view', 'read_many_files', 'notebookread', 'open_file'],
  change: ['edit', 'multiedit', 'write', 'write_file', 'replace', 'notebookedit', 'patch', 'patch_apply',
    'apply_patch', 'create', 'str_replace', 'str_replace_editor', 'edit_file'],
  search: ['grep', 'glob', 'ls', 'list', 'list_directory', 'search_file_content', 'grep_search', 'rg', 'find'],
  web: ['websearch', 'webfetch', 'web_search', 'web_fetch', 'google_web_search', 'fetch'],
  agent: ['task', 'agent'],
  plan: ['todowrite', 'todo_write', 'plan_update', 'update_plan', 'todoread', 'write_todos'],
};
const KIND_OF = new Map(Object.entries(NAMES).flatMap(([kind, names]) => names.map((name) => [name, kind])));

const first = (...values) => values.find((value) => typeof value === 'string' && value.trim()) || '';
const oneLine = (text) => String(text).replace(/\s+/g, ' ').trim();
const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** A path as somebody would say it: inside the project, without the folder of the agent's copy. */
export function shortPath(path, roots = []) {
  const text = String(path);
  for (const root of roots) {
    const base = String(root || '').replace(/\/+$/, '');
    if (base && text.startsWith(`${base}/`)) return text.slice(base.length + 1);
  }
  return text.replace(/^.*\/worktrees\/(?:[0-9a-f]{8}\/)?(?:[0-9a-f]{8}-[0-9a-f-]{27}|node-[\w-]+)\//, '');
}

/** { kind, verb, now, icon, text, more, path }: `text` in words, `more` the exact command beside it. */
export function describeTool(card, roots = []) {
  const tool = String(card.tool || 'tool');
  const input = card.input && typeof card.input === 'object' ? card.input : {};
  const typed = typeof card.input === 'string' ? card.input : '';
  const kind = KIND_OF.get(tool.toLowerCase()) || 'other';
  const path = first(input.file_path, input.filePath, input.absolute_path, input.path, input.notebook_path);
  const said = (text, more = '') => ({ kind, ...KINDS[kind], text: oneLine(text), more: oneLine(more), path });
  if (kind === 'command') {
    const command = Array.isArray(input.command) ? input.command.join(' ') : first(input.command, input.cmd, typed);
    const words = first(input.description);
    return said(words || command, words ? command : '');
  }
  if (kind === 'read') {
    const from = Number(input.offset) || 0;
    const lines = Number(input.limit) || 0;
    return said(shortPath(path || typed, roots),
      lines ? `lines ${Math.max(1, from)}–${Math.max(1, from) + lines - 1}` : from ? `from line ${from}` : '');
  }
  if (kind === 'change') return said(shortPath(path || typed, roots) || 'files');
  if (kind === 'search') {
    return said(first(input.pattern, input.query, typed) || shortPath(path, roots) || 'the files',
      first(input.pattern, input.query) && path ? `in ${shortPath(path, roots)}` : '');
  }
  if (kind === 'web') return said(first(input.query, input.url, typed));
  if (kind === 'agent') return said(first(input.description, input.prompt, typed));
  if (kind === 'plan') return said('');
  const mcp = /^mcp__(.+?)__(.+)$/.exec(tool);
  return said(mcp ? `${mcp[1]}: ${mcp[2]}` : tool,
    first(...Object.values(input), typed) || (Object.keys(input).length ? JSON.stringify(input) : ''));
}

/**
 * Everything between two things the agent said (thinking and tool calls, in order) becomes one
 * `work` item; text and notices stay where they are. A part is { think } or { card }, with the
 * key under which the page remembers that the reader opened it.
 */
export function groupWork(flow) {
  const out = [];
  let calls = 0;
  for (const item of flow) {
    if (item.kind !== 'tool' && item.kind !== 'think') { out.push(item); continue; }
    const part = item.kind === 'think' ? { think: item, key: `r${item.step}` } : { card: item.card, key: `t${calls++}` };
    const last = out[out.length - 1];
    if (last?.kind === 'work') last.parts.push(part);
    else out.push({ kind: 'work', parts: [part] });
  }
  return out;
}

/** "Thought, ran 11 commands, read 6 files". A file read three times is one file. */
export function workSummary(parts, roots = []) {
  const all = parts.filter((part) => part.card).map(({ card }) => describeTool(card, roots));
  const of = (kind) => all.filter((d) => d.kind === kind);
  const files = (kind) => new Set(of(kind).map((d) => d.text)).size;
  const words = [
    parts.some((part) => part.think) && 'thought',
    of('command').length && `ran ${count(of('command').length, 'command')}`,
    files('read') && `read ${count(files('read'), 'file')}`,
    files('change') && `changed ${count(files('change'), 'file')}`,
    of('search').length && `searched ${count(of('search').length, 'time')}`,
    of('web').length && `looked up ${count(of('web').length, 'web page')}`,
    of('agent').length && `asked ${count(of('agent').length, 'agent')}`,
    of('plan').length && 'updated its plan',
    of('other').length && `used ${count(of('other').length, 'other tool')}`,
  ].filter(Boolean).join(', ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function inputText(card, kind) {
  const { input } = card;
  if (!input) return '';
  if (typeof input === 'string') return input;
  if (kind === 'command') {
    const command = input.command ?? input.cmd;
    if (command) return `$ ${Array.isArray(command) ? command.join(' ') : command}`;
  }
  const before = input.old_string ?? input.oldString;
  const after = input.new_string ?? input.newString;
  if (kind === 'change' && typeof after === 'string') {
    const mark = (text, sign) => (text ? String(text).split('\n').map((line) => `${sign} ${line}`).join('\n') : '');
    return [mark(before, '−'), mark(after, '+')].filter(Boolean).join('\n');
  }
  return JSON.stringify(input, null, 2);
}

function callHtml({ card, key }, { isOpen, roots, live }) {
  const d = describeTool(card, roots);
  const running = live && card.result === null;
  return `<details class="tool" data-fold="${key}"${isOpen(key) ? ' open' : ''}>
    <summary>${icon(d.icon, 13)} <b>${running ? d.now : d.verb}</b>
      <span class="work-text${d.kind === 'command' && !d.more ? ' mono' : ''}" title="${esc(d.path || d.more || d.text)}">${esc(d.text)}${
        d.more ? ` <span class="faint mono">${esc(d.more)}</span>` : ''}</span>
      ${card.isError ? '<span class="work-failed">failed</span>' : ''}
    </summary>
    <div class="tools-body">${esc(inputText(card, d.kind))}${card.result ? `\n\n── result ──\n${esc(card.result)}` : ''}</div>
  </details>`;
}

/**
 * `isOpen(key, usual)` says what the reader opened, `live` is true while the agent still works,
 * `thinkHtml(item)` draws a block of thinking. Folded also while it grows: `nowHtml` tells the rest.
 */
export function workHtml(parts, options) {
  const partHtml = (part) => (part.think ? options.thinkHtml(part.think) : callHtml(part, options));
  if (parts.length === 1) return partHtml(parts[0]);
  const key = `w-${parts[0].key}`;
  const failed = parts.filter((part) => part.card?.isError).length;
  // Opened while it was the only one: it must not vanish into the block that the next one starts.
  const open = options.isOpen(key, parts.some((part) => options.isOpen(part.key)));
  return `<details class="tool work" data-fold="${key}"${open ? ' open' : ''}>
    <summary>${icon('tool', 13)} <b>${esc(workSummary(parts, options.roots))}</b>
      ${failed ? `<span class="work-failed">${failed} failed</span>` : ''}</summary>
    <div class="work-list">${parts.map(partHtml).join('')}</div>
  </details>`;
}

export const clock = (since, now = Date.now()) => {
  const s = Math.max(0, Math.floor((now - since) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
};

const lastWords = (text) => {
  const line = oneLine(text.slice(-400));
  return line.length > 110 ? `…${line.slice(-110)}` : line;
};

/** The line under a live message: what the agent does or thinks now, and for how long. */
export function nowHtml(flow, { roots = [], showThinking = true } = {}) {
  const last = flow[flow.length - 1];
  const line = (text, more = '') => `<div class="work-now"><span class="spinner"></span> <span class="work-text">${text}</span>${more}</div>`;
  if (last?.kind === 'think') {
    return line(`Thinking…${showThinking ? ` <span class="faint">${esc(lastWords(last.text))}</span>` : ''}`);
  }
  if (last?.kind !== 'tool') return '';
  if (last.card.result !== null) return line('Working…');
  const since = Date.parse(last.card.at);
  const d = describeTool(last.card, roots);
  return line(esc(`${d.now} ${d.text}`.trim()), since ? ` <span class="faint" data-since="${since}"></span>` : '');
}
