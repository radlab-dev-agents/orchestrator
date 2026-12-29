// Backup view templates — pure HTML-returning functions.
// Kept separate from the view logic (backup.js) so the markup is readable on its
// own. Each function takes the data it renders and returns an HTML string; it
// holds no state and wires no events. Helpers (esc, fmtTime) come from ui.js.

import { esc, fmtTime, icon } from '../ui.js';

const SECTION_ICONS = {
  tags: 'tag', projects: 'folder', agents: 'agent', commands: 'script', runners: 'machine', env_sets: 'env', flows: 'flow',
  node_groups: 'grid', triggers: 'clock', model_providers: 'brain', chat_prompts: 'prompt', settings: 'settings',
};

// One section as a tile with a checkbox, used by both the Export and the Import card.
// `forImport` flips the rules: import offers only what the file really has.
export function sectionRowHtml([key, label, hint], count, forImport) {
  const off = forImport && !count;
  return `<label class="pick-tile${off ? ' off' : ''}" title="${esc(hint)}">
    <input type="checkbox" ${forImport ? 'data-import-sec' : 'data-sec'}="${key}" ${off ? 'disabled' : 'checked'}>
    <span class="pick-ico">${icon(SECTION_ICONS[key] || 'file', 16)}</span>
    <span class="pick-name">${esc(label)}</span>
    <span class="pick-count" data-count>${count}</span>
  </label>`;
}

// The whole two-card Export/Import layout. `counts` maps a section key to the
// number of entities the database holds for it.
export function backupGridHtml(counts) {
  return `
    <div class="backup-grid">
      <section class="card backup-card">
        <header><span class="backup-ico">${icon('download', 18)}</span>
          <div><h2>Export</h2><p>Save your setup to one file. Chats and runs stay here.</p></div></header>
        <div class="row"><span class="lbl">What to save</span>
          <button type="button" class="btn tiny ghost right" id="export-all">Clear all</button></div>
        <div class="pick-tiles">${SECTIONS.map((row) => sectionRowHtml(row, counts[row[0]] ?? 0, false)).join('')}</div>
        <label class="backup-secrets">
          <input type="checkbox" id="inc-secrets" checked>
          <span><b>Include secret values</b>
            <small id="secrets-note">Keys and passwords will be readable in the file — keep it where you keep passwords.</small>
            <small id="secrets-off">Only the names of the variables are saved. An import keeps the values it finds.</small></span>
        </label>
        <footer><button class="btn primary" id="do-export">${icon('download', 14)} Download the file</button>
          <span class="tiny faint" id="export-hint"></span></footer>
      </section>

      <section class="card backup-card">
        <header><span class="backup-ico">${icon('upload', 18)}</span>
          <div><h2>Import</h2><p>Bring a saved setup in. What you already have is recognised, never doubled.</p></div></header>
        <input type="file" id="import-file" accept=".json,application/json" class="hidden">
        <button type="button" class="drop-zone" id="pick-file">${icon('file', 22)}
          <b id="file-name">Drop a backup file here</b><span class="tiny faint" id="file-note">or click to choose it</span></button>
        <div id="import-preview"></div>
        <div id="import-options" hidden>
          <label class="field"><span class="lbl">If something is already here</span>
            <select id="on-match">
              <option value="update">Replace it with the version from the file</option>
              <option value="skip">Keep mine, skip the one from the file</option>
            </select></label>
          <footer><button class="btn primary" id="do-import" disabled>${icon('upload', 14)} Import</button>
            <span class="tiny faint" id="import-status"></span></footer>
        </div>
      </section>
    </div>`;
}

// The preview shown after a file is read, before importing. `doc` is the parsed
// backup document.
export function importPreviewHtml(doc) {
  const sections = doc.sections || {};
  const rows = SECTIONS.filter(([key]) => key in sections);
  const withSecrets = Boolean(doc.options && doc.options.include_secrets);
  return `
      <p class="tiny faint">Saved ${esc(fmtTime(doc.exported_at))} · version ${esc(doc.app_version || '?')}
        ${withSecrets ? '<span class="chip warn">contains secret values</span>' : ''}</p>
      <div class="row"><span class="lbl">What to bring in</span></div>
      <div class="pick-tiles">${rows.map((row) => sectionRowHtml(row, (sections[row[0]] || []).length, true)).join('')}</div>
      ${'triggers' in sections && sections.triggers.length ? '<p class="tiny faint">Schedules from the file start working right after the import.</p>' : ''}`;
}

// The report shown after an import finishes. `report` is the server's result.
export function importReportHtml(report) {
  const rows = Object.entries(report.sections || {});
  return `
      <p class="row gap-6"><span class="text-green">${icon('check', 15)}</span><b>Import finished</b></p>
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
