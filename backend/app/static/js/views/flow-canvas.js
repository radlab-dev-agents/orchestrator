import { esc, icon, toast, openMenu, closeMenu, promptText, confirmAction } from '../ui.js';
import { EFFORT_INHERIT, effortSelect, nodeEffortLevel, nodeEffortValue } from './effort.js';

// Graphical flow editor: dragging nodes, linking ports, the property inspector and
// parallel-branch badges. No external libraries — absolute positioning plus SVG for
// the edges.
//
// The same canvas draws two kinds of graph. The flow editor (the Flows tab) carries
// agent nodes; **Planned** carries *flows* — and draws them as lines (`chains`): drag
// a flow onto the canvas, drop it on another to connect, click the arrow to say what
// starts it, and the line is named and saved.

const NODE_W = 210;
const NODE_H = 66;
const GRID = 10;
const PORT = 11;
const CHAIN_HEAD = 26;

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
 * context. This is what lands in the node's "Prompt" when the agent is picked.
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
                                   onDeleteGroup = null, flows = [], chains = [],
                                   onNewChain = null, onSaveChain = null,
                                   onDeleteChain = null, onRenameChain = null,
                                   onRunChain = null }) {
  const agentsById = Object.fromEntries((agents || []).map((a) => [a.id, a]));
  const commandsById = Object.fromEntries((commands || []).map((c) => [c.id, c]));
  const flowsById = Object.fromEntries((flows || []).map((f) => [f.id, f]));
  let templatesList = templates || [];    // the group library shown in the palette
  // Planned mode: `flows` are the nodes you drag on, `chains` the lines already drawn
  // (each one a chain of the API, its steps pointing at flows and triggers). Both are
  // optional — a canvas without them is the flow editor it always was.
  let flowsList = flows || [];
  let chainList = chains || [];
  const plannedMode = Boolean(onNewChain);
  let barDirty = false;        // the planned bar: something was drawn and not saved yet
  // Selection is a set of nodes plus a set of edges (Ctrl+click, Shift+drag marquee);
  // `selected` stays the single item the inspector talks about — the last one touched.
  let selected = null;          // {type: 'node'|'edge'|'chain', key|index|id}
  const selNodes = new Set();   // node keys
  const selEdges = new Set();   // edge indexes
  // The clipboard lives at module level (`CLIPBOARD`): copy in one flow, paste in another.
  let zoomed = false;
  let linking = null;           // {from, x1, y1}

  host.innerHTML = `
    <div class="fc-grid">
    <aside class="fc-palette">
      ${plannedMode ? `
      <h4>Flows</h4>
      <div class="fc-agents" id="fc-flows">
        ${flowsList.length ? flowsList.map((flow) => `
          <div class="fc-agent" draggable="true" data-flow="${flow.id}"
               title="${esc(flow.name)} — drag onto the canvas">
            <span class="fc-agent-ico">${icon('flow', 14)}</span>
            <span class="fc-agent-name">${esc(flow.name)}</span>
          </div>`).join('')
          : '<p class="tiny faint">No flows yet — add them in the Flows tab.</p>'}
      </div>
      <h4>Plans</h4>
      <div class="fc-agents" id="fc-chains"></div>` : `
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
      <div class="fc-agents" id="fc-tpls"></div>`}
      <div class="fc-legend">
        ${plannedMode ? `
        <div>${icon('flow', 12)} a flow · an arrow a trigger that starts it</div>
        <div class="tiny faint" style="margin-top:8px">
          Drag a flow onto the canvas — drop it <b>on another flow</b> to connect:
          the arrow says what starts the second one (after the first finishes, on a
          cron, on a webhook). Drag a flow onto an empty spot to start a new chain.
          Click an arrow to change its trigger; click its strip to rename the chain.
        </div>` : `
        <div><span class="fc-badge par">⟂</span> parallel branches</div>
        <div><span class="fc-badge">Σ all</span> waits for every input</div>
        <div><span class="fc-badge">Σ any</span> starts on the first one</div>
        <div class="tiny faint" style="margin-top:8px">
          Drag from a dot on any side of a node to connect — the arrow
          marks the flow direction. Click an edge to change its condition.
          Scroll zooms; dragging the background pans.
        </div>`}
        <div class="tiny faint" style="margin-top:8px">
          <b>Right-click</b> anything for its menu · <b>Ctrl+click</b> marks several
          nodes · <b>Shift+drag</b> marks a rectangle${plannedMode ? '' : ' · <b>Ctrl+G</b> groups them'}.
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
    </div>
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
  if (plannedMode) graph.chains = graph.chains || [];

  /**
   * The lines of the API become the lines of the canvas: every step a node, every
   * arrow between two steps an edge, every step keeping the trigger the server
   * resolved for it. Called at mount (the canvas opens on what is already drawn) and
   * again after a save (the ids are real now).
   */
  function loadChains(list) {
    chainList = list || [];
    graph.chains = chainList.map((chain) => ({
      id: chain.id, name: chain.name, enabled: chain.enabled !== false,
      steps: (chain.steps || []).map((step) => ({
        flow_id: step.flow_id, trigger_id: step.trigger_id || null,
        from_port: step.from_port || null, to_port: step.to_port || null,
        // Where the step was drawn — the canvas puts the flow back there instead of
        // laying the line out again on every load (`ensureChainNodes`).
        position: storedPosition(step.position),
        node_key: null,
        // What the arrow says comes with the step — the server resolved it, so the
        // canvas can show it (and change it) before the next save.
        trigger: step.trigger ? { ...step.trigger } : null,
      })),
      edges: [],
    }));
    graph.nodes = [];
    graph.edges = [];
    graph.groups = [];
    lastChain = null;
    clearSelection();
    ensureChainNodes();
    renderChainList();
  }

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

  // ------------------------------------------------------------------ geometry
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

  /**
   * The sides two nodes face each other with — the arrow of a line passes through them.
   *
   * A chain arrow is geometry, not a choice: move the second flow under the first and
   * the arrow goes top → bottom on its own, exactly like a link drawn by hand in the
   * flow editor. (`from_port`/`to_port` are stored anyway, so a save keeps the drawing.)
   */
  function chainSides(from, to) {
    const a = pos(from);
    const b = pos(to);
    return {
      from_port: facingSide(from, { x: b.x + NODE_W / 2, y: b.y + NODE_H / 2 }),
      to_port: facingSide(to, { x: a.x + NODE_W / 2, y: a.y + NODE_H / 2 }),
    };
  }

  /** A cubic curve that leaves `a` through its side and enters `b` through its own. */
  function pathBetween(a, sideA, b, sideB) {
    const [ax, ay] = SIDE_VEC[sideA] || SIDE_VEC.right;
    const [bx, by] = SIDE_VEC[sideB] || SIDE_VEC.left;
    const k = Math.max(40, Math.hypot(b.x - a.x, b.y - a.y) * 0.4);
    return `M ${a.x} ${a.y} C ${a.x + ax * k} ${a.y + ay * k}, ${b.x + bx * k} ${b.y + by * k}, ${b.x} ${b.y}`;
  }

  // ------------------------------------------------------------------ notes
  // A note is a sticky note on the canvas: it is never executed, so an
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
      // An arrow of a line (Planned) passes through the sides the two flows face each
      // other with — a plan redrawn after a drag looks right without being re-routed.
      const arrow = plannedMode ? chainArrow(index) : null;
      if (arrow) {
        const sides = chainSides(from, to);
        sideA = sides.from_port;
        sideB = sides.to_port;
        a = portPoint(from, sideA);
        b = portPoint(to, sideB);
      }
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
      // A chain arrow says what starts its flow — the trigger it carries, or the
      // outcome it waits for; a plain edge says its condition.
      const label = link ? ''
        : arrow ? (arrowLabel(arrow.target) || arrow.target?.source_outcome || 'any')
          : (edge.condition && edge.condition !== 'always' ? edge.condition : '');
      return `<g class="fc-edge ${isSel ? 'sel' : ''}${link ? ' link' : ''}${
        arrow ? ' chain' : ''}" data-edge="${index}">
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
    // A flow node (Planned) shows the flow it points at and, when it has one already,
    // what starts it (the arrow's trigger — read back from the saved chain).
    const flow = node.kind === 'flow' ? flowsById[node.flow_id] : null;
    const subtitle = node.kind === 'flow'
      ? (flow ? flow.name : (node.flow_id ? '⚠ missing flow' : 'pick a flow'))
      : node.kind === 'agent'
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
    const isFlowNode = node.kind === 'flow';
    return `<div class="fc-node ${isSel ? 'sel' : ''}${hidden ? ' is-hidden' : ''}${isNoteNode ? ' is-note' : ''}${isFlowNode ? ' is-flow' : ''}"
              data-key="${node.key}" data-kind="${esc(node.kind || 'agent')}"
              title="${isNoteNode ? 'A sticky note — it is never executed and the flow does not pass through it'
                : isFlowNode ? (flow ? flow.name : 'A flow — pick one in the inspector') : ''}"
              style="left:${p.x}px;top:${p.y}px;--c:${isFlowNode ? 'var(--kind-flow)' : meta.color}">
      <div class="fc-node-head">
        <span class="fc-node-icon">${isFlowNode ? icon('flow', 14) : meta.icon}</span>
        <span class="fc-node-title">${esc(node.label || node.key)}</span>
        ${effort ? `<span class="fc-badge effort" title="Reasoning effort for this node">⚡ ${esc(effort)}</span>` : ''}
        ${isNoteNode ? '<span class="fc-badge note" title="Sticky note — not a step">not a step</span>' : ''}
        ${isFlowNode && node.flow_id && !flow ? '<span class="fc-badge note" title="This flow no longer exists">missing</span>' : ''}
        ${parallel ? '<span class="fc-badge par" title="This branch can run in parallel with others">⟂</span>' : ''}
        ${joinCount > 1 ? `<span class="fc-badge" title="This node has ${joinCount} inputs">Σ ${node.join === 'any' ? 'any' : 'all'}</span>` : ''}
      </div>
      <div class="fc-node-sub">${esc(subtitle.length > 30 ? `${subtitle.slice(0, 30)}…` : subtitle)}${remoteDot}</div>
      <div class="fc-node-key mono">${esc(node.flow_id || node.key)}</div>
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
    canvas.insertAdjacentHTML('afterbegin',
      (plannedMode ? chainsHtml() : '') + graph.groups.map(groupHtml).join(''));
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
    if (plannedMode) { bindChains(); syncBar(); }
    renderInspector();
    if (!zoomed) { fitZoom(); zoomed = true; } else { applyZoom(zoom); }
  }

  // ------------------------------------------------------------------ interactions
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
        chainChange?.();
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
    const flowOf = (key) => graph.nodes.find((n) => n.key === key)?.flow_id || null;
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
    // A line of flows: the chain comes first (the line the two ends belong to, or a
    // new one), the arrow joins it — one render at the end, so the frame is drawn
    // around both. The trigger of the arrow is what the inspector says: "after the
    // previous one finished".
    const fromNode = graph.nodes.find((n) => n.key === from);
    const toNode = graph.nodes.find((n) => n.key === to);
    const chain = plannedMode && !link
      ? (chainOf(flowOf(from)) || chainOf(flowOf(to))
        || linkIntoChainQuiet(fromNode, toNode, -1))
      : null;
    const index = graph.edges.length;
    graph.edges.push({
      from, to,
      // a note is a sticky note — the line only says "this belongs together"
      condition: link ? 'always' : 'on_success',
      from_port: fromSide,
      to_port: targetSide,
    });
    if (chain) chain.edges = [...(chain.edges || []), index];
    if (chain) {
      toast(`“${labelOf(to)}” now follows “${labelOf(from)}” in “${chain.name}”`
            + ' — click the arrow to set its trigger, its strip to rename the line.');
    } else if (plannedMode && !link) {
      toast(`“${labelOf(to)}” now follows “${labelOf(from)}” — click the arrow to set its trigger`);
    }
    if (link) {
      toast(isNote(from)
        ? `Dashed link — a note carries no flow, so “${labelOf(to)}” does not wait for it`
        : `Dashed link — a note carries no flow, so it does not depend on “${labelOf(from)}”`);
    }
    chainChange?.();
    select({ type: 'edge', index });
  }

  // ------------------------------------------------------------------ selection
  function paintSelection() {
    canvas.querySelectorAll('.fc-node').forEach((el) => {
      el.classList.toggle('sel', selNodes.has(el.dataset.key));
    });
    canvas.querySelectorAll('.fc-chain').forEach((el) => {
      el.classList.toggle('sel', selected?.type === 'chain' && selected.id === el.dataset.chain);
    });
    drawEdges();
  }


  function clearSelection() {
    selected = null;
    selNodes.clear();
    selEdges.clear();
  }

  /** A plain pick: one node, one edge or one chain, replacing whatever was selected. */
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

  // ------------------------------------------------------------------ groups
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
      const chain = plannedMode
        ? graph.chains.find((c) => c.id === el.dataset.chain) : null;
      if (chain) {
        const box = chainBox(chain);
        if (box) {
          el.style.left = `${box.x}px`;
          el.style.top = `${box.y}px`;
          el.style.width = `${box.w}px`;
          el.style.height = `${box.h}px`;
        }
        return;
      }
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
    chainChange?.();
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
        chainChange?.();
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
        chainChange?.();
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
    chainChange?.();
    render();
  }

  function removeFromGroup(group, keys) {
    const drop = new Set(keys);
    group.nodes = (group.nodes || []).filter((k) => !drop.has(k));
    graph.groups = graph.groups.filter((g) => g.nodes.length);
    chainChange?.();
    render();
  }

  async function renameGroup(group) {
    const name = await promptText({ title: 'Rename group', label: 'Group name',
                                    value: group.name, okLabel: 'Rename' });
    if (!name || name === group.name) return;
    group.name = name;
    chainChange?.();
    render();
  }

  // ------------------------------------------------------------------ clipboard and templates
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
    chainChange?.();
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

  // ------------------------------------------------------------------ chains
  // A chain is a line of flows drawn as a frame: its name in the strip, an arrow into
  // every flow after the first. The frame wraps the steps in the order they were
  // dropped, so the picture reads left to right (or top to bottom) like the line is.
  //
  // A step remembers the flow (`flow_id`), the trigger that starts it (`trigger_id`,
  // set when the chain was saved) and the canvas sides its arrows pass through. A new
  // chain is local until the first save (`new:…` id); after that `id` is the chain's
  // row id and every arrow points at a real trigger.
  function chainStepNodes(chain) {
    const byFlow = Object.fromEntries(
      graph.nodes.filter((n) => n.flow_id).map((n) => [n.flow_id, n]));
    return (chain.steps || []).map((step) => byFlow[step.flow_id]).filter(Boolean);
  }

  function chainBox(chain) {
    const members = chainStepNodes(chain);
    if (!members.length) return null;
    const points = members.map(pos);
    const left = Math.min(...points.map((p) => p.x));
    const top = Math.min(...points.map((p) => p.y));
    const right = Math.max(...points.map((p) => p.x + NODE_W));
    const bottom = Math.max(...points.map((p) => p.y + NODE_H));
    return {
      x: left - GROUP_PAD.left, y: top - GROUP_PAD.top,
      w: right - left + GROUP_PAD.left + GROUP_PAD.right,
      h: bottom - top + GROUP_PAD.top + GROUP_PAD.bottom,
    };
  }

  function chainHtml(chain) {
    const box = chainBox(chain);
    if (!box) return '';
    const count = (chain.steps || []).length;
    const isSel = selected?.type === 'chain' && selected.id === chain.id;
    return `<div class="fc-group fc-chain${isSel ? ' sel' : ''}${
        chain.enabled ? '' : ' fc-chain-off'}" data-chain="${esc(chain.id)}"
        style="left:${box.x}px;top:${box.y}px;width:${box.w}px;height:${box.h}px">
      <div class="fc-group-head" data-chain-drag="${esc(chain.id)}"
           title="Drag to move the whole chain — click to select it">
        <span class="fc-chain-head">
          <span class="fc-chain-name">${esc(chain.name)}</span>
          <span class="fc-chain-count">${count} ${count === 1 ? 'flow' : 'flows'}</span>
        </span>
        ${chain.enabled ? '' : '<span class="fc-badge" title="Switched off — nothing runs on this line">off</span>'}
        <button type="button" class="fc-chain-x" data-chain-del="${esc(chain.id)}"
          title="Delete this chain — the triggers it started stay">✕</button>
      </div>
    </div>`;
  }

  /**
   * The frames of the canvas, in one string — the render step and the tests share it,
   * so a frame that refuses to draw is visible here and not only on the screen.
   */
  function chainsHtml() {
    return graph.chains.map(chainHtml).join('');
  }

  function bindChains() {
    canvas.querySelectorAll('[data-chain-drag]').forEach((handle) => {
      handle.addEventListener('pointerdown', (event) => startChainDrag(event, handle.dataset.chainDrag));
    });
    canvas.querySelectorAll('[data-chain-del]').forEach((btn) => {
      btn.onclick = (event) => {
        event.stopPropagation();
        const chain = graph.chains.find((c) => c.id === btn.dataset.chainDel);
        deleteChain(btn.dataset.chainDel, chain?.name || '');
      };
    });
  }

  /**
   * The line goes — the triggers that started its flows stay (they are the schedule
   * now), unless the caller says otherwise. A confirmation keeps a slip of the ✕ from
   * taking a named line away.
   */
  async function deleteChain(id, name = '') {
    const index = graph.chains.findIndex((c) => c.id === id);
    if (index < 0) return;
    const label = name || graph.chains[index].name || '';
    if (!await confirmAction(`Delete the plan “${label}”? The triggers that started its `
      + 'flows stay — they are the schedule now. The drawing only goes away.', 'Delete the plan')) {
      return;
    }
    graph.chains.splice(index, 1);
    if (lastChain?.id === id) lastChain = null;
    if (selected?.type === 'chain' && selected.id === id) clearSelection();
    chainChange?.();
    render();
    onDeleteChain?.(id);
  }

  function startChainDrag(event, id) {
    if (event.button !== 0) return;
    event.stopPropagation();
    const chain = graph.chains.find((c) => c.id === id);
    if (!chain) return;
    const movers = chainStepNodes(chain);
    if (!movers.length) return;
    select({ type: 'chain', id });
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
        chainChange?.();
        render();
      } else {
        renderInspector();           // a plain click on the strip = the inspector
      }
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  /**
   * The chain beside the drawn one: the same flows dropped a little to the side, in
   * the same order, without their triggers — a copy you re-draw and save as its own.
   */
  function duplicateChain(chain) {
    const members = chainStepNodes(chain);
    if (!members.length) return null;
    const minX = Math.min(...members.map((node) => pos(node).x));
    const minY = Math.min(...members.map((node) => pos(node).y));
    const copy = members.map((node, index) => {
      const step = (chain.steps || [])[index] || {};
      const created = { key: uniqueKey(step.flow_id ? flowsById[step.flow_id]?.name || 'flow'
                                                : node.label || 'flow'),
                        kind: 'flow', flow_id: step.flow_id || null,
                        label: flowsById[step.flow_id]?.name || node.label || 'flow',
                        x: snap(minX + index * (NODE_W + 70)), y: snap(minY + NODE_H + 90) };
      graph.nodes.push(created);
      return created;
    });
    const fresh = {
      id: `new:${slug(chain.name || 'chain', 'chain')}_${Date.now()}`,
      name: `${chain.name} (copy)`,
      steps: (chain.steps || []).map((step, index) => ({
        flow_id: copy[index]?.flow_id || step.flow_id || null,
        trigger_id: null, from_port: step.from_port || null, to_port: step.to_port || null,
      })),
      enabled: chain.enabled,
      edges: [],       // re-drawn arrows — the copy has none until you connect them
    };
    graph.chains.push(fresh);
    rememberChain(fresh);
    clearSelection();
    copy.forEach((node) => selNodes.add(node.key));
    chainChange?.();
    render();
    return fresh;
  }

  function chainOf(flowId) {
    return graph.chains.find((chain) => stepOf(chain, flowId)) || null;
  }

  /** A free spot below everything already drawn — a new line never covers an old one. */
  function freeChainSpot() {
    const bottom = graph.nodes.reduce(
      (max, node) => Math.max(max, pos(node).y + NODE_H), 0);
    return { x: 60, y: snap(bottom + 90) };
  }

  /**
   * A fresh line of flows: the node(s) dropped, in the order they came. Two or more
   * flows are laid out in a row and drawn with an arrow between each pair, so the line
   * reads left to right the way it will run.
   */
  function newChain(nodes, name = '') {
    if (!nodes.length) return null;
    const chain = {
      id: `new:${slug(name || nodes[0].label || 'chain', 'chain')}_${Date.now()}`,
      name: String(name || '').trim() || suggestChainName(nodes),
      steps: nodes.map((node) => ({ flow_id: node.flow_id || null, trigger_id: null,
                                    from_port: null, to_port: null })),
      enabled: true,
      edges: [],       // the arrows of the line — the caller adds them
    };
    graph.chains.push(chain);
    rememberChain(chain);
    chainChange?.();
    render();
    return chain;
  }

  /**
   * The line an arrow belongs to, made if it does not exist yet — the same shape
   * `newChain` builds, without the render (the caller draws the result once).
   */
  function linkIntoChainQuiet(fromNode, toNode, edgeIndex) {
    const flowOf = (key) => graph.nodes.find((n) => n.key === key)?.flow_id || null;
    const chain = joinChainOf(flowOf(fromNode?.key), flowOf(toNode?.key), edgeIndex)
      || (fromNode && toNode ? {
        id: `new:${slug(toNode?.label || 'chain', 'chain')}_${Date.now()}`,
        name: suggestChainName([fromNode, toNode]),
        steps: [{ flow_id: flowOf(fromNode?.key), trigger_id: null, from_port: null, to_port: null },
                { flow_id: flowOf(toNode?.key), trigger_id: null, from_port: null, to_port: null }],
        enabled: true,
        edges: [],
      } : null);
    if (!chain) return null;
    if (!graph.chains.includes(chain)) graph.chains.push(chain);
    rememberChain(chain);
    chain.edges = [...(chain.edges || []), edgeIndex];
    return chain;
  }

  /**
   * The line a flow drop starts (or grows): the two flows and the arrow between
   * them. The chain comes first, then the arrow joins it — the step is only appended
   * when the flow is not in the line yet, so dropping the same flow twice never
   * duplicates a step. No render: the caller draws the result once.
   */
  function dropChain(fromNode, toNode) {
    const chain = chainOf(fromNode.flow_id)
      || (toNode ? linkIntoChainQuiet(fromNode, toNode, -1) : null);
    if (!chain) return null;
    if (!chain.steps.some((step) => step.flow_id === toNode.flow_id)) {
      chain.steps.push({ flow_id: toNode.flow_id, trigger_id: null,
                         from_port: null, to_port: null });
    }
    const index = graph.edges.length;
    graph.edges.push({ from: fromNode.key, to: toNode.key, condition: 'always',
                       from_port: 'right', to_port: 'left' });
    chain.edges = [...(chain.edges || []), index];
    rememberChain(chain);
    return chain;
  }

  function suggestChainName(nodes) {
    const names = nodes.map((node) => (flowsById[node.flow_id] || {}).name
      || node.label || node.key);
    return names.length > 2 ? `${names[0]} + ${names.length - 1}` : names.join(' → ');
  }

  /**
   * The arrow from `from` to `to` joins the chain the two ends belong to (or, when
   * only one of them does, that chain simply grows a step). The arrow's ports become
   * the step's ports, so the frame is redrawn the way the arrow was drawn.
   */
  function joinChainOf(fromFlow, toFlow, edgeIndex) {
    const edge = graph.edges[edgeIndex];
    const chainA = graph.chains.find((chain) => stepOf(chain, fromFlow));
    const chainB = graph.chains.find((chain) => stepOf(chain, toFlow));
    if (!chainA && !chainB) return null;
    const chain = chainA || chainB;
    const other = chainA ? toFlow : fromFlow;
    const steps = chain.steps || (chain.steps = []);
    if (steps.some((step) => step.flow_id === other)) return null;   // already in the line
    steps.push({ flow_id: other, trigger_id: null,
                 from_port: edge?.from_port || null, to_port: edge?.to_port || null });
    chain.edges = [...(chain.edges || []), edgeIndex];
    return chain;
  }

  /** The arrows of `chain` — the list the line was drawn with, in step order. */
  function chainEdges(chain) {
    return chain.edges || [];
  }

  /** Does the arrow `edgeIndex` join two steps of `chain`? */
  function chainHasArrow(chain, edgeIndex) {
    const edge = graph.edges[edgeIndex];
    if (!edge) return false;
    const steps = chain.steps || [];
    const fromFlow = flowOf(edge.from);
    const toFlow = flowOf(edge.to);
    return steps.some((step, index) => index > 0
      && stepOf(chain, fromFlow) === steps[index - 1]
      && stepOf(chain, toFlow) === step);
  }

  /** The flow a node key points at — the canvas keys edges by node, chains by flow. */
  function flowOf(key) {
    const node = graph.nodes.find((n) => n.key === key);
    return node?.flow_id || null;
  }

  /** What the arrow into a flow says on the canvas — the trigger that starts it. */
  function arrowLabel(step) {
    if (!step) return '';
    const trigger = step.trigger;
    if (!trigger) return '';
    if (trigger.kind === 'flow_run') return trigger.source_outcome || 'any';
    if (trigger.kind === 'cron') return trigger.schedule || 'cron';
    if (trigger.kind === 'webhook') return 'webhook';
    return '';
  }

  /** The step of `chain` that points at the flow `flowId`. */
  function stepOf(chain, flowId) {
    return (chain.steps || []).find((step) => step.flow_id === flowId) || null;
  }

  /**
   * A saved chain arrives as steps only — a node is dropped for every flow it names
   * (the one the step points at), laid out in a row, so the line can be drawn.
   */
  /**
   * A step's saved `{x, y}` — or null when it has none (a line drawn before positions
   * were stored, or one made by the New plan dialog): such a step is laid out by the
   * canvas, everything else keeps the place it was left in.
   */
  function storedPosition(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const x = Number(raw.x);
    const y = Number(raw.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return { x, y };
  }

  function ensureChainNodes() {
    graph.chains.forEach((chain) => {
      const steps = chain.steps || [];
      // One node per flow the line names — the step keeps the key it travels with
      // (`node_key`), so a step and its node stay in step after a reload.
      const nodes = steps.map((step) => {
        if (!step.flow_id) return null;
        const existing = graph.nodes.find((n) => n.flow_id === step.flow_id);
        if (existing) { step.node_key = existing.key; return existing; }
        const flow = flowsById[step.flow_id];
        const node = {
          key: uniqueKey(flow?.name || 'flow'), kind: 'flow', flow_id: step.flow_id,
          label: flow?.name || 'flow', x: 60, y: 60,
        };
        graph.nodes.push(node);
        step.node_key = node.key;
        return node;
      });
      // Where the flows sit: a saved drawing comes back exactly where it was left (each
      // step carries its own `position`), and only the steps that never had one — a new
      // line, a flow dropped in since, a chain made in the New plan dialog — are laid
      // out here: in a row under everything already drawn, or right beside the step
      // before them.
      let column = 0;
      nodes.forEach((node, index) => {
        if (!node) return;
        const stored = storedPosition(steps[index]?.position);
        if (stored) {
          node.x = snap(stored.x);
          node.y = snap(stored.y);
          return;
        }
        const previous = index > 0 ? nodes[index - 1] : null;
        if (previous && previous !== node) {
          node.x = snap(pos(previous).x + NODE_W + 80);
          node.y = snap(pos(previous).y);
          steps[index].position = { x: node.x, y: node.y };
          return;
        }
        const bottom = graph.nodes.reduce(
          (max, other) => Math.max(max, pos(other).y + NODE_H), 0);
        node.x = snap(60 + column * (NODE_W + 80));
        node.y = snap(bottom + 60);
        column += 1;
        steps[index].position = { x: node.x, y: node.y };
      });
      // The arrows of the line, in step order — the drawing the chain came back with.
      // The sides an arrow leaves and enters through are geometry, so they follow the
      // nodes: `openChainArrows` keeps the stored reference in step with the drawing.
      const keys = nodes.map((node) => node?.key);
      chain.edges = [];
      for (let i = 1; i < keys.length; i += 1) {
        if (!keys[i - 1] || !keys[i]) continue;
        chain.edges.push(graph.edges.length);
        graph.edges.push({ from: keys[i - 1], to: keys[i], condition: 'always',
                           from_port: steps[i]?.from_port || 'right',
                           to_port: steps[i]?.to_port || 'left' });
      }
    });
  }

  /**
   * The line the arrow `edgeIndex` belongs to — the chain and the step it leads into.
   * Null when the arrow is not part of a chain (a plain flow edge, or an arrow of the
   * flow editor).
   */
  function chainArrow(edgeIndex) {
    const edge = graph.edges[edgeIndex];
    if (!edge) return null;
    // Edges travel node keys; chains are drawn by flow — translate first.
    const fromFlow = flowOf(edge.from);
    const toFlow = flowOf(edge.to);
    for (const chain of graph.chains) {
      const target = stepOf(chain, toFlow);
      if (!target) continue;
      // The arrow of the line it was drawn with — the chain's own list says so…
      if (chainEdges(chain).includes(edgeIndex)) return { chain, target };
      // …and any arrow between two of its steps belongs to it, whatever the list says.
      if (chainHasArrow(chain, edgeIndex)) return { chain, target };
    }
    return null;
  }

  async function renameChain(chain) {
    const name = await promptText({ title: 'Rename the plan', label: 'Plan name',
                                    value: chain.name, okLabel: 'Rename' });
    if (!name || name === chain.name) return;
    chain.name = name;
    chainChange?.();
    render();
    onRenameChain?.(chain);
  }

  /** The lines drawn so far, in the palette — click one to select it on the canvas. */
  function renderChainList() {
    const box = host.querySelector('#fc-chains');
    if (!box) return;
    box.innerHTML = chainList.length ? chainList.map((chain) => `
      <div class="fc-agent fc-tpl" data-chain-pick="${esc(chain.id)}"
           title="${esc(chain.name)} — click to select it on the canvas">
        <span class="fc-agent-ico">${icon('flow', 13)}</span>
        <span class="fc-agent-name">${esc(chain.name)}</span>
        <span class="fc-dot tiny">${(chain.steps || []).length}</span>
      </div>`).join('')
      : '<p class="tiny faint">Drag a flow onto the canvas — drop it on another flow to connect.</p>';
    box.querySelectorAll('[data-chain-pick]').forEach((item) => {
      item.onclick = () => {
        const chain = graph.chains.find((c) => String(c.id) === item.dataset.chainPick);
        if (!chain) { toast('This plan is not on the canvas', 'err'); return; }
        select({ type: 'chain', id: chain.id });
        rememberChain(chain);
        // the frame can sit off-screen (a line drawn far from the others) — bring it
        // into view and let the fit settle, or the name looks like it was never set
        canvas.querySelector(`.fc-chain[data-chain="${CSS.escape(chain.id)}"]`)
          ?.scrollIntoView({ block: 'center', inline: 'center' });
      };
    });
  }

  function disconnectNode(key) {
    const before = graph.edges.length;
    graph.edges = graph.edges.filter((e) => e.from !== key && e.to !== key);
    if (graph.edges.length === before) return;
    chainChange?.();
    render();
  }

  // ------------------------------------------------------------------ context menu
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
    if (plannedMode) return openChainCanvasMenu(event, point);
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

  /** The right-click menu of the Planned canvas — the flows are the nodes here. */
  function openChainCanvasMenu(event, point) {
    const selectedChain = selected?.type === 'chain'
      ? graph.chains.find((c) => c.id === selected.id) : null;
    openMenu(event.clientX, event.clientY, [
      { header: 'Planned' },
      { label: 'New plan…', hint: 'a line of flows, one after another',
        onClick: () => newChainPrompt(point) },
      selectedChain
        ? { label: `Rename “${selectedChain.name}”…`, onClick: () => renameChain(selectedChain) }
        : { label: 'Rename a plan…', disabled: true },
      '-',
      { label: 'Select all', hint: 'Ctrl+A', onClick: selectAll },
      { label: 'Fit to view', onClick: () => fitZoom() },
    ]);
  }

  /** The right-click menu of a chain frame: its name, its copy, its end. */
  function openChainMenu(chain, event) {
    select({ type: 'chain', id: chain.id });
    openMenu(event.clientX, event.clientY, [
      { header: `Chain: ${chain.name}` },
      { label: 'Select its flows', onClick: () => select({ type: 'chain', id: chain.id }) },
      { label: 'Rename…', onClick: () => renameChain(chain) },
      { label: 'Duplicate the line', onClick: () => duplicateChain(chain) },
      { label: chain.enabled ? 'Switch it off' : 'Switch it on', onClick: () => {
        chain.enabled = !chain.enabled;
        chainChange?.();
        render();
      } },
      '-',
      { label: 'Delete the plan (keep its triggers)', danger: true,
        onClick: () => deleteChain(chain.id, chain.name) },
    ]);
  }

  /** "New plan" — asks the name, then drops the first flow of the line for you. */
  async function newChainPrompt(point) {
    const name = await promptText({
      title: 'New plan',
      label: 'Plan name',
      value: '',
      placeholder: 'Nightly release',
      hint: 'A line of flows — drag more flows onto the canvas and drop them '
        + '<b>on another flow</b> to connect them.',
      okLabel: 'Create',
    });
    if (!name) return null;
    const flow = flowsList[0];
    if (!flow) { toast('There are no flows to draw yet', 'err'); return null; }
    const node = addFlowNode(flow.id, point
      ? { x: snap(point.x), y: snap(point.y) } : freeChainSpot());
    return newChain([node], name);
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
    chainChange?.();
    render();
  }

  function openEdgeMenu(index, event) {
    if (!selEdges.has(index)) select({ type: 'edge', index });
    const edge = graph.edges[index];
    if (!edge) return;
    // An arrow of a chain: its trigger — what starts the flow it leads into.
    const arrow = plannedMode ? chainArrow(index) : null;
    if (arrow) {
      openChainArrowMenu(arrow, event, index);
      return;
    }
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
      chainChange?.();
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

  /** The right-click menu of an arrow of a chain — the trigger that starts its target. */
  function openChainArrowMenu(arrow, event, index) {
    openMenu(event.clientX, event.clientY, chainArrowItems(arrow, index));
  }

  /**
   * What the arrow of `arrow` can say — the trigger that starts the flow it leads
   * into. The same entries the inspector shows (one source, the same two buttons),
   * so the menu and the inspector never disagree.
   */
  function chainArrowItems({ chain, target }, index) {
    const trigger = target.trigger || {};
    const kind = trigger.kind || 'flow_run';
    const outcome = trigger.source_outcome || 'any';
    const mark = (on) => (on ? icon('check', 12) : '');
    // The first flow of the line has nothing before it to wait for — its trigger is
    // the start of the whole chain, so a cron or a webhook belongs here too.
    const head = (chainStepNodes(chain)[0] || {}).key === nodeOfFlow(target.flow_id);
    const setTrigger = (next) => {
      target.trigger = { ...(target.trigger || {}), ...next };
      if (next.kind) target.trigger.kind = next.kind;
      if (next.source_outcome) target.trigger.source_outcome = next.source_outcome;
      chainChange?.();
      drawEdges();
      renderInspector();
    };
    const setOutcome = (value) => setTrigger({ kind: 'flow_run', source_outcome: value });
    const setCron = async () => {
      const schedule = await promptText({
        title: 'Cron trigger', label: 'Cron expression',
        value: kind === 'cron' ? (trigger.schedule || '') : '',
        placeholder: '0 3 * * *', hint: 'Five fields: minute hour day month weekday.',
        mono: true, okLabel: 'Set',
      });
      if (schedule !== null) setTrigger({ kind: 'cron', schedule });
    };
    const deleteArrow = () => {
      selEdges.clear();
      selNodes.clear();
      selEdges.add(index);
      deleteSelection();
    };
    return [
      { header: `${chain.name} — ${head ? 'the start' : 'the arrow into'} “${
        labelOf(nodeOfFlow(target.flow_id))}”` },
      ...(head ? [] : [
        { label: 'after the previous flow succeeded', icon: mark(kind === 'flow_run' && outcome === 'succeeded'),
          onClick: () => setOutcome('succeeded') },
        { label: 'after the previous flow failed', icon: mark(kind === 'flow_run' && outcome === 'failed'),
          onClick: () => setOutcome('failed') },
        { label: 'after the previous flow finished (any)', icon: mark(kind === 'flow_run' && outcome === 'any'),
          onClick: () => setOutcome('any') },
      ]),
      { label: 'on a cron…', icon: mark(kind === 'cron'), onClick: setCron },
      { label: 'on a webhook', icon: mark(kind === 'webhook'),
        onClick: () => setTrigger({ kind: 'webhook' }) },
      '-',
      { label: `Delete the arrow (keep “${chain.name}” as it is)`, danger: true,
        onClick: deleteArrow },
    ];
  }

  /** The node of the canvas that stands for a flow (its label, or the key). */
  function nodeOfFlow(flowId) {
    const node = graph.nodes.find((n) => n.flow_id === flowId);
    return node ? node.key : '';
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
  /** The menu of the chain arrow under the point (if any) — true when it opened. */
  function chainMenuUnder(point) {
    const el = document.elementFromPoint(point.x, point.y);
    const edgeEl = el?.closest?.('[data-edge]');
    if (!edgeEl) return false;
    const arrow = plannedMode ? chainArrow(Number(edgeEl.dataset.edge)) : null;
    if (!arrow) return false;
    openChainArrowMenu(arrow, { clientX: point.x, clientY: point.y },
                       Number(edgeEl.dataset.edge));
    return true;
  }

  stage.addEventListener('contextmenu', (event) => {
    event.preventDefault();
    event.stopPropagation();
    const point = { x: event.clientX, y: event.clientY };
    const nodeEl = event.target.closest?.('.fc-node');
    const edgeEl = event.target.closest?.('[data-edge]');
    const groupEl = event.target.closest?.('.fc-group');
    if (nodeEl) return openNodeMenu(nodeEl.dataset.key, event);
    if (edgeEl) return openEdgeMenu(Number(edgeEl.dataset.edge), event);
    if (groupEl && groupEl.classList.contains('fc-chain')) {
      const chain = graph.chains.find((c) => c.id === groupEl.dataset.chain);
      if (chain) return openChainMenu(chain, event);
    }
    if (groupEl) return openGroupMenu(groupEl.dataset.group, event.clientX, event.clientY);
    // An arrow of a chain can sit under a node (its curve passes behind the card) —
    // the element under the cursor knows better than the one the event landed on.
    if (chainMenuUnder(point)) return;
    return openCanvasMenu(event);
  });

  // ------------------------------------------------------------------ palette
  if (plannedMode) {
    host.querySelectorAll('.fc-agent[data-flow]').forEach((item) => {
      item.addEventListener('dragstart', (event) => {
        event.dataTransfer.setData('text/plain', `flow:${item.dataset.flow}`);
        event.dataTransfer.effectAllowed = 'copy';
      });
    });
  }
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
    if (kindTag === 'flow') {
      // A flow dropped on the canvas — either on another flow (an arrow between the
      // two, the drop becoming the line's next step) or on an empty spot (a new line).
      dropFlow(value, point);
      return;
    }
    if (kindTag === 'agent') addNode('agent', value, x, y);
    else if (kindTag === 'command') addNode('script', null, x, y, value);
    else if (kindTag === 'kind') addNode(value, null, x, y);
    else if (kindTag === 'template') {
      insertTemplate(templatesList.find((t) => t.id === value), { x: snap(x), y: snap(y) });
    }
  });

  // ------------------------------------------------------------------ the bar
  // A planned canvas carries its own bar above the shell: the name of the line being
  // drawn, the dirty badge and the save button — the same way the flow editor carries
  // its own chrome, minus the routing.
  if (plannedMode) {
    const bar = document.createElement('div');
    bar.className = 'fc-bar';
    bar.innerHTML = `
      <label class="field fc-bar-name"><span class="lbl">Plan name</span>
        <input type="text" id="fc-bar-name" value="" placeholder="the plan you selected"></label>
      <span class="fc-dirty" id="fc-bar-dirty"></span>
      <span class="right" style="display:flex;gap:8px">
        <button class="btn small ghost" id="fc-bar-new">+ New plan</button>
        <button class="btn small primary" id="fc-bar-save">Save</button>
      </span>`;
    // The bar sits *inside* the host, above the shell — the shell is a grid with three
    // columns (palette, stage, inspector) and the bar must not become one of them.
    host.classList.add('fc-host-planned');
    host.insertAdjacentElement('afterbegin', bar);
    bar.querySelector('#fc-bar-new').onclick = () => newChainPrompt(null);
    bar.querySelector('#fc-bar-save').onclick = () => saveChains();
    // The bar's name field: the name of the line being drawn — typed once, kept.
    const nameIn = bar.querySelector('#fc-bar-name');
    nameIn.oninput = () => {
      const chain = barChain();
      if (chain) chain.name = nameIn.value;
      syncGroupFrames();
    };
    nameIn.onchange = () => {
      const chain = barChain();
      if (chain) { chain.name = nameIn.value.trim() || chain.name; nameIn.value = chain.name; }
      render();
    };
    // Ctrl/Cmd+S saves the lines — the same key the flow editor listens on.
    bar.addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        saveChains();
      }
    });
  }

  /**
   * The line the bar belongs to, remembered: "New plan" selects nothing yet, and
   * the bar must not fall back to an unrelated line while the name is being typed.
   */
  let lastChain = null;

  function rememberChain(chain) {
    lastChain = chain || null;
  }

  /**
   * The line the bar is about: the selected one, else the only one, else the last one
   * touched. The last case matters — "New plan" and a flow dropped on an empty spot
   * select nothing, and a name typed for a line the bar *shows* has to land on that
   * line and not nowhere.
   */
  function barChain() {
    if (selected?.type === 'chain') {
      return graph.chains.find((c) => c.id === selected.id) || null;
    }
    if (graph.chains.length === 1) return graph.chains[0];
    return graph.chains.includes(lastChain) ? lastChain : null;
  }

  /** Every edit of a planned canvas marks its bar. */
  function markBar() {
    barDirty = true;
    const badge = host.querySelector('#fc-bar-dirty');
    if (badge) badge.textContent = '● unsaved changes';
  }

  /** The onChange the canvas hands to every edit — the bar knows about them all. */
  const chainChange = () => {
    if (plannedMode) markBar();
    onChange?.();
  };

  /** The name field of the bar follows the line it is about (`barChain`). */
  function syncBar() {
    if (!plannedMode) return;
    const input = host.querySelector('#fc-bar-name');
    if (!input || document.activeElement === input) return;
    const chain = barChain();
    const value = chain ? chain.name : '';
    if (input.value !== value) input.value = value;
  }

  /** The save button of the bar — the view wires `onSaveChain` to the API. */
  /**
   * The steps of a line as the API stores them: where every node now sits and the sides
   * its arrows pass through — read back from the canvas, so a line that was dragged or
   * re-routed is saved the way it looks (and comes back that way).
   */
  function chainStepsOut(chain) {
    const members = chainStepNodes(chain);
    return (chain.steps || []).map((step, index) => {
      const node = members[index] || graph.nodes.find((n) => n.flow_id === step.flow_id);
      const previous = index > 0 ? members[index - 1] : null;
      const into = previous && node ? chainSides(previous, node) : null;
      return {
        ...step,
        position: node ? { x: Math.round(pos(node).x), y: Math.round(pos(node).y) }
          : storedPosition(step.position),
        from_port: into ? into.from_port : (step.from_port || null),
        to_port: into ? into.to_port : (step.to_port || null),
      };
    });
  }

  function chainsOut() {
    return graph.chains.map((chain) => ({
      id: chain.id, name: chain.name, enabled: chain.enabled,
      edges: [...(chain.edges || [])],
      steps: chainStepsOut(chain),
    }));
  }

  function saveChains() {
    barDirty = false;
    const input = host.querySelector('#fc-bar-name');
    if (input && input.value.trim()) {
      const target = barChain();
      if (target) target.name = input.value.trim();
    }
    const dirty = host.querySelector('#fc-bar-dirty');
    if (dirty) dirty.textContent = '';
    return onSaveChain?.(chainsOut());
  }

  /** The flow the point sits on, if any — a drop lands "on" what is under the cursor. */
  function nodeAt(point) {
    return graph.nodes.find((node) => {
      const p = pos(node);
      return point.x >= p.x && point.x <= p.x + NODE_W
        && point.y >= p.y && point.y <= p.y + NODE_H;
    }) || null;
  }

  function dropFlow(flowId, point) {
    const hit = nodeAt(point);
    const flow = flowsById[flowId];
    if (hit?.flow_id && hit.flow_id !== flowId) {
      // Dropped on another flow: the node lands beside it, the arrow joins the line
      // they belong to (or starts one of its own) — one render at the end, so the
      // frame is drawn around both and the arrow is the one the inspector opens on.
      const node = addFlowNode(flowId, { x: point.x + NODE_W * 0.7,
                                         y: point.y - NODE_H / 2 });
      const chain = dropChain(hit, node, '');
      chainChange?.();
      render();
      if (chain) {
        toast(`“${labelOf(node.key)}” now follows “${labelOf(hit.key)}” in “${chain.name}”`
              + ' — click the arrow to set its trigger, its strip to rename the line.');
        select({ type: 'edge', index: graph.edges.length - 1 });
      }
      return;
    }
    if (hit?.flow_id === flowId) {
      toast('That flow is already on the canvas', 'err');
      return;
    }
    // An empty spot: a new line of one flow (you can drop more onto it later).
    const node = addFlowNode(flowId, { x: point.x - NODE_W / 2, y: point.y - NODE_H / 2 });
    newChain([node]);
  }

  /** A node that stands for a flow (the card shows the flow's name). */
  function addFlowNode(flowId, spot) {
    const flow = flowsById[flowId];
    const node = { key: uniqueKey(flow?.name || 'flow'), kind: 'flow', flow_id: flowId,
                   label: flow?.name || 'flow',
                   x: snap(spot.x), y: snap(spot.y) };
    graph.nodes.push(node);
    return node;
  }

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
    chainChange?.();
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

  // ------------------------------------------------------------------ operations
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
    if (plannedMode && kind === 'flow') {
      // A flow dropped on the canvas — the node of a Planned line. It carries the
      // flow it points at (picked in the inspector); the trigger that starts it is
      // what its arrow says.
      node.flow_id = commandId || node.flow_id || null;
      node.label = flowsById[node.flow_id]?.name || node.label || 'flow';
    }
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
    chainChange?.();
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
    chainChange?.();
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
    chainChange?.();
    render();
    zoomed = false;      // after re-layouting, show the whole graph
    fitZoom();
    zoomed = true;
  }

  // ------------------------------------------------------------------ inspector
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
    else if (selected?.type === 'chain') { /* the chain stays selected on its own */ }
    else selected = null;
    if (!selected) {
      inspector.innerHTML = `<div class="fc-insp-empty">
        ${plannedMode ? `
        <h4>Nothing selected</h4>
        <p class="tiny faint">Drag a flow from the left column onto the canvas — drop it
        <b>on another flow</b> to connect them with an arrow, or on an empty spot to
        start a new plan.</p>
        <p class="tiny faint">Click an arrow to set what starts the flow it leads into;
        click the strip of a plan to rename it or delete the line.</p>` : `
        <h4>Nothing selected</h4>
        <p class="tiny faint">Click a node to edit its properties, or an edge to change
        the transition condition.</p>
        <p class="tiny faint">Add nodes by dragging them from the left column —
        including specific agents.</p>`}
        <p class="tiny faint">Shortcuts: <b>Delete</b> removes the selection,
        <b>Ctrl/Cmd+S</b> saves${plannedMode ? '' : ' the flow'}, <b>Ctrl+click</b> marks several nodes,
        <b>Shift+drag</b> marks a rectangle${plannedMode ? '' : ', <b>Ctrl+G</b> groups them'},
        <b>right-click</b> opens the menu of whatever is under the cursor.</p>
      </div>`;
      return;
    }

    if (selected.type === 'chain') {
      const chain = graph.chains.find((c) => c.id === selected.id);
      if (!chain) { selected = null; return renderInspector(); }
      const members = chainStepNodes(chain);
      inspector.innerHTML = `<h4>Plan</h4>
        ${field('Name', `<input type="text" id="fc-chain-name" value="${esc(chain.name)}">`)}
        <p class="fc-arrow-kind">
          ${members.length} ${members.length === 1 ? 'flow' : 'flows'}
          ${chain.enabled ? '' : ' · <span class="fc-badge">off</span>'}
        </p>
        ${(chain.steps || []).map((step, index) => {
          const flowId = step.flow_id;
          const trigger = step.trigger || {};
          const kind = trigger.kind || '';
          const said = index === 0
            ? (kind === 'cron' ? `cron ${trigger.schedule || ''}`.trim()
               : kind === 'webhook' ? 'on a webhook'
                 : kind === 'flow_run' ? `after ${trigger.source_outcome || 'any'}` : 'on demand')
            : arrowLabel(step) || 'no trigger yet';
          return `<div class="fc-chain-step" title="${esc(said)}">
            <span class="fc-chain-step-n">${index + 1}</span>
            <span class="fc-chain-step-name">${
              esc((flowsById[flowId] || {}).name || labelOf(nodeOfFlow(flowId)) || '—')}</span>
            <span class="tiny faint">${esc(said)}</span>
          </div>`;
        }).join('')}
        <p class="tiny faint" style="margin-top:8px">
          ${chain.id.startsWith('new:')
            ? 'Drawn here — press <b>Save</b> to store it (the triggers of its arrows are made then).'
            : 'Saved — every arrow points at a real trigger; edit one to change what starts its flow.'}
        </p>
        <div class="fc-insp-actions">
          ${chain.id.startsWith('new:') ? '' : `
          <button class="btn small primary" id="fc-chain-run"
            title="Run the whole line now, flow after flow">▶ Run the plan</button>`}
          <button class="btn small" id="fc-chain-rename">Rename…</button>
          <button class="btn small ghost" id="fc-chain-dup">Duplicate</button>
          <button class="btn small danger" id="fc-chain-del">Delete the plan</button>
        </div>`;
      const nameIn = inspector.querySelector('#fc-chain-name');
      // Typing a name re-renders the frame (and with it the inspector) — keep the
      // caret where it was, or the field eats itself after every letter.
      nameIn.oninput = () => {
        chain.name = nameIn.value;
        chainChange?.();
        syncGroupFrames();
      };
      nameIn.onchange = () => {
        chain.name = nameIn.value.trim() || chain.name;
        chainChange?.();
        render();
        const again = inspector.querySelector('#fc-chain-name');
        if (again) {
          again.focus();
          again.setSelectionRange(again.value.length, again.value.length);
        }
      };
      const runBtn = inspector.querySelector('#fc-chain-run');
      if (runBtn) runBtn.onclick = () => onRunChain?.(chain, { dirty: barDirty });
      inspector.querySelector('#fc-chain-rename').onclick = () => renameChain(chain);
      inspector.querySelector('#fc-chain-dup').onclick = () => duplicateChain(chain);
      inspector.querySelector('#fc-chain-del').onclick = () => deleteChain(chain.id, chain.name);
      return;
    }

    if (selected.type === 'edge') {
      const edge = graph.edges[selected.index];
      if (!edge) { selected = null; return renderInspector(); }
      const from = graph.nodes.find((n) => n.key === edge.from);
      const to = graph.nodes.find((n) => n.key === edge.to);
      // An arrow of a chain: the trigger that starts the flow it leads into.
      const arrow = plannedMode ? chainArrow(selected.index) : null;
      if (arrow) {
        const trigger = arrow.target.trigger || {};
        const kind = trigger.kind || 'flow_run';
        const outcome = trigger.source_outcome || 'any';
        // The first flow of a line has nothing before it to wait for — its trigger is
        // the start of the whole chain (a cron, a webhook, or run by hand).
        const head = (chainStepNodes(arrow.chain)[0] || {}).key === nodeOfFlow(arrow.target.flow_id);
        inspector.innerHTML = `<h4>${head ? 'Start of the chain' : 'Arrow'}</h4>
          <p class="fc-edge-desc"><b>${esc(labelOf(nodeOfFlow(arrow.target.flow_id)))}</b>
            <span class="faint">starts</span> ${head
              ? 'on what this says'
              : `when <b>${esc(labelOf(nodeOfFlow(chainStepNodes(arrow.chain)[0]?.flow_id
                || arrow.target.flow_id)))}</b> finishes`}</p>
          ${field('Trigger', `<select id="fc-arrow-kind">
            <option value="flow_run" ${kind === 'flow_run' ? 'selected' : ''}>after the previous flow</option>
            <option value="cron" ${kind === 'cron' ? 'selected' : ''}>on a cron</option>
            <option value="webhook" ${kind === 'webhook' ? 'selected' : ''}>on a webhook</option>
          </select>`)}
          <div id="fc-arrow-outcome" style="${kind === 'flow_run' ? '' : 'display:none'}">
            ${field('Waits for', `<select id="fc-arrow-outcome-sel">
              <option value="any" ${outcome === 'any' ? 'selected' : ''}>any finished run</option>
              <option value="succeeded" ${outcome === 'succeeded' ? 'selected' : ''}>only when it succeeded</option>
              <option value="failed" ${outcome === 'failed' ? 'selected' : ''}>only when it failed</option>
            </select>`)}
          </div>
          <div id="fc-arrow-cron" style="${kind === 'cron' ? '' : 'display:none'}">
            ${field('Cron', `<input type="text" id="fc-arrow-cron-in" class="mono"
              value="${esc(trigger.schedule || '')}" placeholder="0 3 * * *">`,
              'Five fields: minute hour day month weekday.')}
          </div>
          <div class="fc-insp-actions">
            <button class="btn small danger" id="fc-del-arrow">Delete the arrow</button>
          </div>`;
        const kindSel = inspector.querySelector('#fc-arrow-kind');
        const outcomeBox = inspector.querySelector('#fc-arrow-outcome');
        const cronBox = inspector.querySelector('#fc-arrow-cron');
        const cronIn = inspector.querySelector('#fc-arrow-cron-in');
        const apply = (next) => {
          arrow.target.trigger = { ...(arrow.target.trigger || {}), ...next };
          if (next.kind) arrow.target.trigger.kind = next.kind;
          chainChange?.();
          drawEdges();
          renderInspector();       // the label on the arrow follows the trigger
        };
        const sync = () => {
          outcomeBox.style.display = kindSel.value === 'flow_run' ? '' : 'none';
          cronBox.style.display = kindSel.value === 'cron' ? '' : 'none';
        };
        kindSel.onchange = () => {
          sync();
          if (kindSel.value === 'cron') apply({ kind: 'cron' });
          else if (kindSel.value === 'webhook') apply({ kind: 'webhook' });
          else apply({ kind: 'flow_run', source_outcome: outcome || 'any' });
        };
        inspector.querySelector('#fc-arrow-outcome-sel').onchange = (event) => {
          apply({ kind: 'flow_run', source_outcome: event.target.value });
        };
        cronIn.onchange = (event) => {
          apply({ kind: 'cron', schedule: event.target.value.trim() });
        };
        // The same entries the right-click menu of the arrow offers — one source of
        // truth (`chainArrowItems`), so the menu and this panel never disagree.
        const moreBtn = document.createElement('button');
        moreBtn.className = 'btn small ghost';
        moreBtn.textContent = 'More…';
        moreBtn.onclick = (event) => {
          const box = moreBtn.getBoundingClientRect();
          openMenu(box.right, box.top - 4, chainArrowItems(arrow, selected.index));
        };
        inspector.querySelector('.fc-insp-actions').appendChild(moreBtn);
        inspector.querySelector('#fc-del-arrow').onclick = deleteSelected;
        return;
      }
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
        chainChange?.();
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
          ? 'The agent\'s own prompt from its definition fills in "Prompt".'
          : 'This agent has no prompt — the node keeps its own text.')}
        ${field('Prompt', `<textarea id="fc-prompt" style="min-height:130px">${esc(node.prompt || '')}</textarea>`,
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
        ${field('Command', def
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
        chainChange?.();
        render();
      };
    };
    bind('#fc-label', 'label');
    bind('#fc-prompt', 'prompt');
    bind('#fc-message', 'message');
    bind('#fc-command', 'command');
    bind('#fc-note', 'note');
    bind('#fc-join', 'join');

    // Agent node: picking an agent drops its own prompt into "Prompt", so the node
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
          else toast('Your own text in "Prompt" was kept — clear it to take the agent\'s prompt', 'err');
        }
        if (node.effort === EFFORT_INHERIT || node.effort === undefined) {
          node.effort = EFFORT_INHERIT;   // follow the new agent's definition
        }
        chainChange?.();
        render();
      };
    }

    const effortSelectEl = inspector.querySelector('#fc-effort');
    if (effortSelectEl) {
      effortSelectEl.onchange = () => {
        node.effort = effortSelectEl.value;   // "__agent__", a level, or "" (the CLI default)
        chainChange?.();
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
        chainChange?.();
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
      chainChange?.();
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
        chainChange?.();
      };
    });
    inspector.querySelector('#fc-del-node').onclick = deleteSelected;
  }

  // ------------------------------------------------------------------ keyboard
  /**
   * The inspector field with focus — the re-render below replaces the whole inspector.
   *
   * Only once per commit: a field's handler often ends in a re-render of its own
   * (`render()` closes with `renderInspector()`), and that re-render would commit the
   * same field again — still in the DOM, still focused — whose handler renders again.
   * Without the guard the stack runs out under the arrow of a chain and under the
   * label of a node alike.
   */
  let committing = false;
  function commitFocusedField() {
    const el = document.activeElement;
    if (committing || !el || !inspector.contains(el)) return;
    committing = true;
    try {
      el.dispatchEvent(new Event('change'));
    } finally {
      committing = false;
    }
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
  if (plannedMode) loadChains(chainList);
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
      if (plannedMode) loadChains(graph.chains || []);
      clearSelection();
      ensurePositions(graph);
      zoomed = false;      // a new graph → fit the view again
      render();
    },
    // The lines of flows, as the canvas holds them (the save step sends these).
    getChains: () => chainsOut(),
    /**
     * The lines the server holds: the canvas redraws itself from them — every step gets
     * a node, every arrow between two steps an edge — and every step keeps the trigger
     * it was resolved with, so the arrow can say what starts its flow.
     *
     * Where the flows were *drawn* survives: a save happens in the middle of drawing,
     * and the drawing coming back would otherwise throw the arrangement away and lay
     * every line out in a row again.
     */
    setChains: (list) => {
      const placed = new Map(graph.nodes.filter((n) => n.flow_id)
        .map((n) => [n.flow_id, { x: n.x, y: n.y }]));
      loadChains(list);
      graph.nodes.forEach((node) => {
        const at = placed.get(node.flow_id);
        if (at) { node.x = at.x; node.y = at.y; }
      });
      zoomed = false;      // a fresh drawing → fit the view again
      render();
    },
    /** One line by id (the view's list uses it to jump to the canvas). */
    getChain: (id) => graph.chains.find((c) => String(c.id) === String(id)) || null,
    /** The frames as the canvas draws them (the walk reads it back). */
    chainsHtml,
    /** Pick a line on the canvas — the inspector opens on it. */
    selectChain: (id) => select({ type: 'chain', id }),
    /** Save every drawn line (the view wires `onSaveChain` to the API). */
    saveChains,
    renameChain,
    /** The bar of a planned canvas: the dirty badge, cleared after a save. */
    barDirty: () => barDirty,
    clearBarDirty: () => {
      barDirty = false;
      const badge = host.querySelector('#fc-bar-dirty');
      if (badge) badge.textContent = '';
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
