import { api, ApiError } from '../../api.js';
import {
  esc, modal, toast, confirmAction, emptyState, wireFilter, infoButton, listBar, moreMenu, viewMode, wireViewToggle,
  icon, wireBulkBar,
} from '../../ui.js';
import { fetchTags, invalidateTagsCache, findTagByName, isValidTagColor, createTag, tagChipHtml } from '../../tags.js';

// Tags section under Definitions — global colored labels assignable across all
// supported entity types. Exported as a standalone section module so future
// definition types can live beside it in `views/definitions/` and register in
// `views/definitions.js`.

const ENTITY_TYPES = [
  ['agent', 'Agents'],
  ['flow', 'Flows'],
  ['plan', 'Plans'],
  ['session', 'Chats'],
  ['chat', 'Model chats'],
  ['project', 'Projects'],
  ['prompt', 'Prompts'],
  ['machine', 'Machines'],
  ['provider', 'Providers'],
  ['command', 'Commands'],
  ['group', 'Groups'],
  ['run', 'Runs'],
];

// Frozen palette (docs/tags-api-spec.md §6) — the create form defaults to a
// random member; the server re-picks from the same list when no color is sent.
const PALETTE = ['#6366f1', '#0ea5e9', '#10b981', '#f59e0b', '#ef4444',
  '#8b5cf6', '#ec4899', '#14b8a6', '#f97316', '#84cc16', '#06b6d4', '#eab308'];

const randomColor = () => PALETTE[Math.floor(Math.random() * PALETTE.length)];

// The wire field is `usage_by_type`; tolerate the `usage` shorthand so the
// counts still render if a backend build uses it. Always zero-filled, always
// in ENTITY_TYPES order.
function usageOf(tag) {
  const raw = tag?.usage_by_type || tag?.usage || {};
  const out = {};
  for (const [key] of ENTITY_TYPES) out[key] = Number(raw[key] || 0);
  return out;
}

function usageTotal(tag) {
  return ENTITY_TYPES.reduce((sum, [key]) => sum + usageOf(tag)[key], 0);
}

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

const chipHtml = (tag) => tagChipHtml(tag);

function validColor(value) {
  try { return Boolean(isValidTagColor(value)); } catch { return /^#[0-9a-fA-F]{6}$/.test(value || ''); }
}

async function createViaApi(name, color) {
  try {
    const created = await createTag(name, color);
    if (created && typeof created === 'object' && created.id) return created;
    throw new TypeError('createTag returned no tag');
  } catch (err) {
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
      <div class="flex gap-8 items-center flex-wrap">
        <input type="color" id="tag-color" value="${esc(color)}" class="w-44 h-32 p-2">
        <input type="text" id="tag-color-hex" class="mono w-110" value="${esc(color)}"
          placeholder="#6366f1" aria-label="Color as hex">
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
          tagsDefinitionSection(ctx);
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
          if (!Object.keys(payload).length) return;
          await api.patch(`/api/tags/${tag.id}`, payload);
          invalidateCache();
          toast('Tag saved', 'ok');
          tagsDefinitionSection(ctx);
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
  tagsDefinitionSection(ctx);
}

const quoted = (tags) => {
  const names = tags.slice(0, 8).map((tag) => `"${tag.name}"`).join(', ');
  return tags.length > 8 ? `${names} and ${tags.length - 8} more` : names;
};
const countOf = (n) => `${n} ${n === 1 ? 'tag' : 'tags'}`;

/** Delete several tags after one question; `onlyUnused` spares those taken into use since. */
async function deleteTags(ctx, tags, { onlyUnused = false } = {}) {
  if (!tags.length) return;
  const used = tags.reduce((sum, tag) => sum + usageTotal(tag), 0);
  const message = `Delete ${countOf(tags.length)}: ${quoted(tags)}? `
    + (used ? `${used} ${used === 1 ? 'assignment' : 'assignments'} will be removed; what they were on is kept.`
      : 'They are not assigned anywhere.') + ' This cannot be undone.';
  if (!await confirmAction(message, 'Delete')) return;
  try {
    const { deleted } = await api.post('/api/tags/bulk-delete', { ids: tags.map((tag) => tag.id), only_unused: onlyUnused });
    const left = tags.length - deleted;
    toast(`Deleted ${countOf(deleted)}${left ? ` · ${left} skipped: in use by now or already gone` : ''}`, 'ok');
  } catch (err) {
    toast(err.message || 'Could not delete the tags', 'err');
    return;
  }
  invalidateCache();
  picked.clear();
  ctx.view.classList.remove('selecting');
  tagsDefinitionSection(ctx);
}

// The chart folds the twelve kinds into four that carry nearly all the tags, plus the
// rest: more colours than that cannot be told apart in a thin bar. The colour belongs to
// the kind, never to its rank, and the table view has every kind in a column of its own.
const PARTS = [
  ['flows', 'Flows', ['flow', 'plan', 'group']],
  ['runs', 'Runs', ['run']],
  ['chats', 'Chats', ['session', 'chat']],
  ['agents', 'Agents', ['agent']],
  ['other', 'Everything else', ['project', 'prompt', 'machine', 'provider', 'command']],
];
let tagSort = 'use';
const picked = new Set();      // ids ticked while "Select" is on; kept when the order or the layout changes

const partsOf = (tag) => {
  const usage = usageOf(tag);
  return PARTS.map(([key, label, types]) => ({ key, label, value: types.reduce((sum, type) => sum + usage[type], 0) }));
};

/** What a tag is on, spelled out: the tooltip of its bar and what a screen reader says. */
const spelled = (tag) => {
  const usage = usageOf(tag);
  const names = Object.fromEntries(ENTITY_TYPES);
  return PARTS.flatMap(([, , types]) => types).filter((key) => usage[key]).map((key) => `${names[key]} ${usage[key]}`);
};

const checkHtml = (tag) => `<input type="checkbox" class="bulk-check" data-bulk-id="${esc(tag.id)}"${picked.has(tag.id) ? ' checked' : ''} aria-label="Select ${esc(tag.name)}">`;
const pickedClass = (tag) => (picked.has(tag.id) ? ' bulk-on' : '');
const CHECK_ALL = '<input type="checkbox" class="bulk-check-all" title="Select all" aria-label="Select all">';
const cleanButton = (unused) => (unused.length
  ? `<button type="button" class="btn small" data-clean-tags>${icon('x', 12)} Remove unused</button>` : '');

/** Two parts: the tags in use with their bars, and the unused ones as a plain cloud. */
function gridHtml(tags, menu) {
  const used = tags.filter(usageTotal);
  const unused = tags.filter((tag) => !usageTotal(tag));
  const most = Math.max(1, ...used.map(usageTotal));
  const present = PARTS.filter((_, i) => used.some((tag) => partsOf(tag)[i].value));
  const row = (tag) => {
    const sum = usageTotal(tag);
    const words = spelled(tag);
    return `<div class="tag-row${pickedClass(tag)}" data-bulk-row data-tag="${esc(tag.id)}" data-filter-name="${esc(tag.name)}" data-card='[data-act="edit"]' tabindex="0"
        data-tip="${esc(words.join('\n'))}" aria-label="${esc(`${tag.name}: ${words.join(', ')}`)}">
      <span class="tag-row-name">${checkHtml(tag)}${chipHtml(tag)}</span>
      <span class="tag-track"><span class="tag-bar" style="width:${(sum / most) * 100}%">${partsOf(tag).filter((part) => part.value)
        .map((part) => `<i class="viz-${part.key}" style="flex:${part.value}"></i>`).join('')}</span></span>
      <b class="tag-sum">${sum}</b>${menu()}</div>`;
  };
  const item = (tag) => `<span class="tag-item${pickedClass(tag)}" data-bulk-row data-tag="${esc(tag.id)}" data-filter-name="${esc(tag.name)}" data-card='[data-act="edit"]' tabindex="0" title="Edit ${esc(tag.name)}">
      ${checkHtml(tag)}${chipHtml(tag)}${menu()}</span>`;
  return `${used.length ? `<section class="card tag-sect">
      <header>${CHECK_ALL}<h2>In use</h2><span class="faint">${used.length}</span>
        <div class="viz-legend">${present.map(([key, label]) => `<span><i class="viz-${key}"></i>${esc(label)}</span>`).join('')}</div></header>
      ${used.map(row).join('')}</section>` : ''}
    ${unused.length ? `<section class="card tag-sect">
      <header>${used.length ? '' : CHECK_ALL}<h2>Not used yet</h2><span class="faint">${unused.length}</span><span class="right">${cleanButton(unused)}</span></header>
      <div class="tag-cloud">${unused.map(item).join('')}</div></section>` : ''}`;
}

function tableHtml(tags, menu) {
  const kinds = ENTITY_TYPES.filter(([key]) => tags.some((tag) => usageOf(tag)[key]));
  return `<div class="overflow-x-auto"><table class="table">
    <thead><tr><th class="w-30">${CHECK_ALL}</th><th>Tag</th>${kinds.map(([, label]) => `<th class="right">${esc(label)}</th>`).join('')}<th class="right">Total</th><th></th></tr></thead>
    <tbody>${tags.map((tag) => {
      const usage = usageOf(tag);
      return `<tr class="${pickedClass(tag)}" data-tag="${esc(tag.id)}" data-filter-name="${esc(tag.name)}" data-card='[data-act="edit"]' tabindex="0">
        <td>${checkHtml(tag)}</td><td>${chipHtml(tag)}</td>${kinds.map(([key]) => `<td class="right">${usage[key] || '<span class="faint">–</span>'}</td>`).join('')}
        <td class="right"><b>${usageTotal(tag)}</b></td><td class="right nowrap">${menu()}</td></tr>`;
    }).join('')}</tbody></table></div>`;
}

const percent = (value, whole) => {
  const share = (value / whole) * 100;
  return share > 0 && share < 1 ? '<1%' : `${Math.round(share)}%`;
};

/** Beside the list: what all the tags together are on, and how many of them are in use. */
function summaryHtml(tags) {
  const total = tags.reduce((sum, tag) => sum + usageTotal(tag), 0);
  if (!total) return '';
  const names = Object.fromEntries(ENTITY_TYPES);
  const on = (type) => tags.reduce((sum, tag) => sum + usageOf(tag)[type], 0);
  const parts = PARTS.map(([key, label, types]) => {
    const kinds = types.map((type) => [names[type], on(type)]).filter(([, value]) => value);
    return { key, label, value: kinds.reduce((sum, [, value]) => sum + value, 0),
      tip: kinds.map(([name, value]) => `${name} ${value}`).join('\n') };
  }).filter((part) => part.value);
  // The ring is 100 units long; a small gap of the card's own colour parts the slices.
  const gap = parts.length > 1 ? 0.8 : 0;
  let at = 0;
  const ring = parts.map((part) => {
    const size = (part.value / total) * 100;
    const arc = `<circle cx="60" cy="60" r="48" pathLength="100" stroke="var(--viz-${part.key})" stroke-dasharray="${Math.max(size - gap, 0.4)} 100"
      stroke-dashoffset="${-at}" data-tip="${esc(part.tip)}"></circle>`;
    at += size;
    return arc;
  }).join('');
  const used = tags.filter(usageTotal).length;
  return `<aside class="tag-side">
    <section class="card tag-sum-card"><h2>What tags are on</h2>
      <div class="tag-ring"><svg viewBox="0 0 120 120" role="img" aria-label="${esc(parts.map((part) => `${part.label} ${part.value}`).join(', '))}">${ring}</svg>
        <div><b>${total}</b><span>${total === 1 ? 'use' : 'uses'}</span></div></div>
      <ul>${parts.map((part) => `<li data-tip="${esc(part.tip)}"><i class="viz-${part.key}"></i><span>${esc(part.label)}</span><b>${part.value}</b><small>${percent(part.value, total)}</small></li>`).join('')}</ul>
    </section>
    <section class="card tag-sum-card"><h2>Tags in use</h2>
      <p><b>${used}</b> of ${tags.length}<small>${percent(used, tags.length)}</small></p>
      <div class="tag-meter" aria-hidden="true"><i style="width:${(used / tags.length) * 100}%"></i></div>
    </section></aside>`;
}

/** The tooltip of the bars: it follows the pointer, and shows on keyboard focus too. */
function wireTips(root) {
  const tip = document.createElement('div');
  tip.className = 'viz-tip';
  tip.hidden = true;
  root.appendChild(tip);
  const show = (row, x, y) => {
    tip.textContent = row.dataset.tip;
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    tip.style.left = `${Math.min(x + 14, window.innerWidth - box.width - 8)}px`;
    tip.style.top = `${Math.min(y + 14, window.innerHeight - box.height - 8)}px`;
  };
  root.querySelectorAll('[data-tip]').forEach((row) => {
    row.addEventListener('pointermove', (event) => {
      if (event.target.closest('.more')) { tip.hidden = true; return; }
      show(row, event.clientX, event.clientY);
    });
    row.addEventListener('pointerleave', () => { tip.hidden = true; });
    row.addEventListener('focus', () => {
      if (!row.matches(':focus-visible')) return;
      const box = (row.querySelector('.tag-track') || row).getBoundingClientRect();
      show(row, box.left, box.bottom - 10);
    });
    row.addEventListener('blur', () => { tip.hidden = true; });
  });
}

export async function tagsDefinitionSection(ctx) {
  ctx.setChrome('Tags',
    '<button class="btn primary" id="new-tag">+ New tag</button>',
    infoButton('Coloured labels for anything: agents, flows, runs, chats, projects… Every list can be filtered by them. '
      + 'Deleting a tag only takes the label off.'));
  ctx.view.innerHTML = '<div class="empty">loading…</div>';

  let tags;
  try {
    tags = await loadAllTags();
  } catch (err) {
    if (ctx.stale) return;
    ctx.view.innerHTML = `<div class="notice err">Could not load the tags: ${esc(err.message)}</div>
      <p class="mt-12"><button class="btn" id="retry-tags">Retry</button></p>`;
    ctx.view.querySelector('#retry-tags').onclick = () => tagsDefinitionSection(ctx);
    return;
  }
  if (ctx.stale) return;

  const mode = viewMode('definitions', 'grid');
  wireViewToggle(() => tagsDefinitionSection(ctx));
  const total = tags.reduce((sum, tag) => sum + usageTotal(tag), 0);
  const unused = tags.filter((tag) => !usageTotal(tag));
  if (!ctx.view.classList.contains('selecting')) picked.clear();
  for (const id of [...picked]) if (!tags.some((tag) => tag.id === id)) picked.delete(id);
  const sorted = [...tags].sort((a, b) => (tagSort === 'name' ? 0 : usageTotal(b) - usageTotal(a))
    || a.name.localeCompare(b.name));
  const menu = () => moreMenu([
    { label: 'Edit', attrs: 'data-act="edit"', icon: 'settings' },
    '-',
    { label: 'Delete', attrs: 'data-act="delete"', icon: 'x', danger: true },
  ]);

  ctx.view.innerHTML = tags.length
    ? `<div class="tag-page">
        ${listBar({ key: 'definitions', mode, select: true, movable: false, filters: `<select id="tag-sort" aria-label="Order">
          <option value="use" ${tagSort === 'use' ? 'selected' : ''}>Most used first</option>
          <option value="name" ${tagSort === 'name' ? 'selected' : ''}>By name</option></select>${mode === 'list' ? cleanButton(unused) : ''}` })}
        <div class="tag-cols"><div class="tag-main">${mode === 'list' ? tableHtml(sorted, menu) : gridHtml(sorted, menu)}</div>${summaryHtml(tags)}</div>
        ${total ? '' : `<p class="tiny faint">${countOf(tags.length)}</p>`}
      </div>`
    : emptyState('No tags yet', 'Coloured labels that help you find things in long lists.',
      { label: 'Create a tag', click: '#new-tag' });
  const sortEl = document.getElementById('tag-sort');
  if (sortEl) sortEl.onchange = () => { tagSort = sortEl.value; tagsDefinitionSection(ctx); };
  wireTips(ctx.view);

  document.getElementById('new-tag').onclick = () => openCreateForm(ctx, tags);
  const bulk = wireBulkBar(ctx.view, {
    selected: picked, onDelete: (ids) => deleteTags(ctx, tags.filter((tag) => ids.includes(tag.id))),
  });
  wireFilter(ctx.view, 'definitions', bulk.sync);
  const clean = ctx.view.querySelector('[data-clean-tags]');
  if (clean) clean.onclick = () => deleteTags(ctx, unused, { onlyUnused: true });
  ctx.view.querySelectorAll('[data-tag]').forEach((row) => {
    const tag = tags.find((t) => t.id === row.dataset.tag);
    row.querySelector('[data-act="edit"]').onclick = () => openEditForm(ctx, tag);
    row.querySelector('[data-act="delete"]').onclick = () => deleteTag(ctx, tag);
  });
}
