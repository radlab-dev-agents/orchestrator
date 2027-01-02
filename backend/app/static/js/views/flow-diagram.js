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

export const NODE_W = 210;
export const NODE_H = 78;                 // the height of `.fd-node` — arrows and frames count on it
const GAP_X = 84;
const GAP_Y = 34;
// What a frame (a group, a plan) takes around its cards; its name sits in the top strip.
const FRAME = { side: 16, top: 28, bottom: 14 };

const KINDS = {
  agent: { icon: icon('agent', 14), color: 'var(--kind-agent)', label: 'Agent' },
  approval: { icon: icon('approval', 14), color: 'var(--kind-approval)', label: 'Approval' },
  script: { icon: icon('script', 14), color: 'var(--kind-script)', label: 'Script' },
  subflow: { icon: icon('subflow', 14), color: 'var(--kind-subflow)', label: 'Another flow' },
  foreach: { icon: icon('repeat', 14), color: 'var(--kind-foreach)', label: 'Repeat for each' },
  note: { icon: icon('note', 14), color: 'var(--kind-note)', label: 'Note' },
  decision: { icon: icon('decision', 14), color: 'var(--kind-decision)', label: 'Decision' },
  pull_request: { icon: icon('pull', 14), color: 'var(--kind-pull)', label: 'Pull request' },
  flow: { icon: icon('flow', 14), color: 'var(--kind-flow)', label: 'Flow' },
};

/** The words an arrow wears for the two conditions everybody uses; the rest is as typed. */
export const conditionText = (condition) => (
  { on_success: 'if done', on_failure: 'if failed' }[condition] || condition || '');

export const NODE_STATUS = {
  pending: { icon: icon('clock', 12), color: 'var(--st-pending)', label: 'queued' },
  queued: { icon: icon('clock', 12), color: 'var(--st-pending)', label: 'queued' },
  running: { icon: icon('runs', 12), color: 'var(--st-running)', label: 'running' },
  waiting: { icon: icon('approval', 12), color: 'var(--st-waiting)', label: 'needs approval' },
  succeeded: { icon: icon('check', 12), color: 'var(--st-succeeded)', label: 'done' },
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

// One-shot handoff from a run-preview double-click to the flow editor: the
// run view stores {flow_id, node_key, agent_id, ts} here and the editor
// consumes (and removes) it once its canvas is drawn.
export const FLOW_HIGHLIGHT_KEY = 'orch_flow_highlight';

/**
 * The node a run-preview double-click landed on, in the (possibly since
 * edited) flow it opens: the exact node key wins — the same agent can sit on
 * several nodes — and only when the key is gone does the agent_id find the
 * first node that still carries that agent. Returns null when neither
 * matches, so the caller can tell the user instead of highlighting nothing.
 */
export function findAgentNode(nodes, { key = null, agent_id = null } = {}) {
  const list = (nodes || []).filter(Boolean);
  if (key) {
    const exact = list.find((node) => node.key === key);
    if (exact) return exact;
  }
  if (agent_id) return list.find((node) => node.agent_id === agent_id) || null;
  return null;
}

/**
 * Where a double-click on a diagram node should go in a view whose nodes are
 * flows (the Planned network): the node's latest run when one exists, else
 * the flow itself — a flow that has not run yet has nothing to preview.
 * Returns `{ kind: 'run' | 'flow', id }`, or null when the key names no node
 * (or carries no valid run id and no flow), so the caller can show a hint
 * instead of navigating nowhere.
 */
export function nodeDoublePickTarget(nodes, nodeRuns, key) {
  const node = (nodes || []).filter(Boolean).find((entry) => entry.key === key);
  if (!node) return null;
  const run = (nodeRuns || []).find((entry) => entry.node_key === key);
  return run?.run_id ? { kind: 'run', id: run.run_id } : { kind: 'flow', id: node.key };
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
 * Layered layout of a flow graph — the pure core behind the canvas layouts
 * and the Draft-flow save. Layers follow the longest path from the starts;
 * an edge that skips layers keeps a thin dummy lane in each skipped layer,
 * and barycentre/median sweeps over the real and dummy lanes together
 * untwist crossings while keeping branches in their drawn order. `direction`
 * is the flow axis: 'lr' lays the layers left-to-right, 'tb' top-to-bottom.
 * `bands` folds the layers into serpentine bands (0 = one strip from the
 * first step to the last); 'auto' picks the count whose drawing best matches
 * `paneAspect` (pane width/height), so the wrapped layout fills its pane.
 * `centred` keeps a fork's branches around the step they leave.
 * `spanOf(key)` supplies each node's {main, cross} size along/across the
 * flow axis (a label-based estimate by default). Returns {key: {x, y}}
 * top-left corners.
 */
export function layoutFlowGraph(nodes, edges, { direction = 'lr', bands = 0,
                                               paneAspect = 1.6,
                                               gapMain = 78, gapCross = 26, centred = false,
                                               spanOf = null } = {}) {
  const positions = {};
  if (!nodes?.length) return positions;
  const byKey = Object.fromEntries(nodes.map((n) => [n.key, n]));
  const mainIsX = direction !== 'tb';
  const MARGIN = 40;
  const GAP_MAIN = gapMain;       // between layer columns, along the flow
  const GAP_CROSS = gapCross;      // between neighbours stacked across it
  const DUMMY_CROSS = 20;    // the lane a long edge keeps inside a layer it crosses
  const BAND_GAP = 96;       // between wrapped bands

  const spanDefault = (key) => {
    const lines = String(byKey[key]?.label || key || '').split('\n').length;
    const h = Math.max(NODE_H, 40 + lines * 16);
    return mainIsX ? { main: NODE_W, cross: h } : { main: h, cross: NODE_W };
  };
  const spanCache = {};
  const spanOfKey = (key) => spanCache[key] ??= (spanOf?.(key) || spanDefault(key));

  // Flow edges only: a link to a note carries no execution and must not stretch
  // the layering, and a self-loop has no layers to span.
  const flowEdges = (edges || []).filter((e) => byKey[e.from] && byKey[e.to]
    && e.from !== e.to && byKey[e.from].kind !== 'note' && byKey[e.to].kind !== 'note');

  const levelOf = depthOf(nodes, flowEdges);
  const layerCount = Math.max(1, ...Object.values(levelOf).map((v) => (v || 0) + 1));

  // Items are the real nodes plus a dummy per layer an edge skips over. The
  // dummy keeps a lane in the skipped layer, so ordering and spacing leave
  // the long edge a corridor instead of running it through the nodes there.
  const items = [];
  const itemOf = {};
  const newItem = (key) => {
    const span = key ? spanOfKey(key) : { main: 0, cross: DUMMY_CROSS };
    const item = { key, id: key ?? `dummy-${items.length}`, main: span.main,
                   cross: span.cross, preds: [], succs: [] };
    items.push(item);
    return item;
  };
  const layers = Array.from({ length: layerCount }, () => []);
  for (const n of nodes) {
    const item = newItem(n.key);
    itemOf[n.key] = item;
    layers[levelOf[n.key] || 0].push(item);
  }
  const link = (a, b) => { a.succs.push(b); b.preds.push(a); };
  for (const e of flowEdges) {
    let prev = itemOf[e.from];
    for (let l = (levelOf[e.from] || 0) + 1; l < (levelOf[e.to] || 0); l++) {
      const dummy = newItem(null);
      layers[l].push(dummy);
      link(prev, dummy);
      prev = dummy;
    }
    link(prev, itemOf[e.to]);
  }

  const indexOf = new Map();
  const reindex = () => layers.forEach((layer) => layer.forEach((it, i) => indexOf.set(it, i)));
  const median = (vals) => {
    const sorted = [...vals].sort((a, b) => a - b);
    const mid = sorted.length >> 1;
    return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  };
  const crossings = () => {
    let total = 0;
    for (let l = 1; l < layers.length; l++) {
      const seq = [];
      for (const it of layers[l]) for (const p of it.preds) seq.push(indexOf.get(p));
      for (let i = 0; i < seq.length; i++) {
        for (let j = i + 1; j < seq.length; j++) if (seq[i] > seq[j]) total++;
      }
    }
    return total;
  };
  const snapshot = () => layers.map((layer) => layer.map((it) => it.id));
  const byId = Object.fromEntries(items.map((it) => [it.id, it]));
  const restore = (saved) => saved.forEach((ids, l) => { layers[l] = ids.map((id) => byId[id]); });

  // Barycentre/median sweeps, both ways round: a layer settles by where its
  // neighbours stand, which keeps branches together and edges untwisted.
  function sweep(down, useMedian) {
    reindex();
    const order = layers.map((_, i) => i);
    if (!down) order.reverse();
    for (const li of order) {
      if (down && li === 0) continue;
      if (!down && li === layers.length - 1) continue;
      const keyOf = (it) => {
        const ns = down ? it.preds : it.succs;
        if (!ns.length) return indexOf.get(it);
        const vals = ns.map((n2) => indexOf.get(n2));
        return useMedian ? median(vals)
          : vals.reduce((a, b) => a + b, 0) / vals.length;
      };
      layers[li].sort((a, b) => keyOf(a) - keyOf(b));
      reindex();
    }
  }
  reindex();
  let bestCrossings = crossings();
  let bestOrder = snapshot();
  for (let round = 0; round < 4 && bestCrossings; round++) {
    sweep(true, false); sweep(false, false); sweep(true, true); sweep(false, true);
    reindex();
    const c = crossings();
    if (c < bestCrossings) { bestCrossings = c; bestOrder = snapshot(); }
  }
  restore(bestOrder);
  reindex();

  const layerMain = (layer) => layer.reduce((m, it) => Math.max(m, it.main), 0);
  const layerCrossStack = (layer) => layer.length
    ? layer.reduce((s, it) => s + it.cross, 0) + GAP_CROSS * (layer.length - 1) : 0;

  // Coordinates for one band: columns along the flow, lanes stacked across
  // it, then every lane pulled toward its neighbours' middle (re-stacked so
  // lanes never overlap) — long edges run down their reserved corridor.
  function bandCoords(bandLayers) {
    const place = new Map();
    const layerMainStart = [];
    const layerMainSize = [];
    let mainCursor = 0;
    for (const layer of bandLayers) {
      const size = layerMain(layer);
      layerMainStart.push(mainCursor);
      layerMainSize.push(size);
      mainCursor += size + GAP_MAIN;
    }
    const totalMain = bandLayers.length ? mainCursor - GAP_MAIN : 0;

    const center = new Map();
    const layerCrossSize = bandLayers.map((layer) => {
      let y = 0;
      for (const it of layer) { center.set(it, y + it.cross / 2); y += it.cross + GAP_CROSS; }
      return layer.length ? y - GAP_CROSS : 0;
    });
    const widest = Math.max(0, ...layerCrossSize);
    bandLayers.forEach((layer, li) => {
      const shift = (widest - layerCrossSize[li]) / 2;
      if (shift) for (const it of layer) center.set(it, center.get(it) + shift);
    });
    for (let pass = 0; pass < 3; pass++) {
      const order = bandLayers.map((_, i) => i);
      if (pass % 2) order.reverse();
      for (const li of order) {
        const layer = bandLayers[li];
        const desired = layer.map((it) => {
          const ns = [...it.preds, ...it.succs].filter((n2) => center.has(n2));
          return ns.length ? median(ns.map((n2) => center.get(n2))) : center.get(it);
        });
        let bottom = null;
        layer.forEach((it, i) => {
          let c = desired[i];
          if (bottom !== null) c = Math.max(c, bottom + GAP_CROSS + it.cross / 2);
          center.set(it, c);
          bottom = c + it.cross / 2;
        });
        // Stacking only ever pushes one way: take the average push back.
        const push = centred ? layer.reduce((sum, it, i) => sum + center.get(it) - desired[i], 0)
          / Math.max(1, layer.length) : 0;
        if (push) layer.forEach((it) => center.set(it, center.get(it) - push));
      }
    }
    let minEdge = Infinity;
    let maxEdge = -Infinity;
    for (const it of bandLayers.flat()) {
      minEdge = Math.min(minEdge, center.get(it) - it.cross / 2);
      maxEdge = Math.max(maxEdge, center.get(it) + it.cross / 2);
    }
    const shift = minEdge === Infinity ? 0 : -minEdge;
    const totalCross = maxEdge === -Infinity ? 0 : maxEdge + shift;
    bandLayers.forEach((layer, li) => {
      for (const it of layer) {
        place.set(it, {
          main: layerMainStart[li] + (layerMainSize[li] - it.main) / 2,
          cross: center.get(it) + shift - it.cross / 2,
        });
      }
    });
    return { place, mainSize: totalMain, crossSize: totalCross };
  }

  // Fold the layers into bands: consecutive layers side by side, the next
  // band under them (serpentine — flipped, so the flow drops straight from
  // one band's end into the next band's start). 'auto' tries every count
  // and keeps the drawing closest to the pane's shape.
  function partition(count) {
    const per = Math.max(1, Math.ceil(layers.length / count));
    const groups = [];
    for (let i = 0; i < layers.length; i += per) groups.push(layers.slice(i, i + per));
    return groups;
  }
  function chooseBands() {
    if (!bands) return [layers];
    if (typeof bands === 'number') return partition(Math.min(Math.max(1, bands), layers.length));
    let bestB = 1;
    let bestScore = Infinity;
    for (let count = 1; count <= Math.min(layers.length, 12); count++) {
      const groups = partition(count);
      const totalMain = Math.max(0, ...groups.map((g) => g.reduce((s, l) => s + layerMain(l), 0)
        + GAP_MAIN * Math.max(0, g.length - 1)));
      const totalCross = groups.reduce((s, g) => s + Math.max(0, ...g.map(layerCrossStack)), 0)
        + BAND_GAP * (groups.length - 1);
      const aspect = mainIsX ? totalMain / Math.max(1, totalCross)
                             : totalCross / Math.max(1, totalMain);
      const score = Math.abs(Math.log(aspect / Math.max(0.05, paneAspect || 1.6)))
        + (groups.length - 1) * 0.02;
      if (score < bestScore) { bestScore = score; bestB = count; }
    }
    return partition(bestB);
  }

  let crossCursor = 0;
  chooseBands().forEach((bandLayers, bi) => {
    const { place, mainSize, crossSize } = bandCoords(bandLayers);
    const flip = bi % 2 === 1;
    for (const [it, p] of place) {
      if (!it.key) continue;
      const main = flip ? mainSize - p.main - it.main : p.main;
      const cross = crossCursor + p.cross;
      positions[it.key] = mainIsX
        ? { x: MARGIN + main, y: MARGIN + cross }
        : { x: MARGIN + cross, y: MARGIN + main };
    }
    crossCursor += crossSize + BAND_GAP;
  });
  return positions;
}

/**
 * The organic layout — "Tidy up": nodes are taken in flow order (a
 * depth-first walk, so branches stay neighbours and a repair loop's back
 * edge simply joins the walk), seeded several ways — serpentine grids
 * matched to the pane and the layered layout — then each seed is relaxed
 * like a physical model: connected nodes attract, all nodes repel and may
 * never overlap, everything stays in the pane. The seed whose drawing
 * crosses its edges least (then draws them shortest) wins — the
 * hand-arranged look, without arranging by hand. Returns {key: {x, y}}
 * top-left corners inside a paneW×paneH area.
 */
export function organicLayoutGraph(nodes, edges, { paneW = 1200, paneH = 800,
                                                spanOf = null } = {}) {
  const positions = {};
  if (!nodes?.length) return positions;
  const byKey = Object.fromEntries(nodes.map((n) => [n.key, n]));
  const MARGIN = 40;
  const sizeDefault = (key) => {
    const lines = String(byKey[key]?.label || key || '').split('\n').length;
    return { w: NODE_W, h: Math.max(NODE_H, 40 + lines * 16) };
  };
  const sizeOf = (key) => spanOf?.(key) || sizeDefault(key);
  const flowEdges = (edges || []).filter((e) => byKey[e.from] && byKey[e.to]
    && e.from !== e.to && byKey[e.from].kind !== 'note' && byKey[e.to].kind !== 'note');

  // Flow order: depth-first from the starts — a back edge (the repair loop)
  // is just an edge the walk has already finished with, never a dead end.
  const succsOf = new Map(nodes.map((n) => [n.key, []]));
  flowEdges.forEach((e) => succsOf.get(e.from).push(e.to));
  const state = new Map();
  const order = [];
  const visit = (key) => {
    state.set(key, 1);
    for (const to of succsOf.get(key)) if (!state.has(to)) visit(to);
    state.set(key, 2);
    order.push(key);
  };
  const hasPred = new Set(flowEdges.map((e) => e.to));
  [...nodes.filter((n) => !hasPred.has(n.key)), ...nodes]
    .forEach((n) => { if (!state.has(n.key)) visit(n.key); });
  order.reverse();

  const n = nodes.length;
  const items = nodes.map((node) => ({ key: node.key, ...sizeOf(node.key), x: 0, y: 0 }));
  const itemOf = Object.fromEntries(items.map((it) => [it.key, it]));
  const edgesIdx = flowEdges.map((e) => [itemOf[e.from], itemOf[e.to]]);
  const disp = new Map(items.map((it) => [it, { x: 0, y: 0 }]));

  const resolveOverlaps = (gap = 12) => {
    for (let i = 0; i < items.length; i++) {
      for (let j = i + 1; j < items.length; j++) {
        const a = items[i], b = items[j];
        const ox = (a.w + b.w) / 2 + gap - Math.abs(a.x - b.x);
        const oy = (a.h + b.h) / 2 + gap - Math.abs(a.y - b.y);
        if (ox <= 0 || oy <= 0) continue;
        if (ox < oy) {
          const push = ox / 2 + 0.5, s = a.x <= b.x ? -1 : 1;
          a.x += s * push; b.x -= s * push;
        } else {
          const push = oy / 2 + 0.5, s = a.y <= b.y ? -1 : 1;
          a.y += s * push; b.y -= s * push;
        }
      }
    }
  };
  const clampToPane = () => {
    for (const it of items) {
      it.x = Math.min(Math.max(it.x, MARGIN + it.w / 2),
        Math.max(MARGIN + it.w / 2, paneW - MARGIN - it.w / 2));
      it.y = Math.min(Math.max(it.y, MARGIN + it.h / 2),
        Math.max(MARGIN + it.h / 2, paneH - MARGIN - it.h / 2));
    }
  };

  // Seeds — where a relaxation starts from. The serpentines put the flow
  // order on a grid matched to the pane (across, or down the columns); the
  // layered seed starts from the columns and lets the forces unfold loops.
  const colsAuto = Math.max(1, Math.round(Math.sqrt(n * paneW / Math.max(1, paneH))));
  function seedSerpentine(cols) {
    const rows = Math.ceil(n / cols);
    order.forEach((key, i) => {
      const r = Math.floor(i / cols);
      let c = i % cols;
      if (r % 2) c = cols - 1 - c;
      const it = itemOf[key];
      it.x = ((c + 0.5) * paneW) / cols;
      it.y = ((r + 0.5) * paneH) / rows;
    });
  }
  function seedSerpentineDown() {
    const rows = Math.max(1, Math.round(Math.sqrt(n * paneH / Math.max(1, paneW))));
    const cols = Math.ceil(n / rows);
    order.forEach((key, i) => {
      const c = Math.floor(i / rows);
      let r = i % rows;
      if (c % 2) r = rows - 1 - r;
      const it = itemOf[key];
      it.x = ((c + 0.5) * paneW) / cols;
      it.y = ((r + 0.5) * paneH) / rows;
    });
  }
  function seedLayered() {
    const placed = layoutFlowGraph(nodes, flowEdges, {
      direction: 'lr', bands: 'auto', paneAspect: paneW / Math.max(1, paneH),
      spanOf: (key) => ({ main: itemOf[key].w, cross: itemOf[key].h }),
    });
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const it of items) {
      const p = placed[it.key] || { x: 0, y: 0 };
      it.x = p.x + it.w / 2; it.y = p.y + it.h / 2;
      minX = Math.min(minX, p.x); minY = Math.min(minY, p.y);
      maxX = Math.max(maxX, p.x + it.w); maxY = Math.max(maxY, p.y + it.h);
    }
    const scale = Math.min((paneW - 2 * MARGIN) / Math.max(1, maxX - minX),
                           (paneH - 2 * MARGIN) / Math.max(1, maxY - minY));
    for (const it of items) {
      it.x = MARGIN + (it.x - it.w / 2 - minX) * scale + it.w / 2;
      it.y = MARGIN + (it.y - it.h / 2 - minY) * scale + it.h / 2;
    }
    resolveOverlaps();
    clampToPane();
  }

  // Relax one seed: springs along the edges, repulsion between every pair,
  // the temperature easing off so the drawing settles instead of boiling.
  function relax() {
    const pitch = Math.sqrt((paneW * paneH) / n);
    const k = pitch * 0.9;
    const iterations = n <= 30 ? 300 : n <= 80 ? 200 : 140;
    for (let iter = 0; iter < iterations; iter++) {
      const temp = pitch * (0.55 * (1 - iter / iterations) + 0.03);
      for (const d of disp.values()) { d.x = 0; d.y = 0; }
      for (let i = 0; i < items.length; i++) {
        for (let j = i + 1; j < items.length; j++) {
          const a = items[i], b = items[j];
          let dx = a.x - b.x, dy = a.y - b.y;
          let dist = Math.hypot(dx, dy);
          if (dist < 0.01) { dx = 0.01 * (i - j + 1); dy = 0.01; dist = Math.hypot(dx, dy); }
          const f = (k * k) / dist;
          const fx = (dx / dist) * f, fy = (dy / dist) * f;
          const da = disp.get(a), db = disp.get(b);
          da.x += fx; da.y += fy; db.x -= fx; db.y -= fy;
        }
      }
      for (const [a, b] of edgesIdx) {
        const dx = a.x - b.x, dy = a.y - b.y;
        const dist = Math.max(0.01, Math.hypot(dx, dy));
        const f = (dist * dist) / k;
        const fx = (dx / dist) * f, fy = (dy / dist) * f;
        const da = disp.get(a), db = disp.get(b);
        da.x -= fx; da.y -= fy; db.x += fx; db.y += fy;
      }
      for (const it of items) {
        const d = disp.get(it);
        const len = Math.hypot(d.x, d.y);
        if (!len) continue;
        const step = Math.min(len, temp);
        it.x += (d.x / len) * step;
        it.y += (d.y / len) * step;
      }
      resolveOverlaps();
      clampToPane();
    }
    for (let pass = 0; pass < 40; pass++) { resolveOverlaps(10); clampToPane(); }
  }

  // Fit the relaxed drawing into the pane with margins, centred.
  function normalize() {
    const pos = {};
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const it of items) {
      minX = Math.min(minX, it.x - it.w / 2); maxX = Math.max(maxX, it.x + it.w / 2);
      minY = Math.min(minY, it.y - it.h / 2); maxY = Math.max(maxY, it.y + it.h / 2);
    }
    const bw = Math.max(1, maxX - minX), bh = Math.max(1, maxY - minY);
    const scale = Math.min(2.5, (paneW - 2 * MARGIN) / bw, (paneH - 2 * MARGIN) / bh);
    const offX = (paneW - bw * scale) / 2, offY = (paneH - bh * scale) / 2;
    for (const it of items) {
      pos[it.key] = {
        x: offX + (it.x - it.w / 2 - minX) * scale,
        y: offY + (it.y - it.h / 2 - minY) * scale,
      };
    }
    // A last separation pass in pane space (scaling never shrinks the gaps,
    // but the clamp above may have nudged a pair together).
    for (let pass = 0; pass < 30; pass++) {
      let moved = false;
      for (let i = 0; i < items.length; i++) {
        for (let j = i + 1; j < items.length; j++) {
          const a = items[i], b = items[j];
          const pa = pos[a.key], pb = pos[b.key];
          const ox = Math.min(pa.x + a.w, pb.x + b.w) - Math.max(pa.x, pb.x) + 8;
          const oy = Math.min(pa.y + a.h, pb.y + b.h) - Math.max(pa.y, pb.y) + 8;
          if (ox <= 0 || oy <= 0) continue;
          moved = true;
          if (ox < oy) {
            const push = ox / 2 + 0.5, s = pa.x <= pb.x ? -1 : 1;
            pa.x += s * push; pb.x -= s * push;
          } else {
            const push = oy / 2 + 0.5, s = pa.y <= pb.y ? -1 : 1;
            pa.y += s * push; pb.y -= s * push;
          }
        }
      }
      if (!moved) break;
    }
    return pos;
  }

  // Score a drawing: crossings of the centre lines first, then total edge
  // length — a tangled seed loses to a clean one every time.
  function score(pos) {
    const ctr = (key) => ({ x: pos[key].x + itemOf[key].w / 2,
                            y: pos[key].y + itemOf[key].h / 2 });
    const hit = (a, b, c, d) => {
      const den = (b.x - a.x) * (d.y - c.y) - (b.y - a.y) * (d.x - c.x);
      if (Math.abs(den) < 1e-9) return false;
      const t = ((c.x - a.x) * (d.y - c.y) - (c.y - a.y) * (d.x - c.x)) / den;
      const u = ((c.x - a.x) * (b.y - a.y) - (c.y - a.y) * (b.x - a.x)) / den;
      return t > 0.04 && t < 0.96 && u > 0.04 && u < 0.96;
    };
    let crossings = 0, length = 0;
    for (let i = 0; i < flowEdges.length; i++) {
      const a = ctr(flowEdges[i].from), b = ctr(flowEdges[i].to);
      length += Math.hypot(b.x - a.x, b.y - a.y);
      for (let j = i + 1; j < flowEdges.length; j++) {
        const e1 = flowEdges[i], e2 = flowEdges[j];
        if (e1.from === e2.from || e1.from === e2.to
          || e1.to === e2.from || e1.to === e2.to) continue;
        if (hit(a, b, ctr(e2.from), ctr(e2.to))) crossings++;
      }
    }
    return crossings * 10000000 + length;
  }

  // Final untangle — crossings are the hard constraint, not a preference:
  // while any node still takes part in a crossing, it tries the middle of
  // its neighbours (and their centroid); the drawing is re-separated and
  // re-scored each time, and only a strictly better score — fewer
  // crossings first, then shorter edges — is ever kept.
  function polish(pos) {
    if (n > 60 || score(pos) < 10000000) return pos;
    const neighboursOf = new Map(items.map((it) => [it.key, new Set()]));
    for (const e of flowEdges) {
      neighboursOf.get(e.from).add(e.to);
      neighboursOf.get(e.to).add(e.from);
    }
    const separate = (p) => {
      for (let pass = 0; pass < 30; pass++) {
        let moved = false;
        for (let i = 0; i < items.length; i++) {
          for (let j = i + 1; j < items.length; j++) {
            const a = items[i], b = items[j];
            const pa = p[a.key], pb = p[b.key];
            const ox = Math.min(pa.x + a.w, pb.x + b.w) - Math.max(pa.x, pb.x) + 8;
            const oy = Math.min(pa.y + a.h, pb.y + b.h) - Math.max(pa.y, pb.y) + 8;
            if (ox <= 0 || oy <= 0) continue;
            moved = true;
            if (ox < oy) {
              const push = ox / 2 + 0.5, s = pa.x <= pb.x ? -1 : 1;
              pa.x += s * push; pb.x -= s * push;
            } else {
              const push = oy / 2 + 0.5, s = pa.y <= pb.y ? -1 : 1;
              pa.y += s * push; pb.y -= s * push;
            }
          }
        }
        if (!moved) break;
      }
    };
    const clampPos = (p) => {
      for (const it of items) {
        p[it.key].x = Math.min(Math.max(p[it.key].x, MARGIN),
          Math.max(MARGIN, paneW - MARGIN - it.w));
        p[it.key].y = Math.min(Math.max(p[it.key].y, MARGIN),
          Math.max(MARGIN, paneH - MARGIN - it.h));
      }
    };
    const median = (vals) => {
      const s = [...vals].sort((a, b) => a - b);
      const m = s.length >> 1;
      return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
    };
    let bestScore = score(pos);
    for (let round = 0; round < 3; round++) {
      let improved = false;
      for (const it of items) {
        const ns = [...neighboursOf.get(it.key)];
        if (!ns.length) continue;
        const ctrs = ns.map((k) => ({ x: pos[k].x + itemOf[k].w / 2,
                                      y: pos[k].y + itemOf[k].h / 2 }));
        const mean = (get) => ctrs.reduce((s, c) => s + get(c), 0) / ctrs.length;
        const candidates = [
          { x: median(ctrs.map((c) => c.x)) - it.w / 2,
            y: median(ctrs.map((c) => c.y)) - it.h / 2 },
          { x: mean((c) => c.x) - it.w / 2, y: mean((c) => c.y) - it.h / 2 },
        ];
        for (const cand of candidates) {
          const trial = Object.fromEntries(
            Object.entries(pos).map(([k, p]) => [k, { ...p }]));
          trial[it.key] = { x: cand.x, y: cand.y };
          clampPos(trial);
          separate(trial);
          clampPos(trial);
          const sc = score(trial);
          if (sc < bestScore) {
            bestScore = sc;
            for (const k of Object.keys(pos)) pos[k] = trial[k];
            improved = true;
            if (bestScore < 10000000) return pos;
          }
        }
      }
      if (!improved) break;
    }
    return pos;
  }

  const seeds = n <= 45
    ? [() => seedSerpentine(colsAuto), () => seedSerpentine(Math.max(1, colsAuto - 1)),
       seedSerpentineDown, seedLayered]
    : n <= 90
      ? [() => seedSerpentine(colsAuto), seedSerpentineDown, seedLayered]
      : [() => seedSerpentine(colsAuto), seedLayered];
  let best = null;
  let bestScore = Infinity;
  for (const seed of seeds) {
    seed();
    relax();
    const pos = normalize();
    const sc = score(pos);
    if (sc < bestScore) { bestScore = sc; best = pos; }
  }
  return best ? polish(best) : positions;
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
// edge saved without them leaves through the side that faces the other card.
const SIDE_VEC = { top: [0, -1], right: [1, 0], bottom: [0, 1], left: [-1, 0] };

function sidePoint(point, side, off = 0) {
  switch (side) {
    case 'top': return { x: point.x + NODE_W / 2 + off, y: point.y };
    case 'bottom': return { x: point.x + NODE_W / 2 + off, y: point.y + NODE_H };
    case 'left': return { x: point.x, y: point.y + NODE_H / 2 + off };
    default: return { x: point.x + NODE_W, y: point.y + NODE_H / 2 + off };
  }
}

/**
 * The cubic curve of an arrow that leaves `a` through its side and enters `b` through its
 * own, as four points. The editor and this picture share it, so both draw the same arrow.
 */
export function curveBetween(a, sideA, b, sideB) {
  const [ax, ay] = SIDE_VEC[sideA] || SIDE_VEC.right;
  const [bx, by] = SIDE_VEC[sideB] || SIDE_VEC.left;
  // Handles long enough for a gentle S, short enough that a long edge
  // never loops far out of its corridor.
  const k = Math.min(90, Math.max(36, Math.hypot(b.x - a.x, b.y - a.y) * 0.35));
  return [a, { x: a.x + ax * k, y: a.y + ay * k }, { x: b.x + bx * k, y: b.y + by * k }, b];
}

/** The point at `t` (0 = the start, 1 = the end) of a curve. */
export function curvePoint([a, c, d, b], t) {
  const u = 1 - t;
  const at = (axis) => u * u * u * a[axis] + 3 * u * u * t * c[axis]
    + 3 * u * t * t * d[axis] + t * t * t * b[axis];
  return { x: at('x'), y: at('y') };
}

/**
 * The steps so many arrows run into (an "escalate" step every failure leads to) that
 * these arrows would drown the rest of the picture — they are drawn fainter.
 */
export function crowdedSteps(edges) {
  const count = new Map();
  edges.forEach((edge) => count.set(edge.to, (count.get(edge.to) || 0) + 1));
  return new Set([...count].filter(([, arrows]) => arrows >= 6).map(([key]) => key));
}

/** A curve as the `d` of an SVG path. */
export const curvePath = ([a, c, d, b]) => (
  `M ${a.x} ${a.y} C ${c.x} ${c.y}, ${d.x} ${d.y}, ${b.x} ${b.y}`);

/**
 * Arrows sharing a side of a card fan out along it, ordered by where their other ends
 * stand, so they draw as fingers and not as a knot. `ends` lists what each arrow does
 * (null = not drawn): `{ from, to, sideA, sideB }`; `boxOf(key)` gives a card's
 * `{ x, y, w, h }`. Returns `${index}:from|to` → offset along the side.
 */
export function fanOut(ends, boxOf) {
  const sides = new Map();
  const add = (key, side, other, tag) => {
    const id = `${side}|${key}`;
    if (!sides.has(id)) sides.set(id, { key, vertical: side === 'left' || side === 'right', list: [] });
    sides.get(id).list.push({ tag, other });
  };
  ends.forEach((end, index) => {
    if (!end) return;
    add(end.from, end.sideA, end.to, `${index}:from`);
    add(end.to, end.sideB, end.from, `${index}:to`);
  });
  const offsets = new Map();
  for (const { key, vertical, list } of sides.values()) {
    if (list.length < 2) continue;
    const box = boxOf(key);
    const limit = Math.max(0, (vertical ? box.h : box.w) / 2 - 14);
    const middle = ({ other }) => {
      const o = boxOf(other);
      return vertical ? o.y + o.h / 2 : o.x + o.w / 2;
    };
    list.sort((a, b) => middle(a) - middle(b));
    list.forEach(({ tag }, i) => {
      const off = (i - (list.length - 1) / 2) * 16;
      offsets.set(tag, Math.max(-limit, Math.min(limit, off)));
    });
  }
  return offsets;
}

// ---- diagram export ---------------------------------------------------------
// A standalone rendering of the stored picture: node cards at their stored
// positions, arrows through their stored ports (the side facing the other card
// when an edge carries none), groups as frames. No CSS variables, no classes —
// the file opens anywhere as-is. `positions` may carry the live (dragged)
// corners instead of the stored ones; the mount passes its own map so a card
// dragged in the preview exports where it stands.
const KIND_COLORS = {          // the light-theme `--kind-*` values, as hex
  agent: '#2563eb', approval: '#b45309', script: '#15803d', subflow: '#0e7490',
  foreach: '#be185d', note: '#a1a1aa', decision: '#ea580c', pull_request: '#4d7c0f',
  flow: '#7c3aed',
};
const EXPORT_INK = '#18181b';
const EXPORT_MUTED = '#52525b';
const EXPORT_FAINT = '#71717a';
const EXPORT_CARD = '#ffffff';
const EXPORT_FRAME = '#d4d4d8';

const trunc = (text, max) => (text.length > max ? `${text.slice(0, max)}…` : text);

/** The card's second line, as the mount draws it — without a run's outputs. */
function exportSubtitle(node, agentsById) {
  switch (node.kind || 'agent') {
    case 'agent': {
      const agent = node.agent_id ? agentsById[node.agent_id] : null;
      return agent ? `${agent.emoji || '🤖'} ${agent.name}` : 'agent';
    }
    case 'script': return node.command || 'command';
    case 'approval': return node.message || 'a human approves';
    case 'subflow': return 'runs another flow';
    case 'foreach': return 'runs a flow per item';
    case 'decision': return 'picks a branch';
    case 'pull_request': return 'opens a pull request';
    case 'flow': return node.summary || 'scheduled flow';
    default: return node.note || 'note';
  }
}

/** The corners to draw at: the caller's map, else the stored ones, else layered. */
function exportPositions(graph, givenPositions, direction) {
  const nodes = (graph?.nodes || []).filter(Boolean);
  const edges = (graph?.edges || []).filter(Boolean);
  const raw = givenPositions || (hasPositions(nodes)
    ? Object.fromEntries(nodes.map((n) => [n.key, coord(n)]))
    : layeredLayout(nodes, edges, direction || 'lr'));
  // A copy: the caller may hold the live map, and the shift below must not
  // move the cards on screen.
  return Object.fromEntries(Object.entries(raw).map(([key, p]) => [key, { x: p.x, y: p.y }]));
}

/** Each edge's sides (stored ports, else facing) and the fan-out offsets. */
function exportEdgeEnds(edges, positions) {
  const ends = edges.map((edge) => {
    const from = positions[edge.from];
    const to = positions[edge.to];
    return from && to ? {
      from: edge.from, to: edge.to,
      sideA: SIDE_VEC[edge.from_port] ? edge.from_port : facing(from, to),
      sideB: SIDE_VEC[edge.to_port] ? edge.to_port : facing(to, from),
    } : null;
  });
  return { ends, offsets: fanOut(ends, (key) => ({ ...positions[key], w: NODE_W, h: NODE_H })) };
}

/** The diagram as a standalone SVG — stored positions and ports, no app chrome. */
export function exportDiagramSvg(graph, { agents = [], positions: givenPositions = null,
                                          direction = null } = {}) {
  const nodes = (graph?.nodes || []).filter(Boolean);
  const edges = (graph?.edges || []).filter(Boolean);
  if (!nodes.length) return '';
  const agentsById = Object.fromEntries((agents || []).map((a) => [a.id, a]));
  const positions = exportPositions(graph, givenPositions, direction);
  const kinds = Object.fromEntries(nodes.map((n) => [n.key, n.kind || 'agent']));
  const isLink = (edge) => kinds[edge.from] === 'note' || kinds[edge.to] === 'note';
  const frames = (graph?.groups || []).map((group) => ({
    name: group.name, boxes: (group.nodes || []).map((key) => positions[key]).filter(Boolean),
  })).filter((frame) => frame.boxes.length);
  // A frame needs room above and left of its cards: shift, never clip.
  const frameBoxes = frames.map((frame) => frameBox(frame.boxes));
  const shiftX = 20 - Math.min(...Object.values(positions).map((p) => p.x),
    ...frameBoxes.map((box) => box.left));
  const shiftY = 20 - Math.min(...Object.values(positions).map((p) => p.y),
    ...frameBoxes.map((box) => box.top));
  Object.values(positions).forEach((p) => { p.x += shiftX; p.y += shiftY; });
  const frameSvg = frames.map((frame, index) => {
    const box = frameBox(frame.boxes);
    return `<g>
      <rect x="${box.left}" y="${box.top}" width="${box.right - box.left}"
            height="${box.bottom - box.top}" rx="10" fill="none"
            stroke="${EXPORT_FRAME}" stroke-width="1.5"/>
      <text x="${box.left + 10}" y="${box.top + 17}" font-size="12" font-weight="600"
            fill="${EXPORT_MUTED}">${esc(frame.name)}</text>
    </g>`;
  }).join('');
  let width = Math.max(...Object.values(positions).map((p) => p.x + NODE_W),
    ...frameBoxes.map((box) => box.right + shiftX));
  let height = Math.max(...Object.values(positions).map((p) => p.y + NODE_H),
    ...frameBoxes.map((box) => box.bottom + shiftY));
  const { ends, offsets } = exportEdgeEnds(edges, positions);
  const edgeSvg = edges.map((edge, index) => {
    if (!ends[index]) return '';
    const { sideA, sideB } = ends[index];
    const curve = curveBetween(
      sidePoint(positions[edge.from], sideA, offsets.get(`${index}:from`)), sideA,
      sidePoint(positions[edge.to], sideB, offsets.get(`${index}:to`)), sideB);
    const d = curvePath(curve);
    // An arrow going round the outermost card needs room too, with its label.
    [0.25, 0.5, 0.75].map((t) => curvePoint(curve, t)).forEach((p) => {
      width = Math.max(width, Math.ceil(p.x) + 50);
      height = Math.max(height, Math.ceil(p.y) + 16);
    });
    const label = edge.condition && edge.condition !== 'always'
      ? conditionText(edge.condition) : '';
    const mid = curvePoint(curve, 0.5);
    const dashed = isLink(edge) || String(edge.condition || '').trim() === 'default';
    return `<path d="${d}" fill="none" stroke="${EXPORT_FAINT}" stroke-width="1.5" ${
      dashed ? 'stroke-dasharray="5 4"' : ''}${isLink(edge) ? '' : ' marker-end="url(#fd-arrow)"'}/>
      ${label ? `<text x="${mid.x}" y="${mid.y - 6}" text-anchor="middle" font-size="11"
        fill="${EXPORT_MUTED}">${esc(trunc(label, 26))}</text>` : ''}`;
  }).join('');
  const nodeSvg = nodes.map((node) => {
    const p = positions[node.key];
    if (!p) return '';
    const kind = node.kind || 'agent';
    const meta = KINDS[kind] || KINDS.agent;
    const color = KIND_COLORS[kind] || KIND_COLORS.agent;
    return `<g transform="translate(${p.x} ${p.y})">
      <rect width="${NODE_W}" height="${NODE_H}" rx="8" fill="${EXPORT_CARD}"
            stroke="${color}" stroke-width="${kind === 'decision' ? 2 : 1.5}"/>
      <g transform="translate(10 10)" color="${color}">${meta.icon}</g>
      <text x="30" y="22" font-size="13" font-weight="600" fill="${EXPORT_INK}">${
        esc(trunc(String(node.label || node.key), 26))}</text>
      <text x="10" y="44" font-size="11" fill="${EXPORT_MUTED}">${
        esc(trunc(exportSubtitle(node, agentsById), 32))}</text>
      <text x="10" y="64" font-size="11" font-family="ui-monospace, monospace"
            fill="${EXPORT_FAINT}">${esc(node.key)}</text>
    </g>`;
  }).join('');
  width += 20;
  height += 20;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${Math.round(width)}"
      height="${Math.round(height)}" viewBox="0 0 ${Math.round(width)} ${Math.round(height)}"
      font-family="system-ui, sans-serif">
    <defs><marker id="fd-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7"
        markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 0 L 10 5 L 0 10 z" fill="${EXPORT_FAINT}"/>
    </marker></defs>
    ${frameSvg}
    ${edgeSvg}
    ${nodeSvg}
  </svg>`;
}

/** The diagram as plain text: each card with its corner, each arrow with its sides. */
export function exportDiagramText(graph, { agents = [], positions: givenPositions = null,
                                           direction = null } = {}) {
  const nodes = (graph?.nodes || []).filter(Boolean);
  const edges = (graph?.edges || []).filter(Boolean);
  if (!nodes.length) return '';
  const positions = exportPositions(graph, givenPositions, direction);
  const { ends } = exportEdgeEnds(edges, positions);
  const lines = ['Flow diagram', '', 'Nodes:'];
  nodes.forEach((node) => {
    const p = positions[node.key];
    const where = p ? ` (x=${Math.round(p.x)}, y=${Math.round(p.y)})` : '';
    lines.push(`  ${String(node.kind || 'agent').padEnd(12)} ${node.key} — `
      + `${node.label || node.key}${where}`);
  });
  lines.push('', 'Edges:');
  edges.forEach((edge, index) => {
    if (!ends[index]) {
      lines.push(`  ${edge.from} -> ${edge.to}`);
      return;
    }
    const { sideA, sideB } = ends[index];
    const condition = edge.condition && edge.condition !== 'always'
      ? `  (${edge.condition})` : '';
    lines.push(`  ${edge.from} -> ${edge.to}  (${sideA} -> ${sideB})${condition}`);
  });
  return lines.join('\n') + '\n';
}

/** Save `content` as a file download — the export buttons' only side effect. */
export function downloadDiagram(filename, content, mime) {
  if (typeof document === 'undefined' || typeof URL === 'undefined'
      || !URL.createObjectURL) return false;
  const url = URL.createObjectURL(new Blob([content], { type: mime }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  return true;
}

// `steps`     — node key -> step number (the order the run executes them in);
// `onRerun`   — when given, every executable node gets a "run again from here" button;
// `onRefreshAgent` — when given, every stale agent node gets an "update this run's
//               stamp to the current definition" button (the caller decides staleness
//               via `staleAgents` and only wires it for finished runs);
// `staleAgents` — a Set of agent ids whose definition changed since the run launched;
// `onDoublePick` — when given, a double-click on a node reports its key here (the two
//               single clicks still pick as usual; only a genuine double-click fires it);
// `readable`  — the smallest zoom the picture opens at: a flow too large for it opens at its
//               start and is panned; the "fit" button still shows all of it;
// `view`      — what `view()` of the previous mount returned, so a live refresh keeps the
//               zoom, the scroll position and the picked node.
// `onNodeMove` — when given, nodes can be dragged: the drag moves the card (and its
//               arrows) and reports the new position as `onNodeMove(key, {x, y})` on
//               release, without re-running any layout. Only the draft preview wires
//               this; run views never do, so their diagrams stay read-only.
// `planned`   — nothing has run yet: no status on the cards (a draft is not "queued");
// `edgeText`  — (edge) -> the words of its arrow, instead of the stored condition.
export function mountFlowDiagram(host, { graph, nodeRuns = [], agents = [], direction, onPick,
                                        steps = {}, onRerun = null, over = false,
                                        onDoublePick = null, view = null,
                                        onRefreshAgent = null, staleAgents = new Set(),
                                        fill = false, readable = 0, onNodeMove = null,
                                        planned = false, edgeText = null }) {
  const nodes = (graph?.nodes || []).filter(Boolean);
  const edges = (graph?.edges || []).filter(Boolean);
  if (!nodes.length) {
    host.innerHTML = '<p class="hint p-12">This flow has no stored nodes.</p>';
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
  let width = maxX + 20;
  let height = maxY + 20;

  // Drawn from `positions` on demand, so a dragged node takes its arrows
  // with it: the paths are recomputed from the new corner, never re-laid out.
  const EDGE_DEFS = `<defs>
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
  </defs>`;
  function buildEdgeSvg() {
    const arrows = chains ? edges.map((edge) => planArrow(edge, chains, positions)) : edges;
    const ends = arrows.map((edge) => {
      const from = positions[edge.from];
      const to = positions[edge.to];
      return from && to ? {
        from: edge.from, to: edge.to,
        sideA: SIDE_VEC[edge.from_port] ? edge.from_port : facing(from, to),
        sideB: SIDE_VEC[edge.to_port] ? edge.to_port : facing(to, from),
      } : null;
    });
    // An arrow of Planned passes through the middle of a side, as on its canvas.
    const offsets = chains ? new Map()
      : fanOut(ends, (key) => ({ ...positions[key], w: NODE_W, h: NODE_H }));
    const crowded = crowdedSteps(transitions);
    return arrows.map((edge, index) => {
      if (!ends[index]) return '';
      const { sideA, sideB } = ends[index];
      const curve = curveBetween(
        sidePoint(positions[edge.from], sideA, offsets.get(`${index}:from`)), sideA,
        sidePoint(positions[edge.to], sideB, offsets.get(`${index}:to`)), sideB);
      const d = curvePath(curve);
      // An arrow going round the outermost card needs room too, with its label.
      [0.25, 0.5, 0.75].map((t) => curvePoint(curve, t)).forEach((p) => {
        width = Math.max(width, Math.ceil(p.x) + 50);
        height = Math.max(height, Math.ceil(p.y) + 16);
      });
      const fromRun = runsByKey[edge.from];
      const toRun = runsByKey[edge.to];
      // "done" = source already succeeded; "active" = signal is currently flowing into a running target.
      const active = toRun?.status === 'running' || fromRun?.status === 'running';
      const traversed = !active && fromRun?.status === 'succeeded';
      // The arrow of a Planned line says what starts its flow — the trigger the chain
      // resolved — so the picture reads the way the schedule does.
      const label = (edge.chain || (edge.condition && edge.condition !== 'always'))
        ? (edgeText ? edgeText(edge) : conditionText(edge.condition)) : '';
      const mid = curvePoint(curve, 0.5);
      if (isLink(edge)) {                        // annotation: dashed, no direction
        return `<g class="fd-edge link">
          <path d="${d}" class="fd-edge-line"/>
        </g>`;
      }
      // A decision's fallback: dashed, so the catch-all way out never reads
      // like one of the matched cases beside it.
      const isDefault = String(edge.condition || '').trim() === 'default';
      const stateClass = active ? 'active' : (traversed ? 'done' : (crowded.has(edge.to) ? 'faint' : ''));
      const edgeClass = [stateClass, isDefault && 'default'].filter(Boolean).join(' ');
      const arrowId = active ? 'fd-arrow-active' : (traversed ? 'fd-arrow-done' : 'fd-arrow');
      return `<g class="fd-edge ${edgeClass}">
        <path d="${d}" class="fd-edge-line" marker-end="url(#${arrowId})"/>
        ${label ? `<text x="${mid.x}" y="${mid.y - 6}" text-anchor="middle" class="fd-edge-label">${
          esc(label.length > 26 ? `${label.slice(0, 26)}…` : label)}</text>` : ''}
      </g>`;
    }).join('');
  }
  const edgeSvg = buildEdgeSvg();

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

  // Mirrors `flows/order.py` `is_runnable`: everything except a note (a sticky
  // annotation, never executed) can start a rerun — agent, script, approval,
  // decision, subflow, foreach and flow alike. The backend is the authority;
  // this only decides which nodes wear the button.
  const NOT_RUNNABLE = new Set(['note']);
  const nodeHtml = nodes.map((node) => {
    const meta = KINDS[node.kind] || KINDS.agent;
    const run = runsByKey[node.key];
    const step = steps[node.key];
    const canRerun = Boolean(onRerun) && !NOT_RUNNABLE.has(node.kind || 'agent');
    // Only an agent node whose definition moved since the run launched — and
    // only when the caller wired the refresh (a finished run). One button per
    // agent, however many nodes use it: the stamp is keyed by agent_id.
    const canRefresh = Boolean(onRefreshAgent) && (node.kind || 'agent') === 'agent'
      && Boolean(node.agent_id) && staleAgents.has(node.agent_id);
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
              : node.kind === 'pull_request' ? (run?.outputs?.structured?.url ? 'pull request ready' : 'opens a pull request')
              : node.kind === 'flow' ? (node.summary || 'scheduled flow')
                : (node.note || 'note');
    // The effort this node runs with: what its own choice gives (the agent's level
    // when it inherits), or "" = the CLI decides — nothing to wear.
    const effort = node.kind === 'agent' ? nodeEffortLevel(node, agent) : '';
    const duration = run?.started_at && run?.finished_at
      ? `${Math.max(1, Math.round((new Date(run.finished_at) - new Date(run.started_at)) / 1000))} s`
      : '';
    const p = positions[node.key];
    const dblHint = !onDoublePick ? ''
      : node.kind === 'agent' && node.agent_id
        ? ' — double-click to open this agent in the flow editor'
        : node.kind === 'flow' ? ' — double-click to open its latest run' : '';
    // A decision is the one card that routes instead of running: it wears
    // its own outline so a branch point never reads as just another step.
    return `<div class="fd-node st-${esc(state)}${node.kind === 'decision' ? ' is-decision' : ''}"
        data-node="${esc(node.key)}" data-kind="${esc(node.kind || 'agent')}"
        style="left:${p.x}px;top:${p.y}px;--c:${meta.color};--st:${status.color}"
        title="${esc(planned ? node.label || node.key : status.label)}${dblHint}${run?.error ? ` — ${esc(String(run.error).slice(0, 160))}` : ''}">
      <div class="fd-node-head">
        <span class="fd-node-icon">${meta.icon}</span>
        ${step ? `<span class="fd-node-step" title="step ${step}${planned ? '' : ' of the run'}">${step}</span>` : ''}
        <span class="fd-node-title">${esc(node.label || node.key)}</span>
        ${planned ? '' : `<span class="fd-node-st">${status.icon}</span>`}
        ${canRerun ? `<button type="button" class="fd-rerun" data-rerun="${esc(node.key)}"
            title="Run again from this node — it and everything that depends on it">${icon('rerun', 12)}</button>` : ''}
        ${canRefresh ? `<button type="button" class="fd-refresh" data-refresh-agent="${esc(node.agent_id)}"
            data-refresh-node="${esc(node.key)}"
            title="This agent changed since the run launched — update the run's stamp to the current definition">${icon('refresh', 12)}</button>` : ''}
      </div>
      <div class="fd-node-sub">${esc(subtitle.length > 32 ? `${subtitle.slice(0, 32)}…` : subtitle)}</div>
      <div class="fd-node-foot">
        <span class="fd-node-key mono">${esc(node.key)}</span>
        ${effort ? `<span class="fd-node-effort" title="Reasoning effort">${icon('bolt', 9)} ${esc(effort)}</span>` : ''}
        ${planned ? '' : `<span class="fd-node-status">${esc(status.label)}${duration ? ` · ${duration}` : ''}</span>`}
      </div>
    </div>`;
  }).join('');

  host.innerHTML = `
    <div class="fd-wrap">
    <div class="fd-stage" id="fd-stage">
      <div class="fd-scaler" id="fd-scaler">
        <div class="fd-canvas" id="fd-canvas" style="width:${width}px;height:${height}px">
          ${frameHtml}
          <svg class="fd-edges" width="${width}" height="${height}" xmlns="http://www.w3.org/2000/svg">
            ${EDGE_DEFS}
            ${edgeSvg}
          </svg>
          ${nodeHtml}
        </div>
      </div>
    </div>
    <div class="fd-zoom">
      <button type="button" class="btn small ghost" data-zoom="out" title="Zoom out">−</button>
      <button type="button" class="btn small ghost" data-zoom="fit" title="Show the whole graph">fit</button>
      <button type="button" class="btn small ghost" data-zoom="in" title="Zoom in">+</button>
      <button type="button" class="btn small ghost" data-export="svg" title="Download this diagram as a standalone SVG">SVG</button>
      <button type="button" class="btn small ghost" data-export="text" title="Download this diagram as text">text</button>
    </div>
    </div>`;

  const stage = host.querySelector('#fd-stage');
  const scaler = host.querySelector('#fd-scaler');
  const canvas = host.querySelector('#fd-canvas');
  let zoom = 1;
  let tallest = 0;              // the stage only grows while zooming: the pointer stays on it
  let touched = false;          // zoomed or scrolled by hand — worth keeping on a refresh
  // `fill`: the page gives the diagram its room and the drawing fits into it; otherwise the
  // stage is as tall as the drawing needs, up to a limit.
  const maxHeight = () => (fill ? Math.max(160, stage.clientHeight - 38) : 520);
  if (fill) host.firstElementChild?.classList.add('fd-fill');

  function applyZoom(next) {
    zoom = Math.min(1.6, Math.max(0.15, Number(next.toFixed(3))));
    canvas.style.transform = `scale(${zoom})`;
    canvas.style.transformOrigin = '0 0';
    scaler.style.width = `${width * zoom}px`;
    scaler.style.height = `${height * zoom}px`;
    // Zooming in grows the window (up to its limit) before it starts to scroll.
    if (!fill) {
      tallest = Math.max(tallest, Math.min(maxHeight() + 36, Math.round(height * zoom) + 38));
      stage.style.height = `${tallest}px`;
    }
    stage.classList.toggle('can-pan',
      stage.scrollWidth > stage.clientWidth || stage.scrollHeight > stage.clientHeight);
  }

  /** Zooms so that the point under (`x`, `y`) of the stage stays where it is. */
  function zoomAt(next, x, y) {
    // Where the drawing starts inside the stage: a small one stands in the middle.
    const inset = () => {
      const box = scaler.getBoundingClientRect(), around = stage.getBoundingClientRect();
      return { x: box.left - around.left + stage.scrollLeft, y: box.top - around.top + stage.scrollTop };
    };
    const before = inset();
    const px = (stage.scrollLeft + x - before.x) / zoom;
    const py = (stage.scrollTop + y - before.y) / zoom;
    applyZoom(next);
    const after = inset();
    stage.scrollLeft = px * zoom - x + after.x;
    stage.scrollTop = py * zoom - y + after.y;
    touched = true;
  }

  function fit(least = 0) {
    const available = (stage.clientWidth || 800) - 12;
    const scale = Math.max(least, Math.min(1, available / width, maxHeight() / height));
    // The stage height follows the graph — a single row of nodes does not need 380 px of
    // emptiness, and a large graph scrolls anyway.
    tallest = 0;
    applyZoom(scale);
    stage.scrollLeft = (stage.scrollWidth - stage.clientWidth) / 2;
    touched = false;
  }

  // Redraw the arrows (and grow the canvas if a drag ran past its edge) from
  // the current `positions` — a node drag only moves cards, it never lays
  // the graph out again.
  function refreshEdges() {
    const svg = host.querySelector('.fd-edges');
    if (!svg) return;
    const beforeW = width, beforeH = height;
    svg.innerHTML = EDGE_DEFS + buildEdgeSvg();
    if (width !== beforeW || height !== beforeH) {
      svg.setAttribute('width', width);
      svg.setAttribute('height', height);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      applyZoom(zoom);
    }
  }

  // Frames follow the cards they hold while dragging, as in the editor.
  function refreshFrames() {
    host.querySelectorAll('.fd-group').forEach((el, index) => {
      const frame = frames[index];
      if (!frame) return;
      const boxes = frame.keys.map((key) => positions[key]).filter(Boolean);
      if (!boxes.length) return;
      const box = frameBox(boxes);
      el.style.left = `${box.left}px`;
      el.style.top = `${box.top}px`;
      el.style.width = `${box.right - box.left}px`;
      el.style.height = `${box.bottom - box.top}px`;
    });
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

  // Export the picture as drawn — the live `positions`, so a card dragged in
  // the preview exports where it stands, not where it was stored.
  host.querySelectorAll('[data-export]').forEach((btn) => {
    btn.onclick = () => {
      const base = String(graph?.name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-')
        .replace(/^-+|-+$/g, '') || 'flow-diagram';
      if (btn.dataset.export === 'svg') {
        downloadDiagram(`${base}.svg`, exportDiagramSvg(graph, { agents, positions }),
          'image/svg+xml');
      } else {
        downloadDiagram(`${base}.txt`, exportDiagramText(graph, { agents, positions }),
          'text/plain');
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
        || !stage.classList.contains('can-pan')
        || event.target.closest('.fd-rerun, .fd-refresh')) return;
    // A draggable preview moves the node, not the view.
    if (onNodeMove && event.target.closest('.fd-node')) return;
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
  // Dragging a node (draft preview only): the card and its arrows follow the
  // pointer in canvas units, and on release the caller stores the new corner
  // — no layout runs, the other cards stay where they are.
  let nodeDrag = null;
  let nodeDragMoved = false;
  if (onNodeMove) nodeEls.forEach((el) => {
    el.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || event.pointerType === 'touch'
          || event.target.closest('button')) return;   // the rerun / refresh buttons
      const start = positions[el.dataset.node];
      if (!start) return;
      nodeDrag = { el, key: el.dataset.node, startX: event.clientX, startY: event.clientY,
                   origX: start.x, origY: start.y };
      nodeDragMoved = false;
      el.setPointerCapture(event.pointerId);
      event.stopPropagation();            // the stage pans, the node moves
    });
    el.addEventListener('pointermove', (event) => {
      if (!nodeDrag || nodeDrag.el !== el || !(event.buttons & 1)) return;
      const dx = (event.clientX - nodeDrag.startX) / zoom;
      const dy = (event.clientY - nodeDrag.startY) / zoom;
      if (!nodeDragMoved && Math.hypot(dx, dy) < 3) return;
      nodeDragMoved = true;
      const next = { x: Math.max(0, Math.round(nodeDrag.origX + dx)),
                     y: Math.max(0, Math.round(nodeDrag.origY + dy)) };
      positions[nodeDrag.key] = next;
      el.style.left = `${next.x}px`;
      el.style.top = `${next.y}px`;
      refreshEdges();
      refreshFrames();
    });
    const endNodeDrag = () => {
      if (!nodeDrag || nodeDrag.el !== el) return;
      const { key } = nodeDrag;
      const moved = nodeDragMoved;
      nodeDrag = null;
      if (moved) onNodeMove(key, { ...positions[key] });
    };
    el.addEventListener('pointerup', endNodeDrag);
    el.addEventListener('pointercancel', endNodeDrag);
  });

  nodeEls.forEach((el) => {
    el.onclick = () => {
      if (nodeDragMoved) { nodeDragMoved = false; return; }  // the end of a drag is not a pick
      pick(el.dataset.node);
      onPick?.(el.dataset.node);
    };
    // A double-click is two ordinary clicks first (each picks as usual) and
    // then this — so the single-click behaviour is untouched. A drag that
    // ends on a node, and the rerun button inside it, never reach the pick.
    el.addEventListener('dblclick', (event) => {
      if (panned || nodeDragMoved || event.target.closest('.fd-rerun, .fd-refresh')) return;
      onDoublePick?.(el.dataset.node);
    });
  });

  host.querySelectorAll('[data-rerun]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();          // a rerun is not a "pick"
      btn.blur();
      onRerun?.(btn.dataset.rerun);
    };
  });

  host.querySelectorAll('[data-refresh-agent]').forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();          // a refresh is not a "pick"
      btn.blur();
      onRefreshAgent?.(btn.dataset.refreshAgent, btn.dataset.refreshNode);
    };
  });

  fit(readable);
  if (view?.zoom) {
    applyZoom(view.zoom);
    stage.scrollLeft = view.left;
    stage.scrollTop = view.top;
    touched = true;
  }
  if (view?.picked) pick(view.picked);
  if (fill && typeof ResizeObserver !== 'undefined') {
    // A resized window or panel fits the drawing again — unless it was zoomed by hand.
    const watch = new ResizeObserver(() => {
      if (!stage.isConnected) { watch.disconnect(); return; }
      if (!touched) fit();
    });
    watch.observe(stage);
  }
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
