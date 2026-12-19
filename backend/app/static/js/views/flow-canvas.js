import { esc, icon, toast, openMenu, closeMenu, promptText, confirmAction } from '../ui.js';
import { EFFORT_INHERIT, effortSelect, nodeEffortLevel, nodeEffortValue } from './effort.js';

// Graphical flow editor: dragging nodes, linking ports, the property inspector and
// parallel-branch badges. No external libraries — absolute positioning plus SVG for
// the edges.

const NODE_W = 210;
const NODE_H = 66;
const GRID = 10;
const PORT = 11;

const KINDS = {
  agent: { icon: icon('agent', 14), label: 'Agent', color: 'var(--kind-agent)' },
  approval: { icon: icon('approval', 14), label: 'Approval', color: 'var(--kind-approval)' },
  script: { icon: icon('script', 14), label: 'Script', color: 'var(--kind-script)' },
  note: { icon: icon('note', 14), label: 'Note', color: 'var(--kind-note)' },
};

// The task text a fresh agent node starts with, used when the agent's own definition
// carries no prompt.
/** Copy/paste buffer shared by every editor on the page (nodes, edges, groups). */
let CLIPBOARD = null;

const DEFAULT_TASK_PROMPT = 'Do the task:\n\n{{ inputs.task }}\n\nBriefly describe what you did.';

/**
 * The prompt an agent definition carries: its role text, falling back to the extra
 * context. This is what lands in the node's "Polecenie" when the agent is picked.
 */
function agentPrompt(agent) {
  if (!agent) return '';
  return (agent.system_prompt || '').trim() || (agent.skill_prompt || '').trim();
}

function snap(value) {
  return Math.max(0, Math.round(value / GRID) * GRID);
}

/**
 * Coordinates travel through the API inside `node.position`, while dragging works on the
 * flat `x`/`y` fields. `readPosition` adopts the stored pair into the flat fields (once,
 * by mutation) and hands them back — so a graph reloaded from the server keeps the layout
 * the user arranged instead of collapsing back into one row per level.
 */
function readPosition(node) {
  if (node.x === undefined && node.y === undefined && node.position) {
    node.x = Number(node.position.x) || 0;
    node.y = Number(node.position.y) || 0;
  }
  return { x: Number(node.x) || 0, y: Number(node.y) || 0 };
}

// Node keys are ASCII slugs, because the key ends up inside template expressions
// like `nodes.<key>.output`. Accents are stripped via Unicode decomposition; the few
// letters that do not decompose are mapped by hand.
const LETTERS = { ł: 'l', ø: 'o', đ: 'd', ð: 'd', þ: 'th', ß: 'ss', æ: 'ae', œ: 'oe', ı: 'i' };

function slug(text, fallback = 'step') {
  const base = String(text || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[łøđðþßæœı]/g, (c) => LETTERS[c])
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 24);
  return base || fallback;
}

export function createFlowCanvas({ host, graph, agents, commands, onChange, onSelect,
                                   templates = [], onSaveGroup = null, onRenameGroup = null,
                                   onDeleteGroup = null }) {
  const agentsById = Object.fromEntries((agents || []).map((a) => [a.id, a]));
  const commandsById = Object.fromEntries((commands || []).map((c) => [c.id, c]));
  let templatesList = templates || [];    // the group library shown in the palette
  // Selection is a set of nodes plus a set of edges (Ctrl+click, Shift+drag marquee);
  // `selected` stays the single item the inspector talks about — the last one touched.
  let selected = null;          // {type: 'node'|'edge', key|index}
  const selNodes = new Set();   // node keys
  const selEdges = new Set();   // edge indexes
  // The clipboard lives at module level (`CLIPBOARD`): copy in one flow, paste in another.
  let zoomed = false;
  let linking = null;           // {from, x1, y1}

  host.innerHTML = `
    <aside class="fc-palette">
      <h4>Add node</h4>
      <div class="fc-pal-items">
        ${Object.entries(KINDS).map(([kind, meta]) => `
          <div class="fc-pal-item" draggable="true" data-kind="${kind}" style="--c:${meta.color}">
            <span>${meta.icon}</span><span>${meta.label}</span>
          </div>`).join('')}
      </div>
      <h4>Agents</h4>
      <div class="fc-agents">
        ${(agents || []).length ? agents.map((agent) => `
          <div class="fc-agent" draggable="true" data-agent="${agent.id}" title="Drag onto the canvas">
            <span class="fc-agent-ico">${agent.emoji ? esc(agent.emoji) : icon('agent', 14)}</span>
            <span class="fc-agent-name">${esc(agent.name)}</span>
            ${agent.runner_id ? `<span class="fc-dot" title="this agent runs on a remote machine">${icon('machine', 13)}</span>` : ''}
          </div>`).join('') : '<p class="tiny faint">No agents — add them in the Agents tab.</p>'}
      </div>
      <h4>Commands</h4>
      <div class="fc-agents">
        ${(commands || []).length ? commands.map((cmd) => `
          <div class="fc-agent" draggable="true" data-command="${cmd.id}"
               title="${esc(cmd.command)}">
            <span class="fc-agent-ico">${icon('script', 14)}</span>
            <span class="fc-agent-name">${esc(cmd.name)}</span>
            ${cmd.runner_id ? `<span class="fc-dot" title="this command runs on a remote machine">${icon('machine', 13)}</span>` : ''}
          </div>`).join('') : '<p class="tiny faint">No commands — add them in the Commands tab.</p>'}
      </div>
      <h4>Groups</h4>
      <div class="fc-agents" id="fc-tpls"></div>
      <div class="fc-legend">
        <div><span class="fc-badge par">⟂</span> parallel branches</div>
        <div><span class="fc-badge">Σ all</span> waits for every input</div>
        <div><span class="fc-badge">Σ any</span> starts on the first one</div>
        <div class="tiny faint" style="margin-top:8px">
          Drag from a dot on any side of a node to connect — the arrow
          marks the flow direction. Click an edge to change its condition.
          Scroll zooms; dragging the background pans.
        </div>
        <div class="tiny faint" style="margin-top:8px">
          <b>Right-click</b> anything for its menu · <b>Ctrl+click</b> marks several
          nodes · <b>Shift+drag</b> marks a rectangle · <b>Ctrl+G</b> groups them.
        </div>
      </div>
    </aside>
    <div class="fc-stage" id="fc-stage">
      <div class="fc-scaler" id="fc-scaler">
      <div class="fc-canvas" id="fc-canvas">
        <svg class="fc-edges" id="fc-edges" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <marker id="fc-arrow" viewBox="0 0 10 10" refX="9" refY="5"
                    markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--edge-arrow)"/>
            </marker>
          </defs>
          <g id="fc-edge-layer"></g>
          <path id="fc-temp" fill="none" stroke="var(--accent)" stroke-width="2" stroke-dasharray="6 4" style="display:none"/>
        </svg>
      </div>
      </div>
      <div class="fc-zoom">
        <button class="btn small ghost" data-zoom="out" title="Zoom out">−</button>
        <button class="btn small ghost" data-zoom="fit" id="fc-zoom-label" title="Fit to window">100%</button>
        <button class="btn small ghost" data-zoom="in" title="Zoom in">+</button>
        <button class="btn small ghost" data-dir title="Switch layout direction">↕</button>
      </div>
    </div>
    <aside class="fc-inspector" id="fc-inspector"></aside>
  `;

  const stage = host.querySelector('#fc-stage');
  const scaler = host.querySelector('#fc-scaler');
  const canvas = host.querySelector('#fc-canvas');
  let zoom = 1;
  // A narrow panel reads better top-to-bottom; a wide one left-to-right.
  let direction = (stage.clientWidth || 700) < 900 ? 'tb' : 'lr';
  const edgeLayer = host.querySelector('#fc-edge-layer');
  const tempPath = host.querySelector('#fc-temp');
  const inspector = host.querySelector('#fc-inspector');

  graph.nodes = graph.nodes || [];
  graph.edges = graph.edges || [];
  graph.groups = graph.groups || [];

  // ------------------------------------------------------------------ zoom
  const zoomLabel = host.querySelector('#fc-zoom-label');

  function applyZoom(next, { silent = false } = {}) {
    zoom = Math.min(1.6, Math.max(0.35, Number(next.toFixed(2))));
    const naturalW = parseFloat(canvas.style.width) || 640;
    const naturalH = parseFloat(canvas.style.height) || 420;
    canvas.style.transform = `scale(${zoom})`;
    canvas.style.transformOrigin = '0 0';
    scaler.style.width = `${naturalW * zoom}px`;
    scaler.style.height = `${naturalH * zoom}px`;
    if (zoomLabel) zoomLabel.textContent = `${Math.round(zoom * 100)}%`;
    return silent;
  }

  function fitZoom({ max = 1 } = {}) {
    const naturalW = parseFloat(canvas.style.width) || 640;
    const naturalH = parseFloat(canvas.style.height) || 420;
    const availableW = stage.clientWidth - 24;
    const availableH = stage.clientHeight - 24;
    const scale = Math.min(max, availableW / naturalW, availableH / naturalH);
    applyZoom(Math.max(0.35, scale));
  }

  /** Screen coordinates → canvas coordinates (the canvas is usually scaled). */
  function toCanvas(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    return { x: (clientX - rect.left) / zoom, y: (clientY - rect.top) / zoom };
  }

  // ------------------------------------------------------------------ geometria
  function pos(node) {
    return readPosition(node);
  }

  // Every node carries a port on each of its four sides; an edge stores the side it
  // leaves from (`from_port`) and the one it enters (`to_port`). An edge saved before
  // ports existed falls back to the side the current layout direction implies.
  const SIDE_VEC = { top: [0, -1], right: [1, 0], bottom: [0, 1], left: [-1, 0] };
  const SIDES = Object.keys(SIDE_VEC);

  function defaultSide(isSource) {
    return direction === 'tb' ? (isSource ? 'bottom' : 'top') : (isSource ? 'right' : 'left');
  }

  function portPoint(node, side) {
    const p = pos(node);
    switch (side) {
      case 'top': return { x: p.x + NODE_W / 2, y: p.y };
      case 'bottom': return { x: p.x + NODE_W / 2, y: p.y + NODE_H };
      case 'left': return { x: p.x, y: p.y + NODE_H / 2 };
      default: return { x: p.x + NODE_W, y: p.y + NODE_H / 2 };
    }
  }

  /** The side of a node the point faces — used when a link is dropped on the body. */
  function facingSide(node, point) {
    const p = pos(node);
    const dx = point.x - (p.x + NODE_W / 2);
    const dy = point.y - (p.y + NODE_H / 2);
    if (Math.abs(dx) / NODE_W > Math.abs(dy) / NODE_H) return dx >= 0 ? 'right' : 'left';
    return dy >= 0 ? 'bottom' : 'top';
  }

  /** A cubic curve that leaves `a` through its side and enters `b` through its own. */
  function pathBetween(a, sideA, b, sideB) {
    const [ax, ay] = SIDE_VEC[sideA] || SIDE_VEC.right;
    const [bx, by] = SIDE_VEC[sideB] || SIDE_VEC.left;
    const k = Math.max(40, Math.hypot(b.x - a.x, b.y - a.y) * 0.4);
    return `M ${a.x} ${a.y} C ${a.x + ax * k} ${a.y + ay * k}, ${b.x + bx * k} ${b.y + by * k}, ${b.x} ${b.y}`;
  }

  // ------------------------------------------------------------------ notatki
  // A note is a sticky note („przyklejona karteczka"): it is never executed, so an
  // edge that touches one is an **annotation** — a dashed line with no arrowhead and
  // no condition. It carries no flow at all: the engine ignores it, you cannot loop
  // through it, and the flow does not pass through a note.
  const kindOf = (key) => (graph.nodes.find((n) => n.key === key) || {}).kind;
  const isNote = (key) => kindOf(key) === 'note';
  const isLink = (edge) => isNote(edge.from) || isNote(edge.to);
  const flowEdges = () => graph.edges.filter((edge) => !isLink(edge));
  const labelOf = (key) => (graph.nodes.find((n) => n.key === key) || {}).label || key;

  function levels() {
    const depth = {};
    const visiting = new Set();
    const preds = (key) => flowEdges().filter((e) => e.to === key).map((e) => e.from);
    function visit(key) {
      if (depth[key] !== undefined) return depth[key];
      if (visiting.has(key)) return 0;                 // cycle — never loop forever
      visiting.add(key);
      let d = 0;
      for (const p of preds(key)) d = Math.max(d, visit(p) + 1);
      visiting.delete(key);
      depth[key] = d;
      return d;
    }
    graph.nodes.forEach((n) => visit(n.key));
    const groups = {};
    graph.nodes.forEach((n) => {
      const d = depth[n.key] ?? 0;
      (groups[d] = groups[d] || []).push(n);
    });
    return groups;
  }

  function reachable(from, to, seen = new Set()) {
    if (from === to) return true;
    if (seen.has(from)) return false;
    seen.add(from);
    return flowEdges().filter((e) => e.from === from)
      .some((e) => reachable(e.to, to, seen));
  }

  // ------------------------------------------------------------------ render
  function drawEdges() {
    const byKey = Object.fromEntries(graph.nodes.map((n) => [n.key, n]));
    edgeLayer.innerHTML = graph.edges.map((edge, index) => {
      const from = byKey[edge.from];
      const to = byKey[edge.to];
      if (!from || !to) return '';
      let sideA = SIDE_VEC[edge.from_port] ? edge.from_port : defaultSide(true);
      let sideB = SIDE_VEC[edge.to_port] ? edge.to_port : defaultSide(false);
      let a = portPoint(from, sideA);
      let b = portPoint(to, sideB);
      // An endpoint that sits inside a collapsed group attaches to the group's tile —
      // the picture stays readable while the members are hidden.
      const collapsedFrom = hiddenByCollapse(edge.from);
      const collapsedTo = hiddenByCollapse(edge.to);
      if (collapsedFrom) {
        const anchor = boxAnchor(groupTile(collapsedFrom), b);
        a = { x: anchor.x, y: anchor.y };
        sideA = anchor.side;
      }
      if (collapsedTo) {
        const anchor = boxAnchor(groupTile(collapsedTo), a);
        b = { x: anchor.x, y: anchor.y };
        sideB = anchor.side;
      }
      const d = pathBetween(a, sideA, b, sideB);
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      const isSel = selEdges.has(index);
      // A link to a note: dashed, no arrowhead (there is no direction), no label
      // (there is no condition — nothing runs on it).
      const link = isLink(edge);
      const label = !link && edge.condition && edge.condition !== 'always' ? edge.condition : '';
      return `<g class="fc-edge ${isSel ? 'sel' : ''}${link ? ' link' : ''}" data-edge="${index}">
        <path d="${d}" class="fc-edge-hit"/>
        <path d="${d}" class="fc-edge-line"
              ${link ? '' : 'marker-end="url(#fc-arrow)"'}/>
        ${label ? `<text x="${mid.x}" y="${mid.y - 6}" text-anchor="middle" class="fc-edge-label">${
          esc(label.length > 34 ? `${label.slice(0, 34)}…` : label)}</text>` : ''}
      </g>`;
    }).join('');

    edgeLayer.querySelectorAll('[data-edge]').forEach((group) => {
      group.addEventListener('pointerdown', (event) => {
        if (event.button !== 0) return;
        event.stopPropagation();
        const target = { type: 'edge', index: Number(group.dataset.edge) };
        if (event.ctrlKey || event.metaKey) toggleSelect(target);
        else select(target);
      });
    });
  }

  function nodeHtml(node, parallel, joinCount) {
    const meta = KINDS[node.kind] || KINDS.agent;
    const p = pos(node);
    const agent = node.agent_id ? agentsById[node.agent_id] : null;
    const commandDef = node.command_id ? commandsById[node.command_id] : null;
    const subtitle = node.kind === 'agent'
      ? (agent ? `${agent.emoji || ''} ${agent.name}` : '⚠ pick an agent')
      : node.kind === 'script'
        ? (commandDef ? commandDef.name
          : node.command_id ? `⚠ missing command · ${node.command || ''}`
            : (node.command || 'command'))
        : node.kind === 'approval' ? (node.message || 'a human approves')
          : (node.note || 'note');
    // The node's effort when it differs from what its agent alone would give:
    // a pinned level ("high"), or "" pinning the CLI default over the agent's.
    const effort = node.kind === 'agent' && nodeEffortValue(node) !== '__agent__'
      ? nodeEffortLevel(node, agent) : '';
    const remoteDot = node.kind === 'script' && commandDef?.runner_id
      ? ` ${icon('machine', 11)}` : '';
    const isSel = selNodes.has(node.key);
    // A node of a collapsed group is not drawn — the tile of the group stands for it.
    const hidden = hiddenByCollapse(node.key);
    const isNoteNode = node.kind === 'note';
    return `<div class="fc-node ${isSel ? 'sel' : ''}${hidden ? ' is-hidden' : ''}${isNoteNode ? ' is-note' : ''}"
              data-key="${node.key}" data-kind="${esc(node.kind || 'agent')}"
              title="${isNoteNode ? 'A sticky note — it is never executed and the flow does not pass through it' : ''}"
              style="left:${p.x}px;top:${p.y}px;--c:${meta.color}">
      <div class="fc-node-head">
        <span class="fc-node-icon">${meta.icon}</span>
        <span class="fc-node-title">${esc(node.label || node.key)}</span>
        ${effort ? `<span class="fc-badge effort" title="Reasoning effort for this node">⚡ ${esc(effort)}</span>` : ''}
        ${isNoteNode ? '<span class="fc-badge note" title="Sticky note — not a step">not a step</span>' : ''}
        ${parallel ? '<span class="fc-badge par" title="This branch can run in parallel with others">⟂</span>' : ''}
        ${joinCount > 1 ? `<span class="fc-badge" title="This node has ${joinCount} inputs">Σ ${node.join === 'any' ? 'any' : 'all'}</span>` : ''}
      </div>
      <div class="fc-node-sub">${esc(subtitle.length > 30 ? `${subtitle.slice(0, 30)}…` : subtitle)}${remoteDot}</div>
      <div class="fc-node-key mono">${esc(node.key)}</div>
      ${SIDES.map((side) => `<div class="fc-port" data-port="${side}" data-key="${node.key}"
        title="Drag to connect"></div>`).join('')}
    </div>`;
  }

  function render() {
    const groups = levels();
    const parallelKeys = new Set();
    Object.values(groups).forEach((group) => {
      // a note is never executed — «may run in parallel» says nothing about it
      const steps = group.filter((n) => n.kind !== 'note');
      if (steps.length > 1) steps.forEach((n) => parallelKeys.add(n.key));
    });
    // Only transitions count as inputs: a dashed link from a note holds nothing back.
    const incomingCount = (key) => flowEdges().filter((e) => e.to === key).length;

    canvas.querySelectorAll('.fc-node').forEach((el) => el.remove());
    canvas.querySelectorAll('.fc-group').forEach((el) => el.remove());
    // Frames go in first so they stay behind the nodes they hold.
    canvas.insertAdjacentHTML('afterbegin', graph.groups.map(groupHtml).join(''));
    canvas.insertAdjacentHTML('beforeend', graph.nodes.map((node) =>
      nodeHtml(node, parallelKeys.has(node.key), incomingCount(node.key))).join(''));

    let maxX = 640;
    let maxY = 420;
    graph.nodes.forEach((node) => {
      const p = pos(node);
      maxX = Math.max(maxX, p.x + NODE_W + 80);
      maxY = Math.max(maxY, p.y + NODE_H + 80);
    });
    canvas.style.width = `${maxX}px`;
    canvas.style.height = `${maxY}px`;
    host.querySelector('#fc-edges').setAttribute('viewBox', `0 0 ${maxX} ${maxY}`);
    host.querySelector('#fc-edges').setAttribute('width', maxX);
    host.querySelector('#fc-edges').setAttribute('height', maxY);

    drawEdges();
    bindNodes();
    bindGroups();
    renderInspector();
    if (!zoomed) { fitZoom(); zoomed = true; } else { applyZoom(zoom); }
  }

  // ------------------------------------------------------------------ interakcje
  function bindNodes() {
    canvas.querySelectorAll('.fc-node').forEach((el) => {
      const key = el.dataset.key;
      const node = graph.nodes.find((n) => n.key === key);
      el.addEventListener('pointerdown', (event) => startDrag(event, node, el));
      // Only pointerdown lives on the port — the release is resolved by the window
      // listener of `startLinking`, which finds the port under the cursor itself.
      el.querySelectorAll('.fc-port').forEach((port) => {
        port.addEventListener('pointerdown', (event) => {
          event.stopPropagation();
          startLinking(event, node, port.dataset.port);
        });
      });
    });
  }

  function startDrag(event, node, el) {
    if (event.button !== 0) return;
    if (event.target.classList.contains('fc-port')) return;
    event.stopPropagation();
    // Ctrl/Cmd+click marks a node without starting a drag.
    if (event.ctrlKey || event.metaKey) {
      toggleSelect({ type: 'node', key: node.key });
      return;
    }
    if (!selNodes.has(node.key)) select({ type: 'node', key: node.key }, { keepInspector: true });
    else selected = { type: 'node', key: node.key };

    // What travels with the grabbed node: the whole selection when it is part of one,
    // otherwise its group (so a frame never tears away from its nodes).
    let movers = [node];
    const group = groupOfNode(node.key);
    if (selNodes.size > 1 && selNodes.has(node.key)) {
      movers = graph.nodes.filter((n) => selNodes.has(n.key));
    } else if (group) {
      movers = groupMembers(group);
    }
    const origins = Object.fromEntries(movers.map((n) => [n.key, pos(n)]));
    const startX = event.clientX;
    const startY = event.clientY;
    el.classList.add('dragging');
    el.setPointerCapture(event.pointerId);
    let moved = false;

    const onMove = (move) => {
      const dx = (move.clientX - startX) / zoom;
      const dy = (move.clientY - startY) / zoom;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) moved = true;
      movers.forEach((item) => {
        item.x = snap(origins[item.key].x + dx);
        item.y = snap(origins[item.key].y + dy);
        const itemEl = canvas.querySelector(`.fc-node[data-key="${item.key}"]`);
        if (itemEl) {
          itemEl.style.left = `${item.x}px`;
          itemEl.style.top = `${item.y}px`;
        }
      });
      syncGroupFrames();
      drawEdges();
    };
    const onUp = () => {
      el.classList.remove('dragging');
      el.removeEventListener('pointermove', onMove);
      el.removeEventListener('pointerup', onUp);
      el.removeEventListener('pointercancel', onUp);
      if (moved) {
        render();               // refresh the parallel badge and the canvas size
        onChange?.();
      } else {
        select({ type: 'node', key: node.key });   // a plain click = the inspector
      }
    };
    el.addEventListener('pointermove', onMove);
    el.addEventListener('pointerup', onUp);
    el.addEventListener('pointercancel', onUp);
  }

  function startLinking(event, node, fromSide) {
    if (event.button !== 0) return;
    const side = SIDE_VEC[fromSide] ? fromSide : defaultSide(true);
    const a = portPoint(node, side);
    linking = { from: node.key, node, fromSide: side };
    tempPath.style.display = 'block';
    tempPath.setAttribute('d', pathBetween(a, side, a, side));

    const onMove = (move) => {
      const point = toCanvas(move.clientX, move.clientY);
      // The curve ends through the side the hovered node faces (or, over empty space,
      // the side the pointer leaves the source port through).
      const hovered = graph.nodes.find((n) => {
        if (n === node) return false;
        const p = pos(n);
        return point.x >= p.x && point.x <= p.x + NODE_W
          && point.y >= p.y && point.y <= p.y + NODE_H;
      });
      const endSide = hovered ? facingSide(hovered, point)
        : (Math.abs(point.x - a.x) > Math.abs(point.y - a.y)
          ? (point.x >= a.x ? 'right' : 'left')
          : (point.y >= a.y ? 'bottom' : 'top'));
      tempPath.setAttribute('d', pathBetween(a, side, point, endSide));
    };
    const onUp = (up) => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      const element = document.elementFromPoint(up.clientX, up.clientY);
      const portEl = element?.closest?.('.fc-port');
      const targetEl = element?.closest?.('.fc-node');
      const targetNode = targetEl
        ? graph.nodes.find((n) => n.key === targetEl.dataset.key) : null;
      tempPath.style.display = 'none';
      if (targetNode) {
        completeLinking(targetNode,
          portEl?.dataset.port || facingSide(targetNode, toCanvas(up.clientX, up.clientY)));
      } else {
        linking = null;
        render();
      }
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  function completeLinking(targetNode, toSide) {
    if (!linking || !targetNode) { linking = null; return; }
    const from = linking.from;
    const to = targetNode.key;
    const fromSide = linking.fromSide;
    const targetSide = SIDE_VEC[toSide] ? toSide : defaultSide(false);
    linking = null;
    if (from === to) { toast('A node cannot be connected to itself', 'err'); render(); return; }
    if (graph.edges.some((e) => e.from === from && e.to === to)) {
      toast('This connection already exists', 'err'); render(); return;
    }
    const link = isNote(from) || isNote(to);
    if (!link && reachable(to, from)) {
      toast('This edge would create a cycle — a flow must stay acyclic', 'err');
      render();
      return;
    }
    graph.edges.push({
      from, to,
      // a note is a sticky note — the line only says "this belongs together"
      condition: link ? 'always' : 'on_success',
      from_port: fromSide,
      to_port: targetSide,
    });
    if (link) {
      toast(isNote(from)
        ? `Dashed link — a note carries no flow, so “${labelOf(to)}” does not wait for it`
        : `Dashed link — a note carries no flow, so it does not depend on “${labelOf(from)}”`);
    }
    onChange?.();
    select({ type: 'edge', index: graph.edges.length - 1 });
  }

  // ------------------------------------------------------------------ zaznaczanie
  function paintSelection() {
    canvas.querySelectorAll('.fc-node').forEach((el) => {
      el.classList.toggle('sel', selNodes.has(el.dataset.key));
    });
    drawEdges();
  }

  function clearSelection() {
    selected = null;
    selNodes.clear();
    selEdges.clear();
  }

  /** A plain pick: one node or one edge, replacing whatever was selected. */
  function select(target, opts = {}) {
    clearSelection();
    selected = target;
    if (target?.type === 'node') selNodes.add(target.key);
    if (target?.type === 'edge') selEdges.add(target.index);
    paintSelection();
    if (!opts.keepInspector) renderInspector();
  }

  /** Ctrl/Cmd+click: this item joins (or leaves) the selection, nothing is lost. */
  function toggleSelect(target) {
    const isNode = target?.type === 'node';
    const set = isNode ? selNodes : selEdges;
    const value = isNode ? target.key : target.index;
    if (set.has(value)) {
      set.delete(value);
      if (selected?.type === target.type
        && (isNode ? selected.key === target.key : selected.index === target.index)) {
        selected = null;
      }
    } else {
      set.add(value);
      selected = target;
    }
    paintSelection();
    renderInspector();
  }

  function selectAll() {
    clearSelection();
    graph.nodes.forEach((n) => selNodes.add(n.key));
    graph.edges.forEach((e, i) => selEdges.add(i));
    paintSelection();
    renderInspector();
  }

  function selectionKeys() {
    const keys = new Set(selNodes);
    // A lone selected edge still means its two ends — deleting it is one thing, but
    // "group what I selected" should not come back empty.
    selEdges.forEach((index) => {
      const edge = graph.edges[index];
      if (edge) { keys.add(edge.from); keys.add(edge.to); }
    });
    return keys;
  }

  function selectionSize() {
    return selNodes.size + selEdges.size;
  }

  // ------------------------------------------------------------------ grupy
  // A group is a frame around some nodes: it selects them together, drags them as one
  // piece, collapses into a single tile — and can be saved to the library and dropped
  // into another flow.
  const GROUP_HEAD = 26;      // the strip with the name, also the drag handle
  const GROUP_PAD = { left: 16, right: 16, top: GROUP_HEAD + 4, bottom: 14 };

  function groupMembers(group) {
    const keys = new Set(group?.nodes || []);
    return graph.nodes.filter((n) => keys.has(n.key));
  }

  function groupOfNode(key) {
    return graph.groups.find((g) => (g.nodes || []).includes(key)) || null;
  }

  function hiddenByCollapse(key) {
    const group = groupOfNode(key);
    return group?.collapsed ? group : null;
  }

  function groupBox(group) {
    const members = groupMembers(group).map(pos);
    if (!members.length) return null;
    const left = Math.min(...members.map((p) => p.x));
    const top = Math.min(...members.map((p) => p.y));
    const right = Math.max(...members.map((p) => p.x + NODE_W));
    const bottom = Math.max(...members.map((p) => p.y + NODE_H));
    return {
      x: left - GROUP_PAD.left, y: top - GROUP_PAD.top,
      w: right - left + GROUP_PAD.left + GROUP_PAD.right,
      h: bottom - top + GROUP_PAD.top + GROUP_PAD.bottom,
    };
  }

  /** Collapsed: the group stands for its members as one small tile. */
  function groupTile(group) {
    const box = groupBox(group);
    if (!box) return null;
    return { x: box.x, y: box.y, w: Math.max(180, Math.min(box.w, 240)), h: GROUP_HEAD + 20 };
  }

  /** The rectangle an edge should attach to when its node is hidden inside a group. */
  function boxAnchor(box, towards) {
    const cx = box.x + box.w / 2;
    const cy = box.y + box.h / 2;
    if (Math.abs(towards.x - cx) >= Math.abs(towards.y - cy)) {
      return towards.x >= cx
        ? { x: box.x + box.w, y: cy, side: 'right' }
        : { x: box.x, y: cy, side: 'left' };
    }
    return towards.y >= cy
      ? { x: cx, y: box.y + box.h, side: 'bottom' }
      : { x: cx, y: box.y, side: 'top' };
  }

  function uniqueGroupId(base) {
    const start = slug(base || 'group', 'group');
    let id = start;
    let index = 2;
    while (graph.groups.some((g) => g.id === id)) id = `${start}_${index++}`;
    return id;
  }

  /** Put `keys` in a new group. A node belongs to one group, so it leaves the old one. */
  function addGroup(name, keys) {
    const members = [...new Set(keys)].filter((key) => graph.nodes.some((n) => n.key === key));
    if (!members.length) return null;
    const taken = new Set(members);
    graph.groups.forEach((g) => { g.nodes = (g.nodes || []).filter((k) => !taken.has(k)); });
    graph.groups = graph.groups.filter((g) => g.nodes.length);
    const label = String(name || '').trim() || 'Group';
    const group = { id: uniqueGroupId(label), name: label, nodes: members, collapsed: false };
    graph.groups.push(group);
    return group;
  }

  function groupHtml(group) {
    const box = group.collapsed ? groupTile(group) : groupBox(group);
    if (!box) return '';
    const count = (group.nodes || []).length;
    return `<div class="fc-group${group.collapsed ? ' collapsed' : ''}" data-group="${esc(group.id)}"
        style="left:${box.x}px;top:${box.y}px;width:${box.w}px;height:${box.h}px">
      <div class="fc-group-head" data-group-drag="${esc(group.id)}"
           title="Drag to move the whole group — click to select it">
        <button type="button" class="fc-group-chev" data-group-toggle="${esc(group.id)}"
          title="${group.collapsed ? 'Expand this group' : 'Collapse this group'}">${group.collapsed ? '▸' : '▾'}</button>
        <span class="fc-group-name">${esc(group.name)}</span>
        <span class="fc-group-count">${count}</span>
        <button type="button" class="fc-group-menu" data-group-menu="${esc(group.id)}"
          title="Group actions">…</button>
      </div>
    </div>`;
  }

  /** Frames follow their nodes — used while dragging instead of a full re-render. */
  function syncGroupFrames() {
    canvas.querySelectorAll('.fc-group').forEach((el) => {
      const group = graph.groups.find((g) => g.id === el.dataset.group);
      if (!group) return;
      const box = group.collapsed ? groupTile(group) : groupBox(group);
      if (!box) return;
      el.style.left = `${box.x}px`;
      el.style.top = `${box.y}px`;
      el.style.width = `${box.w}px`;
      el.style.height = `${box.h}px`;
    });
  }

  function bindGroups() {
    canvas.querySelectorAll('[data-group-toggle]').forEach((btn) => {
      btn.onclick = (event) => { event.stopPropagation(); toggleCollapse(btn.dataset.groupToggle); };
    });
    canvas.querySelectorAll('[data-group-menu]').forEach((btn) => {
      btn.onclick = (event) => {
        event.stopPropagation();
        const rect = btn.getBoundingClientRect();
        openGroupMenu(btn.dataset.groupMenu, rect.left, rect.bottom + 4);
      };
    });
    canvas.querySelectorAll('[data-group-drag]').forEach((handle) => {
      handle.addEventListener('pointerdown', (event) => startGroupDrag(event, handle.dataset.groupDrag));
    });
  }

  function selectGroup(group) {
    clearSelection();
    (group?.nodes || []).forEach((key) => selNodes.add(key));
    paintSelection();
    renderInspector();
  }

  function toggleCollapse(id) {
    const group = graph.groups.find((g) => g.id === id);
    if (!group) return;
    group.collapsed = !group.collapsed;
    onChange?.();
    render();
  }

  function startGroupDrag(event, id) {
    if (event.button !== 0) return;
    event.stopPropagation();
    const group = graph.groups.find((g) => g.id === id);
    if (!group) return;
    const movers = groupMembers(group);
    if (!movers.length) return;
    const origins = Object.fromEntries(movers.map((n) => [n.key, pos(n)]));
    const startX = event.clientX;
    const startY = event.clientY;
    let moved = false;

    const onMove = (move) => {
      const dx = (move.clientX - startX) / zoom;
      const dy = (move.clientY - startY) / zoom;
      if (!moved && (Math.abs(dx) > 2 || Math.abs(dy) > 2)) moved = true;
      movers.forEach((node) => {
        node.x = snap(origins[node.key].x + dx);
        node.y = snap(origins[node.key].y + dy);
        const el = canvas.querySelector(`.fc-node[data-key="${node.key}"]`);
        if (el) {
          el.style.left = `${node.x}px`;
          el.style.top = `${node.y}px`;
        }
      });
      syncGroupFrames();
      drawEdges();
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      if (moved) {
        onChange?.();
        render();
      } else {
        selectGroup(group);           // a click on the title = select the whole group
      }
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  function suggestGroupName(keys) {
    const members = keys.map((key) => graph.nodes.find((n) => n.key === key)).filter(Boolean);
    if (!members.length) return 'Group';
    const first = members[0].label || members[0].key;
    return members.length > 1 ? `${first} + ${members.length - 1}` : first;
  }

  /** "Group these nodes" — asks for the name, then draws the frame. */
  function groupSelectionInteractive() {
    const keys = [...selectionKeys()];
    if (!keys.length) {
      toast('Select the nodes to group first', 'err');
      return Promise.resolve(null);
    }
    return promptText({
      title: 'Group nodes',
      label: 'Group name',
      value: suggestGroupName(keys),
      hint: 'The frame drags and collapses as one piece, and can be saved to the library.',
      okLabel: 'Create group',
    }).then((name) => {
      if (!name) return null;
      const group = addGroup(name, keys);
      if (group) {
        onChange?.();
        render();
        selectGroup(group);
      }
      return group;
    });
  }

  function dissolveGroup(id, { withNodes = false } = {}) {
    const index = graph.groups.findIndex((g) => g.id === id);
    if (index < 0) return;
    const group = graph.groups[index];
    graph.groups.splice(index, 1);
    if (withNodes) {
      const keys = new Set(group.nodes || []);
      graph.nodes = graph.nodes.filter((n) => !keys.has(n.key));
      graph.edges = graph.edges.filter((e) => !keys.has(e.from) && !keys.has(e.to));
      clearSelection();
    }
    onChange?.();
    render();
  }

  function removeFromGroup(group, keys) {
    const drop = new Set(keys);
    group.nodes = (group.nodes || []).filter((k) => !drop.has(k));
    graph.groups = graph.groups.filter((g) => g.nodes.length);
    onChange?.();
    render();
  }

  async function renameGroup(group) {
    const name = await promptText({ title: 'Rename group', label: 'Group name',
                                    value: group.name, okLabel: 'Rename' });
    if (!name || name === group.name) return;
    group.name = name;
    onChange?.();
    render();
  }

  // ------------------------------------------------------------------ schowek i szablony
  /** The nodes of `keys` plus the edges and groups that live entirely inside them. */
  function payloadFromKeys(keys) {
    const wanted = new Set(keys);
    const nodes = graph.nodes.filter((n) => wanted.has(n.key))
      .map((n) => ({ ...n, position: pos(n) }));
    const nodeEdges = graph.edges.filter((e) => wanted.has(e.from) && wanted.has(e.to))
      .map((e) => ({ ...e }));
    const groups = graph.groups
      .filter((g) => (g.nodes || []).length && (g.nodes || []).every((k) => wanted.has(k)))
      .map((g) => ({ name: g.name, nodes: [...g.nodes] }));
    return { nodes, edges: nodeEdges, groups };
  }

  function copySelection() {
    const payload = payloadFromKeys(selectionKeys());
    if (!payload.nodes.length) return;
    CLIPBOARD = payload;
    toast(`${payload.nodes.length} node(s) copied — paste in this flow or another one`);
  }

  /**
   * Drop a piece of a graph onto the canvas: fresh keys (never a collision), the layout
   * and the prompts kept, the groups inside it recreated as frames.
   */
  function pastePayload(payload, at = null, { asGroup = null } = {}) {
    if (!payload?.nodes?.length) return [];
    const keyMap = {};
    payload.nodes.forEach((node) => { keyMap[node.key] = uniqueKey(node.label || node.key); });
    const xs = payload.nodes.map((n) => pos(n).x);
    const ys = payload.nodes.map((n) => pos(n).y);
    const minX = Math.min(...xs);
    const minY = Math.min(...ys);
    const origin = at || freeSpot();
    const dx = origin.x - minX;
    const dy = origin.y - minY;

    const created = payload.nodes.map((node) => {
      const copy = JSON.parse(JSON.stringify(node));
      copy.key = keyMap[node.key];
      copy.x = snap(pos(node).x + dx);
      copy.y = snap(pos(node).y + dy);
      delete copy.position;
      return copy;
    });
    graph.nodes.push(...created);
    (payload.edges || []).forEach((edge) => {
      if (keyMap[edge.from] && keyMap[edge.to]) {
        graph.edges.push({ ...edge, from: keyMap[edge.from], to: keyMap[edge.to] });
      }
    });
    if (asGroup) {
      addGroup(asGroup, created.map((n) => n.key));
    } else {
      (payload.groups || []).forEach((group) => {
        const keys = (group.nodes || []).map((k) => keyMap[k]).filter(Boolean);
        if (keys.length) addGroup(group.name, keys);
      });
    }
    clearSelection();
    created.forEach((n) => selNodes.add(n.key));
    onChange?.();
    render();
    return created;
  }

  function pasteClipboard(at = null) {
    if (!CLIPBOARD) { toast('Nothing copied yet', 'err'); return []; }
    return pastePayload(CLIPBOARD, at);
  }

  function duplicateSelection() {
    const payload = payloadFromKeys(selectionKeys());
    if (!payload.nodes.length) return;
    const xs = payload.nodes.map((n) => pos(n).x);
    const ys = payload.nodes.map((n) => pos(n).y);
    return pastePayload(payload, { x: Math.min(...xs) + 40, y: Math.min(...ys) + 40 });
  }

  /** Insert a group from the library — it arrives as a frame with the template's name. */
  function insertTemplate(template, at = null) {
    if (!template) return [];
    return pastePayload({ nodes: template.nodes || [], edges: template.edges || [], groups: [] },
                        at, { asGroup: template.name });
  }

  async function saveSelectionAsGroup() {
    if (!onSaveGroup) { toast('The group library is not available here', 'err'); return null; }
    const keys = [...selectionKeys()];
    if (!keys.length) { toast('Select the nodes to save first', 'err'); return null; }
    const name = await promptText({
      title: 'Save as a group',
      label: 'Group name',
      value: suggestGroupName(keys),
      hint: 'It lands in <b>Groups</b> on the left — drag it into any flow, also another one.',
      okLabel: 'Save to library',
    });
    if (!name) return null;
    const payload = payloadFromKeys(keys);
    return onSaveGroup({ name, description: '', nodes: payload.nodes, edges: payload.edges });
  }

  function saveGroupAsTemplate(group) {
    if (!onSaveGroup) { toast('The group library is not available here', 'err'); return null; }
    const payload = payloadFromKeys(group.nodes || []);
    if (!payload.nodes.length) return null;
    return onSaveGroup({ name: group.name, description: '', nodes: payload.nodes,
                         edges: payload.edges });
  }

  function renderTemplateList() {
    const box = host.querySelector('#fc-tpls');
    if (!box) return;
    box.innerHTML = templatesList.length ? templatesList.map((template) => `
      <div class="fc-agent fc-tpl" draggable="true" data-template="${esc(template.id)}"
           title="${esc(template.description || 'Drag onto the canvas to insert')}">
        <span class="fc-agent-ico">${icon('flow', 13)}</span>
        <span class="fc-agent-name">${esc(template.name)}</span>
        <span class="fc-dot tiny">${template.node_count ?? (template.nodes || []).length}</span>
      </div>`).join('')
      : '<p class="tiny faint">Select nodes → right-click → “Save selection as a group”.</p>';
    box.querySelectorAll('[data-template]').forEach((item) => {
      const template = templatesList.find((t) => t.id === item.dataset.template);
      if (!template) return;
      item.addEventListener('dragstart', (event) => {
        event.dataTransfer.setData('text/plain', `template:${template.id}`);
        event.dataTransfer.effectAllowed = 'copy';
      });
      item.addEventListener('dblclick', () => insertTemplate(template));
      item.addEventListener('contextmenu', (event) => {
        event.preventDefault();
        event.stopPropagation();
        openMenu(event.clientX, event.clientY, [
          { header: template.name },
          { label: 'Insert into this flow', onClick: () => insertTemplate(template) },
          { label: 'Rename…', onClick: async () => {
            const name = await promptText({ title: 'Rename group in the library',
                                            label: 'Group name', value: template.name,
                                            okLabel: 'Rename' });
            if (name && name !== template.name) await onRenameGroup?.(template, name);
          } },
          '-',
          { label: 'Delete from the library', danger: true, onClick: () => onDeleteGroup?.(template) },
        ]);
      });
    });
  }

  function setTemplates(list) {
    templatesList = list || [];
    renderTemplateList();
  }

  function disconnectNode(key) {
    const before = graph.edges.length;
    graph.edges = graph.edges.filter((e) => e.from !== key && e.to !== key);
    if (graph.edges.length === before) return;
    onChange?.();
    render();
  }

  // ------------------------------------------------------------------ menu kontekstowe
  function addNodeAt(kind, point, agentId = null, commandId = null) {
    return addNode(kind, agentId,
                   point ? snap(point.x - NODE_W / 2) : null,
                   point ? snap(point.y - NODE_H / 2) : null,
                   commandId);
  }

  /** One menu entry per predefined agent — the palette list, reachable from the canvas. */
  function agentEntries(point) {
    const items = [{ label: 'Empty agent node', icon: KINDS.agent.icon,
                     onClick: () => addNodeAt('agent', point) }];
    if (!(agents || []).length) return items;
    items.push('-');
    (agents || []).forEach((agent) => items.push({
      label: `${agent.emoji || ''} ${agent.name}`.trim(),
      hint: agent.engine || '',
      onClick: () => addNodeAt('agent', point, agent.id),
    }));
    return items;
  }

  /** One menu entry per predefined command (it keeps its text, timeout and machine). */
  function commandEntries(point) {
    const items = [{ label: 'Empty script node', icon: KINDS.script.icon,
                     onClick: () => addNodeAt('script', point) }];
    if (!(commands || []).length) return items;
    items.push('-');
    (commands || []).forEach((commandDef) => items.push({
      label: commandDef.name,
      hint: commandDef.runner_id ? 'remote' : '',
      onClick: () => addNodeAt('script', point, null, commandDef.id),
    }));
    return items;
  }

  /** One menu entry per group in the library — the same thing the palette drags in. */
  function templateEntries(point) {
    if (!templatesList.length) return null;
    return templatesList.map((template) => ({
      label: template.name,
      hint: String(template.node_count ?? (template.nodes || []).length),
      onClick: () => insertTemplate(template, point ? { x: snap(point.x), y: snap(point.y) } : null),
    }));
  }

  function openCanvasMenu(event) {
    const point = toCanvas(event.clientX, event.clientY);
    const count = selNodes.size;
    const groups = templateEntries(point);
    openMenu(event.clientX, event.clientY, [
      { header: 'Canvas' },
      { label: 'Add agent', icon: KINDS.agent.icon, submenu: agentEntries(point) },
      { label: 'Add approval', icon: KINDS.approval.icon, onClick: () => addNodeAt('approval', point) },
      { label: 'Add script', icon: KINDS.script.icon, submenu: commandEntries(point) },
      { label: 'Add note', icon: KINDS.note.icon, onClick: () => addNodeAt('note', point) },
      '-',
      { label: groups ? 'Insert a group from the library' : 'The group library is empty',
        icon: icon('flow', 13), submenu: groups || [], disabled: !groups },
      '-',
      { label: count > 1 ? `Group ${count} selected nodes…` : 'Group selected nodes…',
        hint: 'Ctrl+G', disabled: !count, onClick: groupSelectionInteractive },
      { label: 'Save selection as a group…', disabled: !count, onClick: saveSelectionAsGroup },
      '-',
      { label: 'Paste here', hint: 'Ctrl+V', disabled: !CLIPBOARD, onClick: () => pasteClipboard(point) },
      { label: 'Select all', hint: 'Ctrl+A', onClick: selectAll },
      '-',
      { label: 'Auto layout', onClick: autoLayout },
      { label: 'Fit to view', onClick: () => fitZoom() },
    ]);
  }

  function openNodeMenu(key, event) {
    if (!selNodes.has(key)) select({ type: 'node', key });
    const node = graph.nodes.find((n) => n.key === key);
    if (!node) return;
    const group = groupOfNode(key);
    const count = selNodes.size;
    openMenu(event.clientX, event.clientY, [
      { header: node.label || key },
      { label: count > 1 ? `Group ${count} selected nodes…` : 'Group this node…',
        hint: 'Ctrl+G', onClick: groupSelectionInteractive },
      { label: 'Save selection as a group…', onClick: saveSelectionAsGroup },
      group ? { label: `Take out of “${group.name}”`,
                onClick: () => removeFromGroup(group, [...selNodes]) } : null,
      '-',
      { label: 'Duplicate', hint: 'Ctrl+D', onClick: duplicateSelection },
      { label: 'Copy', hint: 'Ctrl+C', onClick: copySelection },
      { label: 'Disconnect all edges', onClick: () => disconnectNode(key) },
      '-',
      { label: count > 1 ? `Delete ${count} nodes` : 'Delete node', hint: 'Del',
        danger: true, onClick: deleteSelection },
    ]);
  }

  function reverseEdge(index) {
    const edge = graph.edges[index];
    if (!edge) return;
    const from = edge.from;
    const to = edge.to;
    graph.edges.splice(index, 1);
    const wouldCycle = reachable(from, to);        // any other path back closes a loop
    graph.edges.splice(index, 0, edge);
    if (wouldCycle) {
      toast('Reversing this edge would create a cycle', 'err');
      return;
    }
    edge.from = to;
    edge.to = from;
    const port = edge.from_port;
    edge.from_port = edge.to_port;
    edge.to_port = port;
    onChange?.();
    render();
  }

  function openEdgeMenu(index, event) {
    if (!selEdges.has(index)) select({ type: 'edge', index });
    const edge = graph.edges[index];
    if (!edge) return;
    if (isLink(edge)) {                       // an annotation: nothing to configure
      const noteKey = isNote(edge.from) ? edge.from : edge.to;
      const otherKey = noteKey === edge.from ? edge.to : edge.from;
      openMenu(event.clientX, event.clientY, [
        { header: `${labelOf(noteKey)} ↔ ${labelOf(otherKey)}` },
        { label: 'Annotation — a note carries no flow', disabled: true },
        { label: 'Delete the link', danger: true, onClick: () => {
          selEdges.clear();
          selNodes.clear();
          selEdges.add(index);
          deleteSelection();
        } },
      ]);
      return;
    }
    const condition = edge.condition || 'always';
    const custom = !['always', 'on_success', 'on_failure'].includes(condition);
    const setCondition = (value) => {
      edge.condition = value;
      onChange?.();
      drawEdges();
      renderInspector();
    };
    const mark = (value) => (condition === value ? icon('check', 12) : '');
    openMenu(event.clientX, event.clientY, [
      { header: `${edge.from} → ${edge.to}` },
      { label: 'always', icon: mark('always'), onClick: () => setCondition('always') },
      { label: 'when the previous one succeeded', icon: mark('on_success'),
        onClick: () => setCondition('on_success') },
      { label: 'when the previous one failed', icon: mark('on_failure'),
        onClick: () => setCondition('on_failure') },
      { label: 'expression…', icon: custom ? icon('check', 12) : '',
        onClick: async () => {
          const expression = await promptText({
            title: 'Transition condition',
            label: 'Expression',
            value: custom ? condition : '',
            placeholder: "nodes.review.output.verdict == 'changes'",
            hint: 'Available: <span class="mono">nodes.&lt;key&gt;.output</span>, <span class="mono">inputs.…</span>',
            mono: true,
            okLabel: 'Use it',
          });
          if (expression) setCondition(expression);
        } },
      '-',
      { label: 'Reverse direction', onClick: () => reverseEdge(index) },
      { label: 'Delete transition', danger: true, onClick: () => {
        selEdges.clear();
        selNodes.clear();
        selEdges.add(index);
        deleteSelection();
      } },
    ]);
  }

  function openGroupMenu(id, x, y) {
    const group = graph.groups.find((g) => g.id === id);
    if (!group) return;
    const count = (group.nodes || []).length;
    openMenu(x, y, [
      { header: `Group: ${group.name}` },
      { label: 'Select its nodes', onClick: () => selectGroup(group) },
      { label: group.collapsed ? 'Expand' : 'Collapse', onClick: () => toggleCollapse(id) },
      { label: 'Rename…', onClick: () => renameGroup(group) },
      '-',
      // The group already has a name — it lands in the library under it (the palette
      // menu renames it if another name is wanted).
      { label: `Save “${group.name}” to the group library`,
        onClick: () => saveGroupAsTemplate(group) },
      { label: `Remove the frame (keep ${count} nodes)`, onClick: () => dissolveGroup(id) },
      '-',
      { label: 'Delete the group and its nodes', danger: true,
        onClick: () => dissolveGroup(id, { withNodes: true }) },
    ]);
  }

  /** Shift+drag on the background: everything the rectangle touches gets selected. */
  function startMarquee(event) {
    const start = toCanvas(event.clientX, event.clientY);
    const additive = event.ctrlKey || event.metaKey;
    const baseNodes = new Set(selNodes);
    const baseEdges = new Set(selEdges);
    const rubber = document.createElement('div');
    rubber.className = 'fc-marquee';
    canvas.appendChild(rubber);

    const onMove = (move) => {
      const point = toCanvas(move.clientX, move.clientY);
      const x = Math.min(start.x, point.x);
      const y = Math.min(start.y, point.y);
      const w = Math.abs(point.x - start.x);
      const h = Math.abs(point.y - start.y);
      rubber.style.left = `${x}px`;
      rubber.style.top = `${y}px`;
      rubber.style.width = `${w}px`;
      rubber.style.height = `${h}px`;

      selNodes.clear();
      selEdges.clear();
      if (additive) {
        baseNodes.forEach((key) => selNodes.add(key));
        baseEdges.forEach((index) => selEdges.add(index));
      }
      const touches = (box) => box.x + box.w >= x && box.x <= x + w
        && box.y + box.h >= y && box.y <= y + h;
      graph.nodes.forEach((node) => {
        const p = pos(node);
        if (touches({ x: p.x, y: p.y, w: NODE_W, h: NODE_H })) selNodes.add(node.key);
      });
      // a collapsed group is picked through its tile
      graph.groups.forEach((group) => {
        const tile = group.collapsed ? groupTile(group) : null;
        if (tile && touches(tile)) (group.nodes || []).forEach((key) => selNodes.add(key));
      });
      graph.edges.forEach((edge, index) => {
        if (selNodes.has(edge.from) && selNodes.has(edge.to)) selEdges.add(index);
      });
      paintSelection();
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      rubber.remove();
      renderInspector();
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  // Right-click: the menu belongs to whatever sits under the cursor.
  stage.addEventListener('contextmenu', (event) => {
    event.preventDefault();
    event.stopPropagation();
    const nodeEl = event.target.closest?.('.fc-node');
    const edgeEl = event.target.closest?.('[data-edge]');
    const groupEl = event.target.closest?.('.fc-group');
    if (nodeEl) return openNodeMenu(nodeEl.dataset.key, event);
    if (edgeEl) return openEdgeMenu(Number(edgeEl.dataset.edge), event);
    if (groupEl) return openGroupMenu(groupEl.dataset.group, event.clientX, event.clientY);
    return openCanvasMenu(event);
  });

  // ------------------------------------------------------------------ paleta
  host.querySelectorAll('.fc-pal-item').forEach((item) => {
    item.addEventListener('dragstart', (event) => {
      event.dataTransfer.setData('text/plain', `kind:${item.dataset.kind}`);
      event.dataTransfer.effectAllowed = 'copy';
    });
    item.addEventListener('dblclick', () => addNode(item.dataset.kind, null));
  });
  host.querySelectorAll('.fc-agent[data-agent]').forEach((item) => {
    item.addEventListener('dragstart', (event) => {
      event.dataTransfer.setData('text/plain', `agent:${item.dataset.agent}`);
      event.dataTransfer.effectAllowed = 'copy';
    });
    item.addEventListener('dblclick', () => addNode('agent', item.dataset.agent));
  });
  host.querySelectorAll('.fc-agent[data-command]').forEach((item) => {
    item.addEventListener('dragstart', (event) => {
      event.dataTransfer.setData('text/plain', `command:${item.dataset.command}`);
      event.dataTransfer.effectAllowed = 'copy';
    });
    item.addEventListener('dblclick', () => addNode('script', null, null, null,
                                                    item.dataset.command));
  });

  stage.addEventListener('dragover', (event) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    stage.classList.add('drop-target');
  });
  stage.addEventListener('dragleave', () => stage.classList.remove('drop-target'));
  stage.addEventListener('drop', (event) => {
    event.preventDefault();
    stage.classList.remove('drop-target');
    const raw = event.dataTransfer.getData('text/plain') || '';
    const [kindTag, value] = raw.split(':');
    const point = toCanvas(event.clientX, event.clientY);
    const x = point.x - NODE_W / 2;
    const y = point.y - NODE_H / 2;
    if (kindTag === 'agent') addNode('agent', value, x, y);
    else if (kindTag === 'command') addNode('script', null, x, y, value);
    else if (kindTag === 'kind') addNode(value, null, x, y);
    else if (kindTag === 'template') {
      insertTemplate(templatesList.find((t) => t.id === value), { x: snap(x), y: snap(y) });
    }
  });

  // The background: a click clears the selection, a drag pans the diagram — the same
  // way the other node editors do it.
  stage.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    if (event.target.closest('.fc-node, .fc-edge, .fc-zoom, .fc-group-head, .fc-group-menu')) return;
    if (event.shiftKey) {                 // Shift+drag marks everything in the rectangle
      event.preventDefault();
      startMarquee(event);
      return;
    }
    const startX = event.clientX;
    const startY = event.clientY;
    const scrollX = stage.scrollLeft;
    const scrollY = stage.scrollTop;
    let moved = false;
    stage.classList.add('panning');
    const onMove = (move) => {
      const dx = move.clientX - startX;
      const dy = move.clientY - startY;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) moved = true;
      stage.scrollLeft = scrollX - dx;
      stage.scrollTop = scrollY - dy;
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      stage.classList.remove('panning');
      if (!moved) {
        clearSelection();
        paintSelection();
        renderInspector();
      }
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  });

  host.querySelector('[data-dir]').onclick = (event) => {
    // The toggle relayouts in the new direction — `layoutGraph` would restore it,
    // so it is passed explicitly.
    const next = direction === 'tb' ? 'lr' : 'tb';
    event.currentTarget.textContent = next === 'tb' ? '↕' : '↔';
    layoutGraph(graph, next);
    onChange?.();
    render();
    fitZoom();
  };

  /** Zoom so the canvas point under (clientX, clientY) stays under the cursor. */
  function zoomAt(clientX, clientY, next) {
    const target = Math.min(1.6, Math.max(0.35, Number(next.toFixed(2))));
    if (target === zoom) return;
    const rect = stage.getBoundingClientRect();
    const sx = clientX - rect.left;
    const sy = clientY - rect.top;
    const canvasX = (stage.scrollLeft + sx) / zoom;
    const canvasY = (stage.scrollTop + sy) / zoom;
    applyZoom(target);
    stage.scrollLeft = canvasX * target - sx;
    stage.scrollTop = canvasY * target - sy;
  }

  host.querySelectorAll('[data-zoom]').forEach((btn) => {
    btn.onclick = () => {
      const rect = stage.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const action = btn.dataset.zoom;
      if (action === 'in') zoomAt(cx, cy, zoom + 0.15);
      else if (action === 'out') zoomAt(cx, cy, zoom - 0.15);
      else fitZoom();
    };
  });

  // The wheel is the zoom, the way it is in the node editors — no modifier needed.
  stage.addEventListener('wheel', (event) => {
    event.preventDefault();
    const factor = event.deltaY < 0 ? 1.1 : 1 / 1.1;
    zoomAt(event.clientX, event.clientY, zoom * factor);
  }, { passive: false });

  // ------------------------------------------------------------------ operacje
  function uniqueKey(base) {
    let key = slug(base);
    let index = 2;
    while (graph.nodes.some((n) => n.key === key)) key = `${slug(base)}_${index++}`;
    return key;
  }

  /** Free spot on the canvas — a new node never covers the existing ones. */
  function freeSpot() {
    const taken = graph.nodes.map((n) => pos(n));
    const collides = (x, y) => taken.some((p) =>
      Math.abs(p.x - x) < NODE_W + 24 && Math.abs(p.y - y) < NODE_H + 24);
    if (direction === 'tb') {
      for (let column = 0; column < 6; column += 1) {
        for (let row = 0; row < 12; row += 1) {
          const x = snap(70 + column * (NODE_W + 70));
          const y = snap(40 + row * (NODE_H + 56));
          if (!collides(x, y)) return { x, y };
        }
      }
    }
    for (let row = 0; row < 8; row += 1) {
      for (let column = 0; column < 8; column += 1) {
        const x = snap(60 + column * (NODE_W + 90));
        const y = snap(50 + row * (NODE_H + 46));
        if (!collides(x, y)) return { x, y };
      }
    }
    return { x: 60, y: 50 };
  }

  function addNode(kind, agentId = null, x = null, y = null, commandId = null) {
    const agent = agentId ? agentsById[agentId] : null;
    const commandDef = commandId ? commandsById[commandId] : null;
    const label = agent ? agent.name
      : commandDef ? commandDef.name : KINDS[kind].label;
    const spot = (x === null || y === null) ? freeSpot() : { x, y };
    const node = {
      key: uniqueKey(label), kind, label,
      x: snap(spot.x),
      y: snap(spot.y),
    };
    if (kind === 'agent') {
      node.agent_id = agentId || agents?.[0]?.id || null;
      // An agent that carries a prompt in its definition hands it to the node.
      node.prompt = agentPrompt(agentsById[node.agent_id]) || (agentId ? DEFAULT_TASK_PROMPT : '');
      node.output_schema = null;
      node.join = 'all';
      node.effort = EFFORT_INHERIT;   // the agent's effort; the inspector can pin one here
    }
    if (kind === 'approval') node.message = 'Approve the result of the previous step.';
    if (kind === 'script') {
      // A predefined command: the node points at the definition (text, timeout
      // and machine live there); `command` is only the display snapshot.
      node.command = commandDef ? commandDef.command : 'git status --short';
      if (commandDef) node.command_id = commandDef.id;
    }
    if (kind === 'note') {
      node.note = 'A sticky note for humans — it is never executed and the flow does not pass through it.';
    }
    graph.nodes.push(node);
    onChange?.();
    render();
    select({ type: 'node', key: node.key });
    // a new node may land outside the view — scroll the canvas to it
    canvas.querySelector(`.fc-node[data-key="${node.key}"]`)
      ?.scrollIntoView({ block: 'center', inline: 'center' });
    return node;
  }

  /** Delete everything selected: the marked edges and the marked nodes with their edges. */
  function deleteSelection() {
    const keys = new Set(selNodes);
    const deadEdges = new Set([...selEdges].map((index) => graph.edges[index]).filter(Boolean));
    if (!keys.size && !deadEdges.size) return;
    if (keys.size) {
      graph.nodes = graph.nodes.filter((n) => !keys.has(n.key));
      graph.edges = graph.edges.filter((e) => !keys.has(e.from) && !keys.has(e.to));
      graph.groups.forEach((g) => { g.nodes = (g.nodes || []).filter((k) => !keys.has(k)); });
      graph.groups = graph.groups.filter((g) => g.nodes.length);
    }
    graph.edges = graph.edges.filter((e) => !deadEdges.has(e));
    clearSelection();
    onChange?.();
    render();
  }

  const deleteSelected = deleteSelection;   // the name the inspector buttons use

  // ------------------------------------------------------------------ layout
  // A layered (Sugiyama-style) layout: nodes stand in columns by their depth, each
  // column is ordered to keep the edges short (barycentre sweeps), the columns are
  // centred on their neighbours, and — when the graph fits — the columns are wrapped
  // into several bands, so the stage is filled instead of one long row of nodes.
  const LAYOUT_MARGIN = 40;
  const LAYOUT_GAP = { tb: { col: 70, row: 56 }, lr: { col: 90, row: 46 } };

  /** The box of a node in the current direction: `cross` runs across the columns. */
  function nodeSpan(key, byKey) {
    const node = byKey[key];
    const lines = String(node?.label || key || '').split('\n').length;
    const cross = direction === 'tb' ? NODE_W : Math.max(NODE_H, 40 + lines * 16);
    const depth = direction === 'tb' ? Math.max(NODE_H, 40 + lines * 16) : NODE_W;
    return { cross, depth };
  }

  function layoutGraph(target = graph, dir = direction) {
    const previous = graph;
    const previousDirection = direction;
    direction = dir;
    graph = target;
    try {
      const groups = levels();
      const levelNums = Object.keys(groups).map(Number).sort((a, b) => a - b);
      const byKey = Object.fromEntries(graph.nodes.map((n) => [n.key, n]));
      const spanOf = {};
      graph.nodes.forEach((n) => { spanOf[n.key] = nodeSpan(n.key, byKey); });
      const span = (key) => spanOf[key]?.cross ?? NODE_W;
      const predsOf = (key) => graph.edges.filter((e) => e.to === key).map((e) => e.from);
      const succsOf = (key) => graph.edges.filter((e) => e.from === key).map((e) => e.to);
      const gaps = LAYOUT_GAP[direction] || LAYOUT_GAP.tb;

      // 1. Depth of every node (cycles break wherever `levels` gives up). A node
      //    with no edges joins the column of its deepest predecessor, or the last one.
      const levelOf = {};
      levelNums.forEach((level) => groups[level].forEach((n) => { levelOf[n.key] = level; }));
      const lastLevel = levelNums[levelNums.length - 1] ?? 0;
      graph.nodes.forEach((node) => {
        if (levelOf[node.key] !== undefined) return;
        const preds = predsOf(node.key).map((p) => levelOf[p]).filter((l) => l !== undefined);
        levelOf[node.key] = preds.length ? Math.max(...preds) : lastLevel;
      });

      // 2. Order inside each level — barycentre sweeps of the neighbours, down and up.
      const order = {};
      levelNums.forEach((level) => { order[level] = []; });
      graph.nodes.forEach((node) => order[levelOf[node.key]].push(node.key));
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
        levelNums.forEach((level) => {
          order[level] = sweep(order[level],
            (k) => predsOf(k).filter((p) => levelOf[p] === level - 1));
        });
        for (let i = levelNums.length - 2; i >= 0; i -= 1) {
          order[levelNums[i]] = sweep(order[levelNums[i]],
            (k) => succsOf(k).filter((s) => levelOf[s] === levelNums[i] + 1));
        }
      }

      // 3. Cross position of every node: as close to the average of its neighbours as
      //    the spacing between the nodes of the column allows. Every column is laid
      //    out as a whole (slots of its widest node, then each node centred in its
      //    slot), so nodes of different heights cannot overlap.
      const start = {};
      levelNums.forEach((level) => {
        let cursor = LAYOUT_MARGIN;
        order[level].forEach((key) => {
          start[key] = cursor;
          cursor += span(key) + gaps.col;
        });
      });
      const cross = { ...start };
      for (let pass = 0; pass < 6; pass += 1) {
        const down = pass % 2 === 0;
        const passLevels = down ? levelNums : [...levelNums].reverse();
        passLevels.forEach((level) => {
          const refsOf = down ? predsOf : succsOf;
          const keys = order[level];
          const slot = Math.max(...keys.map(span));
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
          keys.forEach((key) => { cross[key] = Math.max(LAYOUT_MARGIN, cross[key]); });
        });
      }

      // 4. Wrap the columns into bands so the stage is used across, not just along.
      const columns = levelNums.map((level) => ({
        keys: order[level],
        cross: Math.max(...order[level].map((key) => span(key))),
        depth: Math.max(...order[level].map((key) => spanOf[key].depth)),
      }));
      const usableW = Math.max(640, (stage.clientWidth || 900) - 2 * LAYOUT_MARGIN);
      const usableH = Math.max(470, (stage.clientHeight || 600) - 2 * LAYOUT_MARGIN);
      const limit = direction === 'tb' ? usableW : usableH;
      const bands = [];
      let band = [];
      let bandCross = 0;
      const addColumn = (column) => {
        if (band.length && bandCross + gaps.col + column.cross > limit) {
          bands.push({ columns: band, cross: bandCross });
          band = [];
          bandCross = 0;
        }
        band.push(column);
        bandCross += (band.length > 1 ? gaps.col : 0) + column.cross;
      };
      columns.forEach(addColumn);
      if (band.length) bands.push({ columns: band, cross: bandCross });
      // One band that is far wider than the stage allows: split it in half.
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

      // 5. Place: within a band every column is centred on its neighbours. A wrapped
      //    band starts at the width of the stage, the next one below the previous band.
      const bandBase = direction === 'tb' ? limit : usableH;
      let origin = LAYOUT_MARGIN;
      let bandIndex = 0;
      bands.forEach((b) => {
        const offset = bandIndex > 0 ? bandBase * bandIndex + LAYOUT_MARGIN : 0;
        const centres = [];
        b.columns.forEach((column, index) => {
          if (!index) { centres.push(LAYOUT_MARGIN); return; }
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
            centres[index] = Math.max(LAYOUT_MARGIN, centres[index]);
          });
        }
        const bandDepth = Math.max(...b.columns.map((c) => c.depth));
        let cursor = origin;
        b.columns.forEach((column, index) => {
          const centre = centres[index];
          let along = cursor + bandDepth / 2 - column.depth / 2;
          column.keys.forEach((key) => {
            const node = byKey[key];
            if (!node) return;
            const s = spanOf[key];
            // The cross axis (centre) holds the column; the main axis (`along`) runs
            // through the band — x/y depend only on the direction.
            const midAlong = along + s.depth / 2;
            const main = snap(midAlong - s.depth / 2) + offset;
            const side = snap(centre + (s.cross - s.depth) / 2);
            if (direction === 'tb') { node.x = side; node.y = main; }
            else { node.x = main; node.y = side; }
            along += s.depth + gaps.row;
          });
        });
        origin += bandDepth + gaps.row;
        bandIndex += 1;
      });

      // 6. Safety net: a node still overlapping another one (an irregular column —
      //    several predecessors on different levels) steps down until it is free.
      const boxes = () => graph.nodes.map((n) => {
        const s = spanOf[n.key];
        const w = direction === 'tb' ? s.cross : s.depth;
        const h = direction === 'tb' ? s.depth : s.cross;
        return { key: n.key, x: n.x, y: n.y, w, h };
      });
      const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w
        && a.y < b.y + b.h && b.y < a.y + a.h;
      for (let round = 0; round < 12; round += 1) {
        const list = boxes();
        const hit = list.find((a, i) => list.slice(i + 1).some((b) => overlaps(a, b)));
        if (!hit) break;
        const node = byKey[hit.key];
        const step = direction === 'tb' ? LAYOUT_GAP.row : LAYOUT_GAP.col;
        const others = list.filter((b) => b.key !== hit.key);
        const move = (y) => others.every((b) => !overlaps({ ...hit, y }, b));
        let next = hit.y + hit.h + step;
        while (!move(next)) next += step;
        // Move the node, or — when the main axis is the x axis — its whole column.
        if (direction === 'tb') node.y = next;
        else {
          const shift = next - hit.y;
          order[levelOf[hit.key]]?.forEach((key) => { if (byKey[key]) byKey[key].x += shift; });
        }
      }
    } finally {
      graph = previous;
      direction = previousDirection;
    }
    return target;
  }
  function autoLayout() {
    layoutGraph();
    onChange?.();
    render();
    zoomed = false;      // after re-layouting, show the whole graph
    fitZoom();
    zoomed = true;
  }

  // ------------------------------------------------------------------ inspektor
  function field(label, inner, hint = '') {
    return `<label class="field"><span class="lbl">${label}</span>${inner}${
      hint ? `<span class="hint">${hint}</span>` : ''}</label>`;
  }

  /** What the node's effort dropdown means right now — shown under it. */
  function nodeEffortHint(node, agent) {
    const value = nodeEffortValue(node);
    if (value === EFFORT_INHERIT) {
      return agent
        ? `Follows the agent definition — currently <b>${esc(agent.effort || 'the CLI default')}</b>. `
          + 'Pick a level to pin it on this node only.'
        : 'Follows the agent definition — pick an agent first.';
    }
    if (!value) return 'This node runs at the <b>CLI default</b>, ignoring the agent\'s level.';
    return `Pinned on this node (the agent's level: <b>${esc(agent?.effort || 'the CLI default')}</b>).`;
  }

  function renderInspector() {
    // A field being typed into (the textarea, the schema) is about to be replaced by
    // this very re-render — commit its value first, or the keystrokes are lost.
    commitFocusedField();
    // The sets decide what the inspector is about; `selected` only names the last item.
    if (selNodes.size + selEdges.size > 1) {
      const nodes = selNodes.size;
      const edges = selEdges.size;
      inspector.innerHTML = `<h4>Selection</h4>
        <p class="tiny"><b>${nodes}</b> node(s)${edges ? ` · <b>${edges}</b> edge(s)` : ''}</p>
        <p class="tiny faint">Ctrl+click adds and removes items, Shift+drag on the background
        marks a rectangle. A group becomes a frame you can collapse and drag as one piece.</p>
        <div class="fc-insp-actions">
          <button class="btn small" id="fc-group-sel">Group these nodes…</button>
          <button class="btn small ghost" id="fc-save-group">Save as group…</button>
          <button class="btn small ghost" id="fc-copy-sel">Copy</button>
          <button class="btn small danger" id="fc-del-sel">Delete selection</button>
        </div>`;
      inspector.querySelector('#fc-group-sel').onclick = () => groupSelectionInteractive();
      inspector.querySelector('#fc-save-group').onclick = () => saveSelectionAsGroup();
      inspector.querySelector('#fc-copy-sel').onclick = () => copySelection();
      inspector.querySelector('#fc-del-sel').onclick = () => deleteSelection();
      return;
    }
    if (selNodes.size === 1) selected = { type: 'node', key: [...selNodes][0] };
    else if (selEdges.size === 1) selected = { type: 'edge', index: [...selEdges][0] };
    else selected = null;
    if (!selected) {
      inspector.innerHTML = `<div class="fc-insp-empty">
        <h4>Nothing selected</h4>
        <p class="tiny faint">Click a node to edit its properties, or an edge to change
        the transition condition.</p>
        <p class="tiny faint">Add nodes by dragging them from the left column —
        including specific agents.</p>
        <p class="tiny faint">Shortcuts: <b>Delete</b> removes the selection,
        <b>Ctrl/Cmd+S</b> saves the flow, <b>Ctrl+click</b> marks several nodes,
        <b>Shift+drag</b> marks a rectangle, <b>Ctrl+G</b> groups them,
        <b>right-click</b> opens the menu of whatever is under the cursor.</p>
      </div>`;
      return;
    }

    if (selected.type === 'edge') {
      const edge = graph.edges[selected.index];
      if (!edge) { selected = null; return renderInspector(); }
      const from = graph.nodes.find((n) => n.key === edge.from);
      const to = graph.nodes.find((n) => n.key === edge.to);
      if (isLink(edge)) {
        const note = isNote(edge.from) ? from : to;
        const other = note === from ? to : from;
        inspector.innerHTML = `<h4>Annotation</h4>
          <p class="fc-edge-desc"><b>${esc(note?.label || note?.key || '')}</b>
            <span class="faint">↔</span> <b>${esc(other?.label || other?.key || '')}</b></p>
          <p class="tiny faint">A note is a sticky note: it is never executed, so this
          line is only a dashed hint that the two belong together — no direction, no
          condition, and the flow does not pass through it. Connect the nodes directly
          if you want a real dependency.</p>
          <button class="btn small danger" id="fc-del-link" style="margin-top:10px">Delete the link</button>`;
        inspector.querySelector('#fc-del-link').onclick = deleteSelected;
        return;
      }
      const custom = !['always', 'on_success', 'on_failure'].includes(edge.condition || 'always');
      inspector.innerHTML = `<h4>Transition</h4>
        <p class="fc-edge-desc"><b>${esc(from?.label || edge.from)}</b>
          <span class="faint">→</span> <b>${esc(to?.label || edge.to)}</b></p>
        ${field('Condition', `
          <select id="fc-cond">
            <option value="always" ${!custom && edge.condition !== 'on_success' && edge.condition !== 'on_failure' ? 'selected' : ''}>always</option>
            <option value="on_success" ${edge.condition === 'on_success' ? 'selected' : ''}>when the previous one succeeded</option>
            <option value="on_failure" ${edge.condition === 'on_failure' ? 'selected' : ''}>when the previous one failed</option>
            <option value="custom" ${custom ? 'selected' : ''}>expression…</option>
          </select>`)}
        <div id="fc-cond-custom" style="${custom ? '' : 'display:none'}">
          ${field('Expression', `<input type="text" id="fc-cond-expr" class="mono"
              value="${esc(custom ? edge.condition : '')}"
              placeholder="nodes.review.output.verdict == 'changes'">`,
            'Available: <span class="mono">nodes.&lt;key&gt;.output</span>, <span class="mono">inputs.…</span>')}
        </div>
        <button class="btn small danger" id="fc-del-edge" style="margin-top:10px">Delete transition</button>`;

      const condSelect = inspector.querySelector('#fc-cond');
      const customBox = inspector.querySelector('#fc-cond-custom');
      const applyCondition = (value) => {
        edge.condition = value;
        onChange?.();
        drawEdges();
      };
      condSelect.onchange = () => {
        if (condSelect.value === 'custom') {
          customBox.style.display = '';
          inspector.querySelector('#fc-cond-expr').focus();
          applyCondition(inspector.querySelector('#fc-cond-expr').value || 'true');
        } else {
          customBox.style.display = 'none';
          applyCondition(condSelect.value);
        }
      };
      inspector.querySelector('#fc-cond-expr').onchange = (event) => {
        applyCondition(event.target.value.trim() || 'true');
      };
      inspector.querySelector('#fc-del-edge').onclick = deleteSelected;
      return;
    }

    const node = graph.nodes.find((n) => n.key === selected.key);
    if (!node) { selected = null; return renderInspector(); }
    const incoming = graph.edges.filter((e) => e.to === node.key);
    const others = graph.nodes.filter((n) => n.key !== node.key);

    const kindFields = node.kind === 'agent' ? `
        ${field('Agent', `<select id="fc-agent">
          <option value="">— select —</option>
          ${(agents || []).map((a) => `<option value="${a.id}" ${node.agent_id === a.id ? 'selected' : ''}>
            ${esc(a.emoji || '')} ${esc(a.name)}${a.runner_id ? ' (remote)' : ''}</option>`).join('')}
        </select>`, agentPrompt(agentsById[node.agent_id])
          ? 'The agent\'s own prompt from its definition fills in "Polecenie".'
          : 'This agent has no prompt — the node keeps its own text.')}
        ${field('Polecenie', `<textarea id="fc-prompt" style="min-height:130px">${esc(node.prompt || '')}</textarea>`,
          'Variables: <span class="mono">{{ inputs.task }}</span>, <span class="mono">{{ nodes.key.output }}</span>'
          + (others.length ? `<div class="fc-vars">${others.map((o) =>
            `<button class="chip fc-var" data-var="${esc(o.key)}">${esc(o.key)}</button>`).join('')}</div>` : ''))}
        ${field('Reasoning effort', effortSelect('fc-effort', nodeEffortValue(node), node.agent_id),
          nodeEffortHint(node, agentsById[node.agent_id]))}
        ${field('Structured output (JSON Schema, optional)',
          `<textarea id="fc-schema" class="mono" style="min-height:90px">${esc(
            node.output_schema ? JSON.stringify(node.output_schema, null, 2) : '')}</textarea>`,
          'When set, the <span class="mono">output</span> of this node is an object available to the following steps.')}
    ` : node.kind === 'approval' ? `
        ${field('Message', `<textarea id="fc-message" style="min-height:80px">${esc(node.message || '')}</textarea>`,
          'The flow stops here until a human clicks "Approve".')}
    ` : node.kind === 'script' ? (() => {
      const def = node.command_id ? commandsById[node.command_id] : null;
      const machineHint = def
        ? `Runs on: <b>${def.runner_id ? `🖥️ ${esc(def.runner_name || 'a remote machine')}` : 'this machine'}</b>`
          + ` · timeout ${def.timeout_s}s · the definition in the Commands tab is the source of truth.`
        : node.command_id
          ? '⚠ The referenced command no longer exists — pick another one or detach this node.'
          : 'Runs inside the working tree of the flow run (shell), on this machine.';
      return `
        ${field('Predefined command', `<select id="fc-cmdbase">
          <option value="" ${node.command_id ? '' : 'selected'}>— this node's own command —</option>
          ${node.command_id && !def ? `<option value="${esc(node.command_id)}" selected>⚠ missing command</option>` : ''}
          ${(commands || []).map((c) => `<option value="${c.id}" ${node.command_id === c.id ? 'selected' : ''}>${esc(c.name)}${c.runner_id ? ' 🖥' : ''}</option>`).join('')}
        </select>`, def
          ? 'The text, the timeout and <b>the machine</b> come from the definition.'
          : 'Pick a command from the library — or type an ad-hoc one below.')}
        ${field('Komenda', def
          ? `<textarea id="fc-command" readonly style="min-height:90px">${esc(def.command)}</textarea>`
          : `<input type="text" id="fc-command" class="mono" value="${esc(node.command || '')}">`,
          machineHint)}
      `;
    })() : `
        ${field('Note text', `<textarea id="fc-note" style="min-height:80px">${esc(node.note || '')}</textarea>`,
          'The node is skipped during execution — it only documents the graph.')}
    `;

    inspector.innerHTML = `<h4>Node</h4>
      ${field('Label', `<input type="text" id="fc-label" value="${esc(node.label || '')}">`)}
      ${field('Key (used in templates)', `<input type="text" id="fc-key" class="mono" value="${esc(node.key)}">`,
        'Renaming the key rewires the references in the edges.')}
      ${kindFields}
      ${incoming.length > 1 ? field('Behaviour with multiple inputs', `
        <select id="fc-join">
          <option value="all" ${node.join !== 'any' ? 'selected' : ''}>wait for every branch</option>
          <option value="any" ${node.join === 'any' ? 'selected' : ''}>start on the first finished branch</option>
        </select>`, 'Matters when the node collects results from several parallel branches.') : ''}
      <div class="fc-insp-actions">
        <button class="btn small danger" id="fc-del-node">Delete node</button>
      </div>`;

    const bind = (id, prop, transform = (v) => v) => {
      const el = inspector.querySelector(id);
      if (!el) return;
      el.onchange = () => {
        node[prop] = transform(el.value);
        onChange?.();
        render();
      };
    };
    bind('#fc-label', 'label');
    bind('#fc-prompt', 'prompt');
    bind('#fc-message', 'message');
    bind('#fc-command', 'command');
    bind('#fc-note', 'note');
    bind('#fc-join', 'join');

    // Agent node: picking an agent drops its own prompt into "Polecenie", so the node
    // does not have to be filled in by hand. A prompt the user has written themselves
    // is kept — only an untouched one (empty, the default, or the previous agent's)
    // is replaced. A pinned effort stays pinned; the "from the agent" entry re-takes
    // the agent's level.
    const agentSelect = inspector.querySelector('#fc-agent');
    if (agentSelect) {
      agentSelect.onchange = () => {
        const nextId = agentSelect.value || null;
        const previous = node.agent_id ? agentsById[node.agent_id] : null;
        const next = nextId ? agentsById[nextId] : null;
        const text = agentPrompt(next);
        const current = (node.prompt || '').trim();
        const untouched = !current
          || current === DEFAULT_TASK_PROMPT
          || (!!previous && current === agentPrompt(previous));
        node.agent_id = nextId;
        if (text) {
          if (untouched) node.prompt = text;
          else toast('Your own text in "Polecenie" was kept — clear it to take the agent\'s prompt', 'err');
        }
        if (node.effort === EFFORT_INHERIT || node.effort === undefined) {
          node.effort = EFFORT_INHERIT;   // follow the new agent's definition
        }
        onChange?.();
        render();
      };
    }

    const effortSelectEl = inspector.querySelector('#fc-effort');
    if (effortSelectEl) {
      effortSelectEl.onchange = () => {
        node.effort = effortSelectEl.value;   // "__agent__", a level, or "" (the CLI default)
        onChange?.();
        render();
      };
    }

    // Script node: pointing at a predefined command (text + timeout + machine
    // come from the definition); clearing the select detaches the node again.
    const cmdbase = inspector.querySelector('#fc-cmdbase');
    if (cmdbase) {
      cmdbase.onchange = () => {
        const id = cmdbase.value || null;
        if (id && commandsById[id]) {
          node.command_id = id;
          node.command = commandsById[id].command;   // display snapshot only
        } else if (!id) {
          delete node.command_id;                   // keep the text, editable again
        }
        onChange?.();
        render();
      };
    }
    bind('#fc-schema', 'output_schema', (value) => {
      if (!value.trim()) return null;
      try {
        return JSON.parse(value);
      } catch {
        toast('Invalid JSON in the output schema — saving it as text', 'err');
        return node.output_schema;
      }
    });

    const keyInput = inspector.querySelector('#fc-key');
    keyInput.onchange = () => {
      const next = slug(keyInput.value, node.key);
      if (next === node.key) return;
      if (graph.nodes.some((n) => n.key === next)) {
        toast('That key already exists', 'err');
        keyInput.value = node.key;
        return;
      }
      const oldKey = node.key;
      node.key = next;
      graph.edges.forEach((e) => {
        if (e.from === oldKey) e.from = next;
        if (e.to === oldKey) e.to = next;
      });
      // …and into the groups, or a frame would lose the node it just renamed
      graph.groups.forEach((group) => {
        group.nodes = (group.nodes || []).map((key) => (key === oldKey ? next : key));
      });
      selected = { type: 'node', key: next };
      selNodes.clear();
      selNodes.add(next);
      onChange?.();
      render();
    };

    inspector.querySelectorAll('.fc-var').forEach((btn) => {
      btn.onclick = () => {
        const area = inspector.querySelector('#fc-prompt');
        const snippet = `{{ nodes.${btn.dataset.var}.output }}`;
        const start = area.selectionStart ?? area.value.length;
        area.value = `${area.value.slice(0, start)}${snippet}${area.value.slice(area.selectionEnd ?? start)}`;
        node.prompt = area.value;
        area.focus();
        onChange?.();
      };
    });
    inspector.querySelector('#fc-del-node').onclick = deleteSelected;
  }

  // ------------------------------------------------------------------ klawiatura
  /** The inspector field with focus — the re-render below replaces the whole inspector. */
  function commitFocusedField() {
    const el = document.activeElement;
    if (el && inspector.contains(el)) el.dispatchEvent(new Event('change'));
  }

  function onKeyDown(event) {
    const active = document.activeElement;
    const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(active?.tagName)
      || Boolean(active?.isContentEditable);
    if (typing) {
      // Ctrl+S while typing: the field is about to be replaced — hand its value to
      // the model first, so the save (and Delete) sees what is on the screen.
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        commitFocusedField();
      }
      return;
    }
    const mod = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    if (mod && key === 'a') { event.preventDefault(); selectAll(); return; }
    if (mod && key === 'g') { event.preventDefault(); groupSelectionInteractive(); return; }
    if (mod && key === 'c') { copySelection(); return; }
    if (mod && key === 'v') { event.preventDefault(); pasteClipboard(); return; }
    if (mod && key === 'd') { event.preventDefault(); duplicateSelection(); return; }
    if (event.key === 'Escape') {
      closeMenu();
      if (selectionSize()) {
        clearSelection();
        paintSelection();
        renderInspector();
      }
      return;
    }
    if (event.key === 'Delete' || event.key === 'Backspace') {
      if (selectionSize()) {
        event.preventDefault();
        deleteSelection();
      }
    }
  }
  document.addEventListener('keydown', onKeyDown);

  // A graph that carries no coordinates at all (a fresh flow, a record written before the
  // canvas existed) gets an automatic layout; otherwise the stored ones are adopted.
  const ensurePositions = (target = graph) => {
    const placed = target.nodes.some((n) => {
      const p = readPosition(n);
      return p.x !== 0 || p.y !== 0;
    });
    if (placed) target.nodes.forEach(readPosition);
    else layoutGraph(target);
  };
  ensurePositions();
  renderTemplateList();
  render();

  return {
    // `position` is the field the API keeps — the flat `x`/`y` only drive the canvas.
    getGraph: () => ({
      nodes: graph.nodes.map((n) => ({ ...n, position: pos(n) })),
      edges: graph.edges.map((e) => ({ ...e })),
      groups: graph.groups.map((g) => ({ id: g.id, name: g.name,
                                         nodes: [...(g.nodes || [])],
                                         collapsed: Boolean(g.collapsed) })),
    }),
    reload: (next) => {
      graph = next;
      graph.nodes = graph.nodes || [];
      graph.edges = graph.edges || [];
      graph.groups = graph.groups || [];
      clearSelection();
      ensurePositions(graph);
      zoomed = false;      // a new graph → fit the view again
      render();
    },
    layout: autoLayout,
    addNode,
    deleteSelected,
    deleteSelection,
    // The group library: `setTemplates` after saving/deleting, `insertTemplate` to paste
    // one onto the canvas programmatically (the palette drag uses the same path).
    setTemplates,
    insertTemplate,
    groupSelection: groupSelectionInteractive,
    saveSelectionAsGroup,
    copySelection,
    paste: pasteClipboard,
    selectAll,
    getSelection: () => ({ nodes: [...selNodes], edges: [...selEdges] }),
    destroy: () => {
      document.removeEventListener('keydown', onKeyDown);
      closeMenu();
    },
  };
}
