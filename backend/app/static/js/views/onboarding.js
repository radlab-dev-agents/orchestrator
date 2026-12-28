import { api } from '../api.js';
import { esc, icon, toast } from '../ui.js';

// --------------------------------------------------------------------------- //
//  Onboarding wizard — the first-run tour of the whole app.
//
//  Launched on boot when the wizard has not been completed yet (the state
//  lives in the database, AppSetting "onboarding"). Each step is one card:
//  an illustration, a short headline, a few key points and a real "open the
//  view" button, so the tour stays interactive instead of a wall of text.
//  Keyboard: ←/→ (or Enter) move between cards, Esc skips.
// --------------------------------------------------------------------------- //

// Inline illustrations — simple stroke mockups of each area, drawn in the
// app's own icon language so the wizard looks like part of the app.
const ILLUS = {
  welcome: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="14" y="22" width="192" height="106" rx="8" class="onb-ill-frame"/>
    <circle cx="38" cy="44" r="3.5" class="onb-ill-dot"/><circle cx="52" cy="44" r="3.5" class="onb-ill-dot"/><circle cx="66" cy="44" r="3.5" class="onb-ill-dot"/>
    <rect x="30" y="60" width="70" height="10" rx="5" class="onb-ill-bar onb-ill-strong"/>
    <rect x="30" y="78" width="110" height="7" rx="3.5" class="onb-ill-bar"/>
    <rect x="30" y="92" width="92" height="7" rx="3.5" class="onb-ill-bar"/>
    <rect x="118" y="58" width="76" height="40" rx="7" class="onb-ill-panel"/>
    <circle cx="132" cy="74" r="7" class="onb-ill-node"/><circle cx="168" cy="92" r="7" class="onb-ill-node"/>
    <path d="M139 77c8 4 8 10 0 15" class="onb-ill-edge"/>
    <path d="M146 74l-13-4" class="onb-ill-edge"/>
  </svg>`,
  projects: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <path d="M30 40a8 8 0 0 1 8-8h28l10 10h72a8 8 0 0 1 8 8v64a8 8 0 0 1-8 8H38a8 8 0 0 1-8-8z" class="onb-ill-frame"/>
    <path d="M52 26v14h52" class="onb-ill-edge"/>
    <rect x="46" y="56" width="46" height="30" rx="6" class="onb-ill-panel"/>
    <rect x="100" y="56" width="46" height="30" rx="6" class="onb-ill-panel"/>
    <rect x="46" y="98" width="46" height="30" rx="6" class="onb-ill-panel"/>
    <rect x="100" y="98" width="46" height="30" rx="6" class="onb-ill-panel"/>
    <circle cx="61" cy="71" r="4" class="onb-ill-node"/><circle cx="115" cy="71" r="4" class="onb-ill-node"/>
    <circle cx="61" cy="113" r="4" class="onb-ill-node"/><circle cx="115" cy="113" r="4" class="onb-ill-node"/>
  </svg>`,
  agents: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="24" y="26" width="80" height="98" rx="8" class="onb-ill-frame"/>
    <circle cx="64" cy="52" r="12" class="onb-ill-node"/>
    <rect x="44" y="72" width="40" height="7" rx="3.5" class="onb-ill-bar onb-ill-strong"/>
    <rect x="44" y="86" width="40" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="44" y="98" width="30" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="116" y="40" width="80" height="52" rx="8" class="onb-ill-panel"/>
    <rect x="128" y="54" width="56" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="128" y="68" width="44" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="116" y="104" width="80" height="20" rx="7" class="onb-ill-panel onb-ill-accent"/>
    <path d="M104 70h12M156 70h10" class="onb-ill-edge"/>
  </svg>`,
  sessions: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="24" y="24" width="172" height="102" rx="8" class="onb-ill-frame"/>
    <path d="M44 60c14-8 26-8 40 0 14-8 26-8 40 0" class="onb-ill-edge"/>
    <path d="M44 78c14-8 26-8 40 0 14-8 26-8 40 0" class="onb-ill-edge" opacity=".55"/>
    <path d="M44 96c14-8 26-8 40 0 14-8 26-8 40 0" class="onb-ill-edge" opacity=".35"/>
    <circle cx="160" cy="44" r="10" class="onb-ill-node onb-ill-accent"/>
    <path d="M152 44l6 6 10-12" class="onb-ill-check"/>
  </svg>`,
  flows: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="24" y="24" width="172" height="102" rx="8" class="onb-ill-frame"/>
    <circle cx="52" cy="62" r="13" class="onb-ill-node"/>
    <circle cx="168" cy="62" r="13" class="onb-ill-node"/>
    <polygon points="110,42 130,62 110,82 90,62" class="onb-ill-decision"/>
    <path d="M65 62h33M135 62h20M90 72v22M137 84c8 10 8 18 0 28" class="onb-ill-edge"/>
    <path d="M128 80l7 6" class="onb-ill-arrow"/>
  </svg>`,
  runs: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="24" y="24" width="172" height="102" rx="8" class="onb-ill-frame"/>
    <path d="M44 100l24-30 22 18 20-40 24 52" class="onb-ill-line"/>
    <circle cx="44" cy="100" r="5" class="onb-ill-dot"/><circle cx="68" cy="70" r="5" class="onb-ill-dot onb-ill-accent"/>
    <circle cx="90" cy="88" r="5" class="onb-ill-dot onb-ill-accent"/><circle cx="110" cy="48" r="5" class="onb-ill-dot onb-ill-accent"/>
    <circle cx="134" cy="98" r="5" class="onb-ill-dot onb-ill-accent"/>
    <rect x="156" y="52" width="30" height="20" rx="6" class="onb-ill-panel"/>
  </svg>`,
  machines: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="26" y="34" width="76" height="56" rx="7" class="onb-ill-frame"/>
    <path d="M54 98v10M80 98v10M46 108h36" class="onb-ill-edge"/>
    <rect x="36" y="48" width="56" height="8" rx="4" class="onb-ill-bar onb-ill-strong"/>
    <rect x="36" y="64" width="40" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="116" y="26" width="76" height="56" rx="7" class="onb-ill-frame"/>
    <path d="M144 88v10M170 88v10M136 98h36" class="onb-ill-edge"/>
    <rect x="126" y="40" width="56" height="8" rx="4" class="onb-ill-bar onb-ill-strong"/>
    <rect x="126" y="56" width="40" height="6" rx="3" class="onb-ill-bar"/>
    <path d="M102 62h12M102 40c-6-8-6-20 0-28M114 40c6-8 6-20 0-28" class="onb-ill-edge" opacity=".6"/>
  </svg>`,
  envs: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <path d="M40 46a12 12 0 0 1 24 0" class="onb-ill-edge"/>
    <rect x="34" y="46" width="46" height="44" rx="7" class="onb-ill-frame"/>
    <circle cx="57" cy="34" r="4" class="onb-ill-dot"/>
    <rect x="138" y="28" width="56" height="86" rx="7" class="onb-ill-panel"/>
    <circle cx="146" cy="48" r="4" class="onb-ill-dot"/>
    <rect x="154" y="45" width="32" height="6" rx="3" class="onb-ill-bar"/>
    <circle cx="146" cy="68" r="4" class="onb-ill-dot"/>
    <rect x="154" y="65" width="28" height="6" rx="3" class="onb-ill-bar"/>
    <circle cx="146" cy="88" r="4" class="onb-ill-dot"/>
    <rect x="154" y="85" width="30" height="6" rx="3" class="onb-ill-bar"/>
    <path d="M84 68h40" class="onb-ill-edge"/>
  </svg>`,
  commands: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="26" y="30" width="92" height="90" rx="8" class="onb-ill-frame"/>
    <polyline points="44,58 62,46 80,58" class="onb-ill-edge"/>
    <polyline points="44,74 62,62 80,74" class="onb-ill-edge"/>
    <polyline points="44,90 62,78 80,90" class="onb-ill-edge"/>
    <rect x="128" y="44" width="66" height="18" rx="6" class="onb-ill-panel"/>
    <rect x="128" y="70" width="66" height="18" rx="6" class="onb-ill-panel"/>
    <rect x="128" y="96" width="48" height="18" rx="6" class="onb-ill-panel"/>
    <path d="M120 53h8M120 79h8M120 105h8" class="onb-ill-edge"/>
  </svg>`,
  prompts: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <path d="M70 24h70a6 6 0 0 1 6 6v86a6 6 0 0 1-6 6H70z" class="onb-ill-frame"/>
    <polyline points="86,48 106,68 86,88" class="onb-ill-edge"/>
    <line x1="114" y1="68" x2="138" y2="68" class="onb-ill-edge"/>
    <line x1="114" y1="84" x2="132" y2="84" class="onb-ill-edge"/>
    <line x1="114" y1="100" x2="130" y2="100" class="onb-ill-edge"/>
    <rect x="150" y="52" width="46" height="40" rx="7" class="onb-ill-panel"/>
    <path d="M150 72l-12-12M150 92l-12-12" class="onb-ill-edge"/>
    <polyline points="124,46 134,56" class="onb-ill-check"/>
  </svg>`,
  groups: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="118" y="26" width="80" height="98" rx="8" class="onb-ill-panel onb-ill-dashed"/>
    <rect x="30" y="44" width="42" height="34" rx="6" class="onb-ill-node-box"/>
    <rect x="30" y="84" width="42" height="34" rx="6" class="onb-ill-node-box"/>
    <rect x="78" y="54" width="42" height="34" rx="6" class="onb-ill-node-box"/>
    <path d="M72 58h44M72 98h44M51 78v-18M99 71v18" class="onb-ill-edge"/>
  </svg>`,
  providers: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <circle cx="60" cy="75" r="24" class="onb-ill-frame"/>
    <path d="M60 51v48M36 75h48M42 57l36 36M78 57l-36 36" class="onb-ill-edge"/>
    <circle cx="158" cy="75" r="14" class="onb-ill-node onb-ill-accent"/>
    <path d="M144 75h14M84 75h30" class="onb-ill-edge"/>
    <rect x="150" y="100" width="40" height="10" rx="5" class="onb-ill-bar"/>
  </svg>`,
  tags: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <path d="M44 40h52l40 40-52 52-40-40z" class="onb-ill-frame"/>
    <circle cx="66" cy="62" r="7" class="onb-ill-chip onb-ill-c1"/>
    <circle cx="96" cy="62" r="7" class="onb-ill-chip onb-ill-c2"/>
    <circle cx="66" cy="92" r="7" class="onb-ill-chip onb-ill-c3"/>
    <rect x="128" y="40" width="56" height="18" rx="9" class="onb-ill-panel onb-ill-accent"/>
    <rect x="128" y="68" width="44" height="18" rx="9" class="onb-ill-panel"/>
    <rect x="128" y="96" width="50" height="18" rx="9" class="onb-ill-panel"/>
  </svg>`,
  backup: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <path d="M110 30v44" class="onb-ill-edge"/>
    <polyline points="84 58 110 84 136 58" class="onb-ill-edge"/>
    <path d="M54 106v16a6 6 0 0 0 6 6h92a6 6 0 0 0 6-6v-16" class="onb-ill-frame"/>
    <rect x="150" y="30" width="42" height="44" rx="7" class="onb-ill-panel"/>
    <path d="M171 44v16M165 52h12" class="onb-ill-edge"/>
  </svg>`,
  tips: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <rect x="40" y="30" width="140" height="86" rx="8" class="onb-ill-frame"/>
    <rect x="56" y="48" width="44" height="14" rx="4" class="onb-ill-panel"/>
    <rect x="56" y="70" width="60" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="56" y="84" width="52" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="56" y="98" width="40" height="6" rx="3" class="onb-ill-bar"/>
    <rect x="120" y="48" width="44" height="42" rx="6" class="onb-ill-panel"/>
    <circle cx="142" cy="68" r="8" class="onb-ill-node"/>
    <path d="M138 72l8 8M150 72l-8 8" class="onb-ill-check"/>
  </svg>`,
  done: `<svg viewBox="0 0 220 150" class="onb-illus-svg">
    <circle cx="110" cy="75" r="34" class="onb-ill-frame onb-ill-accent"/>
    <polyline points="94,75 106,87 128,63" class="onb-ill-check"/>
    <path d="M110 30v12M110 118v12M30 75h12M168 75h12M52 45l9 9M159 101l9 9M168 45l-9 9M61 101l-9 9" class="onb-ill-edge"/>
  </svg>`,
};

// Every step of the tour. `points` stay short (scannable), `cta` opens the
// real view so the wizard is interactive rather than a wall of text.
const STEPS = [
  {
    id: 'welcome', icon: 'sparkles', illustration: ILLUS.welcome,
    title: 'Welcome to Syqenza',
    subtitle: 'Your orchestrator for agents, chats and flows — a quick tour of everything.',
    points: [
      'Agents run tasks with a prompt, a model and a machine.',
      'Chat with them in Sessions, or automate them in Flows.',
      'This tour takes you through the whole app — skip it anytime.',
    ],
    cta: { label: 'Start the tour', route: null, primary: true, action: 'next' },
  },
  {
    id: 'projects', icon: 'folder', illustration: ILLUS.projects,
    title: 'Projects — your workspaces',
    subtitle: 'Everything lives under a project: a repository and its agents.',
    points: [
      'A project groups agents, flows and sessions that belong together.',
      'The context switcher in the top bar jumps between projects and Global.',
      'Create one from the Projects page — agents attach to it by choice.',
    ],
    cta: { label: 'Open Projects', route: '#/projects' },
  },
  {
    id: 'agents', icon: 'agent', illustration: ILLUS.agents,
    title: 'Agents — the heart of the app',
    subtitle: 'An agent is a prompt, a model, limits, a machine and an environment.',
    points: [
      'Chats and flow nodes both run agents.',
      'Limits cap turns, budget and concurrency; the machine decides where it runs.',
      'Tags and descriptions keep a growing team organized.',
    ],
    cta: { label: 'Open Agents', route: '#/agents' },
  },
  {
    id: 'sessions', icon: 'chat', illustration: ILLUS.sessions,
    title: 'Sessions — chat with your agents',
    subtitle: 'Every conversation with an agent is a session you can return to.',
    points: [
      'Full transcripts with search, tags and filters.',
      'The list is resizable — drag its right edge to widen it.',
      'Pick several sessions to delete them in one go.',
    ],
    cta: { label: 'Open Sessions', route: '#/sessions' },
  },
  {
    id: 'flows', icon: 'flow', illustration: ILLUS.flows,
    title: 'Flows — visual automation',
    subtitle: 'Compose agents and commands on a canvas and let triggers run them.',
    points: [
      'Nodes are agents or commands; edges define the order of steps.',
      'Triggers start a flow on a cron schedule or a webhook.',
      'Chains let one flow call another — sub-flows included.',
    ],
    cta: { label: 'Open Flows', route: '#/flows' },
    demo: 'flow',
  },
  {
    id: 'runs', icon: 'runs', illustration: ILLUS.runs,
    title: 'Runs — execution history',
    subtitle: 'Watch flow runs execute, step by step, and inspect their output.',
    points: [
      'Every flow execution is a run with its own timeline and logs.',
      'The Planned view shows what is queued and what is waiting.',
      'Failed steps show their error inline — no digging through files.',
    ],
    cta: { label: 'Open Runs', route: '#/runs' },
  },
  {
    id: 'machines', icon: 'machine', illustration: ILLUS.machines,
    title: 'Machines — where agents work',
    subtitle: 'Runners execute agents, locally or on remote workers.',
    points: [
      'A machine holds a secret hash — it runs work without exposing secrets.',
      'Each machine has its own concurrency limit.',
      'Add remote workers the same way as the local machine.',
    ],
    cta: { label: 'Open Machines', route: '#/machines' },
  },
  {
    id: 'envs', icon: 'env', illustration: ILLUS.envs,
    title: 'Environments — variables and secrets',
    subtitle: 'Env sets give agents the variables they need at runtime.',
    points: [
      'Attach an env set to an agent or a flow run.',
      'Secret values stay in the database; exports carry keys by default.',
      'Variable names are validated so bad names fail early.',
    ],
    cta: { label: 'Open Environments', route: '#/envs' },
  },
  {
    id: 'commands', icon: 'script', illustration: ILLUS.commands,
    title: 'Commands — reusable scripts',
    subtitle: 'A library of commands flows can call as nodes.',
    points: [
      'A command is a shell command with a description and flags.',
      'Flow nodes reference commands by name.',
      'The library is global — every project can use it.',
    ],
    cta: { label: 'Open Commands', route: '#/commands' },
  },
  {
    id: 'prompts', icon: 'prompt', illustration: ILLUS.prompts,
    title: 'Prompts — the drafting library',
    subtitle: 'Reusable prompt templates for building flows quickly.',
    points: [
      'Prompt templates live globally or per project.',
      'Use them as starting points when drafting flow nodes.',
      'Edit a prompt and every new flow using it picks it up.',
    ],
    cta: { label: 'Open Prompts', route: '#/prompts' },
  },
  {
    id: 'groups', icon: 'grid', illustration: ILLUS.groups,
    title: 'Groups — reusable flow pieces',
    subtitle: 'Group templates bundle nodes and edges into one reusable block.',
    points: [
      'Drop a group into a flow to insert a whole sub-graph at once.',
      'Groups can be global or scoped to a project.',
      'Edit a group and flows using it keep working.',
    ],
    cta: { label: 'Open Groups', route: '#/groups' },
  },
  {
    id: 'providers', icon: 'brain', illustration: ILLUS.providers,
    title: 'Providers — LLM endpoints',
    subtitle: 'Model providers back provider chats and the optional helper model.',
    points: [
      'Ollama for local models, OpenAI-compatible endpoints for the cloud.',
      'Provider chats talk to a model directly — no agent in between.',
      'The helper model in Settings can rewrite, explain and draft for you.',
    ],
    cta: { label: 'Open Providers', route: '#/providers' },
  },
  {
    id: 'tags', icon: 'pin', illustration: ILLUS.tags,
    title: 'Tags — organize everything',
    subtitle: 'Colored labels on projects, agents, machines, flows and more.',
    points: [
      'Tag any definition from its form; lists show the tags inline.',
      'Filter lists by tag to find things fast.',
      'Tags are part of the backup — they travel with their entities.',
    ],
    cta: { label: 'Open Agents', route: '#/agents' },
  },
  {
    id: 'backup', icon: 'backup', illustration: ILLUS.backup,
    title: 'Backup — take the app with you',
    subtitle: 'Export the whole configuration as one JSON file and import it elsewhere.',
    points: [
      'Projects, agents, machines, environments, flows, tags and settings.',
      'Import merges by id and name — nothing gets duplicated.',
      'History (chats, runs) stays in the database by design.',
    ],
    cta: { label: 'Open Backup', route: '#/backup' },
  },
  {
    id: 'tips', icon: 'info', illustration: ILLUS.tips,
    title: 'Tips — navigation and shortcuts',
    subtitle: 'A few things worth knowing that make the app faster.',
    points: [
      'Ctrl+B collapses the sidebar; Esc closes menus and the wizard.',
      'The theme toggle in the top bar follows your system by default.',
      'The Help view holds recipes; Settings holds every preference.',
    ],
    cta: { label: 'Open Help', route: '#/howto' },
    demo: 'keys',
  },
  {
    id: 'done', icon: 'check', illustration: ILLUS.done,
    title: 'You are all set',
    subtitle: 'The tour is finished — the app is ready to use.',
    points: [
      'The wizard will not launch again automatically.',
      'Replay it anytime from Settings → Onboarding.',
      'Everything you saw is live right now — go ahead and explore.',
    ],
    cta: { label: 'Go to Agents', route: '#/agents', primary: true, action: 'finish' },
  },
];

// --- state API (database-backed, via AppSetting "onboarding") -----------------

export async function getOnboardingCompleted() {
  try {
    const res = await api.get('/api/system/onboarding');
    return !!res?.completed;
  } catch {
    return false;
  }
}

export async function setOnboardingCompleted(completed) {
  return api.patch('/api/system/onboarding', { completed });
}

// --- interactive demos --------------------------------------------------------

// A tiny clickable flow graph on the Flows card: pick a node to see what it
// would be in a real flow.
function flowDemoHtml() {
  return `<div class="onb-demo" id="onb-flow-demo">
    <svg viewBox="0 0 300 96" class="onb-demo-svg" role="group" aria-label="Example flow">
      <circle cx="48" cy="48" r="22" class="onb-demo-node" data-demo-node="agent" role="button" tabindex="0"/>
      <text x="48" y="53" text-anchor="middle" class="onb-demo-label">Agent</text>
      <circle cx="150" cy="48" r="22" class="onb-demo-node" data-demo-node="script" role="button" tabindex="0"/>
      <text x="150" y="53" text-anchor="middle" class="onb-demo-label">Command</text>
      <polygon points="238,30 258,48 238,66" class="onb-demo-node" data-demo-node="decision" role="button" tabindex="0"/>
      <text x="242" y="53" text-anchor="middle" class="onb-demo-label">Check</text>
      <path d="M70 48h66M172 48h40" class="onb-demo-edge"/>
      <path d="M134 44l12 4-12 4" class="onb-demo-arrow"/>
      <path d="M210 60c10 8 10 20 0 28" class="onb-demo-edge"/>
    </svg>
    <p class="onb-demo-caption" id="onb-flow-caption">Click a node to see what it does in a flow.</p>
  </div>`;
}

const FLOW_NODE_INFO = {
  agent: { title: 'Agent node', text: 'Runs an agent: its prompt, model and limits decide what the step does.' },
  script: { title: 'Command node', text: 'Runs a command from the library — a shell script with its arguments.' },
  decision: { title: 'Decision node', text: 'Branches the flow: one path when the check passes, another when it fails.' },
};

function wireFlowDemo(root) {
  const demo = root.querySelector('#onb-flow-demo');
  if (!demo) return;
  const caption = demo.querySelector('#onb-flow-caption');
  const activate = (kind) => {
    demo.querySelectorAll('[data-demo-node]').forEach((el) => {
      el.classList.toggle('is-on', el.dataset.demoNode === kind);
    });
    const info = FLOW_NODE_INFO[kind];
    caption.innerHTML = `<b>${info.title}</b> — ${info.text}`;
  };
  demo.querySelectorAll('[data-demo-node]').forEach((el) => {
    const go = () => activate(el.dataset.demoNode);
    el.addEventListener('click', go);
    el.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); go(); }
    });
  });
}

// Clickable shortcut chips on the Tips card.
const SHORTCUTS = [
  ['Ctrl + B', 'Collapse / expand the sidebar'],
  ['Esc', 'Close menus, dialogs and this wizard'],
  ['← / →', 'Move between wizard cards'],
  ['Enter', 'Go to the next card'],
];

function keysDemoHtml() {
  return `<div class="onb-demo onb-keys" id="onb-keys-demo">
    ${SHORTCUTS.map(([key, desc]) => `
      <button type="button" class="onb-key-chip" data-key-desc="${esc(desc)}">
        <kbd>${esc(key)}</kbd><span>${esc(desc)}</span>
      </button>`).join('')}
  </div>`;
}

function wireKeysDemo(root) {
  const demo = root.querySelector('#onb-keys-demo');
  if (!demo) return;
  demo.querySelectorAll('.onb-key-chip').forEach((chip) => {
    chip.addEventListener('click', () => {
      demo.querySelectorAll('.onb-key-chip').forEach((c) => c.classList.remove('is-on'));
      chip.classList.add('is-on');
    });
  });
}

// --- the wizard --------------------------------------------------------------

export function launchOnboarding() {
  if (document.getElementById('onb-overlay')) return;   // never twice at once

  let index = 0;
  let closing = false;

  const overlay = document.createElement('div');
  overlay.className = 'onb-overlay';
  overlay.id = 'onb-overlay';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-label', 'Onboarding tour');

  overlay.innerHTML = `
    <div class="onb-card">
      <header class="onb-head">
        <div class="onb-progress" aria-hidden="true"><div class="onb-progress-bar"></div></div>
        <div class="onb-head-row">
          <span class="onb-step" id="onb-step-label">1 / ${STEPS.length}</span>
          <button type="button" class="onb-skip" id="onb-skip">Skip tour</button>
        </div>
      </header>
      <div class="onb-body" id="onb-body"></div>
      <footer class="onb-foot">
        <button type="button" class="btn ghost" id="onb-back">← Back</button>
        <button type="button" class="btn primary" id="onb-next">Next →</button>
      </footer>
    </div>`;

  const bodyEl = overlay.querySelector('#onb-body');
  const backBtn = overlay.querySelector('#onb-back');
  const nextBtn = overlay.querySelector('#onb-next');
  const skipBtn = overlay.querySelector('#onb-skip');
  const stepLabel = overlay.querySelector('#onb-step-label');
  const progressBar = overlay.querySelector('.onb-progress-bar');

  const close = async (marked) => {
    if (closing) return;
    closing = true;
    if (marked) {
      try { await setOnboardingCompleted(true); } catch { /* offline: close anyway */ }
    }
    overlay.classList.add('is-leaving');
    document.removeEventListener('keydown', onKey);
    document.body.classList.remove('onb-lock');
    setTimeout(() => overlay.remove(), 220);
  };

  const ctaButton = (step, label, cls) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `btn ${cls || ''}`;
    btn.textContent = label;
    btn.addEventListener('click', () => {
      if (step.cta.action === 'finish') { close(true); return; }
      if (step.cta.action === 'next') { go(1); return; }
      if (step.cta.route) {
        toast('Off you go — the tour stays in Settings → Onboarding if you want it again.', 'ok');
        close(true);
        location.hash = step.cta.route;
      }
    });
    return btn;
  };

  function render() {
    const step = STEPS[index];
    stepLabel.textContent = `${index + 1} / ${STEPS.length}`;
    progressBar.style.width = `${((index + 1) / STEPS.length) * 100}%`;

    bodyEl.className = 'onb-body is-entering';
    bodyEl.innerHTML = `
      <div class="onb-illus">${step.illustration}</div>
      <div class="onb-content">
        <div class="onb-title-row">
          <span class="onb-ico">${icon(step.icon, 20)}</span>
          <h2 class="onb-title" id="onb-title">${esc(step.title)}</h2>
        </div>
        <p class="onb-sub">${esc(step.subtitle)}</p>
        <ul class="onb-points">
          ${step.points.map((p) => `<li>${icon('check', 13, 'onb-point-ico')}<span>${esc(p)}</span></li>`).join('')}
        </ul>
        ${step.demo === 'flow' ? flowDemoHtml() : ''}
        ${step.demo === 'keys' ? keysDemoHtml() : ''}
        <div class="onb-cta-row"></div>
      </div>`;

    const ctaRow = bodyEl.querySelector('.onb-cta-row');
    ctaRow.appendChild(ctaButton(step, step.cta.label, step.cta.primary ? 'primary' : ''));

    if (step.demo === 'flow') wireFlowDemo(bodyEl);
    if (step.demo === 'keys') wireKeysDemo(bodyEl);

    // let the enter animation play before focus moves
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        bodyEl.classList.remove('is-entering');
        nextBtn.focus();
      });
    });
  }

  function go(delta) {
    const next = index + delta;
    if (next < 0 || next >= STEPS.length) return;
    index = next;
    render();
    syncFooter();
  }

  function syncFooter() {
    backBtn.disabled = index === 0;
    const last = index === STEPS.length - 1;
    const step = STEPS[index];
    if (last || step.cta.action === 'finish') {
      nextBtn.textContent = 'Finish tour';
      nextBtn.onclick = () => close(true);
    } else {
      nextBtn.textContent = 'Next →';
      nextBtn.onclick = () => go(1);
    }
  }

  function onKey(event) {
    if (event.key === 'ArrowRight' || event.key === 'Enter') {
      event.preventDefault();
      go(1);
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      go(-1);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      close(true);
      toast('Tour skipped — replay it from Settings → Onboarding.', '');
    }
  }

  backBtn.onclick = () => go(-1);
  skipBtn.onclick = () => {
    close(true);
    toast('Tour skipped — replay it from Settings → Onboarding.', '');
  };

  document.addEventListener('keydown', onKey);
  document.body.classList.add('onb-lock');
  document.body.appendChild(overlay);
  render();
  syncFooter();
  nextBtn.focus();
}
