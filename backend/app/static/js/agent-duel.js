// A step done by several agents at once: how each did, and the choice of the best.
import { api } from './api.js';
import { esc, icon, modal, statusBadge, toast } from './ui.js';
import { md } from './md.js';

const answers = new Map();             // node run id -> its entries, for the windows

export function duelHtml(node) {
  const duel = node.outputs?.duel;
  if (!duel) return '';
  answers.set(node.id, duel.entries);
  const choosing = node.status === 'waiting' && duel.winner == null;
  const rows = duel.entries.map((entry, n) => {
    const won = duel.winner === n;
    const check = entry.until ? `${entry.until.passed ? 'check passed' : 'check failed'}, try ${entry.until.tries} of ${entry.until.limit}` : '';
    const files = (entry.diff_stat || '').trim().split('\n').at(-1).trim();
    const note = [check, entry.status !== 'running' && (files || 'no changes'), !entry.until && entry.error].filter(Boolean).join(' · ');
    const attrs = `data-duel="${esc(node.id)}" data-entry="${n}"`;
    return `<div class="duel-row${won ? ' won' : ''}">
      <div class="row"><b class="flex1">${esc(entry.emoji || '')} ${esc(entry.name)}</b>
        ${won ? `<span class="badge ok">${icon('check', 12)} chosen</span>` : entry.status === 'ok' ? '<span class="badge">ready</span>' : statusBadge(entry.status)}</div>
      ${note ? `<div class="tiny faint">${esc(note)}</div>` : ''}
      ${entry.status === 'running' ? '' : `<div class="row wrap gap-6 mt-6">
        ${choosing && entry.status === 'ok' ? `<button type="button" class="btn small primary" ${attrs} data-do="pick">Use this one</button>` : ''}
        ${files ? `<button type="button" class="btn small" ${attrs} data-do="diff">Changes</button>` : ''}
        <button type="button" class="btn small ghost" ${attrs} data-do="answer">Answer</button></div>`}
    </div>`;
  }).join('');
  return `<div class="duel">${choosing ? '<p class="tiny">Compare the results and choose the one the flow goes on with.</p>' : ''}${rows}</div>`;
}

export function wireDuel(root, onDone) {
  root.querySelectorAll('[data-duel]').forEach((btn) => {
    btn.onclick = async () => {
      const { duel: id, entry: slot, do: what } = btn.dataset;
      const entry = answers.get(id)?.[Number(slot)];
      const close = [{ label: 'Close', kind: 'ghost' }];
      try {
        if (what === 'answer') {
          modal({ title: `Answer of ${entry.name}`, wide: true, actions: close,
            body: `<div class="body-text">${md(entry.text || '(no answer)')}</div>` });
        } else if (what === 'diff') {
          const diff = await api.get(`/api/node-runs/${id}/answers/${slot}/diff`);
          modal({ title: `Changes of ${entry.name}`, wide: true, actions: close,
            body: `<pre class="prewrap fs-1">${esc(diff.stat)}</pre><pre class="prewrap fs-1">${esc(diff.patch || 'no changes')}</pre>` });
        } else {
          btn.disabled = true;
          await api.post(`/api/node-runs/${id}/pick`, { entry: Number(slot) });
          toast(`Going on with the work of ${entry.name}`, 'ok');
          window.dispatchEvent(new Event('orch:approvals'));
          onDone();
        }
      } catch (err) {
        btn.disabled = false;
        toast(err.message || 'It did not work', 'err');
      }
    };
  });
}
