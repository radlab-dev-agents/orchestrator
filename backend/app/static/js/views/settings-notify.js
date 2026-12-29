// Settings → Notifications: this browser, and one address for everything else.
import { api } from '../api.js';
import { desktopNotifyOn, desktopNotifySupported, setDesktopNotify } from '../desktop-notify.js';
import { copyText, esc, formRow, moreOptions, toast } from '../ui.js';

const FORMATS = [['auto', 'Recognise it by the address'], ['ntfy', 'ntfy'], ['slack', 'Slack'],
  ['discord', 'Discord'], ['json', 'Plain JSON']];

export function notifySummary(url) {
  const on = [desktopNotifyOn() && 'browser', url && 'phone'].filter(Boolean);
  return `<span class="badge ${on.length ? 'ok' : ''}">${on.join(' + ') || 'off'}</span>`;
}

const copyLine = (text) => `<span class="copy-line"><code>${esc(text)}</code>
  <button type="button" class="btn small" data-copy-text="${esc(text)}">Copy</button></span>`;

/** Opened at a plain http address of another computer: the two ways to get notifications
 *  there, with the address and the commands of this very installation filled in. */
function howToAllow() {
  if (window.isSecureContext) return '<p class="tiny faint">This browser has no notifications.</p>';
  const port = location.port || '80';
  const here = Number(port) < 1024 ? '8080' : port;     // lower ones need an administrator
  const local = `http://localhost:${here}`;
  return `<p class="tiny faint">The browser allows them only over https or on localhost, and this page is at
      <span class="mono">${esc(location.origin)}</span>. Two ways around it:</p>
    ${moreOptions('Allow this address in the browser (Chrome, Edge)', `<ol class="steps tiny">
        <li>Open this address in a new tab: ${copyLine('chrome://flags/#unsafely-treat-insecure-origin-as-secure')}</li>
        <li>Paste this into the box there and choose <b>Enabled</b>: ${copyLine(location.origin)}</li>
        <li>Restart the browser with the button that appears, come back here and turn the switch on.</li>
      </ol>
      <p class="tiny faint">The connection stays unencrypted, so do this only in a network you trust.</p>`)}
    ${moreOptions('Use an SSH tunnel (any browser)', `<ol class="steps tiny">
        <li>Run this on the computer you are at, with your login on the other one, and leave it open:
          ${copyLine(`ssh -N -L ${here}:127.0.0.1:${port} LOGIN@${location.hostname}`)}</li>
        <li>Open the app here instead: ${copyLine(local)}</li>
        <li>Turn the switch on there. The browser takes it for a new page, so it may ask for the app token again.</li>
      </ol>
      <p class="tiny faint">The other computer must run an SSH server. The connection is encrypted.</p>`)}`;
}

export function notifyCard(info) {
  const local = info.link_local
    ? `<div class="notice warn tiny">Links in the messages start with <span class="mono">${esc(info.link_base)}</span>,
        which opens only on this computer. To answer from a phone set <span class="mono">SYQENZA_PUBLIC_URL</span>
        in <span class="mono">.env</span> to an address the phone can reach.</div>`
    : `<p class="tiny faint">Links in the messages start with <span class="mono">${esc(info.link_base)}</span>.</p>`;
  return `<div class="card settings-card" id="notify-card" data-settings-card="notify"
      data-icon="approval" data-subtitle="When something waits for your decision">
    <b>Notifications</b>
    <span class="settings-summary-src" hidden>${notifySummary(info.url)}</span>
    <label class="settings-feat-row">
      <input type="checkbox" id="notify-browser" ${desktopNotifyOn() ? 'checked' : ''} ${desktopNotifySupported() ? '' : 'disabled'}>
      <span>Show notifications in this browser</span>
    </label>
    ${desktopNotifySupported() ? '' : howToAllow()}
    ${moreOptions('Send to my phone or a chat', `${formRow({ label: 'Address', control: `<input type="url" id="notify-url" autocomplete="off" spellcheck="false"
        placeholder="https://ntfy.sh/a-name-nobody-guesses" value="${esc(info.url)}">`,
      hint: 'Simplest: install the free ntfy app, subscribe to a topic with a long random name and paste its address. '
        + 'Slack and Discord webhooks work too.' })}
    ${local}
    <p class="tiny faint">Each message has a link to that one decision. Whoever has the link can answer it, without logging in.</p>
    ${moreOptions('Format of the message', formRow({ label: 'Format', control: `<select id="notify-format">
        ${FORMATS.map(([value, label]) => `<option value="${value}" ${info.format === value ? 'selected' : ''}>${label}</option>`).join('')}
      </select>` }), info.format === 'auto' ? [] : ['changed'])}
    <div class="settings-card-foot">
      <button type="button" class="btn" id="notify-test">Send a test</button>
      <button type="button" class="btn primary" id="notify-save">Save</button>
    </div>`, [info.url && 'on'])}
  </div>`;
}

export function wireNotifyCard(root, setSummary) {
  const card = root.querySelector('#notify-card');
  if (!card) return;
  const url = card.querySelector('#notify-url');
  const save = async () => {
    const info = await api.patch('/api/system/notifications',
      { url: url.value.trim(), format: card.querySelector('#notify-format').value });
    setSummary('notify', notifySummary(info.url));
  };
  card.querySelectorAll('[data-copy-text]').forEach((btn) => {
    btn.onclick = async () => {
      const ok = await copyText(btn.dataset.copyText);
      toast(ok ? 'Copied' : 'Select the text and copy it by hand', ok ? 'ok' : 'err');
    };
  });
  card.querySelector('#notify-browser').onchange = async (event) => {
    const box = event.target;
    const wanted = box.checked;
    box.checked = await setDesktopNotify(wanted);
    if (wanted && !box.checked) toast('The browser does not allow notifications from this page', 'err');
    setSummary('notify', notifySummary(url.value.trim()));
  };
  card.querySelector('#notify-save').onclick = async () => {
    try {
      await save();
      toast('Notifications saved', 'ok');
    } catch (err) { toast(err.message || 'Could not save the address', 'err'); }
  };
  card.querySelector('#notify-test').onclick = async (event) => {
    const btn = event.currentTarget;
    if (!url.value.trim()) { toast('Enter an address first', 'err'); url.focus(); return; }
    btn.disabled = true;
    try {
      await save();                 // the test goes to what is typed, not to what was saved before
      const { ok, error } = await api.post('/api/system/notifications/test');
      toast(ok ? 'Sent — check your phone' : `It did not go out: ${error}`, ok ? 'ok' : 'err');
    } catch (err) { toast(err.message || 'Could not send the test', 'err'); }
    btn.disabled = false;
  };
}
