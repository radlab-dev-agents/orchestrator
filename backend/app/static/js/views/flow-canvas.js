import { esc, icon, toast } from '../ui.js';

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

export function createFlowCanvas({ host, graph, agents, commands, onChange, onSelect }) {
  const agentsById = Object.fromEntries((agents || []).map((a) => [a.id, a]));
  const commandsById = Object.fromEntries((commands || []).map((c) => [c.id, c]));
  let selected = null;          // {type: 'node'|'edge', key|index}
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
      <div class="fc-legend">
        <div><span class="fc-badge par">⟂</span> parallel branches</div>
        <div><span class="fc-badge">Σ all</span> waits for every input</div>
        <div><span class="fc-badge">Σ any</span> starts on the first one</div>
        <div class="tiny faint" style="margin-top:8px">
          Drag from the dot on the right edge of a node to connect.
          Click an edge to change its condition.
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

  function outPort(node) {
    const p = pos(node);
    if (direction === 'tb') return { x: p.x + NODE_W / 2, y: p.y + NODE_H };
    return { x: p.x + NODE_W, y: p.y + NODE_H / 2 };
  }

  function inPort(node) {
    const p = pos(node);
    if (direction === 'tb') return { x: p.x + NODE_W / 2, y: p.y };
    return { x: p.x, y: p.y + NODE_H / 2 };
  }

  function pathBetween(a, b) {
    if (direction === 'tb') {
      const dy = Math.max(36, Math.abs(b.y - a.y) * 0.45);
      return `M ${a.x} ${a.y} C ${a.x} ${a.y + dy}, ${b.x} ${b.y - dy}, ${b.x} ${b.y}`;
    }
    const dx = Math.max(44, Math.abs(b.x - a.x) * 0.45);
    return `M ${a.x} ${a.y} C ${a.x + dx} ${a.y}, ${b.x - dx} ${b.y}, ${b.x} ${b.y}`;
  }

  function levels() {
    const depth = {};
    const visiting = new Set();
    const preds = (key) => graph.edges.filter((e) => e.to === key).map((e) => e.from);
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
    return graph.edges.filter((e) => e.from === from)
      .some((e) => reachable(e.to, to, seen));
  }

  // ------------------------------------------------------------------ render
  function drawEdges() {
    const byKey = Object.fromEntries(graph.nodes.map((n) => [n.key, n]));
    edgeLayer.innerHTML = graph.edges.map((edge, index) => {
      const from = byKey[edge.from];
      const to = byKey[edge.to];
      if (!from || !to) return '';
      const a = outPort(from);
      const b = inPort(to);
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      const isSel = selected?.type === 'edge' && selected.index === index;
      const label = edge.condition && edge.condition !== 'always' ? edge.condition : '';
      return `<g class="fc-edge ${isSel ? 'sel' : ''}" data-edge="${index}">
        <path d="${pathBetween(a, b)}" class="fc-edge-hit"/>
        <path d="${pathBetween(a, b)}" class="fc-edge-line" marker-end="url(#fc-arrow)"/>
        ${label ? `<text x="${mid.x}" y="${mid.y - 6}" text-anchor="middle" class="fc-edge-label">${
          esc(label.length > 34 ? `${label.slice(0, 34)}…` : label)}</text>` : ''}
      </g>`;
    }).join('');

    edgeLayer.querySelectorAll('[data-edge]').forEach((group) => {
      group.addEventListener('pointerdown', (event) => {
        event.stopPropagation();
        select({ type: 'edge', index: Number(group.dataset.edge) });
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
    const remoteDot = node.kind === 'script' && commandDef?.runner_id
      ? ` ${icon('machine', 11)}` : '';
    const isSel = selected?.type === 'node' && selected.key === node.key;
    return `<div class="fc-node ${isSel ? 'sel' : ''}" data-key="${node.key}"
              style="left:${p.x}px;top:${p.y}px;--c:${meta.color}">
      <div class="fc-node-head">
        <span class="fc-node-icon">${meta.icon}</span>
        <span class="fc-node-title">${esc(node.label || node.key)}</span>
        ${parallel ? '<span class="fc-badge par" title="This branch can run in parallel with others">⟂</span>' : ''}
        ${joinCount > 1 ? `<span class="fc-badge" title="This node has ${joinCount} inputs">Σ ${node.join === 'any' ? 'any' : 'all'}</span>` : ''}
      </div>
      <div class="fc-node-sub">${esc(subtitle.length > 30 ? `${subtitle.slice(0, 30)}…` : subtitle)}${remoteDot}</div>
      <div class="fc-node-key mono">${esc(node.key)}</div>
      <div class="fc-port in" data-port="in" data-key="${node.key}" title="Input"></div>
      <div class="fc-port out" data-port="out" data-key="${node.key}" title="Drag to connect"></div>
    </div>`;
  }

  function render() {
    const groups = levels();
    const parallelKeys = new Set();
    Object.values(groups).forEach((group) => {
      if (group.length > 1) group.forEach((n) => parallelKeys.add(n.key));
    });
    const incomingCount = (key) => graph.edges.filter((e) => e.to === key).length;

    canvas.querySelectorAll('.fc-node').forEach((el) => el.remove());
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

    canvas.classList.toggle('tb', direction === 'tb');
    drawEdges();
    bindNodes();
    renderInspector();
    if (!zoomed) { fitZoom(); zoomed = true; } else { applyZoom(zoom); }
  }

  // ------------------------------------------------------------------ interakcje
  function bindNodes() {
    canvas.querySelectorAll('.fc-node').forEach((el) => {
      const key = el.dataset.key;
      const node = graph.nodes.find((n) => n.key === key);
      el.addEventListener('pointerdown', (event) => startDrag(event, node, el));
      el.querySelector('[data-port="out"]').addEventListener('pointerdown', (event) => {
        event.stopPropagation();
        startLinking(event, node);
      });
      el.querySelector('[data-port="in"]').addEventListener('pointerup', (event) => {
        event.stopPropagation();
        completeLinking(node);
      });
    });
  }

  function startDrag(event, node, el) {
    if (event.button !== 0) return;
    if (event.target.classList.contains('fc-port')) return;
    event.stopPropagation();
    select({ type: 'node', key: node.key }, { keepInspector: true });
    const startX = event.clientX;
    const startY = event.clientY;
    const origin = pos(node);
    el.classList.add('dragging');
    el.setPointerCapture(event.pointerId);
    let moved = false;

    const onMove = (move) => {
      const dx = (move.clientX - startX) / zoom;
      const dy = (move.clientY - startY) / zoom;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) moved = true;
      node.x = snap(origin.x + dx);
      node.y = snap(origin.y + dy);
      el.style.left = `${node.x}px`;
      el.style.top = `${node.y}px`;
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

  function startLinking(event, node) {
    if (event.button !== 0) return;
    const a = outPort(node);
    linking = { from: node.key, node };
    tempPath.style.display = 'block';
    tempPath.setAttribute('d', pathBetween(a, a));

    const onMove = (move) => {
      tempPath.setAttribute('d', pathBetween(a, toCanvas(move.clientX, move.clientY)));
    };
    const onUp = (up) => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      const element = document.elementFromPoint(up.clientX, up.clientY);
      const targetNode = element?.closest?.('.fc-node');
      tempPath.style.display = 'none';
      if (targetNode) completeLinking(graph.nodes.find((n) => n.key === targetNode.dataset.key));
      else { linking = null; render(); }
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  }

  function completeLinking(targetNode) {
    if (!linking || !targetNode) { linking = null; return; }
    const from = linking.from;
    const to = targetNode.key;
    linking = null;
    if (from === to) { toast('A node cannot be connected to itself', 'err'); render(); return; }
    if (graph.edges.some((e) => e.from === from && e.to === to)) {
      toast('This connection already exists', 'err'); render(); return;
    }
    if (reachable(to, from)) {
      toast('This edge would create a cycle — a flow must stay acyclic', 'err');
      render();
      return;
    }
    graph.edges.push({ from, to, condition: 'always' });
    onChange?.();
    select({ type: 'edge', index: graph.edges.length - 1 });
  }

  function select(target, opts = {}) {
    selected = target;
    canvas.querySelectorAll('.fc-node').forEach((el) => {
      el.classList.toggle('sel', target?.type === 'node' && el.dataset.key === target.key);
    });
    drawEdges();
    if (!opts.keepInspector) renderInspector();
  }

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
  });

  stage.addEventListener('pointerdown', (event) => {
    if (event.target === stage || event.target === canvas ||
        event.target.id === 'fc-edges' || event.target === edgeLayer) {
      select(null);
    }
  });

  host.querySelector('[data-dir]').onclick = (event) => {
    direction = direction === 'tb' ? 'lr' : 'tb';
    event.currentTarget.textContent = direction === 'tb' ? '↕' : '↔';
    layoutGraph();
    onChange?.();
    render();
    fitZoom();
  };

  host.querySelectorAll('[data-zoom]').forEach((btn) => {
    btn.onclick = () => {
      const action = btn.dataset.zoom;
      if (action === 'in') applyZoom(zoom + 0.15);
      else if (action === 'out') applyZoom(zoom - 0.15);
      else fitZoom();
    };
  });

  stage.addEventListener('wheel', (event) => {
    if (!(event.ctrlKey || event.metaKey)) return;
    event.preventDefault();
    applyZoom(zoom + (event.deltaY > 0 ? -0.08 : 0.08));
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
    }
    if (kind === 'approval') node.message = 'Approve the result of the previous step.';
    if (kind === 'script') {
      // A predefined command: the node points at the definition (text, timeout
      // and machine live there); `command` is only the display snapshot.
      node.command = commandDef ? commandDef.command : 'git status --short';
      if (commandDef) node.command_id = commandDef.id;
    }
    if (kind === 'note') node.note = 'A note for humans — the node is skipped during execution.';
    graph.nodes.push(node);
    onChange?.();
    render();
    select({ type: 'node', key: node.key });
    // a new node may land outside the view — scroll the canvas to it
    canvas.querySelector(`.fc-node[data-key="${node.key}"]`)
      ?.scrollIntoView({ block: 'center', inline: 'center' });
    return node;
  }

  function deleteSelected() {
    if (!selected) return;
    if (selected.type === 'node') {
      const key = selected.key;
      graph.nodes = graph.nodes.filter((n) => n.key !== key);
      graph.edges = graph.edges.filter((e) => e.from !== key && e.to !== key);
    } else if (selected.type === 'edge') {
      graph.edges.splice(selected.index, 1);
    }
    selected = null;
    onChange?.();
    render();
  }

  function layoutGraph(target = graph) {
    const previous = graph;
    graph = target;
    const groups = levels();
    let depth = 0;
    Object.keys(groups).map(Number).sort((a, b) => a - b).forEach((level) => {
      groups[level].forEach((node, row) => {
        if (direction === 'tb') {
          node.x = snap(70 + row * (NODE_W + 70));
          node.y = snap(40 + depth * (NODE_H + 56));
        } else {
          node.x = snap(60 + depth * (NODE_W + 90));
          node.y = snap(50 + row * (NODE_H + 46));
        }
      });
      depth += 1;
    });
    graph = previous;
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

  function renderInspector() {
    if (!selected) {
      inspector.innerHTML = `<div class="fc-insp-empty">
        <h4>Nothing selected</h4>
        <p class="tiny faint">Click a node to edit its properties, or an edge to change
        the transition condition.</p>
        <p class="tiny faint">Add nodes by dragging them from the left column —
        including specific agents.</p>
        <p class="tiny faint">Shortcuts: <b>Delete</b> removes the selection,
        <b>Ctrl/Cmd+S</b> saves the flow.</p>
      </div>`;
      return;
    }

    if (selected.type === 'edge') {
      const edge = graph.edges[selected.index];
      if (!edge) { selected = null; return renderInspector(); }
      const from = graph.nodes.find((n) => n.key === edge.from);
      const to = graph.nodes.find((n) => n.key === edge.to);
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
    // is replaced.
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
      selected = { type: 'node', key: next };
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
  function onKeyDown(event) {
    const tag = document.activeElement?.tagName;
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return;
    if (event.key === 'Delete' || event.key === 'Backspace') {
      if (selected) {
        event.preventDefault();
        deleteSelected();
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
  render();

  return {
    // `position` is the field the API keeps — the flat `x`/`y` only drive the canvas.
    getGraph: () => ({
      nodes: graph.nodes.map((n) => ({ ...n, position: pos(n) })),
      edges: graph.edges.map((e) => ({ ...e })),
    }),
    reload: (next) => {
      graph = next;
      graph.nodes = graph.nodes || [];
      graph.edges = graph.edges || [];
      selected = null;
      ensurePositions(graph);
      zoomed = false;      // a new graph → fit the view again
      render();
    },
    layout: autoLayout,
    addNode,
    deleteSelected,
    destroy: () => document.removeEventListener('keydown', onKeyDown),
  };
}
