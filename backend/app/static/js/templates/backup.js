// Backup view templates — pure HTML-returning functions.
// Kept separate from the view logic (backup.js) so the markup is readable on its
// own. Each function takes the data it renders and returns an HTML string; it
// holds no state and wires no events. Helpers (esc, fmtTime) come from ui.js.

import { esc, fmtTime } from '../ui.js';

// One row of the section check-list, used by both the Export and the Import
// cards. `forImport` flips the checked/disabled rules (import shows only the
// sections present in the file).
export function sectionRowHtml([key, label, hint], count, forImport) {
  const checked = forImport ? (count > 0 ? 'checked' : '') : 'checked';
  const disabled = forImport && !count ? 'disabled' : '';
  return `<label class="check-row ${forImport && !count ? 'off' : ''}">
    <input type="checkbox" ${forImport ? 'data-import-sec' : 'data-sec'}="${key}" ${checked} ${disabled}>
    <span><b>${esc(label)}</b> <small class="faint">— ${esc(hint)}</small></span>
    <span class="badge right">${count}</span>
  </label>`;
}

// The whole two-card Export/Import layout. `counts` maps a section key to the
// number of entities the database holds for it.
export function backupGridHtml(counts) {
  return `
    <div class="backup-grid">
      <div class="card">
        <b>Export</b>
        <p class="tiny faint mt-4 mb-10">
          One JSON file with the selected definitions — tags, agents, machines, commands,
          projects, environments, flows and triggers. History (chats, runs, events)
          stays in the database.
        </p>
        <div>${SECTIONS.map((row) => sectionRowHtml(row, counts[row[0]] ?? 0, false)).join('')}</div>
        <div class="backup-secrets">
          <label class="check-row">
            <input type="checkbox" id="inc-secrets" checked>
            <span><b>Secret values</b> <small class="faint">— environment variable values in plain text</small></span>
          </label>
        </div>
        <div class="notice warn tiny mt-8" id="secrets-note">
          With this on, the file carries the env secrets readable — store it where you
          store passwords. Turn it off and the sets travel as keys only; importing
          then keeps the values already in the target database.
        </div>
        <div class="row mt-12">
          <button class="btn primary" id="do-export">Export to JSON</button>
          <span class="tiny faint" id="export-hint"></span>
        </div>
      </div>

      <div class="card">
        <b>Import</b>
        <p class="tiny faint mt-4 mb-10">
          Pick a file from <b>Export</b>. Entities are matched by id, then by name:
          existing ones are updated or skipped, references (agent → project / machine /
          env set, flow node → agent / command, trigger → flow) are remapped — nothing
          gets duplicated. Tags are matched by name, and every exported entity keeps
          the tags it carries.
        </p>
        <input type="file" id="import-file" accept=".json,application/json" class="hidden">
        <div class="row">
          <button class="btn" id="pick-file">Choose a JSON file…</button>
          <span class="tiny faint" id="file-name"></span>
        </div>
        <div id="import-preview"><div class="tiny faint mt-10">No file selected yet.</div></div>
        <div class="row mt-12">
          <select id="on-match" style="display:none">
            <option value="update">On conflict: update</option>
            <option value="skip">On conflict: skip</option>
          </select>
          <button class="btn primary" id="do-import" disabled>Import</button>
          <span class="tiny faint" id="import-status"></span>
        </div>
      </div>
    </div>`;
}

// The preview shown after a file is read, before importing. `doc` is the parsed
// backup document.
export function importPreviewHtml(doc) {
  const sections = doc.sections || {};
  const rows = SECTIONS.filter(([key]) => key in sections);
  const withSecrets = Boolean(doc.options && doc.options.include_secrets);
  return `
      <div class="tiny faint mt-10 mb-6">
        exported ${esc(fmtTime(doc.exported_at))} by app ${esc(doc.app_version || '?')}
        · format v${esc(doc.version)}
        ${withSecrets ? '· <span class="chip warn">contains secret values</span>' : ''}
      </div>
      <div>
        ${rows.map((row) => sectionRowHtml(row, (sections[row[0]] || []).length, true)).join('')}
        ${'entity_tags' in sections ? '<div class="tiny faint mt-8">Tag assignments: '
          + (sections.entity_tags || []).length + ' — these come in together with their entities.</div>' : ''}
      </div>
      ${'runners' in sections ? '<div class="tiny faint mt-8">Machines keep their secret hash — a worker that still has its secret file keeps working.</div>' : ''}
      ${'triggers' in sections ? '<div class="tiny faint mt-4">Webhook triggers keep their hash too — outside callers keep working; cron rules start firing on their own.</div>' : ''}`;
}

// The report shown after an import finishes. `report` is the server's result.
export function importReportHtml(report) {
  const rows = Object.entries(report.sections || {});
  return `
      <div class="tiny faint mt-10 mb-6">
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
      </tbody></table>${filesLineHtml(report.files)}`;
}

// One line about what happened to the attached files carried by the import.
export function filesLineHtml(files) {
  if (!files) return '';
  return `<div class="tiny faint mt-6">Attached files: ${files.restored} restored, `
    + `${files.kept} already here${files.failed ? `, <b>${files.failed} failed</b>` : ''}</div>`;
}

// Presentation data shared by the view and the templates above.
export const SECTIONS = [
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

export const LABELS = Object.fromEntries([...SECTIONS, ['entity_tags', 'Tag assignments']]);
