// Reasoning effort — how hard the model thinks. One level per agent (the Agents tab,
// `agents.effort`); in a flow a node may pin its own level over the agent's. The
// backend list is `engines/base.EFFORT_LEVELS`; the dropdown and the node rules live
// here, shared by the agent form (agents.js) and the flow editor (flow-canvas.js,
// flow-diagram.js).

export const EFFORT_LEVELS = ['low', 'medium', 'high', 'xhigh', 'max'];

// In a flow a node may pin its own effort over the agent's. What it stores in
// `node.effort`:
//   undefined   — not set yet; treated as the inherit marker (a node written before
//                 this existed follows its agent)
//   INHERIT     — follow the agent definition (what a fresh node starts on)
//   "high"      — pinned on this node, the agent's level is ignored
//   ""          — pinned to the CLI default, also ignoring the agent's level
export const EFFORT_INHERIT = '__agent__';

/**
 * The dropdown markup. `selected` is "", the inherit marker or a level. Without
 * `agentId` (the Agents tab) the list is levels + "CLI default" only; with it
 * (a flow node) "from the agent" comes first — the option nodes start on.
 */
export function effortSelect(id, selected = '', agentId) {
  const value = String(selected || '');
  const sel = (v) => (v === value ? ' selected' : '');
  const inherit = agentId !== undefined
    ? `\n    <option value="${EFFORT_INHERIT}"${sel(EFFORT_INHERIT)}>from the agent${agentId ? '' : ' — pick one first'}</option>`
    : '';
  const levels = EFFORT_LEVELS
    .map((level) => `\n    <option value="${level}"${sel(level)}>${level}</option>`).join('');
  return `<select id="${id}">${inherit}${levels}
    <option value=""${sel('')}>&mdash; CLI default &mdash;</option>
  </select>`;
}

/** What a node's dropdown shows: the inherit marker, a level, or "" (the CLI default). */
export function nodeEffortValue(node) {
  const value = node?.effort;
  // undefined/null: not set yet — a node written before this existed follows its agent
  return (value === undefined || value === null) ? EFFORT_INHERIT : String(value);
}

/** The level a node actually runs with ("" = the CLI decides): its own, else the agent's. */
export function nodeEffortLevel(node, agent) {
  const value = nodeEffortValue(node);
  return value === EFFORT_INHERIT ? (agent?.effort || '') : value;
}