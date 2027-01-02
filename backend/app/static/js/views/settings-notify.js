// Settings → Notifications: this browser, the channels, and what goes where by default.
import { api } from '../api.js';
import { desktopNotifyOn, desktopNotifySupported, setDesktopNotify } from '../desktop-notify.js';
import { inForce, ruleFields, ruleWords, wireRule } from '../notify-rules.js';
import { confirmAction, copyText, esc, fmtTime, formRow, modal, moreMenu, moreOptions, toast } from '../ui.js';

const FORMATS = [['auto', 'Recognise it by the address'], ['ntfy', 'ntfy'], ['slack', 'Slack'],
  ['discord', 'Discord'], ['json', 'Plain JSON']];

export function notifySummary({ channels }) {
  const count = channels.filter((c) => c.enabled).length;
  const on = [desktopNotifyOn() && 'browser', count && `${count} ${count === 1 ? 'channel' : 'channels'}`].filter(Boolean);
  const broken = channels.some((c) => c.enabled && c.last?.error);
  return `<span class="badge ${broken ? 'warn' : on.length ? 'ok' : ''}">${on.join(' + ') || 'off'}</span>`;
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

const KIND_NAMES = { ntfy: 'ntfy', slack: 'Slack', discord: 'Discord', json: 'Webhook' };

/** The format an address is recognised as — the same answer as notifications.detect_format. */
export function kindOf(url, format = 'auto') {
  if (format !== 'auto') return format;
  let host = '';
  try { host = new URL(url).hostname.toLowerCase(); } catch { return 'json'; }
  if (host === 'hooks.slack.com') return 'slack';
  if (['discord.com', 'discordapp.com'].includes(host) && url.includes('/api/webhooks/')) return 'discord';
  return host.split('.')[0] === 'ntfy' ? 'ntfy' : 'json';
}

const hostOf = (url) => { try { return new URL(url).hostname; } catch { return 'no address'; } };

function channelRow(c) {
  const last = c.last;
  return `<div class="notify-channel${c.enabled ? '' : ' is-off'}" data-channel="${esc(c.id)}">
    <label title="${c.enabled ? 'On' : 'Off'}"><input type="checkbox" data-ch-on ${c.enabled ? 'checked' : ''} aria-label="Send to ${esc(c.name)}"></label>
    <span class="notify-channel-name"><b>${esc(c.name)}</b>
      <small class="faint">${KIND_NAMES[c.kind] || 'Webhook'} · ${esc(hostOf(c.url))}${{ bearer: ' · token', basic: ' · login', header: ' · own header' }[c.auth] || ''}${c.answer ? '' : ' · no answering'}</small>
      ${last?.error ? `<small class="notify-error">The last message did not go out (${fmtTime(last.at)}): ${esc(last.error)}</small>` : ''}</span>
    <button type="button" class="btn small" data-ch-test>Send a test</button>
    ${moreMenu([{ label: 'Edit', attrs: 'data-ch-edit', icon: 'settings' }, '-',
    { label: 'Remove', attrs: 'data-ch-remove', icon: 'x', danger: true }])}
  </div>`;
}

const ruleState = (info) => ({ rule: info.rule, inherited: info.base, channels: info.channels });

function channelsHtml(info) {
  const { channels } = info;
  const local = info.link_local
    ? `<div class="notice warn tiny">Links in the messages start with <span class="mono">${esc(info.link_base)}</span>,
        which opens only on this computer. To answer from a phone set <span class="mono">SYQENZA_PUBLIC_URL</span>
        in <span class="mono">.env</span> to an address the phone can reach.</div>`
    : `<p class="tiny faint">Links in the messages start with <span class="mono">${esc(info.link_base)}</span>.</p>`;
  return `<div class="settings-subhead row"><b>Channels</b>
      <button type="button" class="btn small right" id="notify-add">+ Add a channel</button></div>
    ${channels.length ? `<div class="notify-channels">${channels.map(channelRow).join('')}</div>${local}`
    : `<p class="tiny faint">Messages to your phone or a team chat. Simplest: install the free ntfy app, subscribe to a topic
        with a long random name and add its address here. Slack, Discord and any webhook work too, as many as you like.</p>`}
    ${channels.length ? moreOptions('What is sent and where', `<p class="tiny faint mt-0">This holds everywhere. A project, a flow, a plan, a trigger,
        one run or one step can say something else: look for <b>Notifications…</b> in its “⋯” menu.</p>
      ${ruleFields(ruleState(info), 'settings')}
      <div class="settings-card-foot"><button type="button" class="btn primary" id="notify-save-rule">Save</button></div>`,
    [ruleWords(inForce(ruleState(info)), channels, 'settings')]) : ''}`;
}

export function notifyCard(info) {
  return `<div class="card settings-card" id="notify-card" data-settings-card="notify"
      data-icon="bell" data-subtitle="When something waits for you, starts or ends">
    <b>Notifications</b>
    <span class="settings-summary-src" hidden>${notifySummary(info)}</span>
    <label class="settings-feat-row">
      <input type="checkbox" id="notify-browser" ${desktopNotifyOn() ? 'checked' : ''} ${desktopNotifySupported() ? '' : 'disabled'}>
      <span>Show notifications in this browser</span>
    </label>
    ${desktopNotifySupported() ? '' : howToAllow()}
    <hr>
    <div id="notify-body">${channelsHtml(info)}</div>
  </div>`;
}

/** What the server takes: without what it only tells. */
const bare = ({ id, name, url, format, enabled, answer, buttons, auth, auth_name, secret }) => ({
  id, name, url, format, enabled, answer, buttons, auth, auth_name, secret });     // secret: only when just typed

// How a receiver lets the app in: [value, what to pick, the field of the name, the field of the secret].
const AUTHS = [['none', 'Nothing, the address is enough'], ['bearer', 'An access token', '', 'Access token'],
  ['basic', 'A login and a password', 'Login', 'Password'], ['header', 'A header of its own', 'Name of the header', 'Value']];

/** Add or change a channel. `save(channel)` stores it. */
function editChannel(channel, save) {
  const fresh = !channel;
  const c = channel || { name: '', url: '', format: 'auto', enabled: true, answer: true, buttons: false, auth: 'none', auth_name: '' };
  const read = (root) => ({
    ...bare(c), name: root.querySelector('#nc-name').value.trim(), url: root.querySelector('#nc-url').value.trim(),
    format: root.querySelector('#nc-format').value, answer: root.querySelector('#nc-answer').checked,
    buttons: root.querySelector('#nc-buttons').checked, auth: root.querySelector('#nc-auth').value,
    auth_name: root.querySelector('#nc-auth-name').value.trim(), secret: root.querySelector('#nc-secret').value || null,
  });
  const checked = (root) => {
    const now = read(root);
    if (!/^https?:\/\/\S+$/.test(now.url)) throw new Error('Enter an address that starts with https:// or http://');
    return now;
  };
  modal({
    title: fresh ? 'New channel' : `Channel: ${c.name}`,
    body: `${formRow({ label: 'Address', control: `<input type="url" id="nc-url" autocomplete="off" spellcheck="false"
          placeholder="https://ntfy.sh/a-name-nobody-guesses" value="${esc(c.url)}">`,
      hint: 'An ntfy topic, an incoming webhook of Slack or Discord, or any address that takes JSON.' })}
      ${formRow({ label: 'Name', control: `<input type="text" id="nc-name" maxlength="80" value="${esc(c.name)}" placeholder="My phone">` })}
      <div id="nc-auth-box">
        ${formRow({ label: 'To send there it needs', control: `<select id="nc-auth">${AUTHS.map(([value, label]) =>
    `<option value="${value}" ${c.auth === value ? 'selected' : ''}>${label}</option>`).join('')}</select>` })}
        <div class="two" id="nc-auth-fields">
          <label class="field" id="nc-auth-name-row"><span class="lbl"></span><input type="text" id="nc-auth-name" autocomplete="off" spellcheck="false" maxlength="200" value="${esc(c.auth_name)}"></label>
          <label class="field"><span class="lbl" id="nc-secret-label"></span><input type="password" id="nc-secret" autocomplete="new-password"></label>
        </div>
      </div>
      <label class="settings-feat-row"><input type="checkbox" id="nc-answer" ${c.answer ? 'checked' : ''}>
        <span>Can answer from the message <span class="muted tiny">— approve, allow more money or merge without logging in.
          Whoever sees the message can do it, so leave it off for a channel with many people.</span></span></label>
      <label class="settings-feat-row" id="nc-buttons-row"><input type="checkbox" id="nc-buttons" ${c.buttons ? 'checked' : ''}>
        <span>Approve and Reject right in the message <span class="muted tiny">— one tap, without opening the page first. A merge always opens the page.</span></span></label>
      ${moreOptions('Format of the message', formRow({ label: 'Format', control: `<select id="nc-format">
        ${FORMATS.map(([value, label]) => `<option value="${value}" ${c.format === value ? 'selected' : ''}>${label}</option>`).join('')}
      </select>` }), c.format === 'auto' ? [] : ['changed'])}`,
    actions: [
      { label: 'Send a test', kind: '', onClick: async (root) => { await sendTest(checked(root)); return false; } },
      { label: 'Cancel', kind: 'ghost' },
      { label: fresh ? 'Add' : 'Save', kind: 'primary', onClick: (root) => save(checked(root)) },
    ],
    onMount: (root) => {
      const answer = root.querySelector('#nc-answer');
      let touched = !fresh;
      const follow = () => {
        const kind = kindOf(root.querySelector('#nc-url').value.trim(), root.querySelector('#nc-format').value);
        // A Slack or Discord channel usually has other people in it.
        if (!touched) answer.checked = !['slack', 'discord'].includes(kind);
        root.querySelector('#nc-buttons-row').hidden = kind !== 'ntfy' || !answer.checked;
        // The address of a Slack or Discord webhook is its token.
        root.querySelector('#nc-auth-box').hidden = ['slack', 'discord'].includes(kind);
        const [auth, , nameLabel, secretLabel] = AUTHS.find(([value]) => value === root.querySelector('#nc-auth').value);
        root.querySelector('#nc-auth-fields').hidden = auth === 'none';
        root.querySelector('#nc-auth-name-row').hidden = !nameLabel;
        root.querySelector('#nc-auth-name-row .lbl').textContent = nameLabel || '';
        root.querySelector('#nc-auth-name').placeholder = auth === 'header' ? 'X-Api-Key' : '';
        root.querySelector('#nc-secret-label').textContent = secretLabel || '';
        root.querySelector('#nc-secret').placeholder = c.secret_hint && auth === c.auth ? `saved: ${c.secret_hint}`
          : auth === 'bearer' && kind === 'ntfy' ? 'tk_…' : '';
      };
      answer.onchange = () => { touched = true; follow(); };
      root.querySelector('#nc-url').oninput = follow;
      root.querySelector('#nc-format').onchange = follow;
      root.querySelector('#nc-auth').onchange = follow;
      follow();
      root.querySelector('#nc-url').focus();
    },
  });
}

async function sendTest(channel) {
  const { ok, error } = await api.post('/api/system/notifications/test', bare(channel));
  toast(ok ? 'Sent — check if it arrived' : `It did not go out: ${error}`, ok ? 'ok' : 'err');
}

export function wireNotifyCard(root, setSummary, info) {
  const card = root.querySelector('#notify-card');
  if (!card) return;
  const body = card.querySelector('#notify-body');

  const draw = () => {
    const open = body.querySelector('details.options')?.open;
    body.innerHTML = channelsHtml(info);
    const fold = body.querySelector('details.options');
    if (fold) fold.open = Boolean(open);
    setSummary('notify', notifySummary(info));
    wire();
  };
  const store = async (channels, rule = info.rule) => {
    info = await api.patch('/api/system/notifications', { channels: channels.map(bare), rule });
    draw();
  };
  const guarded = (work) => async (event) => {
    const el = event.currentTarget;
    el.disabled = true;
    try { await work(el); } catch (err) { toast(err.message || 'Could not save', 'err'); draw(); }
    el.disabled = false;
  };

  function wire() {
    body.querySelector('#notify-add').onclick = () => editChannel(null, async (channel) => {
      await store([...info.channels, channel]);
      toast('Channel added', 'ok');
    });
    body.querySelectorAll('[data-channel]').forEach((row) => {
      const channel = info.channels.find((c) => c.id === row.dataset.channel);
      const replace = (next) => store(info.channels.map((c) => (c.id === channel.id ? next : c)));
      row.querySelector('[data-ch-on]').onchange = guarded((el) => replace({ ...channel, enabled: el.checked }));
      row.querySelector('[data-ch-test]').onclick = guarded(async () => {
        await sendTest(channel);
        info = await api.get('/api/system/notifications');
        draw();
      });
      row.querySelector('[data-ch-edit]').onclick = () => editChannel(channel, async (next) => {
        await replace(next);
        toast('Channel saved', 'ok');
      });
      row.querySelector('[data-ch-remove]').onclick = guarded(async () => {
        if (!(await confirmAction(`Remove “${channel.name}”? Whatever sends only there goes to the other channels again.`, 'Remove'))) return;
        await store(info.channels.filter((c) => c.id !== channel.id));
        toast('Channel removed', 'ok');
      });
    });
    if (!info.channels.length) return;
    const fields = wireRule(body, ruleState(info), 'settings', (words) => {
      body.querySelector('details.options > summary > small').textContent = words;
    });
    body.querySelector('#notify-save-rule').onclick = async () => {
      try {
        await store(info.channels, fields.read());
        toast('Notifications saved', 'ok');
      } catch (err) { toast(err.message || 'Could not save', 'err'); }     // keeps what is ticked
    };
  }
  wire();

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
    setSummary('notify', notifySummary(info));
  };
}
