// Small UI helpers: escaping, mini-markdown, modal dialogs, toasts.
export function esc(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Minimal Markdown renderer — enough for agent answers, zero dependencies.
export function md(text) {
  if (!text) return '';
  const codeBlocks = [];
  let out = esc(text).replace(/```[a-zA-Z0-9_-]*\n?([\s\S]*?)```/g, (_m, code) => {
    codeBlocks.push(code.replace(/\n$/, ''));
    return `\u0000${codeBlocks.length - 1}\u0000`;
  });
  out = out.replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|\s)_([^_\n]+)_/g, '$1<em>$2</em>')
    .replace(/^#### (.+)$/gm, '<h5>$1</h5>')
    .replace(/^### (.+)$/gm, '<h4>$1</h4>')
    .replace(/^## (.+)$/gm, '<h3>$1</h3>')
    .replace(/^# (.+)$/gm, '<h3>$1</h3>');
  out = out.split(/\n{2,}/).map((block) => {
    if (/^\s*(<h[3-5]|<\/?ul|<\/?ol|<pre|<blockquote)/.test(block)) return block;
    if (/^\s*[-*] /.test(block)) {
      const items = block.split('\n').map((line) => line.replace(/^\s*[-*] /, ''));
      return `<ul>${items.map((i) => `<li>${i}</li>`).join('')}</ul>`;
    }
    const withBlocks = block.replace(/\u0000(\d+)\u0000/g,
      (_m, i) => `</p><pre><code>${codeBlocks[Number(i)]}</code></pre><p>`);
    return `<p>${withBlocks.replace(/\n/g, '<br>')}</p>`;
  }).join('');
  return out.replace(/<pre><code><\/code><\/pre>/g, '');
}

export function h(html) {
  const tpl = document.createElement('template');
  tpl.innerHTML = html.trim();
  return tpl.content.firstElementChild;
}

export function toast(message, kind = '') {
  const root = document.getElementById('toasts');
  const node = h(`<div class="toast ${kind}">${esc(message)}</div>`);
  root.appendChild(node);
  setTimeout(() => {
    node.style.opacity = '0';
    node.style.transition = 'opacity .2s';
    setTimeout(() => node.remove(), 220);
  }, kind === 'err' ? 6500 : 3200);
}

export function statusBadge(status) {
  const map = {
    queued: ['', 'queued'], pending: ['', 'pending'], running: ['run', 'running'],
    waiting: ['wait', 'waiting for a decision'], waiting_approval: ['wait', 'waiting'],
    succeeded: ['ok', 'succeeded'], done: ['ok', 'done'], failed: ['err', 'failed'],
    cancelled: ['', 'cancelled'], timeout: ['err', 'timeout'], skipped: ['', 'skipped'],
  };
  const [cls, label] = map[status] || ['', status || '—'];
  return `<span class="badge dot ${cls}">${esc(label)}</span>`;
}

export function fmtTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay
    ? d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
    : d.toLocaleString('en-US', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

export function fmtDuration(fromIso, toIso) {
  if (!fromIso) return '—';
  const start = new Date(fromIso).getTime();
  const end = toIso ? new Date(toIso).getTime() : Date.now();
  const s = Math.max(0, Math.round((end - start) / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${s % 60} s`;
}

export function money(value) {
  const n = Number(value || 0);
  return n === 0 ? '$0' : `$${n.toFixed(n < 0.01 ? 4 : 2)}`;
}

let modalEsc = null;

export function modal({ title, body, actions = [], onMount, wide = false }) {
  closeModal();
  const root = document.getElementById('modal-root');
  const actionHtml = actions.map((a, i) =>
    `<button class="btn ${a.kind || ''}" data-action="${i}">${esc(a.label)}</button>`).join('');
  const overlay = h(`<div class="overlay">
    <div class="modal" ${wide ? 'style="max-width:960px"' : ''}>
      <header><h2>${esc(title)}</h2><div class="right"></div></header>
      <div class="body"></div>
      <footer>${actionHtml}</footer>
    </div>
  </div>`);
  const bodyEl = overlay.querySelector('.body');
  if (typeof body === 'string') bodyEl.innerHTML = body;
  else bodyEl.appendChild(body);
  overlay.querySelectorAll('[data-action]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const action = actions[Number(btn.dataset.action)];
      if (!action) return;
      btn.disabled = true;
      try {
        const keep = await action.onClick?.(overlay);
        if (keep !== false) closeModal();
      } catch (err) {
        toast(err.message || 'Error', 'err');
        btn.disabled = false;
      }
    });
  });
  overlay.addEventListener('click', (event) => { if (event.target === overlay) closeModal(); });
  modalEsc = (event) => { if (event.key === 'Escape') closeModal(); };
  document.addEventListener('keydown', modalEsc);
  root.appendChild(overlay);
  onMount?.(overlay);
  return overlay;
}

export function closeModal() {
  document.getElementById('modal-root').innerHTML = '';
  if (modalEsc) document.removeEventListener('keydown', modalEsc);
  modalEsc = null;
}

export function confirmAction(message, okLabel = 'Delete') {
  return new Promise((resolve) => {
    let decided = false;
    modal({
      title: 'Confirm',
      body: `<p>${esc(message)}</p>`,
      actions: [
        { label: 'Cancel', kind: 'ghost', onClick: () => { decided = true; resolve(false); } },
        { label: okLabel, kind: 'danger', onClick: () => { decided = true; resolve(true); } },
      ],
    });
    const root = document.getElementById('modal-root');
    root.addEventListener('click', (event) => {
      if (event.target === root.querySelector('.overlay') && !decided) resolve(false);
    });
  });
}

export function jsonBlock(value) {
  if (value === null || value === undefined) return '';
  const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  return `<pre>${esc(text.length > 8000 ? `${text.slice(0, 8000)}\n…` : text)}</pre>`;
}

export function emptyState(title, hint) {
  return `<div class="empty"><b>${esc(title)}</b>${esc(hint || '')}</div>`;
}
