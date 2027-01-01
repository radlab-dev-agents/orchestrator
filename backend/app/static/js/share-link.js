// "Share…" of a flow: a link for somebody on the same network that holds this one flow for a
// few minutes. The rest of the app stays on this computer (services/share_links.py).
import { api } from './api.js';
import { copyText, esc, formRow, icon, modal, toast } from './ui.js';

const MINUTES = [[5, '5 minutes'], [10, '10 minutes'], [30, '30 minutes'], [60, 'An hour']];

const startHtml = (last) => `
  ${last?.state === 'fetched' ? `<div class="notice ok mb-12">${icon('check', 13)} Fetched by ${esc(last.fetched_by)}. The link no longer works.</div>` : ''}
  ${last?.state === 'expired' ? '<div class="notice warn mb-12">The time of the last link is up. Nobody fetched the flow.</div>' : ''}
  <p class="mt-0">Somebody on the same network gets this one flow with a link: its steps, prompts and commands, without your
    agents, keys and files. The rest of Syqenza stays out of reach.</p>
  ${formRow({ label: 'The link works for', control: `<select id="share-minutes">${MINUTES.map(([value, label]) =>
    `<option value="${value}" ${value === 10 ? 'selected' : ''}>${label}</option>`).join('')}</select>`,
    hint: 'It stops earlier, as soon as the flow has been fetched once. Somebody further away? Use <b>Save as a file</b> in the ⋯ menu.' })}
  <button type="button" class="btn primary" id="share-start">${icon('link', 13)} Make a link</button>`;

const openHtml = (link) => `
  ${link.links.map((url, n) => `<label class="field"><span class="lbl">${n ? 'The same in another network of this computer' : 'Link to this flow'}</span>
    <span class="row gap-6"><input type="text" readonly class="mono flex1" data-share-link value="${esc(url)}">
      <button type="button" class="btn${n ? '' : ' primary'}" data-share-copy="${esc(url)}">Copy</button></span></label>`).join('')}
  <p class="tiny muted">In their Syqenza: <b>Flows → Ready-made</b>, paste the link, <b>Look</b>. In a browser it saves a file, which
    <b>Open a file</b> takes there.</p>
  <p class="tiny faint">The link travels unencrypted, so use it in a network you trust. When they cannot reach it, a firewall on this
    computer may be in the way: let port ${esc(new URL(link.links[0]).port || '80')} in.</p>
  <div class="row gap-8"><span class="tiny" id="share-left" role="timer"></span>
    <button type="button" class="btn right" id="share-stop">Stop sharing</button></div>`;

export async function openShareDialog(flowId, flowName) {
  const address = `/api/flows/${flowId}/share-link`;
  let link = null;
  try { link = await api.get(address); } catch (err) { toast(err.message || 'Could not open the window', 'err'); return; }
  let timer = null;
  let polled = 0;
  modal({
    title: flowName ? `Share “${flowName}”` : 'Share this flow',
    body: '<div id="share-box"></div>',
    // Closing the window leaves the link working: it is often closed to go and send it.
    actions: [{ label: 'Close', kind: 'ghost' }],
    onClose: () => clearInterval(timer),
    onMount: (overlay) => {
      const box = overlay.querySelector('#share-box');
      const run = (btn, job) => {
        btn.onclick = async () => {
          btn.disabled = true;
          try { link = await job(); paint(); } catch (err) { btn.disabled = false; toast(err.message || 'It did not work', 'err'); }
        };
      };
      const left = () => {
        const seconds = Math.max(0, Math.round((Date.parse(link.until) - Date.now()) / 1000));
        box.querySelector('#share-left').textContent = `Works for ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')} more, or until it is fetched`;
      };
      const paint = () => {
        const open = link?.state === 'open';
        box.innerHTML = open ? openHtml(link) : startHtml(link);
        if (!open) {
          run(box.querySelector('#share-start'), () => api.post(address, { minutes: Number(box.querySelector('#share-minutes').value) }));
          return;
        }
        left();
        run(box.querySelector('#share-stop'), () => api.del(address));
        box.querySelectorAll('[data-share-copy]').forEach((btn) => {
          btn.onclick = async () => {
            const done = await copyText(btn.dataset.shareCopy);
            toast(done ? 'Copied' : 'Select the link and copy it by hand', done ? 'ok' : 'err');
          };
        });
        box.querySelectorAll('[data-share-link]').forEach((el) => { el.onfocus = () => el.select(); });
      };
      paint();
      timer = setInterval(async () => {
        if (link?.state !== 'open') return;
        left();
        polled += 1;
        if (polled % 2) return;
        try {
          const now = await api.get(address);
          if (now && now.state !== 'open' && link?.state === 'open') { link = now; paint(); }
        } catch { /* the next tick asks again */ }
      }, 1000);
    },
  });
}
