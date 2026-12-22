// Undo and redo for a drawing. DOM-free: the canvas turns what it shows into a string (a
// snapshot) and back again; this module only keeps those snapshots in order.

export function createHistory({ limit = 100 } = {}) {
  let states = [''];
  let at = 0;              // the state on screen
  let open = null;         // merge key of the newest step, while it still takes changes

  const go = (index) => {
    at = index;
    open = null;
    return states[at];
  };

  return {
    /** Start over from `state` — nothing before it can be undone. */
    reset(state) {
      states = [state];
      at = 0;
      open = null;
    },

    /**
     * The drawing now looks like `state`. Changes in a row with the same `merge` key (the
     * keystrokes in one field) make a single step.
     */
    push(state, merge = null) {
      if (state === states[at]) return;
      states.length = at + 1;                    // what could have been redone is gone
      if (merge !== null && merge === open) {
        states[at] = state;
        if (states[at - 1] === state) {          // typed, then taken back
          states.pop();
          at -= 1;
          open = null;
        }
        return;
      }
      states.push(state);
      if (states.length > limit + 1) states.shift();
      at = states.length - 1;
      open = merge;
    },

    /** Replace the present without a step of its own — nothing the user would undo. */
    amend(state) { states[at] = state; },

    /** The next change is a step of its own, whatever its merge key (the field was left). */
    close() { open = null; },

    /** The state to show, or null when there is nowhere to go. */
    undo: () => (at > 0 ? go(at - 1) : null),
    redo: () => (at < states.length - 1 ? go(at + 1) : null),
    canUndo: () => at > 0,
    canRedo: () => at < states.length - 1,
  };
}
