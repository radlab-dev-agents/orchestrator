// The settings of a drafted flow, as its card shows them and the save sends them: the effort
// of the whole flow, and for every new agent its environments and its own effort. What is not
// shown is not decided in silence: the same rules as POST /flow-draft/apply.
import { findEnv, matchingEnvs, sharedKeys } from '../env-match.js';
import { esc, icon } from '../ui.js';
import { EFFORT_LEVELS } from './effort.js';

const level = (value) => {
  const text = String(value || '').trim().toLowerCase();
  return EFFORT_LEVELS.includes(text) ? text : '';
};

/** Env sets and effort of a new agent: what was changed on the card, else what fits. */
export function agentSettings(def, envSets, edited = {}) {
  const named = matchingEnvs(envSets, def.engine || 'claude', def.name);
  const asked = [...new Set((def.env_set_ids || []).map((id) => findEnv(envSets, id)).filter(Boolean))];
  // a later set wins: what the draft asked for comes after what fits by name
  return { env: edited.env || [...named.filter((id) => !asked.includes(id)), ...asked],
    effort: edited.effort ?? level(def.effort) };
}

/** The effort a step will run with ("" = the default of the CLI). `existing`: name -> agent. */
export function stepEffort(node, { draft, general, settingsOf, agentById, agentByName }) {
  if ((node.kind || 'agent') !== 'agent') return '';
  const own = level(node.effort);
  if (own) return own;
  const def = node.agent_key && (draft.definitions?.agents || []).find((a) => a.key === node.agent_key);
  if (def) return settingsOf(def).effort || general || agentByName(def.name)?.effort || '';
  return general || agentById(node.agent_id)?.effort || '';
}

const levels = (selected, none) => [['', none], ...EFFORT_LEVELS.map((v) => [v, v])]
  .map(([value, label]) => `<option value="${value}"${value === selected ? ' selected' : ''}>${esc(label)}</option>`).join('');

export const effortPick = (attrs, selected, none, title) =>
  `<label class="draft-effort" title="${esc(title)}">${icon('bolt', 11)} Effort
    <select ${attrs}>${levels(selected, none)}</select></label>`;

/** The line under a new agent: its environments to tick and its effort. */
export function agentSettingsHtml(def, { envSets, settings, general }) {
  const chosen = settings.env.map((id) => envSets.find((set) => set.id === id)).filter(Boolean);
  const twice = sharedKeys(chosen);
  const unknown = (def.env_set_ids || []).filter((id) => !findEnv(envSets, id));
  return `<div class="draft-agent-set" data-agent-set="${esc(def.key)}">
    <span class="tiny faint">Environments</span>
    ${envSets.length ? envSets.map((set) => `<label class="chip${settings.env.includes(set.id) ? ' on' : ''}"
      title="${esc((set.vars || []).join(', ') || 'empty')}"><input type="checkbox" data-agent-env="${esc(set.id)}"${
  settings.env.includes(set.id) ? ' checked' : ''}> ${esc(set.name)}</label>`).join('')
    : '<span class="tiny faint">none yet</span>'}
    ${effortPick('data-agent-effort', settings.effort, general ? `as the flow (${general})` : 'default', 'How hard this agent thinks')}
    ${twice.length ? `<span class="tiny warn-text">${esc(twice.join(', '))}: in more than one of them, “${esc(chosen.at(-1).name)}” wins where it has a value</span>` : ''}
    ${unknown.length ? `<span class="tiny warn-text">No such env set: ${esc(unknown.join(', '))}</span>` : ''}
  </div>`;
}

/** What else the draft sets for this agent, in words; only what differs from the usual. */
export function agentFacts(def, runners = []) {
  return [
    def.permission_preset && def.permission_preset !== 'safe-edit' && `permissions: ${def.permission_preset}`,
    def.runner_id && `on ${runners.find((r) => r.id === def.runner_id)?.name || 'another machine'}`,
    def.max_turns === 0 ? 'no step limit' : `at most ${def.max_turns ?? 40} steps per answer`,
    def.max_budget_usd && `$${def.max_budget_usd} per answer`,
    def.turn_timeout_s && def.turn_timeout_s !== 1800 && `${def.turn_timeout_s} s`,
    def.isolate_worktree === false && 'works on your files directly',
    def.approval_bridge && 'asks before commands',
  ].filter(Boolean).join(' · ');
}
