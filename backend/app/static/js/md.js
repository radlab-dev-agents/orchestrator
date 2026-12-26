// Markdown for agent answers and prompts — a small line-based renderer, no
// dependencies. Blocks: headings, paragraphs, fenced code, tables, nested
// lists, quotes, rules. Inline: code, links, bold, italic, strikethrough.
//
// Safety: text reaches the HTML only through esc(); the tags are the ones written
// here; only http(s)/mailto targets become real links, and images are never
// loaded (a remote image in an answer would report what was in its address).
//
// Text that looks like a file path gets `data-path`. It stays plain until
// file-links.js has asked the server whether such a file really exists.
import { esc } from './ui.js';

const FENCE = /^(\s*)(`{3,}(?!`)|~{3,}(?!~))([^`]*)$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*)$/;
const RULE = /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?(.*)$/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])(\s+)(.*)$/;
const DELIMITER = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;
const MAX_DEPTH = 6;                       // lists in quotes in lists…

const leading = (line) => line.length - line.trimStart().length;

export function md(text) {
  if (!text) return '';
  return blocks(String(text).replace(/\r\n?/g, '\n').split('\n'), 0);
}

function blocks(lines, depth) {
  const out = [];
  let para = [];
  const flush = () => {
    if (para.length) {
      // Join the lines first: a soft wrap is a space, so an inline span
      // (`code`, **bold**, *italic*) split across a wrapped line still
      // matches. A trailing double-space is the only hard break and is
      // carried through inline() as a sentinel, then turned into <br>.
      let text = '';
      for (const line of para) {
        text += line.replace(/\s+$/, '') + (/ {2,}$/.test(line) ? '\u0002' : ' ');
      }
      out.push(`<p>${inline(text.replace(/[\s\u0002]+$/, '')).replace(/\u0002/g, '<br>')}</p>`);
      para = [];
    }
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if ((m = FENCE.exec(line))) {
      flush();
      i = fenced(lines, i, m, out);
    } else if (!line.trim()) {
      flush();
      i += 1;
    } else if ((m = HEADING.exec(line))) {
      flush();
      const tag = ['h3', 'h3', 'h4', 'h5', 'h5', 'h5'][m[1].length - 1];
      out.push(`<${tag}>${inline(m[2].replace(/\s+#+\s*$/, ''))}</${tag}>`);
      i += 1;
    } else if (RULE.test(line)) {
      flush();
      out.push('<hr>');
      i += 1;
    } else if (isTableHead(lines, i)) {
      flush();
      i = table(lines, i, out);
    } else if (QUOTE.test(line) && depth < MAX_DEPTH) {
      flush();
      const inner = [];
      while (i < lines.length && (m = QUOTE.exec(lines[i]))) { inner.push(m[1]); i += 1; }
      out.push(`<blockquote>${blocks(inner, depth + 1)}</blockquote>`);
    } else if (depth < MAX_DEPTH && (m = ITEM.exec(line))
               // only a bullet or a "1." may cut a paragraph short ("2026. was…")
               && (!para.length || (m[4].trim() && /^([-*+]|1[.)])$/.test(m[2])))) {
      flush();
      i = list(lines, i, out, depth);
    } else {
      para.push(line);
      i += 1;
    }
  }
  flush();
  return out.join('');
}

function fenced(lines, start, open, out) {
  const [, indent, fence] = open;
  const closing = new RegExp(`^\\s*${fence[0]}{${fence.length},}\\s*$`);
  const code = [];
  let i = start + 1;
  for (; i < lines.length && !closing.test(lines[i]); i += 1) {
    code.push(lines[i].slice(Math.min(indent.length, leading(lines[i]))));
  }
  out.push(`<pre class="codeblock"><button type="button" class="code-copy" data-copy-code title="Copy code">copy</button><code>${esc(code.join('\n'))}</code></pre>`);
  return i + 1;
}

// --- tables -----------------------------------------------------------------
/** The cells of one row. A `|` inside `code` or written as `\|` does not split. */
function cells(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  const row = [''];
  for (let k = 0; k < s.length; k += 1) {
    if (s[k] === '\\' && s[k + 1] === '|') { row[row.length - 1] += '|'; k += 1; continue; }
    if (s[k] === '`') {
      const tick = /^`+/.exec(s.slice(k))[0];
      const end = s.indexOf(tick, k + tick.length);
      const span = end < 0 ? tick : s.slice(k, end + tick.length);
      row[row.length - 1] += span.replace(/\\\|/g, '|');
      k += span.length - 1;
      continue;
    }
    if (s[k] === '|') { row.push(''); continue; }
    row[row.length - 1] += s[k];
  }
  return row.map((cell) => cell.trim());
}

function isTableHead(lines, i) {
  const next = lines[i + 1];
  return lines[i].includes('|') && next !== undefined && next.includes('|')
    && DELIMITER.test(next) && cells(next).length === cells(lines[i]).length;
}

function table(lines, start, out) {
  const head = cells(lines[start]);
  const align = cells(lines[start + 1]).map((c) => (
    c.endsWith(':') ? (c.startsWith(':') ? ' class="a-center"' : ' class="a-right"') : ''));
  const rows = [];
  let i = start + 2;
  for (; i < lines.length; i += 1) {
    const line = lines[i];
    if (!line.trim() || !line.includes('|') || FENCE.test(line) || HEADING.test(line)
        || QUOTE.test(line)) break;
    const row = cells(line);
    // a stray `|` must not cost the text after it: the rest stays in the last cell
    if (row.length > head.length) row.push(row.splice(head.length - 1).join(' | '));
    rows.push(row);
  }
  const cell = (tag, value, k) => `<${tag}${align[k] || ''}>${inline(value || '')}</${tag}>`;
  out.push(`<div class="md-table"><table><thead><tr>${
    head.map((c, k) => cell('th', c, k)).join('')}</tr></thead><tbody>${
    rows.map((row) => `<tr>${head.map((_c, k) => cell('td', row[k], k)).join('')}</tr>`).join('')
  }</tbody></table></div>`);
  return i;
}

// --- lists ------------------------------------------------------------------
function list(lines, start, out, depth) {
  const first = ITEM.exec(lines[start]);
  const base = first[1].length;
  const ordered = /\d/.test(first[2]);
  const sibling = (m) => m && m[1].length >= base && m[1].length <= base + 1
    && /\d/.test(m[2]) === ordered;
  const items = [];
  let i = start;
  while (i < lines.length) {
    const line = lines[i];
    const m = ITEM.exec(line);
    if (sibling(m) && !RULE.test(line)) {
      items.push({ column: m[1].length + m[2].length + Math.min(m[3].length, 4), body: [m[4]] });
      i += 1;
      continue;
    }
    const item = items[items.length - 1];
    if (!line.trim()) {
      // a blank line stays inside the list only if what follows belongs to it
      let j = i + 1;
      while (j < lines.length && !lines[j].trim()) j += 1;
      if (j < lines.length && (leading(lines[j]) >= base + 2 || sibling(ITEM.exec(lines[j])))) {
        item.body.push('');
        i = j;
        continue;
      }
      break;
    }
    if (leading(line) < base + 2) break;
    item.body.push(line.slice(Math.min(leading(line), item.column)));
    i += 1;
  }
  const html = items.map(({ body }) => {
    body[0] = body[0].replace(/^\[ \] /, '☐ ').replace(/^\[[xX]\] /, '☑ ');
    // the text of an item is not a paragraph of its own
    return `<li>${blocks(body, depth + 1).replace(/^<p>([\s\S]*?)<\/p>/, '$1')}</li>`;
  }).join('');
  const from = ordered ? parseInt(first[2], 10) : 1;
  out.push(ordered ? `<ol${from !== 1 ? ` start="${from}"` : ''}>${html}</ol>` : `<ul>${html}</ul>`);
  return i;
}

// --- inline -----------------------------------------------------------------
const CODE_SPAN = /(`+)([^\n]*?[^`\n])\1(?!`)/g;
const LINK = /(!?)\[((?:[^[\]\n]|\[[^\]\n]*\])*)\]\(\s*(<[^<>\n]*>|(?:[^\s()]|\([^\s()]*\))+)(?:\s+"[^"\n]*")?\s*\)/g;
const BARE_URL = /\bhttps?:\/\/[^\s<>"'`\u0001]+/g;

const EXTENSIONS = 'md|mdx|txt|py|js|mjs|cjs|ts|tsx|jsx|json|jsonl|ya?ml|toml|ini|cfg|conf|sh|bash|ps1|bat|sql'
  + '|html|css|scss|csv|tsv|xml|pdf|docx|xlsx|pptx|png|jpe?g|gif|webp|svg|go|rs|java|kt|rb|php|c|h|cpp|hpp|cs'
  + '|swift|vue|svelte|log|lock|env|diff|patch';
const PLAIN_PATH = new RegExp(
  '(^|[\\s(\\[{„“"\'*—–])('
  // a path with a slash and an extension, or a bare name with a well-known one
  + '(?:~\\/|\\.{1,2}\\/|\\/)?(?:[\\p{L}\\p{N}_.@-]+\\/)+[\\p{L}\\p{N}_.@-]*\\.[A-Za-z0-9]{1,8}'
  + `|(?:[\\p{L}\\p{N}_@-]+\\.)+(?:${EXTENSIONS})`
  + ')((?::\\d+(?:-\\d+)?)?)(?![\\p{L}\\p{N}_/])', 'gu');
const KNOWN_NAMES = /(^|\/)(Dockerfile|Makefile|Procfile|Gemfile|Rakefile|README|LICENSE|CHANGELOG)$/;
const LINE_SUFFIX = /(?::\d+(?:[-:]\d+)*|#L\d+(?:-L?\d+)?)$/;

/** Could this be the path of a file or a directory? The server has the last word. */
export function looksLikePath(value) {
  const text = String(value || '');
  if (!text || text.length > 300 || /[\n<>|*?"]/.test(text) || text.startsWith('-')) return false;
  if (/^[a-z][a-z0-9+.-]+:\/\//i.test(text) && !text.startsWith('file://')) return false;
  const path = text.replace(LINE_SUFFIX, '');
  if (/^[\d./]+$/.test(path)) return false;                    // versions, "../.."
  const extension = /\.[A-Za-z0-9_]{1,10}$/.test(path);
  if (path.includes('/')) return extension || !/\s/.test(path);
  return extension || KNOWN_NAMES.test(path);
}

const emphasis = (html) => html
  .replace(/\*\*(?!\s)([^\n]+?)(?<!\s)\*\*/g, '<strong>$1</strong>')
  .replace(/(?<![*\p{L}\p{N}])\*(?![\s*])([^*\n]+?)(?<![\s*])\*(?![*\p{L}\p{N}])/gu, '<em>$1</em>')
  .replace(/(^|[\s(])_(?![\s_])([^_\n]+?)(?<![\s_])_(?![\p{L}\p{N}_])/gu, '$1<em>$2</em>')
  .replace(/~~(?!\s)([^\n]+?)(?<!\s)~~/g, '<del>$1</del>');

const anchor = (url, label) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}</a>`;

function codeHtml(raw) {
  const code = /^ .*[^ ].* $/.test(raw) ? raw.slice(1, -1) : raw;
  return looksLikePath(code)
    ? `<code class="fpath" data-path="${esc(code)}">${esc(code)}</code>`
    : `<code>${esc(code)}</code>`;
}

function inline(source) {
  // finished pieces are put aside so that nothing below rewrites their insides
  const kept = [];
  const keep = (html) => `\u0001${kept.push(html) - 1}\u0001`;
  const link = (_m, bang, label, target) => {
    const url = target.replace(/^<|>$/g, '');
    // inside a link, a code span is only its text: one target per link
    label.replace(/\u0001(\d+)\u0001/g, (_x, n) => {
      kept[Number(n)] = kept[Number(n)].replace(/ class="fpath" data-path="[^"]*"/, '');
      return '';
    });
    const text = (bang ? '🖼 ' : '') + emphasis(esc(label || url));
    if (/^(https?:\/\/|mailto:)/i.test(url)) return keep(anchor(url, text));
    const local = !/^[a-z][a-z0-9+.-]+:(?!\d)/i.test(url) || url.startsWith('file://');
    if (local && !url.startsWith('#')) {
      let path = url;
      try { path = decodeURIComponent(url); } catch { /* a literal % in the name */ }
      return keep(`<a class="fpath" data-path="${esc(path)}" title="${esc(path)}">${text}</a>`);
    }
    return `${bang}[${label}](${target})`;          // javascript:, data: … stay text
  };
  const marked = String(source).replace(/\u0001/g, '')
    .replace(CODE_SPAN, (_m, _ticks, code) => keep(codeHtml(code)))
    .replace(LINK, link)
    .replace(BARE_URL, (found) => {
      let url = found.replace(/[.,;:!?*_~]+$/, '');
      // "(see http://x.pl/a)" — the closing bracket belongs to the sentence
      while (/[)\]]$/.test(url)
             && url.split(/[([]/).length < url.split(/[)\]]/).length) url = url.slice(0, -1);
      return keep(anchor(url, esc(url))) + found.slice(url.length);
    })
    .replace(PLAIN_PATH, (_m, before, path, line) => (
      `${before}${keep(`<span class="fpath" data-path="${esc(path + line)}">${esc(path + line)}</span>`)}`));
  let html = emphasis(esc(marked));
  // a kept piece may hold another one (a code span in the label of a link)
  for (let k = 0; k < 3 && html.includes('\u0001'); k += 1) {
    html = html.replace(/\u0001(\d+)\u0001/g, (_m, n) => kept[Number(n)]);
  }
  return html;
}
