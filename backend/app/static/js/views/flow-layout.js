import { NODE_H, NODE_W, conditionText, curveBetween, curvePoint, layoutFlowGraph } from './flow-diagram.js';

// "Autolayout" — the arrangement a drafted flow gets in chat and in the editor. Pure, so
// the chat preview, the save and the editor's menu all draw the same picture.
//
// Every group is laid out on its own first and then stands in the picture as one block,
// so frames never cut through each other and no card lands inside a frame it does not
// belong to. A loop's way back does not take part in the layering: the steps keep the
// order they run in, and the arrow back goes round the side.

const PAD = { side: 16, top: 30, bottom: 14 };       // what a group's frame takes around its cards
const MARGIN = { x: 100, y: 40 };                    // an arrow may go round the outermost card
const GAP = { tb: { gapMain: 62, gapCross: 96 },     // `cross` leaves room for an arrow going back
              lr: { gapMain: 110, gapCross: 56 } };
const BLOCK_GAP = { tb: { gapMain: 64, gapCross: 72 }, lr: { gapMain: 100, gapCross: 48 } };
const SIDES = ['top', 'right', 'bottom', 'left'];
const SAMPLES = 14;

/**
 * The measured size of a card from its label: a multi-line label needs a
 * taller card than the fixed `NODE_W` × `NODE_H` one, so the layout never
 * squeezes text into a box drawn for a single line. This is the default
 * `spanOf` when a caller does not measure cards itself.
 */
export function labelSpan(node) {
  const lines = String(node?.label || node?.key || '').split('\n').length;
  return { w: NODE_W, h: Math.max(NODE_H, 40 + lines * 16) };
}

/** A `spanOf(key)` over a node list, measuring each card by its label lines. */
export function labelSpanOf(nodes) {
  const byKey = Object.fromEntries((nodes || []).filter(Boolean).map((n) => [n.key, n]));
  return (key) => labelSpan(byKey[key]);
}

/** The arrows without the ones that close a loop (found depth-first from the starts). */
function withoutLoops(keys, edges) {
  const next = new Map(keys.map((key) => [key, []]));
  const entered = new Set();
  edges.forEach((e) => {
    if (e.from === e.to || !next.has(e.from) || !next.has(e.to)) return;
    if (!next.get(e.from).includes(e.to)) next.get(e.from).push(e.to);
    entered.add(e.to);
  });
  const state = new Map();                           // 1 = on the current path, 2 = finished
  const forward = [];
  const visit = (key) => {
    state.set(key, 1);
    for (const to of next.get(key)) {
      if (state.get(to) === 1) continue;             // the way back of a loop
      forward.push({ from: key, to });
      if (!state.has(to)) visit(to);
    }
    state.set(key, 2);
  };
  [...keys.filter((key) => !entered.has(key)), ...keys]
    .forEach((key) => { if (!state.has(key)) visit(key); });
  return forward;
}

/** Layered positions of boxes of any size, moved so that the drawing starts at 0,0. */
function placeBoxes(boxes, edges, direction, gaps) {
  const size = Object.fromEntries(boxes.map((box) => [box.key, box]));
  const placed = layoutFlowGraph(boxes, edges, {
    direction, ...gaps, centred: true,
    spanOf: (key) => (direction === 'tb'
      ? { main: size[key].h, cross: size[key].w }
      : { main: size[key].w, cross: size[key].h }),
  });
  const points = Object.values(placed);
  const left = Math.min(...points.map((p) => p.x));
  const top = Math.min(...points.map((p) => p.y));
  points.forEach((p) => { p.x -= left; p.y -= top; });
  return {
    at: placed,
    w: Math.max(...boxes.map((box) => placed[box.key].x + box.w)),
    h: Math.max(...boxes.map((box) => placed[box.key].y + box.h)),
  };
}

/** Card rectangles for one choice of directions: inside the groups, and between them. */
function arrange(cards, forward, groups, inner, outer) {
  const blockOf = {};
  const blocks = [];
  const inBlock = (keys, framed) => {
    const own = new Set(keys);
    const drawn = placeBoxes(keys.map((key) => cards[key]),
      forward.filter((e) => own.has(e.from) && own.has(e.to)), inner, GAP[inner]);
    const pad = framed ? PAD : { side: 0, top: 0, bottom: 0 };
    const block = { key: `block-${blocks.length}`, at: drawn.at, pad,
                    w: drawn.w + 2 * pad.side, h: drawn.h + pad.top + pad.bottom };
    keys.forEach((key) => { blockOf[key] = block; });
    blocks.push(block);
  };
  groups.forEach((keys) => inBlock(keys, true));
  Object.keys(cards).filter((key) => !blockOf[key]).forEach((key) => inBlock([key], false));

  const between = forward.map((e) => ({ from: blockOf[e.from].key, to: blockOf[e.to].key }));
  // Without groups the blocks are plain cards, which need the wider lanes for arrows.
  const { at } = placeBoxes(blocks, withoutLoops(blocks.map((b) => b.key), between), outer,
    groups.length ? BLOCK_GAP[outer] : GAP[outer]);
  const rects = {};
  blocks.forEach((block) => Object.entries(block.at).forEach(([key, p]) => {
    rects[key] = { x: MARGIN.x + at[block.key].x + block.pad.side + p.x,
                   y: MARGIN.y + at[block.key].y + block.pad.top + p.y,
                   w: cards[key].w, h: cards[key].h };
  }));
  return rects;
}

const anchor = (r, side) => ({
  x: side === 'left' ? r.x : side === 'right' ? r.x + r.w : r.x + r.w / 2,
  y: side === 'top' ? r.y : side === 'bottom' ? r.y + r.h : r.y + r.h / 2,
});
const boxesMeet = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
const boundsOf = (points) => {
  const x = Math.min(...points.map((p) => p.x));
  const y = Math.min(...points.map((p) => p.y));
  return { x, y, w: Math.max(...points.map((p) => p.x)) - x + 1,
           h: Math.max(...points.map((p) => p.y)) - y + 1 };
};

/** Do two drawn arrows cross? */
function curvesCross(one, two) {
  if (!boxesMeet(one.bounds, two.bounds)) return false;
  const turn = (a, b, c) => (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
  for (let i = 1; i < one.points.length; i++) {
    const a = one.points[i - 1], b = one.points[i];
    for (let j = 1; j < two.points.length; j++) {
      const c = two.points[j - 1], d = two.points[j];
      if (turn(a, b, c) * turn(a, b, d) < 0 && turn(c, d, a) * turn(c, d, b) < 0) return true;
    }
  }
  return false;
}

/**
 * The sides every arrow leaves and enters its cards by: the pair whose curve passes
 * behind no card, crosses the fewest arrows, keeps its label readable and is short.
 */
function routeArrows(edges, rects, flow) {
  const cards = Object.entries(rects);
  const straight = flow === 'tb' ? ['bottom', 'top'] : ['right', 'left'];
  const drawn = edges.map((edge) => {
    const from = rects[edge.from], to = rects[edge.to];
    if (!from || !to || edge.from === edge.to) return null;
    const text = edge.condition && edge.condition !== 'always' ? conditionText(edge.condition) : '';
    const options = [];
    for (const from_port of SIDES) {
      for (const to_port of SIDES) {
        const curve = curveBetween(anchor(from, from_port), from_port, anchor(to, to_port), to_port);
        const points = Array.from({ length: SAMPLES + 1 }, (_, i) => curvePoint(curve, i / SAMPLES));
        const middle = curvePoint(curve, 0.5);
        const wide = Math.min(text.length, 26) * 7.5 + 6;
        const label = text ? { x: middle.x - wide / 2, y: middle.y - 18, w: wide, h: 16 } : null;
        const inside = points.slice(1, -1);
        const hits = cards.filter(([, r]) => inside.some((p) => p.x > r.x + 1 && p.x < r.x + r.w - 1
          && p.y > r.y + 1 && p.y < r.y + r.h - 1)).length;
        const hidden = label ? cards.filter(([, r]) => boxesMeet(label, r)).length : 0;
        const length = points.slice(1)
          .reduce((sum, p, i) => sum + Math.hypot(p.x - points[i].x, p.y - points[i].y), 0);
        const plain = from_port === straight[0] && to_port === straight[1];
        options.push({ from_port, to_port, points, label, hits, hidden, bounds: boundsOf(points),
                       cost: hits * 1000 + hidden * 300 + length - (plain ? 150 : 0) });
      }
    }
    return { edge, options, pick: null };
  });

  const crossingsOf = (item, option) => drawn.filter((other) => other?.pick && other !== item
    && curvesCross(option, other.pick)).length;
  // The second round lets the first arrows answer to the ones chosen after them.
  for (let round = 0; round < 2; round++) {
    for (const item of drawn) {
      if (!item) continue;
      let best = Infinity;
      let pick = null;
      for (const option of item.options) {
        if (option.cost >= best) continue;
        let cost = option.cost + 80 * crossingsOf(item, option);
        for (const other of drawn) {
          if (!other?.pick || other === item) continue;
          if (option.label && other.pick.label && boxesMeet(option.label, other.pick.label)) cost += 450;
          // One arrow in and another out through the same side read as one line.
          if ((other.edge.to === item.edge.from && other.pick.to_port === option.from_port)
            || (other.edge.from === item.edge.to && other.pick.from_port === option.to_port)) cost += 50;
        }
        if (cost < best) { best = cost; pick = option; }
      }
      item.pick = pick;
    }
  }
  const total = (count) => drawn.reduce((sum, item) => sum + (item ? count(item) : 0), 0);
  return {
    ports: drawn.map((item) => item && { from_port: item.pick.from_port, to_port: item.pick.to_port }),
    hits: total((item) => item.pick.hits),
    hidden: total((item) => item.pick.hidden),
    crossings: total((item) => crossingsOf(item, item.pick)) / 2,
  };
}

/** Loose notes stand in a column right of the flow, each beside the step it is about. */
function placeNotes(notes, edges, rects) {
  if (!notes.length) return;
  const steps = Object.values(rects);
  const x = steps.length ? Math.max(...steps.map((r) => r.x + r.w)) + 90 : MARGIN.x;
  const wanted = notes.map((note) => {
    const link = edges.find((e) => (e.from === note.key && rects[e.to])
      || (e.to === note.key && rects[e.from]));
    const about = link && (rects[link.from] || rects[link.to]);
    return { note, y: about ? about.y : MARGIN.y };
  }).sort((a, b) => a.y - b.y);
  let free = 0;
  wanted.forEach(({ note, y }) => {
    const top = Math.max(y, free);
    rects[note.key] = { x, y: top, w: note.w, h: note.h };
    free = top + note.h + 26;
  });
}

/**
 * Arrange a flow so that it reads: `positions` (key → top-left corner), `ports` (the
 * sides of every arrow, in the order of `edges`; null for one that leads nowhere),
 * `crossings` between the arrows as drawn, and the `direction` the steps run in.
 * `spanOf(key)` gives the real size of a card (measured from its label lines
 * when omitted); `paneW`/`paneH` decide whether the flow runs down or to the
 * right.
 */
export function autolayoutGraph(nodes, edges, { groups = [], paneW = 1200, paneH = 800,
                                                spanOf = null } = {}) {
  const list = (nodes || []).filter(Boolean);
  const arrows = edges || [];
  if (!list.length) return { positions: {}, ports: [], crossings: 0, direction: 'tb' };
  const taken = new Set();
  const known = new Set(list.map((n) => n.key));
  // A step belongs to one frame here: the first group that names it.
  const frames = (groups || []).map((group) => (group?.nodes || []).filter((key) => {
    if (!known.has(key) || taken.has(key)) return false;
    taken.add(key);
    return true;
  })).filter((keys) => keys.length);

  const boxOf = (n) => ({ key: n.key, ...(spanOf?.(n.key) || labelSpan(n)) });
  const isNote = new Set(list.filter((n) => n.kind === 'note').map((n) => n.key));
  const notes = list.filter((n) => isNote.has(n.key) && !taken.has(n.key)).map(boxOf);
  const cards = Object.fromEntries(list.filter((n) => !isNote.has(n.key) || taken.has(n.key))
    .map((n) => [n.key, boxOf(n)]));
  const forward = withoutLoops(Object.keys(cards),
    arrows.filter((e) => !isNote.has(e.from) && !isNote.has(e.to)));

  let best = null;
  for (const outer of ['tb', 'lr']) {
    for (const inner of frames.length ? ['tb', 'lr'] : [outer]) {
      const rects = arrange(cards, forward, frames, inner, outer);
      placeNotes(notes, arrows, rects);
      const routed = routeArrows(arrows, rects, inner);
      const all = Object.values(rects);
      const fit = Math.min(1, paneW / (Math.max(...all.map((r) => r.x + r.w)) + MARGIN.x),
        paneH / (Math.max(...all.map((r) => r.y + r.h)) + MARGIN.y));
      // An arrow behind a card or a crossing costs as much as a visibly smaller picture.
      const score = routed.hits * 12 + routed.hidden * 5 + routed.crossings * 4
        + 150 * Math.log2(1 / fit) + (inner === outer ? 0 : 10);
      if (!best || score < best.score) best = { score, rects, routed, direction: inner };
    }
  }
  return {
    positions: Object.fromEntries(Object.entries(best.rects)
      .map(([key, r]) => [key, { x: Math.round(r.x), y: Math.round(r.y) }])),
    ports: best.routed.ports,
    crossings: best.routed.crossings,
    direction: best.direction,
  };
}
