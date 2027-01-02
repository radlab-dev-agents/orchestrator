import { api } from '../api.js';
import { currentProjectId } from '../context.js';
import {
  addable, addTile, changeTile, cleanTiles, COLUMNS, defaultTiles, moveTile, nudgeTile, removeTile, SIZES, TILES,
} from '../dashboard-model.js';
import { openTileOptions, showBody, tileBody, tileEnv, tileTitle } from '../dashboard-tiles.js';
import { confirmAction, emptyState, esc, icon, infoButton, openMenu, toast } from '../ui.js';

// The Dashboard: tiles somebody arranged for themselves. What a tile shows comes from
// `dashboard-tiles.js`, what arranging means from `dashboard-model.js`; here they are drawn,
// dragged and kept fresh. Every change is saved at once, "Done" only puts the tools away.

const EVERY = 8000;
let timer = null;

export async function dashboardView(_args, ctx) {
  clearTimeout(timer);
  const projectId = currentProjectId();
  const saved = await api.get('/api/dashboard');
  if (ctx.stale) return;
  let tiles = cleanTiles(saved.tiles);
  let startPage = saved.start_page;
  let editing = false;
  let dragged = null;               // {id} of a tile on the board or {type} of a new one
  let round = 0;

  ctx.view.innerHTML = '<div class="page page-wide"><div id="dash-bar"></div><div class="dash"><div class="dash-grid" id="dash-grid"></div><aside id="dash-more" hidden></aside></div></div>';
  const bar = ctx.view.querySelector('#dash-bar');
  const grid = ctx.view.querySelector('#dash-grid');
  const palette = ctx.view.querySelector('#dash-more');
  const tileEl = (id) => grid.querySelector(`[data-tile="${CSS.escape(id)}"]`);

  // --- saving: one request at a time, always with the newest state ---
  let saving = false;
  let unsaved = {};
  async function save(values) {
    Object.assign(unsaved, values);
    if (saving) return;
    saving = true;
    while (Object.keys(unsaved).length) {
      const body = unsaved;
      unsaved = {};
      try {
        await api.patch('/api/dashboard', body);
      } catch (err) { toast(err.message || 'Could not save the dashboard', 'err'); }
    }
    saving = false;
  }
  const change = (next) => {
    if (next === tiles) return;
    tiles = next;
    draw();
    save({ tiles });
  };

  // --- drawing ---
  function shell(tile) {
    const kind = TILES[tile.type];
    return `<section class="card dash-tile span-${tile.size}" data-tile="${esc(tile.id)}" aria-label="${esc(tileTitle(tile, kind))}">
      <header class="row mb-8">
        ${editing ? `<button type="button" class="dash-grip" draggable="true" data-grip title="Drag to move, or use the arrow keys" aria-label="Move ${esc(kind.label)}">⠿</button>` : ''}
        <b class="truncate">${tile.type === 'needs' ? `${icon('approval', 14)}&nbsp;` : ''}${esc(tileTitle(tile, kind))}</b>
        ${editing ? `<span class="right row gap-4">
          <button type="button" class="btn tiny ghost" data-size title="Width">${SIZES[tile.size][0]} ${icon('chevronDown', 10)}</button>
          ${kind.set ? `<button type="button" class="btn tiny ghost ico-only" data-options title="Options" aria-label="Options">${icon('settings', 12)}</button>` : ''}
          <button type="button" class="btn tiny ghost ico-only" data-remove title="Remove" aria-label="Remove ${esc(kind.label)}">${icon('x', 12)}</button></span>` : ''}
      </header><div class="dash-body"><span class="tiny faint">loading…</span></div>
      ${editing ? '<span class="dash-corner" data-corner title="Pull to change the width"></span>' : ''}</section>`;
  }

  function draw() {
    grid.classList.toggle('editing', editing);
    // Bodies already drawn are kept: moving a tile must not make the board blink.
    const old = new Map([...grid.querySelectorAll('[data-tile]')].map((el) => [el.dataset.tile, el.querySelector('.dash-body')]));
    grid.innerHTML = tiles.map(shell).join('') || emptyState('An empty dashboard', editing ? 'Add a tile from the list.' : 'Press Edit and add what you want to see.');
    for (const tile of tiles) {
      const body = old.get(tile.id);
      if (body) tileEl(tile.id).querySelector('.dash-body').replaceWith(body);
    }
    chrome();
    if (editing) wireTools();
    fill();
  }

  function chrome() {
    ctx.setChrome('Dashboard', editing ? '' : `<button type="button" class="btn" id="dash-edit">${icon('grid', 13)} Edit</button>`,
      infoButton('Your own page: press <b>Edit</b> to add, move, resize and remove tiles. It is the same in every browser, and shows the project picked at the top of the sidebar.'));
    const edit = document.getElementById('dash-edit');
    if (edit) edit.onclick = () => { editing = true; draw(); };
    bar.innerHTML = !editing ? '' : `<div class="dash-bar"><b>Editing the dashboard</b>
      <span class="tiny muted">Drag a tile by ⠿, pull its corner to resize. Changes are saved at once.</span>
      <label class="row gap-6 tiny right"><input type="checkbox" class="w-auto" id="dash-start"${startPage ? ' checked' : ''}> Open the app here</label>
      <button type="button" class="btn small" id="dash-reset">Back to default</button>
      <button type="button" class="btn small primary" id="dash-done">Done</button></div>`;
    palette.hidden = !editing;
    palette.innerHTML = !editing ? '' : `<div class="card"><b>Add a tile</b><div class="tiny muted mb-8">Drag it onto the board or click</div>
      ${addable(tiles).map((type) => `<button type="button" class="dash-add" draggable="true" data-add="${type}">${icon(TILES[type].icon, 15)}
        <span class="line-main"><b>${esc(TILES[type].label)}</b><span class="tiny faint">${esc(TILES[type].hint)}</span></span></button>`).join('')}</div>`;
  }

  async function fill() {
    const mine = ++round;
    clearTimeout(timer);
    const env = tileEnv(projectId);
    await Promise.all(tiles.map(async (tile) => {
      const body = tileEl(tile.id)?.querySelector('.dash-body');
      if (!body) return;
      let content;
      try {
        content = await tileBody(tile, { ...env, width: body.clientWidth });
      } catch (err) {
        if (body.drawnHtml) return;                     // offline for a moment: keep what is shown
        content = `<div class="tiny muted">Could not load: ${esc(err.message || 'no answer')}</div>`;
      }
      if (ctx.stale || mine !== round || !body.isConnected) return;
      showBody(body, content, { ctx, env, refresh: fill });
      tileEl(tile.id).classList.toggle('attention', tile.type === 'needs' && Boolean(body.querySelector('[data-decide]')));
      body.querySelectorAll('[data-tile-options]').forEach((btn) => { btn.onclick = () => options(tile); });
    }));
    if (!ctx.stale && mine === round) timer = setTimeout(tick, EVERY);
  }
  function tick() {
    if (ctx.stale) return;
    const busy = document.hidden || editing || grid.querySelector(':focus-visible') || document.querySelector('#modal-root .overlay');
    if (busy) timer = setTimeout(tick, EVERY);
    else fill();
  }

  // --- arranging ---
  const options = (tile) => openTileOptions(tile, TILES[tile.type], projectId, (values) => {
    const body = tileEl(tile.id)?.querySelector('.dash-body');
    if (body) body.drawnHtml = null;
    change(changeTile(tiles, tile.id, { options: values }));
  });
  const add = (type, before = null) => {
    const next = addTile(tiles, type, before);
    const fresh = next.find((t) => !tiles.includes(t));
    change(next);
    if (!fresh) return;
    tileEl(fresh.id)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    if (type === 'note' || type === 'flow') options(fresh);        // empty without a choice
  };

  function wireTools() {
    document.getElementById('dash-done').onclick = () => { editing = false; draw(); };
    document.getElementById('dash-start').onchange = (event) => {
      startPage = event.target.checked;
      save({ start_page: startPage });
    };
    document.getElementById('dash-reset').onclick = async () => {
      if (!await confirmAction('Go back to the default tiles? Your arrangement and notes are lost.', 'Back to default')) return;
      tiles = defaultTiles();
      grid.innerHTML = '';
      draw();
      save({ tiles: null });
    };
    palette.querySelectorAll('[data-add]').forEach((btn) => {
      btn.onclick = () => add(btn.dataset.add);
      btn.ondragstart = (event) => beginDrag(event, { type: btn.dataset.add }, TILES[btn.dataset.add].size);
      btn.ondragend = endDrag;
    });
    grid.querySelectorAll('[data-tile]').forEach((el) => {
      const { tile: id } = el.dataset;
      const tile = tiles.find((t) => t.id === id);
      const grip = el.querySelector('[data-grip]');
      grip.ondragstart = (event) => { beginDrag(event, { id }, tile.size); event.dataTransfer.setDragImage(el, 20, 20); setTimeout(() => el.classList.add('dragged')); };
      grip.ondragend = endDrag;
      grip.onkeydown = (event) => {
        const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[event.key];
        if (!step) return;
        event.preventDefault();
        change(nudgeTile(tiles, id, step));
        tileEl(id).querySelector('[data-grip]').focus();
      };
      el.querySelector('[data-size]').onclick = (event) => {
        const box = event.currentTarget.getBoundingClientRect();
        openMenu(box.left, box.bottom + 4, Object.entries(SIZES).map(([size, label]) => ({
          label, hint: Number(size) === tile.size ? '✓' : '', onClick: () => change(changeTile(tiles, id, { size })),
        })));
      };
      const set = el.querySelector('[data-options]');
      if (set) set.onclick = () => options(tile);
      el.querySelector('[data-remove]').onclick = async () => {
        if (tile.type === 'note' && tile.options.text && !await confirmAction('Remove this note? Its text is lost.', 'Remove')) return;
        change(removeTile(tiles, id));
      };
      wireCorner(el, tile);
    });
  }

  /** Pull the corner: the width snaps to whole columns. */
  function wireCorner(el, tile) {
    const corner = el.querySelector('[data-corner]');
    corner.onpointerdown = (event) => {
      event.preventDefault();
      corner.setPointerCapture(event.pointerId);
      const column = grid.clientWidth / COLUMNS;
      const left = el.getBoundingClientRect().left;
      let size = tile.size;
      corner.onpointermove = (move) => {
        size = Math.min(COLUMNS, Math.max(1, Math.round((move.clientX - left) / column)));
        el.classList.remove('span-1', 'span-2', 'span-3');
        el.classList.add(`span-${size}`);
      };
      const end = () => {
        corner.onpointermove = corner.onpointerup = corner.onpointercancel = null;
        if (size !== tile.size) change(changeTile(tiles, tile.id, { size }));
      };
      corner.onpointerup = end;
      corner.onpointercancel = end;
    };
  }

  // A dashed place shows where the tile will land; it is the truth when it is dropped.
  const place = document.createElement('div');
  function beginDrag(event, what, size) {
    dragged = what;
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', what.id || what.type);
    place.className = `dash-place span-${size}`;
    place.textContent = 'Drop here';
  }
  function endDrag() {
    dragged = null;
    place.remove();
    grid.querySelector('.dragged')?.classList.remove('dragged');
  }
  grid.ondragover = (event) => {
    if (!dragged) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    const over = event.target.closest?.('[data-tile]');
    if (!over) { if (!place.isConnected) grid.append(place); return; }
    const box = over.getBoundingClientRect();
    const after = event.clientX > box.left + box.width / 2;
    const before = after ? over.nextElementSibling : over;
    const there = before ? before === place || before.previousElementSibling === place : grid.lastElementChild === place;
    if (!there) grid.insertBefore(place, before);
  };
  grid.ondrop = (event) => {
    if (!dragged) return;
    event.preventDefault();
    let next = place.isConnected ? place.nextElementSibling : null;
    while (next && next.dataset.tile === dragged.id) next = next.nextElementSibling;
    const before = next?.dataset.tile || null;
    const what = dragged;
    endDrag();
    if (what.type) add(what.type, before);
    else change(moveTile(tiles, what.id, before));
  };

  ctx.onRefresh = () => fill();
  draw();
}
