import { api } from '../api.js';
import { esc, toast, confirmAction, infoButton } from '../ui.js';
import {
  backupGridHtml, importPreviewHtml, importReportHtml,
  SECTIONS, LABELS,
} from '../templates/backup.js';

// The "Backup" view — the whole configuration as one JSON file.
// Export: pick sections, download. Import: pick a file, preview, merge it back.
// The matching lives on the server (same id → same name → insert), so a file
// exported from one instance merges into another without duplicates.
// The markup lives in templates/backup.js; this file holds the wiring.

export async function backupView(_args, ctx) {
  ctx.setChrome('Backup', '',
    infoButton(`Export downloads one JSON file with the selected definitions — agents, machines, commands, projects, environments, flows, triggers, model providers, prompts and settings. History (chats, runs, events) is not exported and stays in the database. Import reads such a file back, section by section. With <b>Secret values</b> on, environment secrets travel in plain text — treat the file like a password.`));
  const counts = await api.get('/api/transfer/sections');
  if (ctx.stale) return;

  let parsed = null;      // the document read from the chosen file
  let fileName = '';

  ctx.view.innerHTML = backupGridHtml(counts);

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
        `<div class="notice err tiny mt-12">${esc(err.message)}</div>`;
      el('on-match').style.display = 'none';
      el('do-import').disabled = true;
    }
  };

  function renderPreview() {
    el('import-preview').innerHTML = importPreviewHtml(parsed);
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
    el('import-preview').innerHTML = importReportHtml(report);
  }
}
