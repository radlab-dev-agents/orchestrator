// Reordering steps on the canvas — the graph arithmetic, with no DOM, so it can be
// checked on its own (`backend/tests/test_reorder_js.py`).
//
// One rule covers every reorder: **the drawing keeps its shape, the steps change places.**
// Arrows, their conditions, the positions and a node's `join` belong to the *place*; the
// step itself (its key, prompt, agent, group) is what moves. So a reorder is always a
// permutation — it cannot create a cycle or lose an arrow, and dragging the card back
// restores the graph.

/** The arrows a run follows — a link to a note is an annotation, not a transition. */
function transitions(graph) {
  const notes = new Set(graph.nodes.filter((n) => n.kind === 'note').map((n) => n.key));
  return graph.edges.filter((e) => !notes.has(e.from) && !notes.has(e.to));
}

/**
 * The straight run `key` sits on, first to last: each link of it is the only arrow out of
 * one node and the only arrow into the next, so a fork or a join ends the run.
 */
export function lineOf(graph, key) {
  const edges = transitions(graph);
  const into = (k) => edges.filter((e) => e.to === k);
  const outOf = (k) => edges.filter((e) => e.from === k);
  const line = [key];
  for (let head = key; into(head).length === 1;) {
    const previous = into(head)[0].from;
    if (line.includes(previous) || outOf(previous).length !== 1) break;
    line.unshift(previous);
    head = previous;
  }
  for (let tail = key; outOf(tail).length === 1;) {
    const next = outOf(tail)[0].to;
    if (line.includes(next) || into(next).length !== 1) break;
    line.push(next);
    tail = next;
  }
  return line;
}

export function moveItem(list, from, to) {
  const next = [...list];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

/** `{old occupant → new occupant}` for the places of `before`, now filled as `after`. */
export function mappingOf(before, after) {
  return new Map(before.map((key, i) => [key, after[i]]).filter(([was, now]) => was !== now));
}

/**
 * What dropping the card `dragged` on the card `target` means in a flow. On the same line
 * it takes that place and the cards in between shift by one; across lines the two swap.
 * Null when there is nothing to reorder: a note or an unconnected card is simply moved.
 */
export function dropOn(graph, dragged, target) {
  const connected = new Set(transitions(graph).flatMap((e) => [e.from, e.to]));
  if (dragged === target || !connected.has(dragged) || !connected.has(target)) return null;
  const line = lineOf(graph, dragged);
  if (line.includes(target)) {
    const after = moveItem(line, line.indexOf(dragged), line.indexOf(target));
    return { kind: 'move', mapping: mappingOf(line, after), line: after };
  }
  return { kind: 'swap', mapping: new Map([[dragged, target], [target, dragged]]) };
}

/** Applies a mapping of `dropOn` / `mappingOf` to a flow graph, in place. */
export function permuteFlow(graph, mapping) {
  const byKey = new Map(graph.nodes.map((n) => [n.key, n]));
  const places = new Map([...mapping.keys()].map((key) => {
    const node = byKey.get(key);
    return [key, {
      x: Number(node.x ?? node.position?.x) || 0,
      y: Number(node.y ?? node.position?.y) || 0,
      join: node.join,
    }];
  }));
  transitions(graph).forEach((edge) => {
    edge.from = mapping.get(edge.from) ?? edge.from;
    edge.to = mapping.get(edge.to) ?? edge.to;
  });
  mapping.forEach((key, was) => {
    const node = byKey.get(key);
    const { x, y, join } = places.get(was);
    node.x = x;
    node.y = y;
    node.position = { x, y };
    if (join === undefined) delete node.join;
    else node.join = join;
  });
  // The run order breaks ties by node order, so that order is part of the place too.
  graph.nodes = graph.nodes.map((n) => byKey.get(mapping.get(n.key) ?? n.key));
}

/**
 * A plan's steps in a new order (`order[i]` = the old index now at place i). What starts
 * each place — the arrow's outcome, a cron or a webhook — and where it is drawn stay; a
 * flow takes its own trigger (name, inputs, on/off) along.
 */
export function reorderSteps(steps, order) {
  return order.map((from, to) => {
    if (from === to) return steps[from];
    const place = steps[to].trigger || {};
    const kind = place.kind || 'flow_run';
    return {
      ...steps[from],
      position: steps[to].position,
      from_port: null,
      to_port: null,
      trigger: {
        ...(steps[from].trigger || {}),
        kind,
        schedule: kind === 'cron' ? place.schedule || '' : '',
        source_outcome: place.source_outcome || 'any',
      },
    };
  });
}

/** What a reorder of a plan changes outside the drawing — said before it is saved. */
export function triggerNotes(before, after, nameOf) {
  return before.flatMap((old, i) => {
    const kind = old.trigger?.kind;
    const now = after[i];
    if (now === old || (kind !== 'cron' && kind !== 'webhook')) return [];
    const name = nameOf(now);
    // The URL belongs to the flow's trigger: it answers only while that is a webhook.
    const called = Boolean(old.trigger.has_secret);
    const kept = after.find((step) => step.flow_id === old.flow_id)?.trigger?.kind === 'webhook';
    const notes = [kind === 'cron'
      ? { text: `The cron schedule now starts “${name}”`, warn: false }
      : {
        text: `The webhook now starts “${name}”`
          + (called ? ' at a different URL — update whoever calls it (the old URL '
            + (kept ? `stays with “${nameOf(old)}”)` : 'stops working when you save)') : ''),
        warn: called,
      }];
    if (old.trigger.enabled === false && now.trigger.enabled !== false) {
      notes.push({
        text: `The old start trigger was switched off, but the one of “${name}” is on — `
          + 'check it in Triggers',
        warn: true,
      });
    }
    return notes;
  });
}

/**
 * `nodes.<key>` references that read a step which does not run before the reader: such a
 * template renders empty and such a condition is false. Validation only checks that the
 * node exists, so a reorder has to say this itself.
 */
export function brokenRefs(graph) {
  const edges = transitions(graph);
  const keys = new Set(graph.nodes.map((n) => n.key));
  const strings = (value) => {
    if (typeof value === 'string') return [value];
    return value && typeof value === 'object' ? Object.values(value).flatMap(strings) : [];
  };
  return graph.nodes.filter((n) => n.kind !== 'note').flatMap(({ key, ...fields }) => {
    const upstream = new Set();
    const stack = [key];
    while (stack.length) {
      const current = stack.pop();
      edges.filter((e) => e.to === current && !upstream.has(e.from)).forEach((e) => {
        upstream.add(e.from);
        stack.push(e.from);
      });
    }
    const texts = [...strings(fields),
      ...edges.filter((e) => e.to === key).map((e) => e.condition || '')];
    const refs = new Set(texts.flatMap((text) =>
      [...text.matchAll(/nodes\.([A-Za-z0-9_-]+)/g)].map((match) => match[1])));
    return [...refs].filter((ref) => ref !== key && keys.has(ref) && !upstream.has(ref))
      .map((ref) => ({ reader: key, ref }));
  });
}
