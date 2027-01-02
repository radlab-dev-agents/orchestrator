// Draft-flow validation, layout choice and layout metrics — the client
// mirror of `backend/app/flows/validate.py` plus the layout strategy rules
// from plans/draft-flow-improvement.md §4.1/§4.3. Pure functions only (no DOM),
// so `backend/tests/test_diagram_js.py` can run them through node.
//
// `validateDraft` returns { errors, warnings }: errors block the save,
// warnings never do. Database-backed reference checks stay on the server
// (POST /flow-draft/validate, POST /flow-draft/apply).

import { EFFORT_INHERIT, EFFORT_LEVELS } from './effort.js';
import { autolayoutGraph, labelSpan, labelSpanOf } from './flow-layout.js';

export const KNOWN_KINDS = new Set(
  ['agent', 'script', 'approval', 'subflow', 'decision', 'foreach', 'pull_request', 'note']);

const MAX_LABEL_WORDS = 5;

function keyOf(node, index) {
  const key = String(node?.key || '').trim();
  return key || `step${index + 1}`;
}

/** What normalisation would silently drop — reported, never hidden. */
export function droppedDraftItems(draft) {
  const dropped = [];
  const keys = new Set();
  (draft?.nodes || []).forEach((node, index) => {
    if (!node || typeof node !== 'object' || !String(node.key || '').trim()) {
      dropped.push(`node #${index + 1} has no key — dropped`);
    } else {
      keys.add(String(node.key).trim());
    }
  });
  for (const edge of draft?.edges || []) {
    if (!edge || typeof edge !== 'object') {
      dropped.push(`edge ${JSON.stringify(edge)} is not an object — dropped`);
      continue;
    }
    const from = String(edge.from ?? edge.source ?? '');
    const to = String(edge.to ?? edge.target ?? '');
    if (!keys.has(from) || !keys.has(to)) {
      dropped.push(`edge ${from} -> ${to}: unknown node — dropped`);
    } else if (from === to) {
      dropped.push(`edge ${from} -> ${to}: self-loop — dropped`);
    }
  }
  return dropped;
}

function reachableFrom(start, succs) {
  const seen = new Set();
  const stack = [start];
  while (stack.length) {
    const cur = stack.pop();
    if (seen.has(cur)) continue;
    seen.add(cur);
    stack.push(...(succs.get(cur) || []));
  }
  return seen;
}

/** Cycle members (SCCs with more than one node) over runnable transitions. */
export function cycleGroups(nodes, edges) {
  const kinds = Object.fromEntries(nodes.map((n) => [keyOf(n, 0), n.kind || 'agent']));
  const keys = [...new Set(nodes.map((n, i) => keyOf(n, i)))];
  const succs = new Map(keys.map((k) => [k, []]));
  const preds = new Map(keys.map((k) => [k, []]));
  for (const e of edges || []) {
    const from = String(e.from ?? ''), to = String(e.to ?? '');
    if (!succs.has(from) || !succs.has(to) || from === to) continue;
    if (kinds[from] === 'note' || kinds[to] === 'note') continue;
    succs.get(from).push(to);
    preds.get(to).push(from);
  }
  const groups = [];
  const assigned = new Set();
  for (const key of keys) {
    if (assigned.has(key)) continue;
    const forward = reachableFrom(key, succs);
    const backward = reachableFrom(key, preds);
    const comp = [...forward].filter((k) => backward.has(k));
    if (comp.length > 1) {
      groups.push(comp);
      comp.forEach((k) => assigned.add(k));
    } else {
      assigned.add(key);
    }
  }
  return groups;
}

function isConditional(edge, kinds) {
  if (kinds[String(edge.from)] === 'decision') return true;
  const cond = String(edge.condition || 'always').trim();
  return cond !== '' && cond !== 'always' && cond !== 'true';
}

// The JS mirror of `flows/templates.py:validate_condition` (L3): reserved
// words pass untouched; anything else must at least be a well-formed
// expression over nodes/inputs/flow_run — no private (`_`-prefixed) names,
// no triple-equals, balanced brackets, no dangling operator. The server
// re-checks with a real AST parse; this keeps the card honest before save.
const RESERVED_CONDITIONS = new Set(
  ['always', 'on_success', 'on_failure', 'true', 'false', 'never', 'default']);
function invalidCondition(expr) {
  const text = String(expr ?? '').trim();
  if (!text || RESERVED_CONDITIONS.has(text)) return null;
  for (const m of text.matchAll(/[A-Za-z_][A-Za-z0-9_]*/g)) {
    if (m[0].startsWith('_')) {
      return `invalid condition '${text}': name '${m[0]}' is not allowed`;
    }
  }
  if (/={3,}|!{3,}/.test(text)) {
    return `invalid condition '${text}': invalid syntax`;
  }
  const pairs = { '(': ')', '[': ']', '{': '}' };
  const stack = [];
  for (const ch of text) {
    if (pairs[ch]) stack.push(pairs[ch]);
    else if (Object.values(pairs).includes(ch) && stack.pop() !== ch) {
      return `invalid condition '${text}': unbalanced brackets`;
    }
  }
  if (stack.length) return `invalid condition '${text}': unbalanced brackets`;
  if (/(?:==|!=|<=|>=|<|>|\+|-|\*|\/|%|and|or)\s*$/.test(text)
      || /^(?:==|!=|<=|>=|<|>)/.test(text)) {
    return `invalid condition '${text}': invalid syntax`;
  }
  return null;
}

// Semantic tier for `nodes.<key>.output.<field>` references (mirrors
// `flows/validate.py:_decision_semantic_problems`): the node must exist, and
// when the producer declares an output_schema with `properties`, the field
// path must be declared there and compared against a literal of a
// compatible type. A producer without a schema is left to the lint warning.
const LITERAL_COMPATIBLE = {
  integer: new Set(['integer']), number: new Set(['integer', 'number']),
  boolean: new Set(['boolean']), string: new Set(['string']),
  array: new Set(['array']), object: new Set(['object']),
};

function literalKind(token) {
  if (token === undefined || token === null) return null;
  if (/^"(?:[^"\\]|\\.)*"$/.test(token) || /^'(?:[^'\\]|\\.)*'$/.test(token)) return 'string';
  if (token === 'true' || token === 'false' || token === 'True' || token === 'False') return 'boolean';
  if (token === 'null' || token === 'None') return 'null';
  if (/^-?\d+$/.test(token)) return 'integer';
  if (/^-?\d*\.\d+$/.test(token)) return 'number';
  if (token === '[') return 'array';
  if (token === '{') return 'object';
  return null;
}

function conditionRefs(expression) {
  const text = String(expression ?? '').trim();
  if (!text || invalidCondition(text)) return [];
  const refs = [];
  const seen = new Set();
  for (const m of text.matchAll(/nodes\.([A-Za-z0-9_-]+)\.output((?:\.[A-Za-z_][A-Za-z0-9_]*)*)/g)) {
    const key = m[1];
    const fields = m[2] ? m[2].slice(1).split('.') : [];
    const dedupe = `${key}\0${fields.join('.')}`;
    if (seen.has(dedupe)) continue;
    seen.add(dedupe);
    // The literal compared against: after the ref, or before it.
    const after = /^\s*(?:==|!=|<=|>=|< |>)\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|true|false|True|False|null|None|-?\d+(?:\.\d+)?|\[|\{)/.exec(text.slice(m.index + m[0].length));
    const before = !after
      ? /("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|true|false|True|False|null|None|-?\d+(?:\.\d+)?)\s*(?:==|!=|<=|>=|< |>)\s*$/.exec(text.slice(0, m.index)) : null;
    refs.push([key, fields, literalKind(after?.[1] ?? before?.[1])]);
  }
  return refs;
}

function schemaField(schema, fields) {
  let current = schema;
  for (const segment of fields) {
    if (current && typeof current === 'object' && current.properties
        && typeof current.properties === 'object') {
      if (!(segment in current.properties)) return [false, null];
      current = current.properties[segment];
    } else if (current && typeof current === 'object' && current.type === 'array'
        && current.items && typeof current.items === 'object') {
      current = current.items;
      if (current.properties && typeof current.properties === 'object') {
        if (!(segment in current.properties)) return [false, null];
        current = current.properties[segment];
      } else {
        return [true, null];
      }
    } else {
      return [true, null];
    }
  }
  return [true, (current && typeof current === 'object' && typeof current.type === 'string')
    ? current.type : null];
}

function semanticRefProblems(where, expression, byKey) {
  const problems = [];
  for (const [key, fields, literal] of conditionRefs(expression)) {
    const producer = byKey.get(key);
    if (!producer) {
      problems.push(`${where} references unknown node '${key}'`);
      continue;
    }
    if (!fields.length) continue;
    const schema = producer.output_schema;
    if (!schema || typeof schema !== 'object' || Array.isArray(schema)) continue;
    const [declared, leafType] = schemaField(schema, fields);
    const dotted = fields.join('.');
    if (!declared) {
      problems.push(`${where}: field '${dotted}' is not declared in the `
        + `output_schema of node '${key}'`);
    } else if (leafType && literal && !LITERAL_COMPATIBLE[leafType]?.has(literal)) {
      problems.push(`${where}: field '${dotted}' of node '${key}' is declared `
        + `as ${leafType} but compared to a ${literal}`);
    }
  }
  return problems;
}

function groupProblems(draft, byKey) {
  const problems = [];
  if (!Array.isArray(draft.groups)) return problems;
  const seenIds = new Set();
  const claimed = new Map();
  for (const group of draft.groups) {
    if (!group || typeof group !== 'object') continue;
    const display = String(group.id || '').trim() || String(group.name || '').trim() || '?';
    const gid = String(group.id || '').trim();
    if (gid) {
      if (seenIds.has(gid)) problems.push(`duplicate group id '${gid}'`);
      seenIds.add(gid);
    }
    if (!Array.isArray(group.nodes) || !group.nodes.length) {
      problems.push(`group '${display}': has no nodes`);
      continue;
    }
    const local = new Set();
    for (const member of group.nodes) {
      if (typeof member !== 'string' || !byKey.has(member)) {
        problems.push(`group '${display}': unknown node '${member}'`);
      } else if (local.has(member)) {
        problems.push(`group '${display}': duplicate node '${member}'`);
      } else if (claimed.has(member)) {
        problems.push(`node '${member}' is in more than one group `
          + `('${claimed.get(member)}' and '${display}')`);
      } else {
        local.add(member);
        claimed.set(member, display);
      }
    }
  }
  return problems;
}

export function validateDraft(draft) {
  const errors = [];
  const warnings = [];
  const nodes = Array.isArray(draft?.nodes) ? draft.nodes : [];
  if (!nodes.length) {
    return { errors: ['draft has no nodes'], warnings };
  }
  const defs = draft.definitions || {};
  const agentKeys = new Set((defs.agents || []).map((a) => String(a?.key)));
  const commandKeys = new Set((defs.commands || []).map((c) => String(c?.key)));
  const byKey = new Map();
  nodes.forEach((node, index) => {
    if (!node || typeof node !== 'object' || !String(node.key || '').trim()) {
      errors.push(`node #${index + 1} has no key`);
      return;
    }
    const key = String(node.key).trim();
    if (byKey.has(key)) errors.push(`duplicate node key '${key}'`);
    byKey.set(key, node);
    const kind = node.kind || 'agent';
    if (!KNOWN_KINDS.has(kind)) errors.push(`node '${key}': unknown kind '${kind}'`);
    if (kind === 'agent') {
      if (node.agent_key) {
        if (!agentKeys.has(String(node.agent_key))) {
          errors.push(`node '${key}': unknown agent_key ${JSON.stringify(node.agent_key)} `
            + '(no such agent in definitions)');
        }
      } else if (!node.agent_id) {
        errors.push(`node '${key}': no agent assigned`);
      }
      if (!String(node.prompt || '').trim()) {
        errors.push(`node '${key}': empty prompt template`);
      }
    } else if (kind === 'script') {
      if (node.command_key) {
        if (!commandKeys.has(String(node.command_key))) {
          errors.push(`node '${key}': unknown command_key ${JSON.stringify(node.command_key)} `
            + '(no such command in definitions)');
        }
      } else if (!node.command_id && !String(node.command || '').trim()) {
        errors.push(`node '${key}': no command`);
      }
    } else if ((kind === 'subflow' || kind === 'foreach') && !node.flow_id) {
      errors.push(`node '${key}': no sub-flow selected`);
    }
    if (kind === 'foreach') {
      const mp = node.max_parallel ?? 1;
      if (!Number.isInteger(mp) || mp < 1 || mp > 10) {
        errors.push(`node '${key}': max_parallel must be between 1 and 10`);
      }
      const most = node.max_items ?? 100;
      if (!Number.isInteger(most) || most < 1 || most > 1000) {
        errors.push(`node '${key}': max_items must be between 1 and 1000`);
      }
      if (node.items === undefined || node.items === null) {
        errors.push(`node '${key}': no items expression`);
      }
    }
    if (kind === 'decision' && (!Array.isArray(node.cases) || !node.cases.length)) {
      errors.push(`decision node '${key}': no cases`);
    }
  });
  const edges = Array.isArray(draft.edges) ? draft.edges : [];
  for (const edge of edges) {
    if (!edge || typeof edge !== 'object') {
      errors.push(`edge ${JSON.stringify(edge)} is not an object`);
      continue;
    }
    const from = String(edge.from ?? ''), to = String(edge.to ?? '');
    if (!byKey.has(from) || !byKey.has(to)) {
      errors.push(`edge ${from} -> ${to}: unknown node`);
    } else if (from === to) {
      errors.push(`edge ${from} -> ${to}: self-loop`);
    }
  }
  const kinds = Object.fromEntries([...byKey].map(([k, n]) => [k, n.kind || 'agent']));
  for (const comp of cycleGroups(nodes, edges)) {
    const internal = edges.filter((e) => comp.includes(String(e.from))
      && comp.includes(String(e.to)));
    if (internal.length && !internal.some((e) => isConditional(e, kinds))) {
      errors.push(`cycle detected (${[...comp].sort().join(' -> ')}) has no conditional `
        + 'edge — it would loop forever; route the way back through a decision '
        + 'node or a condition, or break the cycle');
    }
  }
  for (const node of byKey.values()) {
    const value = node.max_iterations;
    if (value !== undefined && value !== null
      && (!Number.isInteger(value) || value < 1 || value > 100)) {
      errors.push(`node '${node.key}': max_iterations must be an integer between 1 and 100`);
    }
    const { until, until_tries: tries, rivals } = node;
    if (rivals !== undefined && rivals !== null
      && (!Array.isArray(rivals) || rivals.length > 3 || !rivals.every((r) => r && typeof r === 'string'))) {
      errors.push(`node '${node.key}': rivals must be at most 3 agents`);
    } else if (rivals?.length && node.isolate === false) {
      errors.push(`node '${node.key}': several agents need copies of their own, `
        + 'so the step cannot work on the copy of the run');
    }
    if (until !== undefined && until !== null && typeof until !== 'string') {
      errors.push(`node '${node.key}': until must be a shell command`);
    }
    if (tries !== undefined && tries !== null
      && (!Number.isInteger(tries) || tries < 1 || tries > 20)) {
      errors.push(`node '${node.key}': until_tries must be between 1 and 20`);
    }
  }
  // Decision cases / edge conditions (mirrors order.decision_problems).
  const RESERVED = new Set(['always', 'on_success', 'on_failure', 'true', 'false', 'never']);
  const labelsByNode = new Map();
  for (const [key, node] of byKey) {
    if (node.kind !== 'decision' || !Array.isArray(node.cases)) continue;
    const labels = new Set();
    node.cases.forEach((c, i) => {
      if (!c || typeof c !== 'object') {
        errors.push(`decision node '${key}': case #${i + 1} must be an object`);
        return;
      }
      const label = String(c.label || `case${i + 1}`).trim();
      if (!label || RESERVED.has(label) || label === 'default') {
        errors.push(`decision node '${key}': case label '${label}' is reserved — pick another`);
      }
      if (labels.has(label)) {
        errors.push(`decision node '${key}': duplicate case label '${label}'`);
      }
      labels.add(label);
      const badWhen = invalidCondition(c.when);
      if (badWhen) {
        errors.push(`decision node '${key}' case '${label}': ${badWhen}`);
      }
    });
    labelsByNode.set(key, labels);
  }
  for (const edge of edges) {
    if (!edge || typeof edge !== 'object') continue;
    const from = String(edge.from ?? ''), to = String(edge.to ?? '');
    if (!byKey.has(from) || !byKey.has(to)) continue;
    const condition = String(edge.condition || '').trim();
    if (kinds[from] === 'decision') {
      if (condition && condition !== 'default'
        && !labelsByNode.get(from)?.has(condition)) {
        errors.push(`edge ${from} -> ${to}: condition '${condition}' is not a case `
          + `label of decision '${from}' (or 'default')`);
      }
    } else if (condition === 'default') {
      errors.push(`edge ${from} -> ${to}: 'default' is only for edges leaving a decision node`);
    } else {
      const badCondition = invalidCondition(condition);
      if (badCondition) errors.push(`edge ${from} -> ${to}: ${badCondition}`);
    }
  }

  // Semantic tier: decision `when` fields and edge-condition references
  // against the producers' output_schema, plus groups and duplicate
  // definition keys (mirrors validate_draft's `_decision_semantic_problems`,
  // `_group_problems` and `_keyed_schema_problems`).
  for (const [key, node] of byKey) {
    if (node.kind !== 'decision' || !Array.isArray(node.cases)) continue;
    node.cases.forEach((c, i) => {
      if (!c || typeof c !== 'object') return;
      const label = String(c.label || `case${i + 1}`).trim();
      errors.push(...semanticRefProblems(
        `decision node '${key}' case '${label}'`, c.when, byKey));
    });
  }
  for (const edge of edges) {
    if (!edge || typeof edge !== 'object') continue;
    const from = String(edge.from ?? ''), to = String(edge.to ?? '');
    if (!byKey.has(from) || !byKey.has(to)) continue;
    if (kinds[from] === 'decision') continue;
    errors.push(...semanticRefProblems(`edge ${from} -> ${to}`, edge.condition, byKey));
  }
  errors.push(...groupProblems(draft, byKey));
  for (const kind of ['agents', 'commands', 'maps']) {
    const seen = new Set();
    for (const item of defs[kind] || []) {
      if (!item || typeof item !== 'object' || !String(item.key || '').trim()) continue;
      const key = String(item.key).trim();
      if (seen.has(key)) errors.push(`definitions.${kind}: duplicate key '${key}'`);
      seen.add(key);
    }
  }

  // ---- L5 warnings (never blocking) ----
  const seenLabels = new Map();
  for (const [key, node] of byKey) {
    const label = String(node.label || key).trim();
    if (label.split(/\s+/).length > MAX_LABEL_WORDS) {
      warnings.push(`node '${key}': label '${label}' has more than ${MAX_LABEL_WORDS} words `
        + '— shorten it to a verb + object so it fits the card');
    }
    if (seenLabels.has(label.toLowerCase())) {
      warnings.push(`nodes '${seenLabels.get(label.toLowerCase())}' and '${key}' share the `
        + `label '${label}'`);
    }
    seenLabels.set(label.toLowerCase(), key);
  }
  const consumed = new Set();
  for (const node of nodes) {
    for (const field of ['prompt', 'command']) {
      for (const m of String(node[field] || '').matchAll(/\{\{\s*nodes\.([\w-]+)\.output/g)) {
        consumed.add(m[1]);
      }
    }
  }
  for (const key of [...consumed].sort()) {
    const producer = byKey.get(key);
    if (producer && (producer.kind || 'agent') === 'agent' && !producer.output_schema) {
      warnings.push(`node '${key}': its result is consumed by another node but it `
        + 'declares no output_schema');
    }
  }
  for (const [key, node] of byKey) {
    if (node.kind === 'decision'
      && !edges.some((e) => String(e.from) === key && String(e.condition || '') === 'default')) {
      warnings.push(`decision node '${key}': no 'default' outgoing edge — unmatched `
        + 'outputs have nowhere to go');
    }
  }
  // Work that failed is not handed on: `always` lets the next step go on without it.
  for (const edge of edges) {
    const source = byKey.get(String(edge?.from)), target = byKey.get(String(edge?.to));
    if (source && target && (source.kind || 'agent') === 'agent' && !source.output_schema
      && target.kind !== 'note' && String(edge.condition || 'always').trim() === 'always') {
      warnings.push(`edge ${edge.from} -> ${edge.to}: goes on even when '${edge.from}' `
        + "fails, without its work — use 'on_success'");
    }
  }
  // A level nobody knows would be dropped without a word.
  for (const [what, things] of [['node', nodes], ['agent', defs.agents || []]]) {
    for (const thing of things) {
      const level = thing?.effort;
      if (level && level !== EFFORT_INHERIT && !EFFORT_LEVELS.includes(String(level).trim().toLowerCase())) {
        warnings.push(`${what} '${thing.key}': unknown effort '${level}' — use one `
          + `of ${EFFORT_LEVELS.join(', ')}`);
      }
    }
  }
  if (byKey.size > 1) {
    const linked = new Set();
    edges.forEach((e) => { linked.add(String(e.from)); linked.add(String(e.to)); });
    for (const [key, node] of byKey) {
      if ((node.kind || 'agent') !== 'note' && !linked.has(key)) {
        warnings.push(`node '${key}': no edges — unreachable from the rest of the flow`);
      }
    }
  }
  for (const comp of cycleGroups(nodes, edges)) {
    for (const key of [...comp].sort()) {
      if (byKey.get(key)?.max_iterations === undefined
        || byKey.get(key)?.max_iterations === null) {
        warnings.push(`node '${key}': in a cycle without max_iterations — set a bound `
          + 'so the loop is guaranteed to stop');
      }
    }
  }
  // Warned even when the draft declares no inputs at all (auto-fix
  // declares the ones a prompt already uses).
  {
    const declared = new Set((Array.isArray(draft.inputs) ? draft.inputs : [])
      .map((i) => String(i?.name ?? i)));
    const used = new Set();
    for (const node of nodes) {
      for (const field of ['prompt', 'command']) {
        for (const m of String(node[field] || '').matchAll(/\{\{\s*inputs\.([\w-]+)/g)) {
          used.add(m[1]);
        }
      }
    }
    for (const name of [...used].filter((n) => !declared.has(n)).sort()) {
      warnings.push(`input '${name}' is used in a prompt but not declared in the `
        + "draft's inputs");
    }
  }
  return { errors, warnings };
}

/**
 * The best draft so far across repair rounds: fewest blocking errors, then
 * fewest warnings; a tie goes to the latest attempt. Every card stays
 * visible, so the user can still save an earlier one — this only marks it.
 */
export function pickBestDraft(candidates) {
  let best = null;
  for (const candidate of candidates || []) {
    if (!best || candidate.errors < best.errors
        || (candidate.errors === best.errors && candidate.warnings <= best.warnings)) {
      best = candidate;
    }
  }
  return best ? best.uid : null;
}

/** Longest-path levels (cycle-tolerant), notes excluded — the card's order. */
export function draftExecutionOrder(draft) {
  const nodes = Array.isArray(draft?.nodes) ? draft.nodes : [];
  const keys = nodes.map((n, i) => keyOf(n, i));
  const keySet = new Set(keys);
  const kinds = Object.fromEntries(nodes.map((n, i) => [keyOf(n, i), n.kind || 'agent']));
  const edges = (Array.isArray(draft?.edges) ? draft.edges : [])
    .filter((e) => e && keySet.has(String(e.from)) && keySet.has(String(e.to))
      && String(e.from) !== String(e.to)
      && kinds[String(e.from)] !== 'note' && kinds[String(e.to)] !== 'note');
  // Longest path from a source, DFS with a cycle guard — mirrors
  // `flows/order.py:_levels`. Relaxing levels pass by pass would inflate
  // them without bound inside a cycle (every pass deepens the loop), which
  // also mislabels ordinary forward edges as back-edges in the metrics.
  const predecessors = new Map(keys.map((k) => [k, []]));
  for (const e of edges) predecessors.get(String(e.to)).push(String(e.from));
  const level = new Map();
  const visiting = new Set();
  const walk = (key) => {
    if (level.has(key)) return level.get(key);
    if (visiting.has(key)) return 0;              // cycle — break it here
    visiting.add(key);
    level.set(key, Math.max(
      0, ...predecessors.get(key).map((source) => walk(source) + 1)));
    visiting.delete(key);
    return level.get(key);
  };
  keys.forEach(walk);
  const order = [...keys]
    .sort((a, b) => level.get(a) - level.get(b))
    .filter((k) => kinds[k] !== 'note');
  const hasCycle = cycleGroups(nodes, edges).length > 0;
  return { order, level, edges, hasCycle };
}

function segmentCrosses(a, b, c, d) {
  const den = (b.x - a.x) * (d.y - c.y) - (b.y - a.y) * (d.x - c.x);
  if (Math.abs(den) < 1e-9) return false;
  const t = ((c.x - a.x) * (d.y - c.y) - (c.y - a.y) * (d.x - c.x)) / den;
  const u = ((c.x - a.x) * (b.y - a.y) - (c.y - a.y) * (b.x - a.x)) / den;
  return t > 0.04 && t < 0.96 && u > 0.04 && u < 0.96;
}

/** L4 quality metrics for one placed drawing. */
export function layoutMetrics(nodes, edges, positions,
                              { paneW = 1200, paneH = 800, spanOf = null } = {}) {
  const byKey = Object.fromEntries((nodes || []).map((n) => [n.key, n]));
  // Measured like the layout itself: a multi-line label makes a taller card,
  // and its centre, overlaps and extent follow the drawn size, not a fixed one.
  const sizeOf = (key) => spanOf?.(key) || labelSpan(byKey[key]);
  const centre = (key) => positions[key]
    ? { x: positions[key].x + sizeOf(key).w / 2, y: positions[key].y + sizeOf(key).h / 2 } : null;
  const flowEdges = (edges || []).filter((e) => byKey[e.from] && byKey[e.to]
    && e.from !== e.to && byKey[e.from].kind !== 'note' && byKey[e.to].kind !== 'note');
  let crossings = 0;
  let totalLength = 0;
  let maxLength = 0;
  let backEdges = 0;
  let unconditionalBackEdges = 0;
  const depth = draftExecutionOrder({ nodes, edges }).level;
  // A level-back edge inside a cycle is only a problem when its whole cycle
  // has no conditional edge: one conditional way back bounds the loop, and
  // the other (unconditional) cycle edges are the loop's forward steps —
  // the level of the entry node is arbitrary in a cycle.
  const kinds = Object.fromEntries((nodes || []).map((n) => [n.key, n.kind || 'agent']));
  const unconditionalCycle = new Set();
  for (const comp of cycleGroups(nodes || [], edges || [])) {
    const internal = flowEdges.filter((e) => comp.includes(e.from) && comp.includes(e.to));
    if (internal.length && !internal.some((e) => isConditional(e, kinds))) {
      comp.forEach((k) => unconditionalCycle.add(k));
    }
  }
  for (const e of flowEdges) {
    const a = centre(e.from), b = centre(e.to);
    if (!a || !b) continue;
    const len = Math.hypot(b.x - a.x, b.y - a.y);
    totalLength += len;
    maxLength = Math.max(maxLength, len);
    if ((depth.get(e.to) ?? 0) < (depth.get(e.from) ?? 0)) {
      backEdges++;
      if (unconditionalCycle.has(e.from) && unconditionalCycle.has(e.to)) {
        unconditionalBackEdges++;
      }
    }
  }
  for (let i = 0; i < flowEdges.length; i++) {
    for (let j = i + 1; j < flowEdges.length; j++) {
      const e1 = flowEdges[i], e2 = flowEdges[j];
      if (e1.from === e2.from || e1.from === e2.to || e1.to === e2.from || e1.to === e2.to) {
        continue;
      }
      const a = centre(e1.from), b = centre(e1.to), c = centre(e2.from), d = centre(e2.to);
      if (a && b && c && d && segmentCrosses(a, b, c, d)) crossings++;
    }
  }
  let overlaps = 0;
  const placed = Object.entries(positions);
  for (let i = 0; i < placed.length; i++) {
    for (let j = i + 1; j < placed.length; j++) {
      const a = placed[i][1], b = placed[j][1];
      const sa = sizeOf(placed[i][0]), sb = sizeOf(placed[j][0]);
      if (a.x < b.x + sb.w && b.x < a.x + sa.w
        && a.y < b.y + sb.h && b.y < a.y + sa.h) overlaps++;
    }
  }
  let width = 0, height = 0;
  for (const [key, p] of placed) {
    width = Math.max(width, p.x + sizeOf(key).w);
    height = Math.max(height, p.y + sizeOf(key).h);
  }
  const fitZoom = (width && height)
    ? Math.min(1, paneW / Math.max(1, width), paneH / Math.max(1, height)) : 1;
  return {
    crossings, overlaps, backEdges, unconditionalBackEdges,
    maxEdgeLength: Math.round(maxLength),
    avgEdgeLength: flowEdges.length ? Math.round(totalLength / flowEdges.length) : 0,
    fitZoom: Math.round(fitZoom * 100) / 100,
    width: Math.round(width), height: Math.round(height),
  };
}

/**
 * The one layout entry point for drafts: Autolayout, measured. The card preview and the
 * save both go through this, so what the user accepts is what gets stored — `positions`
 * per step and `ports` (the sides an arrow leaves and enters by) per edge.
 */
export function applyLayout(nodes, edges,
                            { groups = [], paneW = 1200, paneH = 800, spanOf = null } = {}) {
  const list = Array.isArray(nodes) ? nodes : [];
  if (!list.length) return { positions: {}, ports: [], strategy: null, metrics: null };
  // Cards are measured from their label lines, not assumed to be the fixed
  // 210×78 one — the layout and its metrics both use the same `spanOf`, so
  // what the preview shows is what the save stores.
  const measure = spanOf || labelSpanOf(list);
  const { positions, ports, crossings, direction } = autolayoutGraph(list, edges || [],
    { groups: Array.isArray(groups) ? groups : [], paneW, paneH, spanOf: measure });
  return {
    positions, ports,
    strategy: { strategy: 'autolayout', direction, label: 'Autolayout' },
    // The arrows are routed round the cards, so count the crossings of the drawn curves.
    metrics: { ...layoutMetrics(list, edges, positions, { paneW, paneH, spanOf: measure }),
               crossings },
  };
}

// ---- deterministic auto-fixes (the card's "Fix obvious issues" Tidy) ----
// Pure and idempotent: the same draft always fixes to the same draft, with
// no model involved. Only fixes that are mechanical and safe — inputs a
// prompt already uses get declared, cycle members get the default bound,
// and the node list is ordered so producers come before consumers.
// Anything that needs a guess (a default edge target, an output_schema)
// stays with the model repair loop.

const DEFAULT_MAX_ITERATIONS = 10;

function usedInputNames(nodes) {
  const used = new Set();
  for (const node of nodes || []) {
    for (const field of ['prompt', 'command']) {
      for (const m of String(node?.[field] || '').matchAll(/\{\{\s*inputs\.([\w-]+)/g)) {
        used.add(m[1]);
      }
    }
  }
  return used;
}

/** Stable, cycle-tolerant topological order: producers before consumers,
 *  ties broken by the draft's own order, cycle leftovers in that order. */
function sortNodesTopologically(nodes, edges) {
  const entries = nodes.map((node, i) => ({ node, key: keyOf(node, i), index: i }));
  const byKey = new Map(entries.map((e) => [e.key, e]));
  const indegree = new Map(entries.map((e) => [e.key, 0]));
  const succs = new Map(entries.map((e) => [e.key, []]));
  for (const e of edges || []) {
    const from = String(e?.from ?? ''), to = String(e?.to ?? '');
    if (!byKey.has(from) || !byKey.has(to) || from === to) continue;
    if (succs.get(from).includes(to)) continue;   // duplicate edge
    succs.get(from).push(to);
    indegree.set(to, indegree.get(to) + 1);
  }
  const ready = entries.filter((e) => indegree.get(e.key) === 0);
  const sorted = [];
  const placed = new Set();
  while (ready.length) {
    const entry = ready.shift();
    if (placed.has(entry.key)) continue;
    placed.add(entry.key);
    sorted.push(entry.node);
    for (const nextKey of succs.get(entry.key)) {
      indegree.set(nextKey, indegree.get(nextKey) - 1);
      if (indegree.get(nextKey) === 0) {
        const next = byKey.get(nextKey);
        const pos = ready.findIndex((r) => r.index > next.index);
        if (pos === -1) ready.push(next); else ready.splice(pos, 0, next);
      }
    }
  }
  for (const entry of entries) {
    if (!placed.has(entry.key)) sorted.push(entry.node);   // cycle: keep order
  }
  return sorted;
}

export function autoFixDraft(draft) {
  if (!draft || typeof draft !== 'object') return draft;
  const fixed = JSON.parse(JSON.stringify(draft));
  const nodes = Array.isArray(fixed.nodes) ? fixed.nodes : [];
  if (!nodes.length) return fixed;
  // 1. Declare every input a prompt or command already uses.
  const declared = new Set(
    (Array.isArray(fixed.inputs) ? fixed.inputs : []).map((i) => String(i?.name ?? i)));
  const missing = [...usedInputNames(nodes)].filter((n) => !declared.has(n)).sort();
  if (missing.length) {
    fixed.inputs = [...(Array.isArray(fixed.inputs) ? fixed.inputs : []),
      ...missing.map((name) => ({ name }))];
  }
  // 2. Bound every cycle member that has no max_iterations yet.
  const byKey = new Map(nodes.map((n, i) => [keyOf(n, i), n]));
  for (const comp of cycleGroups(nodes, fixed.edges || [])) {
    for (const key of comp) {
      const node = byKey.get(key);
      if (node && (node.max_iterations === undefined || node.max_iterations === null)) {
        node.max_iterations = DEFAULT_MAX_ITERATIONS;
      }
    }
  }
  // 2b. Pull out-of-range numeric bounds back into the ranges the engine
  // accepts (a model that writes max_parallel: 99 meant "as many as it
  // takes", not a rejection).
  for (const node of nodes) {
    const clamp = (field, min, max) => {
      if (Number.isInteger(node[field]) && (node[field] < min || node[field] > max)) {
        node[field] = Math.min(max, Math.max(min, node[field]));
      }
    };
    clamp('max_parallel', 1, 10);
    clamp('max_items', 1, 1000);
    clamp('max_iterations', 1, 100);
    clamp('until_tries', 1, 20);
  }
  // 3. Order the nodes topologically.
  fixed.nodes = sortNodesTopologically(nodes, fixed.edges);
  return fixed;
}

/** Alias for the "Fix obvious issues" Tidy action. */
export const fixObviousIssues = autoFixDraft;

// ---- layout quality feedback (L4) ----
// Suggestions, never blocking: a messy drawing is worth a nudge on the card
// and a line in the repair payload, not a refusal to save.

export const LAYOUT_CROSSING_LIMIT = 2;
export const LAYOUT_MIN_FIT_ZOOM = 0.55;

export function layoutFeedback(metrics) {
  if (!metrics || typeof metrics !== 'object') return [];
  const suggestions = [];
  if (typeof metrics.crossings === 'number' && metrics.crossings > LAYOUT_CROSSING_LIMIT) {
    suggestions.push(`the layout has ${metrics.crossings} edge crossings — add groups `
      + 'to separate independent branches, or split the flow into a subflow '
      + 'so each part is drawn on its own');
  }
  if (typeof metrics.fitZoom === 'number' && metrics.fitZoom < LAYOUT_MIN_FIT_ZOOM) {
    suggestions.push(`the layout only fits at ${Math.round(metrics.fitZoom * 100)}% zoom `
      + '— add groups to organise the steps, or split the flow into a subflow '
      + 'so the drawing stays readable');
  }
  return suggestions;
}

export const layoutQualityFeedback = layoutFeedback;

// ---- repair-loop warning selection ----
// Most warnings are card decoration; only these are worth a repair
// round. The model can fix them by editing the draft; the others it would
// just re-break. That covers the structural warnings (a decision with no
// way to fall through, a consumed result nobody declared a schema for,
// work whose failure the next step ignores, an effort level that does not
// exist), the semantic ones (a `when` naming a node or field that does not
// exist, a group pointing at a missing node, an input a prompt uses but
// the draft never declares) and the layout ones (crossings, a drawing that
// only fits at a tiny zoom).

export function repairWarnings(warnings) {
  return (warnings || []).filter((w) => typeof w === 'string'
    && (/'default' outgoing edge/.test(w) || /output_schema/.test(w)
      || /goes on even when/.test(w) || /unknown effort/.test(w)
      || /references unknown node/.test(w)
      || /is not declared in the output_schema/.test(w)
      || /but compared to a/.test(w)
      || /not declared in the draft's inputs/.test(w)
      || /group '[^']*': (unknown|duplicate|has no nodes)/.test(w)
      || /in more than one group/.test(w)
      || /duplicate group id/.test(w)
      || /in a cycle without max_iterations/.test(w)
      || /layout has \d+ edge crossings/.test(w)
      || /only fits at \d+% zoom/.test(w)));
}

export const selectRepairWarnings = repairWarnings;
