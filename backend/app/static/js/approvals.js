// What waits for a human: one row and one set of buttons, shared by Home and the
// project page, so a decision looks and works the same wherever you meet it.
import { api } from './api.js';
import { esc, fmtTime, toast } from './ui.js';

/** One pending item of `/api/approvals/pending`: a gate of a run, or a tool call. */
export function approvalRowHtml(item) {
  const gate = item.kind === 'gate';
  const what = gate ? item.label : (item.tool_name || 'tool call');
  const where = gate ? (item.flow_name || 'flow') : (item.session_title || item.flow_name || 'chat');
  const note = item.merge ? 'its changes clash with the run' : gate ? item.message : item.note;
  const link = item.run_id ? `#/runs/${item.run_id}` : item.session_id ? `#/sessions/${item.session_id}` : '';
  return `<div class="line-row">
    <div class="line-main">
      <b>${esc(what)}</b>
      <span class="faint tiny">${esc(where)}${note ? ` — ${esc(note)}` : ''} · ${fmtTime(item.created_at)}</span>
    </div>
    ${link ? `<a class="btn small ${item.merge ? 'primary' : 'ghost'}" href="${esc(link)}">${item.merge ? 'Resolve' : 'View'}</a>` : ''}
    ${item.merge ? '</div>' : `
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
        else await api.post(`/api/approvals/${id}/decide`, { decision: decide });
        toast({ approved: 'Approved', allow: 'Allowed', rejected: 'Rejected', deny: 'Denied' }[decide],
          decide === 'approved' || decide === 'allow' ? 'ok' : '');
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
