import { api, ApiError } from '../api.js';
import { esc, modal, toast, confirmAction, emptyState, filterBox, wireFilter, infoButton } from '../ui.js';
import { fetchTags, invalidateTagsCache, findTagByName, isValidTagColor, createTag, tagDotHtml, tagChipHtml } from '../tags.js';

// The "Definitions" view — global tag management under System. Tags are
// global (no project scope), so this view is in NO_CTX_VIEWS like the other
// system-level views. The list, create, edit and delete all go through the
// frozen /api/tags API; the shared picker module (../tags.js) supplies the
// cached fetch, the color validator and the dot/chip rendering, and its
// cache is invalidated after every mutation so the next fetch is fresh.

const ENTITY_TYPES = [
  ['agent', 'Agents'],
  ['flow', 'Flows'],
  ['plan', 'Plans'],
  ['session', 'Sessions'],
  ['chat', 'Chats'],
];

// Frozen palette (docs/tags-api-spec.md §6) — the create form defaults to a
// random member; the server re-picks from the same list when no color is sent.
const PALETTE = ['#6366f1', '#0ea5e9', '#10b981', '#f59e0b', '#ef4444',
  '#8b5cf6', '#ec4899', '#14b8a6', '#f97316', '#84cc16', '#06b6d4', '#eab308'];

const randomColor = () => PALETTE[Math.floor(Math.random() * PALETTE.length)];

// The wire field is `usage_by_type` (§5); tolerate the `usage` shorthand so
// the counts still render if a backend build uses it. Always zero-filled,
// always in the frozen order.
function usageOf(tag) {
  const raw = tag?.usage_by_type || tag?.usage || {};
  const out = {};
  for (const [key] of ENTITY_TYPES) out[key] = Number(raw[key] || 0);
  return out;
}

function usageTotal(tag) {
  return ENTITY_TYPES.reduce((sum, [key]) => sum + usageOf(tag)[key], 0);
}

// fetchTags() is the picker's cached GET /api/tags. Fall back to a direct
// fetch if the cache helper is unavailable or returns an unexpected shape.
async function loadAllTags() {
  try {
    const data = await fetchTags(true);
    const list = Array.isArray(data) ? data : data?.tags;
    if (Array.isArray(list)) return list;
  } catch { /* fall through to the direct fetch below */ }
  const data = await api.get('/api/tags');
  return Array.isArray(data) ? data : data?.tags || [];
}

function invalidateCache() {
  try { invalidateTagsCache(); } catch { /* cache helpers are best-effort */ }
}

// findTagByName accepts either (name) or (tags, name) depending on the
// picker build — dispatch on arity and fall back to a local scan.
async function lookupTag(name, tags) {
  try {
    const found = findTagByName.length >= 2
      ? await findTagByName(tags, name)
      : await findTagByName(name);
    if (found) return found;
  } catch { /* fall through to the local scan */ }
  const wanted = name.trim().toLowerCase();
  return tags.find((t) => String(t.name || '').trim().toLowerCase() === wanted) || null;
}

// Dot/chip helpers take a tag object; if a build expects a bare color, the
// result will not carry the tag's color and we render the fallback instead.
function dotHtml(tag) {
  try {
    const html = tagDotHtml(tag);
    if (typeof html === 'string' && html.includes(tag.color)) return html;
  } catch { /* fall through */ }
  return `<span class="tag-dot" style="background:${esc(tag.color)}" aria-hidden="true"></span>`;
}

function chipHtml(tag) {
  try {
    const html = tagChipHtml(tag);
    if (typeof html === 'string' && html.includes(tag.color)) return html;
  } catch { /* fall through */ }
  return `<span class="chip" style="background:${esc(tag.color)};color:#fff;border-color:transparent">${esc(tag.name)}</span>`;
}

function validColor(value) {
  try { return Boolean(isValidTagColor(value)); } catch { return /^#[0-9a-fA-F]{6}$/.test(value || ''); }
}

// Create through the picker's helper, positional form matching
// createTag(name, color) in ../tags.js; if it rejects with a
// validation error for input we already validated locally, retry once
// directly against the frozen endpoint — a 422 means nothing was created.
async function createViaApi(name, color) {
  try {
    const created = await createTag(name, color);
    if (created && typeof created === 'object' && created.id) return created;
    throw new TypeError('createTag returned no tag');
  } catch (err) {
    // A 422 for input we already validated (or a bad return shape) means the
    // helper's call form did not match — nothing was created, so retry once
    // directly. Real API errors (409, 404, 5xx) are reported as-is.
    if (err instanceof ApiError && err.status !== 422) throw err;
    if (err instanceof TypeError || (err instanceof ApiError && err.status === 422)) {
      return api.post('/api/tags', { name, color });
    }
    throw err;
  }
}

function tagFormHtml({ name = '', color = randomColor() } = {}) {
  return `<label class="field"><span class="lbl">Name</span>
      <input type="text" id="tag-name" value="${esc(name)}" placeholder="e.g. Urgent" maxlength="120">
      <span class="hint">Names are unique case-insensitively and are trimmed.</span>
    </label>
    <div class="field"><span class="lbl">Color</span>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <input type="color" id="tag-color" value="${esc(color)}" style="width:44px;height:32px;padding:2px">
        <input type="text" id="tag-color-hex" class="mono" value="${esc(color)}"
          placeholder="#6366f1" style="width:110px" aria-label="Color as hex">
        <button type="button" class="btn small" id="tag-color-random" title="Pick another random palette color">Random</button>
      </div>
      <span class="hint">A <b>#RRGGBB</b> value. Defaults to a random palette color.</span>
    </div>`;
}

function wireColorInputs(overlay) {
  const picker = overlay.querySelector('#tag-color');
  const hex = overlay.querySelector('#tag-color-hex');
  const randomBtn = overlay.querySelector('#tag-color-random');
  if (!picker || !hex) return;
  picker.addEventListener('input', () => { hex.value = picker.value; });
  hex.addEventListener('input', () => {
    if (validColor(hex.value.trim())) picker.value = hex.value.trim();
  });
  randomBtn?.addEventListener('click', () => {
    const next = randomColor();
    picker.value = next;
    hex.value = next;
  });
}

function readForm(overlay) {
  const name = overlay.querySelector('#tag-name').value.trim();
  const color = overlay.querySelector('#tag-color-hex').value.trim()
    || overlay.querySelector('#tag-color').value;
  if (!name) throw new Error('Name is required');
  if (name.length > 120) throw new Error('Name must be at most 120 characters');
  if (!validColor(color)) throw new Error('Color must be a #RRGGBB value, e.g. #6366f1');
  return { name, color };
}

function openCreateForm(ctx, tags) {
  modal({
    title: 'New tag',
    body: tagFormHtml(),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Create', kind: 'primary',
        onClick: async (overlay) => {
          const { name, color } = readForm(overlay);
          const clash = await lookupTag(name, tags);
          if (clash) throw new Error(`A tag named "${clash.name}" already exists`);
          await createViaApi(name, color);
          invalidateCache();
          toast('Tag created', 'ok');
          definitionsView([], ctx);
        },
      },
    ],
    onMount: (overlay) => {
      wireColorInputs(overlay);
      overlay.querySelector('#tag-name').focus();
    },
  });
}

function openEditForm(ctx, tag) {
  modal({
    title: 'Edit tag',
    body: tagFormHtml({ name: tag.name, color: tag.color }),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Save', kind: 'primary',
        onClick: async (overlay) => {
          const { name, color } = readForm(overlay);
          const payload = {};
          if (name !== tag.name) payload.name = name;
          if (color !== tag.color) payload.color = color;
          if (!Object.keys(payload).length) return;   // nothing changed — just close
          await api.patch(`/api/tags/${tag.id}`, payload);
          invalidateCache();
          toast('Tag saved', 'ok');
          definitionsView([], ctx);
        },
      },
    ],
    onMount: (overlay) => {
      wireColorInputs(overlay);
      overlay.querySelector('#tag-name').focus();
      overlay.querySelector('#tag-name').select();
    },
  });
}

async function deleteTag(ctx, tag) {
  const total = usageTotal(tag);
  const warning = total > 0
    ? `Delete the tag "${tag.name}"? It is assigned to ${total} entit${total === 1 ? 'y' : 'ies'} — `
      + 'those assignments will be removed. The entities themselves and their other tags are kept.'
    : `Delete the tag "${tag.name}"? It is not assigned anywhere. This cannot be undone.`;
  if (!await confirmAction(warning, 'Delete')) return;
  try {
    await api.del(`/api/tags/${tag.id}`);
    invalidateCache();
    toast('Tag deleted', 'ok');
  } catch (err) {
    toast(err.message || 'Could not delete the tag', 'err');
    return;
  }
  definitionsView([], ctx);
}

export async function definitionsView(_args, ctx) {
  ctx.setChrome('Definitions',
    '<button class="btn primary" id="new-tag">+ New tag</button>',
    infoButton('Tags are <b>global</b> — visible from every project context and assignable to agents, flows, plans, sessions and chats. '
      + 'Deleting a tag removes only its assignments; the tagged entities are kept.'));
  ctx.view.innerHTML = '<div class="empty">loading…</div>';

  let tags;
  try {
    tags = await loadAllTags();
  } catch (err) {
    if (ctx.stale) return;
    ctx.view.innerHTML = `<div class="notice err">Could not load the tags: ${esc(err.message)}</div>
      <p style="margin-top:12px"><button class="btn" id="retry-tags">Retry</button></p>`;
    document.getElementById('retry-tags').onclick = () => definitionsView([], ctx);
    return;
  }
  if (ctx.stale) return;

  const rows = tags.map((tag) => {
    const usage = usageOf(tag);
    return `<tr data-tag="${esc(tag.id)}" data-filter-name="${esc(tag.name)}">
      <td><span style="display:inline-flex;align-items:center;gap:8px">${dotHtml(tag)}<b>${esc(tag.name)}</b>${chipHtml(tag)}</span>
        <div class="tiny faint mono">${esc(tag.color)}</div></td>
      ${ENTITY_TYPES.map(([key]) => `<td class="right">${usage[key]}</td>`).join('')}
      <td class="right"><b>${usageTotal(tag)}</b></td>
      <td class="right" style="white-space:nowrap">
        <button class="btn small" data-act="edit">Edit</button>
        <button class="btn small danger" data-act="delete">Delete</button>
      </td>
    </tr>`;
  }).join('');

  ctx.view.innerHTML = tags.length
    ? `${filterBox('definitions', 'Search tags…')}
       <table class="table">
         <thead><tr><th>Tag</th>${ENTITY_TYPES.map(([, label]) => `<th class="right">${label}</th>`).join('')}<th class="right">Total</th><th></th></tr></thead>
         <tbody>${rows}</tbody>
       </table>`
    : emptyState('No tags yet', 'Create your first tag — it can then be attached to agents, flows, plans, sessions and chats.');

  document.getElementById('new-tag').onclick = () => openCreateForm(ctx, tags);
  wireFilter(ctx.view, 'definitions');
  ctx.view.querySelectorAll('[data-tag]').forEach((row) => {
    const tag = tags.find((t) => t.id === row.dataset.tag);
    row.querySelector('[data-act="edit"]').onclick = () => openEditForm(ctx, tag);
    row.querySelector('[data-act="delete"]').onclick = () => deleteTag(ctx, tag);
  });
}
