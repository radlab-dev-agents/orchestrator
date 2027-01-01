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
    title: 'Start with a project',
    subtitle: 'A project is a folder with your code. Agents work inside it.',
    points: [
      'Add one in Settings → Projects: pick a folder and give it a name.',
      'The switch at the top of the sidebar chooses the project you work in.',
      'With a git repository agents can work on a separate copy of your files.',
    ],
    cta: { label: 'Open Projects', route: '#/projects' },
  },
  {
    id: 'agents', icon: 'agent', illustration: ILLUS.agents,
    title: 'Create an agent',
    subtitle: 'An agent is who does the work.',
    points: [
      'A name, an engine and an instruction are enough.',
      'Permissions say what it may do — from only reading to everything.',
      'Everything else is optional and waits folded under the form.',
    ],
    cta: { label: 'Open Agents', route: '#/agents' },
  },
  {
    id: 'sessions', icon: 'chat', illustration: ILLUS.sessions,
    title: 'Tell it what to do',
    subtitle: 'Pick “Ask an agent” on Home, type a task and press Start.',
    points: [
      'The agent answers in a chat; Changes shows what it did to your files.',
      'When it needs your approval, a number lights up next to Home.',
      'All your chats are in one list, with one search box.',
    ],
    cta: { label: 'Open Home', route: '#/home' },
  },
  {
    id: 'flows', icon: 'flow', illustration: ILLUS.flows,
    title: 'Turn repeated work into a flow',
    subtitle: 'A flow is a set of steps you can run again and again.',
    points: [
      'Join agents, scripts and approvals with arrows.',
      'Run it by hand, on a schedule or after another flow.',
      'Or describe it: “Draft a flow” on Home lets an agent draw it for you.',
    ],
    cta: { label: 'Open Flows', route: '#/flows' },
    demo: 'flow',
  },
  {
    id: 'done', icon: 'check', illustration: ILLUS.done,
    title: 'You are all set',
    subtitle: 'Three things worth remembering.',
    points: [
      'Ctrl+K finds any page, flow, agent or chat.',
      'Home → Dashboard is a page you put together yourself.',
      'The “⋯” button on a card or an answer holds everything else you can do with it.',
      'See this tour again from Settings → General.',
    ],
    cta: { label: 'Go to Home', route: '#/home', primary: true, action: 'finish' },
    demo: 'keys',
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
    <p class="onb-demo-caption" id="onb-flow-caption">Click a step to see what it does.</p>
  </div>`;
}

const FLOW_NODE_INFO = {
  agent: { title: 'Agent step', text: 'Runs an agent: its prompt, model and limits decide what the step does.' },
  script: { title: 'Script step', text: 'Runs a command from the library — a shell script with its arguments.' },
  decision: { title: 'Decision step', text: 'Branches the flow: one path when the check passes, another when it fails.' },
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
  ['Ctrl + K', 'Go to anything'],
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
