// The landing page is a run: a signal follows the wire from step to step as you scroll, the
// gate holds it until you decide, and the last step hands you the receipt.
const $ = (selector, from = document) => from.querySelector(selector);
const $$ = (selector, from = document) => [...from.querySelectorAll(selector)];
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
const store = {
  get(key) { try { return sessionStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { sessionStorage.setItem(key, value); } catch { /* lasts for this page */ } },
};
const clamp = (n, low = 0, high = 1) => Math.min(high, Math.max(low, n));
const mix = (a, b, t) => a + (b - a) * t;
const ease = (t) => (t < .5 ? 4 * t ** 3 : 1 - (-2 * t + 2) ** 3 / 2);
const root = document.documentElement;
const main = $('#main');
const clock = (time) => new Date(time).toLocaleTimeString(root.lang, { hour: '2-digit', minute: '2-digit', second: '2-digit' });

const ICONS = {
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  agent: '<rect x="5" y="7" width="14" height="11" rx="3"/><path d="M12 7V3M9.5 15h5M9.5 11.5v.01M14.5 11.5v.01"/>',
  approval: '<path d="M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6z"/><path d="M9 12l2 2 4-4"/>',
  script: '<path d="M4 17l6-6-6-6M12 19h8"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  fork: '<path d="M4 12h5M9 12c4 0 4-6 8-6h3M9 12c4 0 4 6 8 6h3"/>',
  repeat: '<path d="M4 11V9a3 3 0 0 1 3-3h12M16 3l3 3-3 3M20 13v2a3 3 0 0 1-3 3H5M8 21l-3-3 3-3"/>',
  flow: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M7 9h4v6h6"/>',
  server: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5v.01M7 16.5v.01"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>',
  check: '<path d="M4 12.5l5 5L20 6.5"/>',
};
$$('[data-ico]').forEach((el) => {
  el.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[el.dataset.ico]}</svg>`;
});

let started = Number(store.get('syq_start')) || Date.now();
store.set('syq_start', started);
let approvedAt = Number(store.get('syq_ok')) || 0;
let rejected = false;
let way = store.get('syq_way') || '';     // the road picked at the fork: all, short or not yet
const gate = $('#approval');
const choice = $('#choice');
const rest = $('#rest');
const steps = $$('.step, .finish');

// --- the squares of the logo, and the steps they become ---------------------
const stage = $('#stage');
const tiles = $$('.tile', stage);
const wires = $$('.stage-wires path', stage);
const hero = $('.hero');
const pin = $('.hero-pin');
const pointer = { x: -999, y: -999, px: 0, py: 0 };
let born = calm ? 1 : 0;                  // 0 = one square, 1 = the whole logo

function heroProgress() {
  if (calm) return 1;
  const way = hero.offsetHeight - pin.offsetHeight;
  return way > 0 ? clamp((scrollY - way * .06) / (way * .88)) : clamp(scrollY / (innerHeight * .3));   // too low a screen to pin
}

function drawStage() {
  const size = stage.clientWidth;
  const high = stage.clientHeight || size;
  const t = ease(heroProgress());
  const start = ease(born);
  const square = Math.min(size, high) * .3;
  const gap = Math.min(size, high) * .2;
  const cardW = Math.min(size * .46, 210);
  const cardH = Math.max(54, Math.min(high * .2, 88));
  const spots = [[0, 0], [1, 0], [0, 1], [1, 1]].map(([col, row]) => {
    const logoX = size / 2 + (col ? gap / 2 : -gap / 2 - square);
    const logoY = high / 2 + (row ? gap / 2 : -gap / 2 - square);
    const cardX = col ? size - cardW : 0;
    const cardY = high * (row ? .7 : .3) - cardH / 2;
    return {
      x: mix(mix((size - square) / 2, logoX, start), cardX, t), y: mix(mix((high - square) / 2, logoY, start), cardY, t),
      w: mix(square, cardW, t), h: mix(square, cardH, t),
    };
  });
  tiles.forEach((tile, i) => {
    const { x, y, w, h } = spots[i];
    // The logo leans a little towards the pointer; the drawn flow stands still.
    const lean = (1 - t) * (i === 1 ? 26 : 13);
    tile.style.cssText = `width:${w}px;height:${h}px;transform:translate(${x + pointer.px * lean}px,${y + pointer.py * lean}px);`
      + `--fill:${1 - clamp(t * 1.6)};--words:${clamp(t * 2.6 - 1.6)}`;
  });
  const [plan, approval, tests, build] = spots;
  const lines = [
    [plan.x + plan.w, plan.y + plan.h / 2, approval.x, approval.y + approval.h / 2],
    [approval.x + approval.w / 2, approval.y + approval.h, build.x + build.w / 2, build.y],
    [build.x, build.y + build.h / 2, tests.x + tests.w, tests.y + tests.h / 2],
  ];
  lines.forEach(([x1, y1, x2, y2], i) => {
    const part = clamp(t * 4 - 1.6 - i * .65);
    wires[i].setAttribute('d', `M${x1} ${y1}L${mix(x1, x2, part)} ${mix(y1, y2, part)}`);
    wires[i].style.opacity = part > 0 ? 1 : 0;
  });
}

function wake() {
  if (calm) { drawStage(); return; }
  const from = performance.now() + 250;
  const frame = (now) => {
    born = clamp((now - from) / 800);
    drawStage();
    if (born < 1) requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

// --- the wire ----------------------------------------------------------------
const svg = $('#wire');
const base = $('.wire-base');
const done = $('.wire-done');
const signal = $('.signal');
const SVG = 'http://www.w3.org/2000/svg';
const probe = document.createElementNS(SVG, 'path');
let total = 0;
let heights = [];                         // the lowest point reached after every 6 px of wire
let stops = [];                           // where the wire enters every visible step
let head = 0;

function place(el) {
  const box = el.getBoundingClientRect();
  const from = main.getBoundingClientRect();
  return { x: box.left - from.left, y: box.top - from.top, w: box.width, h: box.height };
}

const letters = $$('.name li').map((row) => ({ row, y: 0 }));   // the name lights up as the signal passes

function measure() {
  const narrow = innerWidth <= 860;
  const shown = steps.filter((step) => step.offsetParent !== null);
  // Where the last card of the drawn flow stands once the hero is over.
  const pinTop = calm ? place(pin).y : hero.offsetTop + hero.offsetHeight - pin.offsetHeight;
  const cardH = Math.max(54, Math.min(stage.clientHeight * .2, 88));
  const inPin = { x: stage.offsetLeft, y: stage.offsetTop };
  const from = { x: inPin.x + pin.offsetLeft + Math.min(stage.clientWidth * .46, 210) / 2, y: pinTop + inPin.y + stage.clientHeight * .7 + cardH / 2 };
  let x = from.x;
  let y = from.y;
  let d = `M${x} ${y}`;
  stops = [];
  shown.forEach((step) => {
    const node = place($('.node', step));
    const toX = narrow && !step.matches('.finish') ? 22 : node.x + node.w / 2;
    const toY = node.y;
    const turn = Math.min(step.offsetTop + (step.matches('.finish') ? -70 : 40), toY - 20);
    if (Math.abs(toX - x) > 24 && turn - y > 20) {
      const side = Math.sign(toX - x);
      d += `V${turn - 12}q0 12 ${12 * side} 12H${toX - 12 * side}q${12 * side} 0 ${12 * side} 12`;
    } else if (Math.abs(toX - x) > .5) d += `V${Math.max(y, toY - 14)}L${toX} ${toY}`;
    d += `V${toY}`;
    probe.setAttribute('d', d);
    stops.push({ step, at: probe.getTotalLength() });
    if (!step.matches('.finish')) d += `V${toY + node.h}`;
    x = toX;
    y = step.matches('.finish') ? toY : toY + node.h;
  });
  letters.forEach((letter) => {
    const box = place(letter.row);
    letter.y = box.h ? box.y + box.h / 2 : Infinity;
  });
  svg.setAttribute('width', main.clientWidth);
  svg.setAttribute('height', main.offsetHeight);
  [base, done].forEach((path) => path.setAttribute('d', d));
  total = base.getTotalLength();
  heights = [];
  for (let at = 0; at <= total; at += 6) heights.push(base.getPointAtLength(at).y);
  done.style.strokeDasharray = `${total} ${total}`;
}

function aim() {
  const end = scrollY + innerHeight >= root.scrollHeight - 4;
  if (end && approvedAt && way) return total;
  const line = scrollY - main.offsetTop + innerHeight * .56;
  let low = 0;
  let high = heights.length;
  while (low < high) {                    // the wire only goes down or sideways, so this is sorted
    const mid = (low + high) >> 1;
    if (heights[mid] <= line) low = mid + 1; else high = mid;
  }
  const target = Math.min(total, low * 6);
  const closed = !approvedAt ? gate : !way ? choice : null;
  const wall = stops.find((stop) => stop.step === closed)?.at ?? Infinity;
  return Math.min(target, wall);
}

const WORDS = root.lang === 'pl'
  ? { queued: 'w kolejce', running: 'w toku', waiting: 'czeka na zgodę', asking: 'czeka na wybór', skipped: 'pominięte', done: 'gotowe', rejected: 'odrzucone' }
  : { queued: 'queued', running: 'running', waiting: 'needs approval', asking: 'needs an answer', skipped: 'skipped', done: 'done', rejected: 'rejected' };

function paintStates() {
  const at = stops.filter((stop) => head >= stop.at - 1).length - 1;
  steps.forEach((step) => {
    const i = stops.findIndex((stop) => stop.step === step);
    let state = i < 0 || i > at ? 'queued' : i < at || step.matches('.finish') ? 'done' : 'running';
    if (step === gate && i >= 0 && i <= at) state = approvedAt ? 'done' : rejected ? 'rejected' : 'waiting';
    if (step === choice && i >= 0 && i <= at) state = way ? 'done' : 'waiting';
    if (way === 'short' && rest.contains(step)) state = 'skipped';
    const node = $('.node', step);
    if (node.dataset.state === state) return;
    node.dataset.state = state;
    $('.state', node).textContent = WORDS[state === 'waiting' && step === choice ? 'asking' : state];
    const link = $(`#rail a[href="#${step.id}"]`);
    if (link) link.dataset.state = state;
    if (state !== 'queued' && state !== 'skipped') arrive(step);
  });
}

let moving = false;
function tick() {
  const target = aim();
  head = calm || Math.abs(target - head) < .5 ? target : mix(head, target, .1);
  done.style.strokeDashoffset = total - head;
  const spot = base.getPointAtLength(head);
  signal.setAttribute('x', spot.x - 7);
  signal.setAttribute('y', spot.y - 7);
  signal.style.opacity = heroProgress() > .99 && head > 2 && head < total - 1 ? 1 : 0;
  base.style.opacity = done.style.opacity = heroProgress() > .99 ? 1 : 0;
  letters.forEach(({ row, y }) => row.classList.toggle('lit', spot.y >= y));
  paintStates();
  if (head !== target) requestAnimationFrame(tick); else moving = false;
}
function go() { if (!moving) { moving = true; requestAnimationFrame(tick); } }

// --- the dots of the canvas answer the pointer and carry a wave --------------
const field = $('#field');
const ink = field.getContext('2d');
const PITCH = 28;
const waves = [];
let fieldBusy = false;
function drawField(now) {
  const ratio = Math.min(devicePixelRatio || 1, 2);
  if (field.width !== Math.round(innerWidth * ratio) || field.height !== Math.round(innerHeight * ratio)) {
    field.width = Math.round(innerWidth * ratio);
    field.height = Math.round(innerHeight * ratio);
  }
  ink.setTransform(ratio, 0, 0, ratio, 0, 0);
  ink.clearRect(0, 0, innerWidth, innerHeight);
  const shift = -(scrollY % PITCH) + PITCH / 2;
  const mark = (x, y, force, color) => {
    const size = 2 + 5 * force;
    ink.globalAlpha = clamp(force * 1.2);
    ink.fillStyle = color;
    ink.fillRect(x - size / 2, y - size / 2, size, size);
  };
  const each = (cx, cy, radius, fn) => {
    const left = Math.max(0, Math.floor((cx - radius) / PITCH));
    const right = Math.min(innerWidth / PITCH, (cx + radius) / PITCH);
    const top = Math.max(-1, Math.floor((cy - radius - shift) / PITCH));
    const bottom = Math.min((innerHeight - shift) / PITCH, (cy + radius - shift) / PITCH);
    for (let row = top; row <= bottom; row += 1) for (let col = left; col <= right; col += 1) {
      const x = col * PITCH + PITCH / 2;
      const y = row * PITCH + shift;
      fn(x, y, Math.hypot(x - cx, y - cy));
    }
  };
  const accent = getComputedStyle(root).getPropertyValue('--accent').trim();
  each(pointer.x, pointer.y, 130, (x, y, far) => { if (far < 130) mark(x, y, (1 - far / 130) ** 1.6 * .9, accent); });
  for (let i = waves.length - 1; i >= 0; i -= 1) {
    const wave = waves[i];
    const radius = (now - wave.born) * 1.15;
    if (radius > Math.hypot(innerWidth, innerHeight) + 200) { waves.splice(i, 1); continue; }
    each(wave.x, wave.y, radius + 90, (x, y, far) => {
      const off = Math.abs(far - radius);
      if (off < 90) mark(x, y, (1 - off / 90) * clamp(1.2 - radius / 2400, .25), wave.color);
    });
  }
  fieldBusy = waves.length > 0;
  if (fieldBusy) requestAnimationFrame(drawField);
}
function stirField() { if (!fieldBusy && !calm) { fieldBusy = true; requestAnimationFrame(drawField); } }
function wave(x, y, color) { if (!calm) { waves.push({ x, y, color, born: performance.now() }); stirField(); } }

// --- the gate ------------------------------------------------------------------
const answer = $('#gate-answer');
// The band opens in a circle that starts under the button that was pressed.
function openBand(band, button, ...colors) {
  const box = band.getBoundingClientRect();
  const from = button.getBoundingClientRect();
  const x = from.left + from.width / 2;
  const y = from.top + from.height / 2;
  band.style.setProperty('--x', `${x}px`);
  band.style.setProperty('--y', `${y - box.top}px`);
  colors.forEach((color) => wave(x, y, color));
}
function release(event) {
  approvedAt = approvedAt || Date.now();
  store.set('syq_ok', approvedAt);
  if (event) openBand(gate, $('#approve'), '#f59e0b', '#2563eb');
  root.classList.remove('held');
  root.classList.toggle('asking', !way);
  gate.classList.add('approved');
  answer.textContent = `${answer.dataset.yes} ${clock(approvedAt)}`;
  measure();
  go();
}
$('#approve').addEventListener('click', (event) => {
  release(event);
  answer.focus({ preventScroll: true });       // the button is gone; the keyboard goes on from here
  setTimeout(() => $('#build').scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'start' }), calm ? 0 : 1000);
});
$('#reject').addEventListener('click', () => {
  rejected = true;
  answer.textContent = answer.dataset.no;
  go();
});

// --- the fork: the road that is not taken is skipped -------------------------------
const chosen = $('#choice-answer');
function choose(road, event) {
  if (event) openBand(choice, event.currentTarget, '#ea580c', '#2563eb');
  way = road;
  store.set('syq_way', way);
  root.classList.remove('asking');
  root.classList.toggle('short', way === 'short');
  choice.classList.add('approved');
  chosen.textContent = chosen.dataset[way];
  met.delete('finish');                   // the other road, another receipt
  measure();
  go();
}
const travel = (selector, wait) => setTimeout(() => $(selector).scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'start' }), calm ? 0 : wait);
$$('[data-way]').forEach((button) => button.addEventListener('click', (event) => {
  choose(button.dataset.way, event);
  chosen.focus({ preventScroll: true });
  travel(way === 'all' ? '#subflow' : '#skipped', 1000);
}));
$('#unskip').addEventListener('click', () => { choose('all'); travel('#subflow', 0); });

// --- once more: from the gate, or the whole page -------------------------------------
let again = false;
function rerun(fromGate) {
  approvedAt = 0;
  rejected = false;
  way = '';
  again = true;
  ['syq_ok', 'syq_way'].forEach((key) => store.set(key, ''));
  history.replaceState(null, '', location.pathname + location.search);   // an old #step would open the gate on reload
  [gate, choice].forEach((band) => band.classList.remove('approved'));
  [answer, chosen].forEach((line) => { line.textContent = ''; });
  root.classList.remove('asking', 'short');
  root.classList.add('held');
  met.clear();
  if (fromGate) met.add('plan');
  else {
    started = Date.now();
    store.set('syq_start', started);
    head = 0;
    scrollTo({ top: 0, behavior: 'instant' });
    if (!calm) { born = 0; wake(); }
  }
  drawStage();
  measure();
  go();
}
$('#again').addEventListener('click', () => { rerun(true); $('#approve').focus({ preventScroll: true }); });
$('#rerun').addEventListener('click', () => { rerun(false); $('.hero .btn').focus({ preventScroll: true }); });

// --- the project the page works on --------------------------------------------------
const nameField = $('#project-name');
const usual = nameField.defaultValue;
function nameProject() {
  const name = nameField.value.trim() || usual;
  const folder = name.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replaceAll('ł', 'l').replace(/[^a-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '') || usual;
  $$('[data-project]').forEach((el) => { el.textContent = name; });
  $$('[data-project-folder]').forEach((el) => { el.textContent = folder; });
  store.set('syq_project', nameField.value.trim());
}
nameField.value = store.get('syq_project') || usual;
nameProject();
nameField.addEventListener('input', nameProject);

// --- the sentence that turns into steps -----------------------------------------
const examples = JSON.parse($('#examples').textContent);
const say = $('#say');
const drawn = $('#drawn');
let telling = 0;
async function tell(index) {
  const mine = ++telling;
  const parts = examples[index];
  $$('[data-example]').forEach((button) => button.setAttribute('aria-pressed', String(Number(button.dataset.example) === index)));
  drawn.replaceChildren();
  say.className = 'say typing';
  say.replaceChildren(...parts.map(([kind]) => {
    const span = document.createElement('span');
    span.dataset.kind = kind;
    return span;
  }));
  for (const [i, [, words]] of parts.entries()) {
    if (calm) { say.children[i].textContent = words; continue; }
    for (const letter of words) {
      say.children[i].textContent += letter;
      await new Promise((resolve) => { setTimeout(resolve, 17); });
      if (mine !== telling) return;
    }
  }
  say.className = 'say told';
  drawn.replaceChildren(...parts.map(([kind, , label]) => {
    const mini = document.createElement('div');
    mini.className = 'mini';
    mini.dataset.kind = kind;
    mini.append(Object.assign(document.createElement('b'), { textContent: label }));
    return mini;
  }));
  if (calm) return;
  [...drawn.children].forEach((mini, i) => {      // every step leaves the words it comes from
    const from = say.children[i].getClientRects()[0];
    const to = mini.getBoundingClientRect();
    mini.animate([
      { transform: `translate(${from.left - to.left}px, ${from.top - to.top}px) scale(.9)`, opacity: 0 },
      { opacity: 1, offset: .35 },
      { transform: 'none', opacity: 1 },
    ], { duration: 620, delay: 120 + i * 150, easing: 'cubic-bezier(.3, .7, .2, 1)', fill: 'backwards' });
  });
}
$$('[data-example]').forEach((button) => button.addEventListener('click', () => tell(Number(button.dataset.example))));

// --- three agents at work -----------------------------------------------------------
const lanes = $$('[data-type]').map((pre) => {
  const lines = pre.textContent.split('\n');
  pre.style.minHeight = `${pre.offsetHeight}px`;
  return { pre, lines };
});
function lineOf(text) {
  const row = document.createElement('div');
  const [, word, rest] = text.match(/^(read|think|edit|run|ok)\s+(.*)$/) || [];
  if (!word) row.className = 'add';
  if (word === 'ok') row.className = 'ok';
  if (word) row.append(Object.assign(document.createElement('i'), { textContent: word.padEnd(6) }), rest);
  else row.textContent = text;
  return row;
}
let shift = 0;
function work() {
  const mine = ++shift;
  let left = lanes.length;
  $('#merge').classList.remove('on');
  lanes.forEach(({ pre, lines }, lane) => {
    pre.replaceChildren();
    const next = (i) => {
      if (mine !== shift) return;
      if (i === lines.length) { left -= 1; if (!left) $('#merge').classList.add('on'); return; }
      pre.append(lineOf(lines[i]));
      if (calm) next(i + 1); else setTimeout(() => next(i + 1), 260 + ((lane * 137 + i * 211) % 420));
    };
    next(0);
  });
}

// --- the road the result picks ---------------------------------------------------------
const fork = $('#fork');
let trip = 0;
function takeRoad() {
  const mine = ++trip;
  const road = $(`.f-${fork.dataset.result}`, fork);
  const dot = $('.f-dot', fork);
  dot.before(road);                       // on top of the other one where they share the way
  const long = road.getTotalLength();
  const from = performance.now();
  const frame = (now) => {
    if (mine !== trip) return;
    const t = calm ? 1 : clamp((now - from) / 900);
    const { x, y } = road.getPointAtLength(long * ease(t));
    dot.setAttribute('transform', `translate(${x} ${y}) scale(${640 / fork.clientWidth} ${260 / fork.clientHeight})`);
    if (t < 1) requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}
$('#break').addEventListener('click', (event) => {
  const broken = fork.dataset.result === 'pass';
  fork.dataset.result = broken ? 'fail' : 'pass';
  event.currentTarget.textContent = event.currentTarget.dataset[broken ? 'fix' : 'break'];
  event.currentTarget.setAttribute('aria-pressed', String(broken));
  const note = $('.m-test small', fork);
  note.textContent = note.dataset[broken ? 'fail' : 'pass'];
  takeRoad();
});

// --- a list, some of it at once ---------------------------------------------------------
const bulk = $('#bulk');
const items = $('#bulk-items').textContent.trim().split(' ').map((name) => Object.assign(document.createElement('span'), { textContent: name }));
$('#bulk-items').replaceChildren(...items);
let batch = 0;
function runList() {
  const mine = ++batch;
  const atOnce = Number($('#bulk-range').value);
  const from = performance.now();
  let next = 0;
  let ready = 0;
  $('#bulk-n').textContent = atOnce;
  const tell = () => {
    const seconds = ((performance.now() - from) / 1000).toFixed(1);
    $('#bulk-text').textContent = `${ready} / ${items.length} ${bulk.dataset.done}`
      + (ready === items.length && !calm ? ` ${bulk.dataset.in} ${Number(seconds).toLocaleString(root.lang)} s` : '');
  };
  items.forEach((item) => { item.className = calm ? 'ok' : ''; });
  if (calm) { ready = items.length; tell(); return; }
  const take = () => {
    if (mine !== batch || next === items.length) return;
    const i = next;
    next += 1;
    const time = 650 + ((i * 367) % 700);
    items[i].style.setProperty('--time', `${time}ms`);
    items[i].className = 'on';
    setTimeout(() => {
      if (mine !== batch) return;
      items[i].className = 'ok';
      ready += 1;
      tell();
      take();
    }, time);
  };
  tell();
  for (let i = 0; i < atOnce; i += 1) take();
}
$('#bulk-range').addEventListener('input', runList);
$('#bulk-text').textContent = `0 / ${items.length} ${bulk.dataset.done}`;

// --- flows inside flows ---------------------------------------------------------------------
const levels = JSON.parse($('#levels').textContent);
const view = $('#dive-view');
let depth = 0;
const layers = levels.map((level, at) => {
  const layer = Object.assign(document.createElement('div'), { className: 'level' });
  level.steps.forEach(([kind, name, note], i) => {
    const card = document.createElement(kind === 'flow' ? 'button' : 'div');
    card.dataset.kind = kind;
    card.append(Object.assign(document.createElement('b'), { textContent: name }),
      Object.assign(document.createElement('small'), { textContent: kind === 'flow' ? view.dataset.open : note }));
    if (kind === 'flow') {
      card.type = 'button';
      card.addEventListener('click', () => { dive(at + 1); $('[aria-current]', $('#crumbs')).focus({ preventScroll: true }); });
      layer.dataset.door = i;             // the view flies through this card
    }
    layer.append(card);
  });
  view.append(layer);
  return layer;
});
function dive(to) {
  depth = to;
  layers.forEach((layer, i) => {
    const door = layer.children[layer.dataset.door];
    if (door) layer.style.transformOrigin = `${door.offsetLeft + door.offsetWidth / 2}px ${door.offsetTop + door.offsetHeight / 2}px`;
    const parent = i > depth && layers[i - 1].children[layers[i - 1].dataset.door];
    if (parent) layer.style.transformOrigin = `${parent.offsetLeft + parent.offsetWidth / 2}px ${parent.offsetTop + parent.offsetHeight / 2}px`;
    layer.className = `level${i < depth ? ' near' : i > depth ? ' far' : ''}`;
    layer.inert = i !== depth;
  });
  $('#crumbs').replaceChildren(...levels.slice(0, depth + 1).map((level, i) => {
    const button = Object.assign(document.createElement('button'), { type: 'button', textContent: level.name });
    if (i === depth) button.setAttribute('aria-current', 'true');
    else button.addEventListener('click', () => { dive(i); $('[aria-current]', $('#crumbs')).focus({ preventScroll: true }); });
    return button;
  }));
}
dive(0);

// --- one flow on many computers ----------------------------------------------------------------
const net = $('#net');
const jobs = $$('.net-steps button', net).map((button) => ({ button, on: Number(button.dataset.on), trip: 0, busy: false }));
const hosts = $$('.net-machines > div', net);

jobs.forEach((job) => {
  job.line = document.createElementNS(SVG, 'path');
  job.line.dataset.kind = job.button.dataset.kind;
  job.dot = document.createElementNS(SVG, 'rect');
  ['width', 'height'].forEach((side) => job.dot.setAttribute(side, 12));
  job.dot.setAttribute('rx', 2);
  job.dot.style.opacity = 0;
});
$('svg', net).append(...jobs.map((job) => job.line), ...jobs.map((job) => job.dot));
function drawNet() {
  jobs.forEach((job) => { $('small', job.button).textContent = `→ ${hosts[job.on].dataset.name}`; });   // may change the heights
  const from = $('svg', net).getBoundingClientRect();
  jobs.forEach((job, i) => {
    const a = job.button.getBoundingClientRect();
    const b = hosts[job.on].getBoundingClientRect();
    const x1 = a.right - from.left;
    const y1 = a.top - from.top + a.height / 2;
    const x2 = b.left - from.left;
    // Every line has its own lane and its own socket, so no two of them run on top of each other.
    const y2 = b.top - from.top + b.height * (i + 1) / (jobs.length + 1);
    const lane = x1 + (x2 - x1) * (i + 1) / (jobs.length + 1);
    job.line.setAttribute('d', `M${x1} ${y1}H${lane}V${y2}H${x2}`);
  });
}
function paintHosts() {
  hosts.forEach((host, at) => {
    const count = jobs.filter((job) => job.busy && job.on === at).length;
    host.classList.toggle('busy', count > 0);
    $('i', host).textContent = count ? `${net.dataset.running}${count > 1 ? ` × ${count}` : ''}` : net.dataset.idle;
  });
}
function ride(job, mine, back) {
  return new Promise((resolve) => {
    const from = performance.now();
    const frame = (now) => {
      if (mine !== job.trip) { resolve(false); return; }
      const t = clamp((now - from) / 750);
      const { x, y } = job.line.getPointAtLength(job.line.getTotalLength() * ease(back ? 1 - t : t));
      job.dot.setAttribute('x', x - 6);
      job.dot.setAttribute('y', y - 6);
      if (t < 1) requestAnimationFrame(frame); else resolve(true);
    };
    requestAnimationFrame(frame);
  });
}
async function send(job, wait = 0) {
  const mine = ++job.trip;
  job.busy = false;
  paintHosts();
  if (calm) { job.line.classList.add('on'); return; }
  const rest = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
  await rest(wait);
  if (mine !== job.trip) return;
  job.line.classList.add('on');
  job.dot.style.opacity = 1;
  if (!await ride(job, mine, false)) return;
  job.busy = true;
  paintHosts();
  await rest(1500);
  if (mine !== job.trip) return;
  job.busy = false;
  paintHosts();
  if (!await ride(job, mine, true)) return;
  job.dot.style.opacity = 0;
  job.line.classList.remove('on');
}
jobs.forEach((job) => job.button.addEventListener('click', () => {
  job.on = (job.on + 1) % hosts.length;
  drawNet();
  send(job);
}));
paintHosts();
new ResizeObserver(drawNet).observe(net);

// --- the keys an agent finds ---------------------------------------------------------------------
const vault = $('#vault');
function openVault() {
  const vars = $$('[aria-pressed="true"]', vault).flatMap((button) => button.dataset.vars.split('|'));
  const out = $('#vault-out');
  out.replaceChildren(Object.assign(document.createElement('i'), { textContent: `$ env\n${vars.length ? '' : vault.dataset.none}` }));
  vars.forEach((line) => {
    const [name, value] = line.split(' ');
    out.append(Object.assign(document.createElement('b'), { textContent: name }), `=${value}\n`);
  });
}
$$('.vault-sets button', vault).forEach((button) => button.addEventListener('click', () => {
  button.setAttribute('aria-pressed', String(button.getAttribute('aria-pressed') !== 'true'));
  openVault();
}));
openVault();

// --- the day, with the visitor's own time on it --------------------------------------------
function paintDay() {
  const now = new Date();
  const hours = now.getHours() + now.getMinutes() / 60;
  const day = $('#day');
  day.style.setProperty('--now', `${hours / 24 * 100}%`);
  const next = $$('[data-hour]', day).map((el) => ({ name: el.dataset.name, wait: (Number(el.dataset.hour) - hours + 24) % 24 }))
    .sort((a, b) => a.wait - b.wait)[0];
  const minutes = Math.max(1, Math.round(next.wait * 60));
  $('#day-text').replaceChildren(Object.assign(document.createElement('b'), { textContent: next.name }),
    ` ${day.dataset.next} ${minutes >= 60 ? `${Math.floor(minutes / 60)} h ` : ''}${minutes % 60} min.`);
}

function paintReceipt() {
  const seconds = Math.round((Date.now() - started) / 1000);
  $('#r-start').textContent = clock(started);
  $('#r-ok').textContent = approvedAt ? clock(approvedAt) : $('#r-ok').dataset.none;
  $('#r-took').textContent = `${seconds >= 60 ? `${Math.floor(seconds / 60)} min ` : ''}${seconds % 60} s`;
  const finished = steps.filter((step) => $('.node', step).dataset.state === 'done').length;
  $('#r-steps').textContent = `${finished} / ${steps.length}`;
  $('#r-skip').textContent = way === 'short' ? $$('.step', rest).length : 0;
}

// The first time the signal reaches a step, the step does its thing.
const met = new Set();
function arrive(step) {
  if (met.has(step.id)) return;
  met.add(step.id);
  if (step.id === 'plan' && again) tell(0);
  if (step.id === 'build') work();
  if (step.id === 'repeat') runList();
  if (step.id === 'tests') takeRoad();
  if (step.id === 'machines') jobs.forEach((job, i) => send(job, i * 350));
  if (step.id === 'finish') paintReceipt();
}

// --- start ---------------------------------------------------------------------------------------
$('#rail').innerHTML = steps.map((step) => `<a href="#${step.id}" aria-label="${step.dataset.label}">${$('.node-ico', step).innerHTML}<span>${step.dataset.label}</span></a>`).join('');
const behind = (hash) => Boolean(hash) && $$('#after section, .finish').some((el) => `#${el.id}` === hash);
const beyondFork = (hash) => Boolean(hash) && $$('#rest section, .name, .finish').some((el) => `#${el.id}` === hash);
document.addEventListener('click', (event) => {
  const link = event.target.closest('#rail a, .name a');
  if (!link) return;
  const wall = !approvedAt && behind(link.hash) ? gate : !way && beyondFork(link.hash) ? choice : null;
  if (wall) {
    event.preventDefault();               // the run cannot jump over a gate: show what it waits for
    wall.scrollIntoView({ behavior: calm ? 'auto' : 'smooth' });
  } else if (way === 'short' && rest.contains($(link.hash))) choose('all');   // a skipped step was asked for
});
if (beyondFork(location.hash) && (!way || rest.contains($(location.hash)))) way = 'all';
if (approvedAt || behind(location.hash)) {
  release();
  if (way) choose(way);
  if (location.hash) $(location.hash)?.scrollIntoView();
} else root.classList.add('held');

paintDay();
setInterval(paintDay, 30000);
new IntersectionObserver((entries, watcher) => {
  if (entries[0].isIntersecting) { watcher.disconnect(); tell(0); }
}, { threshold: .35 }).observe($('#sentence'));

addEventListener('scroll', () => { drawStage(); stirField(); go(); }, { passive: true });
addEventListener('pointermove', (event) => {
  if (event.pointerType === 'touch') return;
  Object.assign(pointer, { x: event.clientX, y: event.clientY, px: event.clientX / innerWidth - .5, py: event.clientY / innerHeight - .5 });
  stirField();
  if (heroProgress() < 1) drawStage();
}, { passive: true });
document.addEventListener('pointerleave', () => { pointer.x = pointer.y = -999; stirField(); });
new ResizeObserver(() => { drawStage(); measure(); go(); }).observe(main);
addEventListener('resize', () => { drawStage(); measure(); stirField(); go(); });
measure();
wake();
go();
