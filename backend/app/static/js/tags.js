// Shared colored tag picker — the one tag control used by every form
// (agent form, flow editor, plan editor, session/chat headers) and the
// `renderTags` chip helper used by list views. No dependencies beyond the
// app's own api/ui modules; nothing touches the DOM at import time, so the
// module loads standalone (browser or a headless harness).
//
// TagOut: {id, name, color, created_at, updated_at, usage_by_type}.
// The embedded `tags` on entities carry only {id, name, color} — every
// helper here works with either shape.
//
// Usage:
//   const picker = mountTagPicker(container, {
//     initial: entity.tags || [],          // tag objects (or ids)
//     onChange: (ids) => { tagIds = ids; }, // fires on every selection change
//   });
//   ... on save: api.patch(url, { ..., tag_ids: picker.getIds() });
import { api } from './api.js';
import { esc, foldName, icon, openMenu } from './ui.js';

// --------------------------------------------------------------------------- //
//  Cached tag client
// --------------------------------------------------------------------------- //
let cache = null;        // last GET /api/tags result (array of TagOut)
let inflight = null;     // the one pending GET, shared by concurrent callers

/** All tags, sorted by name case-insensitively (the server's order).
 *  Cached for the session; pass {force: true} to refetch. Concurrent
 *  callers share a single in-flight request. */
export function fetchTags({ force = false } = {}) {
  if (cache && !force) return Promise.resolve(cache);
  if (inflight && !force) return inflight;
  inflight = api.get('/api/tags')
    .then((tags) => {
      cache = Array.isArray(tags) ? tags : [];
      return cache;
    })
    .finally(() => { inflight = null; });
  return inflight;
}

/** Drop the cache so the next fetchTags() refetches (e.g. after a delete). */
export function invalidateTagsCache() {
  cache = null;
  inflight = null;
}

/** Case-insensitive exact match by name (trimmed, accent-folded like the
 *  rest of the app's name matching). Returns the tag or null. */
export function findTagByName(name, tags = cache || []) {
  const wanted = foldName(String(name ?? '').trim());
  if (!wanted) return null;
  return tags.find((t) => foldName(t?.name) === wanted) || null;
}

/** The only color shape the API accepts: `#` plus exactly six hex digits. */
export function isValidTagColor(color) {
  return typeof color === 'string' && /^#[0-9a-fA-F]{6}$/.test(color);
}

/** Create a tag via POST /api/tags and keep the cache in step. A 409 means
 *  the name already exists (a race with another picker) — refetch and
 *  return the existing tag instead of surfacing the error.
 *  Accepts either createTag(name, color) or createTag({ name, color });
 *  the object form must be unpacked here, otherwise String({...}) would
 *  post a tag literally named '[object Object]'. */
export async function createTag(nameOrPayload, color) {
  let name = nameOrPayload;
  let explicitColor = color;
  if (nameOrPayload && typeof nameOrPayload === 'object') {
    name = nameOrPayload.name;
    explicitColor = color ?? nameOrPayload.color;
  }
  const trimmed = String(name ?? '').trim();
  if (!trimmed) throw new Error('Tag name is required');
  const body = { name: trimmed };
  if (explicitColor) body.color = explicitColor;
  try {
    const tag = await api.post('/api/tags', body);
    if (cache) {
      cache = [...cache.filter((t) => t.id !== tag.id), tag]
        .sort((a, b) => foldName(a.name).localeCompare(foldName(b.name)));
    }
    return tag;
  } catch (err) {
    if (err && err.status === 409) {
      const tags = await fetchTags({ force: true });
      const existing = findTagByName(trimmed, tags);
      if (existing) return existing;
    }
    throw err;
  }
}

// --------------------------------------------------------------------------- //
//  Chip rendering
// --------------------------------------------------------------------------- //
/** The colored dot every tag wears. The color only reaches a style
 *  attribute when it is a validated `#RRGGBB` — anything else falls back
 *  to a neutral dot, so a malformed color can never inject CSS. */
export function tagDotHtml(tag) {
  const style = isValidTagColor(tag?.color)
    ? ` style="background:${esc(tag.color)}"` : '';
  return `<span class="tag-dot" aria-hidden="true"${style}></span>`;
}

/** One colored chip (spec §10): the tag's `color` as the chip background
 *  with white bold text — not merely a colored dot. A malformed color
 *  falls back to the neutral chip styling, so it can never inject CSS.
 *  With `removable`, an × button carrying `data-tag-remove="<id>"`
 *  (the picker wires it; other callers can delegate on the same
 *  attribute). */
export function tagChipHtml(tag, { removable = false } = {}) {
  const name = esc(tag?.name ?? '');
  const valid = isValidTagColor(tag?.color);
  const style = valid
    ? ` style="background:${esc(tag.color)};color:#fff;font-weight:700;border-color:transparent"`
    : '';
  const x = removable
    ? `<button type="button" class="tag-chip-x${valid ? ' text-white' : ''}" data-tag-remove="${esc(tag?.id ?? '')}" `
      + `aria-label="Remove tag ${name}" title="Remove">${icon('x', 11)}</button>`
    : '';
  return `<span class="chip tag-chip"${style}><span class="chip-lbl">${name}</span>${x}</span>`;
}

/** Colored chips for a list of tags (the embedded `tags` on an entity, or
 *  any TagOut list). Names are escaped; empty/missing input renders as ''.
 *  Input order is preserved — callers that need sorting sort first. */
export function renderTags(tags, options = {}) {
  if (!Array.isArray(tags) || !tags.length) return '';
  return `<span class="tag-list">${tags.map((t) => tagChipHtml(t, options)).join('')}</span>`;
}

// --------------------------------------------------------------------------- //
//  The picker
// --------------------------------------------------------------------------- //
/**
 * Mount a searchable multi-select tag picker into `container` (an element
 * or a CSS selector). Typing filters the existing tags by name; Enter, a
 * comma, or losing focus (blur) — or clicking a row — selects a match,
 * case-insensitively, so an existing tag is never duplicated; a name with
 * no match is created on the fly via POST /api/tags and selected
 * immediately. Selected tags show as chips with an × to remove them.
 * `onChange(ids)` fires on every change.
 *
 * Returns a handle: { getSelected(), getIds(), setSelected(tags), refresh(), destroy() }.
 */
export function mountTagPicker(container, options = {}) {
  const root = typeof container === 'string'
    ? document.querySelector(container) : container;
  if (!root) throw new Error('mountTagPicker: container not found');
  const {
    initial = [],
    onChange = null,
    placeholder = 'Search or create a tag…',
  } = options;

  let allTags = [];                       // last known tag list
  let selected = [];                      // selected tag objects, selection order
  let open = false;                       // dropdown visible
  let activeIndex = -1;                   // keyboard-highlighted row
  let loadError = false;
  let createError = null;                 // last create-on-the-fly failure
  let destroyed = false;

  root.classList.add('tag-picker');
  root.innerHTML = `
    <div class="tag-picker-chips" data-picker-chips></div>
    <div class="tag-picker-box">
      <input type="text" class="tag-picker-input" placeholder="${esc(placeholder)}"
             autocomplete="off" autocapitalize="off" spellcheck="false"
             aria-label="Search or create a tag" role="combobox" aria-expanded="false">
      <div class="tag-picker-list" hidden></div>
    </div>`;

  const chipsEl = root.querySelector('[data-picker-chips]');
  const input = root.querySelector('.tag-picker-input');
  const listEl = root.querySelector('.tag-picker-list');

  const emit = () => { if (onChange) onChange(getIds()); };
  const isSelected = (tag) => selected.some((t) => t.id === tag.id);

  function getSelected() { return [...selected]; }
  function getIds() { return selected.map((t) => t.id); }

  function renderChips() {
    chipsEl.innerHTML = selected.map((t) => tagChipHtml(t, { removable: true })).join('');
    chipsEl.hidden = !selected.length;
  }

  function matches(query) {
    const wanted = foldName(query.trim());
    const pool = allTags.filter((t) => !isSelected(t));
    if (!wanted) return pool;
    return pool.filter((t) => foldName(t.name).includes(wanted));
  }

  function renderList() {
    const query = input.value;
    const rows = matches(query);
    const exact = findTagByName(query, allTags);
    const canCreate = Boolean(query.trim()) && !exact;
    let html = '';
    if (createError) {
      html = `<div class="tag-picker-empty err">${esc(createError)}</div>`;
    } else if (loadError && !allTags.length) {
      html = '<div class="tag-picker-empty">Could not load tags — Enter still creates one.</div>';
    } else if (!rows.length && !canCreate) {
      html = exact
        ? '<div class="tag-picker-empty">Already selected.</div>'
        : '<div class="tag-picker-empty">No tags yet — type a name and press Enter.</div>';
    } else {
      html = rows.map((t, i) =>
        `<button type="button" class="tag-picker-opt${i === activeIndex ? ' active' : ''}" `
        + `data-tag-pick="${esc(t.id)}" role="option" aria-selected="${i === activeIndex}">`
        + `${tagDotHtml(t)}<span class="chip-lbl">${esc(t.name)}</span></button>`).join('')
        + (canCreate
          ? `<button type="button" class="tag-picker-create${activeIndex === rows.length ? ' active' : ''}" `
            + `data-tag-create role="option">${icon('check', 11)} Create “${esc(query.trim())}”</button>`
          : '');
    }
    listEl.innerHTML = html;
    listEl.hidden = !open;
    if (open) place();
    input.setAttribute('aria-expanded', String(open));
  }

  /**
   * The list is `position: fixed`, so a scrolling window or a panel never cuts it. It goes
   * under the field, or above when there is more room there. Something with a filter or a
   * transform around it (the backdrop of a window) shifts what "fixed" is measured from —
   * hence the second step, which corrects by where the list really landed.
   */
  function place() {
    const box = input.getBoundingClientRect();
    const below = window.innerHeight - box.bottom - 12;
    const above = box.top - 12;
    const up = below < 180 && above > below;
    listEl.style.width = `${box.width}px`;
    listEl.style.maxHeight = `${Math.max(96, Math.min(260, up ? above : below))}px`;
    listEl.style.left = '0px';
    listEl.style.top = '0px';
    const at = listEl.getBoundingClientRect();
    listEl.style.left = `${box.left - at.left}px`;
    listEl.style.top = `${(up ? box.top - 4 - at.height : box.bottom + 4) - at.top}px`;
  }
  // (the target of a resize is the window, which no element "contains")
  const onMove = (event) => {
    if (open && !(event.target instanceof Node && listEl.contains(event.target))) place();
  };
  document.addEventListener('scroll', onMove, true);
  window.addEventListener('resize', onMove);

  function show() { open = true; activeIndex = -1; renderList(); }
  function hide() { open = false; activeIndex = -1; renderList(); }

  function select(tag) {
    if (!tag || isSelected(tag)) return;
    selected.push(tag);
    renderChips();
    input.value = '';
    show();
    emit();
  }

  function removeById(id) {
    const before = selected.length;
    selected = selected.filter((t) => t.id !== id);
    if (selected.length !== before) {
      renderChips();
      renderList();
      emit();
    }
  }

  async function commit() {
    const query = input.value.trim().replace(/,+$/, '').trim();
    if (!query) { hide(); return; }
    const rows = matches(query);
    if (activeIndex >= 0 && activeIndex < rows.length) {
      select(rows[activeIndex]);
      return;
    }
    const existing = findTagByName(query, allTags);
    if (existing) { select(existing); return; }
    // No exact match: confirming creates the tag on the fly (even when
    // substring matches are listed above the Create row).
    try {
      const tag = await createTag(query);
      allTags = await fetchTags();             // cache already updated; stay in step
      if (!destroyed) { createError = null; select(tag); }
    } catch (err) {
      if (!destroyed) { createError = err?.message || 'Could not create the tag'; renderList(); }
    }
  }

  // --- events ---------------------------------------------------------------
  input.addEventListener('focus', show);
  input.addEventListener('input', () => { createError = null; show(); });
  input.addEventListener('keydown', (event) => {
    const rows = matches(input.value);
    const last = rows.length + (input.value.trim() && !findTagByName(input.value, allTags) ? 1 : 0) - 1;
    if (event.key === 'Enter') {
      event.preventDefault();
      commit();
    } else if (event.key === ',') {
      event.preventDefault();
      input.value = input.value.replace(/,+$/, '');
      commit();
    } else if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (!open) show();
      else { activeIndex = activeIndex >= last ? 0 : activeIndex + 1; renderList(); }
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (open) { activeIndex = activeIndex <= 0 ? last : activeIndex - 1; renderList(); }
    } else if (event.key === 'Escape') {
      hide();
    }
  });
  input.addEventListener('blur', () => {
    // Let a click on a row land first; the pointerdown handler hides after.
    // Losing focus with text typed commits it, like Enter/comma — the
    // picker must not silently drop a name the user already entered.
    setTimeout(async () => {
      if (destroyed || root.contains(document.activeElement)) return;
      if (input.value.trim()) {
        await commit();
        if (!destroyed && !root.contains(document.activeElement)) hide();
      } else {
        hide();
      }
    }, 0);
  });

  listEl.addEventListener('mousedown', (event) => {
    const pick = event.target.closest('[data-tag-pick]');
    if (pick) {
      event.preventDefault();
      const tag = allTags.find((t) => t.id === pick.dataset.tagPick);
      if (tag) select(tag);
      input.focus();
      return;
    }
    if (event.target.closest('[data-tag-create]')) {
      event.preventDefault();
      commit();
      input.focus();
    }
  });

  chipsEl.addEventListener('click', (event) => {
    const x = event.target.closest('[data-tag-remove]');
    if (x) removeById(x.dataset.tagRemove);
  });

  const onDocPointerDown = (event) => {
    if (open && !root.contains(event.target)) hide();
  };
  document.addEventListener('pointerdown', onDocPointerDown);

  // --- initial selection ------------------------------------------------------
  // Objects are taken as-is; bare ids resolve once the tag list arrives.
  const pendingIds = [];
  for (const item of initial || []) {
    if (item && typeof item === 'object' && item.id) {
      if (!selected.some((t) => t.id === item.id)) selected.push(item);
    } else if (typeof item === 'string' && item) pendingIds.push(item);
  }
  renderChips();

  async function refresh() {
    try {
      allTags = await fetchTags();
      loadError = false;
      if (pendingIds.length) {
        for (const id of pendingIds) {
          const tag = allTags.find((t) => t.id === id);
          if (tag && !selected.some((t) => t.id === id)) selected.push(tag);
        }
        pendingIds.length = 0;
        renderChips();
      }
      // A selected object that predates the cache (e.g. from an embedded
      // `tags`) gains its canonical color/name from the fresh list.
      for (const tag of selected) {
        const fresh = allTags.find((t) => t.id === tag.id);
        if (fresh) Object.assign(tag, fresh);
      }
      renderChips();
      if (open) renderList();
    } catch {
      loadError = true;
      if (open) renderList();
    }
    return allTags;
  }

  function setSelected(tags) {
    selected = [];
    for (const item of tags || []) {
      if (item && typeof item === 'object' && item.id) {
        if (!selected.some((t) => t.id === item.id)) selected.push(item);
      }
    }
    renderChips();
    if (open) renderList();
    emit();
  }

  function destroy() {
    destroyed = true;
    document.removeEventListener('pointerdown', onDocPointerDown);
    document.removeEventListener('scroll', onMove, true);
    window.removeEventListener('resize', onMove);
    root.innerHTML = '';
    root.classList.remove('tag-picker');
  }

  refresh();
  return { getSelected, getIds, setSelected, refresh, destroy };
}

// --------------------------------------------------------------------------- //
//  List tag-filter bar helpers (shared by list views)
// --------------------------------------------------------------------------- //
/** Build repeatable `&tag_ids=...` query string (empty when none selected). */
export function tagFilterQuery(ids = []) {
  return ids.map((id) => `&tag_ids=${encodeURIComponent(id)}`).join('');
}

/** Order-independent equality check for two arrays of tag ids. */
export function sameIdSet(a = [], b = []) {
  return a.length === b.length && a.every((id) => b.includes(id));
}

/** Fill a `.tag-filter-bar` placeholder: a "Tags" menu and a chip per tag in use.
 *  A failed or empty tag load leaves the bar hidden and the list untouched. */
export async function wireTagFilterBar(bar, { selected = [], onChange } = {}) {
  let tags = [];
  try { tags = await fetchTags(); } catch { return; }
  if (!bar?.isConnected || !Array.isArray(tags) || !tags.length) {
    if (bar) bar.hidden = true;
    return;
  }
  bar.hidden = false;
  const chosen = tags.filter((t) => selected.includes(t.id));
  bar.innerHTML = `<button type="button" class="btn small ghost" data-tag-filter-open aria-haspopup="menu">${
    icon('tag', 13)} Tags</button>`
    + chosen.map((t) => `<button type="button" class="chip tag-filter-chip on" data-tag-filter-id="${esc(t.id)}" `
      + `aria-pressed="true" title="Stop filtering by this tag">${tagDotHtml(t)}<span class="chip-lbl">${esc(t.name)}</span>${icon('x', 11)}</button>`).join('')
    + (chosen.length > 1 ? `<button type="button" class="btn small ghost" data-tag-filter-clear>Clear</button>` : '');
  const toggle = (id) => onChange?.(selected.includes(id)
    ? selected.filter((x) => x !== id) : [...selected, id]);
  bar.querySelector('[data-tag-filter-open]').onclick = (event) => {
    const box = event.currentTarget.getBoundingClientRect();
    openMenu(box.left, box.bottom + 4, tags.map((t) => ({
      label: t.name, icon: tagDotHtml(t), hint: selected.includes(t.id) ? '✓' : '', onClick: () => toggle(t.id),
    })));
  };
  bar.querySelectorAll('[data-tag-filter-id]').forEach((btn) => {
    btn.onclick = () => toggle(btn.dataset.tagFilterId);
  });
  const clear = bar.querySelector('[data-tag-filter-clear]');
  if (clear) clear.onclick = () => onChange?.([]);
}

// --------------------------------------------------------------------------- //
//  Spec §10 export names (aliases over the implementations above)
// --------------------------------------------------------------------------- //
/** GET /api/tags, cached. `force` refetches. */
export function loadTags(force = false) {
  return fetchTags({ force });
}

/** HTML string for one colored chip. */
export function tagChip(tag) {
  return tagChipHtml(tag);
}

/** Spec-named picker: `{ getSelectedIds(), setSelected(ids), destroy() }`.
 *  `setSelected` accepts tag ids (resolved via the cached list) or tag
 *  objects; the underlying picker also exposes getIds()/getSelected(). */
export function createTagPicker(root, { initial = [], onChange } = {}) {
  const picker = mountTagPicker(root, { initial, onChange });
  return {
    ...picker,
    getSelectedIds() { return picker.getIds(); },
    async setSelected(ids) {
      if (Array.isArray(ids) && ids.every((id) => typeof id === 'string')) {
        const tags = await loadTags();
        picker.setSelected(ids.map((id) => tags.find((t) => t.id === id)).filter(Boolean));
      } else {
        picker.setSelected(ids);
      }
    },
  };
}
