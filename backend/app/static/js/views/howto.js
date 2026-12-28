import { api } from '../api.js';
import { esc, icon, toast } from '../ui.js';
import { md } from '../md.js';

// The "Help" view — the How to recipes from docs/howto/, rendered exactly
// as written. The list comes from the manifest; articles are fetched raw
// and rendered with the shared md() renderer. Editing a .md file changes
// this view without a code change. The chrome follows Settings: static
// cards with an icon head, a summary badge and separated meta rows.

const VERDICTS = {
  'local': ['Local', 'ok'],
  'local-via-gateway': ['Local via gateway', 'run'],
  'hybrid-only': ['Hybrid only / not local', 'err'],
};

const KIND_ICONS = { engine: 'prompt', gateway: 'globe', setup: 'machine', guide: 'note' };
const KIND_GROUPS = { engine: 'Engines', gateway: 'Gateway', setup: 'Machine setup', guide: 'Guides' };
const OS_LABELS = { ubuntu: 'Linux (Ubuntu)', windows: 'Windows', macos: 'macOS' };
const SETUP_OS_KEY = 'orch_howto_setup_os';
const KIND_SUBTITLES = {
  gateway: 'Local-only LLM Router gateway',
  guide: 'General guidance, read first',
};

function saveSetupOs(os) {
  if (!os || !OS_LABELS[os]) return;
  try { localStorage.setItem(SETUP_OS_KEY, os); } catch { /* storage unavailable */ }
}

async function copyCodeText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove();
    return ok;
  }
}

function verdictBadge(verdict) {
  const [label, cls] = VERDICTS[verdict] || [verdict || '', ''];
  return label ? `<span class="badge ${cls}">${esc(label)}</span>` : '';
}

function kindIcon(kind) {
  return KIND_ICONS[kind] || 'note';
}

function kindSubtitle(entry) {
  if (entry.kind === 'engine') return `Local setup — ${entry.engine || 'engine'}`;
  if (entry.kind === 'setup') return `Host packages & worker — ${OS_LABELS[entry.os] || entry.os || 'OS'}`;
  return KIND_SUBTITLES[entry.kind] || 'General guidance, read first';
}

function kindLabel(entry) {
  if (entry.kind === 'engine') return `engine: ${esc(entry.engine || '')}`;
  if (entry.kind === 'setup') return `setup: ${esc(OS_LABELS[entry.os] || entry.os || '')}`;
  if (entry.kind === 'gateway') return 'gateway';
  return 'guide';
}

function verifiedText(entry) {
  if (!entry.verified_on) return '';
  if (entry.kind === 'setup') return `updated on ${esc(entry.verified_on)}`;
  return entry.verified_cli_version
    ? `verified with CLI v${esc(entry.verified_cli_version)} on ${esc(entry.verified_on)}`
    : `verified against vendor docs on ${esc(entry.verified_on)}`;
}

function entryCard(entry) {
  const summary = verdictBadge(entry.verdict);
  const typeValue = entry.kind === 'engine'
    ? `<span class="mono howto-num-value">${esc(entry.engine || '')}</span>`
    : entry.kind === 'setup'
      ? `<span class="howto-num-value">${esc(OS_LABELS[entry.os] || entry.os || '')}</span>`
      : `<span class="howto-num-value">${entry.kind === 'gateway' ? 'Gateway' : 'Guide'}</span>`;
  const typeHint = entry.kind === 'engine'
    ? 'Local setup recipe'
    : entry.kind === 'setup'
      ? 'Packages, worker & CLIs'
      : entry.kind === 'gateway' ? 'Shared local endpoint' : 'General guidance';
  const verifiedRow = entry.verified_on ? `
      <div class="settings-num-row">
        <span class="settings-num-meta">
          <span class="lbl">Verified</span>
          <span class="hint">${entry.kind === 'setup' ? 'checked against package docs' : entry.verified_cli_version ? 'checked against the CLI' : 'checked against vendor docs'}</span>
        </span>
        <span class="mono howto-num-value">${entry.verified_cli_version ? `v${esc(entry.verified_cli_version)} · ` : 'docs · '}${esc(entry.verified_on)}</span>
      </div>` : '';
  return `
    <a class="card settings-card howto-card" href="#/howto/${esc(entry.slug)}">
      <div class="card-head-row settings-card-head settings-card-head-static howto-card-head">
        <span class="stat-section-icon">${icon(kindIcon(entry.kind), 15)}</span>
        <span class="settings-card-title">
          <b>${esc(entry.title)}</b>
          <small class="tiny faint">${esc(kindSubtitle(entry))}</small>
        </span>
        ${summary ? `<span class="settings-card-summary">${summary}</span>` : ''}
        <span class="card-chev howto-chev">${icon('chevronDown', 14)}</span>
      </div>
      <div class="settings-card-body">
        <div class="settings-num-list">
          <div class="settings-num-row">
            <span class="settings-num-meta">
              <span class="lbl">Type</span>
              <span class="hint">${typeHint}</span>
            </span>
            ${typeValue}
          </div>
          ${verifiedRow}
        </div>
        <div class="settings-card-foot">
          <span class="btn ghost sm">Open recipe ${icon('chevronDown', 12, 'howto-foot-chev')}</span>
        </div>
      </div>
    </a>`;
}

async function listView(ctx) {
  ctx.setChrome('Help', '',
    '<span>Recipes for running the engine CLIs locally — EnvSets, config files, and '
    + 'gateway setups, each with a verdict and a "prove it" checklist. '
    + 'The pages are the <code>docs/howto/</code> files, rendered as written.</span>');
  let data;
  try {
    data = await api.get('/api/howto');
  } catch (err) {
    if (ctx.stale) return;
    ctx.view.innerHTML =
      `<div class="notice err">Could not load the how-to index: ${esc(err.message)}</div>`;
    return;
  }
  if (ctx.stale) return;
  const entries = data.entries || [];
  if (!entries.length) {
    ctx.view.innerHTML = '<div class="empty">No how-to recipes yet.</div>';
    return;
  }
  // Setup guides form their own 3-column row (Ubuntu / Windows / macOS),
  // Engines always form their own full-width row (4 cards per row).
  // Everything else goes on the top row: Guides take two columns (their
  // cards side by side), each remaining group takes one column.
  const setupEntries = [];
  const engineEntries = [];
  const topGroups = [];
  for (const entry of entries) {
    const kind = entry.kind || 'guide';
    if (kind === 'setup') {
      setupEntries.push(entry);
      continue;
    }
    if (kind === 'engine') {
      engineEntries.push(entry);
      continue;
    }
    let group = topGroups.find((g) => g.kind === kind);
    if (!group) {
      group = { kind, entries: [] };
      topGroups.push(group);
    }
    group.entries.push(entry);
  }
  topGroups.sort((a, b) => (a.kind === 'guide' ? 0 : 1) - (b.kind === 'guide' ? 0 : 1));
  const groupHtml = (group) => {
    const wide = group.kind === 'guide';
    return `<section class="howto-group${wide ? ' howto-group--wide' : ''}">`
      + `<div class="settings-group-title">${esc(KIND_GROUPS[group.kind] || 'Guides')}</div>`
      + `<div class="${wide ? 'howto-guides-grid' : 'howto-single-grid'}">`
      + group.entries.map(entryCard).join('') + '</div></section>';
  };
  const topHtml = topGroups.length
    ? `<div class="howto-top${topGroups.length === 1 ? ' is-single' : ''}">`
      + topGroups.map(groupHtml).join('') + '</div>'
    : '';
  const setupHtml = setupEntries.length
    ? `<section class="howto-group howto-setup-group">`
      + `<div class="settings-group-title">${esc(KIND_GROUPS.setup)}</div>`
      + `<div class="howto-setup-grid">` + setupEntries.map(entryCard).join('') + '</div></section>'
    : '';
  const enginesHtml = engineEntries.length
    ? `<section class="howto-group howto-engines-group">`
      + `<div class="settings-group-title">${esc(KIND_GROUPS.engine)}</div>`
      + `<div class="howto-engines-grid">` + engineEntries.map(entryCard).join('') + '</div></section>'
    : '';
  ctx.view.innerHTML = `<div class="settings-page howto-page howto-list-page">${topHtml}${setupHtml}${enginesHtml}</div>`;
}

// Every manifest article starts with a single-# heading that repeats the
// manifest title; the card head shows the title instead.
function stripLeadingTitle(markdown) {
  return String(markdown || '').replace(/^\s*#[^#\n][^\n]*\n?/, '');
}

async function articleView(slug, ctx) {
  ctx.setChrome('Help');
  let article;
  try {
    article = await api.get(`/api/howto/${encodeURIComponent(slug)}`);
  } catch (err) {
    if (ctx.stale) return;
    if (err.status === 404) {
      ctx.view.innerHTML = `<div class="notice err">No how-to recipe “${esc(slug)}”. `
        + '<a href="#/howto">Back to the list</a>.</div>';
    } else {
      ctx.view.innerHTML =
        `<div class="notice err">Could not load the recipe: ${esc(err.message)}</div>`;
    }
    return;
  }
  if (ctx.stale) return;
  // The manifest only decorates the head (kind, verdict, verified) — a
  // failure here must not hide an article that loaded fine.
  let meta = null;
  let slugs = null;
  let setupSiblings = [];
  try {
    const manifest = await api.get('/api/howto');
    const entries = manifest.entries || [];
    meta = entries.find((entry) => entry.slug === slug) || null;
    slugs = new Set(entries.map((entry) => entry.slug));
    if (meta && meta.kind === 'setup') {
      setupSiblings = entries.filter((entry) => entry.kind === 'setup');
      saveSetupOs(meta.os);
    }
  } catch { /* render without the head meta and leave links plain */ }
  if (ctx.stale) return;
  ctx.setChrome(article.title || 'Help',
    `<a class="btn ghost sm" href="#/howto">← All recipes</a>`);
  const subtitle = meta
    ? [kindLabel(meta), verifiedText(meta)].filter(Boolean).join(' · ')
    : '';
  const summary = meta ? verdictBadge(meta.verdict) : '';
  const osTabsHtml = setupSiblings.length > 1
    ? `<div class="proj-tabs howto-setup-tabs" role="tablist" aria-label="Operating system">`
      + setupSiblings.map((entry) =>
        `<a class="tab${entry.slug === slug ? ' on' : ''}" role="tab" `
        + `aria-selected="${entry.slug === slug}" `
        + `href="#/howto/${encodeURIComponent(entry.slug)}">`
        + `${esc(OS_LABELS[entry.os] || entry.title)}</a>`).join('')
      + `</div>`
    : '';
  ctx.view.innerHTML = `
    <div class="settings-page howto-page">
      ${osTabsHtml}
      <div class="card settings-card howto-article-card">
        <div class="card-head-row settings-card-head settings-card-head-static howto-article-head">
          <span class="stat-section-icon">${icon(kindIcon(meta && meta.kind), 15)}</span>
          <span class="settings-card-title">
            <b>${esc(article.title || 'Help')}</b>
            ${subtitle ? `<small class="tiny faint">${subtitle}</small>` : ''}
          </span>
          ${summary ? `<span class="settings-card-summary">${summary}</span>` : ''}
        </div>
        <div class="settings-card-body howto-article-body">
          <article class="body-text howto-article">${md(stripLeadingTitle(article.markdown))}</article>
        </div>
      </div>
    </div>`;
  // Wire the copy buttons md() renders on fenced code blocks (same pattern as chat.js).
  // Attach to the freshly rendered .howto-article so navigating between articles
  // never stacks duplicate listeners if ctx.view is reused.
  ctx.view.querySelector('.howto-article')?.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('[data-copy-code]');
    if (!btn) return;
    ev.preventDefault();
    const code = btn.closest('pre')?.querySelector('code')?.textContent || '';
    if (await copyCodeText(code)) toast('Code copied', 'ok');
    else toast('Copy failed', 'err');
  });
  // md() marks a sibling link like [Principles](principles.md) as a file
  // candidate (a.fpath, no href) — in Help it is a recipe, not a file.
  // Point the ones the manifest knows about at their #/howto/ route.
  if (!slugs) return;
  ctx.view.querySelectorAll('a.fpath[data-path]').forEach((link) => {
    const target = link.dataset.path.replace(/^\.\//, '');
    if (!/^[^/]+\.md$/i.test(target)) return;
    const targetSlug = target.slice(0, -3);
    if (!slugs.has(targetSlug)) return;
    link.removeAttribute('data-path');
    link.removeAttribute('title');
    link.setAttribute('href', `#/howto/${encodeURIComponent(targetSlug)}`);
    link.classList.remove('fpath');
  });
}

export async function howtoView(args, ctx) {
  if (args && args[0]) await articleView(args[0], ctx);
  else await listView(ctx);
}
