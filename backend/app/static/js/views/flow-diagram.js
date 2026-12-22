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
const NODE_H = 66;
const GAP_X = 84;
const GAP_Y = 34;

const KINDS = {
  agent: { icon: icon('agent', 14), color: 'var(--kind-agent)', label: 'Agent' },
  approval: { icon: icon('approval', 14), color: 'var(--kind-approval)', label: 'Approval' },
  script: { icon: icon('script', 14), color: 'var(--kind-script)', label: 'Script' },
  subflow: { icon: icon('subflow', 14), color: 'var(--kind-subflow)', label: 'Sub-flow' },
  foreach: { icon: icon('repeat', 14), color: 'var(--kind-foreach)', label: 'Fan-out' },
  note: { icon: icon('note', 14), color: 'var(--kind-note)', label: 'Note' },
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

// Simple layered layout — used when the graph carries no coordinates.
function layeredLayout(nodes, edges, direction) {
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
  const positions = hasPositions(nodes)
    ? Object.fromEntries(nodes.map((n) => [n.key, coord(n)]))
    : layeredLayout(nodes, transitions, dir);

  let maxX = 0;
  let maxY = 0;
  Object.values(positions).forEach((p) => {
    maxX = Math.max(maxX, p.x + NODE_W);
    maxY = Math.max(maxY, p.y + NODE_H);
  });
  const width = maxX + 20;
  const height = maxY + 20;

  const edgeSvg = edges.map((edge) => {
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
  // this view is the status of every single node. Two kinds share the shape: the
  // groups a flow carries (`graph.groups`) and the chains Planned draws over its flow
  // nodes (`graph.chains`, each a line of flows with its name).
  const frameHtml = (name, boxes, cls = '') => {
    if (!boxes.length) return '';
    const left = Math.min(...boxes.map((b) => b.x)) - 16;
    const top = Math.min(...boxes.map((b) => b.y)) - 28;
    const right = Math.max(...boxes.map((b) => b.x + NODE_W)) + 16;
    const bottom = Math.max(...boxes.map((b) => b.y + NODE_H)) + 14;
    const x = Math.max(2, left);
    const y = Math.max(2, top);
    return `<div class="fd-group ${cls}" style="left:${x}px;top:${y}px;width:${right - x}px;height:${bottom - y}px">
      <span class="fd-group-name">${esc(name)}</span>
    </div>`;
  };
  const groupFrames = (graph?.groups || []).filter((g) => (g.nodes || []).length)
    .map((group) => frameHtml(group.name,
      (group.nodes || []).map((key) => positions[key]).filter(Boolean)))
    .join('');
  // A chain is drawn only when it is switched on; a step whose flow left the graph
  // simply does not widen its frame.
  const chainFrames = (graph?.chains || []).filter((chain) => chain.enabled)
    .map((chain) => frameHtml(chain.name,
      (chain.steps || []).map((step) => positions[step.flow_id] || positions[step.node_key])
        .filter(Boolean),
      'fd-chain'))
    .join('');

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
          ${groupFrames}
          ${chainFrames}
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
