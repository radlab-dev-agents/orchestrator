import { api } from '../api.js';
import { esc, icon, infoButton, toast } from '../ui.js';
import { md } from '../md.js';

// The "Help" view — how the app works and how to set up engines and machines,
// from docs/howto/, rendered exactly as written. The list comes from the manifest; articles are fetched raw
// and rendered with the shared md() renderer. Editing a .md file changes
// this view without a code change. The chrome follows Settings: static
// cards with an icon head, a summary badge and separated meta rows.

const VERDICTS = {
  'local': ['Local', 'ok'],
  'local-via-gateway': ['Local via gateway', 'run'],
  'hybrid-only': ['Hybrid only / not local', 'err'],
};

const KIND_ICONS = { feature: 'help', engine: 'prompt', gateway: 'globe', setup: 'machine', guide: 'note' };
const KIND_GROUPS = { feature: 'Using the app', engine: 'Engines', gateway: 'Gateway', setup: 'Machine setup', guide: 'Guides' };
const OS_LABELS = { ubuntu: 'Linux (Ubuntu)', windows: 'Windows', macos: 'macOS' };
const KIND_SUBTITLES = {
  gateway: 'Local-only LLM Router gateway',
  guide: 'General guidance, read first',
};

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
  if (entry.kind === 'feature') return esc(entry.about);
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
  if (entry.kind === 'feature') {
    return `<a class="card howto-topic" href="#/howto/${esc(entry.slug)}"><b>${esc(entry.title)}</b>
      <span class="tiny muted">${esc(entry.about)}</span></a>`;
  }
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

const GROUP_ORDER = ['feature', 'guide', 'gateway', 'setup', 'engine'];

/** The articles in the order the menu shows them; `prev` and `next` follow it too. */
const inMenuOrder = (entries) => GROUP_ORDER.flatMap((kind) => entries.filter((e) => (e.kind || 'guide') === kind));

/** The menu on the left: every article, in its group. On a narrow screen it folds. */
function menuHtml(entries, slug = '') {
  const link = (href, label, on) => `<a href="${href}"${on ? ' class="on" aria-current="page"' : ''}>${esc(label)}</a>`;
  const groups = GROUP_ORDER.map((kind) => {
    const own = entries.filter((e) => (e.kind || 'guide') === kind);
    return own.length ? `<div class="help-menu-title">${esc(KIND_GROUPS[kind])}</div>${own.map((e) => (
      link(`#/howto/${encodeURIComponent(e.slug)}`,
        kind === 'setup' ? OS_LABELS[e.os] || e.title : e.title, e.slug === slug))).join('')}` : '';
  }).join('');
  return `<details class="help-menu"${window.matchMedia('(max-width: 900px)').matches ? '' : ' open'}>
    <summary>${icon('list', 14)} All help topics</summary>
    <nav aria-label="Help topics">${link('#/howto', 'Overview', !slug)}${groups}</nav></details>`;
}

async function listView(ctx) {
  ctx.setChrome('Help', '', infoButton('How the app works, and how to set up the engines and computers your agents work on. A setup guide says when it was last checked.'));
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
  const features = entries.filter((entry) => entry.kind === 'feature');
  const setupEntries = [];
  const engineEntries = [];
  const topGroups = [];
  for (const entry of entries) {
    const kind = entry.kind || 'guide';
    if (kind === 'feature') continue;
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
  const featuresHtml = features.length
    ? `<section class="howto-group"><div class="settings-group-title">${esc(KIND_GROUPS.feature)}</div>
        <div class="howto-setup-grid">${features.map(entryCard).join('')}</div></section>` : '';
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
  ctx.view.innerHTML = `<div class="help">${menuHtml(entries)}
    <div class="settings-page howto-page howto-list-page">${featuresHtml}${topHtml}${setupHtml}${enginesHtml}</div></div>`;
}

// Every manifest article starts with a single-# heading that repeats the
// manifest title; the card head shows the title instead.
function stripLeadingTitle(markdown) {
  return String(markdown || '').replace(/^\s*#[^#\n][^\n]*\n?/, '');
}

/** "On this page": the headings of the article. The address stays the same — it is the
 *  route of the app — so an entry scrolls instead of being a link. */
function wireToc(root) {
  const heads = [...root.querySelectorAll('.howto-article > h3')];
  const toc = root.querySelector('.help-toc');
  if (heads.length < 2) { toc.remove(); return; }
  toc.innerHTML = `<div class="help-menu-title">On this page</div>${
    heads.map((head) => `<button type="button">${esc(head.textContent)}</button>`).join('')}`;
  const buttons = [...toc.querySelectorAll('button')];
  buttons.forEach((btn, n) => { btn.onclick = () => heads[n].scrollIntoView({ behavior: 'smooth', block: 'start' }); });
  const scroller = document.getElementById('view');
  const mark = () => {
    if (!toc.isConnected) { scroller.removeEventListener('scroll', mark); return; }
    const top = scroller.getBoundingClientRect().top + 60;
    const atEnd = scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 4;
    const now = atEnd ? heads.length - 1
      : Math.max(0, heads.findLastIndex((head) => head.getBoundingClientRect().top <= top));
    buttons.forEach((btn, n) => btn.classList.toggle('on', n === now));
  };
  scroller.addEventListener('scroll', mark, { passive: true });
  mark();
}

async function articleView(slug, ctx) {
  ctx.setChrome('Help');
  // The manifest gives the menu and the head (kind, verdict, verified) — a failure
  // here must not hide an article that loads fine, nor the other way round.
  const [article, entries] = await Promise.all([
    api.get(`/api/howto/${encodeURIComponent(slug)}`).catch((error) => ({ error })),
    api.get('/api/howto').then((data) => inMenuOrder(data.entries || [])).catch(() => []),
  ]);
  if (ctx.stale) return;
  if (article.error) {
    const why = article.error.status === 404 ? `There is no help topic “${slug}”.`
      : `Could not load the topic: ${article.error.message}`;
    ctx.view.innerHTML = `<div class="help">${menuHtml(entries, slug)}
      <div class="notice err">${esc(why)} <a href="#/howto">All help topics</a></div></div>`;
    return;
  }
  const at = entries.findIndex((entry) => entry.slug === slug);
  const meta = entries[at] || null;
  const slugs = new Set(entries.map((entry) => entry.slug));
  ctx.setChrome(article.title || 'Help');
  const subtitle = meta
    ? [kindLabel(meta), verifiedText(meta)].filter(Boolean).join(' · ')
    : '';
  const summary = meta ? verdictBadge(meta.verdict) : '';
  const step = (entry, label, cls) => (entry ? `<a class="help-step ${cls}" href="#/howto/${encodeURIComponent(entry.slug)}">
    <small>${label}</small><b>${esc(entry.title)}</b></a>` : '<span></span>');
  ctx.view.innerHTML = `<div class="help has-toc">${menuHtml(entries, slug)}
    <div class="settings-page howto-page">
      <nav class="help-crumbs tiny" aria-label="Where you are"><a href="#/howto">Help</a>${
        meta ? ` <span>›</span> ${esc(KIND_GROUPS[meta.kind] || 'Guides')}` : ''} <span>›</span> <span>${esc(article.title || '')}</span></nav>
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
      ${at < 0 ? '' : `<nav class="help-steps" aria-label="Next topics">${step(entries[at - 1], '← Previous', '')}${step(entries[at + 1], 'Next →', 'is-next')}</nav>`}
    </div>
    <nav class="help-toc" aria-label="On this page"></nav>
  </div>`;
  wireToc(ctx.view);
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
  if (!slugs.size) return;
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
