import { api } from '../api.js';
import { currentProjectId, getProjects, listQuery, scopeChip } from '../context.js';
import { MARK_GROUPS, markButton, markGroupOf, markHref, openMarked, smallPin } from '../marks.js';
import {
  card, emptyState, esc, fmtTime, icon, infoButton, listBar, statusBadge, viewMode, wireFilter, wireViewToggle,
} from '../ui.js';

// Two pages over one list: everything pinned (Home → Pinned) and everything archived
// (Home → Archive), grouped by kind, as a list or as tiles. They own nothing — a row leads to the thing itself.

function rowHtml(row, which, projects, mode) {
  const href = markHref(row);
  const title = esc(row.title || '—');
  const open = href
    ? `<a href="${esc(href)}" data-open-mark>${title}</a>`
    // Without a page of its own a thing opens in its list — which an archived one has left.
    : which === 'pinned' ? `<button type="button" data-open-mark="${esc(row.id)}">${title}</button>` : title;
  const message = ['turn', 'message'].includes(row.entity_type);
  const sub = [row.sub && (message ? `in “${row.sub}”` : row.sub), row.started_at && `started ${fmtTime(row.started_at)}`,
    `${which === 'pinned' ? 'pinned' : 'archived'} ${fmtTime(row.at)}`].filter(Boolean).map(esc).join(' · ');
  const attrs = `data-filter-name="${esc(`${row.title} ${row.sub || ''} ${row.note || ''}`)}"${
    href || which === 'pinned' ? ' data-card="[data-open-mark]"' : ''}`;
  const ico = `<span class="line-ico">${row.emoji ? esc(row.emoji) : icon(markGroupOf(row.entity_type).icon, 14)}</span>`;
  const state = `${row.status ? statusBadge(row.status) : ''}
    ${!currentProjectId() && row.project_id && row.entity_type !== 'project' ? scopeChip(row.project_id, { projects }) : ''}`;
  if (mode === 'grid') {
    return `<div class="card mark-row" ${attrs}>
      <div class="card-top">${ico}<div class="flex1"><b>${open}</b><div class="card-meta truncate" title="${sub}">${sub}</div></div>
        ${which === 'pinned' ? smallPin(row.entity_type, { ...row, pinned: true }) : ''}</div>
      ${row.note ? `<p class="card-desc">${esc(row.note)}</p>` : ''}
      ${state.trim() || which !== 'pinned' ? `<div class="row wrap card-foot card-tags">${state}
        ${which === 'pinned' ? '' : `<span class="right">${markButton(which, row.entity_type, { ...row, [which]: true }, { cls: 'small' })}</span>`}</div>` : ''}</div>`;
  }
  return `<div class="line-row mark-row" ${attrs}>
    ${ico}
    <span class="line-main"><b>${open}</b>${row.note ? `<span class="tiny muted">${esc(row.note)}</span>` : ''}
      <span class="faint tiny">${sub}</span></span>
    ${state}
    ${markButton(which, row.entity_type, { ...row, [which]: true })}</div>`;
}

async function marksView(which, picked, ctx) {
  const query = listQuery();
  const mode = viewMode(which, 'list');
  wireViewToggle(() => marksView(which, picked, ctx));
  // Opened straight from its address the page can be faster than the project switch, whose
  // list the chips would otherwise read their names from.
  const [rows, projects] = await Promise.all([
    api.get(`/api/${which === 'pinned' ? 'pins' : 'archive'}${query ? `?${query}` : ''}`),
    api.get('/api/projects').catch(() => getProjects()),
  ]);
  if (ctx.stale) return;
  const groups = MARK_GROUPS.map((group) => ({ ...group, rows: rows.filter((row) => group.types.includes(row.entity_type)) }))
    .filter((group) => group.rows.length || group.key === picked);
  const shown = picked ? groups.filter((group) => group.key === picked) : groups;
  const filter = groups.length > 1 || picked ? `<select data-mark-kind aria-label="Kind">
      <option value="">Everything (${rows.length})</option>
      ${groups.map((group) => `<option value="${group.key}" ${group.key === picked ? 'selected' : ''}>${group.label} (${group.rows.length})</option>`).join('')}
    </select>` : '';
  const empty = which === 'pinned'
    ? emptyState('Nothing pinned yet', 'Click the pin of a chat, flow, run or anything else. Messages have it too.')
    : emptyState('The archive is empty', 'Open the ⋯ menu of anything you no longer need in sight and choose Archive. It waits here, whole.');
  ctx.view.innerHTML = `${listBar({ key: which, mode, placeholder: 'Search…', filters: filter })}
    ${shown.some((group) => group.rows.length) ? shown.map((group) => {
    const body = group.rows.map((row) => rowHtml(row, which, projects, mode)).join('');
    const count = `<span class="badge right">${group.rows.length}</span>`;
    return mode === 'grid'
      ? `<section class="mb-16 mark-group"><div class="row mb-8"><b>${icon(group.icon, 14)}&nbsp;${esc(group.label)}</b>${count}</div>
        <div class="grid">${body}</div></section>`
      : card({ cls: 'mb-16 mark-group', title: group.label, icon: group.icon, actions: count, body });
  }).join('') : empty}`;
  wireFilter(ctx.view, which, () => ctx.view.querySelectorAll('.mark-group').forEach((group) => {
    group.hidden = [...group.querySelectorAll('.mark-row')].every((row) => row.hidden);
  }));
  const kind = ctx.view.querySelector('[data-mark-kind]');
  if (kind) kind.onchange = () => ctx.navigate(`#/${which === 'pinned' ? 'pinned' : 'archive'}${kind.value ? `/${kind.value}` : ''}`);
  ctx.view.querySelectorAll('button[data-open-mark]').forEach((btn) => {
    btn.onclick = () => openMarked(rows.find((row) => row.id === btn.dataset.openMark));
  });
}

export async function pinnedView(args, ctx) {
  ctx.setChrome('Pinned', '', infoButton(`What you want at hand: chats, single messages, flows, runs, agents… Pin a thing with the
    pin next to it; pinned things also come first in their own lists.`));
  await marksView('pinned', args[0] || '', ctx);
}

export async function archiveView(args, ctx) {
  ctx.setChrome('Archive', '', infoButton(`Archived things leave the lists and the pickers but nothing is lost: what already uses them keeps
    working, and <b>Unarchive</b> brings them back as they were.`));
  await marksView('archived', args[0] || '', ctx);
}
