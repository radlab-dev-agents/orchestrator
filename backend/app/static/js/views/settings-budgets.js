// Settings → Spending: a limit for the month, one for each run, and what tokens cost
// for engines that do not say it themselves.
import { api } from '../api.js';
import { esc, formRow, helpLink, money, moreOptions, toast } from '../ui.js';

export function budgetSummary(info) {
  const spent = money(info.month_spent);
  if (!info.month_limit) return `<span class="badge">${spent} this month</span>`;
  const over = info.month_spent >= info.month_limit;
  return `<span class="badge ${over ? 'err' : 'ok'}">${spent} of ${money(info.month_limit)} this month</span>`;
}

const amount = (id, value) => `<input type="number" id="${id}" min="0" step="any" inputmode="decimal"
  placeholder="no limit" value="${value || ''}">`;

function pricesHtml(info) {
  const row = (name) => {
    const price = info.prices[name] || {};
    const cell = (side, label) => `<input type="number" min="0" step="any" class="w-96" placeholder="${side}"
      data-price="${esc(name)}" data-side="${side}" value="${price[side] || ''}" aria-label="${esc(name)}: ${label}">`;
    return `<div class="row gap-8 mt-6"><span class="flex1">${esc(name)}</span>
      ${cell('in', 'dollars per million tokens in')}${cell('out', 'dollars per million tokens out')}</div>`;
  };
  return `<p class="tiny faint">These engines report tokens but no price, so without one their work counts as $0.
    Dollars per million tokens, in and out:</p>${info.unpriced_engines.map(row).join('')}
    <p class="tiny faint mt-8">Copilot and custom commands report no usage at all, so the limits do not see them.</p>`;
}

export function budgetCard(info) {
  return `<div class="card settings-card" id="budget-card" data-settings-card="budgets"
      data-icon="coin" data-subtitle="How much the agents may spend">
    <b>Spending</b>
    <span class="settings-summary-src" hidden>${budgetSummary(info)}</span>
    <p class="tiny faint settings-card-intro">At a limit no new work starts and you are asked whether to go on.
      What already runs is finished first, so the sum can end a little higher.
      ${helpLink('spending', 'What the limits cannot see')}</p>
    ${formRow({ label: 'Limit for a month (USD)', control: amount('budget-month', info.month_usd),
    hint: `Chats and flows together. This month so far: ${money(info.month_spent)}.${
      info.month_limit > info.month_usd ? ` You raised this month to ${money(info.month_limit)}.` : ''}` })}
    ${formRow({ label: 'Limit for one run of a flow (USD)', control: amount('budget-run', info.run_usd),
    hint: 'A flow can have its own in its settings.' })}
    ${info.unpriced_engines.length ? moreOptions('Prices of tokens', pricesHtml(info),
    Object.keys(info.prices)) : ''}
    <div class="settings-card-foot"><button type="button" class="btn primary" id="budget-save">Save</button></div>
  </div>`;
}

export function wireBudgetCard(root, setSummary) {
  const card = root.querySelector('#budget-card');
  if (!card) return;
  card.querySelector('#budget-save').onclick = async () => {
    const prices = {};
    card.querySelectorAll('[data-price]').forEach((input) => {
      const value = Number(input.value) || 0;
      if (value) (prices[input.dataset.price] ||= {})[input.dataset.side] = value;
    });
    try {
      const info = await api.patch('/api/system/budgets', {
        month_usd: Number(card.querySelector('#budget-month').value) || 0,
        run_usd: Number(card.querySelector('#budget-run').value) || 0,
        prices,
      });
      setSummary('budgets', budgetSummary(info));
      toast('Limits saved', 'ok');
    } catch (err) { toast(err.message || 'Could not save the limits', 'err'); }
  };
}
