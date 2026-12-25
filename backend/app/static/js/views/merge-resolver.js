// Merge conflict resolver: a merge that stopped on conflicts stays in
// progress (MERGE_HEAD), and this window finishes it by hand. The conflicted
// file is split into hunks; each hunk takes ours, theirs or both, and the
// result is rebuilt live. The helper only proposes, never writes. Closing
// with unresolved files asks for confirmation first.
import { api, streamChat } from '../api.js';
import { copilotComplete, copilotFeature, loadCopilot } from '../copilot.js';
import { closeModal, confirmAction, esc, icon, modal, toast } from '../ui.js';

/** Split a marker-filled file into plain text and conflict hunks. */
function parseHunks(text) {
  const blocks = [];
  let plain = [], ours = null, theirs = null;
  const flushPlain = () => { if (plain.length) { blocks.push({ type: 'text', lines: plain }); plain = []; } };
  for (const line of String(text || '').split('\n')) {
    if (line.startsWith('<<<<<<<')) { flushPlain(); ours = []; theirs = null; }
    else if (line === '=======' && ours !== null && theirs === null) { theirs = []; }
    else if (line.startsWith('>>>>>>>') && ours !== null && theirs !== null) {
      blocks.push({ type: 'conflict', ours, theirs }); ours = null; theirs = null;
    } else if (ours !== null && theirs === null) { ours.push(line); }
    else if (theirs !== null) { theirs.push(line); }
    else { plain.push(line); }
  }
  flushPlain();
  return blocks;
}

function buildResult(blocks, choices) {
  const out = [];
  blocks.forEach((block, index) => {
    if (block.type === 'text') { out.push(...block.lines); return; }
    const choice = choices[index] || 'both';
    if (choice === 'ours' || choice === 'both') out.push(...block.ours);
    if (choice === 'theirs' || choice === 'both') out.push(...block.theirs);
  });
  return out.join('\n');
}

/** Lines present in `side` but not in `base` (added), and vice versa (removed). */
function lineDiff(base, side) {
  const count = (text) => {
    const bag = new Map();
    for (const line of String(text || '').split('\n')) bag.set(line, (bag.get(line) || 0) + 1);
    return bag;
  };
  const b = count(base), s = count(side);
  const added = new Set(), removed = new Set();
  for (const [line, n] of s) if (n > (b.get(line) || 0)) added.add(line);
  for (const [line, n] of b) if (n > (s.get(line) || 0)) removed.add(line);
  return { added, removed };
}

/** Render one version pane, marking lines in `mark.lines` (added/removed vs base). */
function pane(title, text, mark) {
  const marked = mark && typeof mark === 'object' && mark.lines instanceof Set
    ? mark.lines : null;
  const lines = String(text || '').split('\n').map((line) => {
    const cls = marked && marked.has(line) ? ` class="${mark.cls}"` : '';
    return `<div${cls}>${esc(line) || ' '}</div>`;
  }).join('');
  const stat = mark && typeof mark === 'object' ? mark.stat : null;
  return `<div class="mr-pane">
    <div class="mr-pane-head">${esc(title)}${stat ? ` <span class="tiny faint">${esc(stat)}</span>` : ''}</div>
    <pre class="mr-scroll">${lines}</pre>
  </div>`;
}

function syncScroll(panes) {
  let syncing = false;
  for (const el of panes) {
    el.addEventListener('scroll', () => {
      if (syncing) return;
      syncing = true;
      const ratio = el.scrollHeight > el.clientHeight
        ? el.scrollTop / (el.scrollHeight - el.clientHeight) : 0;
      for (const other of panes) {
        if (other !== el) other.scrollTop = ratio * (other.scrollHeight - other.clientHeight);
      }
      syncing = false;
    });
  }
}

export async function openMergeResolver({ kind, id, onDone }) {
  const base = kind === 'plan' ? `/api/plan-runs/${id}/merge-conflict`
    : `/api/flow-runs/${id}/merge-conflict`;
  let state;
  try {
    state = await api.get(base);
  } catch (err) {
    toast(err.message || 'No open merge conflict', 'err');
    return;
  }
  if (!state.files?.length) {
    toast('Nothing to resolve — the merge is already finished', 'ok');
    onDone?.();
    return;
  }
  await loadCopilot();
  const helperOn = copilotFeature('merge_helper');
  let selected = state.files[0];
  let remaining = [...state.files];
  let choices = {};

  const render = (overlay) => {
    const versions = state.versions.find((v) => v.path === selected) || {};
    const blocks = parseHunks(versions.current || '');
    const hunks = blocks.map((b, i) => ({ ...b, index: i })).filter((b) => b.type === 'conflict');
    const result = buildResult(blocks, choices);
    const resultDiff = lineDiff(versions.base, result);
    const hasMarkers = /^<<<<<<<|^>>>>>>>/m.test(result);
    const done = state.files.length - remaining.length;
    overlay.querySelector('.body').innerHTML = `
      <p class="tiny faint">Merging <span class="mono">${esc(state.branch)}</span> into
        <span class="mono">${esc(state.target)}</span>. Pick a side per conflict hunk —
        the result rebuilds live. Scroll is synced across the three versions.</p>
      <div class="row" style="gap:8px;align-items:center;margin-bottom:8px">
        <span class="tiny">${done} of ${state.files.length} files resolved</span>
        <div style="flex:1;height:6px;border-radius:3px;background:var(--border-soft);overflow:hidden">
          <div style="height:100%;width:${state.files.length ? (done / state.files.length) * 100 : 100}%;background:var(--green)"></div>
        </div>
        <button class="btn small ghost" id="mr-prev" ${state.files.indexOf(selected) <= 0 ? 'disabled' : ''} title="Previous file">← Prev</button>
        <button class="btn small ghost" id="mr-next" ${state.files.indexOf(selected) >= state.files.length - 1 ? 'disabled' : ''} title="Next file">Next →</button>
      </div>
      <div class="row wrap" style="gap:6px;margin:8px 0">
        ${state.files.map((name) => `<button class="btn small mr-file ${name === selected ? 'primary' : 'ghost'}"
          title="${remaining.includes(name) ? 'Open this file — it still has unresolved conflicts' : 'Open this file — already resolved'}"
          data-file="${esc(name)}">${remaining.includes(name) ? icon('warning', 12) : icon('check', 12)}${esc(name)}</button>`).join('')}
      </div>
      <div class="row" style="gap:10px;align-items:flex-start">
        ${pane('Base (common ancestor)', versions.base,
          { cls: 'mr-del', lines: new Set([...lineDiff(versions.base, versions.ours).removed,
                                        ...lineDiff(versions.base, versions.theirs).removed]) })}
        ${pane('Ours (target branch)', versions.ours,
          { cls: 'mr-add', lines: lineDiff(versions.base, versions.ours).added,
            stat: `+${lineDiff(versions.base, versions.ours).added.size} −${lineDiff(versions.base, versions.ours).removed.size}` })}
        ${pane('Theirs (run branch)', versions.theirs,
          { cls: 'mr-add', lines: lineDiff(versions.base, versions.theirs).added,
            stat: `+${lineDiff(versions.base, versions.theirs).added.size} −${lineDiff(versions.base, versions.theirs).removed.size}` })}
      </div>
      <div style="margin-top:12px">
        ${hunks.length ? hunks.map((hunk) => `
          <div class="mr-hunk">
            <div class="row wrap" style="gap:6px;align-items:center">
              <b>Hunk ${hunks.indexOf(hunk) + 1}</b>
              ${['ours', 'both', 'theirs'].map((choice) => `
                <button class="btn small ${((choices[hunk.index] || 'both') === choice) ? 'primary' : 'ghost'}"
                  title="${choice === 'ours' ? 'Take the target branch version of this hunk' : choice === 'theirs' ? 'Take the run branch version of this hunk' : 'Keep both sides of this hunk (ours, then theirs)'}"
                  data-hunk="${hunk.index}" data-choice="${choice}">
                  ${choice === 'ours' ? '← Ours' : choice === 'theirs' ? 'Theirs →' : 'Both'}</button>`).join('')}
            </div>
            <div class="row" style="gap:10px;margin-top:6px">
              ${(() => {
                const pick = (lines, other, chosen) => lines.map((line) => {
                  const unique = !other.includes(line);
                  const cls = unique ? ' class="mr-add"' : '';
                  return `<div${cls}>${esc(line) || ' '}</div>`;
                }).join('');
                const choice = choices[hunk.index] || 'both';
                return `<pre class="mr-hunk-side${choice === 'ours' || choice === 'both' ? ' mr-chosen' : ''}">${pick(hunk.ours, hunk.theirs) || '(nothing)'}</pre>
                <pre class="mr-hunk-side${choice === 'theirs' || choice === 'both' ? ' mr-chosen' : ''}">${pick(hunk.theirs, hunk.ours) || '(nothing)'}</pre>`;
              })()}
            </div>
          </div>`).join('') : '<p class="tiny faint">No conflict markers in this file — it can be saved as-is.</p>'}
      </div>
      <label class="field" style="margin-top:10px"><span class="lbl">Result
        <span class="tiny faint">(+${resultDiff.added.size} −${resultDiff.removed.size} vs base)</span></span>
        ${hasMarkers ? '<span class="tiny" style="color:var(--red)">⚠ result still contains conflict markers</span>' : ''}
        <textarea id="mr-editor" class="mono" style="min-height:200px;width:100%">${esc(result)}</textarea></label>
      <div class="row wrap" style="gap:6px">
        <button class="btn small ghost" id="mr-all-ours" title="Take the target version for every hunk in this file">All ours</button>
        <button class="btn small ghost" id="mr-all-theirs" title="Take the run version for every hunk in this file">All theirs</button>
        <button class="btn small ghost" id="mr-all-both" title="Keep both sides for every hunk in this file">All both</button>
        <button class="btn small primary" id="mr-save" title="Write the result to the file and stage it (git add)">${icon('download', 12)} Save file (stage)</button>
      </div>
      ${helperOn ? `<div style="margin-top:14px;border-top:1px solid var(--border);padding-top:10px">
        <div class="tiny faint" style="margin-bottom:6px">Helper — proposes only, never writes</div>
        <div class="row" style="gap:6px">
          <input type="text" id="mr-instruction" title="What the merged file should end up containing — the helper proposes from this description" style="flex:1" placeholder="Describe what the merged file should contain (optional)">
          <button class="btn small" id="mr-resolve" title="Ask the helper to propose a resolution based on your description above">${icon('bolt', 12)} Resolve by description</button>
          <button class="btn small" id="mr-propose" title="Ask the helper to propose a merged version of this file">${icon('sparkles', 12)} Propose</button>
          <button class="btn small ghost" id="mr-explain" title="Ask the helper why this conflict happened and what each side changed">${icon('info', 12)} Explain</button>
          <button class="btn small ghost" id="mr-translate" title="Translate the text in the result editor (PL ↔ EN)">${icon('globe', 12)} Translate</button>
        </div>
        <div id="mr-helper-out" class="tiny" style="margin-top:8px"></div>
      </div>` : ''}
      <div class="row wrap" style="gap:6px;margin-top:14px">
        <button class="btn small danger" id="mr-abort" title="Discard the merge entirely and return the repository to the target branch as it was">${icon('x', 12)} Abort merge</button>
        <button class="btn small primary" id="mr-complete" title="Commit the resolved merge (two parents) — available once every file is staged" ${remaining.length ? 'disabled' : ''}>${icon('play', 12)} Complete merge</button>
      </div>`;
    syncScroll([...overlay.querySelectorAll('.mr-scroll')]);
    overlay.querySelectorAll('[data-file]').forEach((btn) => {
      btn.onclick = () => { selected = btn.dataset.file; render(overlay); };
    });
    overlay.querySelectorAll('[data-hunk]').forEach((btn) => {
      btn.onclick = () => {
        choices[Number(btn.dataset.hunk)] = btn.dataset.choice;
        render(overlay);
      };
    });
    const editor = overlay.querySelector('#mr-editor');
    const setAll = (choice) => {
      for (const hunk of hunks) choices[hunk.index] = choice;
      render(overlay);
    };
    overlay.querySelector('#mr-all-ours').onclick = () => setAll('ours');
    overlay.querySelector('#mr-all-theirs').onclick = () => setAll('theirs');
    overlay.querySelector('#mr-all-both').onclick = () => setAll('both');
    overlay.querySelector('#mr-prev').onclick = () => {
      const i = state.files.indexOf(selected);
      if (i > 0) { selected = state.files[i - 1]; render(overlay); }
    };
    overlay.querySelector('#mr-next').onclick = () => {
      const i = state.files.indexOf(selected);
      if (i < state.files.length - 1) { selected = state.files[i + 1]; render(overlay); }
    };
    overlay.querySelector('#mr-save').onclick = async () => {
      try {
        const result = await api.post(`${base}/file`, { path: selected, content: editor.value });
        remaining = result.remaining || [];
        toast(remaining.length ? `Saved — ${remaining.length} file(s) left` : 'All files resolved', 'ok');
        // Re-fetch so every file's versions are fresh, then jump to the next
        // unresolved one.
        state = await api.get(base);
        const next = remaining[0];
        if (next) selected = next;
        render(overlay);
      } catch (err) {
        toast(err.message || 'Could not save the file', 'err');
      }
    };
    overlay.querySelector('#mr-abort').onclick = async () => {
      if (!await confirmAction('Abort the merge? The repository returns to the target branch as it was.', 'Abort')) return;
      await api.post(`${base}/abort`, {});
      toast('Merge aborted', 'ok');
      closeModal();
      onDone?.();
    };
    overlay.querySelector('#mr-complete').onclick = async () => {
      const result = await api.post(`${base}/complete`, {});
      toast(`Merged into ${result.target || 'the target branch'}`, 'ok');
      closeModal();
      onDone?.();
    };
    if (helperOn) {
      const out = overlay.querySelector('#mr-helper-out');
      const busy = (btn, on) => {
        btn.disabled = on;
        btn.dataset.label = btn.dataset.label || btn.textContent.trim();
        btn.innerHTML = on ? `<span class="mr-spin">${icon('refresh', 12)}</span> Thinking…` : btn.dataset.label;
      };
      const ask = async (btn, fn) => {
        busy(btn, true);
        out.innerHTML = `<span class="mr-spin">${icon('refresh', 12)}</span> Thinking…`;
        try { out.innerHTML = `<pre class="mono" style="white-space:pre-wrap;font-size:12px">${esc(await fn())}</pre>`; }
        catch (err) { out.textContent = err.message || 'Helper failed'; }
        busy(btn, false);
      };
      const streamProposal = async (btn, instruction) => {
        busy(btn, true);
        out.innerHTML = `<span class="mr-spin">${icon('refresh', 12)}</span> Thinking…`;
        editor.value = '';
        try {
          await streamChat(`${base}/propose/stream`,
            { path: selected, ...(instruction ? { instruction } : {}) },
            { onDelta: (delta) => { editor.value += delta; } });
          out.innerHTML = 'Proposal streamed into the editor — review, then Save file.';
        } catch (err) {
          out.textContent = err.message || 'Helper failed';
        }
        busy(btn, false);
      };
      overlay.querySelector('#mr-propose').onclick = (e) => streamProposal(e.currentTarget, '');
      overlay.querySelector('#mr-resolve').onclick = (e) => {
        const instruction = overlay.querySelector('#mr-instruction').value.trim();
        if (!instruction) { out.textContent = 'Describe what the merged file should contain first.'; return; }
        streamProposal(e.currentTarget, instruction);
      };
      overlay.querySelector('#mr-explain').onclick = (e) => ask(e.currentTarget, async () => {
        const reply = await copilotComplete('explain', {
          prompt: `Merge conflict in ${selected}. Base, ours (target) and theirs (run) versions are in the resolver. Explain why this conflict likely happened and what each side changed.`,
          status: 'conflict',
        });
        return reply.text || reply;
      });
      overlay.querySelector('#mr-translate').onclick = (e) => ask(e.currentTarget, async () => {
        const reply = await copilotComplete('translate', { text: editor.value });
        return reply.text || reply;
      });
    }
  };

  const overlay = modal({
    title: 'Resolve merge conflicts',
    body: '',
    wide: true,
    actions: [{ label: 'Close', kind: 'ghost' }],
    confirmClose: async () => {
      if (!remaining.length) return true;
      return confirmAction(
        `There are still ${remaining.length} unresolved file(s). Leave the merge in progress?`,
        'Leave anyway');
    },
    onMount: (overlay) => render(overlay),
  });
  const modalEl = overlay.querySelector('.modal');
  if (modalEl) modalEl.style.maxWidth = '1440px';
  const bodyEl = overlay.querySelector('.body');
  if (bodyEl) bodyEl.style.maxHeight = '84vh';
  // Maximize / restore: fill the viewport for long files.
  const headerRight = overlay.querySelector('header .right');
  if (headerRight && modalEl) {
    let maximized = false;
    const toggle = document.createElement('button');
    toggle.className = 'btn small ghost';
    toggle.title = 'Maximize / restore the window';
    toggle.innerHTML = icon('grid', 14);
    toggle.onclick = () => {
      maximized = !maximized;
      modalEl.style.maxWidth = maximized ? 'calc(100vw - 32px)' : '1440px';
      modalEl.style.width = maximized ? 'calc(100vw - 32px)' : '';
      if (bodyEl) bodyEl.style.maxHeight = maximized ? '92vh' : '84vh';
    };
    headerRight.appendChild(toggle);
  }
  return overlay;
}
