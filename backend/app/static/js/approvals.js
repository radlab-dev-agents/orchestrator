// What waits for a human: one row and one set of buttons, shared by Home and the
// project page, so a decision looks and works the same wherever you meet it.
import { api } from './api.js';
import { esc, fmtTime, money, toast } from './ui.js';

/** A cost limit is used up: go on with as much again, or stop the run. */
function budgetRowHtml(item) {
  const month = item.scope === 'month';
  const button = (decide, label, cls = '') => `<button type="button" class="btn small ${cls}" data-decide="${decide}"
    data-kind="budget" data-id="${esc(item.id)}">${label}</button>`;
  return `<div class="line-row">
    <div class="line-main">
      <b>${month ? 'This month’s cost limit is used up' : 'Cost limit of the run is used up'}</b>
      <span class="faint tiny">${month ? '' : `${esc(item.flow_name || 'flow')} — `}${money(item.spent)} of ${money(item.limit)}, new work waits</span>
    </div>
    ${month ? '<a class="btn small ghost" href="#/settings">Settings</a>' : button('stop', 'Stop the run')}
    ${button('raise', `Allow ${money(item.step)} more`, 'primary')}
  </div>`;
}

/** One pending item of `/api/approvals/pending`: a gate of a run, or a tool call. */
export function approvalRowHtml(item) {
  if (item.kind === 'budget') return budgetRowHtml(item);
  const gate = item.kind === 'gate';
  const what = gate ? item.label : (item.tool_name || 'tool call');
  const where = gate ? (item.flow_name || 'flow') : (item.session_title || item.flow_name || 'chat');
  const settle = item.merge || item.choose;            // not a yes/no question: settled in the run
  const note = item.choose ? 'several answers are ready, choose one' : item.merge ? 'its changes clash with the run' : gate ? item.message : item.note;
  const link = item.run_id ? `#/runs/${item.run_id}` : item.session_id ? `#/sessions/${item.session_id}` : '';
  return `<div class="line-row">
    <div class="line-main">
      <b>${esc(what)}</b>
      <span class="faint tiny">${esc(where)}${note ? ` — ${esc(note)}` : ''} · ${fmtTime(item.created_at)}</span>
    </div>
    ${link ? `<a class="btn small ${settle ? 'primary' : 'ghost'}" href="${esc(link)}">${item.choose ? 'Choose' : item.merge ? 'Resolve' : 'View'}</a>` : ''}
    ${settle ? '</div>' : `
    <button type="button" class="btn small" data-decide="${gate ? 'rejected' : 'deny'}" data-kind="${esc(item.kind)}"
      data-id="${esc(item.id)}">${gate ? 'Reject' : 'Deny'}</button>
    <button type="button" class="btn small primary" data-decide="${gate ? 'approved' : 'allow'}" data-kind="${esc(item.kind)}"
      data-id="${esc(item.id)}">${gate ? 'Approve' : 'Allow'}</button>
  </div>`}`;
}

/** Wire the decisions under `root`; `onDone` redraws the list that showed them. */
export function wireApprovals(root, onDone) {
  root.querySelectorAll('[data-decide]').forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      const { decide, kind, id } = btn.dataset;
      try {
        if (kind === 'gate') await api.post(`/api/node-runs/${id}/approve`, { decision: decide });
        else if (kind === 'budget') await api.post(`/api/budget-questions/${id}`, { decision: decide === 'raise' ? 'allow' : 'stop' });
        else await api.post(`/api/approvals/${id}/decide`, { decision: decide });
        toast({ approved: 'Approved', allow: 'Allowed', rejected: 'Rejected', deny: 'Denied', raise: 'Going on', stop: 'Stopped' }[decide],
          ['approved', 'allow', 'raise'].includes(decide) ? 'ok' : '');
      } catch (err) {
        toast(err.message || 'Could not save the decision', 'err');
        btn.disabled = false;
        return;
      }
      window.dispatchEvent(new Event('orch:approvals'));
      onDone?.();
    };
  });
}
