// The secret of a webhook trigger. Only its hash is stored, so it can be read exactly
// once — in the window that opens when it is made.
import { api } from './api.js';
import { confirmAction, esc, modal, toast } from './ui.js';

/** The URL and the secret to give to whoever calls the hook. */
export function showHookSecret({ title, hookPath, secret, onClose }) {
  modal({
    title,
    body: `<p class="muted tiny">Point your git host at this URL and pass the secret
      in <code>X-Trigger-Secret</code> (or <code>?secret=</code>):</p>
      <input readonly value="${esc(location.origin + hookPath)}" style="width:100%" onclick="this.select()">
      <input readonly value="${esc(secret)}" style="width:100%;margin-top:8px" onclick="this.select()">`,
    actions: [{ label: 'OK', kind: 'primary' }],
    onClose,
  });
}

/**
 * Asks first, then replaces the secret of `trigger` and shows the new one. `onClose` runs
 * once the user is done with these windows — also when nothing was changed.
 */
export async function renewHookSecret(trigger, { onClose } = {}) {
  const sure = await confirmAction(
    `New secret for “${trigger.name || trigger.id.slice(0, 8)}”? The current one stops working `
    + 'at once — whoever calls this webhook needs the new one.', 'New secret');
  if (!sure) { onClose?.(); return; }
  try {
    const renewed = await api.post(`/api/triggers/${trigger.id}/secret`);
    showHookSecret({
      title: 'New webhook secret — shown ONCE',
      hookPath: renewed.hook_path, secret: renewed.secret, onClose,
    });
  } catch (err) {
    toast(err.message || 'Could not make a new secret', 'err');
    onClose?.();
  }
}
