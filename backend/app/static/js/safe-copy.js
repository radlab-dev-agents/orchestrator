// "Safe copy and merging": the same fields in the settings of a flow, in its Run window and on
// a block of a plan. The closer place wins (services/run_settings.py); what it does not change
// is as in the flow.
import { esc } from './ui.js';

const SWITCHES = ['isolate', 'isolate_agents', 'merge_on_finish'];
const WORDS = {
  isolate: ['Work on a separate copy', '(git worktree — your files stay untouched)'],
  isolate_agents: ['Give every agent its own copy', '(joined after each step)'],
  merge_on_finish: ['Merge the result when the run succeeds', '(only if the branch has not moved)'],
};
const ID = { isolate: 'isolate', isolate_agents: 'isolate-agents', merge_on_finish: 'merge-on-finish' };

/** An own copy for every agent and a merge both need a copy of the run. */
const whole = (copy) => ({ ...copy, isolate: Boolean(copy.isolate || copy.isolate_agents || copy.merge_on_finish) });

/** What a run of this flow does when its start says `own`. */
export const copyFor = (flow, own = {}) => whole({
  isolate: false, isolate_agents: false, merge_on_finish: false, target_branch: flow?.target_branch || '',
  ...(flow?.graph?.safe_copy || {}), ...own,
});

/** What of `copy` has to be said, because above it is different. An empty branch says nothing. */
export const copySaid = (copy, above) => Object.fromEntries([...SWITCHES, 'target_branch']
  .filter((name) => copy[name] !== above[name] && !(name === 'target_branch' && !copy[name]))
  .map((name) => [name, copy[name]]));

/** One line: where the run works and what happens with the result. */
export function copyWords(copy) {
  if (!copy.isolate) return 'in the project folder';
  const branch = copy.target_branch;
  return [copy.isolate_agents ? 'a copy for every agent' : 'separate copy',
    copy.merge_on_finish ? (branch ? `merged into ${branch}` : '⚠ no branch to merge into')
      : branch && `from ${branch}`].filter(Boolean).join(', ');
}

/** The fields; `p` begins their ids. `branch`: what is typed, `hint`: what holds when nothing is. */
export const copyFields = (p, copy, { branch = '', placeholder = '', hint = '' } = {}) => `
  ${SWITCHES.map((name) => `<label class="field flex gap-8 items-center">
    <input type="checkbox" id="${p}-${ID[name]}" class="w-auto" ${copy[name] ? 'checked' : ''}>
    <span>${WORDS[name][0]} <span class="muted tiny">${WORDS[name][1]}</span></span></label>`).join('')}
  <label class="field" id="${p}-target-row">
    <span class="lbl">Branch to start from and merge into</span>
    <input type="text" id="${p}-target-branch" value="${esc(branch)}" placeholder="${esc(placeholder || 'the current one')}">
    ${hint ? `<span class="hint">${esc(hint)}</span>` : ''}</label>`;

/** Makes them work. Gives `read()`: the switches, and the branch as it is typed. */
export function wireCopy(root, p, onChange = () => {}) {
  const box = (name) => root.querySelector(`#${p}-${ID[name]}`);
  const branch = root.querySelector(`#${p}-target-branch`);
  const needs = () => box('isolate_agents').checked || box('merge_on_finish').checked;
  const sync = () => {
    if (needs()) box('isolate').checked = true;      // and it stays, whoever needed it
    box('isolate').disabled = needs();
  };
  sync();
  const read = () => ({ ...Object.fromEntries(SWITCHES.map((name) => [name, box(name).checked])),
    target_branch: branch.value.trim() });
  box('isolate').addEventListener('change', () => onChange(read()));
  ['isolate_agents', 'merge_on_finish'].forEach((name) => {
    box(name).addEventListener('change', () => { sync(); onChange(read()); });
  });
  branch.addEventListener('input', () => onChange(read()));
  branch.addEventListener('change', () => onChange(read()));
  return { read };
}

/**
 * What the flow after `name` would not see of its changes, or "". Each works as its own
 * settings say, so the work goes over only when it is merged into the branch the next starts from.
 */
export function copyGap(name, before, after) {
  if (before.isolate && !before.merge_on_finish) {
    return `“${name}” keeps its changes on its own copy until you merge them, so this flow does not see them.`;
  }
  if (!after.isolate) return '';
  if (!before.isolate) {
    return `“${name}” works in the project folder. This flow starts from a branch, so it sees only what was committed there.`;
  }
  return before.target_branch === after.target_branch ? ''
    : `“${name}” merges into ${before.target_branch || '(no branch)'}, but this flow starts from ${after.target_branch || 'the current branch'}, so it may not see those changes.`;
}
