// Settings → Risky options: locked until a code from the terminal of the server is typed in.
// The server checks the lock; this card only asks, explains and remembers the key it got.
import { api } from '../api.js';
import { esc, icon, modal, toast } from '../ui.js';
import { sourceBadge } from './settings-folders.js';

const OPTIONS = [
  { key: 'allow_yolo', env: 'ALLOW_YOLO', label: 'Agents without limits',
    hint: 'Lets agents do anything on this computer without asking: any file, any command, the network.' },
  { key: 'allow_local_install', env: 'ALLOW_LOCAL_INSTALL', label: 'Install engines from here',
    hint: 'One click runs the maker’s installer on this computer, with the rights of Syqenza.' },
];

// The key lives as long as the page: it is never stored, and another browser gets its own.
let unlocked = null;            // { key, until }
let timer = null;
let repaint = () => {};       // of the card on the screen: the page may be redrawn under an open window
const isUnlocked = () => Boolean(unlocked) && Date.now() < unlocked.until;

export const riskySummary = (info) => {
  const on = OPTIONS.filter(({ key }) => info[key].on).length;
  return on ? `<span class="badge err">${on} allowed</span>` : '<span class="badge ok">blocked</span>';
};

function rowsHtml(info) {
  const open = isUnlocked();
  return OPTIONS.map(({ key, env, label, hint }) => {
    const { on, source, env: fromEnv } = info[key];
    // Off is always within reach; on only once unlocked.
    return `<div class="settings-num-row settings-folder">
      <span class="settings-num-meta">
        <span class="lbl">${label} <span class="badge ${on ? 'err' : 'ok'}">${on ? 'allowed' : 'blocked'}</span> ${sourceBadge(source)}</span>
        <span class="hint">${hint}</span>
      </span>
      <span class="row gap-6">
        ${source === 'app' ? `<button type="button" class="btn small ghost" data-risky-reset="${key}" ${!on && fromEnv && !open ? 'disabled' : ''}
          title="Back to ${env} in .env, or blocked">Undo</button>` : ''}
        <button type="button" class="btn small${on ? '' : ' danger'}" data-risky-set="${key}" ${on || open ? '' : 'disabled title="Unlock first"'}>${on ? 'Block' : 'Allow…'}</button>
      </span>
    </div>`;
  }).join('');
}

function lockHtml() {
  return isUnlocked()
    ? `<span class="tiny faint">Unlocked in this browser for ${Math.max(1, Math.ceil((unlocked.until - Date.now()) / 60000))} min.</span>
      <button type="button" class="btn" id="risky-lock">${icon('lock', 13)} Lock</button>`
    : `<span class="tiny faint">Allowing something needs a code from the terminal of the server.</span>
      <button type="button" class="btn" id="risky-unlock">${icon('lock', 13)} Unlock…</button>`;
}

export function riskyCard(info) {
  return `<div class="card settings-card" id="risky-card" data-settings-card="risky"
      data-icon="warning" data-subtitle="Behind a lock: what gives agents more power here">
    <b>Risky options</b>
    <span class="settings-summary-src" hidden>${riskySummary(info)}</span>
    <div class="settings-num-list" id="risky-rows">${rowsHtml(info)}</div>
    <div class="settings-card-foot" id="risky-lock-row">${lockHtml()}</div>
  </div>`;
}

/** What is about to happen, with the agents it happens to by name. */
function warningHtml(option, info) {
  if (option.key === 'allow_local_install') {
    return `<p class="mt-0">The button next to an engine will download the installer of its maker and run it on this
      computer, as the user Syqenza runs as. You still see each command before it runs.</p>`;
  }
  const names = info.agents.map((a) => `<span class="chip">${esc(a.emoji || '')} ${esc(a.name)}</span>`).join(' ');
  return `<p class="mt-0">From the next message or step on, an agent without limits can read, change and delete
      <b>any file you can</b>, run any command and use the network, without asking you.</p>
    ${names ? `<p class="mb-4">That applies at once to these agents, also in chats and runs that start by themselves:</p><p>${names}</p>`
    : '<p>No agent uses it yet. It applies to every one set to “No limits” later.</p>'}
    ${info.on_the_network ? `<div class="notice err">This Syqenza can be reached from your network. Whoever has its token, which
      travels there unencrypted, could then run such an agent on this computer.</div>` : ''}`;
}

const askAllow = (option, info) => new Promise((resolve) => {
  modal({
    title: `${option.label}: allow?`,
    body: warningHtml(option, info),
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      { label: 'Allow', kind: 'danger', onClick: () => resolve(true) },
    ],
    onClose: () => resolve(false),
  });
});

function openUnlock() {
  modal({
    title: 'Unlock the risky options',
    body: `<p class="mt-0">A code has just been written in the terminal where the server runs (<code>./run.sh</code>). When the
        server has no terminal, look in its log.</p>
      <label class="field"><span class="lbl">Code</span>
        <input type="text" id="risky-code" class="mono" autocomplete="off" spellcheck="false" placeholder="XXXX-XXXX" maxlength="12">
        <span class="hint">It proves that you are at this computer, and not an agent that calls the app. It works for 5 minutes, once.</span></label>
      <button type="button" class="btn small ghost" id="risky-again">Write a new code</button>`,
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      // An error keeps the window open (see `modal`).
      { label: 'Unlock', kind: 'primary', onClick: async (overlay) => {
        const answer = await api.post('/api/system/risky/unlock', { code: overlay.querySelector('#risky-code').value });
        unlocked = { key: answer.key, until: Date.now() + answer.valid_for * 1000 };
        repaint();
        return true;
      } },
    ],
    onMount: (overlay) => {
      const input = overlay.querySelector('#risky-code');
      input.focus();
      input.onkeydown = (event) => { if (event.key === 'Enter') overlay.querySelector('footer .primary').click(); };
      overlay.querySelector('#risky-again').onclick = async () => {
        try {
          await api.post('/api/system/risky/code');
          toast('A new code is in the terminal. The one before no longer works.', 'ok');
        } catch (err) { toast(err.message || 'Could not write a code', 'err'); }
      };
    },
  });
}

/** `redraw` runs when the rest of the page depends on what changed: the install buttons. */
export function wireRiskyCard(root, first, setSummary, redraw) {
  const card = root.querySelector('#risky-card');
  if (!card) return;
  let info = first;
  const paint = () => {
    if (!card.isConnected) return;
    card.querySelector('#risky-rows').innerHTML = rowsHtml(info);
    card.querySelector('#risky-lock-row').innerHTML = lockHtml();
    clearTimeout(timer);
    if (isUnlocked()) timer = setTimeout(paint, Math.min(30000, unlocked.until - Date.now() + 200));
  };
  const save = async (key, value) => {
    try {
      const before = info.allow_local_install.on;
      info = await api.patch('/api/system/risky', { [key]: value, key: unlocked?.key || '' });
      paint();
      setSummary('risky', riskySummary(info));
      toast('Saved. It applies from the next message or step on.', 'ok');
      if (info.allow_local_install.on !== before) redraw();
    } catch (err) {
      if (err.status === 403) { unlocked = null; repaint(); }        // the server was restarted, or time is up
      toast(err.message || 'Could not save', 'err');
    }
  };
  card.onclick = async (event) => {
    const btn = event.target.closest('button');
    if (!btn) return;
    if (btn.id === 'risky-lock') {
      unlocked = null;
      paint();
      api.post('/api/system/risky/lock').catch(() => {});      // runs out by itself otherwise
      return;
    }
    if (btn.id === 'risky-unlock') {
      btn.disabled = true;
      try {
        await api.post('/api/system/risky/code');
        openUnlock();
      } catch (err) { toast(err.message || 'Could not write a code', 'err'); }
      btn.disabled = false;
      return;
    }
    const option = OPTIONS.find(({ key }) => key === (btn.dataset.riskySet || btn.dataset.riskyReset));
    if (!option) return;
    const value = btn.dataset.riskyReset ? null : !info[option.key].on;
    const turnsOn = (value === null ? info[option.key].env : value) && !info[option.key].on;
    try { info = await api.get('/api/system/risky'); } catch { /* what the page showed will do */ }
    if (turnsOn && !await askAllow(option, info)) return;
    await save(option.key, value);
  };
  repaint = paint;
  paint();
}
