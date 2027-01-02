// Pure model behind the merge conflict resolver — no DOM, no network, so every
// parsing, diffing, alignment and line-picking rule is tested through node
// (see test_merge_model_js.py).
//
// A conflicted file is split into plain-text blocks and conflict hunks. Each
// hunk pick keeps the legacy { ours: Set, theirs: Set, touched: boolean } shape
// AND an optional `order` list of exact output items so lines can be accepted
// in any order (ours→theirs, theirs→ours, cherry-picked line by line, reordered
// in the result, reverted to base, or edited inline).

const MAX_DIFF_CELLS = 450_000; // a longer stretch is first split at unique lines
const MAX_WORD_TOKENS = 400;

/** Split a marker-filled file into plain text and conflict hunks (merge and diff3 styles). */
export function parseHunks(text) {
  const blocks = [];
  let plain = [];
  let open = null; // { ours, base, theirs, section, oursLabel, theirsLabel }
  const flush = () => {
    if (plain.length) { blocks.push({ type: 'text', lines: plain }); plain = []; }
  };
  for (const raw of String(text ?? '').split('\n')) {
    const line = raw.replace(/\r$/, '');
    if (!open) {
      if (line.startsWith('<<<<<<<')) {
        flush();
        open = {
          type: 'conflict', ours: [], base: null, theirs: [], section: 'ours',
          oursLabel: line.slice(7).trim(), theirsLabel: '',
        };
      } else {
        plain.push(raw);
      }
      continue;
    }
    if (open.section === 'ours' && (line === '|||||||' || line.startsWith('||||||| '))) {
      open.base = [];
      open.section = 'base';
    } else if (open.section !== 'theirs' && line === '=======') {
      open.section = 'theirs';
    } else if (open.section === 'theirs' && line.startsWith('>>>>>>>')) {
      open.theirsLabel = line.slice(7).trim();
      blocks.push(open);
      open = null;
    } else {
      open[open.section].push(raw);
    }
  }
  if (open) {
    // A hunk that never closed: keep its text (markers included) so the
    // backend refuses to save it, instead of silently dropping lines.
    plain.push(`<<<<<<< ${open.oursLabel}`.trimEnd(), ...open.ours, '=======',
      ...open.theirs);
  }
  flush();
  return blocks;
}

/** Number of conflict hunks in a parsed file. */
export function countHunks(blocks) {
  return blocks.filter((b) => b.type === 'conflict').length;
}

// ---------------------------------------------------------------------------
//  Picks & ordered resolution
// ---------------------------------------------------------------------------

/** Rebuild the { ours, theirs } index sets from an ordered item list. */
function setsFromOrder(order) {
  const ours = new Set();
  const theirs = new Set();
  for (const item of order) {
    if (item.from === 'ours' && Number.isInteger(item.idx)) ours.add(item.idx);
    if (item.from === 'theirs' && Number.isInteger(item.idx)) theirs.add(item.idx);
  }
  return { ours, theirs };
}

/** Ensure a pick has an explicit `order` array (preserves legacy picks). */
function normalizeOrder(block, pick) {
  if (!pick) return [];
  if (Array.isArray(pick.order)) return pick.order.map((item) => ({ ...item }));
  const out = [];
  block.ours.forEach((_, idx) => { if (pick.ours?.has(idx)) out.push({ from: 'ours', idx }); });
  block.theirs.forEach((_, idx) => { if (pick.theirs?.has(idx)) out.push({ from: 'theirs', idx }); });
  return out;
}

/** The decision for one hunk. `choice`: 'ours' | 'theirs' | 'both' | 'both-reverse' | 'base' | 'none'. */
export function pickFor(block, choice) {
  const items = (side, lines) => (lines || []).map((_, idx) => ({ from: side, idx }));
  let order = [];
  if (choice === 'ours') order = items('ours', block.ours);
  else if (choice === 'theirs') order = items('theirs', block.theirs);
  else if (choice === 'both') order = [...items('ours', block.ours), ...items('theirs', block.theirs)];
  else if (choice === 'both-reverse') order = [...items('theirs', block.theirs), ...items('ours', block.ours)];
  else if (choice === 'base') order = (block.base || []).map((text, idx) => ({ from: 'base', idx, text }));
  else order = [];
  const { ours, theirs } = setsFromOrder(order);
  return { ours, theirs, order, touched: true };
}

/** Toggle one line of a hunk side. Appends in click order; clicking again removes it. */
export function toggleLine(block, pick, side, index) {
  const order = normalizeOrder(block, pick);
  const pos = order.findIndex((item) => item.from === side && item.idx === index);
  if (pos >= 0) order.splice(pos, 1);
  else order.push({ from: side, idx: index });
  const { ours, theirs } = setsFromOrder(order);
  return { ours, theirs, order, touched: true };
}

/** Toggle a whole side ('ours' | 'theirs') while preserving any already-added lines from the other side. */
export function toggleSide(block, pick, side) {
  const lines = block[side] || [];
  const order = normalizeOrder(block, pick);
  if (!lines.length) {
    const { ours, theirs } = setsFromOrder(order);
    return { ours, theirs, order, touched: true };
  }
  const present = new Set(order.filter((i) => i.from === side).map((i) => i.idx));
  const allPresent = lines.every((_, idx) => present.has(idx));
  let nextOrder;
  if (allPresent) {
    nextOrder = order.filter((i) => i.from !== side);
  } else {
    nextOrder = [...order];
    lines.forEach((_, idx) => {
      if (!present.has(idx)) nextOrder.push({ from: side, idx });
    });
  }
  const { ours, theirs } = setsFromOrder(nextOrder);
  return { ours, theirs, order: nextOrder, touched: true };
}

/** Move one output line within a hunk's result up (-1) or down (+1). */
export function moveResultLine(block, pick, resultIndex, delta) {
  if (!isDecided(pick)) return pick;
  const order = normalizeOrder(block, pick);
  const target = resultIndex + delta;
  if (resultIndex < 0 || resultIndex >= order.length || target < 0 || target >= order.length) {
    return pick;
  }
  [order[resultIndex], order[target]] = [order[target], order[resultIndex]];
  const { ours, theirs } = setsFromOrder(order);
  return { ours, theirs, order, touched: true };
}

/** Remove one output line from a hunk's result by its position in the result. */
export function removeResultLine(block, pick, resultIndex) {
  if (!isDecided(pick)) return pick;
  const order = normalizeOrder(block, pick);
  if (resultIndex < 0 || resultIndex >= order.length) return pick;
  order.splice(resultIndex, 1);
  const { ours, theirs } = setsFromOrder(order);
  return { ours, theirs, order, touched: true };
}

/** Replace one hunk's result with inline hand-edited text. */
export function setManualHunk(text) {
  const str = String(text ?? '');
  const order = str === '' ? [] : str.split('\n').map((line) => ({ from: 'manual', text: line }));
  return { ours: new Set(), theirs: new Set(), order, manual: true, touched: true };
}

/** The pick for lines somebody else worked out (the Helper): a known choice when it is one. */
export function pickForLines(block, lines) {
  if (!lines.length) return pickFor(block, 'none');
  const same = ['ours', 'theirs', 'both', 'both-reverse'].map((choice) => pickFor(block, choice))
    .find((pick) => hunkResult(block, pick).join('\n') === lines.join('\n'));
  return same || { ...setManualHunk(''), order: lines.map((text) => ({ from: 'manual', text })) };
}

export function isDecided(pick) {
  return Boolean(pick && pick.touched);
}

/** Which side each line of a hunk's result came from — drives order, colours and editing. */
export function hunkResultSources(block, pick) {
  if (!isDecided(pick)) return [];
  if (Array.isArray(pick.order)) {
    const out = [];
    for (const item of pick.order) {
      if (item.from === 'ours') {
        if (item.idx >= 0 && item.idx < block.ours.length) {
          out.push({ text: block.ours[item.idx], from: 'ours', idx: item.idx });
        }
      } else if (item.from === 'theirs') {
        if (item.idx >= 0 && item.idx < block.theirs.length) {
          out.push({ text: block.theirs[item.idx], from: 'theirs', idx: item.idx });
        }
      } else if (item.from === 'base') {
        const text = item.text ?? (block.base && block.base[item.idx]);
        if (text !== undefined) out.push({ text, from: 'base', idx: item.idx });
      } else {
        out.push({ text: String(item.text ?? ''), from: 'manual' });
      }
    }
    return out;
  }
  return [
    ...block.ours.filter((_, i) => pick.ours.has(i)).map((text, idx) => ({ text, from: 'ours', idx })),
    ...block.theirs.filter((_, i) => pick.theirs.has(i)).map((text, idx) => ({ text, from: 'theirs', idx })),
  ];
}

/** Lines one hunk contributes to the result, in resolved order. */
export function hunkResult(block, pick) {
  return hunkResultSources(block, pick).map((item) => item.text);
}

/** Clone a picks map safely for Undo / Redo snapshots. */
export function clonePicks(picks = {}) {
  const copy = {};
  for (const [h, p] of Object.entries(picks)) {
    if (!p) continue;
    copy[h] = {
      ours: new Set(p.ours || []),
      theirs: new Set(p.theirs || []),
      touched: Boolean(p.touched),
      ...(p.manual ? { manual: true } : {}),
      ...(Array.isArray(p.order) ? { order: p.order.map((i) => ({ ...i })) } : {}),
    };
  }
  return copy;
}

/** Human-readable state key for a hunk pick. */
export function describePick(block, pick) {
  if (!isDecided(pick)) return 'open';
  if (pick.manual) return 'manual';
  const actual = hunkResultSources(block, pick);
  const sig = (list) => list.map((x) => `${x.from}:${x.from === 'manual' ? x.text : x.idx}`).join('|');
  const actualSig = sig(actual);
  const candidates = block.base !== null
    ? ['ours', 'theirs', 'both', 'both-reverse', 'base', 'none']
    : ['ours', 'theirs', 'both', 'both-reverse', 'none'];
  for (const choice of candidates) {
    const ref = hunkResultSources(block, pickFor(block, choice));
    if (sig(ref) === actualSig) return choice;
  }
  return 'custom';
}

/**
 * The whole file as it would be saved. `picks` maps the hunk index (position
 * among the conflict hunks) to its pick. Returns the text and how many hunks
 * are still open.
 */
export function buildResult(blocks, picks = {}) {
  const out = [];
  let hunk = -1;
  let open = 0;
  for (const block of blocks) {
    if (block.type === 'text') { out.push(...block.lines); continue; }
    hunk += 1;
    const pick = picks[hunk];
    if (!isDecided(pick)) open += 1;
    out.push(...hunkResult(block, pick));
  }
  return { text: out.join('\n'), open };
}

/** Line counts of `side` against `base`: added lines and removed lines (multiset). */
export function lineDiff(base, side) {
  const count = (text) => {
    const bag = new Map();
    for (const line of String(text || '').split('\n')) bag.set(line, (bag.get(line) || 0) + 1);
    return bag;
  };
  const b = count(base);
  const s = count(side);
  let added = 0;
  let removed = 0;
  for (const [line, n] of s) if (n > (b.get(line) || 0)) added += n - (b.get(line) || 0);
  for (const [line, n] of b) if (n > (s.get(line) || 0)) removed += n - (s.get(line) || 0);
  return { added, removed };
}

// ---------------------------------------------------------------------------
//  Sequence & word diffing (LCS with prefix/suffix trim)
// ---------------------------------------------------------------------------

const stripCR = (line) => String(line ?? '').replace(/\r$/, '');

/** Lines that stand exactly once in both ranges, in the longest run that keeps their order. */
function anchors(a, b, aLo, aHi, bLo, bHi) {
  const seen = new Map();          // line -> [times in a, place in a, times in b, place in b]
  for (let i = aLo; i < aHi; i += 1) {
    const e = seen.get(a[i]);
    if (e) e[0] += 1; else seen.set(a[i], [1, i, 0, -1]);
  }
  for (let j = bLo; j < bHi; j += 1) {
    const e = seen.get(b[j]);
    if (e) { e[2] += 1; e[3] = j; }
  }
  const pairs = [...seen.values()].filter((e) => e[0] === 1 && e[2] === 1).map((e) => [e[1], e[3]]);
  // `pairs` rises in a; the longest rising run in b keeps both in order.
  const tails = [];
  const before = new Array(pairs.length).fill(-1);
  pairs.forEach(([, j], k) => {
    let lo = 0;
    let hi = tails.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (pairs[tails[mid]][1] < j) lo = mid + 1; else hi = mid;
    }
    if (lo > 0) before[k] = tails[lo - 1];
    tails[lo] = k;
  });
  const out = [];
  for (let k = tails.length ? tails[tails.length - 1] : -1; k >= 0; k = before[k]) out.push(pairs[k]);
  return out.reverse();
}

/**
 * Compute an edit script between two arrays of strings (or lines).
 * Returns ops: { type: 'eq' | 'del' | 'add', aIdx?: number, bIdx?: number, text: string }.
 *
 * A short stretch is compared line with line. A long one is first split at the lines that
 * are unique in both, so two changes far apart never make everything between them a change.
 */
export function diffLines(aInput, bInput) {
  const aRaw = Array.isArray(aInput) ? aInput : String(aInput ?? '').split('\n');
  const bRaw = Array.isArray(bInput) ? bInput : String(bInput ?? '').split('\n');
  const a = aRaw.map(stripCR);
  const b = bRaw.map(stripCR);
  const ops = [];
  const eq = (i, j) => ops.push({ type: 'eq', aIdx: i, bIdx: j, text: aRaw[i] });
  const del = (i) => ops.push({ type: 'del', aIdx: i, text: aRaw[i] });
  const add = (j) => ops.push({ type: 'add', bIdx: j, text: bRaw[j] });

  const exact = (aLo, aHi, bLo, bHi) => {
    const midA = aHi - aLo;
    const midB = bHi - bLo;
    const stride = midB + 1;
    const dp = new Int32Array((midA + 1) * stride);
    for (let i = midA - 1; i >= 0; i -= 1) {
      const row = i * stride;
      const next = (i + 1) * stride;
      for (let j = midB - 1; j >= 0; j -= 1) {
        if (a[aLo + i] === b[bLo + j]) dp[row + j] = dp[next + j + 1] + 1;
        else dp[row + j] = Math.max(dp[next + j], dp[row + j + 1]);
      }
    }
    let i = 0;
    let j = 0;
    while (i < midA && j < midB) {
      if (a[aLo + i] === b[bLo + j]) { eq(aLo + i, bLo + j); i += 1; j += 1; }
      else if (dp[(i + 1) * stride + j] >= dp[i * stride + j + 1]) { del(aLo + i); i += 1; }
      else { add(bLo + j); j += 1; }
    }
    while (i < midA) { del(aLo + i); i += 1; }
    while (j < midB) { add(bLo + j); j += 1; }
  };

  const walk = (aFrom, aTo, bFrom, bTo) => {
    let aLo = aFrom;
    let bLo = bFrom;
    let aHi = aTo;
    let bHi = bTo;
    while (aLo < aHi && bLo < bHi && a[aLo] === b[bLo]) { eq(aLo, bLo); aLo += 1; bLo += 1; }
    while (aHi > aLo && bHi > bLo && a[aHi - 1] === b[bHi - 1]) { aHi -= 1; bHi -= 1; }
    if (aLo === aHi || bLo === bHi || (aHi - aLo) * (bHi - bLo) <= MAX_DIFF_CELLS) {
      exact(aLo, aHi, bLo, bHi);
    } else {
      const fixed = anchors(a, b, aLo, aHi, bLo, bHi);
      if (fixed.length) {
        let i = aLo;
        let j = bLo;
        for (const [ai, bj] of fixed) {
          if (ai < i || bj < j) continue;
          walk(i, ai, j, bj);
          eq(ai, bj);
          i = ai + 1;
          j = bj + 1;
        }
        walk(i, aHi, j, bHi);
      } else {
        // Long and with nothing in common to hold on to: one replaced by the other.
        for (let i = aLo; i < aHi; i += 1) del(i);
        for (let j = bLo; j < bHi; j += 1) add(j);
      }
    }
    for (let i = aHi, j = bHi; i < aTo; i += 1, j += 1) eq(i, j);
  };
  walk(0, a.length, 0, b.length);
  return ops;
}

const TOKEN_RE = /[\p{L}\p{N}_]+|\s+|[^\s\p{L}\p{N}_]/gu;
const tokenize = (line) => String(line ?? '').match(TOKEN_RE) || [];

/** Coalesce adjacent parts with the same `changed` flag. */
function mergeParts(parts) {
  const out = [];
  for (const part of parts) {
    if (!part.text) continue;
    const prev = out[out.length - 1];
    if (prev && prev.changed === part.changed) prev.text += part.text;
    else out.push({ text: part.text, changed: part.changed });
  }
  return out;
}

/**
 * Intra-line word/token diff between two lines. Returns
 * `{ aParts, bParts, similar }` where each part is `{ text, changed }`.
 * If the two lines share less than 25% of characters, `similar` is false and
 * parts stay unhighlighted so unrelated lines aren't noisy rainbows.
 */
export function diffWords(aLine, bLine) {
  const aStr = stripCR(aLine);
  const bStr = stripCR(bLine);
  if (aStr === bStr) {
    return {
      aParts: aStr ? [{ text: aStr, changed: false }] : [],
      bParts: bStr ? [{ text: bStr, changed: false }] : [],
      similar: true,
    };
  }
  const aTok = tokenize(aStr);
  const bTok = tokenize(bStr);
  if (!aTok.length || !bTok.length || aTok.length > MAX_WORD_TOKENS || bTok.length > MAX_WORD_TOKENS) {
    return {
      aParts: aStr ? [{ text: aStr, changed: true }] : [],
      bParts: bStr ? [{ text: bStr, changed: true }] : [],
      similar: false,
    };
  }
  const n = aTok.length;
  const m = bTok.length;
  let start = 0;
  while (start < n && start < m && aTok[start] === bTok[start]) start += 1;
  let aEnd = n;
  let bEnd = m;
  while (aEnd > start && bEnd > start && aTok[aEnd - 1] === bTok[bEnd - 1]) {
    aEnd -= 1;
    bEnd -= 1;
  }
  const midA = aEnd - start;
  const midB = bEnd - start;
  const aFlags = new Array(n).fill(false);
  const bFlags = new Array(m).fill(false);
  let sameChars = 0;
  for (let i = 0; i < start; i += 1) sameChars += aTok[i].length;
  for (let i = aEnd; i < n; i += 1) sameChars += aTok[i].length;

  if (midA * midB > 160_000) {
    for (let i = start; i < aEnd; i += 1) aFlags[i] = true;
    for (let j = start; j < bEnd; j += 1) bFlags[j] = true;
  } else {
    const stride = midB + 1;
    const dp = new Int32Array((midA + 1) * stride);
    for (let i = midA - 1; i >= 0; i -= 1) {
      const row = i * stride;
      const next = (i + 1) * stride;
      for (let j = midB - 1; j >= 0; j -= 1) {
        if (aTok[start + i] === bTok[start + j]) dp[row + j] = dp[next + j + 1] + 1;
        else dp[row + j] = dp[next + j] >= dp[row + j + 1] ? dp[next + j] : dp[row + j + 1];
      }
    }
    let i = 0;
    let j = 0;
    while (i < midA && j < midB) {
      if (aTok[start + i] === bTok[start + j]) {
        sameChars += aTok[start + i].length;
        i += 1;
        j += 1;
      } else if (dp[(i + 1) * stride + j] >= dp[i * stride + j + 1]) {
        aFlags[start + i] = true;
        i += 1;
      } else {
        bFlags[start + j] = true;
        j += 1;
      }
    }
    while (i < midA) { aFlags[start + i] = true; i += 1; }
    while (j < midB) { bFlags[start + j] = true; j += 1; }
  }

  const totalChars = Math.max(aStr.length, bStr.length, 1);
  // Count non-whitespace matched characters so indentation alone doesn't pass similarity.
  const sameNonWs = aTok.reduce((acc, t, idx) => acc + (!aFlags[idx] && /\S/.test(t) ? t.length : 0), 0);
  const similar = sameChars / totalChars >= 0.25 && sameNonWs >= 2;
  if (!similar) {
    return {
      aParts: aStr ? [{ text: aStr, changed: false }] : [],
      bParts: bStr ? [{ text: bStr, changed: false }] : [],
      similar: false,
    };
  }
  return {
    aParts: mergeParts(aTok.map((text, idx) => ({ text, changed: aFlags[idx] }))),
    bParts: mergeParts(bTok.map((text, idx) => ({ text, changed: bFlags[idx] }))),
    similar: true,
  };
}

/**
 * Turn an edit script into paired side-by-side rows (`eq`, `mod`, `del`, `add`),
 * running intra-line word diff on paired del/add lines.
 */
function pairOps(ops, aLines, bLines) {
  const rows = [];
  let k = 0;
  while (k < ops.length) {
    const op = ops[k];
    if (op.type === 'eq') {
      const text = aLines[op.aIdx];
      rows.push({
        kind: 'eq',
        leftIdx: op.aIdx, leftText: text, leftParts: null,
        rightIdx: op.bIdx, rightText: bLines[op.bIdx], rightParts: null,
      });
      k += 1;
      continue;
    }
    const dels = [];
    const adds = [];
    while (k < ops.length && ops[k].type !== 'eq') {
      if (ops[k].type === 'del') dels.push(ops[k].aIdx);
      else adds.push(ops[k].bIdx);
      k += 1;
    }
    const pairs = Math.max(dels.length, adds.length);
    for (let p = 0; p < pairs; p += 1) {
      const li = p < dels.length ? dels[p] : null;
      const ri = p < adds.length ? adds[p] : null;
      if (li !== null && ri !== null) {
        const wd = diffWords(aLines[li], bLines[ri]);
        rows.push({
          kind: 'mod',
          leftIdx: li, leftText: aLines[li], leftParts: wd.similar ? wd.aParts : null,
          rightIdx: ri, rightText: bLines[ri], rightParts: wd.similar ? wd.bParts : null,
        });
      } else if (li !== null) {
        rows.push({
          kind: 'del',
          leftIdx: li, leftText: aLines[li], leftParts: null,
          rightIdx: null, rightText: null, rightParts: null,
        });
      } else {
        rows.push({
          kind: 'add',
          leftIdx: null, leftText: null, leftParts: null,
          rightIdx: ri, rightText: bLines[ri], rightParts: null,
        });
      }
    }
  }
  return rows;
}

/** Side-by-side diff of two texts (used for auto-merged, resolved and modify/delete views). */
export function buildSideBySideDiff(leftText, rightText) {
  const split = (t) => {
    const s = String(t ?? '');
    if (!s) return [];
    const arr = s.split('\n');
    // Drop a lone trailing empty element caused by a final newline for cleaner display.
    if (arr.length && arr[arr.length - 1] === '' && s.endsWith('\n')) arr.pop();
    return arr;
  };
  const aLines = split(leftText);
  const bLines = split(rightText);
  const ops = diffLines(aLines, bLines);
  const rows = pairOps(ops, aLines, bLines).map((r) => ({
    ...r,
    leftNo: r.leftIdx !== null ? r.leftIdx + 1 : null,
    rightNo: r.rightIdx !== null ? r.rightIdx + 1 : null,
  }));
  let added = 0;
  let removed = 0;
  for (const r of rows) {
    if (r.kind === 'add') added += 1;
    else if (r.kind === 'del') removed += 1;
    else if (r.kind === 'mod') { added += 1; removed += 1; }
  }
  return { rows, added, removed };
}

// ---------------------------------------------------------------------------
//  3-way hunk enrichment & exact auto-merged line alignment
// ---------------------------------------------------------------------------

/** Check how each line of `sideLines` changed relative to `baseLines`. */
function sideVsBase(baseLines, sideLines) {
  if (baseLines === null) return sideLines.map(() => 'mod');
  const ops = diffLines(baseLines, sideLines);
  const tags = new Array(sideLines.length).fill('eq');
  let k = 0;
  while (k < ops.length) {
    if (ops[k].type === 'eq') {
      tags[ops[k].bIdx] = 'eq';
      k += 1;
      continue;
    }
    let hasDel = false;
    const adds = [];
    while (k < ops.length && ops[k].type !== 'eq') {
      if (ops[k].type === 'del') hasDel = true;
      else adds.push(ops[k].bIdx);
      k += 1;
    }
    for (const bi of adds) tags[bi] = hasDel ? 'mod' : 'add';
  }
  return tags;
}

/**
 * Align the two sides of a conflict hunk side-by-side with word-level diff
 * highlights between ours & theirs, plus each side's status vs `base`.
 */
export function alignHunkRows(block) {
  const oursVsBase = sideVsBase(block.base, block.ours);
  const theirsVsBase = sideVsBase(block.base, block.theirs);
  const ops = diffLines(block.ours, block.theirs);
  const paired = pairOps(ops, block.ours, block.theirs);
  return paired.map((r) => ({
    kind: r.kind,
    oursIdx: r.leftIdx,
    oursText: r.leftText,
    oursParts: r.leftParts,
    oursVsBase: r.leftIdx !== null ? oursVsBase[r.leftIdx] : null,
    theirsIdx: r.rightIdx,
    theirsText: r.rightText,
    theirsParts: r.rightParts,
    theirsVsBase: r.rightIdx !== null ? theirsVsBase[r.rightIdx] : null,
  }));
}

function findSubsequence(haystack, needle, fromIdx) {
  if (!needle.length) return fromIdx;
  const maxStart = haystack.length - needle.length;
  for (let i = fromIdx; i <= maxStart; i += 1) {
    let ok = true;
    for (let j = 0; j < needle.length; j += 1) {
      if (stripCR(haystack[i + j]) !== stripCR(needle[j])) { ok = false; break; }
    }
    if (ok) return i;
  }
  return -1;
}

function findAnchorEnd(baseLines, lines, cursor, side) {
  if (!lines || !lines.length) return -1;
  const maxLen = Math.min(6, lines.length);
  for (let len = maxLen; len >= 1; len -= 1) {
    const slice = side === 'before' ? lines.slice(lines.length - len) : lines.slice(0, len);
    if (len === 1 && !stripCR(slice[0]).trim()) continue;
    const hit = findSubsequence(baseLines, slice, cursor);
    if (hit >= 0) return side === 'before' ? hit + len : hit;
  }
  return -1;
}

/**
 * When git uses standard `merge` conflict style (no `|||||||` section), derive
 * each hunk's `base` slice from the repository's stage-1 `baseText` by matching
 * the surrounding plain-text anchor lines.
 */
export function enrichHunkBases(blocks, baseText) {
  const hasBase = baseText !== null && baseText !== undefined && String(baseText).length > 0;
  const baseLines = hasBase ? String(baseText).split('\n') : [];
  let cursor = 0;
  return blocks.map((block, bi) => {
    if (block.type !== 'conflict') return block;
    if (block.base !== null) return { ...block, derivedBase: false };
    if (!hasBase) return { ...block, derivedBase: false };
    const prev = bi > 0 && blocks[bi - 1].type === 'text' ? blocks[bi - 1].lines : [];
    const next = bi + 1 < blocks.length && blocks[bi + 1].type === 'text' ? blocks[bi + 1].lines : [];
    const start = prev.length ? findAnchorEnd(baseLines, prev, cursor, 'before') : (bi === 0 ? 0 : -1);
    if (start < 0) return { ...block, derivedBase: false };
    const end = next.length
      ? findAnchorEnd(baseLines, next, start, 'after')
      : (bi === blocks.length - 1 ? baseLines.length : -1);
    if (end < start) return { ...block, derivedBase: false };
    cursor = end;
    return { ...block, base: baseLines.slice(start, end), baseStart: start + 1, derivedBase: true };
  });
}

/**
 * Align each line of `current` (via a per-side skeleton where every conflict
 * hunk uses that side's own lines) against `sideText`. Returns:
 * - `lineInfo`: for each line of `current`, `{ match, sideIdx, sideText, vsBase }`
 * - `hunkStarts`: for each conflict hunk index, its exact 1-based start line in `sideText`
 */
function alignCurrentToSide(blocks, sideKey, sideText) {
  const skeleton = [];
  const skelMeta = []; // { blockIdx, lineIdx } for text, { hunkIdx, sideLineIdx } for conflict
  let hunkIdx = -1;
  blocks.forEach((b, bi) => {
    if (b.type === 'text') {
      b.lines.forEach((text, li) => {
        skeleton.push(text);
        skelMeta.push({ kind: 'text', blockIdx: bi, lineIdx: li });
      });
    } else {
      hunkIdx += 1;
      (b[sideKey] || []).forEach((text, si) => {
        skeleton.push(text);
        skelMeta.push({ kind: 'hunk', hunkIdx, sideLineIdx: si });
      });
    }
  });

  const sideLines = sideText ? String(sideText).split('\n') : [];
  const ops = diffLines(sideLines, skeleton);
  const textInfo = new Map(); // `${bi}:${li}` -> { match, sideIdx, sideText }
  const hunkStarts = new Map();

  let k = 0;
  while (k < ops.length) {
    const op = ops[k];
    if (op.type === 'eq') {
      const meta = skelMeta[op.bIdx];
      if (meta.kind === 'text') {
        textInfo.set(`${meta.blockIdx}:${meta.lineIdx}`, {
          match: true,
          sideIdx: op.aIdx,
          sideText: sideLines[op.aIdx],
        });
      } else if (meta.sideLineIdx === 0) {
        hunkStarts.set(meta.hunkIdx, op.aIdx + 1);
      }
      k += 1;
      continue;
    }
    const dels = [];
    const adds = [];
    while (k < ops.length && ops[k].type !== 'eq') {
      if (ops[k].type === 'del') dels.push(ops[k].aIdx);
      else adds.push(ops[k].bIdx);
      k += 1;
    }
    const pairs = Math.max(dels.length, adds.length);
    for (let p = 0; p < pairs; p += 1) {
      const si = p < dels.length ? dels[p] : null;
      const bi = p < adds.length ? adds[p] : null;
      if (bi === null) continue;
      const meta = skelMeta[bi];
      if (meta.kind === 'text') {
        textInfo.set(`${meta.blockIdx}:${meta.lineIdx}`, {
          match: false,
          sideIdx: si,
          sideText: si !== null ? sideLines[si] : null,
        });
      } else if (meta.sideLineIdx === 0) {
        hunkStarts.set(meta.hunkIdx, (si !== null ? si : (dels.length ? dels[0] : 0)) + 1);
      }
    }
  }
  return { textInfo, hunkStarts };
}

/** Map a 0-based line range `[start, end)` in `sideLines` back to its corresponding lines in `baseLines`. */
function mapSideRangeToBase(baseLines, sideLines, start, end) {
  const ops = diffLines(baseLines, sideLines);
  let k = 0;
  let bStart = null;
  let bEnd = null;
  while (k < ops.length) {
    if (ops[k].type === 'eq') {
      if (ops[k].bIdx >= start && ops[k].bIdx < end) {
        if (bStart === null) bStart = ops[k].aIdx;
        bEnd = ops[k].aIdx + 1;
      }
      k += 1;
      continue;
    }
    const dels = [];
    const adds = [];
    while (k < ops.length && ops[k].type !== 'eq') {
      if (ops[k].type === 'del') dels.push(ops[k].aIdx);
      else adds.push(ops[k].bIdx);
      k += 1;
    }
    const touches = end > start
      ? adds.some((idx) => idx >= start && idx < end)
      : (adds.length === 0 && k < ops.length && ops[k].bIdx === start);
    if (touches && dels.length) {
      if (bStart === null) bStart = dels[0];
      bEnd = dels[dels.length - 1] + 1;
    }
  }
  if (bStart === null || bEnd === null || bEnd < bStart) return null;
  return { base: baseLines.slice(bStart, bEnd), baseStart: bStart + 1 };
}

/**
 * Build the complete 3-way view model for a conflicted file:
 * - enriched `blocks` (each conflict hunk has `base` when derivable, `hunkIdx`, `rows`, exact `oursStart`/`theirsStart`)
 * - plain-text blocks aligned against `ours` and `theirs` so non-conflicting
 *   auto-merged changes are highlighted with word diffs and NEVER folded away.
 */
export function buildFileModel(version) {
  const current = String(version?.current ?? '');
  const baseText = version?.base ?? '';
  const oursText = version?.ours ?? '';
  const theirsText = version?.theirs ?? '';

  const rawBlocks = parseHunks(current);
  const enriched = enrichHunkBases(rawBlocks, baseText);
  const hasSides = oursText.length > 0 || theirsText.length > 0;
  const baseLines = baseText.length > 0 ? String(baseText).split('\n') : [];
  const oursLines = oursText.length > 0 ? String(oursText).split('\n') : [];
  const theirsLines = theirsText.length > 0 ? String(theirsText).split('\n') : [];

  const oursAlign = hasSides ? alignCurrentToSide(enriched, 'ours', oursText) : null;
  const theirsAlign = hasSides ? alignCurrentToSide(enriched, 'theirs', theirsText) : null;
  const baseSet = baseText.length > 0 ? new Set(baseLines.map(stripCR)) : null;

  let fallbackOursNo = 1;
  let fallbackTheirsNo = 1;
  let hunkIdx = -1;
  const blocks = [];

  for (let bi = 0; bi < enriched.length; bi += 1) {
    const b = enriched[bi];
    if (b.type === 'conflict') {
      hunkIdx += 1;
      const oursStart = oursAlign?.hunkStarts.get(hunkIdx) ?? fallbackOursNo;
      const theirsStart = theirsAlign?.hunkStarts.get(hunkIdx) ?? fallbackTheirsNo;
      fallbackOursNo = oursStart + b.ours.length;
      fallbackTheirsNo = theirsStart + b.theirs.length;
      let hunkBlock = b;
      if (hunkBlock.base === null && baseLines.length) {
        const fromOurs = oursLines.length
          ? mapSideRangeToBase(baseLines, oursLines, oursStart - 1, oursStart - 1 + b.ours.length)
          : null;
        const fromTheirs = theirsLines.length
          ? mapSideRangeToBase(baseLines, theirsLines, theirsStart - 1, theirsStart - 1 + b.theirs.length)
          : null;
        const picked = fromOurs || fromTheirs;
        if (picked) {
          hunkBlock = { ...hunkBlock, base: picked.base, baseStart: picked.baseStart, derivedBase: true };
        }
      }
      const rows = alignHunkRows(hunkBlock);
      blocks.push({
        ...hunkBlock,
        blockIdx: bi,
        hunkIdx,
        rows,
        oursStart,
        theirsStart,
      });
      continue;
    }

    const items = [];
    for (let li = 0; li < b.lines.length; li += 1) {
      const text = b.lines[li];
      const key = `${bi}:${li}`;
      const o = oursAlign?.textInfo.get(key) || { match: true, sideIdx: fallbackOursNo - 1, sideText: text };
      const t = theirsAlign?.textInfo.get(key) || { match: true, sideIdx: fallbackTheirsNo - 1, sideText: text };
      if (!hasSides) {
        fallbackOursNo += 1;
        fallbackTheirsNo += 1;
      } else {
        if (o.sideIdx !== null) fallbackOursNo = o.sideIdx + 2;
        if (t.sideIdx !== null) fallbackTheirsNo = t.sideIdx + 2;
      }

      let origin = 'eq';
      let oursParts = null;
      let theirsParts = null;
      let resultParts = null;

      if (hasSides) {
        if (o.match && !t.match) {
          origin = 'ours';
          if (t.sideText !== null) {
            const wd = diffWords(t.sideText, text);
            if (wd.similar) { theirsParts = wd.aParts; oursParts = wd.bParts; resultParts = wd.bParts; }
          }
        } else if (!o.match && t.match) {
          origin = 'theirs';
          if (o.sideText !== null) {
            const wd = diffWords(o.sideText, text);
            if (wd.similar) { oursParts = wd.aParts; theirsParts = wd.bParts; resultParts = wd.bParts; }
          }
        } else if (!o.match && !t.match) {
          origin = 'both';
        } else if (baseSet && stripCR(text) !== '' && !baseSet.has(stripCR(text))) {
          origin = 'both';
        }
      }

      items.push({
        text,
        origin,
        oursText: o.sideText,
        theirsText: t.sideText,
        oursParts,
        theirsParts,
        resultParts,
        oursNo: o.sideIdx !== null ? o.sideIdx + 1 : null,
        theirsNo: t.sideIdx !== null ? t.sideIdx + 1 : null,
      });
    }

    const runs = [];
    for (const item of items) {
      const isChange = item.origin !== 'eq';
      const prev = runs[runs.length - 1];
      if (prev && prev.isChange === isChange && (!isChange || prev.origin === item.origin)) {
        prev.lines.push(item);
      } else {
        runs.push({ isChange, origin: item.origin, lines: [item] });
      }
    }

    blocks.push({
      type: 'text',
      blockIdx: bi,
      lines: b.lines,
      runs,
    });
  }

  const oursStat = lineDiff(baseText, oursText);
  const theirsStat = lineDiff(baseText, theirsText);
  return { blocks, hunkCount: hunkIdx + 1, oursStat, theirsStat };
}
