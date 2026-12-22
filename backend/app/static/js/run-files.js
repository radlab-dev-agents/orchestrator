// Files and directories handed to a run from its Run window (flow or plan).
//
// They upload as soon as they are picked (POST /api/run-files) and the run request
// names them by id. A file is either added to the run as a whole (listed under the
// inputs, named in the agents' prompts) or picked for one input field, which then
// holds its path.
import { api, upload } from './api.js';
import { esc, icon, toast } from './ui.js';

const MAX_FILES = 500;                       // per run — the server's limit too
const SKIPPED_DIRS = /(^|\/)(\.git|node_modules|__pycache__|\.venv)\//;

const hex = (bytes) => [...crypto.getRandomValues(new Uint8Array(bytes))]
  .map((byte) => byte.toString(16).padStart(2, '0')).join('');

export const runFilesHtml = () => `<div class="field" data-run-files>
    <span class="lbl">Files for this run (optional)</span>
    <div class="row wrap" style="gap:6px">
      <button type="button" class="btn small ghost" data-rf="file">${icon('attach', 13)} Add files</button>
      <button type="button" class="btn small ghost" data-rf="dir">${icon('folder', 13)} Add a folder</button>
    </div>
    <div class="row wrap" data-rf-chips style="gap:6px;margin-top:6px"></div>
    <input type="file" multiple hidden data-rf-input="file">
    <input type="file" webkitdirectory multiple hidden data-rf-input="dir">
    <span class="hint">For the agents with Attachments (and script steps): copied into a new
      <span class="mono">uploads/…</span> folder of the run, or the agent's attachments folder —
      git ignores the copies — and named in the prompts. Remote machines do not receive them.
      To use a file in an input instead, pick it with the buttons next to that field.</span>
  </div>`;

/**
 * Makes the file controls of a Run window work: `runFilesHtml()` and the file
 * buttons of its `kvEditor(…, {files: true})`. Returns
 *   payload(inputs) — the `files` of the run request (null = none),
 *   keep()          — the run was started, its files stay,
 *   discard()       — the window closed without a run.
 */
export function wireRunFiles(root) {
  const batch = `run-${hex(5)}`;
  const added = [];                  // files of the run as a whole
  const picked = [];                 // {ids, path} — files picked for an input field
  let count = 0;
  let pending = 0;
  let closed = false;
  let kept = false;
  const box = root.querySelector('[data-run-files]');
  if (!box) return { payload: () => null, keep() {}, discard() {} };  // no step takes files
  const chips = box.querySelector('[data-rf-chips]');

  const groups = () => {
    const out = new Map();
    for (const file of added) {
      const top = file.id.includes('/') ? file.id.split('/')[0] : file.id;
      const key = file.id.includes('/') ? `${top}/` : top;
      if (!out.has(key)) out.set(key, []);
      out.get(key).push(file);
    }
    return out;
  };

  const render = () => {
    chips.innerHTML = [...groups()].map(([name, files]) => `<span class="chip">
        ${icon(name.endsWith('/') ? 'folder' : 'attach', 11)}<span class="chip-lbl">${esc(name)}${
  name.endsWith('/') ? ` · ${files.length} file${files.length === 1 ? '' : 's'}` : ''}</span>
        <button type="button" class="btn small ghost" data-rf-remove="${esc(name)}" title="Remove"
          style="border:0;background:none;padding:0 0 0 5px;font-size:11px;line-height:1">✕</button>
      </span>`).join('')
      + (pending ? `<span class="chip dim">uploading ${pending}…</span>` : '');
    chips.querySelectorAll('[data-rf-remove]').forEach((button) => {
      button.onclick = () => {
        for (const file of groups().get(button.dataset.rfRemove) || []) {
          added.splice(added.indexOf(file), 1);
          count -= 1;
        }
        render();
      };
    });
  };

  /** Upload what was picked; resolves to the staged files. */
  async function send(files) {
    const wanted = files.filter((file) => !SKIPPED_DIRS.test(file.webkitRelativePath || ''));
    if (wanted.length < files.length) {
      toast(`Skipped ${files.length - wanted.length} file(s) in .git, node_modules, `
        + '__pycache__ or .venv');
    }
    if (count + wanted.length > MAX_FILES) {
      toast(`At most ${MAX_FILES} files per run`, 'err');
      return [];
    }
    count += wanted.length;
    pending += wanted.length;
    render();
    const pick = hex(8);             // the files of one directory keep one folder name
    const queue = [...wanted];
    const staged = [];
    const failed = [];
    const worker = async () => {
      for (let file = queue.shift(); file && !closed; file = queue.shift()) {
        try {
          staged.push(await upload('/api/run-files', file, {
            batch, pick, ...(file.webkitRelativePath ? { path: file.webkitRelativePath } : {}),
          }));
        } catch (err) {
          count -= 1;
          failed.push(`${file.name}: ${err.message || err}`);
        }
        pending -= 1;
        render();
      }
    };
    await Promise.all([worker(), worker(), worker(), worker()]);
    if (closed && !kept) api.del(`/api/run-files/${batch}`).catch(() => {});
    if (failed.length) toast(`${failed.length} file(s) not added — ${failed[0]}`, 'err');
    return staged.sort((a, b) => a.id.localeCompare(b.id));
  }

  const choose = (kind, onFiles) => {
    const input = box.querySelector(`[data-rf-input="${kind}"]`);
    input.onchange = async () => {
      const files = [...(input.files || [])];
      input.value = '';
      if (files.length) await onFiles(files);
    };
    input.click();
  };

  box.querySelectorAll('[data-rf]').forEach((button) => {
    button.onclick = () => choose(button.dataset.rf, async (files) => {
      added.push(...await send(files));
      render();
    });
  });

  // the file buttons next to the input fields (rows may be added later)
  root.addEventListener('click', (event) => {
    const button = event.target.closest('[data-kv-file]');
    if (!button) return;
    const field = button.closest('[data-kv-row]').querySelector('[data-kv-value]');
    const kind = button.dataset.kvFile;
    choose(kind, async (files) => {
      const staged = await send(files);
      if (!staged.length) return;
      // a directory -> its folder; one file -> its path; several files -> a list
      const folder = kind === 'dir' && staged[0].id.includes('/');
      const paths = folder
        ? [staged[0].path.slice(0, -staged[0].id.length) + staged[0].id.split('/')[0]]
        : staged.map((file) => file.path);
      field.value = paths.length === 1 ? paths[0] : JSON.stringify(paths);
      paths.forEach((path, i) => picked.push({
        path, ids: folder ? staged.map((file) => file.id) : [staged[i].id],
      }));
      field.dispatchEvent(new Event('change', { bubbles: true }));
    });
  });

  return {
    payload(inputs) {
      if (pending) throw new Error('Files are still uploading — wait a moment');
      const text = JSON.stringify(inputs);
      // a file picked for a field counts only while some input still names it
      const forFields = picked.filter((entry) => text.includes(entry.path))
        .flatMap((entry) => entry.ids);
      const attach = added.map((file) => file.id);
      if (!attach.length && !forFields.length) return null;
      return { batch, attach, for_fields: forFields };
    },
    keep() { kept = true; },
    discard() {
      closed = true;
      if (!kept && count) api.del(`/api/run-files/${batch}`).catch(() => {});
    },
  };
}
