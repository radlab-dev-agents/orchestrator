// Picking a folder by clicking instead of typing its path: a button next to the path
// field and the browser that unfolds under it. One per window (its ids are fixed).
import { api } from './api.js';
import { esc, icon } from './ui.js';

export const dirPickerButton = () => `<button type="button" class="btn small ghost" id="cwd-open" title="Browse folders">${icon('folder', 13)} Choose…</button>`;

export const dirPickerPanel = () => `<div class="dir-picker" id="dir-picker" hidden>
        <div class="row gap-6 items-center">
          <button type="button" class="btn small ghost" id="dir-up" title="Up">↑</button>
          <input type="text" id="dir-path" class="mono flex1 fs-1" placeholder="/">
          <button type="button" class="btn small ghost" id="dir-go">Go</button>
          <button type="button" class="btn small ghost" id="dir-hidden" title="Show hidden folders">${icon('eye', 13)}</button>
        </div>
        <div class="dir-shortcuts" id="dir-shortcuts"></div>
        <div class="dir-list" id="dir-list"></div>
        <div class="row gap-6 mt-6">
          <button type="button" class="btn small primary" id="dir-pick">Use this folder</button>
          <span class="tiny faint flex1" id="dir-status"></span>
        </div>
      </div>`;

/** What a folder is good for, as an agent's place of work: [text, fine?]. */
const asWorkplace = (data) => [[data.is_git ? 'git repository' : 'no git — agents cannot work on a separate copy',
  data.writable ? 'writable' : 'not writable'].join(' · '), data.is_git && data.writable];

/** Wire both under `overlay`; the chosen path lands in `input`, then `onPick(path)` runs. */
export function wireDirPicker(overlay, input, onPick, judge = asWorkplace) {
  const picker = overlay.querySelector('#dir-picker');
  const listEl = overlay.querySelector('#dir-list');
  const pathEl = overlay.querySelector('#dir-path');
  const statusEl = overlay.querySelector('#dir-status');
  const shortcutsEl = overlay.querySelector('#dir-shortcuts');
  const choose = (path) => {
    input.value = path;
    picker.hidden = true;
    onPick?.(path);
  };
  let current = '';
  let showHidden = false;

  const load = async (path) => {
    listEl.innerHTML = '<p class="hint p-8">loading…</p>';
    try {
      const data = await api.get(`/api/fs/browse?path=${encodeURIComponent(path || '')}`
        + `&show_hidden=${showHidden ? 'true' : 'false'}`);
      current = data.path;
      pathEl.value = data.path;
      shortcutsEl.innerHTML = data.shortcuts.map((sc) =>
        `<button type="button" class="chip" data-goto="${esc(sc.path)}">${esc(sc.label)}</button>`).join('');
      shortcutsEl.querySelectorAll('[data-goto]').forEach((chip) => {
        chip.onclick = () => load(chip.dataset.goto);
      });
      listEl.innerHTML = data.entries.length
        ? data.entries.map((entry) => `<div class="dir-row" data-dir="${esc(entry.path)}">
            <span class="chat-item-ico">${entry.is_git ? icon('git', 13) : icon('folder', 13)}</span>
            <span class="flex1 mono">${esc(entry.name)}</span>
            ${entry.is_git ? '<span class="badge ok dot tiny">git</span>' : ''}
          </div>`).join('')
        : '<p class="hint p-8">no folders inside</p>';
      listEl.querySelectorAll('[data-dir]').forEach((row) => {
        row.onclick = () => load(row.dataset.dir);
        row.ondblclick = () => choose(row.dataset.dir);
      });
      overlay.querySelector('#dir-up').disabled = !data.parent;
      overlay.querySelector('#dir-up').onclick = () => data.parent && load(data.parent);
      const [text, fine] = judge(data);
      statusEl.textContent = text;
      statusEl.className = `tiny flex1 ${fine ? 'faint' : 'warn'}`;
    } catch (err) {
      listEl.innerHTML = `<p class="notice err m-8">${esc(err.message || 'failed to load')}</p>`;
    }
  };

  overlay.querySelector('#cwd-open').onclick = () => {
    picker.hidden = !picker.hidden;
    if (!picker.hidden) load(input.value.trim());
  };
  overlay.querySelector('#dir-pick').onclick = () => {
    choose(current);
  };
  overlay.querySelector('#dir-go').onclick = () => load(pathEl.value.trim());
  pathEl.onkeydown = (event) => { if (event.key === 'Enter') { event.preventDefault(); load(pathEl.value.trim()); } };
  overlay.querySelector('#dir-hidden').onclick = (event) => {
    showHidden = !showHidden;
    event.target.classList.toggle('on', showHidden);
    load(current);
  };
}
