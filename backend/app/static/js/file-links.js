// Paths named in an answer → links that open the file. md.js marks the
// candidates, the server says which of them exist under the directories the turn
// worked in; only those become clickable.
import { api, token } from './api.js';
import { md } from './md.js';
import { esc, icon, modal, toast } from './ui.js';

const known = new Map();          // turn id → Map(candidate → matches | null = asked)

export function forgetFiles(turnId) { known.delete(turnId); }

export async function linkFiles(root, turnId) {
  if (!root?.querySelector('[data-path]')) return;
  if (!known.has(turnId)) known.set(turnId, new Map());
  const cache = known.get(turnId);
  mark(root, turnId, cache);
  const wanted = [...new Set([...root.querySelectorAll('[data-path]')].map((n) => n.dataset.path))]
    .filter((path) => !cache.has(path)).slice(0, 200);
  if (!wanted.length) return;
  wanted.forEach((path) => cache.set(path, null));
  try {
    const { found } = await api.post(`/api/turns/${turnId}/files/resolve`, { paths: wanted });
    wanted.forEach((path) => cache.set(path, found[path] || []));
  } catch (err) {
    wanted.forEach((path) => cache.delete(path));
    console.warn('[files] could not check the paths', err);
    return;
  }
  mark(root, turnId, cache);
}

function mark(root, turnId, cache) {
  root.querySelectorAll('[data-path]').forEach((node) => {
    const matches = cache.get(node.dataset.path);
    if (!matches?.length) return;
    node.classList.add('is-file');
    node.title = matches.length > 1 ? `${matches.length} places have this path` : matches[0].name;
    node.tabIndex = 0;
    node.setAttribute('role', 'link');
    node.onclick = (event) => { event.preventDefault(); openMatches(turnId, matches); };
    node.onkeydown = (event) => { if (event.key === 'Enter') node.onclick(event); };
  });
}

const sizeLabel = (bytes) => {
  if (bytes == null) return '';
  if (bytes < 1024) return `${bytes} B`;
  return bytes < 1024 * 1024 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
};

const entryRow = (entry, index, label) => `<button type="button" class="file-row" data-open="${index}">
  ${icon(entry.kind === 'dir' ? 'folder' : 'note', 13)}
  <span class="mono">${esc(label)}${entry.kind === 'dir' ? '/' : ''}</span>
  <span class="faint tiny">${entry.kind === 'dir' ? '' : sizeLabel(entry.size)}</span>
</button>`;

function listing(turnId, title, entries, labelOf, actions, note = '') {
  modal({
    title,
    wide: true,
    body: `<div class="file-list">${entries.map((e, i) => entryRow(e, i, labelOf(e))).join('')
      || '<div class="tiny faint">empty folder</div>'}</div>${note}`,
    actions,
    onMount: (overlay) => overlay.querySelectorAll('[data-open]').forEach((button) => {
      const entry = entries[Number(button.dataset.open)];
      button.onclick = () => openEntry(turnId, entry.path, entry.line);
    }),
  });
}

function openMatches(turnId, matches) {
  if (matches.length === 1) return openEntry(turnId, matches[0].path, matches[0].line);
  return listing(turnId, 'Which one?', matches, (m) => m.name.replace(/\/$/, ''),
    [{ label: 'Close', kind: 'ghost' }]);
}

async function openEntry(turnId, path, line) {
  let data;
  try {
    data = await api.get(`/api/turns/${turnId}/files?path=${encodeURIComponent(path)}`);
  } catch (err) {
    toast(err.message, 'err');
    return;
  }
  const up = data.parent ? [{
    label: 'Parent folder', kind: 'ghost',
    onClick: () => { openEntry(turnId, data.parent); return false; },
  }] : [];
  if (data.kind === 'dir') {
    listing(turnId, data.name, data.entries, (e) => e.name,
      [...up, { label: 'Close', kind: 'ghost' }],
      data.truncated ? '<p class="tiny faint">Only the first entries are listed.</p>' : '');
  } else {
    showFile(turnId, data, line, up);
  }
}

async function fetchRaw(turnId, path) {
  const headers = token() ? { 'X-App-Token': token() } : {};
  const res = await fetch(`/api/turns/${turnId}/files/raw?path=${encodeURIComponent(path)}`, { headers });
  if (!res.ok) throw new Error(`Could not read the file (HTTP ${res.status})`);
  return res.blob();
}

async function download(turnId, data) {
  const url = URL.createObjectURL(await fetchRaw(turnId, data.path));
  const link = document.createElement('a');
  link.href = url;
  link.download = data.path.split('/').pop();
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

const sourceHtml = (content, line) => `<pre class="file-view">${content.replace(/\n$/, '').split('\n')
  .map((text, i) => `<span class="ln${i + 1 === line ? ' hit' : ''}">${esc(text)}</span>`)
  .join('\n')}</pre>`;

function showFile(turnId, data, line, up) {
  const isMarkdown = data.kind === 'text' && /\.(md|mdx|markdown)$/i.test(data.path);
  let rendered = isMarkdown && !line;
  let imageUrl = null;
  const paint = (overlay) => {
    const box = overlay.querySelector('#file-body');
    if (data.kind === 'binary') {
      box.innerHTML = '<p class="tiny faint">A binary file — download it to open it.</p>';
    } else if (data.kind === 'image') {
      fetchRaw(turnId, data.path).then((blob) => {
        imageUrl = URL.createObjectURL(blob);
        box.innerHTML = `<img class="file-image" src="${imageUrl}" alt="${esc(data.name)}">`;
      }).catch((err) => { box.textContent = err.message; });
    } else if (rendered) {
      box.innerHTML = `<div class="md-view body-text">${md(data.content)}</div>`;
      linkFiles(box, turnId);
    } else {
      box.innerHTML = sourceHtml(data.content, line);
      box.querySelector('.ln.hit')?.scrollIntoView({ block: 'center' });
    }
  };
  const actions = [...up];
  if (isMarkdown) {
    actions.push({
      label: 'Rendered / source', kind: 'ghost',
      onClick: (overlay) => { rendered = !rendered; paint(overlay); return false; },
    });
  }
  actions.push({
    label: 'Copy path', kind: 'ghost',
    onClick: async () => {
      if (!navigator.clipboard) { toast(data.path); return false; }
      await navigator.clipboard.writeText(data.path);
      toast('Path copied', 'ok');
      return false;
    },
  }, {
    label: 'Download', kind: 'primary',
    onClick: async () => { await download(turnId, data); return false; },
  }, { label: 'Close', kind: 'ghost' });
  modal({
    title: data.name,
    wide: true,
    body: `<div class="tiny faint" style="margin-bottom:8px">${sizeLabel(data.size)}${
      data.truncated ? ' · only the beginning is shown — download for the whole file' : ''}</div>
      <div id="file-body"></div>`,
    actions,
    onMount: paint,
    onClose: () => { if (imageUrl) URL.revokeObjectURL(imageUrl); },
  });
}
