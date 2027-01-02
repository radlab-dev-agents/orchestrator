// Which env sets belong to an agent, judging by their names: "Claude envs" for agents that
// run Claude Code, "Backend dev keys" for the agent called Backend dev. The same rule as
// `services/env_match.py` (a test holds the two together).
const ENGINES = ['claude', 'codex', 'copilot', 'qwen', 'opencode', 'gemini'];
const MIN_NAME = 3;           // an agent called "UI" would match half of the sets

const words = (text) => String(text || '').replace(/([a-z0-9])([A-Z])/g, '$1 $2')
  .toLowerCase().match(/[\p{L}\p{N}]+/gu) || [];

export function envBelongs(setName, engine, agentName = '') {
  const found = words(setName);
  const joined = found.join('');                       // "Open Code" = "opencode"
  const named = ENGINES.filter((name) => joined.includes(name));
  if (named.includes(engine)) return true;
  const mine = words(agentName);
  if (mine.join('').length < MIN_NAME || (named.length && ENGINES.includes(engine))) return false;
  return found.some((_, i) => mine.every((word, j) => found[i + j] === word));
}

/** Ids of the sets ({id, name}) that go with this agent, in the given order. */
export const matchingEnvs = (sets, engine, agentName = '') => (sets || [])
  .filter((set) => envBelongs(set.name, engine, agentName)).map((set) => set.id);

/** Id of the set asked for by its id or, as a model sometimes does, by its name. */
export function findEnv(sets, asked) {
  const name = String(asked || '').trim().toLowerCase();
  const rows = sets || [];
  return (rows.find((set) => set.id === asked) || rows.find((set) => set.name.trim().toLowerCase() === name))?.id;
}

/** Variables that several of these sets hold: the agent gets the value of the last one. */
export function sharedKeys(sets) {
  const seen = new Set();
  const twice = new Set();
  for (const set of sets) {
    for (const item of set.vars || []) {
      const key = typeof item === 'string' ? item : item.key;
      (seen.has(key) ? twice : seen).add(key);
    }
  }
  return [...twice];
}

/**
 * Ticks that follow the engine and the name, until the user touches one. `boxes` are the
 * checkboxes (value = id of the set), `read()` gives {engine, name}. A new agent starts with
 * its sets ticked; an existing one keeps what it has and changes only with its engine or name.
 * Returns the function to call when one of them changed.
 */
export function followEnvs(boxes, sets, read, { fresh = true, onChange } = {}) {
  const touched = new Set();
  const wanted = () => { const { engine, name } = read(); return new Set(matchingEnvs(sets, engine, name)); };
  let before = fresh ? new Set() : wanted();
  const follow = () => {
    const now = wanted();
    for (const box of boxes) {
      if (touched.has(box.value) || now.has(box.value) === before.has(box.value)) continue;
      box.checked = now.has(box.value);
    }
    before = now;
    onChange?.();
  };
  boxes.forEach((box) => box.addEventListener('change', () => { touched.add(box.value); onChange?.(); }));
  follow();
  return follow;
}
