// Files picked from disk and attached for good — to an agent (in the agent form or in
// the flow editor) or to one step of a flow. They upload as soon as they are picked
// (POST /api/agent-files); the agent or the node keeps references {batch, path, size}.
import { upload } from './api.js';
import { esc, icon, toast } from './ui.js';

const MAX_FILES = 500;                       // per agent or node — the server's limit too
const SKIPPED_DIRS = /(^|\/)(\.git|node_modules|__pycache__|\.venv)\//;

const hex = (bytes) => [...crypto.getRandomValues(new Uint8Array(bytes))]
  .map((byte) => byte.toString(16).padStart(2, '0')).join('');

function fmtSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** One entry per picked file or folder — what a chip stands for. */
export function fileEntries(files) {
  const out = new Map();
  for (const ref of files || []) {
    const name = ref.path.split('/')[0];
    const key = `${ref.batch}/${name}`;
    if (!out.has(key)) out.set(key, { name, dir: ref.path.includes('/'), files: [] });
    out.get(key).files.push(ref);
  }
  return [...out.values()];
}

/** The box of one owner (`scope` tells them apart); `attachmentBoxes` makes it work. */
export const attachedFilesHtml = (scope) => `<div data-af="${esc(scope)}">
    <div class="row wrap" data-af-chips style="gap:6px;align-items:center"></div>
    <div class="row wrap" style="gap:6px;margin-top:6px">
      <button type="button" class="btn small ghost" data-af-pick="file">${icon('attach', 13)} Add files</button>
      <button type="button" class="btn small ghost" data-af-pick="dir">${icon('folder', 13)} Add a folder</button>
    </div>
    <input type="file" multiple hidden data-af-input="file">
    <input type="file" webkitdirectory multiple hidden data-af-input="dir">
  </div>`;

/**
 * Controls the `attachedFilesHtml` boxes under `root`. After every render of a box call
 * `wire(scope, {list, add, remove})`: `list()` answers the current references, `add(refs)`
 * and `remove(refs)` change them (they may be async — e.g. save to the agent).
 * An upload keeps going when its box is rendered again.
 */
export function attachmentBoxes(root) {
  const owners = new Map();      // scope -> {list, add, remove}
  const pending = new Map();     // scope -> files still uploading
  const running = new Set();

  const find = (scope) => root.querySelector(`[data-af="${CSS.escape(scope)}"]`);

  /** Track a job so `settle()` can wait for it; its errors are shown. */
  const run = (job) => {
    const done = job().catch((err) => toast(err.message || String(err), 'err'));
    running.add(done);
    done.finally(() => running.delete(done));
  };

  function paint(scope) {
    const box = find(scope);
    const owner = owners.get(scope);
    if (!box || !owner) return;
    const chips = box.querySelector('[data-af-chips]');
    const entries = fileEntries(owner.list());
    const left = pending.get(scope) || 0;
    chips.innerHTML = (entries.map((entry, i) => `<span class="chip" title="${
  esc(fmtSize(entry.files.reduce((sum, ref) => sum + (ref.size || 0), 0)))}">
        ${icon(entry.dir ? 'folder' : 'attach', 11)}<span class="chip-lbl">${esc(entry.name)}${
  entry.dir ? `/ · ${entry.files.length} file${entry.files.length === 1 ? '' : 's'}` : ''}</span>
        <button type="button" class="btn small ghost" data-af-remove="${i}" title="Remove"
          style="border:0;background:none;padding:0 0 0 5px;font-size:11px;line-height:1">✕</button>
      </span>`).join('') + (left ? `<span class="chip dim">uploading ${left}…</span>` : ''))
      || '<span class="tiny faint">no files</span>';
    chips.querySelectorAll('[data-af-remove]').forEach((button) => {
      button.onclick = () => {
        button.disabled = true;
        run(async () => {
          try {
            await owners.get(scope).remove(entries[Number(button.dataset.afRemove)].files);
          } finally {
            paint(scope);
          }
        });
      };
    });
  }

  async function send(scope, picked) {
    const wanted = picked.filter((file) => !SKIPPED_DIRS.test(file.webkitRelativePath || ''));
    if (wanted.length < picked.length) {
      toast(`Skipped ${picked.length - wanted.length} file(s) in .git, node_modules, `
        + '__pycache__ or .venv');
    }
    if (!wanted.length) return;
    if (owners.get(scope).list().length + wanted.length > MAX_FILES) {
      toast(`At most ${MAX_FILES} files`, 'err');
      return;
    }
    const left = (change) => {
      pending.set(scope, (pending.get(scope) || 0) + change);
      paint(scope);
    };
    left(wanted.length);
    const batch = `att-${hex(5)}`;       // the files of one pick are stored together
    const queue = [...wanted];
    const refs = [];
    const failed = [];
    const worker = async () => {
      for (let file = queue.shift(); file; file = queue.shift()) {
        try {
          refs.push(await upload('/api/agent-files', file, {
            batch, ...(file.webkitRelativePath ? { path: file.webkitRelativePath } : {}),
          }));
        } catch (err) {
          failed.push(`${file.name}: ${err.message || err}`);
        }
        left(-1);
      }
    };
    await Promise.all([worker(), worker(), worker(), worker()]);
    if (failed.length) toast(`${failed.length} file(s) not added — ${failed[0]}`, 'err');
    if (refs.length) {
      await owners.get(scope).add(refs.sort((a, b) => a.path.localeCompare(b.path)));
    }
    paint(scope);
  }

  return {
    wire(scope, owner) {
      owners.set(scope, owner);
      const box = find(scope);
      if (!box) return;
      box.querySelectorAll('[data-af-input]').forEach((input) => {
        input.onchange = () => {
          const files = [...(input.files || [])];
          input.value = '';
          if (files.length) run(() => send(scope, files));
        };
      });
      box.querySelectorAll('[data-af-pick]').forEach((button) => {
        button.onclick = () => box.querySelector(`[data-af-input="${button.dataset.afPick}"]`).click();
      });
      paint(scope);
    },
    /** Resolves once every upload and removal in flight has reached its owner. */
    settle: () => Promise.all([...running]),
    busy: () => running.size > 0,
  };
}
