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
    infoButton('Your whole setup in one file: move it to another computer or keep it as a copy. Chats and runs are not part of it.'));
  const counts = await api.get('/api/transfer/sections');
  if (ctx.stale) return;

  let parsed = null;      // the document read from the chosen file
  let fileName = '';

  ctx.view.innerHTML = backupGridHtml(counts);

  const el = (id) => ctx.view.querySelector(`#${id}`);
  const boxes = () => [...ctx.view.querySelectorAll('[data-sec]')];
  const toggleAll = el('export-all');

  function refreshExportHint() {
    const only = boxes().filter((input) => input.checked).map((input) => input.dataset.sec);
    const items = only.reduce((sum, key) => sum + (counts[key] || 0), 0);
    el('export-hint').textContent = only.length ? `${items} ${items === 1 ? 'item' : 'items'} from ${only.length} ${only.length === 1 ? 'section' : 'sections'}` : 'Nothing chosen';
    el('do-export').disabled = !only.length;
    toggleAll.textContent = only.length === SECTIONS.length ? 'Clear all' : 'Choose all';
    const secrets = el('inc-secrets').checked;
    el('secrets-note').hidden = !secrets;
    el('secrets-off').hidden = secrets;
    ctx.view.querySelector('.backup-secrets').classList.toggle('on', secrets);
  }
  [...boxes(), el('inc-secrets')].forEach((input) => input.addEventListener('change', refreshExportHint));
  toggleAll.onclick = () => {
    const on = !boxes().every((input) => input.checked);
    boxes().forEach((input) => { input.checked = on; });
    refreshExportHint();
  };
  refreshExportHint();

  el('do-export').onclick = async () => {
    const btn = el('do-export');
    const only = [...ctx.view.querySelectorAll('[data-sec]:checked')].map((input) => input.dataset.sec);
    if (!only.length) { toast('Select at least one section to export', 'err'); return; }
    // Nothing in the app changes, so only a file with readable secrets is worth a question.
    const withSecrets = el('inc-secrets').checked && only.includes('env_sets');
    if (withSecrets && !await confirmAction(
      'Secret values will be readable in the file: treat it like a password. Download it?', 'Download')) return;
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
  const zone = el('pick-file');
  zone.onclick = () => fileInput.click();
  // The whole card takes the drop: a file let go beside the box must not open in the browser.
  const card = zone.closest('.card');
  card.addEventListener('dragover', (event) => { event.preventDefault(); zone.classList.add('over'); });
  card.addEventListener('dragleave', (event) => { if (!card.contains(event.relatedTarget)) zone.classList.remove('over'); });
  card.addEventListener('drop', (event) => {
    event.preventDefault();
    zone.classList.remove('over');
    readFile(event.dataTransfer.files[0]);
  });
  fileInput.onchange = () => {
    readFile(fileInput.files && fileInput.files[0]);
    fileInput.value = '';                  // the same file can be chosen again
  };

  async function readFile(file) {
    if (!file) return;
    fileName = file.name;
    el('file-name').textContent = file.name;
    el('file-note').textContent = 'click to choose another one';
    zone.classList.add('has-file');
    try {
      const doc = JSON.parse(await file.text());
      if (!doc || typeof doc !== 'object' || !doc.sections || typeof doc.sections !== 'object') {
        throw new Error('This is not a Syqenza backup file');
      }
      parsed = doc;
      renderPreview();
    } catch (err) {
      parsed = null;
      el('import-preview').innerHTML =
        `<div class="notice err tiny mt-12">${esc(err.message)}</div>`;
      el('import-options').hidden = true;
      el('do-import').disabled = true;
    }
  }

  function renderPreview() {
    el('import-preview').innerHTML = importPreviewHtml(parsed);
    el('import-options').hidden = false;
    el('do-import').disabled = false;
  }

  el('do-import').onclick = async () => {
    if (!parsed) return;
    const only = [...ctx.view.querySelectorAll('[data-import-sec]:checked')]
      .map((input) => input.dataset.importSec);
    if (!only.length) { toast('Pick at least one section', 'err'); return; }
    const total = only.reduce((sum, key) => sum + (parsed.sections[key] || []).length, 0);
    if (!await confirmAction(
      `Import ${total} ${total === 1 ? 'item' : 'items'} (${only.map((key) => LABELS[key]).join(', ')}) ` +
      `from “${fileName}”? What is already here ${el('on-match').value === 'skip' ? 'stays as it is' : 'is replaced'}.`,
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
      refreshExportHint();
      for (const [key, value] of Object.entries(fresh)) {
        const input = ctx.view.querySelector(`[data-sec="${key}"]`);
        if (input) input.closest('.pick-tile').querySelector('[data-count]').textContent = value;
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
    el('import-options').hidden = true;
    parsed = null;
  }
}
