import { icon } from '../ui.js';
import { nodeEffortLevel } from './effort.js';

// Read-only flow graph preview — the same visual language as the editor (`flow-canvas.js`),
// but without editing: nodes show the status from one specific run.
//
// Why a separate file instead of a `readonly` mode in the editor: the editor drags along the
// palette, the inspector, dragging and saving. Here we need a small, predictable picture (plus
// a click that highlights the matching entry on the run timeline). Looking around works as
// in the editor: the wheel (with or without Ctrl/Cmd, or a trackpad pinch) zooms, dragging
// pans.

const NODE_W = 210;
const NODE_H = 78;                 // the height of `.fd-node` — arrows and frames count on it
const GAP_X = 84;
const GAP_Y = 34;
// What a frame (a group, a plan) takes around its cards; its name sits in the top strip.
const FRAME = { side: 16, top: 28, bottom: 14 };

const KINDS = {
  agent: { icon: icon('agent', 14), color: 'var(--kind-agent)', label: 'Agent' },
  approval: { icon: icon('approval', 14), color: 'var(--kind-approval)', label: 'Approval' },
  script: { icon: icon('script', 14), color: 'var(--kind-script)', label: 'Script' },
  subflow: { icon: icon('subflow', 14), color: 'var(--kind-subflow)', label: 'Sub-flow' },
  foreach: { icon: icon('repeat', 14), color: 'var(--kind-foreach)', label: 'Fan-out' },
  note: { icon: icon('note', 14), color: 'var(--kind-note)', label: 'Note' },
  decision: { icon: icon('decision', 14), color: 'var(--kind-decision)', label: 'Decision' },
  flow: { icon: icon('flow', 14), color: 'var(--kind-flow)', label: 'Flow' },
};

export const NODE_STATUS = {
  pending: { icon: icon('clock', 12), color: 'var(--st-pending)', label: 'queued' },
  queued: { icon: icon('clock', 12), color: 'var(--st-pending)', label: 'queued' },
  running: { icon: icon('runs', 12), color: 'var(--st-running)', label: 'running' },
  waiting: { icon: icon('approval', 12), color: 'var(--st-waiting)', label: 'waiting for approval' },
  succeeded: { icon: icon('check', 12), color: 'var(--st-succeeded)', label: 'succeeded' },
  failed: { icon: icon('x', 12), color: 'var(--st-failed)', label: 'failed' },
  cancelled: { icon: icon('stop', 12), color: 'var(--st-cancelled)', label: 'cancelled' },
  skipped: { icon: icon('skip', 12), color: 'var(--st-skipped)', label: 'skipped' },
  // The run is over and never got to this node.
  unrun: { icon: icon('skip', 12), color: 'var(--st-skipped)', label: 'not run' },
  // A note is not part of the run: “queued” would suggest it is about to start.
  annotation: { icon: icon('note', 12), color: 'var(--kind-note)', label: 'note — not a step' },
};

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));
}

/** The API stores the coordinates as `position`; older payloads may carry flat `x`/`y`. */
function coord(node) {
  const stored = node.position || {};
  return {
    x: Number(node.x ?? stored.x) || 0,
    y: Number(node.y ?? stored.y) || 0,
  };
}

function hasPositions(nodes) {
  return nodes.some((node) => {
    const p = coord(node);
    return p.x !== 0 || p.y !== 0;
  });
}

/** How many arrows lead to each node along the longest path (a cycle stops the walk). */
function depthOf(nodes, edges) {
  const keys = nodes.map((n) => n.key);
  const depth = {};
  const visiting = new Set();
  const preds = (key) => edges.filter((e) => e.to === key).map((e) => e.from);
  const walk = (key) => {
    if (depth[key] !== undefined) return depth[key];
    if (visiting.has(key)) return 0;              // cycle — stop
    visiting.add(key);
    const ps = preds(key).filter((p) => keys.includes(p));
    depth[key] = ps.length ? Math.max(...ps.map(walk)) + 1 : 0;
    visiting.delete(key);
    return depth[key];
  };
  keys.forEach(walk);
  return depth;
}


/**
 * Layered layout of a flow graph — the pure core behind the canvas's
 * Auto layout and the Draft-flow save. Layers follow the longest path
 * from the starts; inside a layer, barycentre sweeps against the
 * neighbouring layers untwist crossings while keeping branches together,
 * and columns settle centred on their neighbours. With `wrap`, the
 * columns fold into bands no wider (across) than `usableCross` — the
 * compact pane-fitted arrangement. Without it the diagram is one strip
 * from the first step to the last. Returns {key: {x, y}} top-left corners;
 * `spanOf(key)` supplies each node's {cross, depth} size along/across the
 * flow axis (a label-based estimate by default).
 */
export function layoutFlowGraph(nodes, edges, { direction = 'lr', wrap = false,
                                               usableCross = Infinity,
                                               spanOf = null } = {}) {
  const positions = {};
  if (!nodes?.length) return positions;
  const byKey = Object.fromEntries(nodes.map((n) => [n.key, n]));
  const gaps = direction === 'tb' ? { col: 70, row: 56 } : { col: 90, row: 46 };
  const MARGIN = 40;
  const spanDefault = (key) => {
    const lines = String(byKey[key]?.label || key || '').split('\n').length;
    const depthSize = Math.max(NODE_H, 40 + lines * 16);
    return direction === 'tb'
      ? { cross: NODE_W, depth: depthSize }
      : { cross: depthSize, depth: NODE_W };
  };
  const spanInfo = (key) => spanOf?.(key) || spanDefault(key);
  const spanT = {};
  nodes.forEach((n) => { spanT[n.key] = spanInfo(n.key); });
  const span = (key) => spanT[key]?.cross ?? NODE_W;
  const predsOf = (key) => edges.filter((e) => e.to === key).map((e) => e.from).filter((p) => byKey[p]);
  const succsOf = (key) => edges.filter((e) => e.from === key).map((e) => e.to).filter((s) => byKey[s]);

  // 1. Depth of every node (cycles break wherever depthOf gives up). A node
  //    with no reachable predecessor joins its deepest predecessor's layer.
  const levelOf = { ...depthOf(nodes, edges) };
  const lastLevel = Math.max(0, ...Object.values(levelOf));
  nodes.forEach((node) => {
    if (levelOf[node.key] !== undefined) return;
    const preds = predsOf(node.key).map((p) => levelOf[p]).filter((l) => l !== undefined);
    levelOf[node.key] = preds.length ? Math.max(...preds) : lastLevel;
  });
  const levelNums = [...new Set(nodes.map((n) => levelOf[n.key] ?? 0))].sort((a, b) => a - b);

  // 2. Order inside each level — barycentre (median) sweeps of the
  //    neighbours in the adjacent levels, down and up. Branches keep their
  //    drawing order; crossings between layers get untwisted.
  const order = {};
  levelNums.forEach((level) => { order[level] = []; });
  nodes.forEach((node) => order[levelOf[node.key] ?? 0].push(node.key));
  const liveLevels = levelNums.filter((level) => order[level].length);
  const medianOf = (keys) => {
    const xs = keys.map((k) => levelOf[k])
      .filter((x) => x !== undefined).sort((a, b) => a - b);
    if (!xs.length) return null;
    const mid = Math.floor(xs.length / 2);
    return xs.length % 2 ? xs[mid] : (xs[mid - 1] + xs[mid]) / 2;
  };
  const sweep = (keys, refsOf) => keys.map((key, index) => ({ key, index, m: medianOf(refsOf(key)) }))
    .sort((a, b) => (a.m ?? a.index) - (b.m ?? b.index) || a.index - b.index)
    .map((x) => x.key);
  for (let pass = 0; pass < 4; pass += 1) {
    liveLevels.forEach((level) => {
      order[level] = sweep(order[level],
        (k) => predsOf(k).filter((p) => levelOf[p] === level - 1));
    });
    for (let i = liveLevels.length - 2; i >= 0; i -= 1) {
      order[liveLevels[i]] = sweep(order[liveLevels[i]],
        (k) => succsOf(k).filter((s) => levelOf[s] === liveLevels[i] + 1));
    }
  }

  // 3. Cross position of every node: as close to the average of its
  //    neighbours as the spacing of its column allows (slots of the column,
  //    each node centred in its slot so heights cannot overlap).
  const start = {};
  liveLevels.forEach((level) => {
    let cursor = MARGIN;
    order[level].forEach((key) => {
      start[key] = cursor;
      cursor += span(key) + gaps.col;
    });
  });
  const cross = { ...start };
  for (let pass = 0; pass < 6; pass += 1) {
    const down = pass % 2 === 0;
    const passLevels = down ? liveLevels : [...liveLevels].reverse();
    passLevels.forEach((level) => {
      const refsOf = down ? predsOf : succsOf;
      const keys = order[level];
      const slot = keys.length ? Math.max(...keys.map(span)) : 0;
      keys.forEach((key) => {
        const refs = refsOf(key).filter((r) => levelOf[r] === level + (down ? -1 : 1));
        if (!refs.length) return;
        const avg = refs.reduce((sum, r) => sum + cross[r] + span(r) / 2, 0) / refs.length;
        cross[key] = avg - slot / 2 + (slot - span(key)) / 2;
      });
      for (let i = 1; i < keys.length; i += 1) {
        const min = cross[keys[i - 1]] + slot + gaps.col;
        if (cross[keys[i]] < min) cross[keys[i]] = min;
      }
      for (let i = keys.length - 2; i >= 0; i -= 1) {
        const max = cross[keys[i + 1]] - slot - gaps.col;
        if (cross[keys[i]] > max) cross[keys[i]] = max;
      }
      keys.forEach((key) => { cross[key] = Math.max(MARGIN, cross[key]); });
    });
  }

  // 4. Wrap the columns into bands so the stage is used across, not just
  //    along (skipped entirely for the one-strip flow-order layouts).
  const limit = wrap ? usableCross : Infinity;
  const columns = liveLevels.map((level) => ({
    level,
    keys: order[level],
    cross: Math.max(...order[level].map((key) => span(key))),
    depth: Math.max(...order[level].map((key) => spanT[key].depth)),
  }));
  const bands = [];
  let band = [];
  let bandCross = 0;
  columns.forEach((column) => {
    if (band.length && bandCross + gaps.col + column.cross > limit) {
      bands.push({ columns: band, cross: bandCross });
      band = [];
      bandCross = 0;
    }
    band.push(column);
    bandCross += (band.length > 1 ? gaps.col : 0) + column.cross;
  });
  if (band.length) bands.push({ columns: band, cross: bandCross });
  if (bands.length === 1 && bands[0].columns.length > 1 && bands[0].cross > limit * 1.6) {
    const all = bands[0].columns;
    const split = Math.ceil(all.length / 2);
    bands.length = 0;
    [all.slice(0, split), all.slice(split)].forEach((group) => {
      bands.push({
        columns: group,
        cross: group.reduce((sum, c, i) => sum + c.cross + (i ? gaps.col : 0), 0),
      });
    });
  }

  // 5. Place: within a band every column is centred on its neighbours.
  const bandBase = wrap ? usableCross : 0;
  let origin = MARGIN;
  let bandIndex = 0;
  bands.forEach((b) => {
    const offset = bandIndex > 0 ? bandBase * bandIndex + MARGIN : 0;
    const centres = [];
    b.columns.forEach((column, index) => {
      if (!index) { centres.push(MARGIN); return; }
      const prev = b.columns[index - 1];
      centres.push(centres[index - 1] + prev.cross / 2 - column.cross / 2);
    });
    for (let pass = 0; pass < 4; pass += 1) {
      b.columns.forEach((column, index) => {
        const neighbours = [b.columns[index - 1], b.columns[index + 1]].filter(Boolean);
        if (!neighbours.length) return;
        const avg = neighbours.reduce((sum, n) => {
          const ni = b.columns.indexOf(n);
          return sum + centres[ni] + n.cross / 2;
        }, 0) / neighbours.length;
        centres[index] = avg - column.cross / 2;
      });
      for (let i = 1; i < b.columns.length; i += 1) {
        const min = centres[i - 1] + b.columns[i - 1].cross + gaps.col;
        if (centres[i] < min) centres[i] = min;
      }
      b.columns.forEach((column, index) => {
        centres[index] = Math.max(MARGIN, centres[index]);
      });
    }
    const bandDepth = Math.max(...b.columns.map((c) => c.depth));
    let cursor = origin;
    b.columns.forEach((column, index) => {
      const centre = centres[index];
      let along = cursor + bandDepth / 2 - column.depth / 2;
      column.keys.forEach((key) => {
        const s = spanT[key];
        const midAlong = along + s.depth / 2;
        const main = midAlong - s.depth / 2 + offset;
        const side = centre + (s.cross - s.depth) / 2;
        positions[key] = direction === 'tb' ? { x: side, y: main } : { x: main, y: side };
        along += s.depth + gaps.row;
      });
    });
    origin += bandDepth + gaps.row;
    bandIndex += 1;
  });

  // 6. Safety net: a node still overlapping another (an irregular column —
  //    several predecessors on different levels) steps down until free.
  const boxes = () => nodes.map((n) => {
    const s = spanT[n.key];
    const p = positions[n.key] || { x: 0, y: 0 };
    return {
      key: n.key, x: p.x, y: p.y,
      w: direction === 'tb' ? s.cross : s.depth,
      h: direction === 'tb' ? s.depth : s.cross,
    };
  });
  const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w
    && a.y < b.y + b.h && b.y < a.y + a.h;
  for (let round = 0; round < 12; round += 1) {
    const list = boxes();
    const hit = list.find((a, i) => list.slice(i + 1).some((b) => overlaps(a, b)));
    if (!hit) break;
    const step = direction === 'tb' ? gaps.row : gaps.col;
    const others = list.filter((b) => b.key !== hit.key);
    const move = (v) => others.every((b) => !overlaps(
      direction === 'tb' ? { ...hit, y: v } : { ...hit, x: v }, b));
    let next = (direction === 'tb' ? hit.y + hit.h : hit.x + hit.w) + step;
    if (direction === 'tb') {
      while (!move(next)) next += step;
      positions[hit.key].y = next;
    } else {
      while (!move(next)) next += step;
      const shift = next - hit.x;
      order[levelOf[hit.key]]?.forEach((key) => {
        if (positions[key]) positions[key].x += shift;
      });
    }
  }
  return positions;
}

// Simple layered layout — used when the graph carries no coordinates.
function layeredLayout(nodes, edges, direction) {
  const depth = depthOf(nodes, edges);
  const columns = {};
  nodes.forEach((node) => {
    const level = depth[node.key] || 0;
    (columns[level] = columns[level] || []).push(node);
  });
  const positions = {};
  Object.entries(columns).forEach(([level, group]) => {
    group.forEach((node, index) => {
      const lvl = Number(level);
      positions[node.key] = direction === 'tb'
        ? { x: index * (NODE_W + GAP_X), y: lvl * (NODE_H + GAP_Y) }
        : { x: lvl * (NODE_W + GAP_X), y: index * (NODE_H + GAP_Y) };
    });
  });
  return positions;
}

/** What the frame around cards at these positions covers. */
export function frameBox(points) {
  return {
    left: Math.min(...points.map((p) => p.x)) - FRAME.side,
    top: Math.min(...points.map((p) => p.y)) - FRAME.top,
    right: Math.max(...points.map((p) => p.x)) + NODE_W + FRAME.side,
    bottom: Math.max(...points.map((p) => p.y)) + NODE_H + FRAME.bottom,
  };
}

const overlap = (a, b) => a.left < b.right && b.left < a.right
  && a.top < b.bottom && b.top < a.bottom;

/**
 * Planned: every plan the way it was drawn — a step sits where its plan left it, one that
 * was never drawn right of the step before it. A plan that would land on another one moves
 * down, so no frame cuts through another. Flows no plan names follow underneath.
 */
export function planLayout(nodes, edges, chains) {
  const keys = new Set(nodes.map((n) => n.key));
  const positions = {};
  const taken = [];                                  // the frames placed so far
  const floor = () => Math.max(0, ...taken.map((box) => box.bottom + 12));

  chains.forEach((chain) => {
    const mine = {};
    let previous = null;
    (chain.steps || []).filter((step) => keys.has(step.flow_id)).forEach((step) => {
      const known = positions[step.flow_id] || mine[step.flow_id];
      if (known) { previous = known; return; }        // a flow two plans share is one card
      const drawn = step.position;
      if (Number.isFinite(drawn?.x) && Number.isFinite(drawn?.y)) {
        mine[step.flow_id] = { x: drawn.x, y: drawn.y };
      } else {
        mine[step.flow_id] = previous
          ? { x: previous.x + NODE_W + GAP_X, y: previous.y }
          : { x: 0, y: floor() + FRAME.top };
      }
      previous = mine[step.flow_id];
    });
    const fresh = Object.values(mine);
    if (!fresh.length) return;
    let box = frameBox(fresh);
    for (let hit = taken.find((other) => overlap(box, other)); hit;
      hit = taken.find((other) => overlap(box, other))) {
      const down = hit.bottom + 12 - box.top;
      fresh.forEach((p) => { p.y += down; });
      box = frameBox(fresh);
    }
    taken.push(box);
    Object.assign(positions, mine);
  });

  // The loose ones: beside what starts them, else in the column their arrows give them.
  const below = floor();
  const left = taken.length ? Math.min(...taken.map((box) => box.left)) + FRAME.side : 0;
  const depth = depthOf(nodes, edges);
  nodes.filter((n) => !positions[n.key]).sort((a, b) => depth[a.key] - depth[b.key])
    .forEach(({ key }) => {
      const source = positions[edges.find((e) => e.to === key && positions[e.from])?.from];
      const x = source ? source.x + NODE_W + GAP_X : left + depth[key] * (NODE_W + GAP_X);
      let y = source && source.y >= below ? source.y : below;
      const occupied = () => Object.values(positions).some((p) => Math.abs(p.x - x) < NODE_W
        && Math.abs(p.y - y) < NODE_H);
      while (occupied()) y += NODE_H + GAP_Y;
      positions[key] = { x, y };
    });
  return positions;
}

/** The side of the card at `a` that faces the card at `b` — the canvas picks the same. */
function facing(a, b) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  if (Math.abs(dx) / NODE_W > Math.abs(dy) / NODE_H) return dx >= 0 ? 'right' : 'left';
  return dy >= 0 ? 'bottom' : 'top';
}

/** An arrow of Planned: the sides it was drawn through, else the ones facing each other. */
function planArrow(edge, chains, positions) {
  const steps = chains.find((chain) => chain.id === edge.chain)?.steps || [];
  const step = steps.find((s, i) => i > 0 && s.flow_id === edge.to
    && steps[i - 1].flow_id === edge.from);
  const from = positions[edge.from];
  const to = positions[edge.to];
  if (!from || !to) return edge;
  return { ...edge, from_port: step?.from_port || facing(from, to),
           to_port: step?.to_port || facing(to, from) };
}

// Edges may store the canvas side each end connects to (the editor's ports); an
// edge saved before ports existed falls back to the side the direction implies.
const SIDE_VEC = { top: [0, -1], right: [1, 0], bottom: [0, 1], left: [-1, 0] };

function sidePoint(point, side) {
  switch (side) {
    case 'top': return { x: point.x + NODE_W / 2, y: point.y };
    case 'bottom': return { x: point.x + NODE_W / 2, y: point.y + NODE_H };
    case 'left': return { x: point.x, y: point.y + NODE_H / 2 };
    default: return { x: point.x + NODE_W, y: point.y + NODE_H / 2 };
  }
}

/** A cubic curve that leaves `a` through its side and enters `b` through its own. */
function pathBetween(a, sideA, b, sideB) {
  const [ax, ay] = SIDE_VEC[sideA] || SIDE_VEC.right;
  const [bx, by] = SIDE_VEC[sideB] || SIDE_VEC.left;
  const k = Math.max(40, Math.hypot(b.x - a.x, b.y - a.y) * 0.4);
  return `M ${a.x} ${a.y} C ${a.x + ax * k} ${a.y + ay * k}, ${b.x + bx * k} ${b.y + by * k}, ${b.x} ${b.y}`;
}

// `steps`     — node key -> step number (the order the run executes them in);
// `onRerun`   — when given, every executable node gets a "run again from here" button;
// `view`      — what `view()` of the previous mount returned, so a live refresh keeps the
//               zoom, the scroll position and the picked node.
export function mountFlowDiagram(host, { graph, nodeRuns = [], agents = [], direction, onPick,
                                        steps = {}, onRerun = null, over = false,
                                        view = null }) {
  const nodes = (graph?.nodes || []).filter(Boolean);
  const edges = (graph?.edges || []).filter(Boolean);
  if (!nodes.length) {
    host.innerHTML = '<p class="hint" style="padding:10px">This flow has no stored nodes.</p>';
    return null;
  }
  const agentsById = Object.fromEntries(agents.map((a) => [a.id, a]));
  const runsByKey = Object.fromEntries(nodeRuns.map((run) => [run.node_key, run]));
  const dir = direction || ((host.clientWidth || 700) < 780 ? 'tb' : 'lr');

  // A note is a sticky note: an edge touching one is an annotation, not a transition,
  // so it neither layers the picture nor waits for anything.
  const kinds = Object.fromEntries(nodes.map((n) => [n.key, n.kind || 'agent']));
  const isLink = (edge) => kinds[edge.from] === 'note' || kinds[edge.to] === 'note';
  const transitions = edges.filter((edge) => !isLink(edge));
  // Only the Planned network carries `chains`; a disabled plan draws nothing.
  const chains = graph?.chains ? graph.chains.filter((chain) => chain.enabled) : null;
  const positions = chains ? planLayout(nodes, transitions, chains)
    : hasPositions(nodes) ? Object.fromEntries(nodes.map((n) => [n.key, coord(n)]))
      : layeredLayout(nodes, transitions, dir);

  // Two kinds of frames: the groups a flow carries and the lines of Planned. A step whose
  // flow left the graph simply does not widen its frame.
  const frames = [
    ...(graph?.groups || []).map((group) => ({
      name: group.name, cls: '', keys: group.nodes || [],
    })),
    ...(chains || []).map((chain) => ({
      name: chain.name, cls: 'fd-chain', keys: (chain.steps || []).map((step) => step.flow_id),
    })),
  ].map((frame) => ({ ...frame, boxes: frame.keys.map((key) => positions[key]).filter(Boolean) }))
    .filter((frame) => frame.boxes.length);

  // A frame needs room above and left of its cards: move the picture rather than clip it.
  // Planned is also pulled into the corner — a plan may be drawn anywhere on the canvas.
  if (frames.length || chains) {
    const points = Object.values(positions);
    const shift = {
      x: FRAME.side + 4 - Math.min(...points.map((p) => p.x)),
      y: FRAME.top + 4 - Math.min(...points.map((p) => p.y)),
    };
    if (!chains) { shift.x = Math.max(0, shift.x); shift.y = Math.max(0, shift.y); }
    points.forEach((p) => { p.x += shift.x; p.y += shift.y; });
  }

  let maxX = 0;
  let maxY = 0;
  Object.values(positions).forEach((p) => {
    maxX = Math.max(maxX, p.x + NODE_W);
    maxY = Math.max(maxY, p.y + NODE_H);
  });
  const width = maxX + 20;
  const height = maxY + 20;

  const arrows = chains ? edges.map((edge) => planArrow(edge, chains, positions)) : edges;
  const edgeSvg = arrows.map((edge) => {
    const from = positions[edge.from];
    const to = positions[edge.to];
    if (!from || !to) return '';
    const sideA = SIDE_VEC[edge.from_port] ? edge.from_port : (dir === 'tb' ? 'bottom' : 'right');
    const sideB = SIDE_VEC[edge.to_port] ? edge.to_port : (dir === 'tb' ? 'top' : 'left');
    const a = sidePoint(from, sideA);
    const b = sidePoint(to, sideB);
    const d = pathBetween(a, sideA, b, sideB);
    const fromRun = runsByKey[edge.from];
    const toRun = runsByKey[edge.to];
    // "done" = source already succeeded; "active" = signal is currently flowing into a running target.
    const active = toRun?.status === 'running' || fromRun?.status === 'running';
    const traversed = !active && fromRun?.status === 'succeeded';
    // The arrow of a Planned line says what starts its flow — the trigger the chain
    // resolved — so the picture reads the way the schedule does.
    const label = (edge.chain || (edge.condition && edge.condition !== 'always'))
      ? (edge.condition || '') : '';
    const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    if (isLink(edge)) {                        // annotation: dashed, no direction
      return `<g class="fd-edge link">
        <path d="${d}" class="fd-edge-line"/>
      </g>`;
    }
    const edgeClass = active ? 'active' : (traversed ? 'done' : '');
    const arrowId = active ? 'fd-arrow-active' : (traversed ? 'fd-arrow-done' : 'fd-arrow');
    return `<g class="fd-edge ${edgeClass}">
      <path d="${d}" class="fd-edge-line" marker-end="url(#${arrowId})"/>
      ${label ? `<text x="${mid.x}" y="${mid.y - 6}" text-anchor="middle" class="fd-edge-label">${
        esc(label.length > 26 ? `${label.slice(0, 26)}…` : label)}</text>` : ''}
    </g>`;
  }).join('');

  // Frames around a set of nodes — the same picture the editor draws, so a run reads
  // the way the flow was built. Collapsed groups open here on purpose: the point of
  // this view is the status of every single node.
  const frameHtml = frames.map(({ name, cls, boxes }) => {
    const box = frameBox(boxes);
    return `<div class="fd-group ${cls}" style="left:${box.left}px;top:${box.top}px;width:${
      box.right - box.left}px;height:${box.bottom - box.top}px">
      <span class="fd-group-name" title="${esc(name)}">${esc(name)}</span>
    </div>`;
  }).join('');

  const RERUNNABLE = new Set(['agent', 'script', 'approval']);
  const nodeHtml = nodes.map((node) => {
    const meta = KINDS[node.kind] || KINDS.agent;
    const run = runsByKey[node.key];
    const step = steps[node.key];
    const canRerun = Boolean(onRerun) && RERUNNABLE.has(node.kind || 'agent');
    const state = node.kind === 'note' ? 'annotation' : run?.status || (over ? 'unrun' : 'pending');
    const status = NODE_STATUS[state] || NODE_STATUS.pending;
    const agent = node.agent_id ? agentsById[node.agent_id] : null;
    const subtitle = node.kind === 'agent'
      ? (agent ? `${agent.emoji || '🤖'} ${agent.name}` : 'agent')
      : node.kind === 'script' ? (node.command || 'command')
        : node.kind === 'approval' ? (node.message || 'a human approves')
          : node.kind === 'subflow' ? 'runs another flow'
            : node.kind === 'foreach' ? 'runs a flow per item'
              : node.kind === 'decision' ? (run?.outputs?.verdict ? `verdict: ${run.outputs.verdict}` : 'picks a branch')
              : node.kind === 'flow' ? (node.summary || 'scheduled flow')
                : (node.note || 'note');
    // The effort this node runs with: what its own choice gives (the agent's level
    // when it inherits), or "" = the CLI decides — nothing to wear.
    const effort = node.kind === 'agent' ? nodeEffortLevel(node, agent) : '';
    const duration = run?.started_at && run?.finished_at
      ? `${Math.max(1, Math.round((new Date(run.finished_at) - new Date(run.started_at)) / 1000))} s`
      : '';
    const p = positions[node.key];
    return `<div class="fd-node st-${esc(state)}"
        data-node="${esc(node.key)}" data-kind="${esc(node.kind || 'agent')}"
        style="left:${p.x}px;top:${p.y}px;--c:${meta.color};--st:${status.color}"
        title="${esc(status.label)}${run?.error ? ` — ${esc(String(run.error).slice(0, 160))}` : ''}">
      <div class="fd-node-head">
        <span class="fd-node-icon">${meta.icon}</span>
        ${step ? `<span class="fd-node-step" title="step ${step} of the run">${step}</span>` : ''}
        <span class="fd-node-title">${esc(node.label || node.key)}</span>
        <span class="fd-node-st">${status.icon}</span>
        ${canRerun ? `<button type="button" class="fd-rerun" data-rerun="${esc(node.key)}"
            title="Run again from this node — it and everything that depends on it">${icon('rerun', 12)}</button>` : ''}
      </div>
      <div class="fd-node-sub">${esc(subtitle.length > 32 ? `${subtitle.slice(0, 32)}…` : subtitle)}</div>
      <div class="fd-node-foot">
        <span class="fd-node-key mono">${esc(node.key)}</span>
        ${effort ? `<span class="fd-node-effort" title="Reasoning effort">${icon('bolt', 9)} ${esc(effort)}</span>` : ''}
        <span class="fd-node-status">${esc(status.label)}${duration ? ` · ${duration}` : ''}</span>
      </div>
    </div>`;
  }).join('');

  host.innerHTML = `
    <div class="fd-wrap">
    <div class="fd-stage" id="fd-stage">
      <div class="fd-scaler" id="fd-scaler">
        <div class="fd-canvas" id="fd-canvas" style="width:${width}px;height:${height}px">
          <svg class="fd-edges" width="${width}" height="${height}" xmlns="http://www.w3.org/2000/svg">
            <defs>
              <marker id="fd-arrow" viewBox="0 0 10 10" refX="9" refY="5"
                      markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--edge-arrow)"/>
              </marker>
              <marker id="fd-arrow-done" viewBox="0 0 10 10" refX="9" refY="5"
                      markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--edge-done)"/>
              </marker>
              <marker id="fd-arrow-active" viewBox="0 0 10 10" refX="9" refY="5"
                      markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--accent)"/>
              </marker>
            </defs>
            ${edgeSvg}
          </svg>
          ${frameHtml}
          ${nodeHtml}
        </div>
      </div>
    </div>
    <div class="fd-zoom">
      <button type="button" class="btn small ghost" data-zoom="out" title="Zoom out">−</button>
      <button type="button" class="btn small ghost" data-zoom="fit" title="Show the whole graph">fit</button>
      <button type="button" class="btn small ghost" data-zoom="in" title="Zoom in">+</button>
    </div>
    </div>`;

  const stage = host.querySelector('#fd-stage');
  const scaler = host.querySelector('#fd-scaler');
  const canvas = host.querySelector('#fd-canvas');
  let zoom = 1;
  let tallest = 0;              // the stage only grows while zooming: the pointer stays on it
  let touched = false;          // zoomed or scrolled by hand — worth keeping on a refresh
  const MAX_HEIGHT = 520;

  function applyZoom(next) {
    zoom = Math.min(1.6, Math.max(0.3, Number(next.toFixed(3))));
    canvas.style.transform = `scale(${zoom})`;
    canvas.style.transformOrigin = '0 0';
    scaler.style.width = `${width * zoom}px`;
    scaler.style.height = `${height * zoom}px`;
    // Zooming in grows the window (up to its limit) before it starts to scroll.
    tallest = Math.max(tallest, Math.min(MAX_HEIGHT + 36, Math.round(height * zoom) + 38));
    stage.style.height = `${tallest}px`;
    stage.classList.toggle('can-pan',
      stage.scrollWidth > stage.clientWidth || stage.scrollHeight > stage.clientHeight);
  }

  /** Zooms so that the point under (`x`, `y`) of the stage stays where it is. */
  function zoomAt(next, x, y) {
    const px = (stage.scrollLeft + x) / zoom;
    const py = (stage.scrollTop + y) / zoom;
    applyZoom(next);
    stage.scrollLeft = px * zoom - x;
    stage.scrollTop = py * zoom - y;
    touched = true;
  }

  function fit() {
    const available = (stage.clientWidth || 800) - 12;
    const scale = Math.min(1, available / width, MAX_HEIGHT / height);
    // The stage height follows the graph — a single row of nodes does not need 380 px of
    // emptiness, and a large graph scrolls anyway.
    tallest = 0;
    applyZoom(scale);
    touched = false;
  }

  host.querySelectorAll('[data-zoom]').forEach((btn) => {
    btn.onclick = () => {
      const kind = btn.dataset.zoom;
      if (kind === 'fit') fit();
      else {
        zoomAt(zoom + (kind === 'in' ? 0.15 : -0.15),
               stage.clientWidth / 2, stage.clientHeight / 2);
      }
    };
  });

  stage.addEventListener('wheel', (event) => {
    const pinch = event.ctrlKey || event.metaKey;       // also what a trackpad pinch sends
    // A sideways swipe keeps its native meaning: moving along a wide graph.
    if (!pinch && Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
    event.preventDefault();
    const delta = event.deltaY * (event.deltaMode === 1 ? 33 : 1);     // lines → pixels
    const box = stage.getBoundingClientRect();
    // A wheel notch is about 100 px (≈ 10 %, as in the editor); a pinch sends small steps.
    zoomAt(zoom * Math.exp(-Math.max(-100, Math.min(100, delta)) * (pinch ? 0.002 : 0.001)),
           event.clientX - box.left, event.clientY - box.top);
  }, { passive: false });
  stage.addEventListener('scroll', () => { touched = true; });

  // Drag to pan (a mouse or a pen — a finger already scrolls natively). The pointer is
  // captured only once it really moves, so a plain click still reaches the node.
  let pan = null;
  let panned = false;
  stage.addEventListener('pointerdown', (event) => {
    panned = false;
    if (event.button !== 0 || event.pointerType === 'touch'
        || !stage.classList.contains('can-pan') || event.target.closest('.fd-rerun')) return;
    pan = { x: event.clientX, y: event.clientY, left: stage.scrollLeft, top: stage.scrollTop };
  });
  stage.addEventListener('pointermove', (event) => {
    if (!pan || !(event.buttons & 1)) { pan = null; return; }
    const dx = event.clientX - pan.x;
    const dy = event.clientY - pan.y;
    if (!panned) {
      if (Math.hypot(dx, dy) < 4) return;
      panned = true;
      stage.setPointerCapture(event.pointerId);
      stage.classList.add('panning');
    }
    stage.scrollLeft = pan.left - dx;
    stage.scrollTop = pan.top - dy;
  });
  const endPan = () => { pan = null; stage.classList.remove('panning'); };
  stage.addEventListener('pointerup', endPan);
  stage.addEventListener('pointercancel', endPan);
  stage.addEventListener('click', (event) => {
    if (panned) event.stopPropagation();               // the end of a drag is not a pick
    panned = false;
  }, true);

  const nodeEls = [...host.querySelectorAll('.fd-node')];
  const pick = (key) => {
    const el = nodeEls.find((other) => other.dataset.node === key);
    if (!el) return;
    nodeEls.forEach((other) => other.classList.remove('picked'));
    el.classList.add('picked');
  };
  nodeEls.forEach((el) => {
    el.onclick = () => {
      pick(el.dataset.node);
      onPick?.(el.dataset.node);
    };
  });

  host.querySelectorAll('[data-rerun]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();          // a rerun is not a "pick"
      btn.blur();
      onRerun?.(btn.dataset.rerun);
    };
  });

  fit();
  if (view?.zoom) {
    applyZoom(view.zoom);
    stage.scrollLeft = view.left;
    stage.scrollTop = view.top;
    touched = true;
  }
  if (view?.picked) pick(view.picked);
  return {
    fit,
    applyZoom,
    pick,
    view: () => ({
      zoom: touched ? zoom : null,
      left: stage.scrollLeft,
      top: stage.scrollTop,
      picked: nodeEls.find((el) => el.classList.contains('picked'))?.dataset.node || null,
    }),
  };
}
