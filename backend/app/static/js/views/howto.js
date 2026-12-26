import { api } from '../api.js';
import { esc } from '../ui.js';
import { md } from '../md.js';

// The "Help" view — the How to recipes from docs/howto/, rendered exactly
// as written. The list comes from the manifest; articles are fetched raw
// and rendered with the shared md() renderer. Editing a .md file changes
// this view without a code change.

const VERDICTS = {
  'local': ['Local', 'ok'],
  'local-via-gateway': ['Local via gateway', 'run'],
  'hybrid-only': ['Hybrid only / not local', 'err'],
};

function verdictBadge(verdict) {
  const [label, cls] = VERDICTS[verdict] || [verdict || '', ''];
  return label ? `<span class="badge ${cls}">${esc(label)}</span>` : '';
}

function verifiedLine(entry) {
  if (!entry.verified_on) return '';
  const what = entry.verified_cli_version
    ? `verified with CLI <code>${esc(entry.verified_cli_version)}</code>`
    : 'verified against vendor docs';
  return `<span class="tiny faint">${what} on ${esc(entry.verified_on)}</span>`;
}

function kindLabel(entry) {
  if (entry.kind === 'engine') return `engine: ${esc(entry.engine || '')}`;
  if (entry.kind === 'gateway') return 'gateway';
  return 'guide';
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
  ctx.view.innerHTML = `<div class="card-list">` + entries.map((entry) => `
    <a class="card howto-card" href="#/howto/${esc(entry.slug)}">
      <div class="row" style="gap:8px">
        <b>${esc(entry.title)}</b>
        ${verdictBadge(entry.verdict)}
      </div>
      <div class="row wrap" style="gap:10px;margin-top:4px">
        <span class="tiny faint">${kindLabel(entry)}</span>
        ${verifiedLine(entry)}
      </div>
    </a>`).join('') + '</div>';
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
  ctx.setChrome(article.title || 'Help',
    `<a class="btn ghost sm" href="#/howto">← All recipes</a>`);
  ctx.view.innerHTML = `<article class="body-text howto-article">${md(article.markdown)}</article>`;
  // md() marks a sibling link like [Principles](principles.md) as a file
  // candidate (a.fpath, no href) — in Help it is a recipe, not a file.
  // Point the ones the manifest knows about at their #/howto/ route.
  let slugs = null;
  try {
    const { entries } = await api.get('/api/howto');
    slugs = new Set((entries || []).map((entry) => entry.slug));
  } catch { /* leave the links plain rather than point at a 404 */ }
  if (ctx.stale || !slugs) return;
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
