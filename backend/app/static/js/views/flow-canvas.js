import { esc, foldName, helpLink, icon, moreOptions, toast, openMenu, closeMenu, promptText, confirmAction, modal, makeResizable } from '../ui.js';
import { helperOn, helperFeature, helperStream, helperComplete } from '../helper.js';
import { api } from '../api.js';
import { inputKeys, kvEditor, promptKeys, readKv, wireKv } from '../kv.js';
import { attachedFilesHtml, attachmentBoxes } from '../attached-files.js';
import { findEnv, followEnvs } from '../env-match.js';
import { EFFORT_INHERIT, EFFORT_LEVELS, effortSelect, nodeEffortLevel, nodeEffortValue } from './effort.js';
import { conditionText, curveBetween, curvePath, curvePoint, crowdedSteps, fanOut, findAgentNode, layoutFlowGraph,
         organicLayoutGraph } from './flow-diagram.js';
import { autolayoutGraph } from './flow-layout.js';
import { brokenRefs, dropOn, lineOf, mappingOf, moveItem, permuteFlow, reorderSteps,
         triggerNotes } from './reorder.js';
import { createHistory } from './history.js';
import { mountBlockSettings, planGaps } from '../block-settings.js';
import { stepNotify, stepNotifyNotes, wireStepNotify } from '../notify-rules.js';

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
  agent: { icon: icon('agent', 14), label: 'Agent', hint: 'An agent does a task', color: 'var(--kind-agent)' },
  approval: { icon: icon('approval', 14), label: 'Approval', hint: 'Stops until you approve', color: 'var(--kind-approval)' },
  script: { icon: icon('script', 14), label: 'Script', hint: 'Runs a shell command', color: 'var(--kind-script)' },
  // D3: another flow as one node, and a list fanned out into one run per item.
  subflow: { icon: icon('subflow', 14), label: 'Another flow', hint: 'Runs another flow and waits for it', color: 'var(--kind-subflow)' },
  foreach: { icon: icon('repeat', 14), label: 'Repeat for each', hint: 'Runs a flow once for every item of a list', color: 'var(--kind-foreach)' },
  decision: { icon: icon('decision', 14), label: 'Decision', hint: 'Chooses the way by a condition', color: 'var(--kind-decision)' },
  pull_request: { icon: icon('pull', 14), label: 'Pull request', hint: 'Pushes the changes of the run and opens a pull request', color: 'var(--kind-pull)' },
  note: { icon: icon('note', 14), label: 'Note', hint: 'A comment on the drawing — never runs', color: 'var(--kind-note)' },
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
                                   projectId = null,
                                   templates = [], onSaveGroup = null, onRenameGroup = null,
                                   onDeleteGroup = null, flows = [], chains = [],
                                   onNewChain = null, onSaveChain = null,
                                   onDeleteChain = null, onRenameChain = null,
                                   onRunChain = null, singleChain = false,
                                   onNewPlan = null, onAgentFiles = null, onStepFiles = null,
                                   onOpenFlow = null, flowId = null, flowName = '', flowDescription = '',
                                   runners = [], readonly = false }) {
  // Read-only: the drawing is a preview — selection, zoom and pan stay, every
  // edit entry point below refuses. The host owns saving; this owns the canvas.
  const isReadonly = () => !!readonly;
  const refuseEdit = () => { toast('This flow is read-only — unlock it to edit', 'err'); return true; };
  const agentsById = Object.fromEntries((agents || []).map((a) => [a.id, a]));
  const commandsById = Object.fromEntries((commands || []).map((c) => [c.id, c]));
  const flowsById = Object.fromEntries((flows || []).map((f) => [f.id, f]));
  // Everything the editor offers - agents, commands, groups, flows - belongs to
  // this project's own library or to the global one (and, when a node or flow
  // already uses it, another project's). The palette sections and the inspector
  // pickers keep the scopes apart, so a name never has to guess its library.
  const scopeOf = (item) => !item?.project_id ? 'global'
    : (projectId && item.project_id === projectId) ? 'project' : 'other';
  const SCOPE_LABELS = { project: 'This project', other: 'Other projects', global: 'Global' };
  const scopeGroups = (items) => ['project', 'other', 'global']
    .map((scope) => [scope, (items || []).filter((item) => scopeOf(item) === scope)])
    .filter(([, list]) => list.length);
  const scopedOptions = (items, optionHtml) => scopeGroups(items)
    .map(([scope, list]) => `<optgroup label="${SCOPE_LABELS[scope]}">`
      + `${list.map(optionHtml).join('')}</optgroup>`).join('');
  const paletteGroups = (items, itemHtml) => scopeGroups(items)
    .map(([scope, list]) => `<div class="fc-pal-scope">${SCOPE_LABELS[scope]}</div>`
      + list.map(itemHtml).join('')).join('');
  let templatesList = templates || [];    // the group library shown in the palette
  // Planned mode: `flows` are the nodes you drag on, `chains` the lines already drawn
  // (each one a chain of the API, its steps pointing at flows and triggers). Both are
  // optional — a canvas without them is the flow editor it always was.
  let flowsList = flows || [];
  let chainList = chains || [];
  const plannedMode = Boolean(onNewChain);
  let barDirty = false;        // the planned bar: something was drawn and not saved yet
  // Stored chains removed or merged away on the canvas — deleted on the server only
  // after surviving chains are saved, so any moved triggers stay alive.
  const removedChainIds = new Set();
  // A plan name / description typed before the first flow is dropped onto an empty canvas.
  let pendingChainName = '';
  let pendingChainDescription = '';
  // Selection is a set of nodes plus a set of edges (Ctrl+click, Shift+drag marquee);
  // `selected` stays the single item the inspector talks about — the last one touched.
  let selected = null;          // {type: 'node'|'edge'|'chain', key|index|id}
  const selNodes = new Set();   // node keys
  const selEdges = new Set();   // edge indexes
  // A right-click may select (so its menu can act on the item), but that alone
  // must not summon the Properties panel - only a left-click opens it. While
  // held, graph redraws leave the inspector alone; a left-click clears it.
  let inspectorHeld = false;
  // The clipboard lives at module level (`CLIPBOARD`): copy in one flow, paste in another.
  let zoomed = false;
  let linking = null;           // {from, x1, y1}
  // Undo / redo: a snapshot of the drawing after every edit (`history.js`).
  const undoStack = createHistory();
  let savedDrawing = null;      // Planned: the drawing as the server holds it
  let recording = false;        // a snapshot is about to be taken
  let typedIn = null;           // the text field behind the change being recorded
  let pointerHeld = false;      // no undo while something is being dragged

  host.innerHTML = `
    <div class="fc-grid${plannedMode ? '' : ' fc-no-inspector'}">
    <aside class="fc-palette">
      ${plannedMode ? `
      <h4>Flows</h4>
      <div class="fc-agents" id="fc-flows">
        ${flowsList.length ? paletteGroups(flowsList, (flow) => `
          <div class="fc-agent" draggable="true" data-flow="${flow.id}"
               title="${esc(flow.name)} — drag onto the canvas or double-click">
            <span class="fc-agent-ico">${icon('flow', 14)}</span>
            <span class="fc-agent-name">${esc(flow.name)}</span>
          </div>`)
          : '<p class="tiny faint">No flows yet.</p>'}
      </div>
      ${singleChain ? '' : `
      <h4>Plans</h4>
      <div class="fc-agents" id="fc-chains"></div>`}` : `
      <input type="search" id="fc-pal-search" placeholder="Find a step, agent…" aria-label="Find in the list" autocomplete="off">
      <h4>Add a step</h4>
      <div class="fc-pal-items">
        ${Object.entries(KINDS).map(([kind, meta]) => `
          <div class="fc-pal-item" draggable="true" data-kind="${kind}" style="--c:${meta.color}" title="${esc(meta.hint)}">
            <span>${meta.icon}</span><span>${meta.label}</span>
          </div>`).join('')}
      </div>
      <h4>Agents</h4>
      <div class="fc-agents">
        ${(agents || []).length ? paletteGroups(agents || [], (agent) => `
          <div class="fc-agent" draggable="true" data-agent="${agent.id}" title="Drag onto the canvas">
            <span class="fc-agent-ico">${agent.emoji ? esc(agent.emoji) : icon('agent', 14)}</span>
            <span class="fc-agent-name">${esc(agent.name)}</span>
            ${agent.runner_id ? `<span class="fc-dot" title="this agent runs on a remote machine">${icon('machine', 13)}</span>` : ''}
          </div>`) : '<p class="tiny faint">No agents yet — create one in Library.</p>'}
      </div>
      <h4>Commands</h4>
      <div class="fc-agents">
        ${(commands || []).length ? paletteGroups(commands || [], (cmd) => `
          <div class="fc-agent" draggable="true" data-command="${cmd.id}"
               title="${esc(cmd.command)}">
            <span class="fc-agent-ico">${icon('script', 14)}</span>
            <span class="fc-agent-name">${esc(cmd.name)}</span>
            ${cmd.runner_id ? `<span class="fc-dot" title="this command runs on a remote machine">${icon('machine', 13)}</span>` : ''}
          </div>`) : '<p class="tiny faint">No commands yet — create one in Library.</p>'}
      </div>
      <h4>Groups</h4>
      <div class="fc-agents" id="fc-tpls"></div>`}
      <details class="fc-legend"><summary>How to draw</summary>
        ${plannedMode ? `
        <div class="fc-legend-row">${icon('flow', 12)} <span>A flow; each arrow sets its trigger</span></div>
        <div class="tiny faint mt-8">
          Drag a flow onto the canvas — drop it <b>on another flow</b> to connect:
          the arrow says what starts the second one (after the first finishes, on a
          cron, on a webhook). Drag a flow onto an empty spot to start a new chain.
          Click an arrow to change its trigger; click its strip to rename the chain.
          Drop a flow on another flow <b>of the same plan</b> to move it there,
          or <b>on an arrow</b> to put it between the two — a flow already on the
          canvas goes between the two the same way when dragged onto an arrow.
          <b>Drag an arrow</b> onto another flow to reorder or extend the plan.
        </div>` : `
        <div><span class="fc-badge par">⟂</span> parallel branches</div>
        <div><span class="fc-badge">Σ all</span> waits for every input</div>
        <div><span class="fc-badge">Σ any</span> starts on the first one</div>
        <div class="tiny faint mt-8">
          Drag from a dot on any side of a node to connect — the arrow
          marks the flow direction. Click an edge to change its condition.
          Drop a node <b>on another node</b> to change the order.
          Drop a block from this list — or a block already on the canvas —
          <b>on an arrow</b> to insert it there.
          <b>Drag an arrow</b> (or its head) to another node to move it.
          Scroll zooms; dragging the background pans.
        </div>`}
        <div class="tiny faint mt-8">
          <b>Right-click</b> anything for its menu · <b>Ctrl+click</b> marks several
          steps · <b>Shift+drag</b> marks a rectangle${plannedMode ? '' : ' · <b>Ctrl+G</b> groups them'} ·
          <b>Ctrl+Z</b> undoes.
        </div>
      </details>
    </aside>
    <div class="fc-stage-wrap">
    <div class="fc-stage" id="fc-stage" tabindex="0" aria-label="Flow diagram">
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
    </div>
    <div class="fc-zoom">
      <button class="btn small ghost" data-history="undo" title="Undo (Ctrl/Cmd+Z)"
              aria-label="Undo">↶</button>
      <button class="btn small ghost" data-history="redo" title="Redo (Ctrl/Cmd+Shift+Z)"
              aria-label="Redo">↷</button>
      <span class="fc-zoom-sep"></span>
      <button class="btn small ghost" data-zoom="out" title="Zoom out">−</button>
      <button class="btn small ghost" data-zoom="fit" id="fc-zoom-label" title="Fit to window">100%</button>
      <button class="btn small ghost" data-zoom="in" title="Zoom in">+</button>
      <button class="btn small ghost" data-dir title="Switch layout direction">↕</button>
    </div>
    </div>
    <aside class="fc-inspector${plannedMode ? '' : ' fc-inspector-closable'}" id="fc-inspector-panel"
           aria-label="Properties"${plannedMode ? '' : ' hidden'}>
      ${plannedMode ? '' : `<div class="fc-inspector-toolbar"><span>Settings of the step</span>
        <button type="button" class="btn small ghost ico-only" id="fc-inspector-close"
                aria-label="Close properties panel" title="Close properties panel">${icon('x', 15)}</button></div>`}
      <div id="fc-inspector"></div>
    </aside>
    </div>
  `;

  // Search in the palette: what does not match hides, and so does a heading left empty.
  const palSearch = host.querySelector('#fc-pal-search');
  const filterPalette = () => {
    if (!palSearch) return;
    const wanted = foldName(palSearch.value.trim());
    const palette = palSearch.closest('.fc-palette');
    palette.querySelectorAll('.fc-pal-item, .fc-agent').forEach((el) => {
      el.hidden = Boolean(wanted) && !foldName(`${el.textContent} ${el.title}`).includes(wanted);
    });
    palette.querySelectorAll('h4').forEach((head) => {
      const list = head.nextElementSibling;
      head.hidden = Boolean(wanted) && !list?.querySelector('.fc-pal-item:not([hidden]), .fc-agent:not([hidden])');
      list.hidden = head.hidden;
    });
    palette.querySelectorAll('.fc-pal-scope').forEach((el) => { el.hidden = Boolean(wanted); });
  };
  if (palSearch) palSearch.oninput = filterPalette;

  const stage = host.querySelector('#fc-stage');
  const scaler = host.querySelector('#fc-scaler');
  const canvas = host.querySelector('#fc-canvas');
  let zoom = 1;
  // A narrow panel reads better top-to-bottom; a wide one left-to-right.
  let direction = (stage.clientWidth || 700) < 900 ? 'tb' : 'lr';
  const edgeLayer = host.querySelector('#fc-edge-layer');
  const tempPath = host.querySelector('#fc-temp');
  let edgeEnds = [];          // per edge: where the arrow is drawn from and to (+ sides)
  const inspector = host.querySelector('#fc-inspector');
  const inspectorPanel = host.querySelector('#fc-inspector-panel');
  let notifyChannels = [];        // where messages can go, for the step panel
  api.get('/api/notify-channels').then((list) => { notifyChannels = list; }).catch(() => {});
  let moreOpen = false;           // the "More options" fold of the step panel
  let inspectorBlocked = false;   // the host asked for no Properties panel at all
  const closeInspector = host.querySelector('#fc-inspector-close');
  if (closeInspector) closeInspector.onclick = () => {
    commitFocusedField();
    clearSelection();
    paintSelection();
    renderInspector();
    stage.focus({ preventScroll: true });
  };
  // Files attached to agents and steps — uploads outlive a re-render of the inspector.
  const fileBoxes = attachmentBoxes(host);
  const stepScopes = new WeakMap();      // node -> its box (the key may be renamed)
  let stepScopeCount = 0;
  const stepScope = (node) => {
    if (!stepScopes.has(node)) stepScopes.set(node, `step:${++stepScopeCount}`);
    return stepScopes.get(node);
  };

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
    removedChainIds.clear();
    graph.chains = chainList.map((chain) => ({
      id: chain.id, name: chain.name, description: chain.description || '',
      enabled: chain.enabled !== false, one_copy: Boolean(chain.one_copy),
      steps: (chain.steps || []).map((step) => ({
        flow_id: step.flow_id, trigger_id: step.trigger_id || null,
        from_port: step.from_port || null, to_port: step.to_port || null,
        // Where the step was drawn — the canvas puts the flow back there instead of
        // laying the line out again on every load (`ensureChainNodes`).
        position: storedPosition(step.position),
        node_key: null,
        // What the arrow says comes with the step — the server resolved it, so the
        // canvas can show it (and change it) before the next save.
        trigger: step.trigger ? { ...step.trigger } : { kind: 'flow_run', source_outcome: 'any' },
        // What is set on the block for its flow; null = nothing was touched yet.
        settings: step.settings || null,
      })),
      edges: [],
    }));
    graph.nodes = [];
    graph.edges = [];
    graph.groups = [];
    lastChain = graph.chains.length === 1 ? graph.chains[0] : null;
    if (graph.chains.length) {
      pendingChainName = '';
      pendingChainDescription = '';
    }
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

  /** Actual rendered dimensions of a node card (falls back to defaults before paint). */
  function nodeSize(node) {
    const el = node ? canvas.querySelector(`.fc-node[data-key="${CSS.escape(node.key)}"]`) : null;
    return {
      w: el?.offsetWidth || NODE_W,
      h: el?.offsetHeight || NODE_H,
    };
  }

  function portCenter(node) {
    const p = pos(node);
    const { w, h } = nodeSize(node);
    return { x: p.x + w / 2, y: p.y + h / 2 };
  }

  /** A point on a node's side; `off` spreads it along the side when several
   * edges share one (see the fan-out in drawEdges). */
  function portPoint(node, side, off = 0) {
    const p = pos(node);
    const { w, h } = nodeSize(node);
    switch (side) {
      case 'top': return { x: p.x + w / 2 + off, y: p.y };
      case 'bottom': return { x: p.x + w / 2 + off, y: p.y + h };
      case 'left': return { x: p.x, y: p.y + h / 2 + off };
      default: return { x: p.x + w, y: p.y + h / 2 + off };
    }
  }

  /** The side of a node the point faces — used when a link is dropped on the body. */
  function facingSide(node, point) {
    const p = pos(node);
    const { w, h } = nodeSize(node);
    const dx = point.x - (p.x + w / 2);
    const dy = point.y - (p.y + h / 2);
    if (Math.abs(dx) / w > Math.abs(dy) / h) return dx >= 0 ? 'right' : 'left';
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
    const sa = nodeSize(from);
    const sb = nodeSize(to);
    return {
      from_port: facingSide(from, { x: b.x + sb.w / 2, y: b.y + sb.h / 2 }),
      to_port: facingSide(to, { x: a.x + sa.w / 2, y: a.y + sa.h / 2 }),
    };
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
    edgeEnds = [];
    const spread = plannedMode ? new Map() : fanOut(graph.edges.map((edge) => {
      const from = byKey[edge.from], to = byKey[edge.to];
      if (!from || !to) return null;
      const facing = chainSides(from, to);
      return { from: edge.from, to: edge.to,
               sideA: SIDE_VEC[edge.from_port] ? edge.from_port : facing.from_port,
               sideB: SIDE_VEC[edge.to_port] ? edge.to_port : facing.to_port };
    }), (key) => ({ ...pos(byKey[key]), ...nodeSize(byKey[key]) }));
    const crowded = plannedMode ? new Set() : crowdedSteps(flowEdges());
    edgeLayer.innerHTML = graph.edges.map((edge, index) => {
      const from = byKey[edge.from];
      const to = byKey[edge.to];
      if (!from || !to) return '';
      // Stored ports win (they are the drawing); an edge without them — saved
      // before ports existed, or written programmatically — leaves through the
      // sides the two nodes face each other with, whatever the direction.
      let sideA = SIDE_VEC[edge.from_port] ? edge.from_port : null;
      let sideB = SIDE_VEC[edge.to_port] ? edge.to_port : null;
      if (!sideA || !sideB) {
        const sides = chainSides(from, to);
        sideA = sideA || sides.from_port;
        sideB = sideB || sides.to_port;
      }
      let a = portPoint(from, sideA, spread.get(`${index}:from`) || 0);
      let b = portPoint(to, sideB, spread.get(`${index}:to`) || 0);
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
      const curve = curveBetween(a, sideA, b, sideB);
      const d = curvePath(curve);
      edgeEnds[index] = { from: { ...a, side: sideA }, to: { ...b, side: sideB } };
      const mid = curvePoint(curve, 0.5);
      const isSel = selEdges.has(index);
      // A link to a note: dashed, no arrowhead (there is no direction), no label
      // (there is no condition — nothing runs on it).
      const link = isLink(edge);
      // A chain arrow says what starts its flow — the trigger it carries, or the
      // outcome it waits for; a plain edge says its condition.
      const label = link ? ''
        : arrow ? (arrowLabel(arrow.target) || arrow.target?.source_outcome || 'any')
          : (edge.condition && edge.condition !== 'always' ? conditionText(edge.condition) : '');
      return `<g class="fc-edge ${isSel ? 'sel' : ''}${link ? ' link' : ''}${
        crowded.has(edge.to) && !link ? ' faint' : ''}${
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
        const index = Number(group.dataset.edge);
        if (event.ctrlKey || event.metaKey) { toggleSelect({ type: 'edge', index }); return; }
        if (isReadonly()) { select({ type: 'edge', index }); return; }   // a click selects; a drag does not rewire
        const at = toCanvas(event.clientX, event.clientY);
        const { from, to } = edgeEnds[index];
        const far = (p) => Math.hypot(p.x - at.x, p.y - at.y);
        startEdgeDrag(event, index, far(from) < far(to) ? 'from' : 'to');
      });
    });
  }

  /** 📎 on an agent step: the agent's files plus the step's own. */
  function fileBadge(node) {
    if (node.kind !== 'agent') return '';
    const own = node.files?.length || 0;
    const agents = agentsById[node.agent_id]?.files?.length || 0;
    if (!own && !agents) return '';
    return `<span class="fc-badge files" title="Attached files — the agent's: ${agents}, `
      + `this step's: ${own}">${icon('attach', 9)} ${own + agents}</span>`;
  }

  /** Update the badges in place — a full render would take the focus away. */
  function paintFileBadges() {
    canvas.querySelectorAll('.fc-node').forEach((el) => {
      const node = graph.nodes.find((n) => n.key === el.dataset.key);
      el.querySelector('.fc-badge.files')?.remove();
      if (node) el.querySelector('.fc-node-head').insertAdjacentHTML('beforeend', fileBadge(node));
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
          : node.kind === 'subflow'
            ? (node.flow_id
              ? (flowsById[node.flow_id]?.name || '⚠ missing flow')
              : 'pick a flow')
            : node.kind === 'foreach'
              ? (node.flow_id
                ? `${node.items || 'list'} → ${flowsById[node.flow_id]?.name || '⚠ missing flow'}`
                : (node.items || 'pick a flow + items'))
              : node.kind === 'approval' ? (node.message || 'a human approves')
                : node.kind === 'pull_request' ? (node.message || 'title from the task')
                : node.kind === 'decision'
                  ? (node.cases || []).map((c) => c.label).filter(Boolean).join(' · ') || 'decision'
                  : (node.note || 'note');
    // A sub-flow / fan-out pointing at a flow that no longer exists.
    const missingTarget = (node.kind === 'subflow' || node.kind === 'foreach')
      && node.flow_id && !flowsById[node.flow_id];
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
                : isFlowNode ? (flow ? flow.name : 'A flow — pick one in the inspector')
                  : node.kind === 'subflow' ? 'Runs another flow as this node and waits for it'
                    : node.kind === 'foreach' ? 'Runs the flow once per item of a list'
                      : node.kind === 'decision' ? 'Picks the first matching case and routes the flow by its label'
                        : ''}"
              style="left:${p.x}px;top:${p.y}px;--c:${isFlowNode ? 'var(--kind-flow)' : meta.color}">
      <div class="fc-node-head">
        <span class="fc-node-icon">${isFlowNode ? icon('flow', 14) : meta.icon}</span>
        <span class="fc-node-title">${esc(node.label || node.key)}</span>
        ${effort ? `<span class="fc-badge effort" title="Reasoning effort for this node">${icon('bolt', 9)} ${esc(effort)}</span>` : ''}
        ${node.rivals?.length ? `<span class="fc-badge" title="${node.rivals.length + 1} agents do this step, you choose the best result">${node.rivals.length + 1} agents</span>` : ''}
        ${node.kind === 'agent' && node.until ? `<span class="fc-badge" title="${esc(`Repeats until “${node.until}” passes, at most ${node.until_tries || 5} times`)}">↻ ${node.until_tries || 5}</span>` : ''}
        ${isNoteNode ? '<span class="fc-badge note" title="Sticky note — not a step">not a step</span>' : ''}
        ${isFlowNode && node.flow_id && !flow ? '<span class="fc-badge note" title="This flow no longer exists">missing</span>' : ''}
        ${missingTarget ? '<span class="fc-badge note" title="This flow no longer exists">missing</span>' : ''}
        ${parallel ? '<span class="fc-badge par" title="This branch can run in parallel with others">⟂</span>' : ''}
        ${joinCount > 1 ? `<span class="fc-badge" title="This node has ${joinCount} inputs">Σ ${node.join === 'any' ? 'any' : 'all'}</span>` : ''}
        ${fileBadge(node)}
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
    // Frames go in first so they stay behind the nodes they hold, then re-measure
    // after the node cards are in the DOM so actual card heights are never clipped.
    canvas.insertAdjacentHTML('afterbegin',
      (plannedMode ? chainsHtml() : '') + graph.groups.map(groupHtml).join(''));
    canvas.insertAdjacentHTML('beforeend', graph.nodes.map((node) =>
      nodeHtml(node, parallelKeys.has(node.key), incomingCount(node.key))).join(''));
    syncGroupFrames();

    let maxX = 640;
    let maxY = 420;
    graph.nodes.forEach((node) => {
      const p = pos(node);
      const { w, h } = nodeSize(node);
      maxX = Math.max(maxX, p.x + w + 80);
      maxY = Math.max(maxY, p.y + h + 80);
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
    refreshInspector();
    if (!zoomed) { fitZoom(); zoomed = true; } else { applyZoom(zoom); }
  }

  // ------------------------------------------------------------------ interactions
  function bindNodes() {
    canvas.querySelectorAll('.fc-node').forEach((el) => {
      const key = el.dataset.key;
      const node = graph.nodes.find((n) => n.key === key);
      el.addEventListener('pointerdown', (event) => startDrag(event, node, el));
      // Only pointerdown lives on the port — the release is resolved by the window
      // listener of `startLinking` / `startEdgeDrag`, which finds the port under the
      // cursor itself.
      el.querySelectorAll('.fc-port').forEach((port) => {
        port.addEventListener('pointerdown', (event) => {
          event.stopPropagation();
          if (isReadonly()) return;
          if (event.button !== 0) return;
          const arriving = arrowHeadAt(node.key, port.dataset.port);
          if (arriving === null) startLinking(event, node, port.dataset.port);
          else startEdgeDrag(event, arriving, 'to');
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
    if (isReadonly()) { select({ type: 'node', key: node.key }); return; }   // a click selects and opens the locked inspector; a drag does not move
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
    // A lone card can be dropped on an arrow to go between its two ends — the same
    // insert a palette drag makes (see `insertNodeOnEdge`). A note is not a step,
    // and a card hidden in a collapsed group cannot be grabbed on its own anyway.
    const insertable = movers.length === 1 && insertableNode(node)
      && !hiddenByCollapse(node.key);
    const startX = event.clientX;
    const startY = event.clientY;
    el.classList.add('dragging');
    el.setPointerCapture(event.pointerId);
    let moved = false;
    let drop = null;            // a single card over another one: a reorder on release

    const onMove = (move) => {
      const dx = (move.clientX - startX) / zoom;
      const dy = (move.clientY - startY) / zoom;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) moved = true;
      // The arrows widen while a card that could go into one is on the move,
      // exactly as they do for a palette drag (`placing`).
      if (moved && insertable) stage.classList.add('placing');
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
      if (moved && movers.length === 1) {
        // An arrow under the pointer wins over a card under it: `insertAtForNode`
        // answers null over another card, so the two never light up together.
        const onEdge = insertable ? insertAtForNode(move.clientX, move.clientY, node) : null;
        if (onEdge !== null) {
          markArrow(onEdge);
          drop = markDrop(el, null);
        } else {
          markArrow(null);
          drop = markDrop(el, dropAt(move.clientX, move.clientY, node));
        }
      }
    };
    const onUp = (up) => {
      el.classList.remove('dragging');
      el.removeEventListener('pointermove', onMove);
      el.removeEventListener('pointerup', onUp);
      el.removeEventListener('pointercancel', onUp);
      const reorder = up.type === 'pointerup' ? drop : null;
      // Recomputed at the release point, not taken from the last move: the pointer
      // may have settled on the arrow without another move event.
      const insert = up.type === 'pointerup' && insertable
        ? insertAtForNode(up.clientX, up.clientY, node) : null;
      stage.classList.remove('placing');
      markArrow(null);
      markDrop(el, null);
      if (insert !== null) {
        insertNodeOnEdge(insert, node);
      } else if (reorder) {
        node.x = origins[node.key].x;      // the places do the moving, not the pointer
        node.y = origins[node.key].y;
        applyReorder(reorder.plan, node.key);
      } else if (moved) {
        // Moving a card is not asking about it: a closed panel stays closed.
        if (!plannedMode && inspectorPanel.hidden) inspectorHeld = true;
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

  // ------------------------------------------------------------------ reorder
  // Drop a card on another one (or "Move earlier / later"): the steps change places,
  // arrows and positions stay — see `reorder.js`.

  /** What dropping the card of `node` on `target` would do — null: it is just a move. */
  function dropPlan(node, target) {
    if (!plannedMode) return dropOn(graph, node.key, target.key);
    const chain = chainOfNode(node.key);
    if (!chain || chain !== chainOfNode(target.key)) return null;
    const indexOf = (key) => chain.steps.findIndex((step) => step.node_key === key);
    const range = chain.steps.map((_, i) => i);
    return { kind: 'move', chain, order: moveItem(range, indexOf(node.key), indexOf(target.key)) };
  }

  /** The card under the pointer that the dragged one can be dropped on. */
  function dropAt(clientX, clientY, dragged) {
    const point = toCanvas(clientX, clientY);
    const target = [...graph.nodes].reverse().find((n) => {
      if (n === dragged || hiddenByCollapse(n.key)) return false;
      const p = pos(n);
      const { w, h } = nodeSize(n);
      return point.x >= p.x && point.x <= p.x + w && point.y >= p.y && point.y <= p.y + h;
    });
    const plan = target ? dropPlan(dragged, target) : null;
    return plan ? { key: target.key, plan } : null;
  }

  /** Lights up the card a release would act on, with what it would do. */
  function markDrop(el, drop) {
    canvas.querySelector('.fc-node.fc-drop')?.classList.remove('fc-drop');
    el.classList.toggle('over-drop', Boolean(drop));
    const target = drop && canvas.querySelector(`.fc-node[data-key="${CSS.escape(drop.key)}"]`);
    if (target) {
      target.dataset.drop = drop.plan.kind === 'swap' ? 'swap places' : 'move here';
      target.classList.add('fc-drop');
    }
    return drop;
  }

  /** The `nodes.<key>` references that already read a step not running before them. */
  const brokenNow = () => new Set(brokenRefs(graph).map((b) => `${b.reader}|${b.ref}`));

  /** Says which references a change of order has just broken (`known`: those before). */
  function warnBroken(known) {
    brokenRefs(graph).filter((b) => !known.has(`${b.reader}|${b.ref}`)).slice(0, 3)
      .forEach((b) => toast(`“${labelOf(b.reader)}” reads nodes.${b.ref}, but `
        + `“${labelOf(b.ref)}” no longer runs before it`, 'err'));
  }

  function applyReorder(plan, key) {
    if (plan.chain) {
      applyPlanOrder(plan.chain, plan.order);
    } else {
      const known = brokenNow();
      permuteFlow(graph, plan.mapping);
      warnBroken(known);
    }
    clearSelection();
    selected = { type: 'node', key };
    selNodes.add(key);
    chainChange?.();
    render();
    if (plan.kind === 'swap') {
      const [a, b] = [...plan.mapping.keys()];
      toast(`Swapped “${labelOf(a)}” and “${labelOf(b)}”`, 'ok');
    } else {
      const line = plan.chain ? plan.chain.steps.map((step) => step.node_key) : plan.line;
      toast(`New order: ${line.slice(0, 6).map(labelOf).join(' → ')}${
        line.length > 6 ? ' → …' : ''}`, 'ok');
    }
  }

  /** A plan's steps take the order `order` (old indexes) — see `reorderSteps`. */
  function applyPlanOrder(chain, order) {
    const before = chain.steps;
    const autoName = isAutoChainName(chain);
    const places = before.map((step) => {
      const node = nodeForStep(step);
      return node ? pos(node) : storedPosition(step.position);
    });
    chain.steps = reorderSteps(before, order);
    chain.steps.forEach((step, index) => {
      if (!places[index]) return;
      step.position = { ...places[index] };
      const node = nodeForStep(step);
      if (node) Object.assign(node, places[index]);
    });
    if (autoName) chain.name = suggestChainName(chainStepNodes(chain));
    rebuildChainEdges();
    triggerNotes(before, chain.steps, (step) => labelOf(step.node_key))
      .forEach((note) => toast(note.text, note.warn ? 'err' : ''));
  }

  /** The “Move earlier / later” entries of a step's menu. */
  function moveEntries(key) {
    const chain = plannedMode ? chainOfNode(key) : null;
    const line = plannedMode
      ? (chain?.steps || []).map((step) => step.node_key)
      : lineOf(graph, key);
    const at = line.indexOf(key);
    if (selNodes.size > 1 || line.length < 2 || at < 0) return [];
    const move = (to) => () => {
      if (plannedMode) {
        applyReorder({ chain, order: moveItem(line.map((_, i) => i), at, to) }, key);
      } else {
        const after = moveItem(line, at, to);
        applyReorder({ mapping: mappingOf(line, after), line: after }, key);
      }
    };
    return [
      { label: 'Move earlier', disabled: isReadonly() || at === 0, onClick: move(at - 1) },
      { label: 'Move later', disabled: isReadonly() || at === line.length - 1, onClick: move(at + 1) },
      '-',
    ];
  }

  function startLinking(event, node, fromSide) {
    if (event.button !== 0) return;
    const side = SIDE_VEC[fromSide] ? fromSide : defaultSide(true);
    const a = portPoint(node, side);
    linking = { from: node.key, node, fromSide: side };
    tempPath.style.display = 'block';
    tempPath.setAttribute('d', curvePath(curveBetween(a, side, a, side)));

    const onMove = (move) => {
      const point = toCanvas(move.clientX, move.clientY);
      // The curve ends through the side the hovered node faces (or, over empty space,
      // the side the pointer leaves the source port through).
      const hovered = graph.nodes.find((n) => {
        if (n === node) return false;
        const p = pos(n);
        const { w, h } = nodeSize(n);
        return point.x >= p.x && point.x <= p.x + w
          && point.y >= p.y && point.y <= p.y + h;
      });
      const endSide = hovered ? facingSide(hovered, point)
        : (Math.abs(point.x - a.x) > Math.abs(point.y - a.y)
          ? (point.x >= a.x ? 'right' : 'left')
          : (point.y >= a.y ? 'bottom' : 'top'));
      tempPath.setAttribute('d', curvePath(curveBetween(a, side, point, endSide)));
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
    if (plannedMode) {
      connectPlannedNodes(from, to, fromSide, targetSide);
      return;
    }
    if (graph.edges.some((e) => e.from === from && e.to === to)) {
      toast('This connection already exists', 'err'); render(); return;
    }
    const link = isNote(from) || isNote(to);
    if (!link && reachable(to, from)) {
      toast('An arrow back would make a loop. To repeat a step, open it and fill “Repeat until this command passes”. '
        + 'To change the order, drop one card on the other.', 'err');
      render();
      return;
    }
    const index = graph.edges.length;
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
    chainChange?.();
    select({ type: 'edge', index });
  }

  /**
   * Connects two flow nodes in Planned mode by updating `chain.steps` (the single
   * source of truth that gets saved) and rebuilding `graph.edges` from it. Handles
   * loose nodes, prepending/inserting into a chain, and merging two chains.
   */
  function connectPlannedNodes(fromKey, toKey, fromSide, targetSide) {
    const fromNode = graph.nodes.find((n) => n.key === fromKey);
    const toNode = graph.nodes.find((n) => n.key === toKey);
    if (!fromNode || !toNode) { render(); return; }

    const chainA = chainOfNode(fromKey);
    const chainB = chainOfNode(toKey);
    let targetChain = null;
    let notice = '';

    if (!chainA && !chainB) {
      if (fromNode.flow_id === toNode.flow_id) {
        toast('Each flow can appear once in a plan', 'err'); render(); return;
      }
      if (singleChain && graph.chains.length >= 1) {
        toast('Connect this flow to the plan on the canvas', 'err'); render(); return;
      }
      targetChain = {
        id: `new:${slug(pendingChainName || fromNode.label || 'plan', 'plan')}_${Date.now()}`,
        name: pendingChainName.trim() || suggestChainName([fromNode, toNode]),
        description: pendingChainDescription,
        steps: [
          makeStep(fromNode),
          makeStep(toNode, { kind: 'flow_run', source_outcome: 'any' }, fromSide, targetSide),
        ],
        enabled: true,
        edges: [],
      };
      pendingChainName = '';
      pendingChainDescription = '';
      graph.chains.push(targetChain);
    } else if (chainA && !chainB) {
      if (chainA.steps.some((step) => step.flow_id === toNode.flow_id)) {
        toast('That flow is already in this plan — each flow can appear once', 'err');
        render(); return;
      }
      const idxA = chainA.steps.findIndex((step) => step.node_key === fromKey);
      const nextStep = makeStep(toNode, { kind: 'flow_run', source_outcome: 'any' },
                                fromSide, targetSide);
      chainA.steps.splice(idxA + 1, 0, nextStep);
      if (idxA < chainA.steps.length - 2) {
        notice = `Inserted “${toNode.label}” between “${fromNode.label}” and “${labelOf(chainA.steps[idxA + 2].node_key)}”`;
      } else if (isAutoChainName(chainA)) {
        chainA.name = suggestChainName(chainStepNodes(chainA));
      }
      targetChain = chainA;
    } else if (!chainA && chainB) {
      if (chainB.steps.some((step) => step.flow_id === fromNode.flow_id)) {
        toast('That flow is already in this plan — each flow can appear once', 'err');
        render(); return;
      }
      const idxB = chainB.steps.findIndex((step) => step.node_key === toKey);
      const prevStep = makeStep(fromNode);
      const toStep = chainB.steps[idxB];
      const hadSchedule = idxB === 0 && (toStep.trigger?.kind === 'cron' || toStep.trigger?.kind === 'webhook');
      toStep.trigger = {
        ...(toStep.trigger || {}),
        kind: 'flow_run',
        source_outcome: toStep.trigger?.source_outcome || 'any',
      };
      toStep.from_port = fromSide;
      toStep.to_port = targetSide;
      chainB.steps.splice(idxB, 0, prevStep);
      if (hadSchedule) {
        notice = `“${fromNode.label}” is now the start of “${chainB.name}” — click it if it should run on a cron or webhook`;
      } else if (isAutoChainName(chainB)) {
        chainB.name = suggestChainName(chainStepNodes(chainB));
      }
      targetChain = chainB;
    } else if (chainA === chainB) {
      const idxA = chainA.steps.findIndex((step) => step.node_key === fromKey);
      const idxB = chainA.steps.findIndex((step) => step.node_key === toKey);
      if (idxB === idxA + 1) {
        toast('This connection already exists', 'err'); render(); return;
      }
      // Both already on this line: the link says "B follows A" — move B there.
      const order = chainA.steps.map((_, i) => i).filter((i) => i !== idxB);
      order.splice(order.indexOf(idxA) + 1, 0, idxB);
      applyPlanOrder(chainA, order);
      chainChange?.();
      render();
      toast(`Moved “${toNode.label}” right after “${fromNode.label}”`, 'ok');
      const moved = graph.edges.findIndex((e) => e.from === fromKey && e.to === toKey);
      if (moved >= 0) select({ type: 'edge', index: moved });
      return;
    } else {
      // Merging two separate chains (`chainA` -> `chainB`)
      const idsA = new Set(chainA.steps.map((step) => step.flow_id));
      if (chainB.steps.some((step) => idsA.has(step.flow_id))) {
        toast('These plans share a flow — each flow can appear once in a plan', 'err');
        render(); return;
      }
      const idxA = chainA.steps.findIndex((step) => step.node_key === fromKey);
      const idxB = chainB.steps.findIndex((step) => step.node_key === toKey);
      if (idxB !== 0) {
        toast(`Connect to the first flow of “${chainB.name}” (or delete its incoming arrow first)`, 'err');
        render(); return;
      }
      const toStep = chainB.steps[0];
      toStep.trigger = {
        ...(toStep.trigger || {}),
        kind: 'flow_run',
        source_outcome: toStep.trigger?.source_outcome || 'any',
      };
      toStep.from_port = fromSide;
      toStep.to_port = targetSide;
      const autoBoth = isAutoChainName(chainA) && isAutoChainName(chainB);
      chainA.steps.splice(idxA + 1, 0, ...chainB.steps);
      if (autoBoth) chainA.name = suggestChainName(chainStepNodes(chainA));
      const bIdx = graph.chains.indexOf(chainB);
      if (bIdx >= 0) graph.chains.splice(bIdx, 1);
      if (!String(chainB.id).startsWith('new:')) removedChainIds.add(chainB.id);
      if (lastChain?.id === chainB.id) lastChain = chainA;
      targetChain = chainA;
      notice = idxA < chainA.steps.length - chainB.steps.length - 1
        ? `Merged “${chainB.name}” into “${chainA.name}” after “${fromNode.label}”`
        : `Merged “${toNode.label}” into “${chainA.name}” — click the arrow to set its trigger`;
    }

    rememberChain(targetChain);
    rebuildChainEdges();
    chainChange?.();
    render();
    const newEdgeIndex = graph.edges.findIndex(
      (edge) => edge.chain_id === targetChain.id && edge.from === fromKey && edge.to === toKey);
    toast(notice || `“${toNode.label}” now follows “${fromNode.label}” in “${targetChain.name}”`
          + ' — click the arrow to set its trigger.');
    if (newEdgeIndex >= 0) select({ type: 'edge', index: newEdgeIndex });
  }

  // ------------------------------------------------------------------ moving an arrow
  /**
   * The arrow a press on this port takes by the head instead of drawing a new one: the
   * selected arrow ending here, or the arrow ending here when it is the only one at this
   * port. A port that arrows leave from keeps drawing, so a step can still fan out.
   */
  function arrowHeadAt(key, side) {
    const at = (end) => graph.edges.map((edge, index) => ({ edge, index }))
      .filter(({ edge, index }) => edge[end] === key && edgeEnds[index]?.[end].side === side);
    const heads = at('to');
    const picked = heads.find(({ index }) => selEdges.has(index));
    if (picked) return picked.index;
    return heads.length === 1 && !at('from').length ? heads[0].index : null;
  }

  function markArrowTarget(key) {
    canvas.querySelector('.fc-node.fc-drop')?.classList.remove('fc-drop');
    const el = key && canvas.querySelector(`.fc-node[data-key="${CSS.escape(key)}"]`);
    if (!el) return;
    el.dataset.drop = 'move arrow here';
    el.classList.add('fc-drop');
  }

  /**
   * Drag one end of an arrow (`end`: 'from' | 'to') to another node, or to another side
   * of the same one. A press without a drag just selects the arrow.
   */
  function startEdgeDrag(event, index, end) {
    if (isReadonly()) { select({ type: 'edge', index }); return; }
    const edge = graph.edges[index];
    const other = end === 'to' ? 'from' : 'to';
    const fixed = edgeEnds[index][other];
    const startX = event.clientX;
    const startY = event.clientY;
    let moving = false;
    stage.classList.add('moving-arrow');

    const onMove = (move) => {
      if (!moving) {
        if (Math.hypot(move.clientX - startX, move.clientY - startY) < 4) return;
        moving = true;
        edgeLayer.querySelector(`[data-edge="${index}"]`)?.classList.add('moving');
        if (!isLink(edge)) tempPath.setAttribute('marker-end', 'url(#fc-arrow)');
        tempPath.style.display = 'block';
      }
      const point = toCanvas(move.clientX, move.clientY);
      const target = [...graph.nodes].reverse().find((n) => {
        if (hiddenByCollapse(n.key)) return false;
        const p = pos(n);
        const { w, h } = nodeSize(n);
        return point.x >= p.x && point.x <= p.x + w && point.y >= p.y && point.y <= p.y + h;
      });
      // Over empty space the loose end faces the end that stays.
      const dx = fixed.x - point.x;
      const dy = fixed.y - point.y;
      const side = target ? facingSide(target, point)
        : Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? 'right' : 'left') : (dy > 0 ? 'bottom' : 'top');
      tempPath.setAttribute('d', end === 'to'
        ? curvePath(curveBetween(fixed, fixed.side, point, side))
        : curvePath(curveBetween(point, side, fixed, fixed.side)));
      markArrowTarget(target && target.key !== edge[other] ? target.key : null);
    };
    const onUp = (up) => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      stage.classList.remove('moving-arrow');
      if (!moving) { select({ type: 'edge', index }); return; }
      tempPath.style.display = 'none';
      tempPath.removeAttribute('marker-end');
      markArrowTarget(null);
      const element = document.elementFromPoint(up.clientX, up.clientY);
      const key = element?.closest?.('.fc-node')?.dataset.key;
      const target = up.type === 'pointerup' && graph.nodes.find((n) => n.key === key);
      if (!target) { render(); return; }            // dropped on nothing: it stays put
      moveArrow(index, end, target.key, element.closest('.fc-port')?.dataset.port
        || facingSide(target, toCanvas(up.clientX, up.clientY)));
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  /** The arrow's `end` was dropped on side `side` of the node `key`. */
  function moveArrow(index, end, key, side) {
    if (isReadonly()) return;
    const edge = graph.edges[index];
    if (key === edge[end]) {                        // the same node, maybe another side
      if (!plannedMode && edge[`${end}_port`] !== side) {
        edge[`${end}_port`] = side;
        chainChange?.();
      }
      render();
      select({ type: 'edge', index });
      return;
    }
    const from = end === 'from' ? key : edge.from;
    const to = end === 'to' ? key : edge.to;
    if (from === to) { toast('A node cannot be connected to itself', 'err'); render(); return; }
    if (plannedMode) { movePlanArrow(index, end, from, to, side); return; }
    if (graph.edges.some((e) => e.from === from && e.to === to)) {
      toast('This connection already exists', 'err'); render(); return;
    }
    const link = isNote(from) || isNote(to);
    graph.edges.splice(index, 1);                   // the arrow itself closes no cycle
    const cycle = !link && reachable(to, from);
    graph.edges.splice(index, 0, edge);
    if (cycle) {
      toast('This would create a cycle — to change the order, drop one card on the other', 'err');
      render();
      return;
    }
    const wasLink = isLink(edge);
    const known = brokenNow();
    edge.from = from;
    edge.to = to;
    edge[`${end}_port`] = side;
    if (link) edge.condition = 'always';
    else if (wasLink) edge.condition = 'on_success';
    chainChange?.();
    clearSelection();
    render();
    select({ type: 'edge', index });
    toast(`Arrow moved: “${labelOf(from)}” → “${labelOf(to)}”`, 'ok');
    warnBroken(known);
  }

  /**
   * A plan is a line, so a moved arrow says "`to` follows `from`" — exactly what drawing
   * that arrow says: the line reorders, or takes the flow in. A flow that joins the line
   * this way waits for the outcome the moved arrow waited for.
   */
  function movePlanArrow(index, end, from, to, side) {
    const arrow = chainArrow(index);
    if (!arrow) { render(); return; }
    const { chain, target } = arrow;
    const outcome = target.trigger?.source_outcome || 'any';
    const dropped = end === 'from' ? from : to;
    const joins = chainOfNode(dropped) !== chain;
    const edge = graph.edges[index];
    connectPlannedNodes(from, to, end === 'from' ? side : edge.from_port,
                        end === 'to' ? side : edge.to_port);
    const step = joins && chain.steps.find((s) => s.node_key === dropped);
    if (step?.trigger?.kind === 'flow_run' && step.trigger.source_outcome !== outcome) {
      step.trigger.source_outcome = outcome;
      rebuildChainEdges();
      render();
    }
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
    inspectorHeld = false;
  }

  /** A plain pick: one node, one edge or one chain, replacing whatever was selected. */
  function select(target, opts = {}) {
    clearSelection();
    selected = target;
    if (target?.type === 'node') selNodes.add(target.key);
    if (target?.type === 'edge') selEdges.add(target.index);
    paintSelection();
    // Selecting from a right-click menu arms the menu; it does not open the
    // Properties - a left-click does (in the flow editor; Planned has no panel).
    inspectorHeld = Boolean(opts.fromMenu) && !plannedMode;
    if (!opts.keepInspector && !inspectorHeld) renderInspector();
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
    inspectorHeld = false;   // Ctrl+click is a left-click: the Properties may open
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
    const members = groupMembers(group);
    if (!members.length) return null;
    const boxes = members.map((node) => ({ ...pos(node), ...nodeSize(node) }));
    const left = Math.min(...boxes.map((b) => b.x));
    const top = Math.min(...boxes.map((b) => b.y));
    const right = Math.max(...boxes.map((b) => b.x + b.w));
    const bottom = Math.max(...boxes.map((b) => b.y + b.h));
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
    if (isReadonly()) return;
    const group = graph.groups.find((g) => g.id === id);
    if (!group) return;
    group.collapsed = !group.collapsed;
    chainChange?.();
    render();
  }

  let highlightTimer = null;

  function clearNodeHighlight() {
    if (highlightTimer) { clearTimeout(highlightTimer); highlightTimer = null; }
    canvas.querySelectorAll('.fc-node.highlighted')
      .forEach((el) => el.classList.remove('highlighted'));
  }

  /**
   * Centre a node — the one a run-preview double-click landed on — and pulse
   * it until the user interacts with the stage or four seconds pass.
   * Returns false when neither the key nor the agent is on this canvas any
   * more, so the caller can tell the user instead of highlighting nothing.
   */
  function highlightNode(target) {
    const node = findAgentNode(graph.nodes, {
      key: typeof target === 'string' ? target : target?.key,
      agent_id: typeof target === 'string' ? null : target?.agent_id,
    });
    if (!node) return false;
    // A node inside a collapsed group is not drawn — open the group so the
    // card exists to centre on.
    const group = hiddenByCollapse(node.key);
    if (group) { group.collapsed = false; render(); }
    select({ type: 'node', key: node.key });
    const el = canvas.querySelector(`.fc-node[data-key="${CSS.escape(node.key)}"]`);
    if (!el) return false;
    clearNodeHighlight();
    el.classList.add('highlighted');
    const { w, h } = nodeSize(node);
    const p = pos(node);
    stage.scrollLeft = Math.max(0, (p.x + w / 2) * zoom - stage.clientWidth / 2);
    stage.scrollTop = Math.max(0, (p.y + h / 2) * zoom - stage.clientHeight / 2);
    const dismiss = () => clearNodeHighlight();
    stage.addEventListener('pointerdown', dismiss, { once: true });
    stage.addEventListener('wheel', dismiss, { once: true });
    highlightTimer = setTimeout(clearNodeHighlight, 4000);
    return true;
  }

  function startGroupDrag(event, id) {
    if (event.button !== 0) return;
    if (isReadonly()) { const g = graph.groups.find((x) => x.id === id); if (g) selectGroup(g); return; }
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
    if (isReadonly()) return refuseEdit();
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
    if (isReadonly()) return;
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
    if (isReadonly()) return;
    const drop = new Set(keys);
    group.nodes = (group.nodes || []).filter((k) => !drop.has(k));
    graph.groups = graph.groups.filter((g) => g.nodes.length);
    chainChange?.();
    render();
  }

  async function renameGroup(group) {
    if (isReadonly()) return;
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
    if (isReadonly()) return [];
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

    const files = [];
    const created = payload.nodes.map((node) => {
      const copy = JSON.parse(JSON.stringify(node));
      // Files belong to the flow; a group saved by an earlier version pins them to a step.
      if (copy.files && onStepFiles) {
        files.push(...copy.files);
        delete copy.files;
      }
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
    if (files.length) onStepFiles(files);
    return created;
  }

  function pasteClipboard(at = null) {
    if (!CLIPBOARD) { toast('Nothing copied yet', 'err'); return []; }
    return pastePayload(CLIPBOARD, at);
  }

  function duplicateSelection() {
    if (isReadonly()) return;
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

  /** The members of `nodes` that are not global, in node order. */
  function nonGlobalMembers(nodes) {
    const out = []; const seen = new Set();
    for (const node of nodes || []) {
      let item = null;
      if (node.kind === 'subflow' || node.kind === 'foreach') item = flowsById[node.flow_id];
      else if ((node.kind || 'agent') === 'agent') item = agentsById[node.agent_id];
      else if (node.kind === 'script') item = commandsById[node.command_id];
      if (item?.project_id && !seen.has(item.id)) { seen.add(item.id); out.push(item); }
    }
    return out;
  }

  /**
   * Save a payload to the group library. A global share is only offered with
   * a warning when a member is not globally available: accepting makes those
   * members global too (the backend promotes them with the group). The
   * backend is the authority — a member this editor could not look up falls
   * through to its 400 and gets the same warning before a retry.
   */
  async function saveNodesAsGroup({ name, nodes, edges }, { global: shareGlobally = false } = {}) {
    if (isReadonly()) return refuseEdit();
    if (!onSaveGroup) { toast('The group library is not available here', 'err'); return null; }
    let makeGlobal = false;
    if (shareGlobally) {
      const local = nonGlobalMembers(nodes);
      if (local.length) {
        const names = local.map((item) => item.name || item.id).join(', ');
        const ok = await confirmAction(
          `${names} ${local.length === 1 ? 'is' : 'are'} not available globally. `
          + 'Sharing this group globally will make them available globally too.',
          'Make everything global');
        if (!ok) return null;
        makeGlobal = true;
      }
    }
    try {
      return await onSaveGroup({ name, description: '', nodes, edges,
                                 global: shareGlobally, make_global: makeGlobal });
    } catch (err) {
      // A plain save from a global flow lands in the global library too, and
      // a member the editor could not look up falls through to the backend
      // either way: ask before the retry promotes anything.
      if (!makeGlobal && err?.status === 400
          && /not available globally/i.test(err.message || '')) {
        if (!await confirmAction(
          `${err.message} Accepting will make them global too.`,
          'Make everything global')) return null;
        return onSaveGroup({ name, description: '', nodes, edges,
                             global: true, make_global: true });
      }
      throw err;
    }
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
    return saveNodesAsGroup({ name, nodes: payload.nodes, edges: payload.edges });
  }

  function saveGroupAsTemplate(group) {
    if (!onSaveGroup) { toast('The group library is not available here', 'err'); return null; }
    const payload = payloadFromKeys(group.nodes || []);
    if (!payload.nodes.length) return null;
    return saveNodesAsGroup({ name: group.name, nodes: payload.nodes,
                             edges: payload.edges });
  }

  /** Prompt for a name and share the current selection in the global library. */
  async function shareSelectionGlobally() {
    const keys = [...selectionKeys()];
    if (!keys.length) return;
    const name = await promptText({
      title: 'Share globally', label: 'Group name', value: suggestGroupName(keys),
      hint: 'A global group lands in the shared library — every project can insert it.',
      okLabel: 'Share globally',
    });
    if (!name) return;
    const payload = payloadFromKeys(keys);
    saveNodesAsGroup({ name, nodes: payload.nodes, edges: payload.edges },
                     { global: true });
  }

  /**
   * The identity of a group for global dedupe — members, prompts and wiring,
   * not node keys (a paste regenerates those). Mirrors `groups.py:_signature`.
   */
  function groupSignature(nodes, edges) {
    const keyOf = (node) => {
      if (node.kind === 'subflow' || node.kind === 'foreach')
        return `flow:${node.flow_id || ''}`;
      if (node.kind === 'script')
        return node.command_id ? `command:${node.command_id}`
                               : `script:${(node.command || '').trim()}`;
      if ((node.kind || 'agent') === 'agent')
        return `agent:${node.agent_id || ''}|${(node.prompt || '').trim()}`;
      return `${node.kind}:${(node.label || '').trim()}`;
    };
    const keys = new Map((nodes || []).map((node) => [node.key, keyOf(node)]));
    const members = [...keys.values()].sort().join('\n');
    const wiring = (edges || []).map(
      (edge) => `${keys.get(edge.from) || ''}->${keys.get(edge.to) || ''}`)
      .sort().join('\n');
    return `${members}\n---\n${wiring}`;
  }

  /** A global template with this name and membership already exists. */
  function globalShareExists(name, nodes, edges) {
    const signature = groupSignature(nodes, edges);
    return templatesList.some((template) => !template.project_id
      && template.name === name && template.nodes?.length
      && groupSignature(template.nodes, template.edges || []) === signature);
  }

  /** Share a frame already saved in this flow in the global library. */
  function shareGroupGlobally(group) {
    if (!onSaveGroup) { toast('The group library is not available here', 'err'); return null; }
    const payload = payloadFromKeys(group.nodes || []);
    if (!payload.nodes.length) return null;
    if (globalShareExists(group.name, payload.nodes, payload.edges)) {
      toast(`Group “${group.name}” is already in the global library`, 'ok');
      return null;
    }
    return saveNodesAsGroup({ name: group.name, nodes: payload.nodes,
                             edges: payload.edges }, { global: true });
  }

  /** Share a library template (e.g. a project one) in the global library. */
  function shareTemplateGlobally(template) {
    if (!onSaveGroup) { toast('The group library is not available here', 'err'); return null; }
    if (!template?.nodes?.length) return null;
    if (globalShareExists(template.name, template.nodes, template.edges || [])) {
      toast(`Group “${template.name}” is already in the global library`, 'ok');
      return null;
    }
    return saveNodesAsGroup({ name: template.name, nodes: template.nodes,
                             edges: template.edges || [] }, { global: true });
  }

  function renderTemplateList() {
    const box = host.querySelector('#fc-tpls');
    if (!box) return;
    box.innerHTML = templatesList.length ? paletteGroups(templatesList, (template) => `
      <div class="fc-agent fc-tpl" draggable="true" data-template="${esc(template.id)}"
           title="${esc(template.description || 'Drag onto the canvas to insert')}">
        <span class="fc-agent-ico">${icon('flow', 13)}</span>
        <span class="fc-agent-name">${esc(template.name)}</span>
        <span class="fc-dot tiny">${template.node_count ?? (template.nodes || []).length}</span>
      </div>`)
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
          { label: (!template.project_id || globalShareExists(
              template.name, template.nodes, template.edges || []))
            ? 'Already in the global library' : 'Share globally…',
            disabled: !template.project_id || globalShareExists(
              template.name, template.nodes, template.edges || []),
            onClick: () => shareTemplateGlobally(template) },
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
  function nodeForStep(step) {
    if (!step) return null;
    if (step.node_key) {
      const byKey = graph.nodes.find((n) => n.key === step.node_key);
      if (byKey) return byKey;
    }
    return graph.nodes.find((n) => n.flow_id === step.flow_id) || null;
  }

  function makeStep(node, trigger = null, fromPort = null, toPort = null) {
    return {
      flow_id: node.flow_id || null,
      trigger_id: null,
      from_port: fromPort || null,
      to_port: toPort || null,
      position: { x: Math.round(pos(node).x), y: Math.round(pos(node).y) },
      node_key: node.key,
      trigger: trigger ? { ...trigger } : { kind: 'flow_run', source_outcome: 'any' },
    };
  }

  function chainStepNodes(chain) {
    return (chain.steps || []).map((step) => nodeForStep(step)).filter(Boolean);
  }

  function chainOfNode(nodeKey) {
    if (!nodeKey) return null;
    return graph.chains.find((chain) =>
      (chain.steps || []).some((step) => step.node_key === nodeKey)) || null;
  }

  function isAutoChainName(chain) {
    if (!chain || !String(chain.id).startsWith('new:')) return false;
    const names = (chain.steps || []).map((step) =>
      (flowsById[step.flow_id] || {}).name || nodeForStep(step)?.label || '');
    if (!names.length) return true;
    const auto1 = names.join(' → ');
    const auto2 = names.length > 2 ? `${names[0]} + ${names.length - 1}` : auto1;
    return !chain.name || chain.name === auto1 || chain.name === auto2
      || chain.name === names[0];
  }

  function rebuildChainEdges() {
    if (!plannedMode) return;
    graph.edges = [];
    graph.chains.forEach((chain) => {
      chain.edges = [];
      const steps = chain.steps || [];
      for (let i = 1; i < steps.length; i += 1) {
        const fromNode = nodeForStep(steps[i - 1]);
        const toNode = nodeForStep(steps[i]);
        if (!fromNode || !toNode) continue;
        const sides = chainSides(fromNode, toNode);
        const step = steps[i];
        const edgeIndex = graph.edges.length;
        chain.edges.push(edgeIndex);
        graph.edges.push({
          from: fromNode.key,
          to: toNode.key,
          chain_id: chain.id,
          step_index: i,
          condition: step.trigger?.source_outcome || 'any',
          from_port: step.from_port || sides.from_port,
          to_port: step.to_port || sides.to_port,
        });
      }
    });
  }

  function chainBox(chain) {
    const members = chainStepNodes(chain);
    if (!members.length) return null;
    const boxes = members.map((node) => ({ ...pos(node), ...nodeSize(node) }));
    const left = Math.min(...boxes.map((b) => b.x));
    const top = Math.min(...boxes.map((b) => b.y));
    const right = Math.max(...boxes.map((b) => b.x + b.w));
    const bottom = Math.max(...boxes.map((b) => b.y + b.h));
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
           title="Drag to move the whole plan — click to select it">
        <span class="fc-chain-head">
          <span class="fc-chain-name">${esc(chain.name)}</span>
          <span class="fc-chain-count">${count} ${count === 1 ? 'flow' : 'flows'}</span>
        </span>
        ${chain.enabled ? '' : '<span class="fc-badge" title="Switched off — its triggers start nothing; Run still works">off</span>'}
        <button type="button" class="fc-chain-x" data-chain-del="${esc(chain.id)}"
          title="Delete this plan and its triggers">✕</button>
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
   * Delete the plan and its triggers (past plan run history stays).
   * A confirmation keeps a slip of the ✕ from taking a named line away.
   */
  async function deleteChain(id, name = '') {
    const index = graph.chains.findIndex((c) => c.id === id);
    if (index < 0) return;
    const chain = graph.chains[index];
    const label = name || chain.name || '';
    if (!await confirmAction(`Delete the plan “${label}”? Its triggers will also be `
      + 'deleted (past plan run history stays).', 'Delete the plan')) {
      return;
    }
    const isFresh = String(id).startsWith('new:');
    if (!isFresh && onDeleteChain) {
      try {
        await onDeleteChain(id);
      } catch (err) {
        toast(err?.message || 'Could not delete the plan', 'err');
        return;
      }
    }
    const deadKeys = new Set(chainStepNodes(chain).map((n) => n.key));
    graph.chains.splice(index, 1);
    // Remove nodes owned by the deleted plan so no ghost blocks stay on the canvas.
    const stillUsed = new Set();
    graph.chains.forEach((other) => (other.steps || []).forEach((s) => {
      if (s.node_key) stillUsed.add(s.node_key);
    }));
    graph.nodes = graph.nodes.filter((n) => !deadKeys.has(n.key) || stillUsed.has(n.key));
    if (lastChain?.id === id) lastChain = null;
    if (selected?.type === 'chain' && selected.id === id) clearSelection();
    rebuildChainEdges();
    if (isFresh) chainChange?.();
    render();
    if (!isFresh && !onDeleteChain) removedChainIds.add(id);
    // deleted on the server: nothing drawn before this can be brought back
    if (!isFresh && onDeleteChain) resetHistory({ saved: !barDirty });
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
    const members = (chain.steps || []).map((step) => nodeForStep(step)).filter(Boolean);
    if (!members.length) return null;
    const minX = Math.min(...members.map((node) => pos(node).x));
    const minY = Math.min(...members.map((node) => pos(node).y));
    const steps = [];
    const copy = [];
    (chain.steps || []).forEach((step, index) => {
      const orig = nodeForStep(step);
      const flowName = flowsById[step.flow_id]?.name || orig?.label || 'flow';
      const created = {
        key: uniqueKey(flowName),
        kind: 'flow',
        flow_id: step.flow_id || null,
        label: flowName,
        x: snap(minX + index * (NODE_W + 70)),
        y: snap(minY + NODE_H + 90),
      };
      graph.nodes.push(created);
      copy.push(created);
      steps.push(makeStep(
        created,
        step.trigger ? {
          kind: step.trigger.kind || 'flow_run',
          schedule: step.trigger.schedule || '',
          timezone: step.trigger.timezone || '',
          source_outcome: step.trigger.source_outcome || 'any',
        } : { kind: 'flow_run', source_outcome: 'any' },
        step.from_port,
        step.to_port,
      ));
      steps.at(-1).settings = step.settings ? structuredClone(step.settings) : null;
    });
    const fresh = {
      id: `new:${slug(chain.name || 'chain', 'chain')}_${Date.now()}`,
      name: `${chain.name} (copy)`,
      description: chain.description || '',
      steps,
      enabled: chain.enabled, one_copy: chain.one_copy,
      edges: [],
    };
    graph.chains.push(fresh);
    rememberChain(fresh);
    rebuildChainEdges();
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
      description: pendingChainDescription,
      steps: nodes.map((node) => makeStep(node)),
      enabled: true,
      edges: [],
    };
    pendingChainDescription = '';
    graph.chains.push(chain);
    rememberChain(chain);
    rebuildChainEdges();
    chainChange?.();
    render();
    return chain;
  }

  /**
   * The line a flow drop starts (or grows): the two flows and the arrow between
   * them. Inserts `toNode` directly after `fromNode` inside its chain (or starts a
   * new chain with `[fromNode, toNode]`) and rebuilds the edges from `steps`.
   */
  function dropChain(fromNode, toNode) {
    let chain = chainOfNode(fromNode.key);
    let insertedMiddle = false;
    if (!chain) {
      chain = {
        id: `new:${slug(pendingChainName || fromNode.label || 'chain', 'chain')}_${Date.now()}`,
        name: pendingChainName.trim() || suggestChainName([fromNode, toNode]),
        description: pendingChainDescription,
        steps: [makeStep(fromNode), makeStep(toNode, { kind: 'flow_run', source_outcome: 'any' })],
        enabled: true,
        edges: [],
      };
      pendingChainName = '';
      pendingChainDescription = '';
      graph.chains.push(chain);
    } else {
      const idx = chain.steps.findIndex((step) => step.node_key === fromNode.key);
      chain.steps.splice(idx + 1, 0, makeStep(toNode, { kind: 'flow_run', source_outcome: 'any' }));
      insertedMiddle = idx < chain.steps.length - 2;
      if (!insertedMiddle && isAutoChainName(chain)) {
        chain.name = suggestChainName(chainStepNodes(chain));
      }
    }
    rememberChain(chain);
    rebuildChainEdges();
    return { chain, insertedMiddle };
  }

  function suggestChainName(nodes) {
    const names = nodes.map((node) => (flowsById[node.flow_id] || {}).name
      || node.label || node.key);
    return names.length > 2 ? `${names[0]} + ${names.length - 1}` : names.join(' → ');
  }

  /** What the arrow into a flow says on the canvas — the trigger that starts it. */
  function arrowLabel(step) {
    if (!step) return '';
    const trigger = step.trigger;
    if (!trigger) return 'any';
    if (trigger.kind === 'flow_run') return trigger.source_outcome || 'any';
    if (trigger.kind === 'cron') {
      return `${trigger.schedule || 'cron'}${trigger.timezone ? ` (${trigger.timezone})` : ''}`;
    }
    if (trigger.kind === 'webhook') return 'webhook';
    return 'any';
  }

  /** The step of `chain` that points at the flow `flowId`. */
  function stepOf(chain, flowId) {
    return (chain.steps || []).find((step) => step.flow_id === flowId) || null;
  }

  /**
   * A step's saved `{x, y}` — or null when it has none (a line drawn before positions
   * were stored, or one created without coordinates): such a step is laid out by the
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
      // Every step gets its own node (`node_key`) so two plans using the same flow
      // never share a card, collide on drag, or corrupt each other's arrows/positions.
      const nodes = steps.map((step) => {
        if (!step.flow_id) return null;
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
      // step carries its own `position`), and only the steps that never had one are laid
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
          (max, other) => Math.max(max, other === node ? 0 : pos(other).y + NODE_H), 0);
        node.x = snap(60 + column * (NODE_W + 80));
        node.y = snap(bottom + 60);
        column += 1;
        steps[index].position = { x: node.x, y: node.y };
      });
    });
    rebuildChainEdges();
  }

  /**
   * The line the arrow `edgeIndex` belongs to — the chain, source step, and target
   * step it leads into. Null when the arrow is not part of a chain.
   */
  function chainArrow(edgeIndex) {
    const edge = graph.edges[edgeIndex];
    if (!edge) return null;
    if (edge.chain_id !== undefined) {
      const chain = graph.chains.find((c) => c.id === edge.chain_id);
      const target = chain?.steps?.[edge.step_index];
      const source = chain?.steps?.[edge.step_index - 1];
      if (chain && target) return { chain, target, source, index: edge.step_index };
    }
    for (const chain of graph.chains) {
      const steps = chain.steps || [];
      for (let i = 1; i < steps.length; i += 1) {
        if (steps[i - 1].node_key === edge.from && steps[i].node_key === edge.to) {
          return { chain, target: steps[i], source: steps[i - 1], index: i };
        }
      }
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
    if (plannedMode) {
      const dead = [];
      graph.edges.forEach((e, i) => {
        if (e.from === key || e.to === key) dead.push(i);
      });
      if (!dead.length) return;
      selNodes.clear();
      selEdges.clear();
      dead.forEach((i) => selEdges.add(i));
      deleteSelection();
      return;
    }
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

  // Helper: describe a step in words (canvas / node / edge right-click).
  // The model returns ONE structured proposal for any canvas kind —
  // agent (existing catalog entry or a new specialized definition),
  // script (catalog / inline / new definition), decision, approval,
  // note, subflow or fan-out — resolved by ID against the catalogs.
  // Nothing is created while streaming: the proposal is previewed and
  // edited first, and only the confirmed "Add step" calls the
  // transactional /helper/add-step/apply endpoint, which resolves or
  // creates the definition behind it.
  function helperAddStep(point, insertion = { type: 'canvas' }) {
    const wrap = document.createElement('div');
    wrap.className = 'fc-addstep';
    const statusBar = document.createElement('div');
    statusBar.className = 'fc-addstep-status';
    statusBar.hidden = true;
    const prog = document.createElement('div');
    prog.className = 'helper-progress';
    prog.innerHTML = '<span></span>';
    const busy = document.createElement('div');
    busy.className = 'row fc-addstep-busy';
    busy.innerHTML = '<span class="spinner"></span><span class="tiny faint">Helper is suggesting a step…</span>';
    statusBar.append(prog, busy);

    const formSection = document.createElement('div');
    formSection.className = 'fc-addstep-form';

    const where = document.createElement('div');
    where.className = 'fc-addstep-where';
    const insertionText = () => {
      if (insertion.type === 'on_edge') return `Insert between “${labelOf(insertion.from)}” and “${labelOf(insertion.to)}”`;
      if (insertion.type === 'after_node') return `Insert after “${labelOf(insertion.node_key)}”`;
      if (insertion.type === 'before_node') return `Insert before “${labelOf(insertion.node_key)}”`;
      return 'New step at the clicked position';
    };
    where.innerHTML = `${icon('pin', 13)}<span class="tiny faint">Placement</span><span class="tiny">${esc(insertionText())}</span>`;

    const controls = document.createElement('div');
    controls.className = 'two fc-addstep-controls';
    const kindLabel = document.createElement('label');
    kindLabel.className = 'field';
    const kindTitle = document.createElement('span');
    kindTitle.className = 'lbl';
    kindTitle.textContent = 'Step kind';
    const kindSelect = document.createElement('select');
    kindSelect.id = 'fc-addstep-kind';
    kindSelect.innerHTML = '<option value="auto">Auto — infer from description</option>'
      + Object.entries(KINDS).map(([k, m]) => `<option value="${k}">${esc(m.label)}</option>`).join('');
    kindLabel.append(kindTitle, kindSelect);

    const prefLabel = document.createElement('label');
    prefLabel.className = 'field';
    const prefTitle = document.createElement('span');
    prefTitle.className = 'lbl';
    prefTitle.textContent = 'Catalog preference';
    const prefSelect = document.createElement('select');
    prefSelect.id = 'fc-addstep-pref';
    prefSelect.innerHTML = '<option value="auto">Prefer existing, create if needed</option>'
      + '<option value="existing">Only existing catalog entries</option>'
      + '<option value="new">Allow a new specialized definition</option>';
    prefLabel.append(prefTitle, prefSelect);
    controls.append(kindLabel, prefLabel);

    const areaField = document.createElement('label');
    areaField.className = 'field fc-addstep-desc-field';
    const areaTitle = document.createElement('span');
    areaTitle.className = 'lbl';
    areaTitle.textContent = 'Step description';
    const area = document.createElement('textarea');
    area.id = 'fc-addstep-text';
    area.rows = 4;
    area.placeholder = 'e.g. "Create a specialized agent for security audits", '
      + '"If critical issues > 0, route to fix", "Run pytest -q", or "Note: temporary until #123"';
    const areaHint = document.createElement('span');
    areaHint.className = 'hint';
    areaHint.textContent = 'You can write in English or Polish — Helper picks the step kind, references existing nodes, and shows an editable preview before adding anything.';
    areaField.append(areaTitle, area, areaHint);

    const examplesWrap = document.createElement('div');
    examplesWrap.className = 'fc-addstep-examples';
    const examplesLbl = document.createElement('span');
    examplesLbl.className = 'fc-addstep-examples-lbl';
    examplesLbl.textContent = 'Examples';
    const chips = document.createElement('div');
    chips.className = 'helper-chips fc-addstep-chips';
    [['Specialized agent', 'Create a specialized agent to perform a security audit of the repository', 'agent'],
     ['Command', 'Run command: pytest -q', 'script'],
     ['Decision', 'If the previous step found critical issues, route to fix; otherwise continue', 'decision'],
     ['Approval', 'Require human approval before publishing the result', 'approval'],
     ['Note', 'Note: this step is temporary until issue #123 is fixed', 'note'],
    ].forEach(([label, text, kind]) => {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'fc-addstep-chip';
      chip.innerHTML = `<span class="fc-addstep-chip-ico" style="color:${KINDS[kind].color}">${KINDS[kind].icon}</span><span>${esc(label)}</span>`;
      chip.onclick = () => { area.value = text; kindSelect.value = kind; area.focus(); };
      chips.appendChild(chip);
    });
    examplesWrap.append(examplesLbl, chips);

    const questionBox = document.createElement('div');
    questionBox.className = 'helper-card fc-addstep-question';
    questionBox.hidden = true;
    formSection.append(where, controls, areaField, examplesWrap, questionBox);

    const preview = document.createElement('div');
    preview.className = 'fc-addstep-preview';
    preview.hidden = true;
    const rawDetails = document.createElement('details');
    rawDetails.className = 'fc-addstep-raw';
    rawDetails.hidden = true;
    const rawSummary = document.createElement('summary');
    rawSummary.className = 'tiny faint';
    rawSummary.textContent = 'Raw model reply';
    const pre = document.createElement('pre');
    pre.className = 'helper-stream';
    rawDetails.append(rawSummary, pre);
    wrap.append(statusBar, formSection, preview, rawDetails);

    let previewStep = null;
    // The env sets a new agent can get; the ones named after its engine or name come ticked.
    let envSets = null;
    const envSeen = new WeakSet();
    api.get('/api/env-sets').then((rows) => {
      envSets = rows;
      if (previewStep && !preview.hidden) renderPreview();
    }).catch(() => { /* the sets in the proposal stay */ });
    let pendingQuestion = '';
    const ENGINES = [...new Set(['claude', 'codex', 'copilot', 'qwen', 'opencode',
      'gemini', 'custom', 'demo', ...(agents || []).map((a) => a.engine).filter(Boolean)])];
    const ALIASES = { command: 'script', cmd: 'script', shell: 'script', skrypt: 'script', komenda: 'script',
      condition: 'decision', branch: 'decision', gate: 'decision', warunek: 'decision', decyzja: 'decision',
      human: 'approval', approve: 'approval', zatwierdzenie: 'approval',
      comment: 'note', notatka: 'note', komentarz: 'note',
      'sub-flow': 'subflow', sub_flow: 'subflow', loop_each: 'foreach', fan_out: 'foreach', 'fan-out': 'foreach', loop: 'foreach',
      pr: 'pull_request', 'pull-request': 'pull_request', merge_request: 'pull_request' };
    const parseStep = (text) => {
      try {
        const cleaned = text.replace(/```(?:json)?/g, '').trim();
        return JSON.parse(cleaned.slice(cleaned.indexOf('{'), cleaned.lastIndexOf('}') + 1));
      } catch { return null; }
    };
    const resolveRef = (rows, idVal, nameVal) => {
      const list = rows || [];
      const id = String(idVal || '').trim();
      if (id && list.some((r) => r.id === id)) return id;
      const name = String(nameVal || id || '').trim();
      if (!name) return id || null;
      const hits = list.filter((r) => r.name === name);
      const ci = hits.length ? hits : list.filter((r) => (r.name || '').toLowerCase() === name.toLowerCase());
      if (!ci.length) return null;
      ci.sort((a, b) => {
        const rank = (r) => projectId && r.project_id === projectId ? 0 : !r.project_id ? 1 : 2;
        return rank(a) - rank(b);
      });
      return ci[0].id;
    };
    const nodeKeys = () => new Set((graph.nodes || []).map((n) => n.key));
    // A proposed runner → a usable machine or null (this machine): revoked
    // and unknown machines are dropped with a warning (the server catalog
    // never lists revoked ones, and its apply endpoint re-checks), offline
    // ones are kept with a warning — the preview shows their state.
    const cleanRunnerId = (value, warnings) => {
      const rid = String(value || '').trim();
      if (!rid) return null;
      const rows = runners || [];
      if (!rows.length) return rid;
      const row = rows.find((r) => r.id === rid)
        || rows.find((r) => (r.name || '').toLowerCase() === rid.toLowerCase());
      if (!row || row.status === 'revoked') {
        warnings.push(`Runner ‘${rid}’ is revoked or unavailable — using this machine instead`);
        return null;
      }
      if (row.status === 'offline' || row.online === false) {
        warnings.push(`Runner ‘${row.name}’ is offline — the step will run there only once it reconnects`);
      }
      return row.id;
    };
    const warnDeadRunner = (label, row, warnings) => {
      if (!row?.runner_id || !(runners || []).length) return;
      const live = runners.find((r) => r.id === row.runner_id);
      if (!live || live.status === 'revoked') {
        warnings.push(`${label} ‘${row.name}’ runs on a machine that is revoked or unavailable`);
      }
    };
    // Client mirror of the server normalizer (services/helper.py): aliases,
    // ID resolution, decision-label hygiene and unknown-node warnings. The
    // apply endpoint re-validates everything against the DB regardless.
    const normalizeStep = (raw) => {
      if (!raw || typeof raw !== 'object') return null;
      const warnings = (raw.warnings || []).filter((w) => typeof w === 'string');
      let kind = String(raw.kind || raw.type || '').trim().toLowerCase();
      kind = ALIASES[kind] || kind;
      const hint = kindSelect.value;
      if (hint !== 'auto') {
        if (kind && kind !== hint) warnings.push(`The requested kind ${KINDS[hint].label} replaced the model's ${kind}`);
        kind = hint;
      }
      if (!KINDS[kind]) {
        if (Array.isArray(raw.cases)) kind = 'decision';
        else if (raw.message) kind = 'approval';
        else if (raw.note || raw.text || raw.content) kind = 'note';
        else if (raw.items != null) kind = 'foreach';
        else if (raw.flow_id || raw.flow_key || raw.flow_name) kind = 'subflow';
        else if (raw.inline_command || raw.command || raw.command_definition) kind = 'script';
        else if (raw.agent_id || raw.agent_key || raw.definition) kind = 'agent';
        else return null;
      }
      const pref = prefSelect.value;
      const step = {
        action: raw.action === 'clarification_needed' ? 'clarification_needed' : 'create_step',
        kind, label: String(raw.label || raw.name || KINDS[kind].label).trim(),
        confidence: Math.max(0, Math.min(1, Number(raw.confidence) || 0)),
        rationale: String(raw.rationale || '').trim(),
        question: String(raw.question || '').trim() || null,
        warnings, alternatives: [],
      };
      const keys = nodeKeys();
      (raw.alternatives || []).forEach((alt) => {
        if (!alt || typeof alt !== 'object') return;
        const ak = ALIASES[String(alt.kind || '').toLowerCase()] || String(alt.kind || '').toLowerCase();
        if (!KINDS[ak]) return;
        step.alternatives.push({
          kind: ak,
          agent_id: resolveRef(agents, alt.agent_id, alt.agent_key || alt.agent_name),
          command_id: resolveRef(commands, alt.command_id, alt.command_key || alt.command_name),
          flow_id: resolveRef(flowsList, alt.flow_id, alt.flow_key || alt.flow_name),
          why: String(alt.why || alt.rationale || '').trim(),
        });
      });
      if (raw.connect && typeof raw.connect === 'object') {
        const clean = (arr) => (arr || []).map((x) => String(x).trim()).filter((k) => {
          if (k && !keys.has(k)) warnings.push(`connect references unknown node ‘${k}’`);
          return k && keys.has(k);
        });
        step.connect = { from: clean(raw.connect.from), to: clean(raw.connect.to),
                         condition: String(raw.connect.condition || 'on_success').trim() };
      }
      if (kind === 'agent') {
        const defn0 = raw.definition && typeof raw.definition === 'object' ? raw.definition : null;
        let agentId = resolveRef(agents, raw.agent_id, raw.agent_key || raw.agent_name);
        if (!agentId && (raw.agent_id || raw.agent_key)) {
          warnings.push(`No catalog agent matches ‘${raw.agent_key || raw.agent_id}’ — pick one in the preview`);
        }
        step.prompt = String(raw.prompt || '').trim();
        if (raw.output_schema && typeof raw.output_schema === 'object') step.output_schema = raw.output_schema;
        if (raw.until) step.until = String(raw.until).trim();
        if (Number.isInteger(raw.until_tries)) step.until_tries = raw.until_tries;
        const wantsNew = defn0 && defn0.type !== 'command' && (pref === 'new' || !agentId);
        if (wantsNew && pref !== 'existing') {
          if (agentId && pref !== 'new') warnings.push('A catalog agent matched — the proposed new definition was not used');
          step.mode = 'new_definition';
          step.agent_id = null;
          step.create_reason = String(raw.create_reason || '').trim() || null;
          step.definition = {
            type: 'agent',
            name: String(defn0.name || step.label || 'Agent').trim(),
            description: String(defn0.description || '').trim(),
            emoji: String(defn0.emoji || '🤖').trim(),
            color: String(defn0.color || '#6366f1').trim(),
            engine: ENGINES.includes(defn0.engine) ? defn0.engine : 'claude',
            model: String(defn0.model || '').trim(),
            effort: String(defn0.effort || '').trim(),
            system_prompt: String(defn0.system_prompt || defn0.prompt || '').trim(),
            skill_prompt: String(defn0.skill_prompt || '').trim(),
            permission_preset: String(defn0.permission_preset || 'safe-edit').trim(),
            working_dir: String(defn0.working_dir || '').trim(),
            runner_id: cleanRunnerId(defn0.runner_id, warnings),
            engine_opts: defn0.engine_opts && typeof defn0.engine_opts === 'object' ? defn0.engine_opts : {},
            capabilities: defn0.capabilities && typeof defn0.capabilities === 'object' ? defn0.capabilities : {},
            env_set_ids: Array.isArray(defn0.env_set_ids) ? defn0.env_set_ids.map(String).filter(Boolean) : [],
            map_keys: Array.isArray(defn0.map_keys) ? defn0.map_keys.map(String).filter(Boolean) : [],
            approval_bridge: !!defn0.approval_bridge,
            isolate_worktree: defn0.isolate_worktree !== false,
            max_turns: defn0.max_turns ?? 40,
            turn_timeout_s: defn0.turn_timeout_s ?? 1800,
            concurrency_limit: defn0.concurrency_limit ?? 1,
            ...(defn0.max_budget_usd != null ? { max_budget_usd: defn0.max_budget_usd } : {}),
          };
        } else {
          step.mode = 'existing';
          step.agent_id = agentId;
          warnDeadRunner('Agent', (agents || []).find((a) => a.id === agentId), warnings);
          if (defn0 && pref === 'existing') warnings.push('Only existing catalog entries was requested — the proposed new agent was dropped');
        }
        if (!step.prompt) warnings.push('The agent step has no prompt yet — write one in the preview');
      } else if (kind === 'script') {
        const defn0 = raw.command_definition && typeof raw.command_definition === 'object'
          ? raw.command_definition
          : raw.definition && typeof raw.definition === 'object' && raw.definition.type !== 'agent'
            ? raw.definition : null;
        const inline = String(raw.inline_command || raw.command || '').trim();
        let commandId = resolveRef(commands, raw.command_id, raw.command_key || raw.command_name);
        if (!commandId && (raw.command_id || raw.command_key)) {
          warnings.push(`No catalog command matches ‘${raw.command_key || raw.command_id}’ — pick one in the preview`);
        }
        if (defn0 && !commandId && pref !== 'existing') {
          step.mode = 'new_definition';
          step.command_id = null;
          step.inline_command = '';
          step.create_reason = String(raw.create_reason || '').trim() || null;
          step.definition = {
            type: 'command',
            name: String(defn0.name || step.label || 'Command').trim(),
            description: String(defn0.description || '').trim(),
            command: String(defn0.command || inline).trim(),
            timeout_s: Math.max(1, Math.min(86400, Number(defn0.timeout_s) || 900)),
            runner_id: cleanRunnerId(defn0.runner_id, warnings),
          };
        } else if (commandId && pref !== 'new') {
          step.mode = 'existing';
          step.command_id = commandId;
          step.inline_command = '';
          warnDeadRunner('Command', (commands || []).find((c) => c.id === commandId), warnings);
          if (defn0) warnings.push('A catalog command matched — the proposed new definition was not used');
        } else if (inline) {
          step.mode = 'inline';
          step.command_id = null;
          step.inline_command = inline;
        } else {
          step.mode = 'existing';
          step.command_id = commandId;
          step.inline_command = '';
          warnDeadRunner('Command', (commands || []).find((c) => c.id === commandId), warnings);
        }
      } else if (kind === 'decision') {
        const reserved = new Set(['always', 'on_success', 'on_failure', 'true', 'false', 'never', 'default']);
        const seen = new Set();
        step.cases = [];
        (raw.cases || []).forEach((c, i) => {
          if (!c || typeof c !== 'object') return;
          let label = String(c.label || `case${i + 1}`).trim();
          const when = String(c.when || c.condition || '').trim();
          if (reserved.has(label)) { warnings.push(`Decision case label ‘${label}’ is reserved — renamed to ‘${label}_case’`); label = `${label}_case`; }
          const base = label;
          let suffix = 2;
          while (seen.has(label)) { label = `${base}_${suffix++}`; warnings.push(`Duplicate decision case label ‘${base}’ — renamed to ‘${label}’`); }
          seen.add(label);
          [...when.matchAll(/nodes\.([A-Za-z_][A-Za-z0-9_]*)/g)].forEach((m) => {
            if (!keys.has(m[1])) warnings.push(`Case ‘${label}’ references unknown node ‘${m[1]}’`);
          });
          step.cases.push({ label, when });
        });
        if (!step.cases.length) {
          step.cases = [{ label: 'matches', when: 'true' }];
          warnings.push('No decision cases were proposed — a starter case was added; edit it in the preview');
        }
      } else if (kind === 'approval') {
        step.message = String(raw.message || raw.prompt || step.label).trim();
      } else if (kind === 'pull_request') {
        step.message = String(raw.message || '').trim();
      } else if (kind === 'note') {
        step.note = String(raw.note || raw.text || raw.content || '').trim()
          || 'A sticky note for humans — it is never executed.';
      } else if (kind === 'subflow' || kind === 'foreach') {
        let flowId = resolveRef(flowsList, raw.flow_id, raw.flow_key || raw.flow_name);
        if (flowId && flowId === flowIdParam()) { warnings.push('A flow cannot call itself — pick another flow in the preview'); flowId = null; }
        if (!flowId && (raw.flow_id || raw.flow_key || raw.flow_name)) warnings.push('No catalog flow matches — pick one in the preview');
        step.flow_id = flowId;
        if (raw.inputs && typeof raw.inputs === 'object') step.inputs = raw.inputs;
        if (kind === 'foreach') {
          step.items = Array.isArray(raw.items) ? raw.items : String(raw.items || '').trim();
          step.max_parallel = Math.max(1, Math.min(10, Number(raw.max_parallel) || 1));
          if (!step.items) warnings.push('No items expression for the fan-out — fill it in the preview');
        }
      }
      if (step.action !== 'clarification_needed' && step.confidence > 0 && step.confidence < 0.35) {
        step.action = 'clarification_needed';
        step.question = step.question || 'This could be a few different steps — describe it a bit more precisely, or pick the kind above and try again.';
      }
      return step;
    };
    const flowIdParam = () => flowId || null;
    const enrichedNodes = () => (graph.nodes || []).map((n) => ({
      key: n.key, kind: n.kind, label: n.label || n.key,
      agent_id: n.agent_id || null, command_id: n.command_id || null,
      flow_id: n.flow_id || null, prompt: (n.prompt || '').slice(0, 400),
      output_schema: n.output_schema || null,
      cases: (n.cases || []).map((c) => ({ label: c.label || '' })),
    }));
    const primaryBtn = () => wrap.closest('.modal')?.querySelector('footer .btn.primary');
    const setPrimary = (text) => { const b = primaryBtn(); if (b) b.textContent = text; };

    // ------------------------------------------------------------ preview UI
    const el = (tag, cls, text) => {
      const node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text != null) node.textContent = text;
      return node;
    };
    const field = (labelText, control, hint) => {
      const box = el('label', 'field fc-addstep-field');
      box.appendChild(el('span', 'lbl', labelText));
      box.appendChild(control);
      if (hint) box.appendChild(el('span', 'hint', hint));
      return box;
    };
    const fieldGroup = (labelText, control, hint) => {
      const box = el('div', 'field fc-addstep-field');
      box.appendChild(el('span', 'lbl', labelText));
      box.appendChild(control);
      if (hint) box.appendChild(el('span', 'hint', hint));
      return box;
    };
    const pair = (...nodes) => {
      const grid = el('div', 'two');
      nodes.forEach((n) => grid.appendChild(n));
      return grid;
    };
    const textControl = (value, oninput, { mono = false, rows = 0, placeholder = '', type = 'text', min, max } = {}) => {
      const ctrl = document.createElement(rows ? 'textarea' : 'input');
      if (!rows) ctrl.type = type;
      if (min != null) ctrl.min = String(min);
      if (max != null) ctrl.max = String(max);
      if (mono) ctrl.className = 'mono';
      if (rows) ctrl.rows = rows;
      ctrl.value = value ?? '';
      if (placeholder) ctrl.placeholder = placeholder;
      ctrl.addEventListener('input', () => oninput(ctrl.value));
      return ctrl;
    };
    const selectOptions = (ctrl, options, value, oninput) => {
      options.forEach(([v, text]) => {
        const opt = document.createElement('option');
        opt.value = v ?? '';
        opt.textContent = text;
        if (String(v ?? '') === String(value ?? '')) opt.selected = true;
        ctrl.appendChild(opt);
      });
      ctrl.addEventListener('change', () => oninput(ctrl.value));
      return ctrl;
    };

    // The machine a NEW definition will run on: this machine, or a runner
    // that can still run — revoked machines are never offered (the agent
    // and command forms filter the same way), offline ones are labelled.
    const machineField = (defn) => {
      const sel = document.createElement('select');
      const options = [['', 'This machine (local)'],
        ...(runners || []).filter((r) => r.status !== 'revoked').map((r) => [
          r.id, `${r.name}${r.online || r.status === 'online' ? ' — online' : ' — offline'}`])];
      selectOptions(sel, options, defn.runner_id, (v) => { defn.runner_id = v || null; });
      return field('Machine', sel,
        'Revoked machines are never offered. An offline machine runs only once it reconnects.');
    };

    /** [the field, what to call when the engine or the name changed] */
    const envPick = (defn) => {
      if (!envSets?.length) return [null, () => {}];
      const asked = new Set((defn.env_set_ids || []).map((id) => findEnv(envSets, id)).filter(Boolean));
      const row = el('div', 'row wrap');
      const boxes = envSets.map((set) => {
        const chip = el('label', 'chip');
        chip.title = (set.vars || []).map((item) => item.key).join(', ') || 'empty';
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.value = set.id;
        box.checked = asked.has(set.id);
        chip.append(box, ` ${set.name}`);
        row.appendChild(chip);
        return box;
      });
      const follow = followEnvs(boxes, envSets, () => ({ engine: defn.engine, name: defn.name }), {
        fresh: !envSeen.has(defn),
        onChange: () => {
          const on = boxes.filter((box) => box.checked).map((box) => box.value);
          // what was asked for comes last: a later set wins
          defn.env_set_ids = [...on.filter((id) => !asked.has(id)), ...on.filter((id) => asked.has(id))];
          boxes.forEach((box) => box.parentElement.classList.toggle('on', box.checked));
        },
      });
      envSeen.add(defn);
      return [fieldGroup('Environments', row, 'The ones named after the engine or the agent are ticked for you.'), follow];
    };

    function renderPreview() {
      const step = previewStep;
      preview.replaceChildren();

      const head = el('div', 'fc-addstep-preview-head');
      const badges = el('div', 'row wrap fc-addstep-badges');
      const kindBadge = el('span', 'badge fc-addstep-kind-badge');
      kindBadge.innerHTML = `<span style="color:${KINDS[step.kind].color};display:inline-flex">${KINDS[step.kind].icon}</span><span>${esc(KINDS[step.kind].label)}</span>`;
      badges.appendChild(kindBadge);
      if (step.kind === 'agent' || step.kind === 'script') {
        const isNew = step.mode === 'new_definition';
        const modeBadge = el('span', `badge ${isNew ? 'run' : ''}`,
          isNew ? `New ${step.kind === 'agent' ? 'agent' : 'command'} definition`
            : step.mode === 'inline' ? 'Inline command' : 'Existing catalog entry');
        badges.appendChild(modeBadge);
      }
      if (step.confidence > 0) badges.appendChild(el('span', 'chip', `${Math.round(step.confidence * 100)}% confidence`));
      badges.appendChild(el('span', 'tiny faint', insertionText()));

      const backBtn = el('button', 'btn small ghost', '← Edit description');
      backBtn.type = 'button';
      backBtn.onclick = () => {
        preview.hidden = true;
        formSection.hidden = false;
        setPrimary('Suggest step');
        previewStep = null;
        area.focus();
      };
      head.append(badges, backBtn);
      preview.appendChild(head);

      if (step.rationale || step.create_reason) {
        const meta = el('div', 'fc-addstep-meta');
        if (step.rationale) meta.appendChild(el('p', 'tiny muted', step.rationale));
        if (step.create_reason) {
          const reason = el('p', 'tiny faint');
          const strong = el('b', null, 'Why a new definition: ');
          reason.append(strong, document.createTextNode(step.create_reason));
          meta.appendChild(reason);
        }
        preview.appendChild(meta);
      }

      const warns = [...new Set(step.warnings || [])].filter(Boolean);
      if (warns.length) {
        const warnBox = el('div', 'notice warn tiny fc-addstep-warnings');
        if (warns.length === 1) {
          warnBox.textContent = warns[0];
        } else {
          const ul = el('ul', null);
          warns.forEach((w) => ul.appendChild(el('li', null, w)));
          warnBox.appendChild(ul);
        }
        preview.appendChild(warnBox);
      }

      const fields = el('div', 'fc-addstep-fields');
      const labelField = field('Step label',
        textControl(step.label, (v) => { step.label = v; }));

      if (step.kind === 'agent') {
        const modeSel = document.createElement('select');
        selectOptions(modeSel, [['existing', 'Existing agent'], ['new_definition', 'New specialized agent']], step.mode,
          (v) => {
            step.mode = v;
            if (v === 'new_definition' && !step.definition) {
              step.definition = { type: 'agent', name: step.label || 'Agent', description: '',
                emoji: '🤖', color: '#6366f1', engine: 'claude', model: '', effort: '',
                system_prompt: '', skill_prompt: '', permission_preset: 'safe-edit',
                working_dir: '', runner_id: null, engine_opts: {}, capabilities: {},
                approval_bridge: false, isolate_worktree: true, max_turns: 40,
                turn_timeout_s: 1800, concurrency_limit: 1 };
            }
            if (v === 'existing' && !step.agent_id) step.agent_id = (agents || [])[0]?.id || null;
            renderPreview();
          });
        fields.appendChild(pair(labelField, field('Agent source', modeSel)));
        if (step.mode === 'new_definition') {
          const defn = step.definition;
          const engineSel = document.createElement('select');
          selectOptions(engineSel, ENGINES.map((e) => [e, e]), defn.engine, (v) => { defn.engine = v; followEnv(); });
          const effortSel = document.createElement('select');
          selectOptions(effortSel, [['', 'default of the engine'], ...EFFORT_LEVELS.map((v) => [v, v])], defn.effort,
            (v) => { defn.effort = v; });
          fields.appendChild(pair(
            field('New agent name', textControl(defn.name, (v) => { defn.name = v; followEnv(); })),
            field('Engine', engineSel),
          ));
          fields.appendChild(pair(machineField(defn), field('Effort', effortSel)));
          const [envField, followEnv] = envPick(defn);
          if (envField) fields.appendChild(envField);
          fields.appendChild(field('Description — when to use this agent',
            textControl(defn.description, (v) => { defn.description = v; })));
          fields.appendChild(field('Agent system prompt (reusable role — no one-off inputs here)',
            textControl(defn.system_prompt, (v) => { defn.system_prompt = v; }, { rows: 3 })));
          fields.appendChild(field('Extra context (skill prompt, optional)',
            textControl(defn.skill_prompt, (v) => { defn.skill_prompt = v; }, { rows: 2 })));
          if (defn.map_keys?.length) {
            fields.appendChild(el('p', 'tiny faint fc-addstep-note',
              `Attached on create: shared map(s) ${defn.map_keys.join(', ')}`));
          }
        } else {
          const agentSel = document.createElement('select');
          selectOptions(agentSel,
            [['', '— select an agent —'], ...(agents || []).map((a) => [a.id, `${a.emoji || ''} ${a.name}`.trim()])],
            step.agent_id, (v) => { step.agent_id = v || null; });
          fields.appendChild(field('Agent', agentSel,
            'Picking another agent here overrides the model’s choice.'));
        }
        fields.appendChild(field('Step prompt',
          textControl(step.prompt, (v) => { step.prompt = v; }, { rows: 4 }),
          'Variables: {{ inputs.task }}, {{ nodes.<key>.output }} — unknown node references are caught on save/validate.'));
      } else if (step.kind === 'script') {
        const modeSel = document.createElement('select');
        selectOptions(modeSel,
          [['existing', 'Existing command'], ['inline', 'Inline (one-off)'], ['new_definition', 'New command definition']],
          step.mode, (v) => {
            step.mode = v;
            if (v === 'new_definition' && !step.definition) {
              step.definition = { type: 'command', name: step.label || 'Command', description: '',
                command: step.inline_command || '', timeout_s: 900, runner_id: null };
            }
            if (v === 'existing' && !step.command_id) step.command_id = (commands || [])[0]?.id || null;
            renderPreview();
          });
        fields.appendChild(pair(labelField, field('Command source', modeSel)));
        if (step.mode === 'existing') {
          const cmdSel = document.createElement('select');
          selectOptions(cmdSel,
            [['', '— select a command —'], ...(commands || []).map((c) => [c.id, c.name])],
            step.command_id, (v) => { step.command_id = v || null; });
          fields.appendChild(field('Predefined command', cmdSel));
        } else if (step.mode === 'inline') {
          fields.appendChild(field('Command (runs in the flow run’s working tree)',
            textControl(step.inline_command, (v) => { step.inline_command = v; }, { mono: true, rows: 2 })));
        } else {
          const defn = step.definition;
          fields.appendChild(pair(
            field('New command name', textControl(defn.name, (v) => { defn.name = v; })),
            field('Timeout (seconds)', textControl(String(defn.timeout_s ?? 900),
              (v) => { defn.timeout_s = Number(v) || 900; }, { type: 'number', min: 1, max: 86400 })),
          ));
          fields.appendChild(field('Command',
            textControl(defn.command, (v) => { defn.command = v; }, { mono: true, rows: 3 })));
          fields.appendChild(field('Description',
            textControl(defn.description, (v) => { defn.description = v; })));
          fields.appendChild(machineField(defn));
        }
      } else if (step.kind === 'decision') {
        fields.appendChild(labelField);
        const casesWrap = el('div', 'fc-addstep-cases-wrap');
        const casesBox = el('div', 'fc-cases');
        (step.cases || []).forEach((c, i) => {
          const row = el('div', 'fc-case');
          const labelIn = document.createElement('input');
          labelIn.type = 'text';
          labelIn.className = 'mono fc-case-label';
          labelIn.value = c.label || '';
          labelIn.placeholder = 'label';
          labelIn.addEventListener('input', () => { c.label = labelIn.value; });
          const whenIn = document.createElement('input');
          whenIn.type = 'text';
          whenIn.className = 'mono fc-case-when';
          whenIn.value = c.when || '';
          whenIn.placeholder = 'nodes.<key>.output.… == …';
          whenIn.addEventListener('input', () => { c.when = whenIn.value; });
          const del = el('button', 'btn ghost sm ico-only');
          del.type = 'button';
          del.title = 'Remove this case';
          del.innerHTML = icon('x', 13);
          del.onclick = () => { step.cases.splice(i, 1); renderPreview(); };
          row.append(labelIn, whenIn, del);
          casesBox.appendChild(row);
        });
        const add = el('button', 'btn small', '+ Add case');
        add.type = 'button';
        add.onclick = () => {
          step.cases.push({ label: `case${step.cases.length + 1}`, when: 'true' });
          renderPreview();
        };
        casesWrap.append(casesBox, add);
        fields.appendChild(fieldGroup('Cases — first match wins; outgoing edges carry the label (or default)',
          casesWrap, 'No agent runs — this is pure routing over an earlier step’s output.'));
      } else if (step.kind === 'approval') {
        fields.appendChild(labelField);
        fields.appendChild(field('Approval message — the flow pauses until a human clicks “Approve”',
          textControl(step.message, (v) => { step.message = v; }, { rows: 3 })));
      } else if (step.kind === 'pull_request') {
        fields.appendChild(labelField);
        fields.appendChild(field('Title of the pull request — empty takes it from the task',
          textControl(step.message, (v) => { step.message = v; })));
      } else if (step.kind === 'note') {
        fields.appendChild(labelField);
        fields.appendChild(field('Note text — never executed, carries no flow',
          textControl(step.note, (v) => { step.note = v; }, { rows: 3 })));
      } else if (step.kind === 'subflow' || step.kind === 'foreach') {
        const flowSel = document.createElement('select');
        selectOptions(flowSel,
          [['', '— select a flow —'], ...(flowsList || []).map((f) => [f.id, f.name])],
          step.flow_id, (v) => { step.flow_id = v || null; });
        fields.appendChild(pair(
          labelField,
          field(step.kind === 'foreach' ? 'Flow per item' : 'Flow to run', flowSel),
        ));
        if (step.kind === 'foreach') {
          fields.appendChild(pair(
            field('Items — a list or an expression producing one',
              textControl(Array.isArray(step.items) ? JSON.stringify(step.items) : step.items,
                (v) => { step.items = v; }, { mono: true, placeholder: '{{ inputs.orders }}' })),
            field('Max parallel runs (1–10)',
              textControl(String(step.max_parallel || 1),
                (v) => { step.max_parallel = Math.max(1, Math.min(10, Number(v) || 1)); },
                { type: 'number', min: 1, max: 10 })),
          ));
        }
      }
      preview.appendChild(fields);

      if (step.connect && ((step.connect.from || []).length || (step.connect.to || []).length)) {
        const names = (arr) => arr.map((k) => `“${labelOf(k)}”`).join(', ');
        const wire = el('div', 'fc-addstep-wire tiny faint');
        wire.innerHTML = `${icon('link', 12)}<span>Proposed wiring: ${esc(
          `${step.connect.from?.length ? `${names(step.connect.from)} → this step` : ''}`
          + `${step.connect.from?.length && step.connect.to?.length ? ' · ' : ''}`
          + `${step.connect.to?.length ? `this step → ${names(step.connect.to)}` : ''}`
          + ` (${step.connect.condition || 'on_success'})`
        )}</span>`;
        preview.appendChild(wire);
      }

      if ((step.alternatives || []).length) {
        const altBox = el('div', 'fc-addstep-alts');
        altBox.appendChild(el('span', 'fc-addstep-examples-lbl', 'Alternatives'));
        const row = el('div', 'helper-chips fc-addstep-chips');
        step.alternatives.forEach((alt) => {
          const btn = el('button', 'fc-addstep-chip');
          btn.type = 'button';
          btn.innerHTML = `<span class="fc-addstep-chip-ico" style="color:${KINDS[alt.kind].color}">${KINDS[alt.kind].icon}</span><span>${esc(KINDS[alt.kind].label)}${alt.why ? ` — ${esc(alt.why)}` : ''}</span>`;
          btn.onclick = () => {
            const merged = normalizeStep({
              ...step, kind: alt.kind,
              agent_id: alt.agent_id || step.agent_id,
              command_id: alt.command_id || step.command_id,
              flow_id: alt.flow_id || step.flow_id,
              definition: alt.kind === step.kind ? step.definition : undefined,
              mode: undefined,
            });
            if (merged) { previewStep = merged; renderPreview(); }
          };
          row.appendChild(btn);
        });
        altBox.appendChild(row);
        preview.appendChild(altBox);
      }

      const fbWrap = el('div', 'fc-addstep-feedback');
      const fbLbl = el('span', 'lbl', 'Revise instead of adding');
      const fbRow = el('div', 'row fc-addstep-feedback-row');
      const feedback = textControl('', () => {}, { placeholder: 'e.g. "use the cheaper agent", "keep only one case"' });
      const regen = el('button', 'btn', 'Regenerate');
      regen.type = 'button';
      regen.onclick = async () => {
        const note = feedback.value.trim();
        if (note) area.value = `${area.value.trim()}\n\nPlease revise the previous ${KINDS[step.kind].label} proposal: ${note}`;
        previewStep = null;
        preview.hidden = true;
        formSection.hidden = false;
        setPrimary('Suggest step');
        await generate();
      };
      fbRow.append(feedback, regen);
      fbWrap.append(fbLbl, fbRow);
      preview.appendChild(fbWrap);
    }

    const addEdge = (from, to, condition) => {
      const keys = nodeKeys();
      if (!keys.has(from) || !keys.has(to) || from === to) return false;
      if (graph.edges.some((e) => e.from === from && e.to === to)) return false;
      graph.edges.push({ from, to, condition: condition || 'on_success', from_port: null, to_port: null });
      return true;
    };
    const edgeConditionFrom = (srcNode, want) => {
      if (srcNode?.kind === 'decision') {
        const labels = (srcNode.cases || []).map((c) => c.label);
        return want && labels.includes(want) ? want : 'default';
      }
      // Past an approval only a success runs on — the palette insert's rule.
      if (srcNode?.kind === 'approval') return 'on_success';
      return want && ['always', 'on_success', 'on_failure'].includes(want) ? want : 'on_success';
    };

    function createNodeFromStep(step) {
      let createPoint = point;
      if (insertion.type === 'after_node' || insertion.type === 'before_node') {
        const anchor = graph.nodes.find((n) => n.key === insertion.node_key);
        if (anchor) {
          const p = pos(anchor);
          createPoint = insertion.type === 'after_node'
            ? { x: p.x + NODE_W + 50, y: p.y }
            : { x: Math.max(0, p.x - NODE_W - 50), y: p.y };
        }
      }
      if (insertion.type === 'on_edge') {
        const a = graph.nodes.find((n) => n.key === insertion.from);
        const b = graph.nodes.find((n) => n.key === insertion.to);
        if (a && b) {
          const pa = pos(a), pb = pos(b);
          createPoint = { x: (pa.x + pb.x) / 2, y: (pa.y + pb.y) / 2 };
        }
      }
      let node = null;
      if (step.kind === 'agent') {
        node = addNodeAt('agent', createPoint, step.agent_id || null);
        node.prompt = step.prompt || node.prompt || '';
        if (step.output_schema) node.output_schema = step.output_schema;
        if (step.until) node.until = step.until;
        if (step.until_tries) node.until_tries = step.until_tries;
      } else if (step.kind === 'script') {
        if (step.mode === 'inline') {
          node = addNodeAt('script', createPoint, null, null);
          node.command = step.inline_command || '';
          delete node.command_id;
        } else {
          node = addNodeAt('script', createPoint, null, step.command_id || null);
        }
      } else if (step.kind === 'decision') {
        node = addNodeAt('decision', createPoint);
        node.cases = (step.cases || []).map((c) => ({ label: c.label, when: c.when }));
      } else if (step.kind === 'approval') {
        node = addNodeAt('approval', createPoint);
        node.message = step.message || node.message;
      } else if (step.kind === 'pull_request') {
        node = addNodeAt('pull_request', createPoint);
        node.message = step.message || '';
      } else if (step.kind === 'note') {
        node = addNodeAt('note', createPoint);
        node.note = step.note || node.note;
      } else if (step.kind === 'subflow') {
        node = addNodeAt('subflow', createPoint);
        node.flow_id = step.flow_id || null;
        node.inputs = step.inputs || {};
      } else if (step.kind === 'foreach') {
        node = addNodeAt('foreach', createPoint);
        node.flow_id = step.flow_id || null;
        node.items = step.items ?? '';
        node.max_parallel = Math.max(1, Math.min(10, Number(step.max_parallel) || 1));
        node.inputs = step.inputs || {};
      }
      if (!node) return null;
      const desired = String(step.label || '').trim();
      if (desired && desired !== node.label) {
        node.label = desired;
        const newKey = uniqueKey(desired);
        if (newKey !== node.key) {
          const oldKey = node.key;
          if (selNodes.has(oldKey)) { selNodes.delete(oldKey); selNodes.add(newKey); }
          if (selected?.type === 'node' && selected.key === oldKey) selected = { type: 'node', key: newKey };
          node.key = newKey;
        }
      }
      let wired = false;
      if (insertion.type === 'on_edge' && step.kind !== 'note'
          && Number.isInteger(insertion.edge_index)) {
        wired = insertNodeOnEdge(insertion.edge_index, node) !== false;
        if (wired && step.kind === 'decision') {
          // The palette insert leaves an on_success tail; a decision routes
          // by case label, so its outgoing edge starts as 'default'.
          const tail = graph.edges.find((e) => e.from === node.key && e.to === insertion.to);
          if (tail) tail.condition = 'default';
        }
      }
      if (!wired && step.kind !== 'note') {
        if (insertion.type === 'after_node' && insertion.node_key) {
          const src = graph.nodes.find((n) => n.key === insertion.node_key);
          if (src && src.kind !== 'note') {
            addEdge(src.key, node.key, edgeConditionFrom(src, step.connect?.condition));
            wired = true;
          }
        } else if (insertion.type === 'before_node' && insertion.node_key) {
          const dst = graph.nodes.find((n) => n.key === insertion.node_key);
          if (dst && dst.kind !== 'note') {
            addEdge(node.key, dst.key, edgeConditionFrom(node, step.connect?.condition));
            wired = true;
          }
        }
      }
      if (!wired && step.connect && step.kind !== 'note') {
        (step.connect.from || []).forEach((fromKey) => {
          const src = graph.nodes.find((n) => n.key === fromKey);
          if (src && src.kind !== 'note') addEdge(fromKey, node.key, edgeConditionFrom(src, step.connect.condition));
        });
        (step.connect.to || []).forEach((toKey) => {
          const dst = graph.nodes.find((n) => n.key === toKey);
          if (dst && dst.kind !== 'note') addEdge(node.key, toKey, edgeConditionFrom(node, step.connect.condition));
        });
      }
      chainChange?.();
      render();
      renderInspector();
      canvas.querySelector(`.fc-node[data-key="${CSS.escape(node.key)}"]`)
        ?.scrollIntoView({ block: 'center', inline: 'center' });
      return node;
    }

    const validatePreview = (step) => {
      if (step.kind === 'agent') {
        if (step.mode === 'new_definition') {
          if (!String(step.definition?.name || '').trim()) return 'Give the new agent a name first';
        } else if (!step.agent_id) return 'Pick an agent for this step first';
        if (!String(step.prompt || '').trim()) return 'Write the step prompt first';
      } else if (step.kind === 'script') {
        if (step.mode === 'new_definition' && !String(step.definition?.command || '').trim()) return 'Write the new command’s text first';
        if (step.mode === 'inline' && !String(step.inline_command || '').trim()) return 'Write the inline command first';
        if (step.mode === 'existing' && !step.command_id) return 'Pick a command first';
      } else if (step.kind === 'decision') {
        if (!(step.cases || []).some((c) => String(c.label || '').trim())) return 'Give the decision at least one case';
      } else if (step.kind === 'approval') {
        if (!String(step.message || '').trim()) return 'Write the approval message first';
      } else if (step.kind === 'note') {
        if (!String(step.note || '').trim()) return 'Write the note text first';
      } else if (step.kind === 'subflow' || step.kind === 'foreach') {
        if (!step.flow_id) return 'Pick a flow first';
        if (step.kind === 'foreach' && !step.items) return 'Give the fan-out an items expression first';
      }
      return '';
    };

    async function generate() {
      const text = area.value.trim();
      if (!text) { toast('Describe what the step should do first', 'err'); return false; }
      statusBar.hidden = false;
      rawDetails.hidden = false;
      rawDetails.open = false;
      pre.textContent = '';
      const fullText = pendingQuestion
        ? `${text}\n\n(Answering Helper’s question “${pendingQuestion}”: ${text})`
        : text;
      let acc = '';
      try {
        await helperStream('add_step', {
          text: fullText,
          kind_hint: kindSelect.value,
          preference: prefSelect.value,
          scope: projectId ? 'project' : 'global',
          project_id: projectId || undefined,
          current_flow_id: flowId || undefined,
          flow: { name: flowName || '', description: flowDescription || '',
                  inputs: inputKeys(graph, commands || []) },
          nodes: enrichedNodes(),
          edges: (graph.edges || []).map((e) => ({ from: e.from, to: e.to, condition: e.condition || 'always' })),
          insertion,
        }, (d) => { acc += d; pre.textContent = acc; });
      } catch (err) {
        statusBar.hidden = true;
        toast(err.message || 'Helper failed', 'err');
        return false;
      }
      statusBar.hidden = true;
      const raw = parseStep(acc);
      const step = raw ? normalizeStep(raw) : null;
      if (!step) {
        rawDetails.open = true;
        toast('The model did not return a readable step — see the raw reply', 'err');
        return false;
      }
      if (step.action === 'clarification_needed' || step.question) {
        pendingQuestion = step.question || 'Which kind of step did you mean?';
        questionBox.replaceChildren();
        const qHead = el('div', 'row fc-addstep-question-head');
        qHead.innerHTML = `${icon('sparkles', 13)}<b>Helper needs a bit more detail</b>`;
        const q = el('div', 'fc-addstep-question-body', pendingQuestion);
        const hint = el('div', 'tiny faint', 'Answer in the description box above (or pick a step kind and resend) — nothing has been created.');
        questionBox.append(qHead, q, hint);
        questionBox.hidden = false;
        formSection.hidden = false;
        preview.hidden = true;
        previewStep = null;
        setPrimary('Suggest step');
        area.focus();
        return false;
      }
      pendingQuestion = '';
      questionBox.hidden = true;
      previewStep = step;
      renderPreview();
      formSection.hidden = true;
      preview.hidden = false;
      setPrimary('Add step');
      return false;
    }

    async function applyPreview() {
      const step = previewStep;
      const problem = validatePreview(step);
      if (problem) { toast(problem, 'err'); return false; }
      let applied;
      try {
        applied = await api.post('/api/helper/add-step/apply', {
          step,
          scope: projectId ? 'project' : 'global',
          project_id: projectId || null,
          nodes: enrichedNodes(),
          current_flow_id: flowId || null,
        });
      } catch (err) {
        toast(err.message || 'Could not add the step', 'err');
        return false;
      }
      const resolved = applied.step || step;
      if (applied.agent) {
        const known = (agents || []).some((a) => a.id === applied.agent.id);
        if (!known && Array.isArray(agents)) agents.push(applied.agent);
        agentsById[applied.agent.id] = applied.agent;
      }
      if (applied.command) {
        const known = (commands || []).some((c) => c.id === applied.command.id);
        if (!known && Array.isArray(commands)) commands.push(applied.command);
        commandsById[applied.command.id] = applied.command;
      }
      const node = createNodeFromStep(resolved);
      if (!node) { toast('Could not place that step', 'err'); return false; }
      const extra = applied.created ? ' — a new definition was created in the library'
        : applied.reused ? ' — the existing definition was reused' : '';
      toast(`Step added: ${node.label}${extra}`, 'ok');
      const firstWarning = (applied.warnings || resolved.warnings || [])[0];
      if (firstWarning) toast(firstWarning, '');
      return true;
    }

    modal({
      title: 'Add step by description (helper)', body: wrap, wide: true,
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        { label: 'Suggest step', kind: 'primary', onClick: async () => {
            if (!previewStep) return generate();
            return applyPreview();
          } },
      ],
      onMount: () => area.focus(),
    });
  }

  function openCanvasMenu(event) {
    const ro = isReadonly();
    const point = toCanvas(event.clientX, event.clientY);
    const count = selNodes.size;
    if (plannedMode) return openChainCanvasMenu(event, point);
    const groups = templateEntries(point);
    openMenu(event.clientX, event.clientY, [
      { header: 'Canvas' },
      ...(helperFeature('add_step') ? [{ label: 'Add step by description…', icon: icon('sparkles', 14), hint: 'helper', disabled: ro, onClick: () => helperAddStep(point) }] : []),
      { label: 'Add agent', icon: KINDS.agent.icon, disabled: ro, submenu: agentEntries(point) },
      { label: 'Add approval', icon: KINDS.approval.icon, disabled: ro, onClick: () => addNodeAt('approval', point) },
      { label: 'Add script', icon: KINDS.script.icon, disabled: ro, submenu: commandEntries(point) },
      { label: 'Add another flow', icon: KINDS.subflow.icon, disabled: ro, onClick: () => addNodeAt('subflow', point) },
      { label: 'Add repeat for each', icon: KINDS.foreach.icon, disabled: ro, onClick: () => addNodeAt('foreach', point) },
      { label: 'Add pull request', icon: KINDS.pull_request.icon, disabled: ro, onClick: () => addNodeAt('pull_request', point) },
      { label: 'Add decision', icon: KINDS.decision.icon, disabled: ro, onClick: () => addNodeAt('decision', point) },
      { label: 'Add note', icon: KINDS.note.icon, disabled: ro, onClick: () => addNodeAt('note', point) },
      '-',
      { label: groups ? 'Insert a group from the library' : 'The group library is empty',
        icon: icon('flow', 13), submenu: groups || [], disabled: ro || !groups },
      '-',
      { label: count > 1 ? `Group ${count} selected nodes…` : 'Group selected nodes…',
        icon: icon('grid', 13), hint: 'Ctrl+G', disabled: ro || !count, onClick: groupSelectionInteractive },
      { label: 'Save selection as a group…', icon: icon('library', 13), disabled: ro || !count, onClick: saveSelectionAsGroup },
      { label: 'Share selection globally…', icon: icon('globe', 13), disabled: ro || !count, onClick: shareSelectionGlobally },
      '-',
      { label: 'Paste here', icon: icon('copy', 13), hint: 'Ctrl+V', disabled: ro || !CLIPBOARD, onClick: () => pasteClipboard(point) },
      { label: 'Select all', icon: icon('check', 13), hint: 'Ctrl+A', onClick: selectAll },
      '-',
      { label: 'Arrange the steps', icon: icon('tidy', 13), disabled: ro, submenu: [
        { label: 'Autolayout', icon: icon('flow', 13), onClick: () => applyLayout('autolayout') },
        { label: 'Tidy up', icon: icon('tidy', 13), onClick: () => applyLayout('tidy') },
        { label: 'Left to right', icon: icon('arrowRight', 13), onClick: () => applyLayout('flow-right') },
        { label: 'Top to bottom', icon: icon('arrowDown', 13), onClick: () => applyLayout('flow-down') },
        { label: 'In columns', icon: icon('columns', 13), onClick: () => applyLayout('wrapped') },
      ] },
      { label: 'Show everything', icon: icon('fit', 13), onClick: () => fitZoom() },
    ]);
  }

  /** The right-click menu of the Planned canvas — the flows are the nodes here. */
  function openChainCanvasMenu(event, point) {
    const selectedChain = selected?.type === 'chain'
      ? graph.chains.find((c) => c.id === selected.id) : null;
    openMenu(event.clientX, event.clientY, [
      { header: 'Planned' },
      ...(singleChain && !onNewPlan ? [] : [
        { label: 'New plan…',
          onClick: () => (onNewPlan ? onNewPlan() : newChainPrompt(point)) },
      ]),
      selectedChain
        ? { label: `Rename “${selectedChain.name}”…`, onClick: () => renameChain(selectedChain) }
        : { label: 'Rename a plan…', disabled: true },
      '-',
      { label: 'Select all', icon: icon('check', 13), hint: 'Ctrl+A', onClick: selectAll },
      { label: 'Fit to view', onClick: () => fitZoom() },
    ]);
  }

  /** The right-click menu of a chain frame: its name, its copy, its end. */
  function openChainMenu(chain, event) {
    select({ type: 'chain', id: chain.id });
    openMenu(event.clientX, event.clientY, [
      { header: `Plan: ${chain.name}` },
      { label: 'Select its flows', onClick: () => select({ type: 'chain', id: chain.id }) },
      { label: 'Rename…', onClick: () => renameChain(chain) },
      ...(singleChain ? [] : [{ label: 'Duplicate the line', onClick: () => duplicateChain(chain) }]),
      { label: chain.enabled ? 'Switch it off' : 'Switch it on', onClick: () => {
        chain.enabled = !chain.enabled;
        chainChange?.();
        render();
      } },
      '-',
      { label: 'Delete the plan and its triggers', danger: true,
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
        + '<b>on another flow</b> (or connect their dots) to link them.',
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
    const ro = isReadonly();
    if (!selNodes.has(key)) select({ type: 'node', key }, { fromMenu: true });
    const node = graph.nodes.find((n) => n.key === key);
    if (!node) return;
    if (plannedMode) {
      const chain = chainOfNode(key);
      const count = selNodes.size;
      openMenu(event.clientX, event.clientY, [
        { header: node.label || key },
        chain ? { label: `Select plan “${chain.name}”`,
                  onClick: () => select({ type: 'chain', id: chain.id }) } : null,
        ...moveEntries(key),
        { label: 'Disconnect edges', disabled: ro, onClick: () => disconnectNode(key) },
        '-',
        { label: count > 1 ? `Delete ${count} blocks` : 'Delete block', hint: 'Del',
          danger: true, disabled: ro, onClick: deleteSelection },
      ]);
      return;
    }
    const group = groupOfNode(key);
    const count = selNodes.size;
    openMenu(event.clientX, event.clientY, [
      { header: node.label || key },
      ...(helperFeature('add_step') ? [
        { label: 'Add step by description after this…', icon: icon('sparkles', 14), hint: 'helper', disabled: ro,
          onClick: () => helperAddStep(null, { type: 'after_node', node_key: key }) },
        { label: 'Add step by description before this…', icon: icon('sparkles', 14), hint: 'helper', disabled: ro,
          onClick: () => helperAddStep(null, { type: 'before_node', node_key: key }) },
        '-',
      ] : []),
      ...moveEntries(key),
      { label: count > 1 ? `Group ${count} selected nodes…` : 'Group this node…', hint: 'Ctrl+G', disabled: ro, onClick: groupSelectionInteractive },
      { label: 'Save selection as a group…', icon: icon('library', 13), disabled: ro, onClick: saveSelectionAsGroup },
      { label: 'Share selection globally…', icon: icon('globe', 13), disabled: ro, onClick: shareSelectionGlobally },
      group ? { label: `Take out of “${group.name}”`, disabled: ro,
                onClick: () => removeFromGroup(group, [...selNodes]) } : null,
      '-',
      { label: 'Duplicate', hint: 'Ctrl+D', disabled: ro, onClick: duplicateSelection },
      { label: 'Copy', hint: 'Ctrl+C', onClick: copySelection },
      { label: 'Disconnect all edges', disabled: ro, onClick: () => disconnectNode(key) },
      '-',
      { label: count > 1 ? `Delete ${count} nodes` : 'Delete node', hint: 'Del',
        danger: true, disabled: ro, onClick: deleteSelection },
    ]);
  }

  function reverseEdge(index) {
    const edge = graph.edges[index];
    if (!edge) return;
    if (plannedMode) {
      const arrow = chainArrow(index);
      if (!arrow) return;
      const { chain, index: stepIdx } = arrow;
      const steps = chain.steps || [];
      if (stepIdx <= 0 || stepIdx >= steps.length) return;
      // The two flows swap places; the arrow, and the cron or webhook of a first step,
      // stay where they are.
      applyPlanOrder(chain, moveItem(steps.map((_, i) => i), stepIdx, stepIdx - 1));
      chainChange?.();
      render();
      return;
    }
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
    const ro = isReadonly();
    if (!selEdges.has(index)) select({ type: 'edge', index }, { fromMenu: true });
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
        { label: 'Delete the link', danger: true, disabled: ro, onClick: () => {
          selEdges.clear();
          selNodes.clear();
          selEdges.add(index);
          deleteSelection();
        } },
      ]);
      return;
    }
    const condition = edge.condition || 'always';
    const srcNode = graph.nodes.find((n) => n.key === edge.from);
    const decLabels = srcNode?.kind === 'decision'
      ? [...new Set([...(srcNode.cases || []).map((c) => c.label).filter(Boolean), 'default'])]
      : null;
    const custom = !decLabels && !['always', 'on_success', 'on_failure'].includes(condition);
    const setCondition = (value) => {
      edge.condition = value;
      chainChange?.();
      drawEdges();
      refreshInspector();
    };
    const mark = (value) => (condition === value ? icon('check', 12) : '');
    const condItems = decLabels ? decLabels.map((l) => ({
      label: l === 'default' ? 'default — when no case matches' : `case “${l}”`,
      icon: mark(l), disabled: ro, onClick: () => setCondition(l),
    })) : [
      { label: 'always', icon: mark('always'), disabled: ro, onClick: () => setCondition('always') },
      { label: 'when the previous one succeeded', icon: mark('on_success'), disabled: ro,
        onClick: () => setCondition('on_success') },
      { label: 'when the previous one failed', icon: mark('on_failure'), disabled: ro,
        onClick: () => setCondition('on_failure') },
    ];
    openMenu(event.clientX, event.clientY, [
      { header: `${edge.from} → ${edge.to}` },
      ...(helperFeature('add_step') ? [
        { label: 'Insert step by description here…', icon: icon('sparkles', 14), hint: 'helper', disabled: ro,
          onClick: () => helperAddStep(null, { type: 'on_edge', edge_index: index, from: edge.from, to: edge.to }) },
        '-',
      ] : []),
      ...condItems,
      { label: 'expression…', icon: custom ? icon('check', 12) : '', disabled: ro,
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
      { label: 'Reverse direction', disabled: ro, onClick: () => reverseEdge(index) },
      { label: 'Delete transition', danger: true, disabled: ro, onClick: () => {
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
    const targetNode = nodeForStep(target);
    // The first flow of the line has nothing before it to wait for — its trigger is
    // the start of the whole chain, so a cron or a webhook belongs here too.
    const head = (chain.steps || [])[0] === target;
    const setTrigger = (next) => {
      target.trigger = { ...(target.trigger || {}), ...next };
      if (next.kind) target.trigger.kind = next.kind;
      if (next.source_outcome) target.trigger.source_outcome = next.source_outcome;
      chainChange?.();
      drawEdges();
      refreshInspector();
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
        labelOf(targetNode?.key || '')}”` },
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
      { label: 'Reverse direction', onClick: () => reverseEdge(index) },
      { label: 'Delete the arrow', danger: true,
        onClick: deleteArrow },
    ];
  }

  /** The node of the canvas that stands for a flow (fallback helper). */
  function nodeOfFlow(flowId) {
    const node = graph.nodes.find((n) => n.flow_id === flowId);
    return node ? node.key : '';
  }

  function openGroupMenu(id, x, y) {
    const ro = isReadonly();
    const group = graph.groups.find((g) => g.id === id);
    if (!group) return;
    const count = (group.nodes || []).length;
    const sharePayload = payloadFromKeys(group.nodes || []);
    const alreadyGlobal = sharePayload.nodes.length
      && globalShareExists(group.name, sharePayload.nodes, sharePayload.edges);
    openMenu(x, y, [
      { header: `Group: ${group.name}` },
      { label: 'Select its nodes', onClick: () => selectGroup(group) },
      { label: group.collapsed ? 'Expand' : 'Collapse', disabled: ro, onClick: () => toggleCollapse(id) },
      { label: 'Rename…', disabled: ro, onClick: () => renameGroup(group) },
      '-',
      // The group already has a name — it lands in the library under it (the palette
      // menu renames it if another name is wanted).
      { label: `Save “${group.name}” to the group library`, disabled: ro,
        onClick: () => saveGroupAsTemplate(group) },
      { label: alreadyGlobal ? 'Already in the global library'
                             : `Share “${group.name}” globally…`,
        disabled: ro || alreadyGlobal,
        onClick: () => shareGroupGlobally(group) },
      { label: `Remove the frame (keep ${count} nodes)`, disabled: ro, onClick: () => dissolveGroup(id) },
      '-',
      { label: 'Delete the group and its nodes', danger: true, disabled: ro,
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
        const { w, h } = nodeSize(node);
        if (touches({ x: p.x, y: p.y, w, h })) selNodes.add(node.key);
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
      item.addEventListener('dblclick', () => {
        const spot = freeSpot();
        dropFlow(item.dataset.flow, { x: spot.x + NODE_W / 2, y: spot.y + NODE_H / 2 });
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

  // While a step is dragged the arrows are easier to hit, and the one under it lights up.
  const palette = host.querySelector('.fc-palette');
  palette.addEventListener('dragstart', (event) => {
    const [tag, value] = (event.dataTransfer.getData('text/plain') || '').split(':');
    stage.classList.toggle('placing', splits(tag, value));
  });
  const endPlacing = () => {
    stage.classList.remove('placing');
    markArrow(null);
  };
  palette.addEventListener('dragend', endPlacing);

  // The palette (Add-node / agents list) is a grab-and-drag resizable panel:
  // drag its right edge to set the width the names need. The grid reads the
  // width from the --fc-palette-w variable, so apply() moves that.
  makeResizable(palette, {
    storageKey: 'orch_fc_palette_w',
    min: 180, max: 480,
    apply: (w) => host.querySelector('.fc-grid').style.setProperty('--fc-palette-w', w + 'px'),
  });

  makeResizable(inspectorPanel, {
    storageKey: 'orch_fc_inspector_w', edge: 'left',
    min: 300, max: 900,
    apply: (w) => host.querySelector('.fc-grid').style.setProperty('--fc-inspector-w', w + 'px'),
  });

  stage.addEventListener('dragover', (event) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    stage.classList.add('drop-target');
    markArrow(stage.classList.contains('placing')
      ? arrowAt(event.clientX, event.clientY) : null);
  });
  stage.addEventListener('dragleave', (event) => {
    stage.classList.remove('drop-target');
    if (!stage.contains(event.relatedTarget)) markArrow(null);
  });
  stage.addEventListener('drop', (event) => {
    event.preventDefault();
    stage.classList.remove('drop-target');
    if (isReadonly()) return;   // drops add nodes; addNode/dropFlow guard too
    const raw = event.dataTransfer.getData('text/plain') || '';
    const [kindTag, value] = raw.split(':');
    // looked up before the arrows go back to their narrow hit target
    const arrow = splits(kindTag, value) ? arrowAt(event.clientX, event.clientY) : null;
    endPlacing();
    const point = toCanvas(event.clientX, event.clientY);
    const x = point.x - NODE_W / 2;
    const y = point.y - NODE_H / 2;
    if (kindTag === 'flow') {
      // A flow dropped on the canvas — on an arrow (it goes between the two), on another
      // flow (it becomes the line's next step) or on an empty spot (a new line).
      if (arrow === null || !insertIntoPlan(arrow, value)) dropFlow(value, point);
      return;
    }
    if (arrow !== null) {
      insertStep(arrow, kindTag, value);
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
      <div class="fc-bar-fields">
        <label class="field fc-bar-name"><span class="lbl">Plan name</span>
          <input type="text" id="fc-bar-name" value="" placeholder="New plan"></label>
        <label class="field fc-bar-desc"><span class="lbl">Description</span>
          <textarea id="fc-bar-desc" rows="1" placeholder="What this plan does"></textarea></label>
      </div>
      <span class="fc-dirty" id="fc-bar-dirty"></span>
      <span class="right fc-bar-actions">
        ${singleChain && !onNewPlan ? '' : '<button class="btn small ghost" id="fc-bar-new">+ New plan</button>'}
        <button class="btn small primary" id="fc-bar-save">Save</button>
      </span>`;
    // The bar sits *inside* the host, above the shell — the shell is a grid with three
    // columns (palette, stage, inspector) and the bar must not become one of them.
    host.classList.add('fc-host-planned');
    host.insertAdjacentElement('afterbegin', bar);
    const newBtn = bar.querySelector('#fc-bar-new');
    if (newBtn) newBtn.onclick = () => (onNewPlan ? onNewPlan() : newChainPrompt(null));
    bar.querySelector('#fc-bar-save').onclick = () => saveChains();
    // The bar's name & description fields: typed once, kept even before the first
    // flow block is dropped onto an empty canvas.
    const nameIn = bar.querySelector('#fc-bar-name');
    nameIn.oninput = () => {
      const chain = barChain();
      if (chain) {
        chain.name = nameIn.value;
        const nameEl = canvas.querySelector(
          `.fc-chain[data-chain="${CSS.escape(chain.id)}"] .fc-chain-name`);
        if (nameEl) nameEl.textContent = chain.name;
        const inspName = inspector.querySelector('#fc-chain-name');
        if (inspName && document.activeElement !== inspName) inspName.value = chain.name;
        chainChange?.(nameIn);
      } else {
        pendingChainName = nameIn.value;
        undoStack.amend(snapshot());
      }
    };
    nameIn.onchange = () => {
      const chain = barChain();
      if (chain) {
        chain.name = nameIn.value.trim() || chain.name;
        nameIn.value = chain.name;
        chainChange?.(nameIn);
        render();
      } else {
        pendingChainName = nameIn.value.trim();
        undoStack.amend(snapshot());
      }
    };
    const descIn = bar.querySelector('#fc-bar-desc');
    descIn.oninput = () => {
      const chain = barChain();
      if (chain) {
        chain.description = descIn.value;
        const inspDesc = inspector.querySelector('#fc-chain-desc');
        if (inspDesc && document.activeElement !== inspDesc) inspDesc.value = chain.description;
        chainChange?.(descIn);
      } else {
        pendingChainDescription = descIn.value;
        undoStack.amend(snapshot());
      }
    };
    descIn.onchange = () => {
      const chain = barChain();
      if (chain) {
        chain.description = descIn.value;
        chainChange?.(descIn);
      } else {
        pendingChainDescription = descIn.value;
        undoStack.amend(snapshot());
      }
    };
    // Ctrl/Cmd+S saves the lines — the same key the flow editor listens on.
    // Stop propagation so the view's document-level Ctrl+S listener doesn't fire twice.
    bar.addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        event.stopPropagation();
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

  /**
   * The onChange the canvas hands to every edit — the bar and the history know about them
   * all. `typing` is the text field the change comes from, when it is being typed.
   */
  const chainChange = (typing = null) => {
    if (isReadonly()) return;
    if (plannedMode) markBar();
    onChange?.();
    record(typing);
  };

  // ------------------------------------------------------------------ undo / redo
  /** The drawing as one string — what an undo brings back. */
  function snapshot() {
    return JSON.stringify({
      nodes: graph.nodes, edges: graph.edges, groups: graph.groups,
      ...(plannedMode ? {
        chains: graph.chains, removed: [...removedChainIds],
        name: pendingChainName, description: pendingChainDescription,
      } : {}),
    });
  }

  /** A snapshot without what is only typed into the bar — comparable with the saved one. */
  function drawingOf(doc) {
    const { name, description, ...drawing } = JSON.parse(doc);
    return JSON.stringify(drawing);
  }

  /** Take a snapshot once the whole action is done — one action may report twice. */
  function record(typing) {
    typedIn = typing;
    if (recording) return;
    recording = true;
    queueMicrotask(flushHistory);
  }

  function flushHistory() {
    if (!recording) return;
    recording = false;
    undoStack.push(snapshot(), typedIn);
    paintHistory();
  }

  function paintHistory() {
    host.querySelector('[data-history="undo"]').disabled = isReadonly() || !undoStack.canUndo();
    host.querySelector('[data-history="redo"]').disabled = isReadonly() || !undoStack.canRedo();
  }

  /**
   * Start the history over. Planned does this whenever the server changes under the drawing
   * (a save makes and removes triggers), so an undo never names a trigger that is gone.
   */
  function resetHistory({ saved = false } = {}) {
    recording = false;
    const doc = snapshot();
    undoStack.reset(doc);
    savedDrawing = saved ? drawingOf(doc) : null;
    paintHistory();
  }

  /** Show a snapshot again. What still exists stays marked; the view stays where it was. */
  function restore(doc) {
    const past = JSON.parse(doc);
    const ends = (edge) => `${edge.from}>${edge.to}`;
    const marked = new Set([...selEdges].map((i) => graph.edges[i]).filter(Boolean).map(ends));
    const lastId = lastChain?.id;
    graph.nodes = past.nodes;
    graph.edges = past.edges;
    graph.groups = past.groups;
    if (plannedMode) {
      graph.chains = past.chains;
      removedChainIds.clear();
      past.removed.forEach((id) => removedChainIds.add(id));
      pendingChainName = past.name;
      pendingChainDescription = past.description;
      lastChain = graph.chains.find((c) => c.id === lastId) || null;
    }
    const keys = new Set(graph.nodes.map((n) => n.key));
    [...selNodes].filter((key) => !keys.has(key)).forEach((key) => selNodes.delete(key));
    selEdges.clear();
    graph.edges.forEach((edge, i) => { if (marked.has(ends(edge))) selEdges.add(i); });
    // the inspector takes a node or an arrow from the marks; only a plan is picked itself
    if (selected?.type !== 'chain' || !graph.chains.some((c) => c.id === selected.id)) {
      selected = null;
    }
    render();
    paintSelection();
  }

  /** One step back (-1) or forward (1). */
  function travel(step) {
    if (isReadonly()) return;
    if (!host.isConnected || pointerHeld) return;
    closeMenu();
    // What is being typed is an edit too: commit it first, then it can be taken back.
    if (host.contains(document.activeElement)) document.activeElement.blur();
    flushHistory();
    const doc = step < 0 ? undoStack.undo() : undoStack.redo();
    if (doc === null) return;
    restore(doc);
    onChange?.();
    if (plannedMode) {
      barDirty = drawingOf(doc) !== savedDrawing;
      host.querySelector('#fc-bar-dirty').textContent = barDirty ? '● unsaved changes' : '';
    }
    paintHistory();
  }

  host.querySelectorAll('[data-history]').forEach((btn) => {
    btn.onclick = () => travel(btn.dataset.history === 'undo' ? -1 : 1);
  });
  // Leaving a field ends its run of keystrokes: the next one is a step of its own.
  host.addEventListener('focusout', () => { flushHistory(); undoStack.close(); });
  const holdPointer = () => { pointerHeld = true; };
  const releasePointer = () => { pointerHeld = false; };
  window.addEventListener('pointerdown', holdPointer, true);
  window.addEventListener('pointerup', releasePointer, true);
  window.addEventListener('pointercancel', releasePointer, true);
  window.addEventListener('blur', releasePointer);

  /** The name & description fields of the bar follow the line it is about (`barChain`). */
  function syncBar() {
    if (!plannedMode) return;
    const chain = barChain();
    const input = host.querySelector('#fc-bar-name');
    if (input && document.activeElement !== input) {
      const value = chain ? chain.name : pendingChainName;
      if (input.value !== value) input.value = value;
    }
    const desc = host.querySelector('#fc-bar-desc');
    if (desc && document.activeElement !== desc) {
      const value = chain ? (chain.description || '') : pendingChainDescription;
      if (desc.value !== value) desc.value = value;
    }
  }

  /**
   * The steps of a line as the API stores them: where every node now sits and the sides
   * its arrows pass through — mapped 1:1 to `chain.steps` (never indexed over a filtered
   * list, so a missing flow never shifts the remaining steps' coordinates).
   */
  function chainStepsOut(chain) {
    const steps = chain.steps || [];
    return steps.map((step, index) => {
      const node = nodeForStep(step);
      const previous = index > 0 ? nodeForStep(steps[index - 1]) : null;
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
      id: chain.id, name: chain.name, description: chain.description || '',
      enabled: chain.enabled, one_copy: chain.one_copy,
      edges: [...(chain.edges || [])],
      steps: chainStepsOut(chain),
    }));
  }

  function looseFlowNodes() {
    const used = new Set();
    graph.chains.forEach((chain) => (chain.steps || []).forEach((step) => {
      if (step.node_key) used.add(step.node_key);
    }));
    return graph.nodes.filter((node) => node.kind === 'flow' && !used.has(node.key));
  }

  function saveChains() {
    commitFocusedField();
    const input = host.querySelector('#fc-bar-name');
    if (input && input.value.trim()) {
      const target = barChain();
      if (target) target.name = input.value.trim();
      else pendingChainName = input.value.trim();
    }
    const descInput = host.querySelector('#fc-bar-desc');
    if (descInput) {
      const target = barChain();
      if (target) target.description = descInput.value;
      else pendingChainDescription = descInput.value;
    }
    // Keep `barDirty` until `onSaveChain` actually succeeds and clears it — if a
    // request fails (bad cron, cycle, network), unsaved work stays flagged.
    return onSaveChain?.(chainsOut(), [...removedChainIds], {
      looseNodes: looseFlowNodes(),
      // Sync live refs so partial save progress isn't lost if a later chain fails.
      applySavedChain: (oldId, savedChain) => {
        const local = graph.chains.find((c) => c.id === oldId);
        if (!local) return;
        local.id = savedChain.id;
        local.name = savedChain.name;
        local.description = savedChain.description || '';
        local.enabled = savedChain.enabled !== false;
        (local.steps || []).forEach((step, idx) => {
          const remote = (savedChain.steps || [])[idx];
          if (remote && remote.flow_id === step.flow_id) {
            step.trigger_id = remote.trigger_id || null;
            step.trigger = remote.trigger ? { ...remote.trigger } : step.trigger;
            step.settings = remote.settings || step.settings;
          }
        });
        if (lastChain?.id === oldId) lastChain = local;
        if (selected?.type === 'chain' && selected.id === oldId) selected.id = savedChain.id;
        rebuildChainEdges();
        resetHistory();          // stored now, even if a later plan of this save fails
      },
    });
  }

  /** The flow the point sits on, if any — a drop lands "on" what is under the cursor. */
  function nodeAt(point) {
    return graph.nodes.find((node) => {
      const p = pos(node);
      const { w, h } = nodeSize(node);
      return point.x >= p.x && point.x <= p.x + w
        && point.y >= p.y && point.y <= p.y + h;
    }) || null;
  }

  function dropFlow(flowId, point) {
    if (isReadonly()) return;
    const hit = nodeAt(point);
    if (hit?.flow_id && hit.flow_id !== flowId) {
      const targetChain = chainOfNode(hit.key);
      if (targetChain && targetChain.steps.some((step) => step.flow_id === flowId)) {
        toast('That flow is already in this plan — each flow can appear once', 'err');
        return;
      }
      // Dropped on another flow: place the new node beside it without overlapping
      // any block already on the canvas.
      const hitPos = pos(hit);
      let nx = snap(hitPos.x + NODE_W + 70);
      const ny = snap(hitPos.y);
      const collides = (x, y) => graph.nodes.some((other) => {
        const op = pos(other);
        const os = nodeSize(other);
        return x < op.x + os.w + 20 && x + NODE_W + 20 > op.x
          && y < op.y + os.h + 20 && y + NODE_H + 20 > op.y;
      });
      let guard = 0;
      while (collides(nx, ny) && guard < 20) {
        nx = snap(nx + NODE_W + 70);
        guard += 1;
      }
      const node = addFlowNode(flowId, { x: nx, y: ny });
      const { chain, insertedMiddle } = dropChain(hit, node);
      chainChange?.();
      render();
      if (chain) {
        const edgeIdx = graph.edges.findIndex(
          (edge) => edge.chain_id === chain.id && edge.from === hit.key && edge.to === node.key);
        toast(insertedMiddle
          ? `Inserted “${labelOf(node.key)}” after “${labelOf(hit.key)}” in “${chain.name}”`
          : `“${labelOf(node.key)}” now follows “${labelOf(hit.key)}” in “${chain.name}”`
            + ' — click the arrow to set its trigger, its strip to rename the plan.');
        if (edgeIdx >= 0) select({ type: 'edge', index: edgeIdx });
      }
      return;
    }
    if (hit?.flow_id === flowId) {
      toast('That flow is already here', 'err');
      return;
    }
    // An empty spot: in single-plan mode, start the plan on the first drop and add
    // subsequent drops as free blocks ready to be wired with arrows. In overview mode,
    // start a new plan (matching the multi-plan canvas workflow).
    const node = addFlowNode(flowId, { x: point.x - NODE_W / 2, y: point.y - NODE_H / 2 });
    if (singleChain && graph.chains.length >= 1) {
      chainChange?.();
      render();
      select({ type: 'node', key: node.key });
      toast(`Added “${node.label}” — drag from a dot on any block to connect it into the plan.`);
      return;
    }
    const created = newChain([node], pendingChainName);
    pendingChainName = '';
    if (created) select({ type: 'node', key: node.key });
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
    // The toggle flips the flow axis and re-lays the graph wrapped into the pane.
    const next = direction === 'tb' ? 'lr' : 'tb';
    event.currentTarget.textContent = next === 'tb' ? '↕' : '↔';
    layoutGraph(graph, { direction: next, bands: 'auto', fill: true });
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
    if (isReadonly()) return null;
    const node = newNode(kind, agentId, x, y, commandId);
    chainChange?.();
    render();
    select({ type: 'node', key: node.key });
    // a new node may land outside the view — scroll the canvas to it
    canvas.querySelector(`.fc-node[data-key="${node.key}"]`)
      ?.scrollIntoView({ block: 'center', inline: 'center' });
    return node;
  }

  function newNode(kind, agentId = null, x = null, y = null, commandId = null) {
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
    if (kind === 'pull_request') node.message = '';      // empty = the title comes from the task
    if (kind === 'subflow') {
      // Another flow as one node — the target is picked in the inspector.
      node.flow_id = null;
      node.inputs = {};
    }
    if (kind === 'foreach') {
      // One child run per item of a list; `items` is a `{{ … }}` expression.
      node.flow_id = null;
      node.items = '';
      node.inputs = {};
      node.max_parallel = 1;
    }
    if (kind === 'script') {
      // A predefined command: the node points at the definition (text, timeout
      // and machine live there); `command` is only the display snapshot.
      node.command = commandDef ? commandDef.command : 'git status --short';
      if (commandDef) node.command_id = commandDef.id;
    }
    if (kind === 'decision') {
      // Routes by output: the first matching case wins; outgoing edges carry
      // the case label (or "default" when nothing matches).
      node.cases = [{ label: 'matches', when: 'true' }];
    }
    if (kind === 'note') {
      node.note = 'A sticky note for humans — it is never executed and the flow does not pass through it.';
    }
    graph.nodes.push(node);
    return node;
  }

  // ------------------------------------------------------------------ insert on an arrow
  /** What the palette drags that can go into an arrow: a step. A note is not one, and a
   *  group is many. */
  const splits = (tag, value) => (plannedMode ? tag === 'flow'
    : tag === 'agent' || tag === 'command' || (tag === 'kind' && value !== 'note'));

  /** The arrow a step dropped here would go into — null when a card is under the pointer
   *  or the line is only a link to a note. `ignoreKey` is the card being dragged itself:
   *  it sits under the pointer by construction, and the arrow is underneath it. */
  function arrowAt(clientX, clientY, ignoreKey = null) {
    for (const el of document.elementsFromPoint(clientX, clientY)) {
      const card = el.closest('.fc-node');
      if (card) {
        if (ignoreKey && card.dataset.key === ignoreKey) continue;
        return null;
      }
      if (el.closest('.fc-zoom')) return null;
      const group = el.closest('[data-edge]');
      if (group && edgeLayer.contains(group)) {
        const index = Number(group.dataset.edge);
        return isLink(graph.edges[index]) ? null : index;
      }
    }
    return null;
  }

  /** A card already on the canvas that an arrow can take in: a step, never a note. */
  function insertableNode(node) {
    return plannedMode ? node?.kind === 'flow' : Boolean(node) && node.kind !== 'note';
  }

  /**
   * The arrow dropping `node` (already on the canvas) here would go into — null when
   * it is just a move: a note, one end of the arrow itself, or (Planned) a flow the
   * plan already has as another block. The node's own step in that plan does not
   * count: moving within the line is the point.
   */
  function insertAtForNode(clientX, clientY, node) {
    if (!insertableNode(node)) return null;
    const index = arrowAt(clientX, clientY, node.key);
    if (index === null) return null;
    const edge = graph.edges[index];
    if (!edge || edge.from === node.key || edge.to === node.key) return null;
    if (plannedMode) {
      const arrow = chainArrow(index);
      if (!arrow) return null;
      if (node.flow_id && arrow.chain.steps.some((step) =>
        step.node_key !== node.key && step.flow_id === node.flow_id)) return null;
    }
    return index;
  }

  function markArrow(index) {
    edgeLayer.querySelector('.fc-edge.insert')?.classList.remove('insert');
    if (index !== null) edgeLayer.querySelector(`[data-edge="${index}"]`)?.classList.add('insert');
  }

  /** A card's box. A card hidden in a collapsed group keeps its own, not the tile's: the
   *  layout has to hold when the group is opened again. */
  function boxOf(key) {
    const node = graph.nodes.find((n) => n.key === key);
    return { ...pos(node), ...nodeSize(node) };
  }

  /**
   * Puts `node` into the gap between the two ends of an arrow (`from` and `to` are their
   * boxes). Too small a gap is widened: everything on its far side moves out by the same
   * step, so rows and columns stay aligned. `movable` says which cards may move — a plan
   * moves only its own line. The drawn sides of the arrow are not asked: an arrow without
   * saved sides takes its default ones, whichever way its cards lie.
   */
  function placeBetween(node, from, to, movable = () => true) {
    const size = nodeSize(node);
    const length = { x: size.w, y: size.h };
    const extent = { x: 'w', y: 'h' };
    const [least, most] = [{ x: 40, y: 30 }, { x: 100, y: 70 }];
    const centre = (box) => ({ x: box.x + box.w / 2, y: box.y + box.h / 2 });
    const gapOn = (axis) => {
      const [low, high] = from[axis] <= to[axis] ? [from, to] : [to, from];
      const start = low[axis] + low[extent[axis]];
      return { start, gap: high[axis] - start };
    };
    // Where there is room for the card already, else where the two are further apart.
    const room = (k) => gapOn(k).gap >= length[k] + 2 * least[k];
    const [wide, narrow] = gapOn('x').gap >= gapOn('y').gap ? ['x', 'y'] : ['y', 'x'];
    const axis = [wide, narrow].find(room) || (gapOn(wide).gap >= 0 ? wide : null);

    const spot = { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 };
    if (axis) {
      const { start, gap } = gapOn(axis);
      if (room(axis)) {
        spot[axis] = start + (gap - length[axis]) / 2;
      } else {
        const space = Math.min(most[axis], Math.max(least[axis], gap));
        const step = Math.ceil((length[axis] + 2 * space - gap) / GRID) * GRID;
        const beyond = graph.nodes.filter((n) => n !== node && movable(n)
          && centre(boxOf(n.key))[axis] > start + gap / 2);
        beyond.map((n) => [n, pos(n)]).forEach(([n, p]) => {
          n.x = p.x + (axis === 'x' ? step : 0);
          n.y = p.y + (axis === 'y' ? step : 0);
        });
        spot[axis] = start + space;
      }
    }
    node.x = snap(spot.x);
    node.y = snap(spot.y);
    // A card from another branch may still be there — step aside, across the arrow.
    const cross = axis === 'y' ? 'x' : 'y';
    const taken = () => graph.nodes.some((other) => {
      if (other === node) return false;
      const box = boxOf(other.key);
      return node.x < box.x + box.w && box.x < node.x + size.w
        && node.y < box.y + box.h && box.y < node.y + size.h;
    });
    for (let guard = 0; guard < 30 && taken(); guard += 1) node[cross] += snap(length[cross] / 2);
  }

  /** Flow editor: `A → B` becomes `A → new → B`; the new card takes a group both were in. */
  function insertStep(index, tag, value) {
    if (isReadonly()) return;
    const edge = graph.edges[index];
    const [from, to] = [boxOf(edge.from), boxOf(edge.to)];
    const node = tag === 'agent' ? newNode('agent', value, from.x, from.y)
      : tag === 'command' ? newNode('script', null, from.x, from.y, value)
        : newNode(value, null, from.x, from.y);
    render();                       // the card has to exist to be measured
    placeBetween(node, from, to);
    const group = groupOfNode(edge.from);
    if (group && group === groupOfNode(edge.to)) group.nodes.push(node.key);
    // The first half keeps what the arrow waited for. The second runs after the new step
    // succeeded — only an "always" line stays one, and never past an approval.
    const always = !edge.condition || edge.condition === 'always';
    // Both halves leave and enter through the sides the arrow used.
    graph.edges.splice(index, 1, { ...edge, to: node.key }, {
      from: node.key, to: edge.to,
      from_port: edge.from_port || null, to_port: edge.to_port || null,
      condition: always && node.kind !== 'approval' ? 'always' : 'on_success',
    });
    clearSelection();
    chainChange?.();
    render();
    select({ type: 'node', key: node.key });
    toast(`Inserted “${labelOf(node.key)}” between “${labelOf(edge.from)}” and “${labelOf(edge.to)}”`, 'ok');
    canvas.querySelector(`.fc-node[data-key="${node.key}"]`)
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  /** Planned: the flow goes between the two steps of an arrow. False — not a plan's arrow. */
  function insertIntoPlan(index, flowId) {
    const arrow = chainArrow(index);
    if (!arrow) return false;
    const { chain, source, target, index: at } = arrow;
    if (chain.steps.some((step) => step.flow_id === flowId)) {
      toast('That flow is already in this plan — each flow can appear once', 'err');
      return true;
    }
    const [from, to] = [boxOf(source.node_key), boxOf(target.node_key)];
    const node = addFlowNode(flowId, { x: from.x, y: from.y });
    render();                       // the card has to exist to be measured
    const line = new Set(chain.steps.map((step) => step.node_key));
    placeBetween(node, from, to, singleChain ? undefined : (n) => line.has(n.key));
    // What started the next flow now starts the new one. A cron or a webhook stays with
    // its flow (its time and URL must not change) — only "after the previous" moves.
    const waits = !target.trigger?.kind || target.trigger.kind === 'flow_run';
    const outcome = (waits && target.trigger?.source_outcome) || 'any';
    if (waits) {
      target.trigger = { ...target.trigger, kind: 'flow_run',
                         source_outcome: outcome === 'any' ? 'any' : 'succeeded' };
    }
    target.from_port = null;
    target.to_port = null;
    chain.steps.splice(at, 0, makeStep(node, { kind: 'flow_run', source_outcome: outcome }));
    rememberChain(chain);
    rebuildChainEdges();
    clearSelection();
    chainChange?.();
    render();
    select({ type: 'node', key: node.key });
    toast(`Inserted “${labelOf(node.key)}” between “${labelOf(source.node_key)}” and `
      + `“${labelOf(target.node_key)}” in “${chain.name}”`, 'ok');
    return true;
  }

  /**
   * A card already on the canvas dropped on an arrow goes between its two ends,
   * exactly as a palette drag does (`insertStep` / `insertIntoPlan`): the first
   * half keeps the arrow's type, the second follows the palette's rule for what
   * runs after the inserted step. The card leaves wherever it was wired in
   * before — its old flow arrows (or its old step in a plan) go, so it is wired
   * in only here. One undo takes the whole move back.
   */
  function insertNodeOnEdge(index, node) {
    if (plannedMode) insertExistingFlow(index, node);
    else insertExistingStep(index, node);
  }

  /** Flow editor: `A → B` becomes `A → node → B`, the node's own flow arrows removed. */
  function insertExistingStep(index, node) {
    const edge = graph.edges[index];
    if (!edge || isLink(edge)) return false;
    const [from, to] = [boxOf(edge.from), boxOf(edge.to)];
    const known = brokenNow();
    // Its own flow arrows go with the move (a dashed link to a note is an
    // annotation on the card, not flow through it, and stays). Memberships go
    // too: the card is placed afresh, below, like a palette drop.
    graph.edges = graph.edges.filter((e) =>
      isLink(e) || (e.from !== node.key && e.to !== node.key));
    graph.groups.forEach((g) => { g.nodes = (g.nodes || []).filter((k) => k !== node.key); });
    graph.groups = graph.groups.filter((g) => (g.nodes || []).length);
    placeBetween(node, from, to);
    const group = groupOfNode(edge.from);
    if (group && group === groupOfNode(edge.to)) group.nodes.push(node.key);
    // The first half keeps what the arrow waited for. The second runs after the
    // inserted step succeeded — only an "always" line stays one, and never past
    // an approval. (The palette insert's rule, word for word.)
    const always = !edge.condition || edge.condition === 'always';
    graph.edges.splice(graph.edges.indexOf(edge), 1, { ...edge, to: node.key }, {
      from: node.key, to: edge.to,
      from_port: edge.from_port || null, to_port: edge.to_port || null,
      condition: always && node.kind !== 'approval' ? 'always' : 'on_success',
    });
    clearSelection();
    chainChange?.();
    render();
    select({ type: 'node', key: node.key });
    toast(`Inserted “${labelOf(node.key)}” between “${labelOf(edge.from)}” and “${labelOf(edge.to)}”`, 'ok');
    warnBroken(known);
    canvas.querySelector(`.fc-node[data-key="${node.key}"]`)
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    return true;
  }

  /**
   * Planned: the flow's block goes between the two steps of an arrow. A block that
   * already is a step takes that step with it (its trigger keeps its own name,
   * inputs and switch; what starts it now is the arrow it landed on), and the line
   * it left closes ranks behind it — a plan left empty is pruned, a persisted one
   * queued for deletion on save, exactly as when its last block is deleted.
   */
  function insertExistingFlow(index, node) {
    const arrow = chainArrow(index);
    if (!arrow) return false;
    const { chain, source, target } = arrow;
    if (node.flow_id && chain.steps.some((step) =>
      step.node_key !== node.key && step.flow_id === node.flow_id)) return false;
    const [from, to] = [boxOf(source.node_key), boxOf(target.node_key)];
    // What started the next flow now starts the inserted one. A cron or a webhook
    // stays with its flow (its time and URL must not change) — only
    // "after the previous" moves. (The palette insert's rule, word for word.)
    const waits = !target.trigger?.kind || target.trigger.kind === 'flow_run';
    const outcome = (waits && target.trigger?.source_outcome) || 'any';

    const ownChain = chainOfNode(node.key);
    const ownAuto = ownChain ? isAutoChainName(ownChain) : false;
    let step = null;
    if (ownChain) {
      const ownAt = ownChain.steps.findIndex((s) => s.node_key === node.key);
      if (ownAt >= 0) step = ownChain.steps[ownAt];
      ownChain.steps.splice(ownAt, 1);
      if (ownChain !== chain && !ownChain.steps.length) {
        graph.chains = graph.chains.filter((c) => c !== ownChain);
        if (!String(ownChain.id).startsWith('new:')) removedChainIds.add(ownChain.id);
        if (lastChain?.id === ownChain.id) lastChain = null;
      } else if (ownChain !== chain && ownAuto && ownChain.steps.length) {
        ownChain.name = suggestChainName(chainStepNodes(ownChain));
      }
    }
    if (!step) step = makeStep(node, { kind: 'flow_run', source_outcome: outcome });
    step.flow_id = node.flow_id || step.flow_id;
    step.trigger = { ...(step.trigger || {}), kind: 'flow_run',
                     source_outcome: outcome, schedule: '' };
    step.from_port = null;
    step.to_port = null;
    if (waits) {
      target.trigger = { ...target.trigger, kind: 'flow_run',
                         source_outcome: outcome === 'any' ? 'any' : 'succeeded' };
      target.from_port = null;
      target.to_port = null;
    }
    chain.steps.splice(chain.steps.indexOf(target), 0, step);
    const line = new Set(chain.steps.map((s) => s.node_key));
    placeBetween(node, from, to, singleChain ? undefined : (n) => line.has(n.key));
    step.position = { x: Math.round(pos(node).x), y: Math.round(pos(node).y) };
    if (ownChain === chain && ownAuto) {
      chain.name = suggestChainName(chainStepNodes(chain));
    }
    rememberChain(chain);
    rebuildChainEdges();
    clearSelection();
    chainChange?.();
    render();
    select({ type: 'node', key: node.key });
    toast(`Inserted “${labelOf(node.key)}” between “${labelOf(source.node_key)}” and `
      + `“${labelOf(target.node_key)}” in “${chain.name}”`, 'ok');
    return true;
  }

  /** Delete everything selected: the marked edges and the marked nodes with their edges. */
  function deleteSelection() {
    if (isReadonly()) return;
    const keys = new Set(selNodes);
    const deadEdges = new Set([...selEdges].map((index) => graph.edges[index]).filter(Boolean));
    if (!keys.size && !deadEdges.size) return;
    if (plannedMode) {
      deletePlannedSelection(keys, deadEdges);
      return;
    }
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

  /**
   * Deleting flow blocks or arrows in Planned mode updates `chain.steps` directly:
   * removing an arrow splits the plan at that boundary (in single-plan mode the
   * detached tail becomes free blocks ready to reconnect), and removing a flow block
   * drops its step and prunes any plan left empty (queued for server deletion on save).
   */
  function deletePlannedSelection(keys, deadEdges) {
    // 1. Split chains at deleted arrows (only where neither endpoint is also being deleted).
    const splitPoints = new Map();   // chain.id -> sorted Set of step indexes to break before
    deadEdges.forEach((edge) => {
      if (keys.has(edge.from) || keys.has(edge.to)) return;
      const chain = edge.chain_id !== undefined
        ? graph.chains.find((c) => c.id === edge.chain_id)
        : graph.chains.find((c) => (c.steps || []).some((s, i) =>
          i > 0 && c.steps[i - 1].node_key === edge.from && s.node_key === edge.to));
      if (!chain) return;
      const idx = (chain.steps || []).findIndex((s, i) =>
        i > 0 && chain.steps[i - 1].node_key === edge.from && s.node_key === edge.to);
      if (idx > 0) {
        if (!splitPoints.has(chain.id)) splitPoints.set(chain.id, new Set());
        splitPoints.get(chain.id).add(idx);
      }
    });

    const spawned = [];
    splitPoints.forEach((breaks, chainId) => {
      const chain = graph.chains.find((c) => c.id === chainId);
      if (!chain) return;
      const points = [...breaks].sort((a, b) => a - b);
      const chunks = [];
      let start = 0;
      points.forEach((at) => {
        chunks.push(chain.steps.slice(start, at));
        start = at;
      });
      chunks.push(chain.steps.slice(start));
      chain.steps = chunks[0];
      if (chunks[0].length && isAutoChainName(chain)) {
        chain.name = suggestChainName(chainStepNodes(chain));
      }
      chunks.slice(1).forEach((chunk) => {
        if (!chunk.length) return;
        if (singleChain) {
          // Leave detached blocks on the canvas as free nodes so saving doesn't spawn
          // an unexpected extra plan row.
          chunk.forEach((step) => {
            if (step.trigger?.kind === 'flow_run') {
              step.trigger = { kind: 'flow_run', source_outcome: 'any' };
            }
          });
          toast(chunk.length === 1
            ? `Disconnected “${labelOf(chunk[0].node_key)}” — reconnect it or remove it before saving`
            : `Disconnected ${chunk.length} flows — reconnect them or remove them before saving`);
          return;
        }
        // Overview mode: keep the detached suffix as its own draft plan.
        chunk[0].trigger = chunk[0].trigger?.kind === 'cron' || chunk[0].trigger?.kind === 'webhook'
          ? chunk[0].trigger
          : { kind: 'flow_run', source_outcome: 'any' };
        const names = chunk.map((s) => labelOf(s.node_key));
        spawned.push({
          id: `new:${slug(names[0] || 'plan', 'plan')}_${Date.now()}_${spawned.length}`,
          name: names.length > 2 ? `${names[0]} + ${names.length - 1}` : names.join(' → '),
          steps: chunk,
          enabled: chain.enabled, one_copy: chain.one_copy,
          edges: [],
        });
      });
    });
    if (spawned.length) graph.chains.push(...spawned);

    // 2. Remove deleted nodes from `graph.nodes` and from every chain's `steps`.
    if (keys.size) {
      graph.nodes = graph.nodes.filter((n) => !keys.has(n.key));
      const kept = [];
      graph.chains.forEach((chain) => {
        const nextSteps = (chain.steps || []).filter((step) => !keys.has(step.node_key));
        if (!nextSteps.length) {
          if (!String(chain.id).startsWith('new:')) removedChainIds.add(chain.id);
          if (lastChain?.id === chain.id) lastChain = null;
          return;
        }
        chain.steps = nextSteps;
        if (isAutoChainName(chain)) chain.name = suggestChainName(chainStepNodes(chain));
        kept.push(chain);
      });
      graph.chains = kept;
    }

    clearSelection();
    rebuildChainEdges();
    chainChange?.();
    render();
  }

  const deleteSelected = deleteSelection;   // the name the inspector buttons use

  // ------------------------------------------------------------------ layout
  // A layered (Sugiyama-style) layout: nodes stand in columns by their depth,
  // each column ordered to keep the edges short and untwisted; the columns
  // can fold into serpentine bands matched to the pane.
  const LAYOUT_MARGIN = 40;

  /**
   * `auto`: the arrangement a drafted flow gets — positions and the sides of every arrow
   * come from `autolayoutGraph` together.
   *
   * Otherwise lay a graph out: positions from `layoutFlowGraph`, then every edge's
   * ports re-aimed at the new geometry — an edge leaves through the side its
   * start faces the target with and enters through the side the target
   * faces back, so curves run the short way round (left/right in a
   * left-to-right flow, top/bottom in a top-to-bottom one, and whatever a
   * wrapped band's drop needs). `fill` stretches the spacing (never past
   * ×2.2) so a wrapped drawing covers the pane instead of huddling in a
   * corner of it.
   */
  function layoutGraph(target = graph, { direction: dir = direction, bands = 'auto', fill = false, auto = false, organic = false } = {}) {
    const byKey = Object.fromEntries(target.nodes.map((n) => [n.key, n]));
    const measure = (key) => {
      const node = byKey[key];
      const sz = nodeSize(node);
      const lines = String(node?.label || key || '').split('\n').length;
      return { w: sz.w || NODE_W,
               h: Math.max(sz.h || NODE_H, Math.max(NODE_H, 40 + lines * 16)) };
    };
    if (auto) {
      const drawn = autolayoutGraph(target.nodes, target.edges || [], {
        groups: target.groups || [], spanOf: measure,
        paneW: stage.clientWidth || 1200, paneH: stage.clientHeight || 800 });
      target.nodes.forEach((n) => {
        n.x = snap(drawn.positions[n.key].x);
        n.y = snap(drawn.positions[n.key].y);
      });
      (target.edges || []).forEach((e, index) => Object.assign(e, drawn.ports[index]));
      if (target === graph) direction = drawn.direction;
      return target;
    }
    const placed = organic
      ? organicLayoutGraph(target.nodes, target.edges || [], {
          paneW: stage.clientWidth || 1200, paneH: stage.clientHeight || 800,
          spanOf: measure })
      : layoutFlowGraph(target.nodes, target.edges || [], {
          direction: dir, bands,
          paneAspect: (stage.clientWidth || 900) / Math.max(1, stage.clientHeight || 600),
          spanOf: (key) => {
            const { w, h } = measure(key);
            return dir === 'lr' ? { main: w, cross: h } : { main: h, cross: w };
          },
        });
    target.nodes.forEach((n) => {
      const p = placed[n.key];
      if (p) { n.x = snap(p.x); n.y = snap(p.y); }
    });
    if (fill && target.nodes.length) {
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      for (const n of target.nodes) {
        const p = readPosition(n);
        const s = nodeSize(n);
        minX = Math.min(minX, p.x); minY = Math.min(minY, p.y);
        maxX = Math.max(maxX, p.x + s.w); maxY = Math.max(maxY, p.y + s.h);
      }
      const stretch = (pane, span) => Math.min(2.2,
        Math.max(1, (pane - 2 * LAYOUT_MARGIN) / Math.max(1, span)));
      const sx = stretch(stage.clientWidth || 900, maxX - minX);
      const sy = stretch(stage.clientHeight || 600, maxY - minY);
      if (sx > 1.01 || sy > 1.01) target.nodes.forEach((n) => {
        const p = readPosition(n);
        n.x = snap(minX + (p.x - minX) * sx);
        n.y = snap(minY + (p.y - minY) * sy);
      });
    }
    for (const e of target.edges || []) {
      const from = byKey[e.from];
      const to = byKey[e.to];
      if (!from || !to || from === to) continue;
      const sides = chainSides(from, to);
      e.from_port = sides.from_port;
      e.to_port = sides.to_port;
    }
    if (!organic && target === graph) direction = dir;
    return target;
  }

  // The arrangements on offer. Autolayout keeps groups whole and steps in the
  // order they run (`flow-layout.js`). Tidy up is the organic one: flow order
  // seeded as a serpentine through the pane and relaxed like a physical
  // model, so edges cross as little as the forces manage. The two
  // flow-order layouts never wrap: one strip from the first step to the
  // last, branches in their order. Wrapped columns folds the strip into
  // serpentine bands matched to the pane and stretched across it (the
  // original auto layout, grown up).
  const LAYOUT_MODES = {
    'autolayout': { label: 'Autolayout', auto: true },
    'tidy': { label: 'Tidy up', organic: true },
    'flow-right': { label: 'Flow order (left → right)', dir: 'lr', bands: 0 },
    'flow-down': { label: 'Flow order (top → bottom)', dir: 'tb', bands: 0 },
    'wrapped': { label: 'Wrapped columns', dir: null, bands: 'auto', fill: true },
  };

  async function applyLayout(mode) {
    if (isReadonly()) return refuseEdit();
    const spec = LAYOUT_MODES[mode] || LAYOUT_MODES.wrapped;
    if (!await confirmAction(
      `Arrange the nodes with the "${spec.label}" layout? Their current positions will be replaced.`,
      'Apply layout')) return false;
    layoutGraph(graph, { auto: spec.auto, organic: spec.organic, direction: spec.dir || direction, bands: spec.bands, fill: spec.fill });
    chainChange?.();
    render();
    zoomed = false;      // after re-layouting, show the whole graph
    fitZoom();
    zoomed = true;
    toast('Graph laid out', 'ok');
    return true;
  }

  // ------------------------------------------------------------------ inspector
  function field(label, inner, hint = '') {
    return `<label class="field"><span class="lbl">${label}</span>${inner}${
      hint ? `<span class="hint">${hint}</span>` : ''}</label>`;
  }

  // Cron triggers read their own IANA zone; blank means the computer's clock.
  let zoneList = [];
  if (plannedMode) {
    api.get('/api/system/timezones')
      .then((r) => { zoneList = r.timezones || []; }).catch(() => {});
  }
  const zoneField = (id, value) => field('Timezone',
    `<input type="text" id="${id}" list="fc-zones" class="mono"
       value="${esc(value || '')}" placeholder="this computer's local time">`,
    'An IANA name, e.g. Europe/Warsaw.')
    + `<datalist id="fc-zones">${zoneList.map((z) => `<option value="${esc(z)}"></option>`).join('')}</datalist>`;

  /** A field holding several controls (no <label>: a click would jump to the first). */
  function group(label, inner, hint = '') {
    return `<div class="field"><span class="lbl">${label}</span>${inner}${
      hint ? `<span class="hint">${hint}</span>` : ''}</div>`;
  }

  /** The files of an agent step: the agent's own, and those of this step only. */
  function fileFields(node) {
    const agent = node.agent_id ? agentsById[node.agent_id] : null;
    // Only an agent with "Attachments" (capabilities.ingest) takes files at
    // all — without it the step shows no file fields (like the chat composer
    // and the agent form). Files already saved stay saved, just unsent.
    if (!agent?.capabilities?.ingest) return '';
    const remote = agent.runner_id
      ? ' <b>This agent runs on a remote machine — files are not sent there.</b>' : '';
    const agentFiles = agent && onAgentFiles
      ? group(`Files of the agent “${esc(agent.name)}”`, attachedFilesHtml(`agent:${agent.id}`),
        'Saved to the agent right away — every chat and flow step of this agent gets them.' + remote)
      : '';
    return agentFiles + group('Files for this step only', attachedFilesHtml(stepScope(node)),
      'Saved with the flow. Files are copied into <span class="mono">agent-files/</span> in the '
      + 'working directory and named in the prompt.' + (agentFiles ? '' : remote));
  }

  function wireFileFields(node) {
    const agent = node.agent_id ? agentsById[node.agent_id] : null;
    // Mirror fileFields: no file boxes exist for an agent without
    // "Attachments", and a stale inspector must not start uploads either.
    if (!agent?.capabilities?.ingest) return;
    if (agent && onAgentFiles) {
      const change = async (patch) => {
        agent.files = await onAgentFiles(agent.id, patch);
        paintFileBadges();
      };
      fileBoxes.wire(`agent:${agent.id}`, {
        list: () => agent.files || [],
        add: (refs) => change({ add: refs }),
        remove: (refs) => change({ remove: refs }),
      });
    }
    const changed = () => { chainChange?.(); paintFileBadges(); };
    fileBoxes.wire(stepScope(node), {
      list: () => node.files || [],
      add: (refs) => { node.files = [...(node.files || []), ...refs]; changed(); },
      remove: (gone) => {
        node.files = (node.files || []).filter((ref) => !gone.includes(ref));
        if (!node.files.length) delete node.files;
        changed();
      },
    });
  }

  /** The inputs a sub-flow node hands its child: one field per input the child reads. */
  function childInputs(id, node) {
    return kvEditor(id, {
      values: node.inputs, typed: true,
      keys: inputKeys(flowsById[node.flow_id]?.graph, commands),
    });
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

  /** A way from a sub-flow or a plan block to the flow it runs. */
  function openFlowButton(flowId) {
    return onOpenFlow && flowsById[flowId]
      ? `<button type="button" class="btn small ghost" data-open-flow="${esc(flowId)}"
           title="Open “${esc(flowsById[flowId].name)}” in the flow editor">Open flow →</button>`
      : '';
  }

  function wireOpenFlow() {
    inspector.querySelectorAll('[data-open-flow]').forEach((btn) => {
      btn.onclick = () => onOpenFlow(btn.dataset.openFlow);
    });
  }

  /** Redraw the inspector unless a right-click selection is holding it closed. */
  function refreshInspector() {
    if (!inspectorHeld) renderInspector();
  }

  /** What a prompt can use: the task of the run and the results of the other steps. */
  function openInsertMenu(btn, area, steps) {
    const at = { start: area.selectionStart ?? area.value.length, end: area.selectionEnd ?? area.value.length };
    const insert = (snippet) => {
      area.value = area.value.slice(0, at.start) + snippet + area.value.slice(at.end);
      area.dispatchEvent(new Event('input'));
      area.focus();
      area.setSelectionRange(at.start + snippet.length, at.start + snippet.length);
    };
    const box = btn.getBoundingClientRect();
    openMenu(box.left, box.bottom + 4, [
      { label: 'The task of the run', icon: icon('play', 13), onClick: () => insert('{{ inputs.task }}') },
      ...(steps.length ? [{ header: 'The result of a step' }] : []),
      ...steps.filter((step) => step.kind !== 'note').map((step) => ({
        label: step.label || step.key, icon: KINDS[step.kind || 'agent']?.icon || '',
        onClick: () => insert(`{{ nodes.${step.key}.output }}`),
      })),
    ]);
  }

  /** The same prompt in a large window; every keystroke lands in the field of the panel. */
  function openPromptWindow(node, area, steps) {
    modal({
      title: `Prompt — ${node.label || node.key}`,
      size: 'xl',
      body: `<div class="fc-prompt-window"><div class="row mb-8">
          <button type="button" class="btn small" id="fc-big-insert" aria-haspopup="menu">${icon('plus', 13)} Insert</button>
          <span class="tiny faint right" id="fc-big-count"></span></div>
        <textarea id="fc-big-prompt" aria-label="Prompt" placeholder="What should the agent do in this step?">${esc(area.value)}</textarea></div>`,
      actions: [{ label: 'Done', kind: 'primary' }],
      onMount: (overlay) => {
        const big = overlay.querySelector('#fc-big-prompt');
        const count = overlay.querySelector('#fc-big-count');
        const sync = () => {
          count.textContent = `${big.value.trim() ? big.value.trim().split(/\s+/).length : 0} words`;
          if (area.value === big.value) return;
          area.value = big.value;
          area.dispatchEvent(new Event('input'));
        };
        big.oninput = sync;
        overlay.querySelector('#fc-big-insert').onclick = (event) => openInsertMenu(event.currentTarget, big, steps);
        sync();
        big.focus();
        big.setSelectionRange(area.selectionStart ?? 0, area.selectionEnd ?? 0);
      },
    });
  }

  function renderInspector() {
    // A field being typed into (the textarea, the schema) is about to be replaced by
    // this very re-render — commit its value first, or the keystrokes are lost.
    commitFocusedField();
    // Flow properties occupy space only while something is selected. Closing
    // clears the selection, so later redraws keep the panel closed.
    if (!plannedMode) {
      const open = !inspectorBlocked && selectionSize() > 0;
      const opening = open && inspectorPanel.hidden;
      inspectorPanel.hidden = !open;
      host.querySelector('.fc-grid').classList.toggle('fc-no-inspector', !open);
      if (opening && selected?.type === 'node') {
        // The panel takes room from the canvas: the step it is about stays in sight.
        const card = canvas.querySelector(`.fc-node[data-key="${CSS.escape(selected.key)}"]`)?.getBoundingClientRect();
        const over = card ? card.right + 24 - stage.getBoundingClientRect().right : 0;
        if (over > 0) stage.scrollLeft += over;
      }
      if (!open) { inspector.innerHTML = ''; return; }
    }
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
          <button class="btn small ghost" id="fc-share-group">Share globally…</button>
          <button class="btn small ghost" id="fc-copy-sel">Copy</button>
          <button class="btn small danger" id="fc-del-sel">Delete selection</button>
        </div>`;
      inspector.querySelector('#fc-group-sel').onclick = () => groupSelectionInteractive();
      inspector.querySelector('#fc-save-group').onclick = () => saveSelectionAsGroup();
      inspector.querySelector('#fc-share-group').onclick = shareSelectionGlobally;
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
        click the strip of a plan to rename it or delete the line.</p>
        <p class="tiny faint">To reorder a plan, drop a flow on another one of it — the
        arrows stay, the flows change places.</p>` : `
        <h4>Nothing selected</h4>
        <p class="tiny faint">Click a node to edit its properties, or an edge to change
        the transition condition.</p>
        <p class="tiny faint">Add nodes by dragging them from the left column —
        including specific agents.</p>
        <p class="tiny faint">To reorder, drop a node on another one: the arrows and their
        conditions stay, the steps change places.</p>`}
        <p class="tiny faint">Shortcuts: <b>Delete</b> removes the selection,
        <b>Ctrl/Cmd+Z</b> undoes and <b>Ctrl/Cmd+Shift+Z</b> redoes,
        <b>Ctrl/Cmd+S</b> saves${plannedMode ? '' : ' the flow'}, <b>Ctrl+click</b> marks several nodes,
        <b>Shift+drag</b> marks a rectangle${plannedMode ? '' : ', <b>Ctrl+G</b> groups them'},
        <b>right-click</b> opens the menu of whatever is under the cursor.</p>
      </div>`;
      return;
    }

    if (selected.type === 'chain') {
      const chain = graph.chains.find((c) => c.id === selected.id);
      if (!chain) { selected = null; return renderInspector(); }
      const steps = chain.steps || [];
      const headStep = steps[0] || null;
      const headTrig = headStep?.trigger || {};
      const headKind = headTrig.kind === 'cron' || headTrig.kind === 'webhook'
        ? headTrig.kind : 'flow_run';
      inspector.innerHTML = `<h4>Plan</h4>
        ${field('Name', `<input type="text" id="fc-chain-name" value="${esc(chain.name)}">`)}
        ${field('Description', `<textarea id="fc-chain-desc" rows="2" placeholder="What this plan does">${esc(chain.description || '')}</textarea>`)}
        ${headStep ? `
        ${field('Starts on', `<select id="fc-head-kind">
          <option value="flow_run" ${headKind === 'flow_run' ? 'selected' : ''}>manual — you press Run</option>
          <option value="cron" ${headKind === 'cron' ? 'selected' : ''}>cron schedule</option>
          <option value="webhook" ${headKind === 'webhook' ? 'selected' : ''}>webhook (HTTP)</option>
        </select>`, headKind === 'webhook'
          ? 'The secret is shown once after saving.'
          : headKind === 'cron'
            ? 'Five fields: minute hour day month weekday.'
            : 'Run manually with ▶ Run, or trigger downstream arrows from the first flow.')}
        <div id="fc-head-cron" style="${headKind === 'cron' ? '' : 'display:none'}">
          ${field('Cron', `<input type="text" id="fc-head-cron-in" class="mono"
            value="${esc(headTrig.schedule || '')}" placeholder="0 3 * * *">`)}
          ${zoneField('fc-head-zone', headTrig.timezone)}
        </div>` : ''}
        <label class="row gap-8 items-center mt-6 mb-12">
          <input type="checkbox" id="fc-chain-enabled" ${chain.enabled ? 'checked' : ''} class="w-auto">
          <span class="tiny">Enabled <span class="faint">(its triggers fire)</span></span>
        </label>
        ${field('When you run the plan', `<select id="fc-chain-copy">
          <option value="">every flow works as its block says</option>
          <option value="one" ${chain.one_copy ? 'selected' : ''}>all flows share one separate copy</option>
        </select>`, chain.one_copy
          ? 'Each flow sees what the ones before it changed. The plan is one branch to merge.'
          : 'Where a flow works and whether it merges: click its block.')}
        ${chain.one_copy ? '' : planGaps(steps, flowsById).map(({ index, text }) =>
          `<p class="notice warn tiny"><b>${index + 1}. ${esc(flowsById[steps[index].flow_id]?.name || 'Flow')}:</b> ${esc(text)}</p>`).join('')}
        <p class="fc-arrow-kind">
          ${steps.length} ${steps.length === 1 ? 'flow' : 'flows'}
          ${chain.enabled ? '' : ' · <span class="fc-badge">off</span>'}
        </p>
        ${steps.map((step, index) => {
          const node = nodeForStep(step);
          const trigger = step.trigger || {};
          const kind = trigger.kind || '';
          const said = index === 0
            ? (kind === 'cron' ? `cron ${trigger.schedule || ''}`.trim()
               : kind === 'webhook' ? 'on a webhook' : 'by hand')
            : arrowLabel(step);
          return `<div class="fc-chain-step pointer" data-pick-step="${index}" title="Click to inspect — ${esc(said)}">
            <span class="fc-chain-step-n">${index + 1}</span>
            <span class="fc-chain-step-name">${
              esc((flowsById[step.flow_id] || {}).name || node?.label || '—')}</span>
            <span class="tiny faint">${esc(said)}</span>
            ${steps.length > 1 ? `<span class="fc-chain-step-move">
              <button type="button" class="btn small ghost" data-move-step="${index}" data-by="-1"
                title="Move earlier" ${index ? '' : 'disabled'}>↑</button>
              <button type="button" class="btn small ghost" data-move-step="${index}" data-by="1"
                title="Move later" ${index < steps.length - 1 ? '' : 'disabled'}>↓</button>
            </span>` : ''}
          </div>`;
        }).join('')}
        <p class="tiny faint mt-8">
          ${String(chain.id).startsWith('new:')
            ? 'Drawn here — press <b>Save</b> to store it (the triggers of its arrows are made then).'
            : 'Saved — every arrow points at a real trigger; edit one to change what starts its flow.'}
        </p>
        <div class="fc-insp-actions">
          ${String(chain.id).startsWith('new:') ? '' : `
          <button class="btn small primary" id="fc-chain-run"
            title="Run the whole line now, flow after flow">▶ Run the plan</button>`}
          <button class="btn small" id="fc-chain-rename">Rename…</button>
          ${singleChain ? '' : '<button class="btn small ghost" id="fc-chain-dup">Duplicate</button>'}
          <button class="btn small danger" id="fc-chain-del">Delete the plan</button>
        </div>`;
      const nameIn = inspector.querySelector('#fc-chain-name');
      // Typing a name updates the frame and top bar in place — keep the caret intact.
      nameIn.oninput = () => {
        chain.name = nameIn.value;
        const nameEl = canvas.querySelector(
          `.fc-chain[data-chain="${CSS.escape(chain.id)}"] .fc-chain-name`);
        if (nameEl) nameEl.textContent = chain.name;
        const barIn = host.querySelector('#fc-bar-name');
        if (barIn && document.activeElement !== barIn) barIn.value = chain.name;
        chainChange?.(nameIn);
      };
      nameIn.onchange = () => {
        chain.name = nameIn.value.trim() || chain.name;
        chainChange?.(nameIn);
        render();
        const again = inspector.querySelector('#fc-chain-name');
        if (again) {
          again.focus();
          again.setSelectionRange(again.value.length, again.value.length);
        }
      };
      const descIn = inspector.querySelector('#fc-chain-desc');
      if (descIn) {
        descIn.oninput = () => {
          chain.description = descIn.value;
          const barDesc = host.querySelector('#fc-bar-desc');
          if (barDesc && document.activeElement !== barDesc) barDesc.value = chain.description;
          chainChange?.(descIn);
        };
        descIn.onchange = () => {
          chain.description = descIn.value;
          chainChange?.(descIn);
        };
      }
      const headKindSel = inspector.querySelector('#fc-head-kind');
      const headCronIn = inspector.querySelector('#fc-head-cron-in');
      if (headKindSel && headStep) {
        headKindSel.onchange = () => {
          const next = headKindSel.value;
          headStep.trigger = {
            ...(headStep.trigger || {}),
            kind: next,
            schedule: next === 'cron' ? (headStep.trigger?.schedule || '') : '',
            source_outcome: 'any',
          };
          chainChange?.();
          drawEdges();
          renderInspector();
          if (next === 'cron') inspector.querySelector('#fc-head-cron-in')?.focus();
        };
      }
      if (headCronIn && headStep) {
        headCronIn.oninput = () => {
          headStep.trigger = { ...(headStep.trigger || {}), kind: 'cron', schedule: headCronIn.value.trim() };
          chainChange?.(headCronIn);
          drawEdges();
        };
        headCronIn.onchange = () => {
          headStep.trigger = { ...(headStep.trigger || {}), kind: 'cron', schedule: headCronIn.value.trim() };
          chainChange?.(headCronIn);
          drawEdges();
        };
      }
      const headZoneIn = inspector.querySelector('#fc-head-zone');
      if (headZoneIn && headStep) {
        const applyZone = () => {
          headStep.trigger = { ...(headStep.trigger || {}), timezone: headZoneIn.value.trim() };
          chainChange?.(headZoneIn);
        };
        headZoneIn.oninput = applyZone;
        headZoneIn.onchange = applyZone;
      }
      inspector.querySelector('#fc-chain-copy').onchange = (event) => {
        chain.one_copy = event.target.value === 'one';
        chainChange?.();
        renderInspector();
      };
      const enabledIn = inspector.querySelector('#fc-chain-enabled');
      if (enabledIn) {
        enabledIn.onchange = () => {
          chain.enabled = enabledIn.checked;
          chainChange?.();
          render();
        };
      }
      inspector.querySelectorAll('[data-pick-step]').forEach((row) => {
        row.onclick = () => {
          const idx = Number(row.dataset.pickStep);
          const step = steps[idx];
          if (!step) return;
          if (idx > 0) {
            const edgeIdx = graph.edges.findIndex(
              (e) => e.chain_id === chain.id && e.step_index === idx);
            if (edgeIdx >= 0) { select({ type: 'edge', index: edgeIdx }); return; }
          }
          const node = nodeForStep(step);
          if (node) select({ type: 'node', key: node.key });
        };
      });
      inspector.querySelectorAll('[data-move-step]').forEach((btn) => {
        btn.onclick = (event) => {
          event.stopPropagation();                       // move, do not pick the row
          const from = Number(btn.dataset.moveStep);
          applyPlanOrder(chain, moveItem(steps.map((_, i) => i), from, from + Number(btn.dataset.by)));
          chainChange?.();
          render();
        };
      });
      const runBtn = inspector.querySelector('#fc-chain-run');
      if (runBtn) runBtn.onclick = () => onRunChain?.(chain, { dirty: barDirty });
      inspector.querySelector('#fc-chain-rename').onclick = () => renameChain(chain);
      const dupBtn = inspector.querySelector('#fc-chain-dup');
      if (dupBtn) dupBtn.onclick = () => duplicateChain(chain);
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
        const head = (arrow.chain.steps || [])[0] === arrow.target;
        const targetLabel = to?.label || flowsById[arrow.target.flow_id]?.name || arrow.target.flow_id;
        const prevLabel = from?.label || flowsById[arrow.source?.flow_id]?.name || 'the previous flow';
        inspector.innerHTML = `<h4>${head ? 'Start of the plan' : 'Arrow'}</h4>
          <p class="fc-edge-desc"><b>${esc(targetLabel)}</b>
            <span class="faint">starts</span> ${head
              ? 'on what this says'
              : `when <b>${esc(prevLabel)}</b> finishes`}</p>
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
            ${zoneField('fc-arrow-zone', trigger.timezone)}
          </div>
          <div class="fc-insp-actions">
            <button class="btn small danger" id="fc-del-arrow">Delete the arrow</button>
          </div>`;
        const kindSel = inspector.querySelector('#fc-arrow-kind');
        const outcomeBox = inspector.querySelector('#fc-arrow-outcome');
        const cronBox = inspector.querySelector('#fc-arrow-cron');
        const cronIn = inspector.querySelector('#fc-arrow-cron-in');
        const apply = (next, rerender = true, typing = null) => {
          arrow.target.trigger = { ...(arrow.target.trigger || {}), ...next };
          if (next.kind) arrow.target.trigger.kind = next.kind;
          edge.condition = arrow.target.trigger.source_outcome || 'any';
          chainChange?.(typing);
          drawEdges();
          if (rerender) renderInspector();
        };
        const sync = () => {
          outcomeBox.style.display = kindSel.value === 'flow_run' ? '' : 'none';
          cronBox.style.display = kindSel.value === 'cron' ? '' : 'none';
        };
        kindSel.onchange = () => {
          sync();
          if (kindSel.value === 'cron') {
            apply({ kind: 'cron', schedule: cronIn.value.trim() }, true);
            inspector.querySelector('#fc-arrow-cron-in')?.focus();
          } else if (kindSel.value === 'webhook') {
            apply({ kind: 'webhook', schedule: '' });
          } else {
            apply({ kind: 'flow_run', source_outcome: outcome || 'any', schedule: '' });
          }
        };
        inspector.querySelector('#fc-arrow-outcome-sel').onchange = (event) => {
          apply({ kind: 'flow_run', source_outcome: event.target.value });
        };
        cronIn.oninput = () => {
          apply({ kind: 'cron', schedule: cronIn.value.trim() }, false, cronIn);
        };
        cronIn.onchange = (event) => {
          apply({ kind: 'cron', schedule: event.target.value.trim() }, false, cronIn);
        };
        const zoneIn = inspector.querySelector('#fc-arrow-zone');
        if (zoneIn) {
          const applyZone = () => apply({ kind: 'cron', timezone: zoneIn.value.trim() },
            false, zoneIn);
          zoneIn.oninput = applyZone;
          zoneIn.onchange = applyZone;
        }
        const moreBtn = document.createElement('button');
        moreBtn.className = 'btn small ghost';
        moreBtn.textContent = 'More…';
        moreBtn.onclick = () => {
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
          <button class="btn small danger mt-12" id="fc-del-link">Delete the link</button>`;
        inspector.querySelector('#fc-del-link').onclick = deleteSelected;
        return;
      }
      const decisionLabels = from?.kind === 'decision'
        ? [...new Set([...(from.cases || []).map((c) => c.label).filter(Boolean), 'default'])]
        : null;
      const custom = !decisionLabels
        && !['always', 'on_success', 'on_failure'].includes(edge.condition || 'always');
      const unknownLabel = Boolean(decisionLabels) && !decisionLabels.includes(edge.condition);
      inspector.innerHTML = `<h4>Transition</h4>
        <p class="fc-edge-desc"><b>${esc(from?.label || edge.from)}</b>
          <span class="faint">→</span> <b>${esc(to?.label || edge.to)}</b></p>
        ${field('Condition', `
          <select id="fc-cond">
            ${decisionLabels ? decisionLabels.map((l) => `
            <option value="${esc(l)}" ${edge.condition === l ? 'selected' : ''}>${l === 'default' ? 'default — when no case matches' : `case “${esc(l)}”`}</option>`).join('') : `
            <option value="always" ${!custom && edge.condition !== 'on_success' && edge.condition !== 'on_failure' ? 'selected' : ''}>always</option>
            <option value="on_success" ${edge.condition === 'on_success' ? 'selected' : ''}>if the step before is done</option>
            <option value="on_failure" ${edge.condition === 'on_failure' ? 'selected' : ''}>when the previous one failed</option>`}
            <option value="custom" ${custom || unknownLabel ? 'selected' : ''}>expression…</option>
          </select>`)}
        <div id="fc-cond-custom" style="${custom || unknownLabel ? '' : 'display:none'}">
          ${field('Expression', `<input type="text" id="fc-cond-expr" class="mono"
              value="${esc(custom || unknownLabel ? edge.condition : '')}"
              placeholder="nodes.review.output.verdict == 'changes'">`,
            'Available: <span class="mono">nodes.&lt;key&gt;.output</span>, <span class="mono">inputs.…</span>')}
        </div>
        <button class="btn small danger mt-12" id="fc-del-edge">Delete transition</button>`;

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
    if (plannedMode && node.kind === 'flow') {
      const chain = chainOfNode(node.key);
      const stepIdx = chain ? chain.steps.findIndex((s) => s.node_key === node.key) : -1;
      const step = stepIdx >= 0 ? chain.steps[stepIdx] : null;
      const trig = step?.trigger || {};
      const trigKind = trig.kind === 'cron' || trig.kind === 'webhook' ? trig.kind : 'flow_run';
      const outcome = trig.source_outcome || 'any';
      const prevStep = stepIdx > 0 ? chain.steps[stepIdx - 1] : null;
      const prevName = prevStep
        ? (flowsById[prevStep.flow_id]?.name || nodeForStep(prevStep)?.label || 'previous flow')
        : '';
      inspector.innerHTML = `<h4>Flow block</h4>
        ${field('Flow', `<select id="fc-flow-sel">
          ${node.flow_id && !flowsById[node.flow_id]
            ? `<option value="${esc(node.flow_id)}" selected>⚠ missing flow</option>` : ''}
          ${flowsList.map((f) => `<option value="${esc(f.id)}" ${node.flow_id === f.id ? 'selected' : ''}>${esc(f.name)}</option>`).join('')}
        </select>`)}
        ${chain ? `
          <p class="tiny faint mt-4 mb-8">
            Step <b>${stepIdx + 1}</b> of <a href="#" id="fc-jump-chain"><b>${esc(chain.name)}</b></a>.
          </p>
          ${stepIdx === 0 ? `
            ${field('Starts on', `<select id="fc-node-trig-kind">
              <option value="flow_run" ${trigKind === 'flow_run' ? 'selected' : ''}>manual — you press Run</option>
              <option value="cron" ${trigKind === 'cron' ? 'selected' : ''}>cron schedule</option>
              <option value="webhook" ${trigKind === 'webhook' ? 'selected' : ''}>webhook (HTTP)</option>
            </select>`)}
            <div id="fc-node-cron" style="${trigKind === 'cron' ? '' : 'display:none'}">
              ${field('Cron', `<input type="text" id="fc-node-cron-in" class="mono"
                value="${esc(trig.schedule || '')}" placeholder="0 3 * * *">`,
                'Five fields: minute hour day month weekday.')}
              ${zoneField('fc-node-zone', trig.timezone)}
            </div>
          ` : `
            <p class="tiny faint mt-0 mb-8">
              Follows <b>${esc(prevName)}</b>.
            </p>
            ${field('Trigger', `<select id="fc-node-trig-kind">
              <option value="flow_run" ${trigKind === 'flow_run' ? 'selected' : ''}>after ${esc(prevName)}</option>
              <option value="cron" ${trigKind === 'cron' ? 'selected' : ''}>on a cron</option>
              <option value="webhook" ${trigKind === 'webhook' ? 'selected' : ''}>on a webhook</option>
            </select>`)}
            <div id="fc-node-outcome" style="${trigKind === 'flow_run' ? '' : 'display:none'}">
              ${field('Waits for', `<select id="fc-node-outcome-sel">
                <option value="any" ${outcome === 'any' ? 'selected' : ''}>any finished run</option>
                <option value="succeeded" ${outcome === 'succeeded' ? 'selected' : ''}>only when it succeeded</option>
                <option value="failed" ${outcome === 'failed' ? 'selected' : ''}>only when it failed</option>
              </select>`)}
            </div>
            <div id="fc-node-cron" style="${trigKind === 'cron' ? '' : 'display:none'}">
              ${field('Cron', `<input type="text" id="fc-node-cron-in" class="mono"
                value="${esc(trig.schedule || '')}" placeholder="0 3 * * *">`,
                'Five fields: minute hour day month weekday.')}
              ${zoneField('fc-node-zone', trig.timezone)}
            </div>
          `}
        ` : `
          <p class="tiny faint mt-4 mb-8">
            Not connected to a plan yet — drag from one of this block's dots onto another
            flow to connect it (or remove it before saving).
          </p>
        `}
        ${step ? '<div id="fc-block"></div>' : ''}
        <div class="fc-insp-actions">
          ${chain && stepIdx > 0 ? '<button class="btn small ghost" id="fc-sel-in-arrow">Select arrow</button>' : ''}
          ${openFlowButton(node.flow_id)}
          <button class="btn small danger" id="fc-del-node">Delete block</button>
        </div>`;
      inspector.querySelector('#fc-flow-sel').onchange = (event) => {
        const nextId = event.target.value;
        if (!nextId || nextId === node.flow_id) return;
        if (chain && chain.steps.some((s, i) => i !== stepIdx && s.flow_id === nextId)) {
          toast('That flow is already in this plan — each flow can appear once', 'err');
          event.target.value = node.flow_id;
          return;
        }
        node.flow_id = nextId;
        node.label = flowsById[nextId]?.name || 'flow';
        if (step) {
          step.flow_id = nextId;
          // Old trigger belonged to the previous flow — clear so backend creates/binds cleanly.
          step.trigger_id = null;
          step.settings = null;          // they were about the other flow
          if (chain && isAutoChainName(chain)) chain.name = suggestChainName(chainStepNodes(chain));
        }
        rebuildChainEdges();
        chainChange?.();
        render();
      };
      if (step) {
        mountBlockSettings(inspector.querySelector('#fc-block'), {
          step, chain, flow: flowsById[node.flow_id], first: stepIdx === 0, oneCopy: chain.one_copy,
          gap: () => planGaps(chain.steps, flowsById).find((g) => g.index === stepIdx)?.text || '',
          boxes: fileBoxes, onChange: (typing) => chainChange?.(typing),
        });
      }
      const jump = inspector.querySelector('#fc-jump-chain');
      if (jump && chain) {
        jump.onclick = (event) => { event.preventDefault(); select({ type: 'chain', id: chain.id }); };
      }
      const kindSel = inspector.querySelector('#fc-node-trig-kind');
      const outcomeSel = inspector.querySelector('#fc-node-outcome-sel');
      const cronIn = inspector.querySelector('#fc-node-cron-in');
      if (kindSel && step) {
        kindSel.onchange = () => {
          const next = kindSel.value;
          step.trigger = {
            ...(step.trigger || {}),
            kind: next,
            schedule: next === 'cron' ? (step.trigger?.schedule || '') : '',
            source_outcome: next === 'flow_run' ? (step.trigger?.source_outcome || 'any') : 'any',
          };
          rebuildChainEdges();
          chainChange?.();
          drawEdges();
          renderInspector();
          if (next === 'cron') inspector.querySelector('#fc-node-cron-in')?.focus();
        };
      }
      if (outcomeSel && step) {
        outcomeSel.onchange = () => {
          step.trigger = { ...(step.trigger || {}), kind: 'flow_run', source_outcome: outcomeSel.value };
          rebuildChainEdges();
          chainChange?.();
          drawEdges();
        };
      }
      if (cronIn && step) {
        cronIn.oninput = () => {
          step.trigger = { ...(step.trigger || {}), kind: 'cron', schedule: cronIn.value.trim() };
          chainChange?.(cronIn);
          drawEdges();
        };
        cronIn.onchange = () => {
          step.trigger = { ...(step.trigger || {}), kind: 'cron', schedule: cronIn.value.trim() };
          chainChange?.(cronIn);
          drawEdges();
        };
      }
      const nodeZoneIn = inspector.querySelector('#fc-node-zone');
      if (nodeZoneIn && step) {
        const applyZone = () => {
          step.trigger = { ...(step.trigger || {}), timezone: nodeZoneIn.value.trim() };
          chainChange?.(nodeZoneIn);
        };
        nodeZoneIn.oninput = applyZone;
        nodeZoneIn.onchange = applyZone;
      }
      const selArrow = inspector.querySelector('#fc-sel-in-arrow');
      if (selArrow && chain) {
        selArrow.onclick = () => {
          const edgeIdx = graph.edges.findIndex(
            (e) => e.chain_id === chain.id && e.step_index === stepIdx);
          if (edgeIdx >= 0) select({ type: 'edge', index: edgeIdx });
        };
      }
      inspector.querySelector('#fc-del-node').onclick = deleteSelected;
      wireOpenFlow();
      return;
    }
    const incoming = graph.edges.filter((e) => e.to === node.key);
    const others = graph.nodes.filter((n) => n.key !== node.key);
    // The picked agent's capabilities — the panel grows the matching fields
    // so each of them can be overridden for this run (empty = the agent's).
    const agentCaps = (node.kind === 'agent' && node.agent_id
      && agentsById[node.agent_id] && agentsById[node.agent_id].capabilities) || {};

    // The [[KEY]] fields sit right under the prompt and follow it as it is typed.
    const stepKeys = () => {
      const agent = agentsById[node.agent_id];
      // review mode binds these three itself
      const auto = agentCaps.review ? ['DIFF', 'BASE', 'HEAD'] : [];
      // bound in the agent's own prompts (system prompt, extra context) as well
      return promptKeys([node.prompt, agent?.system_prompt, agent?.skill_prompt].join('\n'))
        .filter((key) => !auto.includes(key));
    };
    const keyFields = (keys) => (!agentCaps.input_vars ? '' : group('Variables for [[KEY]] (optional)',
      kvEditor('fc-cap-vars', {
        values: node.capabilities?.vars, keys, label: (key) => `[[${key}]]`,
      }),
      'One field per <span class="mono">[[KEY]]</span> of this prompt and of the agent\'s own. '
      + 'Values are filled in when the run starts (they may use '
      + '<span class="mono">{{ inputs.x }}</span>); the Run window can change them for one run.'));
    let shownKeys = stepKeys();

    const agentExtra = node.kind !== 'agent' ? '' : `
        ${fileFields(node)}
        ${field('Reasoning effort', effortSelect('fc-effort', nodeEffortValue(node), node.agent_id),
          nodeEffortHint(node, agentsById[node.agent_id]))}
        ${field('Works on', `<select id="fc-isolate">
          <option value="" ${node.isolate === undefined || node.isolate === null ? 'selected' : ''}>whatever the run uses</option>
          <option value="true" ${node.isolate === true ? 'selected' : ''}>its own separate copy</option>
          <option value="false" ${node.isolate === false ? 'selected' : ''}>the same copy as the run</option>
        </select>`,
          'Its own copy is joined back before the next step starts.')}
        ${field('Result as data (JSON Schema)',
          `<textarea id="fc-schema" class="mono minh-90">${esc(
            node.output_schema ? JSON.stringify(node.output_schema, null, 2) : '')}</textarea>`,
          'Makes the answer an object the next steps can read field by field.'
          + (agentCaps.output ? ' The agent’s own schema applies when this is empty.' : ''))}
        ${(() => {
          if (!agentCaps.ingest && !agentCaps.review) return '';
          const cap = (node.capabilities && typeof node.capabilities === 'object')
            ? node.capabilities : {};
          const rows = [];
          if (agentCaps.ingest) {
            const agentFolder = String((agentCaps.ingest.folder || '').trim());
            rows.push(field('Attachments folder (per run)',
              `<input type="text" id="fc-cap-folder" class="mono" value="${esc(
                cap.ingest && typeof cap.ingest === 'object' ? (cap.ingest.folder || '') : '')}"
                placeholder="${esc(agentFolder)}">`,
              'Where the files land inside the working directory — empty keeps the agent’s folder'
              + (agentFolder ? ` (<span class="mono">${esc(agentFolder)}</span>)`
                : ' (the working directory itself)')
              + '; type <span class="mono">.</span> to force the root.'));
          }
          if (agentCaps.review) {
            rows.push(field('Review base ref (per run)',
              `<input type="text" id="fc-cap-base" class="mono" value="${esc(
                cap.review && typeof cap.review === 'object' ? (cap.review.base || '') : '')}"
                placeholder="${esc(String(agentCaps.review.base || 'main'))}">`,
              'The diff <span class="mono">base..HEAD</span> computed when the run starts — '
              + 'empty keeps the agent’s base.'));
          }
          return `<div class="tiny faint mt-12 mb-2">`
            + `Capabilities of the agent — per-run overrides</div>${rows.join('')}`;
        })()}
    `;
    const kindFields = node.kind === 'agent' ? `
        ${field('Agent', `<select id="fc-agent">
          <option value="">— select —</option>
          ${scopedOptions(agents, (a) => `<option value="${a.id}" ${node.agent_id === a.id ? 'selected' : ''}>${esc(a.emoji || '')} ${esc(a.name)}${a.runner_id ? ' (remote)' : ''}</option>`)}
        </select>`, agentPrompt(agentsById[node.agent_id])
          ? ''
          : '')}
        <div class="field"><span class="lbl">Let others try it too</span>
          ${(node.rivals || []).map((id, n) => `<div class="row gap-6 mb-4"><span class="chip flex1">${esc(agentsById[id]?.emoji || '')} ${esc(agentsById[id]?.name || '⚠ missing agent')}</span>
            <button type="button" class="btn small ghost ico-only" data-rival-del="${n}" title="Remove" aria-label="Remove">${icon('x', 13)}</button></div>`).join('')}
          ${(node.rivals || []).length < 3 ? `<select id="fc-rival" aria-label="Add an agent"><option value="">+ Add an agent</option>
            ${scopedOptions(agents, (a) => `<option value="${a.id}">${esc(a.emoji || '')} ${esc(a.name)}</option>`)}</select>` : ''}
          ${node.rivals?.length ? `<span class="hint">Each works on its own copy, then you choose the best result. Those that fail the command below drop out. It costs as much as all of them together. ${helpLink('several-agents', 'How it works')}</span>` : ''}</div>
        <div class="field fc-prompt-field"><div class="fc-prompt-head"><span class="lbl">Prompt</span>
            <button type="button" class="btn tiny ghost" id="fc-insert" aria-haspopup="menu"
              title="Put the task or the result of a step into the prompt">${icon('plus', 12)} Insert</button>
            <button type="button" class="btn tiny ghost" id="fc-prompt-open" title="Write in a large window">${icon('expand', 12)} Enlarge</button></div>
          <textarea id="fc-prompt" aria-label="Prompt" placeholder="What should the agent do in this step?">${esc(node.prompt || '')}</textarea></div>
        ${(helperFeature('node_prompt') || helperFeature('node_review')) ? `<div class="row mt-2 mb-8">
          ${helperFeature('node_prompt') ? `<button type="button" class="btn small ghost" id="fc-prompt-ai">${icon('sparkles', 12)} Write with helper</button>` : ''}
          ${helperFeature('node_review') ? `<button type="button" class="btn small ghost" id="fc-prompt-review">Review prompt</button>` : ''}
        </div>` : ''}
        <div id="fc-cap-keys">${keyFields(shownKeys)}</div>
        ${field('Repeat until this command passes', `<input type="text" id="fc-until" class="mono" value="${esc(node.until || '')}"
          placeholder="e.g. npm test" spellcheck="false" autocomplete="off">`,
    node.until ? '' : 'Runs after the answer. While it fails, the agent gets its output and fixes it. Empty = one answer, no check.')}
        ${node.until ? field('At most', `<span class="row gap-8 items-center"><input type="number" id="fc-until-tries" min="1" max="20" class="w-88"
          value="${esc(String(node.until_tries || 5))}"> <span class="tiny faint">answers, then the step fails</span></span>`, '') : ''}
    ` : node.kind === 'approval' ? `
        ${field('Message', `<textarea id="fc-message" class="minh-80">${esc(node.message || '')}</textarea>`,
          'The flow waits here until you approve.')}
    ` : node.kind === 'pull_request' ? `
        ${field('Title', `<input type="text" id="fc-message" value="${esc(node.message || '')}" placeholder="From the task">`,
          'Pushes the branch of the run and opens a pull request with the task, the last answer, the checks and the cost.')}
        <label class="settings-feat-row"><input type="checkbox" id="fc-draft" ${node.draft ? 'checked' : ''}> <span>As a draft</span></label>
        <p class="tiny faint">Needs a run on a separate copy, a remote repository and <span class="mono">gh</span> logged in.
          Without <span class="mono">gh</span> the branch is pushed and the step gives a link. Put an approval before it to decide yourself.</p>
    ` : node.kind === 'script' ? (() => {
      const def = node.command_id ? commandsById[node.command_id] : null;
      const machineHint = def
        ? `Runs on: <b>${def.runner_id ? `${icon('machine', 11)} ${esc(def.runner_name || 'a remote machine')}` : 'this machine'}</b>`
          + ` · timeout ${def.timeout_s}s · the definition in the Commands tab is the source of truth.`
        : node.command_id
          ? 'The referenced command no longer exists — pick another one or detach this node.'
          : 'Runs in the folder of the run, on this computer.';
      return `
        ${field('Command from the library', `<select id="fc-cmdbase">
          <option value="" ${node.command_id ? '' : 'selected'}>The script written below</option>
          ${node.command_id && !def ? `<option value="${esc(node.command_id)}" selected>⚠ missing command</option>` : ''}
          ${scopedOptions(commands, (c) => `<option value="${c.id}" ${node.command_id === c.id ? 'selected' : ''}>${esc(c.name)}${c.runner_id ? ' (remote)' : ''}</option>`)}
        </select>`, def
          ? 'The text, the timeout and <b>the machine</b> come from the definition.'
          : '')}
        ${field('Script', def
          ? `<textarea id="fc-command" readonly class="minh-90">${esc(def.command)}</textarea>`
          : `<input type="text" id="fc-command" class="mono" value="${esc(node.command || '')}">`,
          machineHint)}
      `;
    })() : node.kind === 'subflow' ? (() => {
      const opts = `<option value="">— select —</option>`
        + scopedOptions(flowsList, (f) =>
          `<option value="${esc(f.id)}" ${node.flow_id === f.id ? 'selected' : ''}>${esc(f.name)}</option>`);
      return `
        ${field('Flow to run', `<select id="fc-subflow">${opts}</select>`,
          'The whole flow runs as one node — this node waits for its result.')}
        ${openFlowButton(node.flow_id)}
        ${group('Inputs (optional)', childInputs('fc-subflow-inputs', node),
          'Rendered into the child flow\u2019s <span class="mono">inputs</span>, e.g. '
          + '<span class="mono">{{ nodes.a.output.id }}</span>.')}
      `;
    })() : node.kind === 'foreach' ? (() => {
      const opts = `<option value="">— select —</option>`
        + scopedOptions(flowsList, (f) =>
          `<option value="${esc(f.id)}" ${node.flow_id === f.id ? 'selected' : ''}>${esc(f.name)}</option>`);
      return `
        ${field('Flow per item', `<select id="fc-foreach-flow">${opts}</select>`,
          'One child run of this flow per item — all of them share this run\u2019s working tree.')}
        ${openFlowButton(node.flow_id)}
        ${field('Items',
          `<input type="text" id="fc-foreach-items" class="mono"
            value="${esc(node.items || '')}" placeholder="{{ inputs.orders }}">`,
          'A list or an expression that produces one. Inside <b>Inputs</b>, '
          + '<span class="mono">{{ item }}</span> and <span class="mono">{{ index }}</span> are available.')}
        ${group('Inputs (optional)', childInputs('fc-foreach-inputs', node),
          'Rendered once per item — the child flow\u2019s <span class="mono">inputs</span>.')}
        ${field('Max parallel runs',
          `<input type="number" id="fc-foreach-parallel" min="1" max="10"
            value="${esc(String(node.max_parallel || 1))}">`,
          'How many child runs may be in flight at once (1–10).')}
        ${field('Most items',
          `<input type="number" id="fc-foreach-most" min="1" max="1000"
            value="${esc(String(node.max_items || 100))}">`,
          'A longer list starts nothing: the step fails and says how long it was.')}
      `;
    })() : node.kind === 'decision' ? `
        ${field('Cases', `<div class="fc-cases">${(node.cases || []).map((c, i) => `
          <div class="fc-case">
            <input type="text" class="mono fc-case-label" data-case-label="${i}"
              value="${esc(c.label || '')}" placeholder="label">
            <input type="text" class="mono fc-case-when" data-case-when="${i}"
              value="${esc(c.when || '')}" placeholder="nodes.&lt;key&gt;.output.… == …">
            <button type="button" class="btn small ghost" data-case-del="${i}" title="Remove this case">✕</button>
          </div>`).join('')}</div>
          <button type="button" class="btn small ghost" id="fc-case-add">+ Add case</button>`,
          'The first case whose expression is true wins; outgoing edges carry its '
          + '<span class="mono">label</span> as their condition (or <span class="mono">default</span> '
          + 'when nothing matches). No agent runs — this is pure routing.')}
    ` : `
        ${field('Note', `<textarea id="fc-note" class="minh-80">${esc(node.note || '')}</textarea>`,
          'Only a comment: it never runs.')}
    `;

    const more = `
      ${field('Name used in templates', `<input type="text" id="fc-key" class="mono" value="${esc(node.key)}">`,
        `Other steps read the result as <span class="mono">{{ nodes.${esc(node.key)}.output }}</span>.`)}
      ${agentExtra}
      ${node.kind !== 'note' ? field('Repeats at most', `
        <input type="number" id="fc-max-iter" min="1" max="100"
          value="${esc(node.max_iterations != null ? String(node.max_iterations) : '')}"
          placeholder="10">`, 'Only matters when the arrows make a loop.') : ''}
      ${stepNotify(node, notifyChannels)}`;
    inspector.innerHTML = `
      ${field('Name', `<span class="row gap-6"><input type="text" id="fc-label" value="${esc(node.label || '')}" class="flex1">${helperFeature('names') ? `<button type="button" class="btn small ghost ico-only" id="fc-label-ai" title="Helper: suggest a name from the prompt">${icon('sparkles', 12)}</button>` : ''}</span>`)}
      ${kindFields}
      ${incoming.length > 1 ? field('Starts', `
        <select id="fc-join">
          <option value="all" ${node.join !== 'any' ? 'selected' : ''}>when every step before it is done</option>
          <option value="any" ${node.join === 'any' ? 'selected' : ''}>as soon as one step before it is done</option>
        </select>`, '') : ''}
      ${moreOptions('More options', more, [
    nodeEffortLevel(node) && 'own effort', node.isolate === true && 'own copy', node.isolate === false && 'shared copy',
    ...stepNotifyNotes(node, notifyChannels), node.output_schema && 'result as data', node.max_iterations != null && `${node.max_iterations} repeats`])}
      <div class="fc-insp-actions">
        <button class="btn small danger" id="fc-del-node">Delete step</button>
      </div>`;
    // The fold stays as the user left it: the panel is redrawn after every change.
    const fold = inspector.querySelector('details.options');
    fold.open = moreOpen;
    fold.addEventListener('toggle', () => { if (fold.isConnected) moreOpen = fold.open; });

    const bind = (id, prop, transform = (v) => v) => {
      const el = inspector.querySelector(id);
      if (!el) return;
      el.onchange = () => {
        node[prop] = transform(el.value);
        chainChange?.();
        render();
      };
    };
    if (node.kind === 'agent') wireFileFields(node);
    bind('#fc-label', 'label');
    bind('#fc-message', 'message');
    bind('#fc-command', 'command');
    const draftBox = inspector.querySelector('#fc-draft');
    if (draftBox) draftBox.onchange = () => { node.draft = draftBox.checked; chainChange?.(); };
    const rivalSelect = inspector.querySelector('#fc-rival');
    const setRivals = (list) => {
      if (list.length) node.rivals = list; else delete node.rivals;
      if (list.length && node.isolate === false) delete node.isolate;   // each needs its own copy
      chainChange?.();
      render();
    };
    if (rivalSelect) rivalSelect.onchange = () => rivalSelect.value && setRivals([...(node.rivals || []), rivalSelect.value]);
    inspector.querySelectorAll('[data-rival-del]').forEach((btn) => {
      btn.onclick = () => setRivals(node.rivals.filter((_, n) => n !== Number(btn.dataset.rivalDel)));
    });
    bind('#fc-until', 'until', (v) => v.trim() || undefined);
    bind('#fc-until-tries', 'until_tries', (v) => Math.max(1, Math.min(20, Math.round(Number(v)) || 5)));
    bind('#fc-note', 'note');
    bind('#fc-join', 'join');
    bind('#fc-foreach-items', 'items');
    bind('#fc-foreach-parallel', 'max_parallel',
      (v) => Math.max(1, Math.min(10, Number(v) || 1)));
    bind('#fc-foreach-most', 'max_items',
      (v) => Math.max(1, Math.min(1000, Math.round(Number(v)) || 100)));
    bind('#fc-max-iter', 'max_iterations',
      (v) => (v === '' ? undefined : Math.max(1, Math.min(100, Number(v) || 10))));

    // Helper on the prompt + label (rendered only when a helper
    // provider/model is configured). Node context travels with each call.
    const helperPromptEl = inspector.querySelector('#fc-prompt');
    const nodesByKey = Object.fromEntries((graph.nodes || []).map((n) => [n.key, n]));
    const helperCtx = () => ({
      agent: agentsById[node.agent_id]?.name || '',
      label: node.label || '',
      upstream: (graph.edges || []).filter((e) => e.to === node.key)
        .map((e) => nodesByKey[e.from]?.label || e.from),
      downstream: (graph.edges || []).filter((e) => e.from === node.key)
        .map((e) => nodesByKey[e.to]?.label || e.to),
    });
    // While a helper call runs, its button spins (label swapped, original
    // restored after) so the wait reads as work, not as a dead click.
    const setHelperBtnBusy = (btn, on, label) => {
      if (!btn) return;
      if (on) {
        btn.dataset.helperOrig = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner"></span> ${label}`;
      } else {
        btn.disabled = false;
        if (btn.dataset.helperOrig) btn.innerHTML = btn.dataset.helperOrig;
      }
    };
    const writeBtn = inspector.querySelector('#fc-prompt-ai');
    if (writeBtn && helperPromptEl) writeBtn.onclick = async () => {
      const intent = helperPromptEl.value.trim();
      if (!intent) { toast('Type a few words of intent first', 'err'); return; }
      const before = helperPromptEl.value;
      helperPromptEl.focus();
      setHelperBtnBusy(writeBtn, true, 'Writing…');
      let acc = '';
      try {
        await helperStream('node_prompt', { intent, ...helperCtx() },
          (d) => { acc += d; helperPromptEl.value = acc; });
      } catch (err) {
        helperPromptEl.value = before;
        setHelperBtnBusy(writeBtn, false);
        toast(err.message || 'Helper failed', 'err');
        return;
      }
      setHelperBtnBusy(writeBtn, false);
      if (!acc.trim()) helperPromptEl.value = before;
      helperPromptEl.dispatchEvent(new Event('input', { bubbles: true }));
      helperPromptEl.dispatchEvent(new Event('change', { bubbles: true }));
    };
    const reviewBtn = inspector.querySelector('#fc-prompt-review');
    if (reviewBtn && helperPromptEl) reviewBtn.onclick = async () => {
      if (!helperPromptEl.value.trim()) { toast('Nothing to review yet', 'err'); return; }
      const wrap = document.createElement('div');
      const prog = document.createElement('div');
      prog.className = 'helper-progress';
      prog.innerHTML = '<span></span>';
      const busy = document.createElement('div');
      busy.className = 'row';
      busy.style.cssText = 'gap:8px;align-items:center;margin-bottom:8px';
      busy.innerHTML = '<span class="spinner"></span><span class="tiny faint">Helper is reviewing…</span>';
      const pre = document.createElement('pre');
      pre.className = 'helper-stream';
      pre.textContent = '…';
      wrap.append(prog, busy, pre);
      let acc = '';
      modal({
        title: 'Prompt review (helper)', wide: true, body: wrap,
        actions: [
          { label: 'Use improved prompt', kind: 'primary', onClick: () => {
              const m = acc.match(/<<IMPROVED>>([\s\S]*?)<<END>>/);
              if (!m) { toast('No improved prompt in the reply yet', 'err'); return false; }
              helperPromptEl.value = m[1].trim();
              node.prompt = m[1].trim();
              helperPromptEl.dispatchEvent(new Event('input', { bubbles: true }));
              helperPromptEl.dispatchEvent(new Event('change', { bubbles: true }));
              chainChange?.();
              toast('Improved prompt applied', 'ok');
            } },
          { label: 'Close' },
        ],
        onMount: async () => {
          try {
            await helperStream('node_review',
              { prompt: helperPromptEl.value, agent: helperCtx().agent, label: helperCtx().label },
              (d) => { acc += d; pre.textContent = acc; pre.scrollTop = pre.scrollHeight; });
          } catch (err) {
            pre.textContent = `(${err.message || 'helper failed'})`;
          }
          prog.hidden = true;
          busy.hidden = true;
        },
      });
    };
    const labelBtn = inspector.querySelector('#fc-label-ai');
    if (labelBtn) labelBtn.onclick = async () => {
      const text = [helperPromptEl?.value || node.prompt || '', helperCtx().agent]
        .filter(Boolean).join('\n');
      setHelperBtnBusy(labelBtn, true, 'Naming…');
      try {
        const res = await helperComplete('name', { text });
        const labelEl = inspector.querySelector('#fc-label');
        if (res.name && labelEl) {
          labelEl.value = res.name;
          labelEl.dispatchEvent(new Event('change', { bubbles: true }));
        }
      } catch (err) { toast(err.message || 'Helper failed', 'err'); }
      setHelperBtnBusy(labelBtn, false);
    };

    if (node.kind === 'decision') {
      if (!Array.isArray(node.cases)) node.cases = [];
      inspector.querySelectorAll('[data-case-label]').forEach((el) => {
        el.onchange = () => {
          node.cases[Number(el.dataset.caseLabel)].label = el.value.trim();
          chainChange?.();
          renderInspector();
        };
      });
      inspector.querySelectorAll('[data-case-when]').forEach((el) => {
        el.onchange = () => {
          node.cases[Number(el.dataset.caseWhen)].when = el.value.trim();
          chainChange?.();
          drawEdges();
        };
      });
      inspector.querySelectorAll('[data-case-del]').forEach((btn) => {
        btn.onclick = () => {
          node.cases.splice(Number(btn.dataset.caseDel), 1);
          chainChange?.();
          renderInspector();
        };
      });
      const addBtn = inspector.querySelector('#fc-case-add');
      if (addBtn) addBtn.onclick = () => {
        node.cases.push({ label: `case${node.cases.length + 1}`, when: 'true' });
        chainChange?.();
        renderInspector();
      };
    }

    // Sub-flow / fan-out: picking the target flow (and renaming an untouched
    // label to the flow's name, the way a Planned block does).
    const pickFlowTarget = (value) => {
      const nextId = value || null;
      node.flow_id = nextId;
      const defaultLabel = KINDS[node.kind]?.label;
      if (nextId && flowsById[nextId]
          && (!node.label || node.label === defaultLabel)) {
        node.label = flowsById[nextId].name;
      }
      chainChange?.();
      render();
    };
    wireOpenFlow();
    const subflowSel = inspector.querySelector('#fc-subflow');
    if (subflowSel) subflowSel.onchange = () => pickFlowTarget(subflowSel.value);
    const foreachSel = inspector.querySelector('#fc-foreach-flow');
    if (foreachSel) foreachSel.onchange = () => pickFlowTarget(foreachSel.value);

    // Variables and inputs, one field per name. No re-render on change: it would
    // throw the focus out of the field being tabbed to.
    const bindFields = (id, store) => wireKv(inspector, id, () => {
      try {
        store(readKv(inspector, id));
        chainChange?.();
      } catch (err) {
        toast(err.message, 'err');        // a half-typed name: the model keeps the old map
      }
    });
    bindFields('fc-subflow-inputs', (values) => { node.inputs = values; });
    bindFields('fc-foreach-inputs', (values) => { node.inputs = values; });

    // Capabilities of the picked agent: per-run overrides, stored on the node
    // (an empty field deletes the override so the agent's value applies again).
    const wireKeyFields = () => bindFields('fc-cap-vars', (values) => {
      const cap = { ...(node.capabilities || {}) };
      if (Object.keys(values).length) cap.vars = values;
      else delete cap.vars;
      node.capabilities = cap;
    });
    wireKeyFields();

    // The prompt does not re-render the panel: no card shows it, and a rebuild would
    // swallow the very click that left the field (on a [[KEY]] value, say).
    const promptEl = inspector.querySelector('#fc-prompt');
    if (promptEl) {
      const commit = () => {
        if (promptEl.value === (node.prompt || '')) return;
        node.prompt = promptEl.value;
        chainChange?.(promptEl);
        const keys = stepKeys();
        if (String(keys) === String(shownKeys)) return;
        shownKeys = keys;
        inspector.querySelector('#fc-cap-keys').innerHTML = keyFields(keys);
        wireKeyFields();
      };
      promptEl.oninput = commit;
      promptEl.onchange = commit;      // `commitFocusedField` dispatches this one
    }
    const capFolder = inspector.querySelector('#fc-cap-folder');
    if (capFolder) {
      capFolder.onchange = () => {
        const cap = { ...(node.capabilities || {}) };
        const value = capFolder.value.trim();
        if (value) cap.ingest = { folder: value };
        else delete cap.ingest;
        node.capabilities = cap;
        chainChange?.();
        render();
      };
    }
    const capBase = inspector.querySelector('#fc-cap-base');
    if (capBase) {
      capBase.onchange = () => {
        const cap = { ...(node.capabilities || {}) };
        const value = capBase.value.trim();
        if (value) cap.review = { base: value };
        else delete cap.review;
        node.capabilities = cap;
        chainChange?.();
        render();
      };
    }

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

    wireStepNotify(inspector, node, () => { chainChange?.(); render(); });

    const isolateSelect = inspector.querySelector('#fc-isolate');
    if (isolateSelect) {
      isolateSelect.onchange = () => {
        if (isolateSelect.value === '') delete node.isolate;   // inherit the run setting
        else node.isolate = isolateSelect.value === 'true';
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

    const insertBtn = inspector.querySelector('#fc-insert');
    if (insertBtn) {
      const area = inspector.querySelector('#fc-prompt');
      insertBtn.onclick = () => openInsertMenu(insertBtn, area, others);
      inspector.querySelector('#fc-prompt-open').onclick = () => openPromptWindow(node, area, others);
    }
    inspector.querySelector('#fc-del-node').onclick = deleteSelected;
  }

  /** Read-only inspector: values stay visible, every control goes disabled. */
  function lockInspector() {
    if (!inspector.querySelector('[data-readonly-notice]')) {
      inspector.insertAdjacentHTML('afterbegin',
        '<div class="notice warn mb-12" data-readonly-notice>🔒 Read-only — unlock this flow to edit its steps.</div>');
    }
    inspector.querySelectorAll('input, select, textarea, button').forEach((el) => {
      if (!el.matches('[data-open-flow]')) el.disabled = true;
    });
  }
  const renderInspectorView = renderInspector;
  renderInspector = () => { renderInspectorView(); if (isReadonly()) lockInspector(); };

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
    const mod = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    // Undo / redo. A text field keeps its own; a checkbox or a select has none.
    const takesText = Boolean(active?.isContentEditable || active?.matches?.(
      'textarea, input:not([type="checkbox"]):not([type="radio"]):not([type="button"])'));
    if (mod && (key === 'z' || (key === 'y' && event.ctrlKey)) && !takesText) {
      if (document.querySelector('#modal-root .overlay')) return;
      event.preventDefault();
      travel(key === 'y' || event.shiftKey ? 1 : -1);
      return;
    }
    if (typing) {
      // Ctrl+S while typing: the field is about to be replaced — hand its value to
      // the model first, so the save (and Delete) sees what is on the screen.
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        commitFocusedField();
      }
      return;
    }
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
    else layoutGraph(target, { bands: 'auto', fill: true });
  };
  ensurePositions();
  renderTemplateList();
  if (plannedMode) loadChains(chainList);
  render();
  resetHistory({ saved: true });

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
      record(null);        // the whole replacement is one step to undo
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
      const placedByChainFlow = new Map();
      const placedByFlow = new Map();
      graph.chains.forEach((chain) => {
        (chain.steps || []).forEach((step) => {
          const node = nodeForStep(step);
          if (node) {
            placedByChainFlow.set(`${chain.id}:${step.flow_id}`, { x: node.x, y: node.y });
            placedByFlow.set(step.flow_id, { x: node.x, y: node.y });
          }
        });
      });
      loadChains(list);
      graph.chains.forEach((chain) => {
        (chain.steps || []).forEach((step) => {
          // Prefer coordinates persisted by the server; fall back to where the node
          // was just drawn if the step came back without a position.
          if (storedPosition(step.position)) return;
          const node = nodeForStep(step);
          const at = placedByChainFlow.get(`${chain.id}:${step.flow_id}`)
            || placedByFlow.get(step.flow_id);
          if (node && at) { node.x = at.x; node.y = at.y; }
        });
      });
      rebuildChainEdges();
      zoomed = false;      // a fresh drawing → fit the view again
      render();
      resetHistory({ saved: true });
    },
    /** Stored chain ids removed or merged on the canvas (pending server deletion). */
    getRemovedChainIds: () => [...removedChainIds],
    clearRemovedChainIds: () => { removedChainIds.clear(); },
    /** One line by id (the view's list uses it to jump to the canvas). */
    getChain: (id) => graph.chains.find((c) => String(c.id) === String(id)) || null,
    /** The frames as the canvas draws them (the walk reads it back). */
    chainsHtml,
    /** Pick a line on the canvas — the inspector opens on it. */
    selectChain: (id) => select({ type: 'chain', id }),
    /** Centre and pulse a node by key (or agent_id) — the run-preview double-click target. */
    highlightNode,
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
    layout: applyLayout,
    // No Properties panel at all (the flow's "hide properties" choice): the
    // selection still works, the panel just never opens.
    setInspectorBlocked: (blocked) => { inspectorBlocked = !!blocked; renderInspector(); },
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
      clearNodeHighlight();
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('pointerdown', holdPointer, true);
      window.removeEventListener('pointerup', releasePointer, true);
      window.removeEventListener('pointercancel', releasePointer, true);
      window.removeEventListener('blur', releasePointer);
      closeMenu();
    },
  };
}
