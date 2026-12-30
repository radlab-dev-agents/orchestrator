// A git diff as people know it from code review: one block per file, line
// numbers, green and red lines, the changed words marked. Also the `--stat`
// summary (also printed by a merge). Returns HTML; all text goes through esc().
import { esc } from './ui.js';
import { diffWords } from './views/merge-model.js';

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/;
const STAT = /^(\s*)(.+?)(\s+\|\s+)(\d+|Bin\b.*?)(\s*)(\+*)(-*)\s*$/;
const MAX_WORD_PAIRS = 2000;           // marking words is the slow part of a huge diff
const MAX_WORD_LINE = 500;
const OPEN_LINES = 800;                // a longer file starts folded …
const OPEN_TOTAL = 4000;               // … and so does all that comes after this many

const unquote = (path) => path.replace(/\t.*$/, '').replace(/^"(.*)"$/, '$1');
const strip = (path) => unquote(path).replace(/^[ab]\//, '');

/** Patch text -> `[{ path, from, status, add, del, notes, rows }]`. */
export function parsePatch(text) {
  const files = [];
  let file = null;
  let oldNo = 0;
  let newNo = 0;
  let oldLeft = 0;                     // lines the current hunk still has to give
  let newLeft = 0;
  const start = (path = '') => {
    file = { path, from: '', status: 'modified', add: 0, del: 0, notes: [], rows: [] };
    files.push(file);
    oldLeft = newLeft = 0;
  };
  // Stored patches may have a new file glued to the last line of the one before.
  const lines = String(text || '')
    .replace(/([^\n])(--- \/dev\/null\n\+\+\+ b\/)/g, '$1\n$2')
    .replace(/\n$/, '').split('\n');
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    let m;
    if (oldLeft > 0 || newLeft > 0) {
      // inside a hunk only the first character counts: "--- x" may be a removed "-- x"
      const sign = line[0];
      if (sign === '+') {
        file.rows.push({ kind: 'add', no: newNo++, text: line.slice(1) });
        file.add += 1; newLeft -= 1;
        continue;
      }
      if (sign === '-') {
        file.rows.push({ kind: 'del', old: oldNo++, text: line.slice(1) });
        file.del += 1; oldLeft -= 1;
        continue;
      }
      if (sign === ' ' || line === '') {
        file.rows.push({ kind: 'ctx', old: oldNo++, no: newNo++, text: line.slice(1) });
        oldLeft -= 1; newLeft -= 1;
        continue;
      }
      if (sign !== '\\') oldLeft = newLeft = 0;     // cut short: read it as a header
    }
    if (line.startsWith('diff --git ')) {
      start(strip((/ ("?b\/.*)$/.exec(line) || [])[1] || line.slice(11)));
    } else if (line.startsWith('--- ') && lines[i + 1]?.startsWith('+++ ')) {
      const before = line.slice(4);
      const after = lines[i + 1].slice(4);
      const isNew = unquote(before) === '/dev/null';
      const gone = unquote(after) === '/dev/null';
      if (!file || file.rows.length || file.bare) start();
      file.path = strip(gone ? before : after);
      if (isNew) file.status = 'added';
      if (gone) file.status = 'deleted';
      i += 1;
      if (isNew && !HUNK.test(lines[i + 1] || '')) {
        // an untracked file: its lines come with a "+" and no @@ header
        file.bare = true;
        while (lines[i + 1]?.startsWith('+')) {
          i += 1;
          file.add += 1;
          file.rows.push({ kind: 'add', no: file.add, text: lines[i].slice(1) });
        }
      }
    } else if ((m = /^--- new file \(large, skipped\): (.*)$/.exec(line))) {
      start(m[1]);
      file.status = 'added';
      file.bare = true;
      file.notes.push('A large file, its content is not shown.');
    } else if (file && (m = HUNK.exec(line))) {
      oldNo = Number(m[1]); newNo = Number(m[3]);
      oldLeft = Number(m[2] ?? 1); newLeft = Number(m[4] ?? 1);
      file.rows.push({ kind: 'hunk', text: line });
    } else if (line.startsWith('new file mode') && file) file.status = 'added';
    else if (line.startsWith('deleted file mode') && file) file.status = 'deleted';
    else if ((m = /^rename from (.*)$/.exec(line)) && file) { file.from = unquote(m[1]); file.status = 'renamed'; }
    else if ((m = /^rename to (.*)$/.exec(line)) && file) file.path = unquote(m[1]);
    else if (/^(index|similarity index|dissimilarity index) /.test(line) && file) { /* no use to a reader */ }
    else if (line.trim()) {
      if (!file) start();
      file.notes.push(line.replace(/^\\ /, ''));
    }
  }
  return files;
}

const marked = (parts, cls) => parts.map((part) => (
  part.changed ? `<mark class="${cls}">${esc(part.text)}</mark>` : esc(part.text))).join('');

/** Pair the n-th removed line of a change with its n-th added one, to mark the words. */
function markWords(rows, budget) {
  for (let i = 0; i < rows.length;) {
    if (rows[i].kind !== 'del') { i += 1; continue; }
    let mid = i;
    while (rows[mid]?.kind === 'del') mid += 1;
    let end = mid;
    while (rows[end]?.kind === 'add') end += 1;
    for (let k = 0; i + k < mid && mid + k < end && budget.pairs > 0; k += 1) {
      const a = rows[i + k];
      const b = rows[mid + k];
      if (a.text.length > MAX_WORD_LINE || b.text.length > MAX_WORD_LINE) continue;
      budget.pairs -= 1;
      const words = diffWords(a.text, b.text);
      if (!words.similar) continue;
      a.html = marked(words.aParts, 'dv-del-word');
      b.html = marked(words.bParts, 'dv-add-word');
    }
    i = end;
  }
}

const SIGN = { add: '+', del: '-', ctx: ' ' };

function rowHtml(row) {
  if (row.kind === 'hunk') {
    const m = HUNK.exec(row.text);
    const range = row.text.slice(0, row.text.length - m[5].length);
    return `<div class="dv-row dv-hunk"><span class="dv-no"></span><span class="dv-no"></span><span class="dv-code">${esc(range)}<b>${esc(m[5])}</b></span></div>`;
  }
  return `<div class="dv-row dv-${row.kind}"><span class="dv-no" data-no="${row.old ?? ''}"></span><span class="dv-no" data-no="${row.no ?? ''}"></span><span class="dv-code"><i>${SIGN[row.kind]}</i>${row.html ?? esc(row.text)}</span></div>`;
}

const counts = (add, del) => `<span class="dv-plus">+${add}</span> <span class="dv-minus">−${del}</span>`;

export function patchHtml(text) {
  const files = parsePatch(text);
  if (!files.length) return '<p class="tiny faint">no changes</p>';
  const budget = { pairs: MAX_WORD_PAIRS };
  let total = 0;
  return `<div class="dv">${files.map((file) => {
    markWords(file.rows, budget);
    total += file.rows.length;
    const open = file.rows.length <= OPEN_LINES && total <= OPEN_TOTAL;
    const name = file.from && file.from !== file.path ? `${file.from} → ${file.path}` : file.path;
    return `<details class="dv-file"${open ? ' open' : ''}>
      <summary><span class="dv-name is-${file.status}">${esc(name || 'changes')}</span>
        ${file.status === 'modified' ? '' : `<span class="dv-status">${file.status}</span>`}
        <span class="dv-count">${counts(file.add, file.del)}</span></summary>
      ${file.notes.map((note) => `<div class="dv-note">${esc(note)}</div>`).join('')}
      <div class="dv-rows">${file.rows.map(rowHtml).join('')}</div></details>`;
  }).join('')}</div>`;
}

/** `git diff --stat`, or what `git merge` printed: names, counts and the +++--- bars. */
export function statHtml(text) {
  const lines = String(text || '').split('\n');
  const made = new Map();
  for (const line of lines) {
    const m = /^\s*(create|delete) mode \d+ (.+)$/.exec(line);
    if (m) made.set(m[2], m[1] === 'create' ? 'added' : 'deleted');
  }
  const html = lines.map((line) => {
    let m;
    if ((m = STAT.exec(line))) {
      const [, lead, name, bar, count, gap, plus, minus] = m;
      return `${lead}<span class="dv-name is-${made.get(name) || 'modified'}">${esc(name)}</span><span class="dv-dim">${bar}</span>${esc(count)}${gap}<span class="dv-plus">${plus}</span><span class="dv-minus">${minus}</span>`;
    }
    if (/^\s*\d+ files? changed/.test(line)) {
      return `<b>${esc(line).replace(/\d+ insertions?\(\+\)/, '<span class="dv-plus">$&</span>')
        .replace(/\d+ deletions?\(-\)/, '<span class="dv-minus">$&</span>')}</b>`;
    }
    if ((m = /^(\s*(?:create|delete) mode \d+ )(.+)$/.exec(line))) {
      return `<span class="dv-dim">${m[1]}</span><span class="dv-name is-${made.get(m[2])}">${esc(m[2])}</span>`;
    }
    if ((m = /^(\?\? )(.+)$/.exec(line))) return `<span class="dv-dim">${m[1]}</span><span class="dv-name is-added">${esc(m[2])}</span>`;
    return esc(line);
  }).join('\n');
  return `<pre class="dv-stat">${html}</pre>`;
}

/** The body of a "what changed" window: the summary, then the files. */
export function diffHtml({ stat, patch } = {}) {
  if (!patch) return stat ? statHtml(stat) : '<p class="tiny faint">no changes</p>';
  return (stat ? statHtml(stat) : '') + patchHtml(patch);
}
