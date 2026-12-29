import { api, openSocket as connectSocket, upload, streamChat, token } from '../api.js';
import { esc, h, icon, modal, money, statusBadge, toast, fmtTime, fmtDuration, jsonBlock,
         emptyState, confirmAction, filterBox, wireFilter, infoButton, openMenu, makeResizable, actionMenu } from '../ui.js';
import { md } from '../md.js';
import { forgetFiles, linkFiles } from '../file-links.js';
import { currentProjectId, currentProject, ctxQuery } from '../context.js';
import { promptKeys } from '../kv.js';
import { loadCopilot, copilotOn, copilotFeature, copilotSettings, copilotStream, copilotComplete } from '../copilot.js';
import { mountFlowDiagram } from './flow-diagram.js';
import { applyLayout, draftExecutionOrder, droppedDraftItems, pickBestDraft, validateDraft } from './draft-validate.js';
import { fetchTags, mountTagPicker, renderTags, tagDotHtml } from '../tags.js';

// Tag filters (OR logic) for the Sessions and Chats lists: kept across tab
// switches and re-renders so toggling a chip refetches with the repeatable
// tag_ids parameter instead of hiding rows client-side.
let sessionTagFilter = [];
let pchatTagFilter = [];
let genTimer = null;

const tagFilterQuery = (ids) => ids.map((id) => `&tag_ids=${encodeURIComponent(id)}`).join('');

const sameIdSet = (a = [], b = []) => a.length === b.length && a.every((id) => b.includes(id));

// Inspector panel visibility: hidden by default, remembered across visits
// (localStorage, like the sidebar and the scope switcher).
function sideIsOpen() {
  try { return localStorage.getItem('orch_chat_side') === '1'; } catch { return false; }
}
function storeSide(open) {
  try { localStorage.setItem('orch_chat_side', open ? '1' : '0'); } catch { /* ignore */ }
}

const ACTIVE = ['queued', 'running', 'waiting_approval'];

// How much reasoning text the chats display (Settings → Thinking display):
// null = unlimited (the default), 0 = hidden entirely, N = only the newest
// N characters. Display only — full reasoning is always stored server-side.
// Refreshed at every chat mount from GET /api/system.
let thinkingCapChars = null;
async function refreshThinkingCap() {
  try {
    const info = await api.get('/api/system');
    thinkingCapChars = info.thinking_max_chars ?? null;
  } catch { /* keep the previous value; unlimited until known */ }
  return thinkingCapChars;
}
const thinkHidden = () => thinkingCapChars === 0;
const capThink = (text) => {
  if (thinkingCapChars === null || thinkingCapChars === undefined) return text;
  if (thinkingCapChars === 0) return '';
  return text.length > thinkingCapChars ? `…${text.slice(-thinkingCapChars)}` : text;
};

// Turns the helper already reacted to (auto-title / error help / next-step
// chips) — ids are global, so one set serves every pane. Historical turns
// are marked at load so opening an old chat never triggers reactions.
const copilotHooked = new Set();
const MAX_FILES = 500;                       // per turn — the server's limit too
const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;   // per file — the server's limit too
// Raster images only (no SVG: it can carry scripts) — the same set the
// server previews (IMAGE_TYPES in services/turn_files.py).
const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp']);
const isImageName = (name) => IMAGE_EXTS.has(String(name || '').split('.').pop().toLowerCase());
const isImageFile = (file) => {
  const type = (file && file.type) || '';
  return (type.startsWith('image/') && type !== 'image/svg+xml') || isImageName(file && file.name);
};
const fmtBytes = (n) => {
  if (!n) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
};
// Flow-tab grouping: sessions by their own flow_run_id (a child/subflow run
// is its own group — parent_run_id never merges groups). Groups newest first
// by run_started_at, sessions inside a group newest first by updated_at;
// sessions with no run are returned separately so the caller renders them last.
const _ts = (value) => {
  const t = value ? Date.parse(value) : NaN;
  return Number.isNaN(t) ? Number.NEGATIVE_INFINITY : t;
};
export function groupFlowSessions(sessions) {
  const byRun = new Map();
  const ungrouped = [];
  for (const s of sessions || []) {
    if (!s.flow_run_id) { ungrouped.push(s); continue; }
    const group = byRun.get(s.flow_run_id);
    if (group) group.sessions.push(s);
    else byRun.set(s.flow_run_id, { run: s, sessions: [s] });
  }
  const byNewest = (a, b) => _ts(b.updated_at || b.created_at) - _ts(a.updated_at || a.created_at);
  const groups = [...byRun.values()];
  for (const group of groups) group.sessions.sort(byNewest);
  groups.sort((a, b) =>
    _ts(b.run.run_started_at) - _ts(a.run.run_started_at)
    || _ts(b.sessions[0].updated_at || b.sessions[0].created_at)
       - _ts(a.sessions[0].updated_at || a.sessions[0].created_at));
  ungrouped.sort(byNewest);
  return { groups, ungrouped };
}

/** `screenshot-YYYYMMDD-HHMMSS.png`, with `-2`, `-3`, … when taken. */
function screenshotName(mime, taken) {
  const ext = { 'image/jpeg': '.jpg', 'image/webp': '.webp', 'image/gif': '.gif' }[mime] || '.png';
  const d = new Date();
  const pad = (v, n = 2) => String(v).padStart(n, '0');
  const base = `screenshot-${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}`
    + `-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
  let candidate = base + ext, n = 2;
  while (taken.has(candidate)) candidate = `${base}-${n++}${ext}`;
  return candidate;
}
const revokePreview = (item) => {
  if (item && typeof item.previewUrl === 'string' && item.previewUrl.startsWith('blob:'))
    URL.revokeObjectURL(item.previewUrl);
};
/** A raw file as a blob — the token rides in a header, so <img src> cannot. */
async function fetchBlob(url) {
  const headers = token() ? { 'X-App-Token': token() } : {};
  const res = await fetch(url, { headers });
  if (!res.ok) throw new Error(`Could not load the file (HTTP ${res.status})`);
  return res.blob();
}
/** Lightbox for an image: preview, size and Download. */
async function openImageLightbox({ name, size, blobUrl, fetchUrl }) {
  let url = blobUrl, owned = false;
  if (!url) {
    try {
      url = URL.createObjectURL(await fetchBlob(fetchUrl));
      owned = true;
    } catch (err) { toast(err.message || 'Could not load the image', 'err'); return; }
  }
  modal({
    title: name || 'Image',
    body: `<img class="attach-preview-img" src="${esc(url)}" alt="${esc(name || '')}">`
      + (size ? `<p class="tiny faint mt-6 mb-0">${esc(fmtBytes(size))}</p>` : ''),
    actions: [{
      label: 'Download', kind: 'primary',
      onClick: () => {
        const link = document.createElement('a');
        link.href = url; link.download = name || 'image';
        document.body.appendChild(link); link.click(); link.remove();
        return false;   // the preview stays open
      },
    }, { label: 'Close', kind: 'ghost' }],
    onClose: () => { if (owned) URL.revokeObjectURL(url); },
  });
}
// Never worth sending along with a directory (and `.git` is refused by the server).
const SKIPPED_DIRS = /(^|\/)(\.git|node_modules|__pycache__|\.venv)\//;

// --- capabilities helpers ([[KEY]] variables + ingest attachments) ----------

/**
 * The [[KEY]]s a message needs values for: its own and those of the agent's prompts
 * (system prompt, extra context). Review mode binds DIFF, BASE and HEAD itself.
 */
function neededKeys(agent, text) {
  const auto = agent?.capabilities?.review ? ['DIFF', 'BASE', 'HEAD'] : [];
  return promptKeys([text, agent?.system_prompt, agent?.skill_prompt].join('\n'))
    .filter((key) => !auto.includes(key));
}

function varsLabel(pane, state) {
  const input = pane.querySelector('#prompt');
  const keys = neededKeys(state.agent, input ? input.value : '');
  const vars = (state.session && state.session.vars) || {};
  if (!keys.length) return 'vars';
  const bound = keys.filter((key) => key in vars).length;
  return bound === keys.length
    ? `vars ${bound}/${keys.length} ✓` : `vars ${bound}/${keys.length} ⚠`;
}

function syncVarsButton(pane, state) {
  const button = pane.querySelector('#btn-vars');
  if (button) button.textContent = varsLabel(pane, state);
}

/** The uploaded directory a file came with ("" for a single file). */
const dirOf = (path) => (path && path.includes('/') ? path.split('/')[0] : '');

/** One chip per single file and one per directory: {dir, name, count, id, file}. */
function chipItems(files) {
  const out = [];
  const dirs = new Map();
  files.forEach((file) => {
    const dir = dirOf(file.path);
    if (!dir) out.push({ name: file.name, id: file.id, count: 1, file });
    else if (dirs.has(dir)) dirs.get(dir).count += 1;
    else {
      dirs.set(dir, { dir, name: `${dir}/`, count: 1 });
      out.push(dirs.get(dir));
    }
  });
  return out;
}

const chipLabel = (item) => (item.dir
  ? `${item.name} · ${item.count} file${item.count === 1 ? '' : 's'}` : item.name);

function attachChipsHtml(state) {
  const remove = (item) => `<button class="btn small ghost b-0 bg-none p-0 pl-5 fs-11 lh-1" ${item.dir
    ? `data-att-dir="${esc(item.dir)}"` : `data-att-del="${esc(item.id)}"`}
    title="Remove">✕</button>`;
  const pending = (state.pendingAttachments || []).map((item) => `
    <span class="chip attach-chip-img"><img class="attach-thumb pending"
      src="${esc(item.previewUrl)}" alt="">
      <span class="chip-lbl">${esc(item.name)} · uploading…</span></span>`).join('');
  const chips = chipItems(state.attachments).map((item) => {
    if (!item.dir && item.file?.is_image && item.file.previewUrl) {
      return `<span class="chip attach-chip-img"><button class="attach-thumb-btn"
        data-att-preview="${esc(item.id)}" title="Preview ${esc(item.name)}"><img
        class="attach-thumb" src="${esc(item.file.previewUrl)}" alt=""></button>
        <span class="chip-lbl">${esc(item.name)}${item.file.size ? ` · ${esc(fmtBytes(item.file.size))}` : ''}</span>
        ${remove(item)}</span>`;
    }
    return `<span class="chip">${icon(item.dir ? 'folder' : 'attach', 11)}<span class="chip-lbl">${esc(chipLabel(item))}</span>
      ${remove(item)}</span>`;
  }).join('');
  return pending + chips
    + (state.uploading && !state.pendingAttachments?.length
      ? `<span class="chip">uploading… ${state.uploading} left</span>` : '');
}

function renderAttachChips(pane, state) {
  const box = pane.querySelector('#attach-chips');
  if (!box) return;
  box.innerHTML = attachChipsHtml(state);
  box.style.display = state.attachments.length || state.uploading
    || state.pendingAttachments?.length ? '' : 'none';
  for (const button of box.querySelectorAll('[data-att-del], [data-att-dir]')) {
    button.onclick = () => {
      const { attDel, attDir } = button.dataset;
      const dropped = state.attachments.filter((item) => (attDir
        ? dirOf(item.path) === attDir : item.id === attDel));
      dropped.forEach(revokePreview);
      state.attachments = state.attachments.filter((item) => (attDir
        ? dirOf(item.path) !== attDir : item.id !== attDel));
      renderAttachChips(pane, state);
    };
  }
  for (const button of box.querySelectorAll('[data-att-preview]')) {
    button.onclick = () => {
      const item = state.attachments.find((a) => a.id === button.dataset.attPreview);
      if (item) openImageLightbox({ name: item.name, size: item.size, blobUrl: item.previewUrl });
    };
  }
}

/** Stage picked files, or a whole directory, a few requests at a time.
 *  Paste and drag&drop land here too — one upload path, one set of limits.
 *  `opts.successToast` overrides the confirmation (paste says "Screenshot attached"). */
async function attachFiles(pane, state, picked, opts = {}) {
  let wanted = picked.filter((file) => !SKIPPED_DIRS.test(file.webkitRelativePath || ''));
  if (wanted.length < picked.length) {
    toast(`Skipped ${picked.length - wanted.length} file(s) in .git, node_modules, `
      + '__pycache__ or .venv');
  }
  const oversized = wanted.filter((file) => file.size > MAX_UPLOAD_BYTES);
  if (oversized.length) {
    toast(oversized.every(isImageFile) ? 'Image too large (max 20 MB)'
      : 'File too large (max 20 MB)', 'err');
    wanted = wanted.filter((file) => file.size <= MAX_UPLOAD_BYTES);
  }
  if (!wanted.length) return;
  // picking a directory again replaces it
  const again = new Set(wanted.map((file) => dirOf(file.webkitRelativePath)).filter(Boolean));
  const kept = state.attachments.filter((item) => !again.has(dirOf(item.path)));
  const total = kept.length + state.uploading + wanted.length;
  if (total > MAX_FILES) {
    toast(`At most ${MAX_FILES} files per turn — that would be ${total}`, 'err');
    return;
  }
  state.attachments = kept;
  // Images show a thumbnail the moment they arrive — a local blob URL, so
  // the preview does not wait on the upload (or on the server).
  state.pendingAttachments = state.pendingAttachments || [];
  const pendingByFile = new Map();
  for (const file of wanted) {
    if (!isImageFile(file)) continue;
    const entry = { key: `pending-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      name: file.name, size: file.size, is_image: true,
      previewUrl: URL.createObjectURL(file) };
    state.pendingAttachments.push(entry);
    pendingByFile.set(file, entry);
  }
  state.uploading += wanted.length;
  renderAttachChips(pane, state);
  const queue = [...wanted];
  const failed = [];
  const worker = async () => {
    for (let file = queue.shift(); file; file = queue.shift()) {
      const pending = pendingByFile.get(file);
      try {
        const staged = await upload(`/api/sessions/${state.sessionId}/uploads`, file,
          file.webkitRelativePath ? { path: file.webkitRelativePath } : {});
        state.attachments.push({ id: staged.id, name: staged.name, path: staged.path,
          size: staged.size ?? file.size, is_image: isImageName(staged.name),
          previewUrl: pending?.previewUrl });
      } catch (err) {
        failed.push(`${file.name}: ${err.message || err}`);
        if (pending) URL.revokeObjectURL(pending.previewUrl);
      }
      if (pending) state.pendingAttachments = state.pendingAttachments.filter((p) => p !== pending);
      state.uploading -= 1;
      renderAttachChips(pane, state);
    }
  };
  await Promise.all([worker(), worker(), worker(), worker()]);
  state.attachments.sort((a, b) => (a.path || a.name).localeCompare(b.path || b.name));
  renderAttachChips(pane, state);
  if (failed.length) {
    toast(`${failed.length} file(s) not attached — ${failed[0]}`, 'err');
  } else if (opts.successToast) {
    toast(opts.successToast, 'ok');
  } else {
    toast(wanted.length === 1 ? 'Attachment added' : `${wanted.length} files added`, 'ok');
  }
}

function openVarsModal(state, syncVars) {
  const promptEl = document.getElementById('prompt');
  const text = promptEl ? promptEl.value : '';
  const keys = neededKeys(state.agent, text);
  const typed = promptKeys(text);
  const stored = { ...(state.session.vars || {}) };
  const union = [...new Set([...keys, ...Object.keys(stored)])];
  const note = (key) => {
    if (!keys.includes(key)) return 'not in the prompt';
    return typed.includes(key) ? '' : 'in the agent’s prompts';
  };
  const rows = union.map((key) => `
    <label class="field"><span class="lbl">[[${esc(key)}]]${note(key) ? ` <span class="dim">— ${note(key)}</span>` : ''}</span>
      <input data-var-key="${esc(key)}" value="${esc(stored[key] === undefined ? '' : stored[key])}"></label>`).join('');
  const body = `
    ${rows || '<p class="hint">No variables yet — type <span class="mono">[[KEY]]</span> into the prompt or add one below.</p>'}
    <div class="row gap-6 items-end">
      <label class="field flex1"><span class="lbl">new key</span>
        <input id="var-new-key" placeholder="KEY" autocomplete="off"></label>
      <label class="field flex1"><span class="lbl">value</span>
        <input id="var-new-value" placeholder="value" autocomplete="off"></label>
    </div>
    <p class="hint">Values bind when the turn is queued — an unbound
      <span class="mono">[[KEY]]</span> refuses to send.</p>`;
  modal({
    title: 'Session variables',
    body,
    actions: [
      { label: 'Close', kind: 'ghost' },
      {
        label: 'Save', kind: 'primary',
        onClick: async (overlay) => {
          const next = {};
          for (const input of overlay.querySelectorAll('[data-var-key]')) {
            const key = input.dataset.varKey.trim();
            if (key) next[key] = input.value;
          }
          const newKey = overlay.querySelector('#var-new-key').value.trim();
          if (newKey) {
            if (!/^[\p{L}\p{N}_]+$/u.test(newKey)) {
              throw new Error('Keys use letters, digits and underscores only');
            }
            next[newKey] = overlay.querySelector('#var-new-value').value;
          }
          const result = await api.patch(`/api/sessions/${state.sessionId}/vars`, { vars: next });
          state.session.vars = result.vars || {};
          syncVars();
          toast('Variables saved', 'ok');
        },
      },
    ],
  });
}

/** Attachment chips under a sent prompt (the runner hints the same files).
 *  Images get a thumbnail placeholder; `hydrateAttachmentThumbs` (inside the
 *  view) fills it in — a queued turn's file is still staged, a delivered
 *  one lives in the turn's directories, and both need an authed fetch. */
function attachChipsForTurn(turn) {
  const files = (turn.artifacts || []).filter((item) => item.kind === 'attachment')
    .map((item) => {
      const meta = item.meta || {};
      const name = meta.name || 'file';
      return { name, path: meta.subdir ? `${meta.subdir}/${name}` : name,
        is_image: meta.is_image ?? isImageName(name), size: meta.size,
        artifactPath: item.path || '', copiedTo: meta.copied_to || '' };
    });
  if (!files.length) return '';
  return `<div class="row gap-5 flex-wrap mt-5">${chipItems(files).map((item) => {
    if (!item.dir && item.file?.is_image) {
      // Before delivery the file is staged (served by the uploads endpoint);
      // after `deliver_attachments` it lives in the turn's directories.
      const staged = !item.file.copiedTo && !!item.file.artifactPath;
      return `<span class="chip attach-chip-img"><img class="attach-thumb" data-att-thumb
        data-name="${esc(item.file.name)}" data-size="${item.file.size || ''}"
        data-path="${esc(item.file.copiedTo || item.file.artifactPath)}"
        data-upload-id="${staged ? esc(item.file.artifactPath.split('/').pop()) : ''}" alt="">
        <span class="chip-lbl">${esc(item.file.name)}${item.file.size ? ` · ${esc(fmtBytes(item.file.size))}` : ''}</span></span>`;
    }
    return `<span class="chip">${icon(item.dir ? 'folder' : 'attach', 11)}<span class="chip-lbl">${esc(chipLabel(item))}</span></span>`;
  }).join('')}</div>`;
}

/** Files from a drop: directories are walked with `webkitGetAsEntry` when the
 *  browser offers it (keeping their structure), otherwise plain files. */
async function collectDroppedFiles(dataTransfer) {
  const items = dataTransfer.items ? [...dataTransfer.items] : [];
  if (items.some((item) => typeof item.webkitGetAsEntry === 'function')) {
    const entries = items.map((item) => item.webkitGetAsEntry()).filter(Boolean);
    if (entries.length) {
      const files = [];
      const walk = async (entry, prefix) => {
        if (entry.isFile) {
          const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
          try {
            Object.defineProperty(file, 'webkitRelativePath',
              { value: prefix + entry.name, configurable: true });
          } catch { /* a bare file uploads as one file, structure lost */ }
          files.push(file);
        } else if (entry.isDirectory) {
          const reader = entry.createReader();
          let batch;
          do {
            batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
            for (const child of batch) await walk(child, prefix + entry.name + '/');
          } while (batch.length);
        }
      };
      for (const entry of entries) await walk(entry, '');
      return files;
    }
  }
  return [...(dataTransfer.files || [])];
}

/** Review verdict + extractor artifacts, under the agent's answer. */
function structuredArtifactsHtml(turn) {
  const items = turn.artifacts || [];
  const verdictHtml = items.filter((item) => item.kind === 'review_verdict').map((item) => {
    const meta = item.meta || {};
    const ok = meta.verdict === 'approve';
    const issues = (meta.issues || []).map((issue) => `<li>${esc(issue)}</li>`).join('');
    return `<details class="tiny mt-5">
      <summary><span class="badge dot ${ok ? 'ok' : 'err'}">${esc(meta.verdict || 'verdict')}</span>
        <span class="faint">${esc((meta.summary || '').slice(0, 140))}</span></summary>
      ${meta.summary ? `<div class="mt-4">${esc(meta.summary)}</div>` : ''}
      ${issues ? `<ul class="mt-4 mb-0 ml-16">${issues}</ul>` : ''}
      ${meta.base ? `<div class="faint">base ${esc(meta.base)}</div>` : ''}
    </details>`;
  }).join('');
  const extractHtml = items.filter((item) => item.kind === 'extract').map((item) => {
    const meta = item.meta || {};
    const errors = (meta.errors || []).map((error) => `<li>${esc(error)}</li>`).join('');
    return `<details class="tiny mt-5">
      <summary>${icon('search', 11)} extracted → session variables
        <span class="faint">${esc((meta.fields || []).join(', '))}</span></summary>
      ${errors ? `<ul class="mt-4 mb-0 ml-16">${errors}</ul>`
        : '<div class="faint">merged into the session map — bind them as [[KEY]] in the next turn.</div>'}
    </details>`;
  }).join('');
  return verdictHtml + extractHtml;
}

export async function chatView(args, ctx) {
  if (genTimer) { clearInterval(genTimer); genTimer = null; }
  // The Chats tab (provider conversations) lives under this same route:
  // #/sessions/chats[/<chat-id>] — the leading "chats" segment is the mode,
  // never a session id.
  const chatsRoute = args[0] === 'chats';
  const providerChatId = chatsRoute ? (args[1] || null) : null;
  const sessionId = chatsRoute ? null : (args[0] || null);
  let originEarly = localStorage.getItem('orch_chat_origin') || 'chat';
  if (originEarly === 'all') originEarly = 'chat';
  // A deep link to a session (#/sessions/<id>) must open that session even
  // when the last-visited tab was Chats — otherwise the id is swallowed.
  if (sessionId && originEarly === 'chats') originEarly = 'chat';
  const pcMode = chatsRoute || originEarly === 'chats';
  ctx.setChrome('Sessions', `<button class="btn small ghost" id="chat-list-toggle" aria-controls="chat-list"
    aria-expanded="true">${icon('list', 14)} History</button>
    <button class="btn primary" id="new-session">${pcMode ? '+ New chat' : '+ New session'}</button>`,
    infoButton(`A <b>session</b> is one conversation with one agent. The <b>Sessions</b> tab lists plain chats you started from here; <b>Flow Sessions</b> lists the sessions flow runs create — one per agent node, named after the run. The search box looks inside transcripts, not just titles. New chats are created in the project picked in the top-right switcher, or as global chats when none is picked. <b>Select</b> marks several sessions for deletion. <b>Draft flow</b> in the composer makes the agent propose a whole flow from this conversation — for this project or for the global library — which you save from the draft card in the transcript. The <b>Chats</b> tab lists conversations with a bare model of a <b>provider</b> (Ollama or OpenAI-compatible, managed under Providers) — no agent involved.`));
  ctx.flush(true);

  // Two kinds of sessions: plain chats (Sessions) and the ones a flow run
  // creates (Flow Sessions). "All" lived here before the split — it maps to
  // the plain tab now.
  let origin = localStorage.getItem('orch_chat_origin') || 'chat';
  if (origin === 'all') origin = 'chat';
  if (chatsRoute) origin = 'chats';
  if (sessionId && origin === 'chats') origin = 'chat';
  const projectId = currentProjectId();
  const [agents, sessions, projects, providerChats, modelProviders] = await Promise.all([
    api.get('/api/agents'),
    pcMode ? Promise.resolve([]) : api.get(`/api/sessions?origin=${origin}&${ctxQuery()}&limit=150${tagFilterQuery(sessionTagFilter)}`),
    api.get('/api/projects'),
    pcMode ? api.get(`/api/provider-chats?${ctxQuery()}&limit=150${tagFilterQuery(pchatTagFilter)}`) : Promise.resolve([]),
    api.get('/api/model-providers'),
    refreshThinkingCap(),
    loadCopilot(),
  ]);
  if (ctx.stale) return;
  const agentsById = Object.fromEntries(agents.map((a) => [a.id, a]));

  ctx.view.innerHTML = `<div class="chat">
    <div class="chat-list" id="chat-list"></div>
    <div class="chat-pane" id="chat-pane"></div>
    <aside class="chat-side closed" id="chat-side" aria-label="Conversation context"></aside>
  </div>`;

  const listEl = ctx.view.querySelector('#chat-list');
  const paneEl = ctx.view.querySelector('#chat-pane');
  const historyToggle = document.getElementById('chat-list-toggle');
  const showHistory = (show) => {
    listEl.hidden = !show;
    historyToggle.setAttribute('aria-expanded', String(show));
  };
  showHistory(!(sessionId || providerChatId) || ctx.view.clientWidth >= 760);
  historyToggle.onclick = () => showHistory(listEl.hidden);

  const tab = (value, label) => `<button class="${origin === value ? 'on' : ''}" data-origin="${value}">${label}</button>`;
  // One session row — shared by the flat (chat) list and the run groups
  // (flow tab), so pick/select, filter and paintGenerating see the same shape.
  const sessionItemHtml = (s) => {
    const agent = agentsById[s.agent_id] || {};
    return `<div class="item${s.id === sessionId ? ' active' : ''}${s.generating ? ' is-generating' : ''}" data-session="${s.id}"
        data-filter-name="${esc(s.title || 'Chat')}">
      <input type="checkbox" class="pick" tabindex="-1" aria-label="Select this session">
      <b><span class="gen-dot" title="Generating…"></span><span class="chat-item-ico">${agent.emoji ? esc(agent.emoji) : icon('chat', 13)}</span><span class="chat-item-title">${esc(s.title || 'Chat')}</span></b>
      <small>${esc(agent.name || '?')} · ${fmtTime(s.last_activity_at || s.created_at)}</small>
      ${s.tags?.length ? `<div class="item-tags">${renderTags(s.tags)}</div>` : ''}
    </div>`;
  };
  // Flow tab only: group sessions by their own flow_run_id (backend order is
  // kept — groups newest first, sessions newest first, no-run sessions last).
  // Child/subflow runs are separate groups; parent_run_id is informational.
  const flowSessionsHtml = () => {
    if (!sessions.length) return `<div class="empty tiny p-20">no sessions here</div>`;
    const { groups, ungrouped } = groupFlowSessions(sessions);
    const header = (group) => {
      const first = group.sessions[0] || {};
      const count = group.sessions.length;
      return `<div class="run-group-head" data-run-toggle="${esc(group.run.flow_run_id)}"
          data-flow-run-id="${esc(group.run.flow_run_id)}" role="button" aria-expanded="true"
          title="Collapse / expand this run">
        <span class="run-group-chevron">${icon('chevronDown', 12)}</span>
        <a class="run-group-link" href="#/runs/${esc(group.run.flow_run_id)}"
          title="Open this run">${esc(first.flow_name || 'Run')}</a>
        ${first.run_status ? statusBadge(first.run_status) : ''}
        ${first.parent_run_id ? '<span class="chip tiny" title="Child (subflow) run">subflow</span>' : ''}
        <small class="run-group-time">${fmtTime(first.run_started_at)}</small>
        <span class="run-group-count">${count} session${count === 1 ? '' : 's'}</span>
      </div>`;
    };
    let html = '';
    groups.forEach((group) => {
      html += `<div class="run-group" data-run-group="${esc(group.run.flow_run_id)}">`
        + header(group)
        + `<div class="run-group-body">${group.sessions.map(sessionItemHtml).join('')}</div></div>`;
    });
    if (ungrouped.length) {
      html += `<div class="run-group run-group-ungrouped" data-run-group="">`
        + `<div class="run-group-head run-group-ungrouped-head"><span class="run-group-chevron"></span>`
        + `<span>No run</span><span class="run-group-count">${ungrouped.length} session${ungrouped.length === 1 ? '' : 's'}</span></div>`
        + `<div class="run-group-body">${ungrouped.map(sessionItemHtml).join('')}</div></div>`;
    }
    return html;
  };
  listEl.innerHTML = `<div class="tabs">${tab('chat', 'Sessions')}${tab('flow', 'Flow Sessions')}${tab('chats', 'Chats')}</div>
    <div class="pt-8 px-10 pb-2">
      <span class="tiny faint">${pcMode ? (projectId ? 'model chats of this project' : 'model chats without a project') : (projectId ? 'sessions of this project' : 'chats without a project')}</span></div>
    ${pcMode ? (providerChats.length ? filterBox('provider-chats') : '') : `<div class="pt-6 px-10 pb-8">
      <input type="search" id="chat-search" placeholder="Search transcripts…" autocomplete="off">
    </div>
    ${sessions.length ? filterBox('sessions') : ''}`}
    <div class="tag-filter-bar pt-4 px-10 pb-6"></div>
    ${pcMode ? `<div class="pick-bar" id="pick-bar" ${providerChats.length ? '' : 'hidden'}>
      <button class="btn small ghost" id="pick-toggle" title="Pick several model chats to delete">Select</button>
      <span class="right" id="pick-actions" hidden>
        <button class="btn small ghost" id="pick-all" title="Every chat listed (the filter applies)">All</button>
        <button class="btn small danger" id="pick-delete" disabled>Delete (0)</button>
      </span>
    </div>` : `<div class="pick-bar" id="pick-bar" ${sessions.length ? '' : 'hidden'}>
      <button class="btn small ghost" id="pick-toggle" title="Pick several sessions to delete">Select</button>
      <span class="right" id="pick-actions" hidden>
        <button class="btn small ghost" id="pick-all" title="Every session listed (the filter applies)">All</button>
        <button class="btn small danger" id="pick-delete" disabled>Delete (0)</button>
      </span>
    </div>
    <div id="chat-search-hits"></div>`}
    <div id="session-items">` +
    (pcMode
      ? (providerChats.length ? providerChats.map((c) => `<div class="item${c.id === providerChatId ? ' active' : ''}${c.generating ? ' is-generating' : ''}" data-pchat="${c.id}"
        data-filter-name="${esc(c.title || 'Chat')}">
      <input type="checkbox" class="pick" tabindex="-1" aria-label="Select this model chat">
      <b><span class="gen-dot" title="Generating…"></span><span class="chat-item-ico">${icon('chat', 13)}</span><span class="chat-item-title">${esc(c.title || 'Chat')}</span></b>
      <small>${esc(c.provider_name || '?')} · ${esc(c.model || '?')} · ${fmtTime(c.updated_at || c.created_at)}</small>
      ${c.tags?.length ? `<div class="item-tags">${renderTags(c.tags)}</div>` : ''}
    </div>`).join('') : `<div class="empty tiny p-20">no model chats here</div>`)
      : (origin === 'flow' ? flowSessionsHtml()
        : (sessions.length ? sessions.map(sessionItemHtml).join('')
          : `<div class="empty tiny p-20">no sessions here</div>`))) + `</div>`;

  // The session/chat list is a grab-and-drag resizable side panel: drag its
  // right edge to widen/narrow it to whatever the names need. Must come
  // AFTER the innerHTML above — that assignment replaces the list's children
  // and would wipe a handle added before it.
  makeResizable(listEl, { storageKey: 'orch_chat_list_w', min: 200, max: 560 });

  // Live "generating" dots: the list payloads flag the rows that are
  // mid-reply; while this list is open, re-check quietly every few seconds
  // — class toggles only, no re-render, so scroll and selection survive.
  // (Polling unconditionally, not only while something generated at first
  // render: a reply that starts in another tab after the list painted
  // must still light its dot.)
  const paintGenerating = (rows) => {
    const live = new Set(rows.filter((r) => r.generating).map((r) => r.id));
    listEl.querySelectorAll(pcMode ? '[data-pchat]' : '[data-session]').forEach((el) => {
      el.classList.toggle('is-generating',
        live.has(el.dataset.pchat || el.dataset.session));
    });
    return live.size > 0;
  };
  paintGenerating(pcMode ? providerChats : sessions);
  genTimer = setInterval(async () => {
    if (ctx.stale) { clearInterval(genTimer); genTimer = null; return; }
    try {
      const rows = pcMode
        ? await api.get(`/api/provider-chats?${ctxQuery()}&limit=150${tagFilterQuery(pchatTagFilter)}`)
        : await api.get(`/api/sessions?origin=${origin}&${ctxQuery()}&limit=150${tagFilterQuery(sessionTagFilter)}`);
      paintGenerating(rows);
    } catch { /* the next tick retries */ }
  }, 3000);

  // Full-text search over the transcripts (prompt + answer of every turn).
  // Typing narrows the list below to matching turns; clearing it brings the
  // session list back. Debounced — one request per pause, not per keystroke.
  const searchIn = listEl.querySelector('#chat-search');
  const hitsEl = listEl.querySelector('#chat-search-hits');
  const itemsEl = listEl.querySelector('#session-items');
  let searchTimer = null;
  if (searchIn) {
    searchIn.addEventListener('input', () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(async () => {
        const q = searchIn.value.trim();
        // the name filter and "Select" work on the list, which the hits replace
        const nameFilter = listEl.querySelector('.list-filter');
        if (nameFilter) nameFilter.hidden = Boolean(q);
        pickBar.hidden = Boolean(q) || !sessions.length;
        if (!q) {
          hitsEl.innerHTML = '';
          itemsEl.style.display = '';
          return;
        }
        try {
          const rows = await api.get(`/api/search?q=${encodeURIComponent(q)}&limit=30`);
          if (ctx.stale) return;
          itemsEl.style.display = 'none';
          hitsEl.innerHTML = rows.length ? rows.map((r) => `
            <div class="item" data-hit-session="${esc(r.session_id)}">
              <b>${esc(r.session_title || 'Chat')}</b>
              <small>${esc(r.snippet || '')}</small>
            </div>`).join('')
            : `<div class="empty tiny p-16">nothing matches “${esc(q)}”</div>`;
          hitsEl.querySelectorAll('[data-hit-session]').forEach((item) => {
            item.onclick = () => ctx.navigate(`#/sessions/${item.dataset.hitSession}`);
          });
        } catch (err) {
          toast(err.message || 'Search failed', 'err');
        }
      }, 300);
    });
  }

  listEl.querySelectorAll('[data-origin]').forEach((btn) => {
    btn.onclick = () => {
      localStorage.setItem('orch_chat_origin', btn.dataset.origin);
      // The Chats tab rides the chats route segment; the other tabs keep the
      // open session (unless we arrived from a provider chat).
      if (btn.dataset.origin === 'chats') chatView(['chats'], ctx);
      else chatView(chatsRoute ? [] : args, ctx);
    };
  });
  // Run groups are collapsible — pure client state (a class on the group),
  // so collapsing never reorders or refetches the backend list. Clicking the
  // run link navigates instead of toggling.
  listEl.querySelectorAll('[data-run-toggle]').forEach((head) => {
    head.onclick = (event) => {
      if (event.target.closest('a')) return;
      const group = head.closest('[data-run-group]');
      if (!group) return;
      const collapsed = group.classList.toggle('collapsed');
      head.setAttribute('aria-expanded', String(!collapsed));
    };
  });
  // The name filter hides rows one by one; hide a run group whose rows are
  // all filtered out, and show it again when a row matches.
  const pruneRunGroups = () => {
    if (origin !== 'flow') return;
    listEl.querySelectorAll('[data-run-group]').forEach((group) => {
      const rowsInGroup = [...group.querySelectorAll('[data-session]')];
      group.hidden = rowsInGroup.length > 0 && rowsInGroup.every((row) => row.hidden);
    });
  };
  const refilter = pcMode ? null : wireFilter(listEl, 'sessions', pruneRunGroups);

  // Tag filter: refetch server-side with the repeatable tag_ids parameter
  // (OR), so matches beyond the current page are found too. A failed or
  // empty tag load leaves the list alone.
  const wireChatTagFilter = async () => {
    const bar = listEl.querySelector('.tag-filter-bar');
    if (!bar) return;
    let tags = [];
    try { tags = await fetchTags(); } catch { return; }
    if (!bar.isConnected || !Array.isArray(tags) || !tags.length) {
      bar.hidden = true;
      return;
    }
    const paint = (current) => {
      bar.innerHTML = `<span class="tiny faint">Tags</span>`
        + tags.map((t) => `<button type="button" class="chip tag-filter-chip${current.includes(t.id) ? ' on' : ''}" `
          + `data-tag-filter-id="${esc(t.id)}" aria-pressed="${current.includes(t.id)}" `
          + `title="Show only items with this tag">${tagDotHtml(t)}<span class="chip-lbl">${esc(t.name)}</span></button>`).join('')
        + (current.length ? `<button type="button" class="btn small ghost" data-tag-filter-clear>Clear</button>` : '');
      bar.querySelectorAll('[data-tag-filter-id]').forEach((btn) => {
        btn.onclick = () => {
          const id = btn.dataset.tagFilterId;
          const next = current.includes(id) ? current.filter((x) => x !== id) : [...current, id];
          if (pcMode) pchatTagFilter = next; else sessionTagFilter = next;
          chatView(args, ctx);
        };
      });
      const clear = bar.querySelector('[data-tag-filter-clear]');
      if (clear) clear.onclick = () => {
        if (pcMode) pchatTagFilter = []; else sessionTagFilter = [];
        chatView(args, ctx);
      };
    };
    paint(pcMode ? pchatTagFilter : sessionTagFilter);
  };
  wireChatTagFilter();

  if (pcMode) {
    await providerChatsMode(listEl, paneEl, { providerChats, providerChatId, modelProviders, ctx });
    return;
  }

  // Multi-select: in "Select" mode a click picks a row instead of opening it,
  // Shift+click picks the whole range from the previous pick.
  const pickBar = listEl.querySelector('#pick-bar');
  const picked = new Set();
  let picking = false;
  let anchor = null;
  const rows = () => [...itemsEl.querySelectorAll('[data-session]')];
  const syncPicks = () => {
    rows().forEach((row) => {
      const on = picked.has(row.dataset.session);
      row.classList.toggle('picked', on);
      row.querySelector('.pick').checked = on;
    });
    const button = listEl.querySelector('#pick-delete');
    button.textContent = `Delete (${picked.size})`;
    button.disabled = !picked.size;
  };
  const setPicking = (on) => {
    picking = on;
    anchor = null;
    if (!on) picked.clear();
    listEl.classList.toggle('picking', on);
    listEl.querySelector('#pick-toggle').textContent = on ? 'Cancel' : 'Select';
    listEl.querySelector('#pick-actions').hidden = !on;
    syncPicks();
  };
  listEl.querySelector('#pick-toggle').onclick = () => setPicking(!picking);
  listEl.querySelector('#pick-all').onclick = () => {
    rows().filter((row) => !row.hidden).forEach((row) => picked.add(row.dataset.session));
    syncPicks();
  };
  rows().forEach((item) => {
    item.onclick = (event) => {
      const id = item.dataset.session;
      if (!picking) {
        ctx.navigate(`#/sessions/${id}`);
        return;
      }
      const listed = rows().filter((row) => !row.hidden);
      const from = listed.findIndex((row) => row.dataset.session === anchor);
      if (event.shiftKey && from >= 0) {
        const to = listed.indexOf(item);
        listed.slice(Math.min(from, to), Math.max(from, to) + 1)
          .forEach((row) => picked.add(row.dataset.session));
      } else if (picked.has(id)) {
        picked.delete(id);
      } else {
        picked.add(id);
      }
      anchor = id;
      syncPicks();
    };
  });
  listEl.querySelector('#pick-delete').onclick = async () => {
    const ids = [...picked];
    const unseen = rows().filter((row) => row.hidden && picked.has(row.dataset.session)).length;
    if (!await confirmAction(`Delete ${ids.length} session(s) together with their transcripts? `
      + (unseen ? `${unseen} of them are hidden by the filter. ` : '')
      + 'Turns still running are stopped.', 'Delete')) return;
    let result;
    try {
      result = await api.post('/api/sessions/bulk-delete', { ids });
    } catch (err) {
      toast(err.message || 'Could not delete the sessions', 'err');
      return;
    }
    toast(`Deleted ${result.deleted} session(s)`, 'ok');
    if (ids.includes(sessionId)) {
      ctx.navigate('#/sessions');
      return;
    }
    // only the list changes: the open chat (and what is typed in it) stays put
    rows().filter((row) => picked.has(row.dataset.session)).forEach((row) => row.remove());
    setPicking(false);
    refilter?.();
    if (!rows().length) {
      itemsEl.innerHTML = '<div class="empty tiny p-20">no sessions here</div>';
      pickBar.hidden = true;
    }
  };

  document.getElementById('new-session').onclick = () => newSessionModal(agents, ctx);

  if (!sessionId) {
    paneEl.innerHTML = emptyState('Pick a session',
      projectId
        ? 'A session created here belongs to the project and starts in its working directory.'
        : 'A global chat works without a project — point the agent at a directory yourself.');
    return;
  }

  const approvals = new Map();      // turn_id -> [approval requests]
  const state = {
    sessionId, session: null, agent: null, turns: [], events: new Map(),
    sockets: new Map(), pendingRender: new Set(), approvals: new Map(),
    attachments: [],   // staged uploads (ingest), sent with the next turn
    pendingAttachments: [],  // image thumbnails shown while their upload runs
    uploading: 0,      // files still on their way
    sending: false,
    draftMode: false,       // "Draft flow" composer toggle (persisted per session)
    draftScope: null,       // target scope: "project" | "global" (defaulted on load)
    draftProjectId: null,   // chosen project when scope is "project" (any project)
    draftCatalog: null,     // {agents, commands, flows} id -> name, for draft cards
    draftPrompts: null,     // predefined Draft-flow prompts cache for the picker
    draftCards: new Map(),  // card uid -> parsed draft JSON
    savedDrafts: new Map(), // card uid -> created flow id
    appliedDrafts: new Map(), // card uid -> {agents,commands,maps,warnings} from apply
    draftOverrides: new Map(), // card uid -> user-"Tidied" draft JSON (transforms)
    draftLayouts: new Map(),   // card uid -> {positions, strategy, metrics} for the preview + save
    draftUndo: new Map(),      // card uid -> previous draft before a "Tidy" transform
    draftRepairRounds: new Map(), // card uid -> repair rounds already sent (max 3)
    sideOpen: sideIsOpen(),    // Inspector panel visibility (hidden unless remembered open)
    convMapNote: '',           // last outcome of "map from conversation" (panel)
    queueTimer: null,  // see watchQueue()
    branches: [],           // branch summaries of this session (the switcher)
    collapsed: new Set(),   // turn ids collapsed to a one-line preview
    searchQuery: '',        // transcript filter over prompt + reply text
    pinnedOnly: false,      // transcript filter: pinned turns only
  };

  // --- draft-flow mode (composer toggle; persisted per session) -------------

  const draftKey = `orch_flowdraft_${sessionId}`;
  try {
    const saved = JSON.parse(localStorage.getItem(draftKey) || 'null');
    if (saved) { state.draftMode = !!saved.on; state.draftScope = saved.scope || null; state.draftProjectId = saved.projectId || null; }
  } catch { /* storage unavailable — the toggle simply starts off */ }
  function persistDraftMode() {
    try {
      localStorage.setItem(draftKey,
        JSON.stringify({ on: state.draftMode, scope: state.draftScope, projectId: state.draftProjectId }));
    } catch { /* storage unavailable: the toggle lasts for this visit only */ }
  }
  function draftHintText() {
    const counts = state.draftCounts && state.draftCounts[state.draftScope];
    const label = state.draftScope === 'project'
      ? ((projects || []).find((p) => p.id === state.draftProjectId)?.name || 'Project')
      : 'Global';
    if (counts && !counts.agents && !counts.commands) {
      return `Draft flow · ${label}: the catalog is empty — add an agent or command there first, or switch scope.`;
    }
    return counts
      ? `Draft flow · ${label}: ${counts.agents} agents, ${counts.commands} commands in the catalog. Describe the goal — the reply becomes a draft card to save.`
      : 'Draft flow is on: describe the goal — the agent replies with a flow draft to save.';
  }

  // --- predefined Draft-flow prompts (the Prompts library) -------------------
  // The picker scope follows the draft target: project drafts get that
  // project's prompts plus the global library, global drafts get the session
  // project's prompts (or global-only from a global chat).
  function draftPromptsProjectId() {
    if (state.draftScope === 'project' && state.draftProjectId) return state.draftProjectId;
    return state.session?.project_id || null;
  }

  async function loadDraftPrompts(force = false) {
    const pid = draftPromptsProjectId();
    const key = pid || 'global';
    if (!force && state.draftPrompts && state.draftPromptsKey === key) return state.draftPrompts;
    try {
      const items = await api.get(`/api/chat-prompts?project_id=${encodeURIComponent(key)}`);
      state.draftPrompts = items || [];
      state.draftPromptsKey = key;
    } catch { state.draftPrompts = []; state.draftPromptsKey = key; }
    return state.draftPrompts;
  }

  function insertPromptText(text) {
    const ta = paneEl.querySelector('#prompt');
    if (!ta) return;
    const start = ta.selectionStart ?? ta.value.length;
    const end = ta.selectionEnd ?? start;
    const before = ta.value.slice(0, start);
    const pad = before && !/\s$/.test(before) ? '\n\n' : (before && !before.endsWith('\n') ? '\n' : '');
    ta.value = before + pad + text + ta.value.slice(end);
    const caret = (before + pad + text).length;
    ta.focus();
    ta.setSelectionRange(caret, caret);
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    toast('Prompt inserted — edit it, add your specifics, then Send', 'ok');
  }

  async function openDraftPromptsMenu(btn) {
    const items = await loadDraftPrompts();
    const pid = draftPromptsProjectId();
    const mine = pid ? items.filter((p) => p.project_id === pid) : [];
    const global = items.filter((p) => !p.project_id);
    const entries = [];
    const group = (label, list) => {
      if (!list.length) return;
      entries.push({ header: label });
      list.forEach((p) => entries.push({
        label: p.name, onClick: () => insertPromptText(p.body),
      }));
    };
    group('This project', mine);
    group('Global', global);
    if (!entries.length) {
      entries.push({ label: 'No prompts yet — manage them in the Prompts tab', disabled: true });
    }
    const rect = btn.getBoundingClientRect();
    openMenu(rect.left, rect.bottom + 4, entries);
  }

  function draftScopeLabel() {
    return state.draftScope === 'project'
      ? ((projects || []).find((p) => p.id === state.draftProjectId)?.name || 'Project')
      : 'Global';
  }

  async function loadDraftCatalog(force = false) {
    const catalogKey = `${state.draftScope || 'global'}:${state.draftProjectId || ''}`;
    if (!force && state.draftCatalog && state.draftCatalogKey === catalogKey) return;
    if (state.draftCatalogLoading) return;
    state.draftCatalogLoading = true;
    const maps = { agents: {}, commands: {}, flows: {}, sharedMaps: [] };
    const counts = { global: null, project: null };
    try {
      const scopes = ['global'];
      if (state.draftScope === 'project' && state.draftProjectId) scopes.push('project');
      for (const scope of scopes) {
        const query = scope === 'project'
          ? `?scope=project&project_id=${encodeURIComponent(state.draftProjectId)}`
          : '?scope=global';
        const cat = await api.get(`/api/flow-draft/catalog${query}`);
        for (const a of cat.agents || []) maps.agents[a.id] = a.name;
        for (const c of cat.commands || []) maps.commands[c.id] = c.name;
        for (const f of cat.flows || []) maps.flows[f.id] = f.name;
        for (const m of cat.maps || []) maps.sharedMaps.push(m.key);
        counts[scope] = { agents: (cat.agents || []).length,
                          commands: (cat.commands || []).length,
                          flows: (cat.flows || []).length };
      }
      state.draftCatalog = maps;
      state.draftCatalogKey = catalogKey;
      state.draftCounts = counts;
      const hintEl = paneEl.querySelector('#composer-hint');
      if (hintEl && state.draftMode) hintEl.textContent = draftHintText();
    } catch { state.draftCatalog = maps; }
    finally { state.draftCatalogLoading = false; }
  }

  async function load({ keepScroll = false } = {}) {
    const data = await api.get(`/api/sessions/${sessionId}`);
    if (ctx.stale) return;
    await loadApprovals();
    if (ctx.stale) return;
    state.session = data.session;
    state.agent = data.agent || {};
    state.turns = data.turns || [];
    state.turns.forEach((t) => {
      if (!ACTIVE.includes(t.status)) copilotHooked.add(t.id);
    });
    state.branches = data.branches || [];
    // The draft target defaults to the session's own scope (global chat ->
    // Global library; project chat -> that project); the composer dropdown
    // can repoint it to any other project.
    if (!state.draftScope) {
      state.draftScope = state.session.project_id ? 'project' : 'global';
    }
    if (state.draftScope === 'project') {
      const known = (projects || []).some((p) => p.id === state.draftProjectId);
      if (!known) state.draftProjectId = state.session.project_id || null;
      if (!state.draftProjectId) state.draftScope = 'global';
    }
    void loadDraftCatalog();   // resolves names on draft cards, if any
    renderPane({ keepScroll });
  }

  function renderPane({ keepScroll = false } = {}) {
    const scrollTop = paneEl.querySelector('.transcript')?.scrollTop || 0;
    const nearBottom = isNearBottom();
    const agent = state.agent;
    const session = state.session;
    const caps = (agent && agent.capabilities) || {};
    // Without "Attachments" the composer has no file fields — drop anything
    // staged while the agent still had it, so Send cannot send attachment_ids.
    if (!caps.ingest) {
      state.attachments.forEach(revokePreview);
      state.attachments = [];
      (state.pendingAttachments || []).forEach(revokePreview);
      state.pendingAttachments = [];
    }
    // A redraw (a turn finished or was stopped, a setting toggled) must not eat
    // the message being typed.
    const before = paneEl.querySelector('#prompt');
    const draft = before && { value: before.value, start: before.selectionStart,
                              end: before.selectionEnd };

    paneEl.innerHTML = `
      <div class="chat-head">
        <div class="chat-head-ico">${agent.emoji ? esc(agent.emoji) : icon('agent', 18)}</div>
        <div class="flex1">
          <b id="sess-title" class="fs-13">${esc(session.title || 'Chat')}</b>
          <button class="btn small" id="sess-edit" title="Rename this session">Edit</button>
          <div class="tiny faint">
            ${esc(agent.name || '')} · ${esc(agent.engine || '')}${agent.model ? ` / ${esc(agent.model)}` : ''}
            · ${esc(agent.permission_preset || '')} · <button class="iso-switch" id="btn-isolate"
              title="Click to switch between the shared project directory and an isolated git worktree (applies to the next turn)">${session.isolate_worktree ? 'worktree' : 'shared directory'}</button>
            ${session.engine_session_id ? ` · session: <span class="mono">${esc(session.engine_session_id.slice(0, 8))}</span>` : ''}
          </div>
        </div>
        <div class="right row">
          <span class="tiny muted" title="Session cost">${money(session.total_cost_usd)}</span>
          <button class="btn small ghost" id="btn-side" aria-controls="chat-side" aria-expanded="${state.sideOpen}"
            title="Draft state, conversation files and session memory">Context</button>
          ${actionMenu(`
            <button class="btn small ghost" id="btn-rules">Approval rules</button>
            <button class="btn small ghost" id="btn-checkpoint"
              title="Queue a summary for future branches">Checkpoint</button>
            <button class="btn small ghost" id="btn-export">Export Markdown</button>
            <button class="btn small danger" id="del-session">Delete session</button>`)}
        </div>
      </div>
      <div class="chat-tools row">
        <input id="turn-search" class="turn-search" type="search"
          placeholder="Search this chat…" value="${esc(state.searchQuery || '')}">
        <button class="btn small ghost${state.pinnedOnly ? ' on' : ''}" id="btn-pinned-only"
          title="Show only pinned turns">${icon('pin', 12)} Pinned</button>
        <button class="btn small ghost" id="btn-collapse-all"
          title="Collapse every finished turn to a one-line preview">Collapse all</button>
        <button class="btn small ghost" id="btn-expand-all" title="Expand every turn">Expand all</button>
        <span class="right row gap-6 items-center">
          ${copilotFeature('summarize') ? `<button class="btn small ghost" id="btn-summarize"
            title="Helper: summarize this conversation into a brief for a fresh chat">${icon('sparkles', 12)} Summarize</button>` : ''}
          <label class="tiny faint" for="branch-switch">Branch</label>
          <select id="branch-switch">${branchOptionsHtml()}</select>
        </span>
      </div>
      <div class="transcript" id="transcript"></div>
      <div class="composer">
        <div class="composer-dock">
          <div id="drop-overlay" class="drop-overlay" hidden>Drop files to attach</div>
          <div class="row" id="attach-chips" style="gap:6px;flex-wrap:wrap;margin-bottom:6px;${state.attachments.length || state.uploading || state.pendingAttachments?.length ? '' : 'display:none'}">${attachChipsHtml(state)}</div>
          <div id="copilot-error-card" class="copilot-card" hidden></div>
          <div id="copilot-chips" class="copilot-chips" hidden></div>
          <div id="copilot-undo" class="copilot-undo"${state.copilotUndo != null ? '' : ' hidden'}>
            <span class="tiny faint">Helper rewrote the message.</span>
            <button class="btn small ghost" id="copilot-undo-btn">Undo</button>
          </div>
          <div id="copilot-busy" class="copilot-busy" hidden>
            <span class="spinner"></span><span class="tiny faint" id="copilot-busy-label">Helper is working…</span>
          </div>
          ${state.draftMode ? `<div class="draft-bar">
            <button class="btn small primary" id="btn-draft"
              title="Draft flow: the agent gets the catalog of your agents/commands and replies with a flow draft you can save from the chat">${icon('flow', 13)} Draft flow</button>
            <button class="btn small draft-scope-btn" id="draft-scope-btn"
              title="Where the drafted flow belongs: the global library, or a project (a project draft may be tailored to that project's repository)"
              aria-label="Draft target">
              <span class="draft-scope-ico" id="draft-scope-ico">${icon(state.draftScope === 'project' ? 'folder' : 'globe', 12)}</span>
              <span class="draft-scope-lbl" id="draft-scope-lbl">${esc(draftScopeLabel())}</span>
              ${icon('chevronDown', 12)}
            </button>
            ${copilotFeature('draft_flow') ? `<button class="btn small ghost" id="btn-draft-copilot"
              title="Helper: draft this flow directly with the model (no agent turn)">${icon('sparkles', 12)} Draft with model</button>` : ''}
            <button class="btn small ghost" id="btn-draft-prompts"
              title="Insert a predefined prompt — it lands in the message box for you to edit">${icon('prompt', 13)} Prompts</button>
          </div>` : ''}
          <textarea id="prompt" placeholder="${state.draftMode ? 'Describe the flow you want… (Enter sends, Shift+Enter adds a line)' : 'Task for the agent… (Enter sends, Shift+Enter adds a line)'}"></textarea>
          <div class="row composer-foot">
            <span class="tiny faint" id="composer-hint">Every message is one turn of the CLI process.</span>
            <div class="right row">
              ${caps.ingest ? `<button class="btn small ghost" id="btn-attach"
                title="Attach files — copied into the working directory before the turn runs">${icon('attach', 13)}</button>
                <input type="file" id="attach-input" multiple hidden>
                <button class="btn small ghost" id="btn-attach-dir"
                  title="Attach a directory — its structure is kept">${icon('folder', 13)}</button>
                <input type="file" id="attach-dir" webkitdirectory multiple hidden>`
                : `<button class="btn small ghost" disabled
                  title="Attachments are off for this agent — enable Attachments in the agent definition">${icon('attach', 13)}</button>`}
              ${caps.input_vars ? `<button class="btn small ghost" id="btn-vars"
                title="Session variables — the [[KEY]] values bound into this prompt">vars</button>` : ''}
              ${copilotFeature('rewrite') ? `<button class="btn small ghost ico-only" id="btn-copilot-rewrite"
                title="Helper: rewrite this instruction">${icon('sparkles', 13)}</button>` : ''}
              ${copilotFeature('expand') ? `<button class="btn small ghost ico-only" id="btn-copilot-expand"
                title="Helper: expand into a task brief">${icon('list', 13)}</button>` : ''}
              ${copilotFeature('translate') ? `<button class="btn small ghost ico-only" id="btn-copilot-translate"
                title="Helper: translate PL ↔ EN">${icon('globe', 13)}</button>` : ''}
              ${state.draftMode ? '' : `<button class="btn small ghost" id="btn-draft"
                title="Draft flow: the agent gets the catalog of your agents/commands and replies with a flow draft you can save from the chat">${icon('flow', 13)} Draft flow</button>`}
              <button class="btn small ghost" id="btn-queue-test" ${state.turns.length ? 'style="display:none"' : ''}>Sample task</button>
              <button class="btn primary small" id="btn-send">Send ↵</button>
            </div>
          </div>
        </div>
      </div>`;

    if (draft?.value) {
      const input = paneEl.querySelector('#prompt');
      input.value = draft.value;
      input.setSelectionRange(draft.start, draft.end);
    }
    const prefill = sessionStorage.getItem(`orch_prefill_${sessionId}`);
    if (prefill) {
      sessionStorage.removeItem(`orch_prefill_${sessionId}`);
      paneEl.querySelector('#prompt').value = prefill;
    }
    // One-time planning tutorial (the "Create & specify flows" path):
    // consumed here so later redraws and visits never show it again.
    if (sessionStorage.getItem(`orch_tutorial_${sessionId}`)) {
      sessionStorage.removeItem(`orch_tutorial_${sessionId}`);
      queueMicrotask(() => openPlanningTutorial());
    }

    const transcript = paneEl.querySelector('#transcript');
    if (!state.turns.length) {
      transcript.innerHTML = emptyState('Empty chat', 'Write the first task. The agent works in the project directory (an isolated worktree when enabled).');
    } else {
      renderTranscriptInto(transcript);
      if (nearBottom || !keepScroll) transcript.scrollTop = transcript.scrollHeight;
      else transcript.scrollTop = scrollTop;
    }

    bind();
    renderSide();
    state.turns.filter((t) => ACTIVE.includes(t.status)).forEach((t) => openSocket(t));
    watchQueue();
  }

  function isNearBottom() {
    const transcript = paneEl.querySelector('#transcript');
    if (!transcript) return true;
    return transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 120;
  }

  // --- Inspector panel: draft state, conversation files, session memory ----

  function latestDraft() {
    // Draft cards are gated on the current Draft flow toggle: with the mode
    // off, historical drafts stay hidden until it is re-enabled.
    if (!state.draftMode) return null;
    let last = null;
    for (const [uid, d] of state.draftCards) {
      if ((state.turns || []).some((t) => t.id === uid.split(':')[0])) {
        last = { uid, draft: state.draftOverrides.get(uid) || d };
      }
    }
    return last;
  }

  function sideDraftSection() {
    const found = latestDraft();
    if (!found) {
      return `<div class="side-sec"><h4>Draft state</h4>`
        + `<div class="tiny faint">No draft yet in this session. Enable <b>Draft flow</b> `
        + `and ask the agent for a flow.</div></div>`;
    }
    const { draft } = found;
    const cat = state.draftCatalog || { agents: {}, commands: {} };
    const defs = draft.definitions || {};
    const defAgents = new Set((defs.agents || []).map((a) => a.key));
    const defCommands = new Set((defs.commands || []).map((c) => c.key));
    const defMaps = new Set((defs.maps || []).map((m) => m.key));
    const regMaps = new Set(cat.sharedMaps || []);
    const lines = [];
    let ok = 0;
    let bad = 0;
    for (const n of draft.nodes || []) {
      let mark = '✓';
      let note = '';
      if ((n.kind || 'agent') === 'agent') {
        if (n.agent_key && !defAgents.has(n.agent_key)) { mark = '✗'; note = `missing agent “${n.agent_key}”`; }
        else if (!n.agent_key && !n.agent_id) { mark = '✗'; note = 'no agent'; }
      } else if (n.kind === 'script') {
        if (n.command_key && !defCommands.has(n.command_key)) { mark = '✗'; note = `missing command “${n.command_key}”`; }
        else if (!n.command_key && !n.command_id && !n.command) { mark = '✗'; note = 'no command'; }
      }
      for (const mk of n.map_keys || []) {
        if (!defMaps.has(mk) && !regMaps.has(mk)) { mark = '✗'; note = `unknown map “${mk}”`; }
      }
      if (mark === '✗') bad++; else ok++;
      const markHtml = mark === '✗'
        ? `<span class="side-bad" title="Unresolved">${icon('x', 12)}</span>`
        : `<span class="side-ok" title="Resolved">${icon('check', 12)}</span>`;
      lines.push(`<div class="side-row"><span class="side-row-lbl">${markHtml}<span>${esc(n.label || n.key)}</span></span>`
        + `${note ? `<span class="tiny faint side-row-status">${esc(note)}</span>` : ''}</div>`);
    }
    const total = (draft.nodes || []).length;
    return `<div class="side-sec"><h4>Draft state</h4>`
      + `<div class="side-row side-draft-head"><span class="side-row-lbl"><b>${esc(draft.name || 'Draft')}</b></span>`
      + `<span class="badge ${bad ? 'warn' : 'ok'}">${ok}/${total}</span></div>`
      + lines.join('')
      + `<div class="tiny faint mt-4">Definitions: ${(defs.agents || []).length} agent(s), `
      + `${(defs.commands || []).length} command(s), ${(defs.maps || []).length} map(s)`
      + `${bad ? ` · <b>${bad} unresolved</b>` : ''}</div></div>`;
  }

  function conversationFiles() {
    const texts = [];
    for (const t of state.turns || []) {
      texts.push(t.prompt || '');
      for (const e of state.events.get(t.id) || []) {
        const p = e.payload || {};
        if (typeof p.text === 'string') texts.push(p.text);
      }
    }
    const found = new Map();
    const re = /[\w][\w\-]*\.(?:md|txt|json|log|csv|yml|yaml|html?|pdf|docx?|xlsx?|png|jpe?g)\b/gi;
    for (const m of texts.join('\n').matchAll(re)) {
      found.set(m[0], true);
      if (found.size >= 40) break;
    }
    return [...found.keys()];
  }

  function entryNameFor(fname) {
    const base = fname.replace(/\.[^.]+$/, '').toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '');
    return /^[A-Z]/.test(base) ? base : `F_${base}`;
  }

  function convEntries(files) {
    const out = {};
    const used = new Set();
    for (const f of files) {
      let name = entryNameFor(f);
      const base = name;
      let i = 2;
      while (used.has(name)) name = `${base}_${i++}`;
      used.add(name);
      out[name] = f;
    }
    return out;
  }

  async function ensureConversationMap(entries) {
    const key = 'conversation-files';
    const scopePid = state.session?.project_id || null;
    const list = await api.get(`/api/shared-maps?project_id=${scopePid ? encodeURIComponent(scopePid) : 'global'}`);
    const sameScope = (list || []).find((m) => m.key === key && (m.project_id || null) === scopePid);
    if (sameScope) {
      const existing = sameScope.entries || {};
      const seenVals = new Set(Object.values(existing));
      const added = {};
      for (const [k, v] of Object.entries(entries)) {
        if (seenVals.has(v)) continue;
        let name = k;
        let i = 2;
        while (existing[name] && existing[name] !== v) name = `${k}_${i++}`;
        added[name] = v;
      }
      if (!Object.keys(added).length) {
        state.convMapNote = `Map “${key}” already covers those files.`;
      } else {
        await api.put(`/api/shared-maps/${sameScope.id}`, { entries: { ...existing, ...added } });
        state.convMapNote = `Added ${Object.keys(added).length} file(s) to map “${key}” — `
          + `reference it with map_keys: ["${key}"].`;
      }
    } else {
      await api.post('/api/shared-maps',
        { key, path: 'maps/conversation-files.md', entries, project_id: scopePid });
      state.convMapNote = `Created map “${key}” from this conversation — `
        + `reference it with map_keys: ["${key}"].`;
    }
    renderSide();
  }

  function sideFilesSection() {
    const files = conversationFiles();
    if (!files.length) {
      return `<div class="side-sec"><h4>Files in this conversation</h4>`
        + `<div class="tiny faint">No file names mentioned yet.</div></div>`;
    }
    const rows = files.slice(0, 14).map((f) => `<div class="side-row"><span class="mono">${esc(f)}</span>`
      + `<button class="btn tiny ghost" data-file-map="${esc(f)}">map it</button></div>`).join('');
    const more = files.length > 14 ? `<div class="tiny faint">…and ${files.length - 14} more</div>` : '';
    return `<div class="side-sec"><h4>Files in this conversation</h4>${rows}${more}`
      + `<button class="btn tiny mt-6" data-side-map-all>`
      + `Create/update map “conversation-files” from all</button>`
      + `${state.convMapNote ? `<div class="tiny mt-6">${esc(state.convMapNote)}</div>` : ''}</div>`;
  }

  function sideMemorySection() {
    const rows = (state.turns || []).slice(-6).reverse().map((t) => {
      const text = userTextOf(t.prompt) || '(empty prompt)';
      return `<div class="side-row">`
        + `<span class="side-row-lbl faint" title="${esc(text)}"><span class="side-row-text">${esc(text)}</span></span>`
        + `<span class="tiny faint side-row-status">${esc(t.status || '')}</span></div>`;
    }).join('');
    const failed = (state.turns || []).filter((t) => /fail|error/i.test(t.status || '')).length;
    const applied = [...state.appliedDrafts.values()].slice(-3)
      .flatMap((a) => (a.agents || []).map((x) => x.name));
    return `<div class="side-sec"><h4>Session memory</h4>`
      + `${rows || '<div class="tiny faint">No turns yet.</div>'}`
      + `<div class="tiny faint mt-4">Saved drafts: ${state.savedDrafts.size}`
      + `${applied.length ? ` · definitions created here: ${applied.map(esc).join(', ')}` : ''}`
      + `${failed ? ` · <b>${failed} failed turn(s)</b>` : ''}</div></div>`;
  }

  function renderSide() {
    const el = ctx.view.querySelector('#chat-side');
    if (!el) return;
    paneEl.querySelector('#btn-side')?.setAttribute('aria-expanded', String(state.sideOpen));
    el.classList.toggle('closed', !state.sideOpen);
    el.classList.toggle('open', !!state.sideOpen);
    if (!state.sideOpen) return;
    el.innerHTML = `<div class="side-head"><b>Conversation context</b>`
      + `<button class="btn small ghost" id="side-close" aria-label="Close context">×</button></div>`
      + sideDraftSection() + sideFilesSection() + sideMemorySection();
    el.querySelector('#side-close').onclick = () => {
      state.sideOpen = false;
      storeSide(false);
      renderSide();
      paneEl.querySelector('#btn-side')?.focus();
    };
    el.querySelectorAll('[data-file-map]').forEach((btn) => {
      btn.onclick = () => ensureConversationMap(convEntries([btn.dataset.fileMap]))
        .catch((e) => { state.convMapNote = `Could not map files: ${e.message || e}`; renderSide(); });
    });
    const all = el.querySelector('[data-side-map-all]');
    if (all) {
      all.onclick = () => ensureConversationMap(convEntries(conversationFiles()))
        .catch((e) => { state.convMapNote = `Could not map files: ${e.message || e}`; renderSide(); });
    }
  }

  // --- branches, filters and per-turn extras -------------------------------------------

  function turnVisible(turn) {
    if (state.pinnedOnly && !turn.pinned) return false;
    if (state.searchQuery) {
      const hay = `${turn.prompt || ''}
${turn.result_text || ''}`.toLowerCase();
      if (!hay.includes(state.searchQuery.toLowerCase())) return false;
    }
    return true;
  }

  function visibleTurns() {
    return state.turns.filter(turnVisible);
  }

  function renderTranscriptInto(transcript) {
    const visible = visibleTurns();
    if (!visible.length) {
      transcript.innerHTML = `<div class="empty tiny p-20">No turns match the current filter — clear the search or the pinned filter.</div>`;
      return;
    }
    transcript.innerHTML = visible.map((turn) => turnShell(turn)).join('');
    visible.forEach((turn) => {
      const el = transcript.querySelector(`[data-turn="${turn.id}"]`);
      if (!el) return;
      const cached = state.events.get(turn.id);
      if (cached) renderTurnBody(el, turn);
      else loadTurnEvents(turn, el);
    });
  }

  function applyTranscriptFilter() {
    const transcript = paneEl.querySelector('#transcript');
    if (transcript) renderTranscriptInto(transcript);
  }

  // The user's own words of a stored prompt: no <branch-context> seed (it is
  // machinery, not conversation — and it can nest), no Draft-flow catalog.
  function userTextOf(prompt) {
    let text = (prompt || '').replace(/<flow-draft[\s\S]*?<\/flow-draft>/g, '');
    let prev;
    do {
      prev = text;
      text = text.replace(/<branch-context>(?:(?!<branch-context>)[\s\S])*?<\/branch-context>\s*/g, '');
    } while (prev !== text);
    return text.trim();
  }

  function activeBranchId() {
    return (state.session && state.session.active_branch_id) || 'main';
  }

  async function activateBranch(branchId) {
    if (!branchId || branchId === activeBranchId()) return;
    try {
      await api.post(`/api/sessions/${sessionId}/branches/${encodeURIComponent(branchId)}/activate`);
      await load({ keepScroll: true });
    } catch (err) {
      toast(err.message || 'Could not switch the branch', 'err');
      await load({ keepScroll: true });
    }
  }

  // Branches are discoverable where they diverge: a turn that other branches
  // fork from carries a chip per continuation (click = switch to it), and a
  // regenerated answer carries a ‹ n/m › pager over its variants.
  function branchpointsHtml(turn) {
    const forked = (state.branches || []).filter((b) => b.forked_from_turn_id === turn.id);
    const active = activeBranchId();
    const byId = {};
    (state.branches || []).forEach((b) => { byId[b.id] = b; });
    const labels = branchLabels();
    const activeRow = byId[active];
    // The branch this turn itself lives on is a target too when we arrived
    // here via a fork — otherwise there would be no way back at the message.
    const own = turn.branch_id || 'main';
    const targets = [];
    if (own !== active && byId[own] && activeRow && activeRow.forked_from_turn_id === turn.id) {
      targets.push({ branch: byId[own], own: true });
    }
    forked.forEach((b) => { if (b.id !== active) targets.push({ branch: b, own: false }); });
    const mine = forked.find((b) => b.id === active);
    if (!targets.length && !mine) return '';
    const buttons = targets.map(({ branch, own: isOwn }) =>
      `<button class="btn small ghost" data-act="switch-branch" data-branch="${esc(branch.id)}" data-turn="${turn.id}"
        title="${isOwn ? 'Switch to the branch this turn belongs to' : 'Switch to the branch forked from this turn'}">${icon('branch', 11)} ${esc(labels[branch.id] || branch.name)}${branch.turns ? ` · ${branch.turns}` : ''}</button>`).join('');
    const mineChip = mine
      ? `<span class="chip" title="You are reading the branch forked from this turn">${icon('branch', 11)} on ${esc(labels[mine.id] || mine.name)}</span>` : '';
    return `<div class="branchpoints row wrap">${mineChip}${buttons}</div>`;
  }

  function regenerateVariants(turn) {
    // One prompt, many answers: a regeneration of a regeneration belongs to
    // the same family — walk fork_of_id back to the original turn and gather
    // every branch whose first answer resolves to it.
    const branches = state.branches || [];
    const byFirst = {};
    branches.forEach((b) => { if (b.first_turn_id) byFirst[b.first_turn_id] = b; });
    const rootOf = (tid) => {
      const seen = new Set();
      let cur = tid;
      while (cur && byFirst[cur] && byFirst[cur].first_fork_of_id && !seen.has(cur)) {
        seen.add(cur);
        cur = byFirst[cur].first_fork_of_id;
      }
      return cur;
    };
    const root = rootOf(turn.fork_of_id || turn.id);
    const fam = branches.filter((b) => b.first_fork_of_id && rootOf(b.first_fork_of_id) === root);
    if (!fam.length) return null;
    const ids = [];
    const rootFirst = byFirst[root];
    const rootBranchId = rootFirst ? rootFirst.id
      : (fam.find((b) => b.first_fork_of_id === root) || {}).forked_from_branch_id;
    if (rootBranchId) ids.push(rootBranchId);
    fam.forEach((b) => { if (!ids.includes(b.id)) ids.push(b.id); });
    const current = turn.branch_id || 'main';
    if (!ids.includes(current)) ids.unshift(current);
    if (ids.length < 2) return null;
    return { ids, index: ids.indexOf(current), total: ids.length, root };
  }

  // Display labels with legacy duplicates disambiguated ("from #2 (2)").
  function branchLabels() {
    const seen = new Map();
    const labels = {};
    (state.branches || []).forEach((b) => {
      const name = b.name || b.id;
      const n = (seen.get(name) || 0) + 1;
      seen.set(name, n);
      labels[b.id] = n > 1 ? `${name} (${n})` : name;
    });
    return labels;
  }

  function branchOptionsHtml() {
    const list = state.branches && state.branches.length ? state.branches
      : [{ id: 'main', name: 'main', turns: state.turns.length, is_active: true }];
    const labels = branchLabels();
    return list.map((b) => `<option value="${esc(b.id)}"${b.is_active ? ' selected' : ''}>${esc(labels[b.id] || b.name)} (${b.turns})</option>`).join('');
  }

  async function deleteTurnById(turnId, cascade) {
    try {
      await api.del(`/api/turns/${turnId}?cascade=${cascade}`);
    } catch (err) {
      toast(err.message || 'Could not delete the turn', 'err');
      return false;
    }
    toast(cascade ? 'Turns deleted — rewound to before this point' : 'Turn deleted', 'ok');
    await load({ keepScroll: true });
  }

  function openCompareModal(turn) {
    const fam = regenerateVariants(turn);
    const labels = branchLabels();
    const branches = fam
      ? (state.branches || []).filter((b) => fam.ids.includes(b.id) && b.id !== (turn.branch_id || 'main'))
      : [];
    if (!branches.length) {
      toast('No alternative answer yet — regenerate this turn to create one');
      return;
    }
    modal({
      title: `Compare turn #${turn.seq} with another branch`,
      wide: true,
      body: `<p class="tiny faint">These branches hold another answer to the same prompt — pick one to read side by side.</p>
        <div class="row wrap gap-6 mt-8">${branches.map((b) =>
          `<button type="button" class="btn small ghost" data-cmp-branch="${esc(b.id)}">${esc(labels[b.id] || b.name)}</button>`).join('')}</div>
        <div id="cmp-out" class="mt-12"></div>`,
      actions: [{ label: 'Close', kind: 'ghost' }],
      onMount: (overlay) => {
        const out = overlay.querySelector('#cmp-out');
        overlay.querySelectorAll('[data-cmp-branch]').forEach((btn) => {
          btn.onclick = async () => {
            out.innerHTML = '<p class="tiny faint">Loading…</p>';
            try {
              const path = await api.get(`/api/sessions/${sessionId}/turns?branch_id=${encodeURIComponent(btn.dataset.cmpBranch)}`);
              const branchRow = (state.branches || []).find((b) => b.id === btn.dataset.cmpBranch);
              const alt = (branchRow && path.find((t) => t.id === branchRow.first_turn_id))
                || path.find((t) => t.branch_id === btn.dataset.cmpBranch)
                || path.find((t) => t.fork_of_id === turn.id);
              if (!alt) {
                out.innerHTML = '<p class="tiny faint">That branch has no alternative answer to this prompt.</p>';
                return;
              }
              const col = (label, t) => `<div class="flex1 minw-260">
                <div class="tiny faint mb-6">${esc(label)}</div>
                <div class="body-text">${md(t.result_text || '_(no reply)_')}</div></div>`;
              out.innerHTML = `<div class="row gap-18 items-start flex-wrap">${col(`This branch · turn #${turn.seq} · ${turn.status}`, turn)}${col(`Alternative · turn #${alt.seq} · ${alt.status}`, alt)}</div>`;
            } catch (err) {
              out.innerHTML = `<p class="notice err">${esc(err.message || 'Could not load the branch')}</p>`;
            }
          };
        });
      },
    });
  }

  function turnShell(turn) {
    return `<div data-turn="${turn.id}"></div>`;
  }

  async function loadTurnEvents(turn, el) {
    try {
      // The endpoint caps each page at 5000 events; a long turn (e.g. a
      // generated flow draft) spans many pages. Fetch them all, or the
      // tail of the answer — including the closing fence — never arrives.
      const events = [];
      let since = 0;
      while (true) {
        const page = await api.get(`/api/turns/${turn.id}/events?since=${since}&limit=5000`);
        if (ctx.stale) return;
        if (!page.length) break;
        events.push(...page);
        const lastSeq = Math.max(...page.map((e) => e.seq || 0));
        if (lastSeq <= since || page.length < 5000) break;
        since = lastSeq;
      }
      // merged, not replaced: the socket may already have delivered newer ones
      mergeEvents(turn.id, events.map((e) => ({ type: e.type, payload: e.payload, seq: e.seq })));
      renderTurnBody(el, turn);
    } catch (err) {
      el.innerHTML = `<div class="notice err">Failed to load the events: ${esc(err.message)}</div>`;
    }
  }

  async function loadApprovals() {
    try {
      const rows = await api.get('/api/approvals?limit=60');
      state.approvals.clear();
      rows.filter((row) => row.status === 'pending' ||
        (row.decided_at && Date.now() - new Date(row.decided_at).getTime() < 120000))
        .forEach((row) => {
          const list = state.approvals.get(row.turn_id) || [];
          list.push(row);
          state.approvals.set(row.turn_id, list);
        });
    } catch (err) {
      console.error('[chat] failed to load approvals', err);
    }
  }

  function approvalsHtml(turn) {
    const rows = (state.approvals.get(turn.id) || []).filter((r) => r.turn_id === turn.id);
    if (!rows.length) return '';
    return rows.map((row) => {
      const input = row.tool_input ? JSON.stringify(row.tool_input, null, 2) : '';
      const pending = row.status === 'pending';
      const badge = row.status === 'approved'
        ? '<span class="badge ok dot">approved</span>'
        : row.status === 'denied' ? '<span class="badge err dot">denied</span>'
          : '<span class="badge warn dot">waiting for approval</span>';
      return `<div class="approval-card ${pending ? 'pending' : ''}">
        <div class="row wrap gap-8">
          <b class="row gap-6">${icon('approval', 15)} The agent asks for approval</b>
          <span class="chip mono">${esc(row.tool_name)}</span>
          ${badge}
        </div>
        ${row.note ? `<p class="tiny faint mt-6 mb-0">${esc(row.note)}</p>` : ''}
        <details class="mt-6"><summary class="tiny faint">arguments</summary>
          <pre class="tools-body mt-6">${esc(input)}</pre></details>
        ${pending ? `<div class="row wrap gap-8 mt-9">
          <button class="btn small primary" data-approve="${row.id}">Allow</button>
          <button class="btn small danger" data-deny="${row.id}">Deny</button>
          <label class="tiny faint row gap-6 items-center">
            <input type="checkbox" data-remember="${row.id}" class="w-auto">
            remember for this session
          </label>
        </div>` : ''}
      </div>`;
    }).join('');
  }

  function turnAnswerText(turn) {
    const events = state.events.get(turn.id) || [];
    const hasDeltas = events.some((e) => e.type === 'message.delta');
    return events
      .filter((e) => e.type === 'message.delta' || (e.type === 'message' && !hasDeltas))
      .map((e) => (e.payload && e.payload.text) || '')
      .filter(Boolean)
      .join(hasDeltas ? '' : '\n\n')
      .trim();
  }

  // The Clipboard API needs a secure context (https / localhost): over plain
  // http on a LAN address navigator.clipboard is undefined, so a bare
  // `if (navigator.clipboard)` silently copies nothing. Fall back to a
  // temporary textarea + execCommand, and report whether anything landed.
  async function copyText(text) {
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

  // Stream a helper reply into a modal <pre>; extra actions receive the
  // accumulated text when clicked.
  // Streaming helper reply in a modal: an indeterminate progress bar and a
  // spinner while it streams, and a Raw MD / Formatted toggle (the raw
  // <pre> stays in the DOM either way). `format: false` (flow drafts —
  // JSON) hides the toggle and shows the raw text only.
  function streamCopilotModal({ title, kind, data, extraActions = [], onDone, format = true }) {
    const wrap = document.createElement('div');
    const prog = document.createElement('div');
    prog.className = 'copilot-progress';
    prog.innerHTML = '<span></span>';
    const head = document.createElement('div');
    head.className = 'row';
    head.style.cssText = 'gap:8px;align-items:center;margin-bottom:8px';
    head.innerHTML = '<span class="spinner" data-copilot-busy></span>'
      + '<span class="tiny faint" data-copilot-busy>Helper is working…</span>';
    const toggle = document.createElement('span');
    toggle.className = 'row';
    toggle.style.cssText = 'gap:4px;margin-left:auto';
    toggle.hidden = !format;
    toggle.innerHTML = '<button type="button" class="btn small ghost on" data-view="formatted">Formatted</button>'
      + '<button type="button" class="btn small ghost" data-view="raw">Raw MD</button>';
    head.appendChild(toggle);
    const pre = document.createElement('pre');
    pre.className = 'copilot-stream';
    pre.textContent = '…';
    pre.hidden = format;
    const formatted = document.createElement('div');
    formatted.className = 'copilot-formatted';
    formatted.hidden = !format;
    wrap.append(prog, head, pre, formatted);
    let acc = '';
    toggle.querySelectorAll('[data-view]').forEach((b) => {
      b.onclick = () => {
        const view = b.dataset.view;
        pre.hidden = view !== 'raw';
        formatted.hidden = view !== 'formatted';
        toggle.querySelectorAll('[data-view]').forEach((x) =>
          x.classList.toggle('on', x === b));
        if (view === 'formatted') formatted.innerHTML = md(acc) || '_(empty)_';
      };
    });
    modal({
      title, wide: true, body: wrap,
      actions: [
        ...extraActions.map((a) => ({
          label: a.label, kind: a.kind || '',
          onClick: (overlay) => a.onClick(acc, overlay),
        })),
        { label: 'Copy', onClick: async () => {
            if (await copyText(acc)) toast('Copied', 'ok');
            else toast('Copy failed', 'err');
            return false;
          } },
        { label: 'Close' },
      ],
      onMount: async () => {
        try {
          await copilotStream(kind, data, (d) => {
            acc += d;
            pre.textContent = acc;
            pre.scrollTop = pre.scrollHeight;
            if (format) {
              formatted.innerHTML = md(acc);
              formatted.scrollTop = formatted.scrollHeight;
            }
          });
          if (!acc) {
            pre.textContent = '(empty reply)';
            formatted.textContent = '(empty reply)';
          }
        } catch (err) {
          pre.textContent = `(${err.message || 'helper failed'})`;
          formatted.textContent = pre.textContent;
        }
        prog.hidden = true;
        head.querySelectorAll('[data-copilot-busy]').forEach((el) => { el.hidden = true; });
        onDone?.(acc, pre);
      },
    });
  }

  // Extract-next-steps modal: streams the checklist, then swaps it for
  // checkboxes whose ticked items become the next prompt.
  function copilotTasksModal(turn) {
    const wrap = document.createElement('div');
    const prog = document.createElement('div');
    prog.className = 'copilot-progress';
    prog.innerHTML = '<span></span>';
    const busy = document.createElement('div');
    busy.className = 'row';
    busy.style.cssText = 'gap:8px;align-items:center;margin-bottom:8px';
    busy.innerHTML = '<span class="spinner"></span><span class="tiny faint">Helper is working…</span>';
    const pre = document.createElement('pre');
    pre.className = 'copilot-stream';
    pre.textContent = '…';
    wrap.append(prog, busy, pre);
    let acc = '';
    modal({
      title: 'Next steps (helper)', wide: true, body: wrap,
      actions: [
        { label: 'Use checked as prompt', kind: 'primary', onClick: (overlay) => {
            const picked = [...overlay.querySelectorAll('[data-task]:checked')]
              .map((b) => b.value);
            if (!picked.length) {
              toast('Check at least one step (wait for the list first)', 'err');
              return false;
            }
            const input = paneEl.querySelector('#prompt');
            input.value = picked.map((s, i) => `${i + 1}. ${s}`).join('\n');
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.focus();
          } },
        { label: 'Close' },
      ],
      onMount: async () => {
        try {
          await copilotStream('tasks',
            { prompt: userTextOf(turn.prompt), answer: turnAnswerText(turn) },
            (d) => { acc += d; pre.textContent = acc; });
          prog.hidden = true;
          busy.hidden = true;
        } catch (err) {
          prog.hidden = true;
          busy.hidden = true;
          pre.textContent = `(${err.message || 'helper failed'})`;
          return;
        }
        const items = acc.split('\n')
          .map((l) => l.trim().replace(/^[-•*]\s*/, '')).filter(Boolean);
        if (!items.length) { pre.textContent = acc || '(no steps found)'; return; }
        const box = document.createElement('div');
        box.innerHTML = items.map((s) =>
          `<label class="row gap-8 my-6"><input type="checkbox" data-task value="${esc(s)}" checked> <span>${esc(s)}</span></label>`).join('');
        pre.replaceWith(box);
      },
    });
  }

  function copilotSummarize() {
    const text = state.turns.map((t) => {
      const who = userTextOf(t.prompt);
      const ans = turnAnswerText(t);
      return `USER: ${who.slice(0, 500)}${who.length > 500 ? '…' : ''}\nAGENT: ${ans.slice(0, 1500)}${ans.length > 1500 ? '…' : ''}`;
    }).join('\n\n').slice(-14000);
    streamCopilotModal({
      title: 'Session summary (helper)', kind: 'summarize', data: { text },
      extraActions: [{ label: 'New chat from summary', kind: 'primary',
        onClick: async (acc) => {
          if (!acc.trim()) { toast('Wait for the summary…', 'err'); return false; }
          const created = await api.post('/api/sessions', {
            agent_id: state.agent.id,
            title: `Continuing: ${state.session.title || 'session'}`.slice(0, 200),
          });
          sessionStorage.setItem(`orch_prefill_${created.id}`,
            `Context from a previous session (summary):\n${acc}\n\nContinue with:\n`);
          location.hash = `#/sessions/${created.id}`;
        } }],
    });
  }

  // The planning-session tutorial ("plansza"): shown once, right after
  // "Create & specify flows" made the project and its first session —
  // renderPane consumes the sessionStorage flag. EN/PL toggle, remembered.
  const TUTORIAL_EN = `Welcome to your **planning board**. You have just created a project, and this session belongs to it. Think of this chat as the table where the project takes shape: here you describe the work, draft the flows that will do it, and refine them together with the agent — before anything runs for real.

## 1. Talk to the agent in plain words
Type what you need, no syntax to learn. Every message you send is one turn: the agent works in the project's directory (in an isolated git worktree when that is enabled), streaming its thinking and its answer live. Anything that needs permission waits for your approval. You can keep typing while a turn runs — the next message waits in the queue and goes out right after. **Enter** sends, **Shift+Enter** adds a line.

## 2. Turn a description into a flow (automatic drafting)
This is the heart of the board:
1. Turn on **Draft flow** in the composer. Next to it, the scope button picks where the flow is saved: the globe is the **global library** (usable in every project); the folder is **this project** — usually the right choice while planning here.
2. Describe the flow in your own words, for example: *"Nightly audit: scan the target's open ports, run the test suite, and write a short report. Stop and ask me if anything fails."*
3. Send it. The agent reads the catalog of your agents, commands and flows and replies with a **draft card**: the flow's steps, who runs each one, and any missing agent or command proposed as a new definition.
4. Open the draft card and choose **Save flow**. The flow — and any new definitions it needs — is created in the chosen scope. From there you can open it in the flow editor and adjust steps, prompts and conditions.
5. Iterate in plain language: *"add an approval step before the deploy"*, *"split the scan into one step per host"*. Each reply can produce a fresh draft, and the **Prompts** button in draft mode inserts reusable snippets for the asks you repeat often.

## 3. Or draft directly with the helper model
If you picked a helper provider in **Settings → Helper model**, the **Draft with model** button drafts the same flow directly with that bare model — no agent turn at all, usually faster and cheaper. The reply is validated against the same catalog, and you save it from the modal with one click.

## 4. Small helpers in the composer
- The sparkles buttons **rewrite** your typed text into a clear instruction, **expand** a terse note into a full task brief, or **translate** PL ↔ EN — always with Undo.
- **Summarize** condenses this whole conversation into a brief you can carry into a fresh session, so context is never lost.
- After a reply, **next-step chips** may offer clickable follow-ups above the composer.

## 5. From a saved draft to a running flow
Saved flows live in **Flows**, in this project. In the editor you can rearrange them — **Autolayout** untangles crossings for you — wire variables such as {{ inputs.target }}, add conditions and loops, and even **add a step by description** from the canvas right-click menu. Then run the flow and follow it in **Runs**.

## Try it now
Close this board and describe the first flow this project needs — with **Draft flow** on, entirely in your own words. Or simply ask a question first: nothing here executes until you say so.`;

  const TUTORIAL_PL = `Witaj na swojej **planszy planowania**. Właśnie utworzyłeś projekt, a ta sesja do niego należy. Traktuj ten czat jak stół, przy którym projekt nabiera kształtu: tutaj opisujesz pracę, szkicujesz flowy, które ją wykonają, i dopracowujesz je razem z agentem — zanim cokolwiek zadziała naprawdę.

## 1. Rozmawiaj z agentem zwykłymi słowami
Pisz, czego potrzebujesz — żadnej składni do nauki. Każda wysłana wiadomość to jeden tur: agent pracuje w katalogu projektu (w odizolowanym worktree git, gdy jest włączone), a jego myślenie i odpowiedź streamują się na żywo. Wszystko, co wymaga zgody, czeka na Twoją akceptację. Możesz pisać dalej, gdy tur trwa — kolejna wiadomość czeka w kolejce i wychodzi zaraz po zakończeniu poprzedniej. **Enter** wysyła, **Shift+Enter** dodaje nową linię.

## 2. Zamień opis w flow (automatyczne szkicowanie)
To jest serce tej planszy:
1. Włącz **Draft flow** w composerze. Obok znajduje się przycisk zakresu: globus oznacza **bibliotekę globalną** (użyteczną w każdym projekcie), a folder — **ten projekt**. Podczas planowania tutaj zwykle wybierasz folder.
2. Opisz flow własnymi słowami, na przykład: *„Nocny audyt: przeskanuj otwarte porty celu, uruchom suite testów i napisz krótki raport. Zatrzymaj się i zapytaj mnie, jeśli coś się nie powiedzie.”*
3. Wyślij. Agent czyta katalog Twoich agentów, komend i flowów i odpowiada **kartą szkicu**: krokami flow, tym, kto je wykonuje, oraz brakującymi agentami/komendami zaproponowanymi jako nowe definicje.
4. Otwórz kartę szkicu i wybierz **Save flow**. Flow — wraz z potrzebnymi definicjami — powstaje we wybranym zakresie. Stamtąd możesz otworzyć go w edytorze flowów i dostroić kroki, prompty i warunki.
5. Dopracowuj zwykłymi słowami: *„dodaj krok akceptacji przed wdrożeniem”*, *„podziel skanowanie na jeden krok na host”*. Każda odpowiedź może przynieść świeży szkic, a przycisk **Prompts** w trybie draftu wstawia gotowe fragmenty pod pytania, które powtarzasz często.

## 3. Albo szkicuj bezpośrednio modelem Helpera
Jeśli w **Settings → Helper model** wybrałeś providera Helpera, przycisk **Draft with model** szkicuje ten sam flow bezpośrednio tym modelem — bez tura agenta, zwykle szybciej i taniej. Odpowiedź jest walidowana względem tego samego katalogu, a Ty zapisujesz ją z modala jednym kliknięciem.

## 4. Małe pomocniki w composerze
- Przyciski z błyskawicami **przepisują** Twój tekst na jasną instrukcję, **rozbudowują** krótką notatkę do pełnego briefu zadania albo **tłumaczą** PL ↔ EN — zawsze z możliwością Undo.
- **Summarize** streszcza całą rozmowę do briefu, który przeniesiesz do świeżej sesji, więc kontekst nigdy nie ginie.
- Po odpowiedzi Helper może zaproponować **chipsy z kolejnymi krokami** nad composerem — klikalne podpowiedzi, co dalej.

## 5. Od zapisanego szkicu do działającego flow
Zapisane flowy mieszkają w **Flows**, w tym projekcie. W edytorze możesz je układać — **Autolayout** sam rozwiązuje przecięcia — podłączać zmienne, np. {{ inputs.target }}, dodawać warunki i pętle, a nawet **dodać krok po opisie** z menu pod prawym przyciskiem na canvasie. Potem uruchom flow i śledź go w **Runs**.

## Wypróbuj od razu
Zamknij tę planszę i opisz pierwszy flow, którego ten projekt potrzebuje — przy włączonym **Draft flow**, całkowicie własnymi słowami. Albo po prostu najpierw zadaj pytanie: tutaj nic się nie wykona, dopóki na to nie pozwolisz.`;

  function openPlanningTutorial() {
    let lang = 'en';
    try { lang = localStorage.getItem('orch_tutorial_lang') || 'en'; }
    catch { /* private mode */ }
    const body = document.createElement('div');
    body.innerHTML = `
      <div class="row gap-6 mb-10">
        <button type="button" class="btn small ghost" data-tut-lang="en">English</button>
        <button type="button" class="btn small ghost" data-tut-lang="pl">Polski</button>
      </div>
      <div class="planning-tutorial maxh-58vh overflow-auto"></div>`;
    const content = body.querySelector('.planning-tutorial');
    const paint = () => {
      body.querySelectorAll('[data-tut-lang]').forEach((b) =>
        b.classList.toggle('on', b.dataset.tutLang === lang));
      content.innerHTML = md(lang === 'pl' ? TUTORIAL_PL : TUTORIAL_EN);
      content.scrollTop = 0;
    };
    body.querySelectorAll('[data-tut-lang]').forEach((b) => {
      b.onclick = () => {
        lang = b.dataset.tutLang;
        try { localStorage.setItem('orch_tutorial_lang', lang); }
        catch { /* private mode */ }
        paint();
      };
    });
    paint();
    modal({
      title: 'Your planning board — what you can do in this session',
      wide: true, body,
      actions: [
        { label: 'Close', kind: 'ghost' },
        { label: 'Start planning', kind: 'primary', onClick: () => {
            paneEl.querySelector('#prompt')?.focus();
          } },
      ],
    });
  }

  function showCopilotErrorCard(explanation, fixed) {
    const card = paneEl.querySelector('#copilot-error-card');
    if (!card) return;
    card.hidden = false;
    card.innerHTML = `<b>Helper — what likely went wrong</b>
      <div class="mt-4 mb-8">${esc(explanation)}</div>
      <div class="row">
        <button class="btn small primary" id="copilot-use-fixed" ${fixed ? '' : 'disabled'}>Use fixed prompt</button>
        <button class="btn small ghost" id="copilot-err-dismiss">Dismiss</button>
      </div>`;
    card.querySelector('#copilot-err-dismiss').onclick = () => { card.hidden = true; };
    const use = card.querySelector('#copilot-use-fixed');
    if (use) use.onclick = () => {
      const input = paneEl.querySelector('#prompt');
      input.value = fixed;
      card.hidden = true;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.focus();
    };
  }

  // While a background helper call runs, its placeholder row shows a
  // spinner — the silence before chips (or an error card) reads as work.
  function showCopilotChipsBusy() {
    const box = paneEl.querySelector('#copilot-chips');
    if (!box) return;
    box.hidden = false;
    box.innerHTML = `<span class="row tiny faint gap-6 items-center"><span class="spinner"></span>${icon('sparkles', 12)} Thinking of next steps…</span>`;
  }

  function hideCopilotBusy() {
    const chips = paneEl.querySelector('#copilot-chips');
    if (chips && chips.querySelector('.spinner')) chips.hidden = true;
    const card = paneEl.querySelector('#copilot-error-card');
    if (card && card.querySelector('.spinner')
        && !card.querySelector('#copilot-use-fixed')) card.hidden = true;
  }

  function showCopilotChips(items) {
    const box = paneEl.querySelector('#copilot-chips');
    if (!box) return;
    if (!items.length) { box.hidden = true; box.innerHTML = ''; return; }
    box.hidden = false;
    box.innerHTML = items.map((t, i) =>
      `<button class="btn small ghost" data-chip="${i}">${icon('sparkles', 11)} ${esc(t)}</button>`).join('');
    box.querySelectorAll('[data-chip]').forEach((b) => {
      b.onclick = () => {
        const input = paneEl.querySelector('#prompt');
        input.value = items[Number(b.dataset.chip)];
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus();
      };
    });
  }

  async function copilotAutoTitle(turn) {
    const current = (state.session?.title || '').trim();
    if (current && current !== 'New chat') return;
    const answer = turnAnswerText(turn);
    if (!answer) return;
    const res = await copilotComplete('title', {
      prompt: userTextOf(turn.prompt), answer: answer.slice(0, 1200),
    });
    const t = (res.title || '').trim();
    if (!t || ctx.stale) return;
    const now = (state.session?.title || '').trim();
    if (now && now !== 'New chat') return;      // renamed meanwhile
    await api.patch(`/api/sessions/${sessionId}`, { title: t });
    state.session.title = t;
    const head = paneEl.querySelector('#sess-title');
    if (head) head.textContent = t;
    const row = document.querySelector(`[data-session="${sessionId}"] .chat-item-title`);
    if (row) row.textContent = t;
  }

  // Reactions to a finished turn (once per turn, see copilotHooked): explain
  // failures with a fixed prompt, title fresh sessions, suggest next steps.
  async function copilotAfterTurn(turn) {
    if (ctx.stale) return;
    const settings = copilotSettings() || {};
    try {
      if ((turn.status === 'failed' || turn.status === 'timeout')
          && settings.explain_errors !== false) {
        const card = paneEl.querySelector('#copilot-error-card');
        if (card) {
          card.hidden = false;
          card.innerHTML = `<span class="row tiny gap-6 items-center"><span class="spinner"></span>${icon('sparkles', 12)} Helper is looking at what went wrong…</span>`;
        }
        const res = await copilotComplete('error_help', {
          prompt: userTextOf(turn.prompt),
          answer: turnAnswerText(turn).slice(-1500),
          error: turn.error || turn.status,
        });
        if (!ctx.stale) {
          showCopilotErrorCard(res.explanation || res.text || '', res.fixed_prompt || '');
        }
      } else if (turn.status === 'succeeded') {
        if (settings.auto_titles !== false) await copilotAutoTitle(turn);
        if (!ctx.stale && settings.suggest_next !== false) {
          showCopilotChipsBusy();
          const res = await copilotComplete('next', {
            prompt: userTextOf(turn.prompt),
            answer: turnAnswerText(turn).slice(0, 2000),
          });
          if (!ctx.stale) showCopilotChips(res.items || []);
        }
      }
    } catch { /* helper reactions are best-effort */
      hideCopilotBusy();
    }
  }

  // Quality telemetry for the apply log (§5.7): numbers/labels only.
  function draftQuality(layout, repairRounds) {
    return {
      strategy: layout?.strategy?.strategy || null,
      layout: layout?.strategy?.label || null,
      crossings: layout?.metrics?.crossings ?? null,
      overlaps: layout?.metrics?.overlaps ?? null,
      fit_zoom: layout?.metrics?.fitZoom ?? null,
      repair_rounds: repairRounds || 0,
      first_attempt: !(repairRounds > 0),
    };
  }

  // Save a helper-drafted flow through the same apply path as draft cards —
  // always `apply` (even without definitions), so the draft gets the same
  // server validation either way, and the layout the card would preview.
  async function saveCopilotDraft(draft, scope) {
    const nodes = (draft.nodes || []).map((node, i) => {
      const { x: _x, y: _y, position: _position, ...rest } = node || {};
      return { ...rest, key: String(node?.key || `step${i + 1}`) };
    });
    const keySet = new Set(nodes.map((n) => n.key));
    const edges = (draft.edges || [])
      .filter((e) => e && keySet.has(String(e.from)) && keySet.has(String(e.to)))
      .map((e) => ({ from: String(e.from), to: String(e.to),
                     ...(e.condition ? { condition: e.condition } : {}) }));
    const layout = applyLayout(nodes, edges);
    nodes.forEach((n) => { n.position = layout.positions?.[n.key] || { x: 60, y: 40 }; });
    const defs = draft.definitions || {};
    const targetPid = scope === 'project'
      ? (draft.project_id || state.draftProjectId || state.session.project_id || null)
      : null;
    const result = await api.post('/api/flow-draft/apply', {
      scope, project_id: targetPid,
      flow: {
        name: draft.name || 'Untitled flow',
        description: draft.description || '',
        project_id: targetPid,
        nodes, edges,
        ...(Array.isArray(draft.groups) ? { groups: draft.groups } : {}),
      },
      definitions: { agents: defs.agents || [], commands: defs.commands || [],
                     maps: defs.maps || [] },
      draft_quality: draftQuality(layout, 0),
    });
    return result.flow;
  }

  function renderTurnBody(el, turn) {
    if (!el) return;
    const events = state.events.get(turn.id) || [];
    const transcript = paneEl.querySelector('#transcript');
    const stick = isNearBottom();
    el.querySelectorAll('[data-att-thumb]').forEach((img) => {
      if (img.src?.startsWith('blob:')) URL.revokeObjectURL(img.src);
    });
    const expanded = [...el.querySelectorAll('details[data-tool-key][open]')].map((d) => ({
      key: d.dataset.toolKey, standalone: !d.closest('.tool-group'),
    }));
    el.innerHTML = turnHtml(turn, events);
    expanded.forEach(({ key, standalone }) => {
      const block = el.querySelector(`details[data-tool-key="${key}"]`);
      if (block) {
        block.open = true;
        const group = block.parentElement.closest('.tool-group');
        if (group && standalone) group.open = true;
      }
    });
    // The live reasoning block follows its own stream: pinned to the newest
    // lines instead of sitting at the top of the block.
    const liveThink = el.querySelector('.think.live .think-body');
    if (liveThink) liveThink.scrollTop = liveThink.scrollHeight;
    if (copilotOn() && turn.id && !copilotHooked.has(turn.id)
        && !ACTIVE.includes(turn.status)) {
      copilotHooked.add(turn.id);
      copilotAfterTurn(turn);
    }
    bindTurnActions(el);
    hydrateAttachmentThumbs(el, turn);
    renderSide();
    // files are looked for once the turn is over: until then they may not be there yet
    if (!ACTIVE.includes(turn.status)) linkFiles(el, turn.id);
    if (stick && transcript) transcript.scrollTop = transcript.scrollHeight;
  }

  /** Fill the thumbnail placeholders of a turn's attachment chips. Staged
   *  files (queued turns) come from the uploads endpoint; delivered ones
   *  from the turn's directories — both fetched with the token header. */
  async function hydrateAttachmentThumbs(el, turn) {
    for (const img of el.querySelectorAll('[data-att-thumb]')) {
      const fetchUrl = img.dataset.uploadId
        ? `/api/sessions/${sessionId}/uploads/${encodeURIComponent(img.dataset.uploadId)}/raw`
        : `/api/turns/${turn.id}/files/raw?path=${encodeURIComponent(img.dataset.path || '')}`;
      try {
        img.src = URL.createObjectURL(await fetchBlob(fetchUrl));
      } catch {
        img.remove();   // a missing file degrades to the name + size chip
        continue;
      }
      img.title = 'Preview';
      img.onclick = () => openImageLightbox({ name: img.dataset.name,
        size: Number(img.dataset.size) || null, blobUrl: img.src, fetchUrl });
    }
  }

  /** "Attached files: …" — each name opens the copy the agent was given. */
  function attachedLine(names) {
    return 'Attached files: ' + names.map((name) => {
      const [, path, rest = ''] = /^(.*?)( \(directory, \d+ files?\))?$/.exec(name);
      return `<code class="fpath" data-path="${esc(path)}">${esc(path)}</code>${esc(rest)}`;
    }).join(', ');
  }

  // --- flow drafts in answers ---------------------------------------------
  // In draft mode the agent ends its reply with a ```flow-draft JSON block.
  // Parsed drafts render as cards (steps resolved to catalog names) with a
  // Save button, instead of raw JSON; anything unparsable stays plain text.

  /** The target scope a draft turn was queued with, from its prompt section.
   *  Gated on the current Draft flow toggle: with the mode off, historical
   *  draft turns report no target, so no draft card/diagram is rendered for
   *  them until the mode is re-enabled. */
  function draftTargetOf(turn) {
    if (!state.draftMode) return null;
    const match = /<flow-draft target="(project|global)"/.exec((turn && turn.prompt) || '');
    return match ? match[1] : null;
  }

  function draftProjectIdOf(turn) {
    const match = /<flow-draft[^>]*project-id="([^"]+)"/.exec((turn && turn.prompt) || '');
    return match ? match[1] : null;
  }

  function extractDraftBlocks(text, turn) {
    const source = String(text || '');
    // With Draft flow off, never extract: the reply renders as raw text
    // (including any draft JSON block) until the mode is re-enabled.
    if (!state.draftMode) return { drafts: [], prose: source.trim() };
    const drafts = [];
    const spans = [];
    const inDraftTurn = !!draftTargetOf(turn);
    const tryParse = (raw) => {
      try {
        const draft = JSON.parse(String(raw).trim());
        return draft && Array.isArray(draft.nodes) && draft.nodes.length ? draft : null;
      } catch { return null; }
    };
    for (const match of source.matchAll(/```([A-Za-z-]*)\s*([\s\S]*?)```/g)) {
      const tag = (match[1] || '').toLowerCase();
      // The explicit tag always counts; looser fences only inside a turn that
      // was queued in draft mode (real agents drift — ```json is common).
      // Only strip fenced blocks that actually parsed as a flow draft, so
      // unrelated code blocks (bash, python, example json) stay visible.
      if (tag === 'flow-draft' || tag === 'flow' || tag === 'draft'
          || (inDraftTurn && (tag === 'json' || tag === ''))) {
        const parsed = tryParse(match[2]);
        if (parsed) {
          drafts.push(parsed);
          spans.push([match.index, match.index + match[0].length]);
        }
      }
    }
    if (!drafts.length && inDraftTurn) {
      const start = source.indexOf('{');
      const end = source.lastIndexOf('}');
      if (start >= 0 && end > start) {
        const parsed = tryParse(source.slice(start, end + 1));
        if (parsed) {
          drafts.push(parsed);
          spans.push([start, end + 1]);
        }
      }
    }
    if (!spans.length) return { drafts, prose: source.trim() };
    let prose = '';
    let cursor = 0;
    for (const [s, e] of spans) {
      prose += source.slice(cursor, s);
      cursor = e;
    }
    prose += source.slice(cursor);
    return { drafts, prose: prose.replace(/\n{3,}/g, '\n\n').trim() };
  }

  function draftParse(text, turn) {
    return extractDraftBlocks(text, turn).drafts;
  }

  // Client-normalized catalog agents are an {id: name} dict, not the raw array.
  function catalogAgentNameList(cat) {
    const a = (cat || {}).agents;
    if (Array.isArray(a)) return a.map((x) => x && x.name).filter(Boolean);
    return a ? Object.values(a) : [];
  }

  // Mirrors the server's rendered map section (routes/flows.py `_draft_map_section`).
  function draftMapSectionJs(m) {
    const lines = [`Shared map "${m.key}" (${m.path || 'maps/map.md'}):`];
    const entries = m.entries || {};
    if (Object.keys(entries).length) {
      Object.keys(entries).sort().forEach((k) => lines.push(`- ${k} -> ${entries[k]}`));
    } else {
      lines.push(`See the attached file ${m.path || 'maps/map.md'}.`);
    }
    return lines.join('\n');
  }

  function draftRefName(node, draft) {
    const cat = state.draftCatalog || { agents: {}, commands: {}, flows: {} };
    const defs = (draft && draft.definitions) || {};
    if (node.kind === 'agent') {
      if (node.agent_key) {
        const def = (defs.agents || []).find((a) => a.key === node.agent_key);
        return def ? `${def.name} (new)` : node.agent_key;
      }
      return cat.agents[node.agent_id] || node.agent_id || 'no agent';
    }
    if (node.kind === 'script') {
      if (node.command_key) {
        const def = (defs.commands || []).find((c) => c.key === node.command_key);
        return def ? `${def.name} (new)` : node.command_key;
      }
      return node.command_id ? (cat.commands[node.command_id] || node.command_id) : 'inline command';
    }
    if (node.kind === 'subflow') return cat.flows[node.flow_id] || node.flow_id || 'sub-flow';
    return '';
  }

  const DRAFT_KIND_META = {
    agent: { icon: 'agent', color: 'var(--kind-agent)' },
    script: { icon: 'script', color: 'var(--kind-script)' },
    decision: { icon: 'decision', color: 'var(--kind-decision)' },
    approval: { icon: 'approval', color: 'var(--kind-approval)' },
    note: { icon: 'note', color: 'var(--kind-note)' },
    subflow: { icon: 'subflow', color: 'var(--kind-subflow)' },
    foreach: { icon: 'repeat', color: 'var(--kind-foreach)' },
  };

  function draftStreamingSplit(text, inDraftTurn) {
    // Gated on the current toggle: while Draft flow is off, a streaming
    // draft block stays plain text instead of becoming a streaming card.
    if (!state.draftMode) return null;
    const source = String(text || '');
    const re = inDraftTurn
      ? /```(?:flow-draft|flow|draft|json)[ \t]*\n([\s\S]*)$/
      : /```(?:flow-draft|flow|draft)[ \t]*\n([\s\S]*)$/;
    const match = re.exec(source);
    if (!match) return null;
    const rawBlock = match[1] || '';
    // Keep non-draft ```json fences visible during streaming until `"nodes"` shows up.
    const isGenericJson = /```json\b/.test(match[0].slice(0, 10));
    if (isGenericJson && !/"nodes"\s*:/.test(rawBlock)) return null;
    const closeIdx = rawBlock.indexOf('```');
    const jsonPart = closeIdx >= 0 ? rawBlock.slice(0, closeIdx) : rawBlock;
    const afterFence = closeIdx >= 0 ? rawBlock.slice(closeIdx + 3).trim() : '';
    const before = source.slice(0, match.index).trim();
    const labels = [...jsonPart.matchAll(/"label"\s*:\s*"([^"]{1,60})"/g)].map((m) => m[1]).slice(0, 12);
    const keys = [...jsonPart.matchAll(/"(?:agent_key|command_key)"\s*:\s*"([^"]{1,60})"/g)]
      .map((m) => m[1]).slice(0, 12);
    const stepPills = labels.map((l) => `<span class="chip">${esc(l)}</span>`);
    const defPills = keys.map((k) => `<span class="chip proj">new: ${esc(k)}</span>`);
    const card = `<div class="draft-streaming">
      <div class="draft-stream-head">
        <span class="spinner"></span>
        ${icon('flow', 14)}
        <b>${closeIdx >= 0 ? 'Finalizing flow draft…' : 'Drafting flow…'}</b>
        ${labels.length ? `<span class="tiny faint">${labels.length} step${labels.length === 1 ? '' : 's'}</span>` : ''}
      </div>
      ${stepPills.length ? `<div class="draft-stream-pills">${stepPills.join('<span class="draft-stream-arrow">→</span>')}</div>` : ''}
      ${defPills.length ? `<div class="draft-stream-defs">${defPills.join('')}</div>` : ''}
      <details class="draft-stream-raw"><summary class="tiny faint">Raw JSON</summary><pre>${esc(jsonPart.trim())}</pre></details>
    </div>`;
    return { before, afterFence, card };
  }

  function draftTransform(draft, kind) {
    const d = JSON.parse(JSON.stringify(draft));
    const nodes = d.nodes || [];
    const byKey = Object.fromEntries(nodes.map((n) => [String(n.key), n]));
    if (kind === 'parallel') {
      // Drop an ordering edge only when nothing depends on it: not the
      // prompt, not the edge's own condition, not a decision case upstream.
      const dependsOn = (node, fromKey) => String(node.prompt || '')
        .includes(`nodes.${fromKey}.`) || String(node.prompt || '')
        .includes(`nodes.${fromKey} `) || String(node.prompt || '')
        .includes(`nodes.${fromKey}}`);
      d.edges = (d.edges || []).filter((e) => {
        const from = byKey[String(e.from)];
        const to = byKey[String(e.to)];
        if (!from || !to) return false;
        if (from.kind === 'approval' || to.kind === 'approval') return true;
        if (e.condition && e.condition !== 'always') {
          return String(e.condition).includes(`nodes.${e.from}.`)
            || String(e.condition).includes(`nodes.${e.from} `);
        }
        if (dependsOn(to, String(e.from))) return true;
        return (to.cases || []).some((c) => String(c.when || '').includes(`nodes.${e.from}.`));
      });
    } else if (kind === 'gate') {
      const edges = d.edges || [];
      const gated = new Set(edges.filter((e) => byKey[String(e.from)]?.kind === 'approval')
        .map((e) => String(e.to)));
      for (const n of nodes.filter((x) => x.kind === 'script' && !gated.has(String(x.key)))) {
        let gk = `gate_${n.key}`;
        let i = 2;
        while (byKey[gk]) gk = `gate_${n.key}_${i++}`;
        const gate = { key: gk, kind: 'approval', label: `Approve ${n.label || n.key}`,
                       message: `Approve before “${n.label || n.key}” runs` };
        nodes.push(gate);
        byKey[gk] = gate;
        for (const e of edges) if (String(e.to) === String(n.key)) e.to = gk;
        edges.push({ from: gk, to: n.key, condition: 'always' });
      }
      d.edges = edges;
    } else if (kind === 'literals') {
      const maps = (d.definitions?.maps || []).slice()
        .sort((a, b) => JSON.stringify(b.entries || {}).length - JSON.stringify(a.entries || {}).length);
      const applyTo = (obj) => {
        if (!obj || typeof obj !== 'object') return;
        for (const field of ['prompt', 'skill_prompt']) {
          if (typeof obj[field] !== 'string') continue;
          let text = obj[field];
          const used = new Set(obj.map_keys || []);
          for (const m of maps) {
            for (const [name, val] of Object.entries(m.entries || {})) {
              if (val && text.includes(val)) {
                text = text.split(val).join(`${name} (from map ${m.key})`);
                used.add(m.key);
              }
            }
          }
          obj[field] = text;
          if (used.size) obj.map_keys = [...used];
        }
      };
      nodes.forEach(applyTo);
      ((d.definitions || {}).agents || []).forEach(applyTo);
    } else if (kind === 'unmap') {
      nodes.forEach((n) => { delete n.map_keys; });
      ((d.definitions || {}).agents || []).forEach((a) => { delete a.map_keys; });
    }
    return d;
  }

  function draftCardHtml(turn, draft, index) {
    // Defense in depth: never render (or cache) a draft card while the
    // Draft flow toggle is off — extraction is gated too, but a stray call
    // must not resurrect a diagram for a historical draft.
    if (!state.draftMode) return '';
    const uid = `${turn.id}:${index}`;
    draft = state.draftOverrides.get(uid) || draft;
    // The card's scope: the draft's own field, else the scope the turn was
    // queued with (agents forget the field; the prompt section knows).
    const scope = (draft.scope === 'project' || draft.scope === 'global')
      ? draft.scope : (draftTargetOf(turn) || 'global');
    state.draftCards.set(uid, { ...draft, scope, project_id: draftProjectIdOf(turn) });
    // Execution order from the graph itself (notes out, cycles flagged) —
    // the card no longer pretends a loop is a DAG.
    const exec = draftExecutionOrder(draft);
    const order = exec.order;
    const edges = exec.edges;
    const byKey = {};
    (draft.nodes || []).forEach((n, i) => { byKey[String(n.key || `step${i + 1}`)] = n; });
    const inputs = [...new Set((draft.nodes || [])
      .flatMap((n) => [...String(n.prompt || '').matchAll(/\{\{\s*inputs\.([\w]+)/g),
                       ...String(n.command || '').matchAll(/\{\{\s*inputs\.([\w]+)/g)])
      .map((m) => m[1]))];
    const savedId = state.savedDrafts.get(uid);
    const targetProject = (projects || []).find((p) => p.id === draftProjectIdOf(turn));
    const scopeChip = scope === 'project'
      ? `<span class="chip proj">${icon('folder', 11)}<span class="chip-lbl">${esc(targetProject?.name || state.session?.project_name || 'Project')}</span></span>`
      : `<span class="chip glob">${icon('globe', 11)}<span class="chip-lbl">Global library</span></span>`;
    const catalogAgentNames = new Set(catalogAgentNameList(state.draftCatalog));
    const nodeMapPreview = (node) => {
      const keys = node.map_keys || [];
      if (!keys.length) return '';
      const defAgent = node.agent_key
        ? (draft.definitions?.agents || []).find((a) => a.key === node.agent_key) : null;
      const reusedAgent = defAgent && catalogAgentNames.has(defAgent.name);
      if (!node.agent_id && !reusedAgent) return '';
      const text = keys.map((k) => {
        const m = (draft.definitions?.maps || []).find((x) => x.key === k);
        return m ? draftMapSectionJs(m) : `Shared map "${k}" (from the registry)`;
      }).join('\n\n');
      return `<details class="draft-step-detail draft-map-preview"><summary>appended map context</summary><pre class="draft-prompt">${esc(text)}</pre></details>`;
    };
    const stepDetailHtml = (node, kind) => {
      if (kind === 'decision' && Array.isArray(node.cases) && node.cases.length) {
        const rows = node.cases.map((c) => `${esc(c.label || 'case')}: ${esc(c.when || '')}`).join('\n');
        return `<details class="draft-step-detail"><summary>cases (${node.cases.length})</summary><pre class="draft-prompt">${rows}</pre></details>`;
      }
      if (kind === 'note' && node.note) {
        return `<details class="draft-step-detail"><summary>note</summary><pre class="draft-prompt prose">${esc(node.note)}</pre></details>`;
      }
      if (kind === 'approval' && node.message) {
        return `<details class="draft-step-detail"><summary>approval message</summary><pre class="draft-prompt prose">${esc(node.message)}</pre></details>`;
      }
      if (kind === 'script' && node.command) {
        return `<details class="draft-step-detail"><summary>command</summary><pre class="draft-prompt">${esc(node.command)}</pre></details>`;
      }
      const detail = node.prompt || node.command || node.message || node.note || '';
      if (!detail) return '';
      const label = kind === 'agent' ? 'prompt' : 'details';
      return `<details class="draft-step-detail"><summary>${label}</summary><pre class="draft-prompt prose">${esc(detail)}</pre></details>`;
    };
    const steps = order.map((keyName, stepIdx) => {
      const node = byKey[keyName];
      const kind = node.kind || 'agent';
      const meta = DRAFT_KIND_META[kind] || DRAFT_KIND_META.agent;
      const outEdges = edges.filter((e) => String(e.from) === keyName)
        .map((e) => `<span class="chip draft-edge-chip">→ ${esc(byKey[String(e.to)]?.label || e.to)}${e.condition && e.condition !== 'always' ? ` · ${esc(e.condition)}` : ''}</span>`)
        .join('');
      const ref = draftRefName(node, draft);
      return `<li class="draft-step">
        <span class="draft-step-n">${stepIdx + 1}</span>
        <div class="draft-step-body">
          <div class="draft-step-head">
            <span class="draft-step-kind" style="color:${meta.color}" title="${esc(kind)}">${icon(meta.icon, 13)}</span>
            <b>${esc(node.label || keyName)}</b>
            <span class="chip">${esc(kind)}</span>
            ${ref ? `<span class="chip dim">${esc(ref)}</span>` : ''}
          </div>
          ${outEdges ? `<div class="draft-step-edges">${outEdges}</div>` : ''}
          ${stepDetailHtml(node, kind)}
          ${nodeMapPreview(node)}
        </div>
      </li>`;
    }).join('');
    const defs = draft.definitions || {};
    const defAgents = defs.agents || [];
    const defCommands = defs.commands || [];
    const defMaps = defs.maps || [];
    const hasDefs = !!(defAgents.length || defCommands.length || defMaps.length);
    const mapUsers = (keyName) => [...new Set([
      ...defAgents.filter((a) => (a.map_keys || []).includes(keyName)).map((a) => a.name || a.key),
      ...(draft.nodes || []).filter((n) => (n.map_keys || []).includes(keyName))
        .map((n) => n.label || n.key),
    ])];
    const existingMapKeys = new Set((state.draftCatalog || {}).sharedMaps || []);
    const existingAgentNames = new Set(catalogAgentNameList(state.draftCatalog));
    const envCarriesValues = (a) => (a.env_sets || [])
      .some((s) => (s.vars || []).some((v) => v.value));
    // Lint: a step prompt naming a map value literally, without using the map,
    // means the rendered map section will NOT be appended to that step.
    const nodeCoveredMaps = (node) => {
      const covered = new Set(node.map_keys || []);
      if (node.agent_key) {
        const def = defAgents.find((a) => a.key === node.agent_key);
        (def?.map_keys || []).forEach((k) => covered.add(k));
      }
      return covered;
    };
    const litWarnings = [];
    for (const node of draft.nodes || []) {
      const promptText = String(node.prompt || '');
      if (!promptText || !defMaps.length) continue;
      const covered = nodeCoveredMaps(node);
      for (const m of defMaps) {
        if (covered.has(m.key)) continue;
        const hit = Object.values(m.entries || {})
          .find((v) => v && v.length >= 5 && promptText.includes(v));
        if (hit) {
          litWarnings.push(`Step "${node.label || node.key}" names ${hit} literally`
            + ` but does not use map "${m.key}" — the map will not be appended to it.`
            + ' Add the map to the step/agent map_keys or refer to the key instead.');
        }
      }
    }
    const litWarningsHtml = litWarnings.length
      ? `<div class="notice warn tiny draft-lit-warn">${litWarnings
        .map((w) => `<div>${esc(w)}</div>`).join('')}</div>` : '';
    // Validation + layout, computed at card render (not at save): the user
    // accepts the same drawing the save stores, and blocking errors disable
    // the Save button before anything is sent.
    const validation = validateDraft(draft);
    const dropped = droppedDraftItems(draft);
    const layoutNodes = (draft.nodes || []).map((node, i) => ({
      ...node, key: String(node?.key || `step${i + 1}`),
    }));
    const layout = applyLayout(layoutNodes, edges);
    state.draftLayouts.set(uid, layout);
    const blocking = validation.errors.length > 0;
    // Across repair rounds every card stays visible; mark the best so far
    // (fewest blocking problems) instead of silently discarding the rest.
    const bestUid = state.draftCards.size > 1
      ? pickBestDraft([...state.draftCards.entries()].map(([k, v]) => {
          const r = validateDraft(v);
          return { uid: k, errors: r.errors.length, warnings: r.warnings.length };
        })) : null;
    const repairRounds = state.draftRepairRounds.get(uid) || 0;
    const issuesHtml = (blocking || validation.warnings.length || dropped.length)
      ? `<div class="draft-issues">
        ${validation.errors.map((e) => `<div class="draft-issue err">✗ ${esc(e)}</div>`).join('')}
        ${validation.warnings.map((w) => `<div class="draft-issue warn">⚠ ${esc(w)}</div>`).join('')}
        ${dropped.map((d) => `<div class="draft-issue warn">⚠ dropped: ${esc(d)}</div>`).join('')}
        ${exec.hasCycle ? '<div class="draft-issue warn">⚠ the graph has a cycle — '
          + 'levels show the longest path; the loop is drawn as drawn.</div>' : ''}
      </div>` : '';
    const metrics = layout.metrics;
    const previewHtml = layoutNodes.length
      ? `<div class="draft-preview-wrap">
          <div class="draft-preview-head tiny faint">
            <span>Preview — the layout that will be saved</span>
            <span>${esc(layout.strategy?.label || '')}</span>
            ${metrics ? `<span>${metrics.crossings} crossing${metrics.crossings === 1 ? '' : 's'}
              · ${metrics.overlaps} overlap${metrics.overlaps === 1 ? '' : 's'}
              · fit ${Math.round(metrics.fitZoom * 100)}%</span>` : ''}
          </div>
          <div class="draft-preview" data-draft-preview="${esc(uid)}"></div>
        </div>` : '';
    const declaredInputs = Array.isArray(draft.inputs) ? draft.inputs : [];
    const inputsHtml = declaredInputs.length
      ? `<div class="tiny faint draft-inputs">Declared inputs (checklist before the first run): `
        + declaredInputs.map((i) => `<code>{{ inputs.${esc(i?.name ?? i)} }}</code>`
          + (i?.description ? ` — ${esc(i.description)}` : '')).join(' · ') + '</div>'
      : (inputs.length ? `<div class="tiny faint draft-inputs">Run inputs: ${inputs.map((n) => `<code>{{ inputs.${esc(n)} }}</code>`).join(' ')}</div>` : '');
    const diffHtml = (() => {
      let prev = null;
      for (const [k2, v2] of state.draftCards) {
        if (k2 === uid) break;
        prev = state.draftOverrides.get(k2) || v2;
      }
      if (!prev) return '';
      const lines = [];
      const pNodes = Object.fromEntries((prev.nodes || []).map((n) => [String(n.key), n]));
      const cNodes = Object.fromEntries((draft.nodes || []).map((n) => [String(n.key), n]));
      for (const k of Object.keys(cNodes)) {
        if (!pNodes[k]) lines.push(`+ step “${cNodes[k].label || k}”`);
        else if ((pNodes[k].prompt || '') !== (cNodes[k].prompt || '')) {
          lines.push(`~ step “${cNodes[k].label || k}” prompt changed`);
        }
      }
      for (const k of Object.keys(pNodes)) {
        if (!cNodes[k]) lines.push(`− step “${pNodes[k].label || k}”`);
      }
      const defKeys = (d2, kind) => new Set((((d2 || {}).definitions || {})[kind] || []).map((x) => x.key));
      for (const kind of ['agents', 'commands', 'maps']) {
        for (const k of defKeys(draft, kind)) {
          if (!defKeys(prev, kind).has(k)) lines.push(`+ ${kind.slice(0, -1)} “${k}”`);
        }
        for (const k of defKeys(prev, kind)) {
          if (!defKeys(draft, kind).has(k)) lines.push(`− ${kind.slice(0, -1)} “${k}”`);
        }
      }
      return lines.length
        ? `<details class="draft-diff"><summary class="tiny faint">Changes vs previous draft (${lines.length})</summary>`
          + `<div class="draft-diff-list">${lines.map((l) => {
            const cls = l.startsWith('+') ? 'draft-diff-add' : l.startsWith('−') ? 'draft-diff-del' : 'draft-diff-mod';
            return `<div class="${cls}">${esc(l)}</div>`;
          }).join('')}</div></details>` : '';
    })();
    const defCheck = (kind, d, sub) => `<label class="draft-def">`
      + `<input type="checkbox" data-def-check="${kind}:${esc(d.key)}" checked>`
      + `<span class="draft-def-body"><span class="draft-def-title"><b>${esc(d.name || d.key)}</b><span class="chip">${esc(kind)}</span></span>`
      + `<span class="draft-def-meta">${sub}</span></span></label>`;
    const attachRow = (a) => (a.map_keys?.length && existingAgentNames.has(a.name))
      ? `<label class="draft-def draft-attach"><input type="checkbox" data-attach-map="${esc(a.key)}">`
        + `<span class="tiny faint">also append the map(s) to the existing agent “${esc(a.name)}”</span></label>` : '';
    const mapSectionFor = (keyName) => {
      const m = defMaps.find((x) => x.key === keyName);
      return m ? draftMapSectionJs(m) : `Shared map "${keyName}" (from the registry)`;
    };
    const skillPreview = (a) => {
      let text = a.skill_prompt || '';
      for (const mk of a.map_keys || []) {
        const section = mapSectionFor(mk);
        text = text.trim() ? `${text.replace(/\s+$/, '')}\n\n${section}` : section;
      }
      return text.trim()
        ? `<details class="draft-step-detail ml-22"><summary>final skill_prompt preview</summary><pre class="draft-prompt prose">${esc(text)}</pre></details>` : '';
    };
    const defsHtml = hasDefs ? `<div class="draft-defs">
      <div class="draft-sec-title">Missing definitions · ${scope === 'project' ? 'created in the chosen project' : 'created in the global library'} on save</div>
      ${defMaps.map((m) => `<div class="draft-def">
        <span class="draft-step-kind text-faint mt-2">${icon('link', 13)}</span>
        <span class="draft-def-body">
          <span class="draft-def-title"><b>${esc(m.key)}</b><span class="chip">shared map</span>${existingMapKeys.has(m.key) ? '<span class="chip ok">existing</span>' : ''}</span>
          <span class="draft-def-meta">${esc(m.path || '—')} · ${Object.keys(m.entries || {}).length} entries · used by ${mapUsers(m.key).map(esc).join(', ') || '—'}${existingMapKeys.has(m.key) ? ' · stored version will be reused' : ''}</span>
        </span>
      </div>`).join('')}
      ${defAgents.map((a) => defCheck('agent', a,
        `${esc(a.engine || '')}${a.model ? ` / ${esc(a.model)}` : ''}`
        + `${a.files?.length ? ` · ${a.files.length} file(s)` : ''}`
        + `${a.map_keys?.length ? ` · maps: ${esc(a.map_keys.join(', '))}` : ''}`
        + `${envCarriesValues(a) ? ' <span class="chip warn">contains env values</span>' : ''}`) + attachRow(a) + skillPreview(a)).join('')}
      ${defCommands.map((c) => defCheck('command', c,
        `<span class="mono">${esc((c.command || '').slice(0, 90))}</span>`)).join('')}
    </div>` : '';
    const applied = state.appliedDrafts.get(uid);
    const appliedHtml = applied ? `<div class="tiny faint">${[
      applied.agents?.length ? `Agents: ${applied.agents.map((a) => `${esc(a.name)}${a.reused ? ' (reused)' : ' (new)'}`).join(', ')}` : '',
      applied.commands?.length ? `Commands: ${applied.commands.map((c) => `${esc(c.name)}${c.reused ? ' (reused)' : ' (new)'}`).join(', ')}` : '',
      applied.maps?.length ? `Maps: ${applied.maps.map((m) => `${esc(m.key)}${m.reused ? ' (existing)' : ''} → ${esc(m.used_by.join(', ') || '—')}`).join(', ')}` : '',
    ].filter(Boolean).join(' · ')}</div>`
      + (applied.warnings || []).map((w) => `<div class="tiny faint">Warning: ${esc(w)}</div>`).join('')
      + (applied.dropped || []).map((d) => `<div class="tiny faint">Dropped: ${esc(d)}</div>`).join('') : '';
    const hasFoot = !!(inputs.length || appliedHtml || !savedId);
    return `<div class="draft-card" data-draft-card="${esc(uid)}">
      <div class="draft-head">
        <div class="draft-head-main">
          <div class="draft-title-row">
            ${icon('flow', 15)}
            <b>${esc(draft.name || 'Untitled flow')}</b>
            ${bestUid === uid ? '<span class="chip ok">best draft so far</span>' : ''}
            ${scopeChip}
            <span class="badge">${order.length} step${order.length === 1 ? '' : 's'}</span>
          </div>
          ${draft.description ? `<div class="tiny muted draft-desc">${esc(draft.description)}</div>` : ''}
        </div>
        <span class="draft-head-act">${savedId
          ? `<a class="btn small" href="#/flows/${esc(savedId)}">Open in editor</a>`
          : `<button class="btn small primary" data-act="draft-save" data-turn="${turn.id}" data-draft="${esc(uid)}"${blocking ? ' disabled title="Fix the blocking problems first"' : ''}>${hasDefs ? 'Create missing & save flow' : 'Save as flow'}</button>`}
          ${blocking && !savedId ? `<button class="btn small" data-act="draft-repair" data-turn="${turn.id}" data-draft="${esc(uid)}"${repairRounds >= 3 ? ' disabled title="Repair rounds exhausted"' : ''}>Ask model to fix (${repairRounds}/3)</button>` : ''}</span>
      </div>
      ${previewHtml}
      ${issuesHtml}
      <ol class="draft-steps">${steps}</ol>
      ${defsHtml}
      ${litWarningsHtml}
      ${diffHtml}
      ${savedId ? '' : `<div class="row draft-transforms"><span class="tiny faint draft-transforms-lbl">Tidy:</span>
        <button class="btn tiny" data-transform="parallel">Parallelize independent steps</button>
        <button class="btn tiny" data-transform="gate">Approval before scripts</button>
        <button class="btn tiny" data-transform="literals">Literals → map keys</button>
        <button class="btn tiny" data-transform="unmap">Detach maps</button>
        ${state.draftUndo.has(uid) ? '<button class="btn tiny" data-act="draft-undo" data-draft="' + esc(uid) + '">Undo Tidy</button>' : ''}</div>`}
      ${hasFoot ? `<div class="draft-foot">
        ${inputsHtml}
        ${appliedHtml}
        ${savedId ? '' : '<div class="tiny faint">Not saved yet — saving adds it to the Flows list.</div>'}
      </div>` : ''}
      <div class="draft-err tiny"></div>
    </div>`;
  }

  function turnHtml(turn, events) {
    // The transcript is ONE chronological timeline: every reasoning block, text
    // segment and tool card is rendered exactly where the agent produced it —
    // thinking → text → tools → thinking → … in the order of the events.
    const byCall = {};
    const flow = [];      // {kind:'text'|'think'|'tool'|'notice', …} in event order
    const changes = [];
    let anyText = false;
    let thinkStep = 0;
    let lastThink = -1;
    // A partial stream repeats its text as a full `message` event too — when
    // deltas exist, only they build the text (the same rule as before).
    const hasDeltas = events.some((e) => e.type === 'message.delta');
    // A "reconnecting" notice is transient: it lives only until the next
    // real event (the CLI reconnected and carries on) — then it is gone.
    const dropTransients = () => {
      for (let i = flow.length - 1; i >= 0; i--) {
        if (flow[i].transient) flow.splice(i, 1);
      }
    };
    for (const event of events) {
      const payload = event.payload || {};
      const isReconnecting = event.type === 'info' && payload.level === 'reconnecting';
      if (!isReconnecting) dropTransients();
      if (event.type === 'message.delta' || (event.type === 'message' && !hasDeltas)) {
        const chunk = payload.text || '';
        if (!chunk) continue;
        const last = flow[flow.length - 1];
        if (last && last.kind === 'text') last.text += (event.type === 'message' ? '\n\n' : '') + chunk;
        else flow.push({ kind: 'text', text: chunk });
        anyText = true;
      } else if (event.type === 'reasoning') {
        const thought = payload.text || '';
        if (!thought) continue;
        // Some CLIs stream reasoning token by token (Copilot) — consecutive
        // deltas are one block, not one collapsible per token. Whole-block
        // engines (Claude/Codex) emit one event per block, unaffected.
        const last = flow[flow.length - 1];
        if (last && last.kind === 'think') last.text += thought;
        else flow.push({ kind: 'think', text: thought, step: thinkStep++ });
        lastThink = flow.length - 1;
      } else if (event.type === 'tool.call') {
        const card = { tool: payload.tool || 'tool', input: payload.input, result: null, isError: false };
        flow.push({ kind: 'tool', card });
        if (payload.call_id) byCall[payload.call_id] = card;
      } else if (event.type === 'tool.result') {
        // The result belongs to its call — it shows up inside the card, at the
        // place where the call was made, not at the end of the message.
        const card = byCall[payload.call_id];
        if (card) { card.result = payload.text; card.isError = payload.is_error; }
        else flow.push({ kind: 'tool', card: { tool: 'result', input: null, result: payload.text, isError: payload.is_error } });
      } else if (event.type === 'file.change') {
        changes.push(payload);
      } else if (event.type === 'error') {
        flow.push({ kind: 'notice', level: 'err', message: payload.message || payload.subtype || 'error' });
      } else if (event.type === 'info' && payload.level === 'warning') {
        flow.push({ kind: 'notice', level: 'warn', message: payload.message });
      } else if (isReconnecting) {
        dropTransients();   // only the latest reconnect attempt shows
        flow.push({ kind: 'notice', level: 'warn', message: payload.message, transient: true });
      } else if (event.type === 'info' && payload.attached) {
        flow.push({ kind: 'attached', names: payload.attached });   // the agent's files
      } else if (event.type === 'turn.failed') {
        flow.push({ kind: 'notice', level: 'err', message: payload.message || 'the turn failed' });
      }
    }

    const isActive = ACTIVE.includes(turn.status);
    const isCollapsed = !isActive && state.collapsed.has(turn.id);
    const variants = !isActive && turn.status === 'succeeded' ? regenerateVariants(turn) : null;
    if (!isActive) dropTransients();   // a finished turn keeps no reconnecting notice
    // Draft rendering follows the current toggle, not the turn's history:
    // with Draft flow off, historical draft turns render as plain text.
    const isDraftTurn = !!state.draftMode && !!draftTargetOf(turn);
    const hasDraft = state.draftMode && !isActive && flow.some((item) => item.kind === 'text'
      && draftParse(item.text, turn).length);
    const shownPrompt = md(userTextOf(turn.prompt));
    const lastEvent = events[events.length - 1];
    const thinkingNow = !thinkHidden() && isActive && !!lastEvent && lastEvent.type === 'reasoning';
    const lastIdx = flow.length - 1;

    const flowHtml = flow.map((item, index) => {
      if (item.kind === 'text') {
        // Only the segment that is still receiving deltas gets the blinking cursor.
        if (isActive) {
          const split = draftStreamingSplit(item.text, isDraftTurn);
          if (split) {
            return `${split.before ? `<div class="body-text">${md(split.before)}</div>` : ''}`
              + split.card
              + `${split.afterFence ? `<div class="body-text ${index === lastIdx ? 'cursor' : ''}">${esc(split.afterFence)}</div>` : ''}`;
          }
          return `<div class="body-text ${index === lastIdx ? 'cursor' : ''}">${esc(item.text)}</div>`;
        }
        if (state.draftMode) {
          const { drafts, prose } = extractDraftBlocks(item.text, turn);
          if (drafts.length) {
            return `${prose ? `<div class="body-text">${md(prose)}</div>` : ''}`
              + drafts.map((draft, i) => draftCardHtml(turn, draft, i)).join('');
          }
        }
        return `<div class="body-text">${md(item.text)}</div>`;
      }
      if (item.kind === 'think') {
        if (thinkHidden()) return '';
        // The last block keeps pulsing while the turn runs — proof that the agent is thinking.
        const live = isActive && index === lastThink;
        const open = live;   // collapsed by default; only the running turn's current block shows
        return `<details class="think ${live ? 'live' : ''}" ${open ? 'open' : ''}>
          <summary>${icon('brain', 14)} ${live ? 'thinking' : 'reasoning'}
            <span class="meta">${item.text.length} ch.${item.step ? ` · step ${item.step + 1}` : ''}</span>
            ${live ? '<span class="dots"><span>.</span><span>.</span><span>.</span></span>' : ''}
          </summary>
          <div class="think-body">${esc(capThink(item.text))}</div>
        </details>`;
      }
      if (item.kind === 'tool') {
        if (flow[index - 1]?.kind === 'tool') return '';
        let end = index + 1;
        while (flow[end]?.kind === 'tool') end++;
        const calls = flow.slice(index, end);
        const cards = calls.map(({ card }, offset) => `<details class="tool" data-tool-key="call-${index + offset}">
            <summary>${icon('tool', 13)} <b>${esc(card.tool)}</b>
              ${card.isError ? '<span class="tool-error">Failed</span>' : ''}
              <span class="faint mono fs-11">${esc(summarizeInput(card.input))}</span>
            </summary>
            <div class="tools-body">${esc(prettyInput(card.input))}${card.result ? `\n\n── result ──\n${esc(card.result)}` : ''}</div>
          </details>`).join('');
        if (calls.length === 1) return cards;
        const errors = calls.filter(({ card }) => card.isError).length;
        return `<details class="tool-group" data-tool-key="group-${index}">
          <summary>${calls.length} tool calls${errors ? ` · <span class="tool-error">${errors} failed</span>` : ''}</summary>
          ${cards}</details>`;
      }
      if (item.kind === 'attached') return `<div class="notice">${attachedLine(item.names)}</div>`;
      return `<div class="notice ${item.level}">${esc(item.message)}</div>`;
    }).join('');

    const waitingHtml = thinkingNow
      ? '<div class="thinking">the agent is thinking…</div>' : '';

    const userChips = (opts) => {
      const chips = [
        ...(opts.withDraft && isDraftTurn ? [(() => {
          const tgt = draftTargetOf(turn);
          return `<span class="chip ${tgt === 'project' ? 'proj' : 'glob'}">${icon(tgt === 'project' ? 'folder' : 'globe', 10)} draft flow · ${esc(tgt)}</span>`;
        })()] : []),
        ...(turn.checkpoint ? ['<span class="chip on">checkpoint</span>'] : []),
        ...(turn.pinned ? [`<span class="chip">${icon('pin', 11)} pinned</span>`] : []),
        ...(opts.withFork && turn.fork_of_id ? ['<span class="chip">regenerated · branch</span>'] : []),
        ...((turn.prompt || '').startsWith('<branch-context>') ? ['<span class="chip">branched · context seeded</span>'] : []),
      ];
      return chips.length ? `<div class="msg-chips row wrap">${chips.join('')}</div>` : '';
    };

    if (isCollapsed) {
      const lastText = [...flow].reverse().find((i) => i.kind === 'text');
      const lastThinkItem = [...flow].reverse().find((i) => i.kind === 'think');
      const firstTool = flow.find((i) => i.kind === 'tool');
      const preview = (
        (lastText && lastText.text) || (turn.result_text || '')
        || (lastThinkItem && lastThinkItem.text)
        || (firstTool ? `${firstTool.card.tool}: ${JSON.stringify(firstTool.card.input || '').slice(0, 140)}` : '')
      ).replace(/\s+/g, ' ').trim().slice(0, 180);
      return `
      <div class="msg user">
        <div class="who">${icon('user', 14)}</div>
        <div class="bubble"><div class="body-text">${shownPrompt}</div>
          ${userChips({ withDraft: false, withFork: false })}
          ${attachChipsForTurn(turn)}
          ${branchpointsHtml(turn)}
        </div>
      </div>
      <div class="msg">
        <div class="who agent-who"${state.agent.color ? ` style="border-color:${esc(state.agent.color)}66"` : ''}>${state.agent.emoji ? esc(state.agent.emoji) : icon('agent', 14)}</div>
        <div class="bubble">
          <div class="tiny faint truncate">${esc(preview || '(no reply text)')}</div>
          <div class="msg-foot row wrap">
            ${statusBadge(turn.status)}
            ${turn.checkpoint ? `<span class="chip on">checkpoint</span>` : ''}
            <div class="right row gap-6">
              <button class="btn small ghost" data-act="collapse" data-turn="${turn.id}" title="Expand this turn">${icon('chevronUp', 12)} Expand</button>
              <button class="btn small ghost${turn.pinned ? ' on' : ''}" data-act="pin" data-turn="${turn.id}" title="${turn.pinned ? 'Unpin this turn' : 'Pin this turn'}">${icon('pin', 12)}</button>
            </div>
          </div>
        </div>
      </div>`;
    }

    return `
      <div class="msg user">
        <div class="who">${icon('user', 14)}</div>
        <div class="bubble"><div class="body-text">${shownPrompt}</div>
          ${userChips({ withDraft: true, withFork: true })}
          ${branchpointsHtml(turn)}
          ${attachChipsForTurn(turn)}
          ${turn.status === 'queued' ? `<div class="msg-foot row">
            <span class="tiny faint">waiting in the queue${turn.waiting_for ? ` — ${esc(turn.waiting_for)}` : ''}</span>
            <div class="right row"><button class="btn small ghost"
              data-act="edit-prompt" data-turn="${turn.id}">edit</button>
              <button class="btn small danger" data-act="delete-turn" data-turn="${turn.id}">delete</button></div>
          </div>` : ''}
        </div>
      </div>
      <div class="msg">
        <div class="who agent-who"${state.agent.color ? ` style="border-color:${esc(state.agent.color)}66"` : ''}>${state.agent.emoji ? esc(state.agent.emoji) : icon('agent', 14)}</div>
        <div class="bubble">
          ${approvalsHtml(turn)}
          ${structuredArtifactsHtml(turn)}
          <div class="turn-flow">
            ${flowHtml}
            ${state.draftMode && isDraftTurn && !isActive && !hasDraft ? `<div class="notice warn mt-8">No flow draft in this reply — the agent did not print a draft block. Ask it to print the full draft now (and check the target catalog has usable agents/commands).</div>` : ''}
            ${isActive && !anyText ? (waitingHtml || `<div class="thinking">${
              turn.status === 'queued' ? 'waiting to start…' : 'agent is working…'}</div>`) : ''}
          </div>
          ${changes.length ? `<div class="tiny faint mt-8">file changes: ${changes.length}</div>` : ''}
          <div class="msg-foot row wrap">
            ${statusBadge(turn.status)}
            ${turn.cost_usd ? `<span class="chip">${money(turn.cost_usd)}</span>` : ''}
            ${turn.tokens_in || turn.tokens_out ? `<span class="chip">${turn.tokens_in ?? 0} in · ${turn.tokens_out ?? 0} out tokens</span>` : ''}
            ${turn.started_at ? `<span class="chip">${fmtDuration(turn.started_at, turn.finished_at)}</span>` : ''}
            ${turn.engine_version ? `<span class="chip mono">${esc(turn.engine_version)}</span>` : ''}
          </div>
          <div class="turn-actions row wrap">
            ${variants ? `<span class="row gap-2 items-center mr-auto" title="All answers to this prompt — including regenerations of regenerations">
              <button class="btn small ghost" data-act="variant-prev" data-turn="${turn.id}" title="Previous answer">‹</button>
              <span class="tiny faint">${variants.index + 1}/${variants.total}</span>
              <button class="btn small ghost" data-act="variant-next" data-turn="${turn.id}" title="Next answer">›</button>
            </span>` : ''}
            ${turn.diff_stat ? `<button class="btn small ghost" data-act="diff" data-turn="${turn.id}">Diff</button>` : ''}
            <button class="btn small ghost" data-act="log" data-turn="${turn.id}">Log</button>
            ${!isActive && turn.worktree_branch && turn.worktree_branch !== '(detached)'
              ? `<button class="btn small ghost" data-act="merge" data-turn="${turn.id}" title="Merge the worktree of this turn into the repository">Merge into repo</button>` : ''}
            ${!isActive && (turn.status === 'failed' || turn.status === 'cancelled' || turn.status === 'timeout')
              ? `<button class="btn small" data-act="retry" data-turn="${turn.id}">Retry</button>` : ''}
            ${!isActive && turn.status === 'succeeded'
              ? `<button class="btn small ghost" data-act="regenerate" data-turn="${turn.id}"
                  title="Run this prompt again on a NEW branch — this answer stays untouched, and later messages continue on the new branch">Regenerate</button>` : ''}
            ${!isActive ? `<button class="btn small ghost" data-act="branch-from" data-turn="${turn.id}"
                  title="Start a new branch right after this turn and continue the conversation from here">${icon('branch', 12)} Branch</button>` : ''}
            ${!isActive ? `<button class="btn small ghost" data-act="copy-reply" data-turn="${turn.id}" title="Copy this reply">${icon('copy', 12)}</button>` : ''}
            ${!isActive ? `<button class="btn small ghost${turn.pinned ? ' on' : ''}" data-act="pin" data-turn="${turn.id}" title="${turn.pinned ? 'Unpin this turn' : 'Pin this turn'}">${icon('pin', 12)}</button>` : ''}
            ${!isActive && turn.status === 'succeeded'
              ? `<button class="btn small ghost" data-act="compare" data-turn="${turn.id}" title="Compare with another branch's answer to the same prompt">Compare</button>` : ''}
            ${!isActive && copilotFeature('explain') ? `<button class="btn small ghost" data-act="explain" data-turn="${turn.id}" title="Helper: explain this turn in plain language">${icon('sparkles', 12)} Explain</button>` : ''}
            ${!isActive && copilotFeature('tasks') ? `<button class="btn small ghost" data-act="tasks" data-turn="${turn.id}" title="Helper: extract next steps as a ready prompt">Next steps</button>` : ''}
            ${!isActive ? `<button class="btn small ghost" data-act="collapse" data-turn="${turn.id}" title="Collapse this turn to a one-line preview">${icon('chevronDown', 12)} Collapse</button>` : ''}
            ${!isActive ? `<button class="btn small ghost" data-act="fork-session" data-turn="${turn.id}" title="Continue from this turn in a brand-new chat (context carried over)">${icon('branch', 12)} New chat</button>` : ''}
            ${!isActive ? `<button class="btn small danger" data-act="delete-turn" data-turn="${turn.id}" title="Delete this turn from the transcript (files already changed stay changed)">Delete</button>` : ''}
            ${isActive ? `<button class="btn small danger" data-act="cancel" data-turn="${turn.id}">Stop</button>` : ''}
          </div>
          ${turn.error ? `<div class="notice err mt-8">${esc(turn.error)}</div>` : ''}
        </div>
      </div>`;
  }

  // Why a turn waits (a limit, a busy chat or machine) only the server knows, and
  // it may change: ask again for as long as something here is queued.
  function watchQueue(delay = 1200) {
    clearTimeout(state.queueTimer);
    if (!state.turns.some((t) => t.status === 'queued')) return;
    state.queueTimer = setTimeout(async () => {
      if (ctx.stale) return;
      try {
        const data = await api.get(`/api/sessions/${sessionId}`);
        if (ctx.stale) return;
        (data.turns || []).forEach((fresh) => {
          const turn = state.turns.find((t) => t.id === fresh.id);
          if (turn?.status !== 'queued' || fresh.status !== 'queued') return;
          if ((turn.waiting_for || '') === (fresh.waiting_for || '')) return;
          turn.waiting_for = fresh.waiting_for;
          scheduleRender(turn);
        });
      } catch (err) {
        console.warn('[chat] could not look at the queue', err);
      }
      watchQueue(4000);
    }, delay);
  }

  // Events may arrive twice (HTTP + WebSocket replay) — we merge them by `seq`,
  // otherwise the same text shows up twice.
  function mergeEvents(turnId, incoming) {
    const current = state.events.get(turnId) || [];
    const seen = new Set(current.map((e) => e.seq));
    incoming.forEach((event) => {
      if (event.seq !== undefined && seen.has(event.seq)) return;
      current.push(event);
      if (event.seq !== undefined) seen.add(event.seq);
    });
    current.sort((a, b) => (a.seq || 0) - (b.seq || 0));
    state.events.set(turnId, current);
  }

  function openSocket(turn) {
    if (state.sockets.has(turn.id)) return;
    const events = state.events.get(turn.id) || [];
    const since = events.length ? Math.max(...events.map((e) => e.seq || 0)) : 0;
    const socket = connectSocket(`/ws/turns/${turn.id}?since=${since}`);
    state.sockets.set(turn.id, socket);
    const turnId = turn.id;

    socket.onmessage = (message) => {
      const data = JSON.parse(message.data);
      // `load()` replaces the turn objects while the socket stays open
      turn = state.turns.find((t) => t.id === turnId) || turn;
      if (data.kind === 'replay') {
        mergeEvents(turn.id, (data.events || []).map(
          (e) => ({ type: e.type, payload: e.payload, seq: e.seq })));
        if (data.status) turn.status = data.status;
        scheduleRender(turn);
      } else if (data.kind === 'event') {
        mergeEvents(turn.id, [{ type: data.type, payload: data.payload, seq: data.seq }]);
        if (turn.status === 'queued') turn.status = 'running';
        scheduleRender(turn);
      } else if (data.kind === 'approval.requested' || data.kind === 'approval.decided') {
        const row = data.approval;
        const list = (state.approvals.get(row.turn_id) || []).filter((r) => r.id !== row.id);
        list.push(row);
        state.approvals.set(row.turn_id, list);
        scheduleRender(turn);
      } else if (data.kind === 'started') {
        turn.status = 'running';
        scheduleRender(turn);
      } else if (data.kind === 'status') {
        turn.status = data.status;
        if (data.error) turn.error = data.error;
        scheduleRender(turn);
        if (!ACTIVE.includes(data.status)) {
          socket.close();
          state.sockets.delete(turn.id);
          setTimeout(() => load({ keepScroll: true }), 350);
        }
      }
    };
    socket.onclose = () => {
      if (state.sockets.get(turnId) === socket) state.sockets.delete(turnId);
      if (ACTIVE.includes(turn.status)) setTimeout(() => load({ keepScroll: true }), 1500);
    };
    socket.onerror = () => socket.close();
  }

  /** Drop what the page holds of a turn — a retry numbers its events from 1 again,
   *  so the old ones would hide the new output. */
  function forgetTurn(turnId) {
    const socket = state.sockets.get(turnId);
    if (socket) {
      socket.onmessage = null;
      socket.onclose = null;
      socket.close();
    }
    state.sockets.delete(turnId);
    state.events.delete(turnId);
    state.approvals.delete(turnId);
    forgetFiles(turnId);
  }

  function scheduleRender(turn) {
    if (state.pendingRender.has(turn.id)) return;
    state.pendingRender.add(turn.id);
    requestAnimationFrame(() => {
      state.pendingRender.delete(turn.id);
      renderTurnBody(paneEl.querySelector(`[data-turn="${turn.id}"]`), turn);
    });
  }

  function bind() {
    // One delegated listener for the copy buttons md.js puts on code blocks
    // (bind() re-runs on every redraw — guard so it attaches exactly once).
    if (!paneEl._codeCopyBound) {
      paneEl._codeCopyBound = true;
      paneEl.addEventListener('click', async (ev) => {
        const btn = ev.target.closest('[data-copy-code]');
        if (!btn) return;
        ev.preventDefault();
        const code = btn.closest('pre')?.querySelector('code')?.textContent || '';
        if (await copyText(code)) toast('Code copied', 'ok');
        else toast('Copy failed', 'err');
      });
    }
    const input = paneEl.querySelector('#prompt');
    const send = paneEl.querySelector('#btn-send');
    const hint = paneEl.querySelector('#composer-hint');
    if (state.draftMode && hint) hint.textContent = draftHintText();
    if (state.draftMode && input) {
      input.placeholder = 'Describe the flow you want… (the agent drafts it from your catalog)';
    }
    const busy = state.turns.some((t) => ACTIVE.includes(t.status));
    if (busy) {
      // Sending is never blocked: while a turn runs, the next message is
      // queued (the dispatcher runs one turn per session at a time).
      hint.textContent = 'A turn is running — the next message waits in the queue.';
    } else if (!state.draftMode && hint) {
      // Without "Attachments" the composer has no file fields at all, so
      // say why instead of leaving the user to guess.
      hint.textContent = (state.agent?.capabilities || {}).ingest
        ? 'Every message is one turn of the CLI process. '
          + 'Paste (Ctrl+V) a screenshot or drop files.'
        : 'Attachments are off for this agent — enable Attachments in the agent definition.';
    }
    // --- capabilities: [[KEY]] variables + staged attachments ---
    renderAttachChips(paneEl, state);
    syncVarsButton(paneEl, state);
    // `on…` properties, not addEventListener: bind() runs again after every send
    // and stacked listeners would send the next message twice.
    if (input) input.oninput = () => syncVarsButton(paneEl, state);
    const varsBtn = paneEl.querySelector('#btn-vars');
    if (varsBtn) varsBtn.onclick = () => openVarsModal(state, () => syncVarsButton(paneEl, state));
    const promptsBtn = paneEl.querySelector('#btn-draft-prompts');
    if (promptsBtn) promptsBtn.onclick = () => openDraftPromptsMenu(promptsBtn);
    const draftBtn = paneEl.querySelector('#btn-draft');
    if (draftBtn) draftBtn.onclick = async () => {
      state.draftMode = !state.draftMode;
      if (!state.draftScope) {
        state.draftScope = state.session.project_id ? 'project' : 'global';
      }
      persistDraftMode();
      if (state.draftMode) { await loadDraftCatalog(); loadDraftPrompts(); }
      renderPane({ keepScroll: true });
    };
    const scopeBtn = paneEl.querySelector('#draft-scope-btn');
    if (scopeBtn) scopeBtn.onclick = () => {
      // The shared ctx-menu popup (the Prompts picker's look), not a native
      // select — a native select's opened list cannot be styled.
      const picked = async (scope, projectId) => {
        state.draftScope = scope;
        state.draftProjectId = projectId;
        persistDraftMode();
        const ico = paneEl.querySelector('#draft-scope-ico');
        if (ico) ico.innerHTML = icon(scope === 'project' ? 'folder' : 'globe', 12);
        const lbl = paneEl.querySelector('#draft-scope-lbl');
        if (lbl) lbl.textContent = draftScopeLabel();
        await loadDraftCatalog(true);
        const hintEl = paneEl.querySelector('#composer-hint');
        if (hintEl) hintEl.textContent = draftHintText();
      };
      const atProject = state.draftScope === 'project';
      const entries = [
        { header: 'Draft target' },
        { icon: icon('globe', 13), label: 'Global', hint: atProject ? '' : '✓',
          onClick: () => picked('global', null) },
      ];
      if ((projects || []).length) {
        entries.push({ header: 'Projects' });
        (projects || []).forEach((p) => entries.push({
          icon: icon('folder', 13), label: p.name,
          hint: atProject && state.draftProjectId === p.id ? '✓' : '',
          onClick: () => picked('project', p.id),
        }));
      }
      const rect = scopeBtn.getBoundingClientRect();
      openMenu(rect.left, rect.bottom + 4, entries);
    };
    for (const [button, picker] of [['#btn-attach', '#attach-input'], ['#btn-attach-dir', '#attach-dir']]) {
      const opener = paneEl.querySelector(button);
      if (!opener) continue;
      const fileInput = paneEl.querySelector(picker);
      opener.onclick = () => fileInput.click();
      fileInput.onchange = async () => {
        const files = [...(fileInput.files || [])];
        fileInput.value = '';
        await attachFiles(paneEl, state, files);
      };
    }
    if (input) {
      input.onkeydown = (event) => {
        if (event.key === 'Enter' && !event.shiftKey) {
          event.preventDefault();
          sendTurn();
        }
      };
      // Paste: images from the clipboard (a screenshot) become attachments;
      // text pastes exactly as before — the handler stays out of the way
      // unless the clipboard actually holds an image.
      input.onpaste = (event) => {
        const files = [...(event.clipboardData?.items || [])]
          .filter((item) => item.kind === 'file' && item.type.startsWith('image/')
            && item.type !== 'image/svg+xml')
          .map((item) => item.getAsFile()).filter(Boolean);
        if (!files.length) return;
        if (!(state.agent?.capabilities || {}).ingest) {
          toast('This agent cannot take files', 'err');
          return;
        }
        event.preventDefault();   // the image wins over any text in the clipboard
        const taken = new Set([
          ...state.attachments.map((a) => a.name),
          ...(state.pendingAttachments || []).map((p) => p.name)]);
        const renamed = files.map((file) => {
          if (!file.name || /^image(\.\w+)?$/i.test(file.name)) {
            const name = screenshotName(file.type, taken);
            taken.add(name);
            return new File([file], name, { type: file.type });
          }
          return file;
        });
        try {
          if (!sessionStorage.getItem('orch_screenshot_notice')) {
            sessionStorage.setItem('orch_screenshot_notice', '1');
            toast('Screenshots may contain secrets — they are stored as files in the workspace.');
          }
        } catch { /* storage unavailable: the notice just shows again */ }
        void attachFiles(paneEl, state, renamed, { successToast: 'Screenshot attached' });
        input.focus();
      };
      input.focus();
    }
    // Drag & drop: the whole pane accepts files (the overlay marks the dock);
    // the window guard keeps the browser from opening a dropped file itself.
    {
      const dock = paneEl.querySelector('.composer-dock');
      const overlay = dock?.querySelector('#drop-overlay');
      const takesFiles = () => !!(state.agent?.capabilities || {}).ingest;
      const hasFiles = (event) => event.dataTransfer?.types?.includes('Files');
      let dragDepth = 0;
      paneEl.ondragenter = (event) => {
        if (!hasFiles(event) || !takesFiles()) return;
        event.preventDefault();
        dragDepth += 1;
        if (overlay) overlay.hidden = false;
      };
      paneEl.ondragover = (event) => {
        if (!hasFiles(event) || !takesFiles()) return;
        event.preventDefault();
        if (overlay) overlay.hidden = false;
      };
      paneEl.ondragleave = () => {
        dragDepth = Math.max(0, dragDepth - 1);
        if (!dragDepth && overlay) overlay.hidden = true;
      };
      paneEl.ondrop = async (event) => {
        dragDepth = 0;
        if (overlay) overlay.hidden = true;
        if (!hasFiles(event) || !event.dataTransfer) return;
        event.preventDefault();
        if (!takesFiles()) {
          toast('This agent cannot take files', 'err');
          return;
        }
        const files = await collectDroppedFiles(event.dataTransfer);
        if (files.length) await attachFiles(paneEl, state, files);
      };
      if (!paneEl.dataset.dropGuard) {
        paneEl.dataset.dropGuard = '1';
        const guard = (event) => { if (paneEl.contains(event.target)) event.preventDefault(); };
        window.addEventListener('dragover', guard);
        window.addEventListener('drop', guard);
      }
    }
    if (send) send.onclick = sendTurn;
    // Helper composer transforms: stream straight into the box; the undo
    // row restores what was there. Programmatic sets dispatch `input`, so
    // the Sample-task/composing syncs (wired below) stay in step.
    // The undo text lives on `state`, not in this closure: renderPane()
    // rebuilds the composer on every redraw (a turn finishing, a toggle),
    // and the Undo row must survive that — its visibility comes from state.
    const copilotUndoRow = paneEl.querySelector('#copilot-undo');
    const copilotBusyRow = paneEl.querySelector('#copilot-busy');
    const copilotBusyLabel = paneEl.querySelector('#copilot-busy-label');
    const TRANSFORM_LABELS = {
      rewrite: 'Rewriting your instruction…',
      expand: 'Expanding into a task brief…',
      translate: 'Translating…',
    };
    const setTransformBusy = (on, kind) => {
      if (copilotBusyRow) copilotBusyRow.hidden = !on;
      if (on && copilotBusyLabel) {
        copilotBusyLabel.textContent = TRANSFORM_LABELS[kind] || 'Helper is working…';
      }
      paneEl.querySelectorAll('#btn-copilot-rewrite, #btn-copilot-expand, #btn-copilot-translate')
        .forEach((b) => { b.disabled = on; });
    };
    const runCopilotTransform = async (kind) => {
      const before = input.value;
      if (!before.trim()) { toast('Type something first', 'err'); return; }
      // The typed text stays until the first token lands — clearing the box
      // up front just looks broken while the model thinks; the busy row
      // (spinner + label) says what is happening instead.
      setTransformBusy(true, kind);
      let acc = '';
      const live = () => paneEl.querySelector('#prompt') || input;
      try {
        await copilotStream(kind, { text: before },
          (d) => { acc += d; live().value = acc; });
      } catch (err) {
        const el = live();
        el.value = before;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        setTransformBusy(false);
        toast(err.message || 'Helper failed', 'err');
        return;
      }
      setTransformBusy(false);
      const el = live();
      if (!acc.trim()) el.value = before;
      else {
        state.copilotUndo = before;
        // Re-query the row: a redraw mid-stream (a turn finishing) rebuilt
        // the composer, and the bind-time element may be detached — the
        // template keys visibility off state.copilotUndo, this unhide must
        // land on the live node or the row stays hidden until the next one.
        const row = paneEl.querySelector('#copilot-undo');
        if (row) row.hidden = false;
        toast('Helper rewrote the message — Undo is above the box', 'ok');
      }
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.focus();
    };
    if (copilotOn()) {
      const rwBtn = paneEl.querySelector('#btn-copilot-rewrite');
      if (rwBtn) rwBtn.onclick = () => runCopilotTransform('rewrite');
      const exBtn = paneEl.querySelector('#btn-copilot-expand');
      if (exBtn) exBtn.onclick = () => runCopilotTransform('expand');
      const trBtn = paneEl.querySelector('#btn-copilot-translate');
      if (trBtn) trBtn.onclick = () => runCopilotTransform('translate');
      const undoBtn = paneEl.querySelector('#copilot-undo-btn');
      if (undoBtn) undoBtn.onclick = () => {
        if (state.copilotUndo != null) input.value = state.copilotUndo;
        state.copilotUndo = null;
        if (copilotUndoRow) copilotUndoRow.hidden = true;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus();
      };
      const draftModelBtn = paneEl.querySelector('#btn-draft-copilot');
      if (draftModelBtn) draftModelBtn.onclick = () => {
        const goal = input.value.trim();
        if (!goal) { toast('Describe the flow goal first', 'err'); return; }
        const parseDraft = (acc) => {
          try {
            const cleaned = acc.replace(/```(?:json)?/g, '').trim();
            return JSON.parse(cleaned.slice(cleaned.indexOf('{'), cleaned.lastIndexOf('}') + 1));
          } catch { return null; }
        };
        let parsed = null;
        streamCopilotModal({
          title: 'Flow draft (helper)', kind: 'draft_flow', format: false,
          data: { goal, scope: state.draftScope || 'global',
                  project_id: state.draftProjectId },
          extraActions: [{ label: 'Save flow', kind: 'primary',
            onClick: async (acc) => {
              parsed = parsed || parseDraft(acc);
              if (!parsed) {
                toast('The model did not return a readable draft yet', 'err');
                return false;
              }
              try {
                await saveCopilotDraft(parsed, state.draftScope || 'global');
                toast('Flow saved', 'ok');
              } catch (err) {
                toast(err.message || 'Could not save the flow', 'err');
                return false;
              }
            } }],
          onDone: (acc) => { parsed = parseDraft(acc); },
        });
      };
    }
    const test = paneEl.querySelector('#btn-queue-test');
    if (test) {
      // A first-message helper only: it lives while the box is empty and the
      // chat has no turns yet — typing, picking the sample, or sending the
      // first turn (bind() re-runs after a send) all make it go away.
      const syncSampleTask = () => {
        const empty = !input || !input.value.trim();
        test.style.display = (empty && !state.turns.length) ? '' : 'none';
      };
      // While the box has text, this session's list row breathes too — the
      // same dot as a generating reply, so the row being typed in is
      // visible from the list.
      const syncComposing = () => {
        document.querySelectorAll('.item.is-composing')
          .forEach((el) => el.classList.remove('is-composing'));
        if (input && input.value.trim()) {
          document.querySelector(`[data-session="${sessionId}"]`)
            ?.classList.add('is-composing');
        }
      };
      if (input) input.oninput = () => { syncSampleTask(); syncComposing(); };
      syncSampleTask();
      syncComposing();
      test.onclick = () => {
        input.value = 'Look through the working directory and describe in one paragraph what is in it.';
        syncSampleTask();
        input.focus();
      };
    }
    // Rename — the same header affordance (and dialog) as a provider chat's.
    paneEl.querySelector('#sess-edit').onclick = () => {
      const sess = state.session;
      if (!sess) return;
      let tagPicker = null;
      modal({
        title: 'Session settings',
        body: `<label class="field"><span class="lbl">Title</span>
            <input type="text" id="sess-set-title" maxlength="200" value="${esc(sess.title || '')}"></label>
          <div class="field"><span class="lbl">Tags</span>
            <div id="sess-tags"></div>
            <span class="hint">Colored labels shared by agents, flows, plans, sessions and chats —
              pick existing ones or type a new name to create it.</span>
          </div>`,
        actions: [
          { label: 'Cancel', kind: 'ghost' },
          {
            label: 'Save', kind: 'primary',
            onClick: async (overlay) => {
              const title = overlay.querySelector('#sess-set-title').value.trim().slice(0, 200);
              if (!title) { toast('The title cannot be empty', 'err'); return false; }
              const payload = { title };
              // tag_ids only when the selection changed; omitting it leaves
              // the saved tags alone.
              const tagIds = tagPicker?.getIds() || [];
              if (!sameIdSet(tagIds, (sess.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
              const updated = await api.patch(`/api/sessions/${sess.id}`, payload);
              if (updated?.tags) sess.tags = updated.tags;
              sess.title = title;
              paneEl.querySelector('#sess-title').textContent = title;
              const row = document.querySelector(`[data-session="${sess.id}"]`);
              if (row) {
                const titleEl = row.querySelector('.chat-item-title');
                if (titleEl) titleEl.textContent = title;
                const tagsHtml = updated?.tags ? renderTags(updated.tags) : '';
                const tagsEl = row.querySelector('.item-tags');
                if (tagsEl) {
                  if (tagsHtml) tagsEl.innerHTML = tagsHtml;
                  else tagsEl.remove();
                } else if (tagsHtml) {
                  const small = row.querySelector('small');
                  if (small) small.insertAdjacentHTML('afterend', `<div class="item-tags">${tagsHtml}</div>`);
                }
              }
              toast('Saved', 'ok');
            },
          },
        ],
        onMount: (overlay) => {
          const host = overlay.querySelector('#sess-tags');
          if (host) {
            try { tagPicker = mountTagPicker(host, { initial: sess.tags || [] }); }
            catch { tagPicker = null; }
          }
        },
        onClose: () => tagPicker?.destroy(),
      });
    };
    paneEl.querySelector('#btn-isolate').onclick = async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const next = !state.session.isolate_worktree;
        const updated = await api.patch(`/api/sessions/${sessionId}`, { isolate_worktree: next });
        state.session = { ...state.session, ...updated };
        toast(next ? 'The next turn works in an isolated worktree.'
                   : 'The next turn works in the shared project directory.');
        renderPane({ keepScroll: true });
      } catch (err) {
        toast(err.message || 'Could not change the isolation', 'err');
        button.disabled = false;
      }
    };
    paneEl.querySelector('#del-session').onclick = async () => {
      if (!await confirmAction('Delete this chat together with its transcript?')) return;
      await api.del(`/api/sessions/${sessionId}`);
      toast('Chat deleted', 'ok');
      ctx.navigate('#/chat');
    };
    const searchInput = paneEl.querySelector('#turn-search');
    if (searchInput) {
      searchInput.oninput = () => {
        state.searchQuery = searchInput.value.trim();
        applyTranscriptFilter();
      };
    }
    const pinBtn = paneEl.querySelector('#btn-pinned-only');
    if (pinBtn) pinBtn.onclick = () => {
      state.pinnedOnly = !state.pinnedOnly;
      pinBtn.classList.toggle('on', state.pinnedOnly);
      applyTranscriptFilter();
    };
    const collapseAllBtn = paneEl.querySelector('#btn-collapse-all');
    if (collapseAllBtn) collapseAllBtn.onclick = () => {
      state.turns.forEach((t) => { if (!ACTIVE.includes(t.status)) state.collapsed.add(t.id); });
      applyTranscriptFilter();
    };
    const expandAllBtn = paneEl.querySelector('#btn-expand-all');
    if (expandAllBtn) expandAllBtn.onclick = () => {
      state.collapsed.clear();
      applyTranscriptFilter();
    };
    const summarizeBtn = paneEl.querySelector('#btn-summarize');
    if (summarizeBtn) summarizeBtn.onclick = () => copilotSummarize();
    const checkpointBtn = paneEl.querySelector('#btn-checkpoint');
    if (checkpointBtn) checkpointBtn.onclick = async () => {
      checkpointBtn.disabled = true;
      try {
        await api.post(`/api/sessions/${sessionId}/checkpoint`);
        toast('Checkpoint queued — the agent summarizes this branch', 'ok');
        await load({ keepScroll: true });
      } catch (err) {
        toast(err.message || 'Could not queue the checkpoint', 'err');
        checkpointBtn.disabled = false;
      }
    };
    const exportBtn = paneEl.querySelector('#btn-export');
    if (exportBtn) exportBtn.onclick = async () => {
      try {
        const doc = await api.get(`/api/sessions/${sessionId}/export`);
        const blob = new Blob([doc.content], { type: doc.content_type || 'text/markdown' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = doc.filename || 'chat.md';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
        toast('Transcript exported', 'ok');
      } catch (err) {
        toast(err.message || 'Export failed', 'err');
      }
    };
    const branchSwitch = paneEl.querySelector('#branch-switch');
    if (branchSwitch) branchSwitch.onchange = () => activateBranch(branchSwitch.value);
    paneEl.querySelector('#btn-side').onclick = () => {
      state.sideOpen = !state.sideOpen;
      storeSide(state.sideOpen);
      renderSide();
    };

    paneEl.querySelector('#btn-rules').onclick = async () => {
      let rows = [];
      try {
        rows = await api.get(`/api/approval-rules?session_id=${sessionId}`);
      } catch (err) {
        toast(err.message || 'Could not load the rules', 'err');
        return;
      }
      const listHtml = () => rows.length ? rows.map((r) => `
        <div class="row gap-8 items-center py-7 border-b-soft">
          <span class="chip mono">${esc(r.tool_name)}</span>
          <span class="tiny">${r.decision === 'deny' ? 'deny' : 'allow'} automatically</span>
          <div class="right"><button class="btn small ghost" data-forget="${esc(r.id)}">forget</button></div>
        </div>`).join('')
        : `<p class="tiny faint">No rules yet — tick “remember for this session” on an
           approval card and that tool is answered automatically from now on.</p>`;
      const bindForget = (root) => {
        root.querySelectorAll('[data-forget]').forEach((btn) => {
          btn.onclick = async () => {
            btn.disabled = true;
            try {
              await api.del(`/api/approval-rules/${btn.dataset.forget}`);
              rows = rows.filter((r) => r.id !== btn.dataset.forget);
              root.querySelector('#rules-list').innerHTML = listHtml();
              bindForget(root);
              toast('Rule forgotten', 'ok');
            } catch (err) {
              toast(err.message || 'Could not remove the rule', 'err');
              btn.disabled = false;
            }
          };
        });
      };
      modal({
        title: 'Approval rules of this session',
        body: `<div id="rules-list">${listHtml()}</div>`,
        actions: [{ label: 'Close', kind: 'ghost' }],
        onMount: bindForget,
      });
    };
    paneEl.querySelectorAll('[data-approve], [data-deny]').forEach((btn) => {
      btn.onclick = async () => {
        const id = btn.dataset.approve || btn.dataset.deny;
        const decision = btn.dataset.approve ? 'allow' : 'deny';
        const remember = paneEl.querySelector(`[data-remember="${id}"]`)?.checked || false;
        btn.disabled = true;
        try {
          const row = await api.post(`/api/approvals/${id}/decide`, { decision, remember });
          const list = (state.approvals.get(row.turn_id) || []).filter((r) => r.id !== row.id);
          list.push(row);
          state.approvals.set(row.turn_id, list);
          toast(decision === 'allow' ? 'Allowed' : 'Denied', 'ok');
          const turn = state.turns.find((t) => t.id === row.turn_id);
          if (turn) renderTurnBody(paneEl.querySelector(`[data-turn="${turn.id}"]`), turn);
        } catch (err) {
          toast(err.message, 'err');
          btn.disabled = false;
        }
      };
    });

    bindTurnActions();
  }


  // Mount the diagram preview of every draft card with the layout the save
  // will store (same renderer as the read-only views).
  function bindDraftPreviews(root = paneEl) {
    root.querySelectorAll('[data-draft-preview]').forEach((host) => {
      const uid = host.dataset.draftPreview;
      const draft = state.draftOverrides.get(uid) || state.draftCards.get(uid);
      const layout = state.draftLayouts.get(uid);
      if (!draft || !layout?.positions) return;
      const nodes = (draft.nodes || []).map((node, i) => ({
        ...node, key: String(node?.key || `step${i + 1}`),
        position: layout.positions[String(node?.key || `step${i + 1}`)] || { x: 60, y: 40 },
      }));
      const keySet = new Set(nodes.map((n) => n.key));
      const edges = (draft.edges || [])
        .filter((e) => e && keySet.has(String(e.from)) && keySet.has(String(e.to)))
        .map((e) => ({ from: String(e.from), to: String(e.to),
                       ...(e.condition ? { condition: e.condition } : {}) }));
      mountFlowDiagram(host, { graph: { nodes, edges, groups: draft.groups || [] } });
    });
  }

  function bindTurnActions(root = paneEl) {
    bindDraftPreviews(root);
    root.querySelectorAll('[data-transform]').forEach((btn) => {
      btn.onclick = () => {
        const cardEl = btn.closest('.draft-card');
        if (!cardEl) return;
        const uid2 = cardEl.dataset.draftCard;
        const current = state.draftOverrides.get(uid2) || state.draftCards.get(uid2);
        if (!current) return;
        const next = draftTransform(current, btn.dataset.transform);
        // A Tidy that breaks the draft is refused (undo stays one click away
        // for the ones that pass validation).
        if (validateDraft(next).errors.length) {
          toast('That change would break the draft — kept the previous version', 'err');
          return;
        }
        state.draftUndo.set(uid2, current);
        state.draftOverrides.set(uid2, next);
        renderPane({ keepScroll: true });
      };
    });
    root.querySelectorAll('[data-def-check]').forEach((box) => {
      box.onchange = () => {
        const card = box.closest('.draft-card');
        const btn = card && card.querySelector('[data-act="draft-save"]');
        const errBox = card && card.querySelector('.draft-err');
        if (!card || !btn) return;
        const draft = state.draftCards.get(card.dataset.draftCard);
        let problem = '';
        for (const node of (draft && draft.nodes) || []) {
          for (const [kind, k] of [['agent', node.agent_key], ['command', node.command_key]]) {
            const check = k && card.querySelector(`[data-def-check="${kind}:${k}"]`);
            if (check && !check.checked) {
              problem = `Step "${node.label || node.key}" needs ${kind} "${k}", which is unchecked.`;
            }
          }
        }
        btn.disabled = !!problem;
        if (errBox) errBox.textContent = problem;
      };
    });
    root.querySelectorAll('[data-act]').forEach((btn) => {
      btn.onclick = async () => {
        const turnId = btn.dataset.turn;
        if (btn.dataset.act === 'cancel') {
          await api.post(`/api/turns/${turnId}/cancel`);
          toast('Stopping the agent…');
        } else if (btn.dataset.act === 'diff') {
          const diff = await api.get(`/api/turns/${turnId}/diff`);
          modal({
            title: 'Changes in this turn', wide: true,
            body: `<pre class="prewrap mono fs-12">${esc(diff.patch || diff.stat || 'no changes')}</pre>`,
            actions: [{ label: 'Close', kind: 'ghost' }],
          });
        } else if (btn.dataset.act === 'retry') {
          btn.disabled = true;
          try {
            await api.post(`/api/turns/${turnId}/retry`);
          } catch (err) {
            toast(err.message || 'Could not retry the turn', 'err');
            btn.disabled = false;
            return;
          }
          forgetTurn(turnId);
          toast('The turn was queued again');
          await load({ keepScroll: true });
        } else if (btn.dataset.act === 'edit-prompt') {
          const turn = state.turns.find((t) => t.id === turnId);
          if (!turn) return;
          modal({
            title: 'Edit the queued prompt',
            body: `<p class="tiny faint">Only a turn that has not started yet can be
              changed — once the CLI ran, its input is history.</p>
              <textarea id="edit-prompt" class="w-full minh-150 mt-6">${esc(turn.prompt)}</textarea>`,
            actions: [
              { label: 'Cancel', kind: 'ghost' },
              { label: 'Save', kind: 'primary', onClick: async (overlay) => {
                const next = overlay.querySelector('#edit-prompt').value.trim();
                if (!next) return false;
                const updated = await api.patch(`/api/turns/${turnId}`, { prompt: next });
                turn.prompt = updated.prompt;
                renderTurnBody(paneEl.querySelector(`[data-turn="${turnId}"]`), turn);
                toast('Prompt updated', 'ok');
              } },
            ],
          });
        } else if (btn.dataset.act === 'collapse') {
          if (state.collapsed.has(turnId)) state.collapsed.delete(turnId);
          else state.collapsed.add(turnId);
          const turn = state.turns.find((t) => t.id === turnId);
          const el = paneEl.querySelector(`[data-turn="${turnId}"]`);
          if (turn && el) renderTurnBody(el, turn);
        } else if (btn.dataset.act === 'copy-reply') {
          const turn = state.turns.find((t) => t.id === turnId);
          const text = turn ? (turnAnswerText(turn) || turn.result_text || '') : '';
          if (!text) { toast('This turn has no reply text yet'); return; }
          if (await copyText(text)) toast('Reply copied', 'ok');
          else toast('Copy failed', 'err');
        } else if (btn.dataset.act === 'pin') {
          const turn = state.turns.find((t) => t.id === turnId);
          if (!turn) return;
          try {
            const updated = await api.post(`/api/turns/${turnId}/pin`, { pinned: !turn.pinned });
            turn.pinned = updated.pinned;
            if (state.pinnedOnly && !turn.pinned) applyTranscriptFilter();
            else {
              const el = paneEl.querySelector(`[data-turn="${turnId}"]`);
              if (el) renderTurnBody(el, turn);
            }
          } catch (err) {
            toast(err.message || 'Could not pin the turn', 'err');
          }
        } else if (btn.dataset.act === 'regenerate') {
          const turn = state.turns.find((t) => t.id === turnId);
          if (!turn) return;
          const clean = userTextOf(turn.prompt);
          modal({
            title: 'Regenerate on a new branch',
            wide: true,
            body: `<p class="tiny faint">The prompt runs again on a new branch — this answer
              stays untouched on the current one, and later messages continue on the new
              branch. Switch back any time with the branch selector above the transcript.
              Edit the prompt first if you want a variant.</p>
              <textarea id="regen-prompt" class="w-full minh-150 mt-6">${esc(clean)}</textarea>
              <label class="tiny row gap-6 items-center mt-8">
                <input type="checkbox" id="regen-draft" ${state.draftMode ? 'checked' : ''} class="w-auto">
                Draft flow — attach the flow-builder catalog section</label>`,
            actions: [
              { label: 'Cancel', kind: 'ghost' },
              { label: 'Regenerate', kind: 'primary', onClick: async (overlay) => {
                const prompt = overlay.querySelector('#regen-prompt').value.trim();
                if (!prompt) return false;
                const draft = overlay.querySelector('#regen-draft').checked;
                try {
                  await api.post(`/api/turns/${turnId}/regenerate`, {
                    prompt,
                    ...(draft ? { flow_builder: true,
                      draft_scope: state.draftScope
                        || (state.session.project_id ? 'project' : 'global'),
                      ...(state.draftScope === 'project'
                        ? { draft_project_id: state.draftProjectId || state.session.project_id }
                        : {}) } : {}),
                  });
                } catch (err) {
                  toast(err.message || 'Regeneration failed', 'err');
                  return false;
                }
                toast('New branch started — the agent is answering again', 'ok');
                await load({ keepScroll: true });
              } },
            ],
          });
        } else if (btn.dataset.act === 'branch-from') {
          const turn = state.turns.find((t) => t.id === turnId);
          if (!turn) return;
          if (!await confirmAction(`Start a new branch right after turn #${turn.seq} `
            + 'and continue the conversation from there?')) return;
          try {
            await api.post(`/api/sessions/${sessionId}/branches`, { from_turn_id: turnId });
          } catch (err) {
            toast(err.message || 'Could not start the branch', 'err');
            return;
          }
          toast('New branch — your next message continues from there', 'ok');
          await load({ keepScroll: true });
        } else if (btn.dataset.act === 'fork-session') {
          const turn = state.turns.find((t) => t.id === turnId);
          if (!turn) return;
          if (!await confirmAction(`Continue from turn #${turn.seq} in a new chat? `
            + 'The context up to here is carried over as its first message.')) return;
          try {
            const res = await api.post(`/api/sessions/${sessionId}/fork`, { from_turn_id: turnId });
            toast('New chat created', 'ok');
            ctx.navigate(`#/sessions/${res.session_id}`);
          } catch (err) {
            toast(err.message || 'Could not fork the chat', 'err');
          }
        } else if (btn.dataset.act === 'compare') {
          const turn = state.turns.find((t) => t.id === turnId);
          if (!turn) return;
          openCompareModal(turn);
        } else if (btn.dataset.act === 'delete-turn') {
          const turn = state.turns.find((t) => t.id === turnId);
          if (!turn) return;
          modal({
            title: `Delete turn #${turn.seq}?`,
            body: `<p class="tiny faint">This changes the transcript only — files and worktree
              changes the agent already made stay as they are. Branches forked from the
              deleted turns keep their own copies and survive.</p>`,
            actions: [
              { label: 'Cancel', kind: 'ghost' },
              { label: 'This turn only', kind: 'ghost', onClick: async () => {
                await deleteTurnById(turnId, false);
              } },
              { label: 'This and later turns', kind: 'danger', onClick: async () => {
                await deleteTurnById(turnId, true);
              } },
            ],
          });
        } else if (btn.dataset.act === 'switch-branch') {
          await activateBranch(btn.dataset.branch);
        } else if (btn.dataset.act === 'variant-prev' || btn.dataset.act === 'variant-next') {
          const turn = state.turns.find((t) => t.id === turnId);
          const found = turn ? regenerateVariants(turn) : null;
          if (!found) return;
          const step = btn.dataset.act === 'variant-next' ? 1 : -1;
          const target = found.ids[(found.index + step + found.total) % found.total];
          await activateBranch(target);
        } else if (btn.dataset.act === 'draft-save') {
          const draft = state.draftCards.get(btn.dataset.draft);
          if (!draft) return;
          btn.disabled = true;
          try {
            // Blocking errors never reach here (the button is disabled), but
            // re-check against the current override — a Tidy may have raced.
            const current = state.draftOverrides.get(btn.dataset.draft) || draft;
            const check = validateDraft(current);
            if (check.errors.length) {
              throw new Error('Blocking problems: ' + check.errors.join('; '));
            }
            const scope = draft.scope === 'project' ? 'project' : 'global';
            const nodes = (current.nodes || []).map((node, i) => {
              const { x: _x, y: _y, position: _position, ...rest } = node || {};
              return { ...rest, key: String(node?.key || `step${i + 1}`) };
            });
            const keySet = new Set(nodes.map((n) => n.key));
            const edges = (current.edges || [])
              .filter((e) => e && keySet.has(String(e.from)) && keySet.has(String(e.to)))
              .map((e) => ({ from: String(e.from), to: String(e.to),
                             ...(e.condition ? { condition: e.condition } : {}) }));
            // The positions the card preview showed — computed once, in
            // applyLayout, for preview and save alike.
            const layout = state.draftLayouts.get(btn.dataset.draft)
              || applyLayout(nodes, edges);
            nodes.forEach((n) => { n.position = layout.positions?.[n.key] || { x: 60, y: 40 }; });
            const card = btn.closest('.draft-card');
            const defs = current.definitions || {};
            const picked = (kind, list) => (list || []).filter((d) => {
              const check2 = card && card.querySelector(`[data-def-check="${kind}:${d.key}"]`);
              return !check2 || check2.checked;
            });
            const pickAgents = picked('agent', defs.agents).map((a) => {
              const attachBox = card && card.querySelector(`[data-attach-map="${a.key}"]`);
              return attachBox && attachBox.checked ? { ...a, attach_maps: true } : a;
            });
            const pickCommands = picked('command', defs.commands);
            const usedMaps = new Set([
              ...pickAgents.flatMap((a) => a.map_keys || []),
              ...(current.nodes || []).flatMap((n) => n.map_keys || []),
            ]);
            const pickMaps = (defs.maps || []).filter((m) => usedMaps.has(m.key));
            const targetPid = scope === 'project'
              ? (draft.project_id || state.session.project_id || null) : null;
            // Always through apply — even without definitions — so every
            // draft save gets the same server validation.
            const result = await api.post('/api/flow-draft/apply', {
              scope, project_id: targetPid,
              flow: {
                name: current.name || 'Untitled flow',
                description: current.description || '',
                project_id: targetPid,
                nodes, edges,
                ...(Array.isArray(current.groups) ? { groups: current.groups } : {}),
              },
              definitions: { agents: pickAgents, commands: pickCommands, maps: pickMaps },
              draft_quality: draftQuality(layout, state.draftRepairRounds.get(btn.dataset.draft) || 0),
            });
            const flow = result.flow;
            state.appliedDrafts.set(btn.dataset.draft,
              { ...(result.created || {}), warnings: result.warnings || [],
                dropped: result.dropped || [] });
            // Post-save validation is reported, not hidden: a flow that
            // passes apply but trips template checks says so on the card.
            try {
              const check2 = await api.post(`/api/flows/${flow.id}/validate`, {});
              if (!check2.ok) {
                state.appliedDrafts.get(btn.dataset.draft).warnings.push(
                  'Post-save validation: ' + (check2.problems || []).join('; '));
              }
            } catch { /* validation is a report, never a save failure */ }
            state.savedDrafts.set(btn.dataset.draft, flow.id);
            toast('Flow saved', 'ok');
            renderTurnBody(paneEl.querySelector(`[data-turn="${btn.dataset.turn}"]`),
              state.turns.find((t) => t.id === btn.dataset.turn));
          } catch (err) {
            toast(err.message || 'Could not save the flow', 'err');
            const errBox = btn.closest('.draft-card')?.querySelector('.draft-err');
            if (errBox) {
              errBox.textContent = err.message
                || 'Could not save the flow — fix the draft in the next turn.';
            }
            btn.disabled = false;
          }
        } else if (btn.dataset.act === 'draft-undo') {
          const uid = btn.dataset.draft;
          const prev = state.draftUndo.get(uid);
          if (prev) {
            state.draftOverrides.set(uid, prev);
            state.draftUndo.delete(uid);
            renderPane({ keepScroll: true });
          }
        } else if (btn.dataset.act === 'draft-repair') {
          const uid = btn.dataset.draft;
          const draft = state.draftOverrides.get(uid) || state.draftCards.get(uid);
          if (!draft) return;
          const rounds = (state.draftRepairRounds.get(uid) || 0) + 1;
          if (rounds > 3) { toast('Repair rounds exhausted — edit the draft by hand', 'err'); return; }
          const problems = validateDraft(draft).errors;
          if (!problems.length) return;
          state.draftRepairRounds.set(uid, rounds);
          try {
            // Structured problems: the server appends its repair section
            // (flow_draft.repair_section) after the catalog, round-clamped.
            await api.post(`/api/sessions/${sessionId}/turns`, {
              prompt: 'Fix the flow draft from your previous reply.',
              flow_builder: true,
              draft_scope: state.draftScope || (state.session.project_id ? 'project' : 'global'),
              draft_repair_problems: problems,
              draft_repair_round: rounds,
              ...(state.draftScope === 'project'
                ? { draft_project_id: state.draftProjectId || state.session.project_id } : {}),
            });
            toast(`Repair round ${rounds} sent`, 'ok');
            await load({ keepScroll: true });
          } catch (err) {
            toast(err.message || 'Could not send the repair turn', 'err');
            state.draftRepairRounds.set(uid, rounds - 1);
          }
        } else if (btn.dataset.act === 'explain') {
          const turn = state.turns.find((t) => t.id === btn.dataset.turn);
          if (turn) streamCopilotModal({
            title: 'Explain this turn (helper)', kind: 'explain',
            data: { prompt: userTextOf(turn.prompt), answer: turnAnswerText(turn),
                    status: turn.status, error: turn.error || '' },
          });
        } else if (btn.dataset.act === 'tasks') {
          const turn = state.turns.find((t) => t.id === btn.dataset.turn);
          if (turn) copilotTasksModal(turn);
        } else if (btn.dataset.act === 'merge') {
          if (!await confirmAction('Merge the branch of this worktree into the project repository?',
                                   'Merge')) return;
          try {
            const result = await api.post(`/api/turns/${turnId}/merge`, {});
            modal({
              title: 'Merged into the repository',
              wide: true,
              body: `<p class="tiny faint mono">${esc(result.repo)} ← ${esc(result.branch)}</p>
                <pre class="prewrap fs-12">${esc(result.output || 'done')}</pre>`,
              actions: [{ label: 'Close', kind: 'ghost' }],
            });
          } catch (err) {
            toast(err.message || 'Merge failed', 'err');
          }
        } else if (btn.dataset.act === 'log') {
          btn.disabled = true;
          try {
            const log = await api.get(`/api/turns/${turnId}/log`);
            modal({
              title: 'Raw process log', wide: true,
              body: `<div class="tiny faint mono">${esc(log.path)}</div><pre class="prewrap fs-11-5">${esc(log.content)}</pre>`,
              actions: [{ label: 'Close', kind: 'ghost' }],
            });
          } catch (err) {
            toast(err.message || 'Could not load the process log', 'err');
          } finally {
            btn.disabled = false;
          }
        }
      };
    });
  }

  async function sendTurn() {
    const input = paneEl.querySelector('#prompt');
    const text = input.value.trim();
    // A turn of only attachments is fine — the server supplies the words.
    if (!text && !state.attachments.length) return;
    if (state.uploading) {
      toast('Wait for the upload to finish');
      return;
    }
    if (state.sending) return;                 // a second Enter while on its way
    state.sending = true;
    paneEl.querySelector('#btn-send').disabled = true;
    try {
      const caps = (state.agent && state.agent.capabilities) || {};
      if (caps.input_vars) {
        const missing = neededKeys(state.agent, text)
          .filter((key) => !(key in (state.session.vars || {})));
        if (missing.length) {
          toast(`Set ${missing.map((key) => `[[${key}]]`).join(', ')} first`, 'err');
          openVarsModal(state, () => syncVarsButton(paneEl, state));
          return;
        }
      }
      const attachmentIds = state.attachments.map((item) => item.id);
      const turn = await api.post(`/api/sessions/${sessionId}/turns`,
        { prompt: text || 'Please look at the attached file(s).',
          ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}),
          ...(state.draftMode
            ? { flow_builder: true,
                draft_scope: state.draftScope
                  || (state.session.project_id ? 'project' : 'global'),
                ...(state.draftScope === 'project'
                  ? { draft_project_id: state.draftProjectId || state.session.project_id }
                  : {}) }
            : {}) });
      // the pane may have been redrawn while the request was on its way
      paneEl.querySelector('#prompt').value = '';
      state.attachments.forEach(revokePreview);
      state.attachments = [];
      state.pendingAttachments = [];
      renderAttachChips(paneEl, state);
      state.turns.push(turn);
      if (turn.branch_id && state.session) state.session.active_branch_id = turn.branch_id;
      state.events.set(turn.id, []);
      const transcript = paneEl.querySelector('#transcript');
      if (transcript.querySelector('.empty')) transcript.innerHTML = '';
      if (turnVisible(turn)) {
        transcript.insertAdjacentHTML('beforeend', turnShell(turn));
        const el = transcript.querySelector(`[data-turn="${turn.id}"]`);
        renderTurnBody(el, turn);
        transcript.scrollTop = transcript.scrollHeight;
      } else {
        applyTranscriptFilter();
      }
      bind();
      openSocket(turn);
      watchQueue();
    } catch (err) {
      console.error('[chat] sending failed', err);
      toast(err.message, 'err');
    } finally {
      // sending is never blocked by a running turn — the next one queues
      state.sending = false;
      const button = paneEl.querySelector('#btn-send');
      if (button) button.disabled = false;
    }
  }

  await load();
}

function summarizeInput(input) {
  if (!input) return '';
  const text = typeof input === 'string' ? input : JSON.stringify(input);
  return text.length > 90 ? `${text.slice(0, 90)}…` : text;
}

function prettyInput(input) {
  if (!input) return '';
  if (typeof input === 'string') return input;
  return JSON.stringify(input, null, 2);
}

// --- Provider chats (the Chats tab) -----------------------------------------
// Conversations with a bare model of a ModelProvider: no agent, no runner.
// The reply streams as SSE deltas; both sides persist server-side.

async function fetchProviderModels(providerId) {
  try {
    return (await api.get(`/api/model-providers/${providerId}/models`)).models || [];
  } catch (err) {
    toast(err.message || 'Could not fetch the provider models', 'err');
    return [];
  }
}

function fillModelSelect(select, models, current) {
  const seen = new Set();
  const opts = [];
  for (const m of models) {
    if (seen.has(m.id)) continue;
    seen.add(m.id);
    opts.push(`<option value="${esc(m.id)}" ${m.id === current ? 'selected' : ''}>${esc(m.label || m.id)}</option>`);
  }
  if (current && !seen.has(current)) {
    opts.unshift(`<option value="${esc(current)}" selected>${esc(current)}</option>`);
  }
  select.innerHTML = opts.join('') || '<option value="">no models</option>';
  select.title = select.value || '';
}

function providerChatNewModal(modelProviders, ctx) {
  if (!modelProviders.length) {
    toast('No model providers — create one under Providers (Runtime menu) first.', 'err');
    return;
  }
  let tagPicker = null;
  modal({
    title: 'New model chat',
    body: `
    <label class="field"><span class="lbl">Provider</span>
      <select id="pc-provider">${modelProviders.map((p) => `<option value="${p.id}">${esc(p.name)} · ${esc(p.base_url)}</option>`).join('')}</select>
    </label>
    <label class="field"><span class="lbl">Model</span>
      <select id="pc-model"><option value="">fetching…</option></select>
      <span class="hint">Fetched from the provider's host. Switch the provider to load its list.</span>
    </label>
    <label class="field"><span class="lbl">Title <span class="tiny faint">(optional — taken from your first message)</span></span>
      <input type="text" id="pc-title">
    </label>
    <label class="field"><span class="lbl">System prompt <span class="tiny faint">(optional)</span></span>
      <textarea id="pc-system" rows="3" placeholder="You are a helpful assistant…"></textarea>
    </label>
    <div class="field"><span class="lbl">Tags</span>
      <div id="pc-tags"></div>
      <span class="hint">Colored labels shared by agents, flows, plans, sessions and chats —
        pick existing ones or type a new name to create it.</span>
    </div>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Create chat', kind: 'primary',
        onClick: async (overlay) => {
          const model = overlay.querySelector('#pc-model').value;
          if (!model) { toast('Pick a model first (could its list not be loaded?)', 'err'); return false; }
          const chat = await api.post('/api/provider-chats', {
            provider_id: overlay.querySelector('#pc-provider').value,
            model,
            title: overlay.querySelector('#pc-title').value.trim(),
            system_prompt: overlay.querySelector('#pc-system').value,
            // '' is the Global context in the UI; the API stores NULL there.
            project_id: currentProjectId() || null,
            tag_ids: tagPicker?.getIds() || [],
          });
          ctx.navigate(`#/sessions/chats/${chat.id}`);
        },
      },
    ],
    onClose: () => tagPicker?.destroy(),
    onMount: (overlay) => {
      const tagHost = overlay.querySelector('#pc-tags');
      if (tagHost) {
        try { tagPicker = mountTagPicker(tagHost, { initial: [] }); }
        catch { tagPicker = null; }
      }
      const prov = overlay.querySelector('#pc-provider');
      const modelSel = overlay.querySelector('#pc-model');
      const load = async () => {
        modelSel.innerHTML = '<option value="">fetching…</option>';
        const provider = modelProviders.find((x) => x.id === prov.value);
        fillModelSelect(modelSel, await fetchProviderModels(prov.value), provider?.default_model || '');
      };
      prov.onchange = load;
      load();
    },
  });
}

function pchatThinkHtml(m) {
  // Reasoning rides above the reply in a collapsed block, like a session
  // turn's think block; the live stream opens it while reasoning arrives.
  return m.role === 'assistant' && m.thinking && !thinkHidden()
    ? `<details class="think">
        <summary>${icon('brain', 14)} <span class="think-label">reasoning</span>
          <span class="meta">${m.thinking.length} ch.</span></summary>
        <div class="think-body">${esc(capThink(m.thinking))}</div>
      </details>`
    : '';
}

// Flat rows -> conversation slots: a user row alone; an assistant root with
// its regeneration variants, naming the active one (the pager switches).
function pchatSlots(messages) {
  const byRoot = new Map();
  const roots = [];
  for (const m of messages) {
    if (!m.fork_of_id) roots.push(m);
    else {
      if (!byRoot.has(m.fork_of_id)) byRoot.set(m.fork_of_id, []);
      byRoot.get(m.fork_of_id).push(m);
    }
  }
  return roots.map((root) => {
    if (root.role !== 'assistant') return { root, variants: [root], active: root };
    const variants = [root, ...(byRoot.get(root.id) || [])];
    const active = variants.find((v) => v.id === (root.active_variant_id || root.id)) || root;
    return { root, variants, active };
  });
}

function pchatSlotHtml(slot) {
  const { root, variants, active } = slot;
  const bubble = `<div class="bubble">${pchatThinkHtml(active)}<div class="md-view">${md(active.content || '')}</div></div>`;
  if (root.role === 'user') {
    return `<div class="msg user pchat-msg" data-msg="${root.id}">
      <div class="who">${icon('user', 14)}</div>
      <div class="pchat-body">${bubble}
        <div class="turn-actions row wrap">
          <span class="tiny faint pchat-time mr-auto">${fmtTime(root.created_at)}</span>
          <button class="btn small ghost" data-pact="copy" data-msg="${root.id}">Copy</button>
          <button class="btn small ghost" data-pact="delete" data-msg="${root.id}">Delete</button>
        </div>
      </div>
    </div>`;
  }
  const idx = variants.findIndex((v) => v.id === active.id);
  const pager = variants.length > 1
    ? `<span class="pchat-pager"><button class="btn small ghost" data-pact="variant-prev" data-root="${root.id}" title="Previous answer">‹</button><span class="tiny faint">${idx + 1}/${variants.length}</span><button class="btn small ghost" data-pact="variant-next" data-root="${root.id}" title="Next answer">›</button></span>`
    : '';
  return `<div class="msg pchat-msg" data-root="${root.id}">
    <div class="who">${icon('brain', 14)}</div>
    <div class="pchat-body">${bubble}
      <div class="turn-actions row wrap">
        <span class="tiny faint pchat-time mr-auto">${fmtTime(active.created_at)}</span>
        ${pager}
        <button class="btn small ghost" data-pact="regenerate" data-root="${root.id}">Regenerate</button>
        <button class="btn small ghost" data-pact="copy" data-msg="${active.id}">Copy</button>
        <button class="btn small ghost" data-pact="delete" data-msg="${active.id}">Delete</button>
      </div>
    </div>
  </div>`;
}

function pchatTranscriptHtml(messages) {
  const slots = pchatSlots(messages);
  return slots.length
    ? slots.map(pchatSlotHtml).join('')
    : '<div class="empty tiny p-20">No messages yet — say hello.</div>';
}

async function providerChatsMode(listEl, paneEl, { providerChats, providerChatId, modelProviders, ctx }) {
  const refilter = wireFilter(listEl, 'provider-chats');
  const pickBar = listEl.querySelector('#pick-bar');
  const picked = new Set();
  let picking = false;
  let anchor = null;
  const rows = () => [...listEl.querySelectorAll('[data-pchat]')];
  const syncPicks = () => {
    rows().forEach((row) => {
      const on = picked.has(row.dataset.pchat);
      row.classList.toggle('picked', on);
      const box = row.querySelector('.pick');
      if (box) box.checked = on;
    });
    const button = listEl.querySelector('#pick-delete');
    if (button) {
      button.textContent = `Delete (${picked.size})`;
      button.disabled = !picked.size;
    }
  };
  const setPicking = (on) => {
    picking = on;
    anchor = null;
    if (!on) picked.clear();
    listEl.classList.toggle('picking', on);
    const toggle = listEl.querySelector('#pick-toggle');
    if (toggle) toggle.textContent = on ? 'Cancel' : 'Select';
    const actions = listEl.querySelector('#pick-actions');
    if (actions) actions.hidden = !on;
    syncPicks();
  };
  listEl.querySelector('#pick-toggle').onclick = () => setPicking(!picking);
  listEl.querySelector('#pick-all').onclick = () => {
    rows().filter((row) => !row.hidden).forEach((row) => picked.add(row.dataset.pchat));
    syncPicks();
  };
  rows().forEach((item) => {
    item.onclick = (event) => {
      const id = item.dataset.pchat;
      if (!picking) {
        ctx.navigate(`#/sessions/chats/${id}`);
        return;
      }
      const listed = rows().filter((row) => !row.hidden);
      const from = listed.findIndex((row) => row.dataset.pchat === anchor);
      if (event.shiftKey && from >= 0) {
        const to = listed.indexOf(item);
        listed.slice(Math.min(from, to), Math.max(from, to) + 1)
          .forEach((row) => picked.add(row.dataset.pchat));
      } else if (picked.has(id)) {
        picked.delete(id);
      } else {
        picked.add(id);
      }
      anchor = id;
      syncPicks();
    };
  });
  listEl.querySelector('#pick-delete').onclick = async () => {
    const ids = [...picked];
    const unseen = rows().filter((row) => row.hidden && picked.has(row.dataset.pchat)).length;
    if (!await confirmAction(`Delete ${ids.length} model chat(s) together with their transcripts? `
      + (unseen ? `${unseen} of them are hidden by the filter. ` : ''), 'Delete')) return;
    let result;
    try {
      result = await api.post('/api/provider-chats/bulk-delete', { ids });
    } catch (err) {
      toast(err.message || 'Could not delete the chats', 'err');
      return;
    }
    toast(`Deleted ${result.deleted} chat(s)`, 'ok');
    if (providerChatId && ids.includes(providerChatId)) {
      ctx.navigate('#/sessions/chats');
      return;
    }
    rows().filter((row) => picked.has(row.dataset.pchat)).forEach((row) => row.remove());
    setPicking(false);
    refilter?.();
    if (!rows().length) {
      const itemsEl = listEl.querySelector('#session-items');
      if (itemsEl) itemsEl.innerHTML = '<div class="empty tiny p-20">no model chats here</div>';
      if (pickBar) pickBar.hidden = true;
    }
  };
  document.getElementById('new-session').onclick = () => providerChatNewModal(modelProviders, ctx);

  if (!providerChatId) {
    paneEl.innerHTML = emptyState('Pick a model chat',
      modelProviders.length
        ? 'Conversations with a bare model of a provider — pick one on the left, or start a new chat.'
        : 'No providers yet — add an Ollama or OpenAI-compatible endpoint under the Providers menu first.');
    return;
  }
  await refreshThinkingCap();
  await loadCopilot();
  let data;
  try {
    data = await api.get(`/api/provider-chats/${providerChatId}`);
  } catch (err) {
    paneEl.innerHTML = emptyState('Chat not found', esc(err.message || ''));
    return;
  }
  if (ctx.stale) return;
  const chat = data.chat;
  let chatMessages = data.messages;
  paneEl.innerHTML = `<div class="pchat-pane">
    <div class="pchat-head">
      <b class="pchat-title" id="pchat-title">${esc(chat.title || 'Chat')}</b>
      <button class="btn small" id="pchat-edit" title="Title and system prompt">Edit</button>
      <button class="btn small danger" id="pchat-delete">Delete</button>
    </div>
    <div class="transcript pchat-transcript" id="pchat-transcript">${pchatTranscriptHtml(data.messages)}</div>
    <div class="pchat-composer">
      <div class="pchat-composer-inner">
        <textarea id="pchat-input" rows="3" placeholder="Message the model… (Enter sends, Shift+Enter — newline)"></textarea>
        <div id="pchat-copilot-undo" class="copilot-undo" hidden>
          <span class="tiny faint">Helper rewrote the message.</span>
          <button type="button" class="btn small ghost" id="pchat-copilot-undo-btn">Undo</button>
        </div>
        <div id="pchat-copilot-busy" class="copilot-busy" hidden>
          <span class="spinner"></span><span class="tiny faint" id="pchat-copilot-busy-label">Helper is working…</span>
        </div>
        <div class="pchat-composer-bar">
          <select id="pchat-provider" title="Provider">${modelProviders.map((p) => `<option value="${p.id}" ${p.id === chat.provider_id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select>
          <select id="pchat-model" title="Model"><option value="">…</option></select>
          <button type="button" class="btn small ico-only" id="pchat-refresh-models" title="Refresh the provider's model list">${icon('refresh', 14)}</button>
          <select id="pchat-effort" title="Reasoning effort">
            <option value="">Effort: default</option>
            <option value="low">Effort: low</option>
            <option value="medium">Effort: medium</option>
            <option value="high">Effort: high</option>
            <option value="xhigh">Effort: xhigh</option>
            <option value="max">Effort: max</option>
          </select>
          ${copilotOn() ? `<button type="button" class="btn small ghost ico-only" id="pchat-copilot-rewrite" title="Helper: rewrite this message">${icon('sparkles', 13)}</button>
          <button type="button" class="btn small ghost ico-only" id="pchat-copilot-expand" title="Helper: expand into a task brief">${icon('list', 13)}</button>
          <button type="button" class="btn small ghost ico-only" id="pchat-copilot-translate" title="Helper: translate PL ↔ EN">${icon('globe', 13)}</button>` : ''}
          <span class="right">
            <button class="btn danger" id="pchat-stop" hidden>Stop</button>
            <button class="btn primary" id="pchat-send">Send</button>
          </span>
        </div>
      </div>
    </div>
  </div>`;
  const transcriptEl = paneEl.querySelector('#pchat-transcript');
  const input = paneEl.querySelector('#pchat-input');
  const sendBtn = paneEl.querySelector('#pchat-send');
  const stopBtn = paneEl.querySelector('#pchat-stop');
  const modelSel = paneEl.querySelector('#pchat-model');
  const provSel = paneEl.querySelector('#pchat-provider');
  const effortSel = paneEl.querySelector('#pchat-effort');
  effortSel.value = chat.effort || '';
  const scrollDown = () => { transcriptEl.scrollTop = transcriptEl.scrollHeight; };
  scrollDown();
  input.focus();

  const models = await fetchProviderModels(chat.provider_id);
  if (ctx.stale) return;
  fillModelSelect(modelSel, models, chat.model);
  provSel.title = provSel.options[provSel.selectedIndex]?.text || provSel.title;

  const patchChat = async (parts) => {
    try {
      await api.patch(`/api/provider-chats/${chat.id}`, parts);
      Object.assign(chat, parts);
    } catch (err) {
      toast(err.message || 'Could not save', 'err');
    }
  };
  provSel.onchange = async () => {
    provSel.title = provSel.options[provSel.selectedIndex]?.text || provSel.title;
    const fetched = await fetchProviderModels(provSel.value);
    const provider = modelProviders.find((x) => x.id === provSel.value);
    const wanted = provider?.default_model && fetched.some((m) => m.id === provider.default_model)
      ? provider.default_model
      : (fetched[0]?.id || modelSel.value);
    fillModelSelect(modelSel, fetched, wanted);
    await patchChat({ provider_id: provSel.value, model: modelSel.value || chat.model });
  };
  paneEl.querySelector('#pchat-refresh-models').onclick = async (event) => {
    const btn = event.currentTarget;
    btn.disabled = true;
    const fetched = await fetchProviderModels(provSel.value);
    fillModelSelect(modelSel, fetched, modelSel.value || chat.model);
    btn.disabled = false;
  };
  modelSel.onchange = () => {
    modelSel.title = modelSel.value;
    patchChat({ provider_id: provSel.value, model: modelSel.value });
  };
  effortSel.onchange = () => patchChat({ effort: effortSel.value });

  paneEl.querySelector('#pchat-edit').onclick = () => {
    let tagPicker = null;
    modal({
      title: 'Chat settings',
      body: `<label class="field"><span class="lbl">Title</span>
          <input type="text" id="pchat-set-title" value="${esc(chat.title || '')}"></label>
        <label class="field"><span class="lbl">System prompt</span>
          <textarea id="pchat-set-system" rows="4">${esc(chat.system_prompt || '')}</textarea></label>
        <div class="field"><span class="lbl">Tags</span>
          <div id="pchat-tags"></div>
          <span class="hint">Colored labels shared by agents, flows, plans, sessions and chats —
            pick existing ones or type a new name to create it.</span>
        </div>`,
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Save', kind: 'primary',
          onClick: async (overlay) => {
            const title = overlay.querySelector('#pchat-set-title').value.trim();
            const system_prompt = overlay.querySelector('#pchat-set-system').value;
            const payload = { title, system_prompt };
            // tag_ids only when the selection changed; omitting it leaves
            // the saved tags alone.
            const tagIds = tagPicker?.getIds() || [];
            if (!sameIdSet(tagIds, (chat.tags || []).map((t) => t.id))) payload.tag_ids = tagIds;
            const updated = await api.patch(`/api/provider-chats/${chat.id}`, payload);
            if (updated?.tags) chat.tags = updated.tags;
            chat.title = title;
            chat.system_prompt = system_prompt;
            paneEl.querySelector('#pchat-title').textContent = title || 'Chat';
            const row = listEl.querySelector(`[data-pchat="${chat.id}"]`);
            if (row) {
              const titleEl = row.querySelector('.chat-item-title');
              if (titleEl) titleEl.textContent = title || 'Chat';
              const tagsHtml = updated?.tags ? renderTags(updated.tags) : '';
              const tagsEl = row.querySelector('.item-tags');
              if (tagsEl) {
                if (tagsHtml) tagsEl.innerHTML = tagsHtml;
                else tagsEl.remove();
              } else if (tagsHtml) {
                const small = row.querySelector('small');
                if (small) small.insertAdjacentHTML('afterend', `<div class="item-tags">${tagsHtml}</div>`);
              }
            }
            toast('Saved', 'ok');
          },
        },
      ],
      onMount: (overlay) => {
        const host = overlay.querySelector('#pchat-tags');
        if (host) {
          try { tagPicker = mountTagPicker(host, { initial: chat.tags || [] }); }
          catch { tagPicker = null; }
        }
      },
      onClose: () => tagPicker?.destroy(),
    });
  };
  paneEl.querySelector('#pchat-delete').onclick = async () => {
    if (!await confirmAction('Delete this model chat with its whole transcript?', 'Delete')) return;
    await api.del(`/api/provider-chats/${chat.id}`);
    toast('Deleted', 'ok');
    ctx.navigate('#/sessions/chats');
  };

  let streaming = false;
  let aborter = null;
  const setStreaming = (on) => {
    streaming = on;
    sendBtn.disabled = on;
    stopBtn.hidden = !on;
    if (!on) aborter = null;
  };

  async function refreshTranscript(keepScroll = false) {
    const top = transcriptEl.scrollTop;
    let fresh;
    try {
      fresh = await api.get(`/api/provider-chats/${chat.id}`);
    } catch {
      return;
    }
    if (ctx.stale) return;
    chatMessages = fresh.messages;
    transcriptEl.innerHTML = pchatTranscriptHtml(chatMessages);
    if (keepScroll) transcriptEl.scrollTop = top;
    else scrollDown();
  }

  // Stream one reply into a bubble (reasoning opens live, then settles
  // collapsed). Returns the done payload; selection titles are the caller's.
  async function streamInto(bubbleEl, url, body) {
    const bodyEl = bubbleEl.querySelector('.md-view');
    let acc = '';
    let accThink = '';
    let thinkEl = null;
    let thinkBody = null;
    let thinkLabel = null;
    let thinkMeta = null;
    let thinkDots = null;
    const ensureThink = () => {
      if (thinkEl) return;
      const host = document.createElement('div');
      host.innerHTML = `<details class="think live" open>
          <summary>${icon('brain', 14)} <span class="think-label">thinking</span>
            <span class="meta"></span>
            <span class="dots"><span>.</span><span>.</span><span>.</span></span>
          </summary>
          <div class="think-body"></div>
        </details>`;
      thinkEl = host.firstElementChild;
      thinkBody = thinkEl.querySelector('.think-body');
      thinkLabel = thinkEl.querySelector('.think-label');
      thinkMeta = thinkEl.querySelector('.meta');
      thinkDots = thinkEl.querySelector('.dots');
      bubbleEl.prepend(thinkEl);
    };
    const settleThink = () => {
      if (!thinkEl) return;
      thinkEl.open = false;
      thinkEl.classList.remove('live');
      thinkLabel.textContent = 'reasoning';
      thinkDots.style.display = 'none';
    };
    aborter = new AbortController();
    const done = await streamChat(url, body, {
      signal: aborter.signal,
      onThinking: (delta) => {
        accThink += delta;
        if (thinkHidden()) return;    // the full text still lands server-side
        ensureThink();
        if (!thinkEl) return;
        thinkEl.open = true;
        thinkEl.classList.add('live');
        thinkLabel.textContent = 'thinking';
        thinkMeta.textContent = `${accThink.length} ch.`;
        thinkDots.style.display = '';
        thinkBody.textContent = capThink(accThink);
        thinkBody.scrollTop = thinkBody.scrollHeight;   // follow the stream
        if (!acc) bodyEl.innerHTML = '';
        scrollDown();
      },
      onDelta: (delta) => {
        acc += delta;
        settleThink();
        bodyEl.innerHTML = md(acc);
        scrollDown();
      },
    });
    settleThink();
    return done;
  }

  const send = async () => {
    const text = input.value.trim();
    if (!text || streaming) return;
    setStreaming(true);
    input.value = '';
    syncPchatComposing();
    transcriptEl.querySelector('.empty')?.remove();
    transcriptEl.insertAdjacentHTML('beforeend',
      `<div class="msg user pchat-msg"><div class="who">${icon('user', 14)}</div>`
      + `<div class="pchat-body"><div class="bubble"><div class="md-view">${md(text)}</div></div></div></div>`);
    const skeleton = document.createElement('div');
    skeleton.innerHTML = `<div class="msg pchat-msg"><div class="who">${icon('brain', 14)}</div>`
      + `<div class="pchat-body"><div class="bubble"><div class="md-view">`
      + '<span class="tiny faint">thinking…</span></div></div></div></div>';
    const bubbleEl = skeleton.firstElementChild.querySelector('.bubble');
    transcriptEl.appendChild(skeleton.firstElementChild);
    scrollDown();
    try {
      const done = await streamInto(bubbleEl, `/api/provider-chats/${chat.id}/messages`,
                                    { content: text });
      if (done && done.title) {
        chat.title = done.title;
        paneEl.querySelector('#pchat-title').textContent = done.title;
        const row = listEl.querySelector(`[data-pchat="${chat.id}"] .chat-item-title`);
        if (row) row.textContent = done.title;
      }
      await refreshTranscript();
    } catch (err) {
      if (err.name === 'AbortError') {
        await waitForIdle();   // the stopped reply settles server-side; then show it
      } else {
        toast(err.message || 'The provider failed', 'err');
      }
      await refreshTranscript();
    } finally {
      setStreaming(false);
      input.focus();
    }
  };

  const regenerate = async (rootId) => {
    if (streaming) return;
    const slotEl = transcriptEl.querySelector(`[data-root="${rootId}"]`);
    if (!slotEl) return;
    setStreaming(true);
    const bubbleEl = slotEl.querySelector('.bubble');
    bubbleEl.innerHTML = '<div class="md-view"><span class="tiny faint">thinking…</span></div>';
    try {
      await streamInto(bubbleEl,
        `/api/provider-chats/${chat.id}/messages/${rootId}/regenerate`, {});
      await refreshTranscript(true);
    } catch (err) {
      if (err.name !== 'AbortError') {
        toast(err.message || 'Regeneration failed', 'err');
      } else {
        await waitForIdle();
      }
      await refreshTranscript(true);
    } finally {
      setStreaming(false);
    }
  };

  const deleteMessage = async (msgId, cascade) => {
    try {
      await api.del(`/api/provider-chats/${chat.id}/messages/${msgId}?cascade=${cascade}`);
    } catch (err) {
      toast(err.message || 'Could not delete the message', 'err');
      return;
    }
    toast(cascade ? 'Messages deleted — rewound to before this point' : 'Message deleted', 'ok');
    await refreshTranscript(true);
  };

  transcriptEl.addEventListener('click', async (event) => {
    const btn = event.target.closest('[data-pact]');
    if (!btn) return;
    const act = btn.dataset.pact;
    if (act === 'copy') {
      const msg = chatMessages.find((m) => m.id === btn.dataset.msg);
      const text = msg?.content || '';
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
      }
      toast('Copied', 'ok');
    } else if (act === 'regenerate') {
      regenerate(btn.dataset.root);
    } else if (act === 'variant-prev' || act === 'variant-next') {
      const rootId = btn.dataset.root;
      const slot = pchatSlots(chatMessages).find((s) => s.root.id === rootId);
      if (!slot || slot.variants.length < 2) return;
      const idx = slot.variants.findIndex((v) => v.id === slot.active.id);
      const step = act === 'variant-next' ? 1 : -1;
      const target = slot.variants[(idx + step + slot.variants.length) % slot.variants.length];
      try {
        await api.post(`/api/provider-chats/${chat.id}/messages/${rootId}/activate-variant`,
                       { variant_id: target.id });
      } catch (err) {
        toast(err.message || 'Could not switch the answer', 'err');
        return;
      }
      const rootRow = chatMessages.find((m) => m.id === rootId);
      if (rootRow) rootRow.active_variant_id = target.id;
      const el = transcriptEl.querySelector(`[data-root="${rootId}"]`);
      if (el) {
        el.outerHTML = pchatSlotHtml(
          pchatSlots(chatMessages).find((s) => s.root.id === rootId));
      }
    } else if (act === 'delete') {
      const msgId = btn.dataset.msg;
      modal({
        title: 'Delete this message?',
        body: `<p class="tiny faint">This changes the transcript only. Deleting a user message
          also deletes the reply under it. Deleting a reply removes only that answer — its
          other variants stay switchable. "This and later" also removes every following message.</p>`,
        actions: [
          { label: 'Cancel', kind: 'ghost' },
          { label: 'This message only', kind: 'ghost',
            onClick: async () => { await deleteMessage(msgId, false); } },
          { label: 'This and later messages', kind: 'danger',
            onClick: async () => { await deleteMessage(msgId, true); } },
        ],
      });
    }
  });

  const waitForIdle = async () => {
    for (let i = 0; i < 20 && !ctx.stale; i++) {
      try {
        const st = await api.get(`/api/provider-chats/${chat.id}/stream-state`);
        if (!st.generating) return;
      } catch { return; }
      await new Promise((r) => setTimeout(r, 250));
    }
  };

  // Reaching a chat whose reply is still generating (left mid-reply and
  // came back): show the live partial in place — appended for a fresh
  // send, over the slot being regenerated otherwise — and poll until the
  // server settles it, then swap in the persisted transcript.
  let pollTimer = null;
  const stopPolling = () => { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } };
  const attachToGeneration = () => {
    stopPolling();
    setStreaming(true);
    let bubbleEl = null;
    const render = (st) => {
      if (!bubbleEl) {
        const slotEl = st.fork_of_id
          ? transcriptEl.querySelector(`[data-root="${st.fork_of_id}"]`)
          : null;
        bubbleEl = slotEl?.querySelector('.bubble');
        if (!bubbleEl) {
          const skeleton = document.createElement('div');
          skeleton.innerHTML = `<div class="msg pchat-msg"><div class="who">${icon('brain', 14)}</div>`
            + `<div class="pchat-body"><div class="bubble"></div></div></div>`;
          bubbleEl = skeleton.firstElementChild.querySelector('.bubble');
          transcriptEl.appendChild(skeleton.firstElementChild);
        }
      }
      const think = st.thinking && !thinkHidden()
        ? `<details class="think"${st.text ? '' : ' open'}>`
          + `<summary>${icon('brain', 14)} <span class="think-label">${st.text ? 'reasoning' : 'thinking'}</span>`
          + `<span class="meta">${st.thinking.length} ch.</span></summary>`
          + `<div class="think-body">${esc(capThink(st.thinking))}</div></details>`
        : '';
      bubbleEl.innerHTML = think
        + `<div class="md-view">${st.text ? md(st.text) : '<span class="tiny faint">thinking…'}</div>`;
      const liveThink = bubbleEl.querySelector('.think-body');
      if (liveThink) liveThink.scrollTop = liveThink.scrollHeight;
      scrollDown();
    };
    const tick = async () => {
      if (ctx.stale) { stopPolling(); return; }
      let st;
      try { st = await api.get(`/api/provider-chats/${chat.id}/stream-state`); }
      catch { return; }
      if (!st.generating) {
        stopPolling();
        setStreaming(false);
        await refreshTranscript();
        return;
      }
      render(st);
    };
    pollTimer = setInterval(tick, 800);
    tick();
  };

  // Typing breathes on this chat's list row, like a generating reply.
  const syncPchatComposing = () => {
    document.querySelectorAll('.item.is-composing')
      .forEach((el) => el.classList.remove('is-composing'));
    if (input.value.trim()) {
      document.querySelector(`[data-pchat="${chat.id}"]`)
        ?.classList.add('is-composing');
    }
  };
  input.oninput = syncPchatComposing;
  syncPchatComposing();

  // Helper transforms, same pattern as the session composer.
  let pchatUndoText = null;
  const pchatUndoRow = paneEl.querySelector('#pchat-copilot-undo');
  const pchatBusyRow = paneEl.querySelector('#pchat-copilot-busy');
  const pchatBusyLabel = paneEl.querySelector('#pchat-copilot-busy-label');
  const PCHAT_TRANSFORM_LABELS = {
    rewrite: 'Rewriting your instruction…',
    expand: 'Expanding into a task brief…',
    translate: 'Translating…',
  };
  const setPchatBusy = (on, kind) => {
    if (pchatBusyRow) pchatBusyRow.hidden = !on;
    if (on && pchatBusyLabel) {
      pchatBusyLabel.textContent = PCHAT_TRANSFORM_LABELS[kind] || 'Helper is working…';
    }
    paneEl.querySelectorAll('#pchat-copilot-rewrite, #pchat-copilot-expand, #pchat-copilot-translate')
      .forEach((b) => { b.disabled = on; });
  };
  const runPchatTransform = async (kind) => {
    const before = input.value;
    if (!before.trim()) { toast('Type something first', 'err'); return; }
    setPchatBusy(true, kind);
    let acc = '';
    try {
      await copilotStream(kind, { text: before },
        (d) => { acc += d; input.value = acc; });
    } catch (err) {
      input.value = before;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      setPchatBusy(false);
      toast(err.message || 'Helper failed', 'err');
      return;
    }
    setPchatBusy(false);
    if (!acc.trim()) input.value = before;
    else {
      pchatUndoText = before;
      if (pchatUndoRow) pchatUndoRow.hidden = false;
      toast('Helper rewrote the message — Undo is above the box', 'ok');
    }
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  };
  if (copilotOn()) {
    const rw = paneEl.querySelector('#pchat-copilot-rewrite');
    if (rw) rw.onclick = () => runPchatTransform('rewrite');
    const ex = paneEl.querySelector('#pchat-copilot-expand');
    if (ex) ex.onclick = () => runPchatTransform('expand');
    const tr = paneEl.querySelector('#pchat-copilot-translate');
    if (tr) tr.onclick = () => runPchatTransform('translate');
    const undoBtn = paneEl.querySelector('#pchat-copilot-undo-btn');
    if (undoBtn) undoBtn.onclick = () => {
      if (pchatUndoText !== null) input.value = pchatUndoText;
      pchatUndoText = null;
      if (pchatUndoRow) pchatUndoRow.hidden = true;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.focus();
    };
  }

  sendBtn.onclick = send;
  stopBtn.onclick = async () => {
    try { await api.post(`/api/provider-chats/${chat.id}/stop`); } catch { /* already finished */ }
    aborter?.abort();
  };
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send(); }
  });
  if (data.generating) attachToGeneration();
}

function newSessionModal(agents, ctx) {
  const project = currentProject();
  const projectId = currentProjectId();
  // Only agents usable in this context: the global library plus the ones
  // bound to the current project — a project's agent never leaks elsewhere.
  const active = agents.filter((a) => !a.is_archived
    && (!a.project_id || a.project_id === projectId));
  if (!active.length) {
    toast(projectId
      ? 'No agents in this project — create one (or use a global agent) first.'
      : 'Create an agent first.', 'err');
    return;
  }
  const defaultDir = project ? (project.default_cwd || project.root_path) : '';
  const body = `
    <label class="field"><span class="lbl">Agent</span>
      <select id="s-agent">${active.map((a) => `<option value="${a.id}">${esc(a.emoji)} ${esc(a.name)} · ${esc(a.engine)}${a.project_id ? ` · ${esc(project?.name || 'project')}` : ' · global'}</option>`).join('')}</select>
    </label>
    <label class="field"><span class="lbl">Session title</span>
      <input type="text" id="s-title" value="New chat">
    </label>
    <div class="field">
      <span class="lbl">Project</span>
      <div class="row gap-8">
        ${projectId
          ? `<span class="chip proj">${icon('folder', 11)}<span class="chip-lbl">${esc(project?.name || 'project')}</span></span>
             <span class="tiny faint">created in the current context</span>`
          : `<span class="chip glob">${icon('globe', 11)}<span class="chip-lbl">no project — a global chat</span></span>`}
      </div>
    </div>
    <label class="field"><span class="lbl">Working directory</span>
      <input type="text" id="s-cwd" class="mono" value="${esc(defaultDir)}"
             placeholder="${projectId ? 'the project directory' : '/path/to/repo (required for a global chat)'}">
      <span class="hint">${projectId
        ? 'Defaults to the project path — override it only for a special case.'
        : 'A chat without a project needs a directory to work in (the agent’s own, if set).'}</span>
    </label>
    <label class="field flex gap-9 items-center">
      <input type="checkbox" id="s-isolate" class="w-auto">
      <span>Isolate the agent's work in a git worktree</span>
    </label>
    <div class="tiny faint" id="s-isolate-hint"></div>
    <div class="field"><span class="lbl">Tags</span>
      <div id="s-tags"></div>
      <span class="hint">Colored labels shared by agents, flows, plans, sessions and chats —
        pick existing ones or type a new name to create it.</span>
    </div>`;
  let tagPicker = null;
  modal({
    title: 'New session', body,
    // The checkbox used to be hard-coded to `checked`, so every chat started in a
    // worktree even when the agent had isolation switched off — the session setting
    // wins over the agent one and nothing in the UI could change it afterwards.
    onClose: () => tagPicker?.destroy(),
    onMount: (overlay) => {
      const tagHost = overlay.querySelector('#s-tags');
      if (tagHost) {
        try { tagPicker = mountTagPicker(tagHost, { initial: [] }); }
        catch { tagPicker = null; }
      }
      const select = overlay.querySelector('#s-agent');
      const box = overlay.querySelector('#s-isolate');
      const hint = overlay.querySelector('#s-isolate-hint');
      const cwd = overlay.querySelector('#s-cwd');
      const sync = () => {
        const chosen = active.find((a) => a.id === select.value);
        box.checked = chosen ? chosen.isolate_worktree !== false : true;
        hint.textContent = chosen && chosen.isolate_worktree === false
          ? `Agent “${chosen.name}” has isolation switched off — the chat will work directly in its directory.`
          : 'A copy of the project on its own branch; the agent never touches your working copy.';
        if (!cwd.value) cwd.value = chosen?.working_dir || '';
      };
      select.addEventListener('change', sync);
      sync();
    },
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Create', kind: 'primary',
        onClick: async (overlay) => {
          const cwd = overlay.querySelector('#s-cwd').value.trim();
          if (!projectId && !cwd) {
            throw new Error('A chat without a project needs a working directory');
          }
          const session = await api.post('/api/sessions', {
            agent_id: overlay.querySelector('#s-agent').value,
            title: overlay.querySelector('#s-title').value.trim() || 'New chat',
            isolate_worktree: overlay.querySelector('#s-isolate').checked,
            working_dir: cwd,
            // Always explicit: a project session in a project context, a global
            // chat (null) in the Global context.
            project_id: projectId || null,
            tag_ids: tagPicker?.getIds() || [],
          });
          ctx.navigate(`#/sessions/${session.id}`);
        },
      },
    ],
  });
}
