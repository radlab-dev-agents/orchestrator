// Settings → Folders: where global work happens and where agents' copies are made.
// A value saved here wins over `.env`; taking it back returns to what `.env` says.
import { api } from '../api.js';
import { dirPickerButton, dirPickerPanel, wireDirPicker } from '../dir-picker.js';
import { esc, formRow, modal, toast } from '../ui.js';

const FOLDERS = [
  { key: 'global_workdir', env: 'SYQENZA_GLOBAL_WORKDIR', label: 'Work outside of projects',
    hint: 'Global agents and flows without a project work here.',
    empty: 'Not set: such a chat cannot start, and a script step gets a folder of its own.',
    note: 'The folder must be there already.',
    judge: (data) => [data.writable ? 'writable' : 'not writable', data.writable] },
  { key: 'worktrees_dir', env: 'SYQENZA_WORKTREES_DIR', label: 'Separate copies for agents',
    hint: 'A chat or run that works on a separate copy of the project keeps it here. Pick a disk with room.',
    empty: '',
    note: 'It must lie outside of any git repository, and is made when it is not there yet. Copies made so far '
      + 'stay where they are and keep working, so this frees no space on the old disk.',
    judge: (data) => [[data.is_git ? 'git repository — choose a folder outside of it' : 'outside of git here',
      data.writable ? 'writable' : 'not writable'].join(' · '), !data.is_git && data.writable] },
];

/** Where a value comes from, said next to it: here, `.env` or the default. */
export const sourceBadge = (source) => `<span class="badge${source === 'app' ? ' run' : ''}">${
  { app: 'set here', env: 'from .env', default: 'default' }[source] || ''}</span>`;

function summaryHtml(info) {
  const changed = FOLDERS.filter(({ key }) => info[key].source === 'app').length;
  return info.worktrees_dir.problem ? '<span class="badge warn">look here</span>'
    : `<span class="badge">${changed ? `${changed} set here` : 'as in .env'}</span>`;
}

function rowsHtml(info) {
  const { problem } = info.worktrees_dir;
  return `<div class="settings-num-list">${FOLDERS.map(({ key, label, hint, empty, env }) => {
    const { value, source } = info[key];
    return `<div class="settings-num-row settings-folder">
        <span class="settings-num-meta">
          <span class="lbl">${label} ${sourceBadge(source)}</span>
          <span class="mono tiny settings-path">${value ? esc(value) : `<span class="faint">${empty}</span>`}</span>
          <span class="hint">${hint}</span>
        </span>
        <span class="row gap-6">
          ${source === 'app' ? `<button type="button" class="btn small ghost" data-folder-reset="${key}"
            title="Back to ${env} in .env, or the default">Undo</button>` : ''}
          <button type="button" class="btn small" data-folder-edit="${key}">Change…</button>
        </span>
      </div>`;
  }).join('')}</div>
    ${problem ? `<div class="notice warn tiny mt-12">${esc(problem)}.</div>` : ''}`;
}

export function foldersCard(info) {
  return `<div class="card settings-card" id="folders-card" data-settings-card="folders"
      data-icon="folder" data-subtitle="Where agents work and keep their copies">
    <b>Folders</b>
    <span class="settings-summary-src" hidden>${summaryHtml(info)}</span>
    <div id="folders-rows">${rowsHtml(info)}</div>
  </div>`;
}

export function wireFoldersCard(root, first, setSummary) {
  const card = root.querySelector('#folders-card');
  if (!card) return;
  let info = first;
  const save = async (key, value) => {
    info = await api.patch('/api/system/folders', { [key]: value });
    card.querySelector('#folders-rows').innerHTML = rowsHtml(info);
    setSummary('folders', summaryHtml(info));
    toast(value ? 'Folder saved. New chats and runs use it.' : 'Back to what .env says', 'ok');
  };
  const edit = (folder) => modal({
    title: folder.label,
    body: `${formRow({ label: 'Folder', as: 'div', hint: folder.note,
      control: `<span class="row gap-6"><input type="text" id="folder-path" class="mono flex1" spellcheck="false"
        autocomplete="off" aria-label="Folder" value="${esc(info[folder.key].value)}">${dirPickerButton()}</span>` })}
      ${dirPickerPanel()}`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      // An error keeps the window open, with what was typed (see `modal`).
      { label: 'Save', kind: 'primary', onClick: async (overlay) => {
        const path = overlay.querySelector('#folder-path').value.trim();
        if (!path) { toast('Choose a folder', 'err'); return false; }
        await save(folder.key, path);
        return true;
      } },
    ],
    onMount: (overlay) => wireDirPicker(overlay, overlay.querySelector('#folder-path'), null, folder.judge),
  });
  card.onclick = (event) => {
    const { folderReset, folderEdit } = event.target.closest('button')?.dataset || {};
    if (folderEdit) edit(FOLDERS.find(({ key }) => key === folderEdit));
    else if (folderReset) save(folderReset, null).catch((err) => toast(err.message || 'Could not save the folder', 'err'));
  };
}
