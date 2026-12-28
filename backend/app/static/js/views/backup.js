import { api } from '../api.js';
import { esc, fmtTime, toast, confirmAction, infoButton } from '../ui.js';

// The "Backup" view — the whole configuration as one JSON file.
// Export: pick sections, download. Import: pick a file, preview, merge it back.
// The matching lives on the server (same id → same name → insert), so a file
// exported from one instance merges into another without duplicates.

const SECTIONS = [
  ['tags', 'Tags', 'colored labels — exported so projects, agents, machines and the rest keep their tags'],
  ['projects', 'Projects', 'registered repositories'],
  ['agents', 'Agents', 'definitions: prompts, limits, machine, env attachments'],
  ['commands', 'Commands', 'the predefined command library'],
  ['runners', 'Machines', 'remote workers — they travel as a secret hash'],
  ['env_sets', 'Environments', 'variable sets — values optional'],
  ['flows', 'Flows', 'definitions with the whole graph'],
  ['node_groups', 'Node groups', 'the group library — reusable pieces of a flow'],
  ['triggers', 'Triggers', 'cron / webhook rules of the flows'],
  ['model_providers', 'Model providers', 'LLM endpoints for provider chats — API keys travel when Secret values is on'],
  ['chat_prompts', 'Prompts', 'the Draft-flow prompt library'],
  ['settings', 'Settings', 'limits and the provider timeout from the Settings page'],
];
const LABELS = Object.fromEntries([...SECTIONS, ['entity_tags', 'Tag assignments']]);

function sectionRow([key, label, hint], count, forImport) {
  const checked = forImport ? (count > 0 ? 'checked' : '') : 'checked';
  const disabled = forImport && !count ? 'disabled' : '';
  return `<label class="check-row ${forImport && !count ? 'off' : ''}">
    <input type="checkbox" ${forImport ? 'data-import-sec' : 'data-sec'}="${key}" ${checked} ${disabled}>
    <span><b>${esc(label)}</b> <small class="faint">— ${esc(hint)}</small></span>
    <span class="badge right">${count}</span>
  </label>`;
}

export async function backupView(_args, ctx) {
  ctx.setChrome('Backup', '',
    infoButton(`Export downloads one JSON file with the selected definitions — agents, machines, commands, projects, environments, flows, triggers, model providers, prompts and settings. History (chats, runs, events) is not exported and stays in the database. Import reads such a file back, section by section. With <b>Secret values</b> on, environment secrets travel in plain text — treat the file like a password.`));
  const counts = await api.get('/api/transfer/sections');
  if (ctx.stale) return;

  let parsed = null;      // the document read from the chosen file
  let fileName = '';

  ctx.view.innerHTML = `
    <div class="backup-grid">
      <div class="card">
        <b>Export</b>
        <p class="tiny faint" style="margin:4px 0 10px">
          One JSON file with the selected definitions — tags, agents, machines, commands,
          projects, environments, flows and triggers. History (chats, runs, events)
          stays in the database.
        </p>
        <div>${SECTIONS.map((row) => sectionRow(row, counts[row[0]] ?? 0, false)).join('')}</div>
        <div class="backup-secrets">
          <label class="check-row">
            <input type="checkbox" id="inc-secrets" checked>
            <span><b>Secret values</b> <small class="faint">— environment variable values in plain text</small></span>
          </label>
        </div>
        <div class="notice warn tiny" id="secrets-note" style="margin-top:8px">
          With this on, the file carries the env secrets readable — store it where you
          store passwords. Turn it off and the sets travel as keys only; importing
          then keeps the values already in the target database.
        </div>
        <div class="row" style="margin-top:12px">
          <button class="btn primary" id="do-export">Export to JSON</button>
          <span class="tiny faint" id="export-hint"></span>
        </div>
      </div>

      <div class="card">
        <b>Import</b>
        <p class="tiny faint" style="margin:4px 0 10px">
          Pick a file from <b>Export</b>. Entities are matched by id, then by name:
          existing ones are updated or skipped, references (agent → project / machine /
          env set, flow node → agent / command, trigger → flow) are remapped — nothing
          gets duplicated. Tags are matched by name, and every exported entity keeps
          the tags it carries.
        </p>
        <input type="file" id="import-file" accept=".json,application/json" style="display:none">
        <div class="row">
          <button class="btn" id="pick-file">Choose a JSON file…</button>
          <span class="tiny faint" id="file-name"></span>
        </div>
        <div id="import-preview"><div class="tiny faint" style="margin-top:10px">No file selected yet.</div></div>
        <div class="row" style="margin-top:12px">
          <select id="on-match" style="display:none">
            <option value="update">On conflict: update</option>
            <option value="skip">On conflict: skip</option>
          </select>
          <button class="btn primary" id="do-import" disabled>Import</button>
          <span class="tiny faint" id="import-status"></span>
        </div>
      </div>
    </div>`;

  const el = (id) => ctx.view.querySelector(`#${id}`);
  const exportHint = el('export-hint');
  const secretsNote = el('secrets-note');

  function refreshExportHint() {
    const only = [...ctx.view.querySelectorAll('[data-sec]:checked')].map((input) => input.dataset.sec);
    exportHint.textContent = only.length === SECTIONS.length
      ? 'all sections' : `${only.length} of ${SECTIONS.length} sections`;
    const withSecrets = el('inc-secrets').checked && only.includes('env_sets');
    secretsNote.style.display = withSecrets ? '' : 'none';
  }
  ctx.view.querySelectorAll('[data-sec], #inc-secrets').forEach((input) => {
    input.addEventListener('change', refreshExportHint);
  });
  refreshExportHint();

  el('do-export').onclick = async () => {
    const btn = el('do-export');
    const only = [...ctx.view.querySelectorAll('[data-sec]:checked')].map((input) => input.dataset.sec);
    if (!only.length) { toast('Select at least one section to export', 'err'); return; }
    // One misclick here downloads the whole configuration — with secret values
    // in plain text when that box is on — so spell out exactly what is about
    // to leave before the file is built.
    const withSecrets = el('inc-secrets').checked && only.includes('env_sets');
    const labels = SECTIONS.filter(([key]) => only.includes(key)).map(([, label]) => label);
    const scopeText = only.length === SECTIONS.length
      ? `all ${SECTIONS.length} sections (${labels.join(', ')})`
      : `${labels.length} section(s): ${labels.join(', ')}`;
    if (!await confirmAction(
      `Download the backup JSON now — ${scopeText}?`
      + (withSecrets ? ' Secret values are included in plain text: treat the file like a password.' : '')
      + ' Nothing in the app changes; this only downloads a file.', 'Export')) return;
    btn.disabled = true;
    try {
      const params = new URLSearchParams({ include_secrets: String(el('inc-secrets').checked) });
      if (only.length !== SECTIONS.length) params.set('only', only.join(','));
      const document_ = await api.get(`/api/transfer/export?${params.toString()}`);
      const blob = new Blob([JSON.stringify(document_, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const stamp = new Date().toISOString().slice(0, 16).replace(/[T:]/g, '-');
      const link = document.createElement('a');
      link.href = url;
      link.download = `orchestrator-backup-${stamp}.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast('Backup downloaded', 'ok');
    } catch (err) {
      toast(err.message || 'Export failed', 'err');
    } finally {
      btn.disabled = false;
    }
  };

  // --- import ----------------------------------------------------------------
  const fileInput = el('import-file');
  el('pick-file').onclick = () => fileInput.click();

  fileInput.onchange = async () => {
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;
    fileName = file.name;
    el('file-name').textContent = file.name;
    try {
      const doc = JSON.parse(await file.text());
      if (!doc || typeof doc !== 'object' || !doc.sections || typeof doc.sections !== 'object') {
        throw new Error('this does not look like an orchestrator backup file');
      }
      parsed = doc;
      renderPreview();
    } catch (err) {
      parsed = null;
      el('import-preview').innerHTML =
        `<div class="notice err tiny" style="margin-top:10px">${esc(err.message)}</div>`;
      el('on-match').style.display = 'none';
      el('do-import').disabled = true;
    }
  };

  function renderPreview() {
    const doc = parsed;
    const sections = doc.sections || {};
    const rows = SECTIONS.filter(([key]) => key in sections);
    const withSecrets = Boolean(doc.options && doc.options.include_secrets);
    el('import-preview').innerHTML = `
      <div class="tiny faint" style="margin:10px 0 6px">
        exported ${esc(fmtTime(doc.exported_at))} by app ${esc(doc.app_version || '?')}
        · format v${esc(doc.version)}
        ${withSecrets ? '· <span class="chip warn">contains secret values</span>' : ''}
      </div>
      <div>
        ${rows.map((row) => sectionRow(row, (sections[row[0]] || []).length, true)).join('')}
        ${'entity_tags' in sections ? '<div class="tiny faint" style="margin-top:8px">Tag assignments: '
          + (sections.entity_tags || []).length + ' — these come in together with their entities.</div>' : ''}
      </div>
      ${'runners' in sections ? '<div class="tiny faint" style="margin-top:8px">Machines keep their secret hash — a worker that still has its secret file keeps working.</div>' : ''}
      ${'triggers' in sections ? '<div class="tiny faint" style="margin-top:4px">Webhook triggers keep their hash too — outside callers keep working; cron rules start firing on their own.</div>' : ''}`;
    el('on-match').style.display = '';
    el('do-import').disabled = false;
  }

  el('do-import').onclick = async () => {
    if (!parsed) return;
    const only = [...ctx.view.querySelectorAll('[data-import-sec]:checked')]
      .map((input) => input.dataset.importSec);
    if (!only.length) { toast('Pick at least one section', 'err'); return; }
    const total = only.reduce((sum, key) => sum + (parsed.sections[key] || []).length, 0);
    if (!await confirmAction(
      `Import ${total} entit${total === 1 ? 'y' : 'ies'} (${only.map((key) => LABELS[key]).join(', ')}) ` +
      `from “${fileName}”? Existing matches are ${el('on-match').value === 'skip' ? 'skipped' : 'updated'}.`,
      'Import')) return;
    const btn = el('do-import');
    btn.disabled = true;
    el('import-status').textContent = 'importing…';
    try {
      const report = await api.post('/api/transfer/import', {
        document: parsed, only, on_match: el('on-match').value,
      });
      el('import-status').textContent = '';
      renderReport(report);
      const lostFiles = report.files?.failed || 0;
      toast(`Imported: ${report.total.created} created, ${report.total.updated} updated, ` +
            `${report.total.skipped} skipped${report.total.failed ? `, ${report.total.failed} failed` : ''}` +
            `${lostFiles ? ` · attached files not restored: ${lostFiles}` : ''}`,
            report.total.failed || lostFiles ? 'err' : 'ok');
      // The report stays on screen; only the export card's counters refresh.
      const fresh = await api.get('/api/transfer/sections');
      Object.assign(counts, fresh);
      for (const [key, value] of Object.entries(fresh)) {
        const input = ctx.view.querySelector(`[data-sec="${key}"]`);
        if (input) input.closest('.check-row').querySelector('.badge').textContent = value;
      }
    } catch (err) {
      el('import-status').textContent = '';
      toast(err.message || 'Import failed', 'err');
    } finally {
      btn.disabled = false;
    }
  };

  function renderReport(report) {
    const rows = Object.entries(report.sections || {});
    el('import-preview').innerHTML = `
      <div class="tiny faint" style="margin:10px 0 6px">
        import finished ${esc(fmtTime(report.imported_at))}
        · source exported ${esc(fmtTime(report.source && report.source.exported_at))}
      </div>
      <table class="table"><tbody>
        ${rows.map(([key, stats]) => `
          <tr>
            <td><b>${esc(LABELS[key] || key)}</b></td>
            <td class="tiny">
              ${stats.created ? `<span class="badge ok">${stats.created} created</span> ` : ''}
              ${stats.updated ? `<span class="badge accent">${stats.updated} updated</span> ` : ''}
              ${stats.skipped ? `<span class="badge">${stats.skipped} skipped</span> ` : ''}
              ${stats.failed ? `<span class="badge err">${stats.failed} failed</span>` : ''}
            </td>
            <td class="tiny faint">${(stats.errors || []).map(esc).join('<br>')}</td>
          </tr>`).join('')}
      </tbody></table>${filesLine(report.files)}`;
  }

  /** What happened to the files attached to agents and flow steps. */
  function filesLine(files) {
    if (!files) return '';
    return `<div class="tiny faint" style="margin-top:6px">Attached files: ${files.restored} restored, `
      + `${files.kept} already here${files.failed ? `, <b>${files.failed} failed</b>` : ''}</div>`;
  }
}
