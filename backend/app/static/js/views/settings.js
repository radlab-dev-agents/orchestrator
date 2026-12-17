import { api, setToken, token } from '../api.js';
import { esc, icon, toast, modal, fmtTime, confirmAction } from '../ui.js';
import { themeMode, setThemeMode } from '../theme.js';

const APPEARANCE = [
  ['auto', icon('monitor', 16), 'Auto', 'Follow the system'],
  ['light', icon('sun', 16), 'Light', 'Bright surfaces'],
  ['dark', icon('moon', 16), 'Dark', 'Easy on the eyes'],
];

export async function settingsView(_args, ctx) {
  ctx.setChrome('Settings', '<button class="btn" id="refresh">Refresh</button>');
  const refreshBtn = document.getElementById('refresh');
  if (refreshBtn) refreshBtn.onclick = () => settingsView([], ctx);

  let fetched;
  try {
    fetched = await Promise.all([
      api.get('/api/system'), api.get('/api/system/engines'),
      api.get('/api/projects'), api.get('/api/system/audit?limit=40'),
    ]);
  } catch (err) {
    // The server demands APP_TOKEN and this browser has none (or a stale one).
    // Show ONLY the token form — everything else needs the authorized calls
    // that just failed. Without this the view used to die with
    // "set the token in Settings" while Settings itself could not render.
    if (err && err.status === 401) { tokenGate(ctx); return; }
    throw err;
  }
  const [info, engines, projects, audit] = fetched;
  const mode = themeMode();

  ctx.view.innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px;align-items:start">

      <div class="card">
        <b>CLI engines</b>
        <p class="tiny faint" style="margin:4px 0 12px">We probe PATH and the login files. The CLI version is recorded on every turn.</p>
        ${engines.engines.map((engine) => `
          <div style="border-top:1px solid var(--border-soft);padding:10px 0">
            <div class="row">
              <b>${esc(engine.label)}</b>
              ${engine.installed
                ? '<span class="badge ok dot">installed</span>'
                : '<span class="badge err dot">missing</span>'}
              <span class="tiny faint mono right">${esc(engine.version || '')}</span>
            </div>
            ${engine.binary ? `<div class="tiny mono faint" style="margin-top:3px">${esc(engine.binary)}</div>` : ''}
            ${engine.notes.map((note) => `<div class="tiny faint" style="margin-top:5px">• ${esc(note)}</div>`).join('')}
            ${engine.auth_hint ? `<div class="notice warn tiny" style="margin-top:6px">${esc(engine.auth_hint)}</div>` : ''}
            <div class="row wrap" style="margin-top:6px">
              ${Object.entries(engine.caps || {}).filter(([, value]) => value)
                .map(([cap]) => `<span class="chip">${esc(cap)}</span>`).join('')}
            </div>
          </div>`).join('')}
      </div>

      <div class="card">
        <b>Appearance</b>
        <p class="tiny faint" style="margin:4px 0 10px">
          The choice is stored in this browser. "Auto" follows the system setting and
          switches together with it.
        </p>
        <div class="appearance">
          ${APPEARANCE.map(([key, icon, label, hint]) => `
            <div class="opt ${key === mode ? 'sel' : ''}" data-theme-mode="${key}" role="button" tabindex="0">
              <span class="ico">${icon}</span>
              <span><b>${label}</b><small>${hint}</small></span>
            </div>`).join('')}
        </div>
      </div>

      <div class="card">
        <b>Environment</b>
        <dl class="kv" style="margin-top:10px">
          <dt>Database</dt><dd class="mono">${esc(info.database)}</dd>
          <dt>Database type</dt><dd>${info.is_sqlite ? 'SQLite (WAL)' : 'PostgreSQL'}</dd>
          <dt>Data directory</dt><dd class="mono">${esc(info.data_dir)}</dd>
          <dt>Concurrent turn limit</dt><dd>${info.max_concurrent_turns}</dd>
          <dt>"No questions" preset</dt><dd>${info.allow_yolo ? '<span class="badge err">allowed</span>' : '<span class="badge ok">blocked</span>'}</dd>
          <dt>Version</dt><dd>${esc(info.version)}</dd>
        </dl>
        <hr>
        <b>App access</b>
        <p class="tiny faint" style="margin:4px 0 8px">
          You set the token in <span class="mono">.env</span> as <span class="mono">APP_TOKEN</span>.
          Here you enter it on the browser side (localStorage).
        </p>
        <div class="row">
          <input type="password" id="token" placeholder="app token" value="${esc(token())}">
          <button class="btn" id="save-token">Save</button>
          <button class="btn ghost" id="clear-token">Clear</button>
        </div>
        ${info.auth_required ? '<div class="notice warn tiny" style="margin-top:8px">The server requires a token (APP_TOKEN is set).</div>' : ''}
      </div>

      <div class="card">
        <div class="row" style="margin-bottom:10px"><b>Projects</b>
          <button class="btn small right" id="add-project">+ add</button></div>
        ${projects.length ? `<table class="table"><tbody>
          ${projects.map((p) => `<tr>
            <td><b>${esc(p.name)}</b>
              <div class="tiny mono faint">${esc(p.root_path)}</div>
              <div class="row" style="gap:6px;margin-top:3px">
                ${p.is_git ? '<span class="badge ok">git</span>' : '<span class="badge err">no git — no worktree isolation</span>'}
                ${p.exists ? '' : '<span class="badge err">directory does not exist</span>'}
              </div>
            </td>
            <td style="width:40px"><button class="btn small danger" data-del-project="${p.id}">×</button></td>
          </tr>`).join('')}
        </tbody></table>` : '<div class="tiny faint">no projects</div>'}
      </div>

      <div class="card">
        <b>Event log</b>
        <div style="max-height:420px;overflow:auto;margin-top:10px">
          ${audit.length ? `<table class="table"><tbody>
            ${audit.map((row) => `<tr>
              <td class="tiny faint" style="width:80px">${fmtTime(row.ts)}</td>
              <td class="tiny">${esc(row.action)}</td>
              <td class="tiny mono faint">${esc((row.entity_id || '').slice(0, 8))}</td>
            </tr>`).join('')}
          </tbody></table>` : '<div class="tiny faint">no entries</div>'}
        </div>
      </div>
    </div>`;

  document.getElementById('refresh').onclick = () => settingsView([], ctx);
  ctx.view.querySelectorAll('[data-theme-mode]').forEach((opt) => {
    const pick = () => {
      setThemeMode(opt.dataset.themeMode);
      ctx.view.querySelectorAll('[data-theme-mode]').forEach((other) => {
        other.classList.toggle('sel', other === opt);
      });
    };
    opt.onclick = pick;
    opt.onkeydown = (event) => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); pick(); }
    };
  });
  document.getElementById('save-token').onclick = () => {
    setToken(document.getElementById('token').value.trim());
    toast('Token saved', 'ok');
    settingsView([], ctx);        // reload — the data calls should pass now
  };
  document.getElementById('clear-token').onclick = () => {
    setToken('');
    toast('Token removed');
    settingsView([], ctx);
  };
  document.getElementById('add-project').onclick = () => {
    modal({
      title: 'New project',
      body: `<label class="field"><span class="lbl">Name</span><input type="text" id="p-name" placeholder="My project"></label>
        <label class="field"><span class="lbl">Path (absolute)</span><input type="text" id="p-path" placeholder="/home/you/projects/my-project">
          <span class="hint">A git repository works best — then the agents work in isolated worktrees.</span></label>`,
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Add', kind: 'primary',
          onClick: async (overlay) => {
            const name = overlay.querySelector('#p-name').value.trim();
            const path = overlay.querySelector('#p-path').value.trim();
            if (!name || !path) throw new Error('Name and path are required');
            await api.post('/api/projects', { name, root_path: path });
            toast('Project added', 'ok');
            settingsView([], ctx);
          },
        },
      ],
    });
  };
  ctx.view.querySelectorAll('[data-del-project]').forEach((btn) => {
    btn.onclick = async () => {
      if (!await confirmAction('Delete this project? The agents stay, but they lose their default directory.', 'Delete')) return;
      await api.del(`/api/projects/${btn.dataset.delProject}`);
      toast('Project deleted', 'ok');
      settingsView([], ctx);
    };
  });
}

// Shown when the API answers 401: renders ONLY the token form (no /api calls),
// so there is always somewhere to paste the APP_TOKEN — even on the very first
// visit. The value lives in .env as APP_TOKEN=… (init.sh or the startup
// enforcement writes it there when APP_HOST points outside loopback).
function tokenGate(ctx) {
  ctx.setChrome('Settings');
  ctx.view.innerHTML = `
    <div class="card" style="max-width:560px">
      <b>API token required</b>
      <p class="tiny faint" style="margin:8px 0">
        The server was started with <span class="mono">APP_TOKEN</span> set, so every API
        call needs it. The value is in <span class="mono">.env</span> in the project root
        (the startup log also prints it when it had to generate one).
        Paste it below — it is stored only in this browser (localStorage).
      </p>
      <div class="row">
        <input type="password" id="token" placeholder="APP_TOKEN value" value="${esc(token())}">
        <button class="btn primary" id="save-token">Save</button>
        <button class="btn ghost" id="clear-token">Clear</button>
      </div>
      <p class="tiny faint" style="margin-top:10px">
        Running only on localhost? Set <span class="mono">APP_HOST=127.0.0.1</span> and clear
        <span class="mono">APP_TOKEN</span> in <span class="mono">.env</span>, then restart —
        no token is needed on loopback.
      </p>
    </div>`;
  document.getElementById('save-token').onclick = () => {
    setToken(document.getElementById('token').value.trim());
    toast('Token saved', 'ok');
    settingsView([], ctx);        // retry with the new token
  };
  document.getElementById('clear-token').onclick = () => {
    setToken('');
    settingsView([], ctx);
  };
  document.getElementById('token').focus();
}
