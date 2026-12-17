import { icon as svgIcon } from './ui.js';

// Theme handling: auto (follow the OS) | light | dark.
// The resolved value is always written to <html data-theme="...">, so the CSS
// only needs two palettes and switching never causes a flash of a wrong theme.
// index.html contains a matching inline snippet that runs before first paint.
const KEY = 'orch_theme';
export const MODES = ['auto', 'light', 'dark'];

export function themeMode() {
  const stored = localStorage.getItem(KEY) || 'auto';
  return MODES.includes(stored) ? stored : 'auto';
}

function systemTheme() {
  const mq = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)');
  return mq && mq.matches ? 'dark' : 'light';
}

export function resolvedTheme(mode = themeMode()) {
  return mode === 'auto' ? systemTheme() : mode;
}

function paintToggle(mode, resolved) {
  const btn = document.getElementById('theme-toggle');
  if (!btn) return;
  const ico = resolved === 'dark' ? svgIcon('sun', 14) : svgIcon('moon', 14);
  const hint = resolved === 'dark' ? 'light' : 'dark';
  btn.innerHTML = `<span class="ico">${ico}</span><span class="mode">${mode === 'auto' ? 'auto' : hint}</span>`;
  btn.title = `Theme: ${resolved} (${mode}). Click for ${hint}.`;
  btn.setAttribute('aria-label', `Switch to ${hint} theme`);
}

export function applyTheme(mode = themeMode()) {
  const resolved = resolvedTheme(mode);
  document.documentElement.dataset.theme = resolved;
  document.documentElement.dataset.themeMode = mode;
  paintToggle(mode, resolved);
  return resolved;
}

export function setThemeMode(mode) {
  localStorage.setItem(KEY, MODES.includes(mode) ? mode : 'auto');
  return applyTheme(mode);
}

// The sun/moon button is a plain light<->dark switch: choosing one of them is
// an explicit decision, so "auto" is only reachable from Settings.
export function toggleTheme() {
  return setThemeMode(resolvedTheme() === 'dark' ? 'light' : 'dark');
}

export function initTheme() {
  applyTheme();
  if (window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = () => { if (themeMode() === 'auto') applyTheme('auto'); };
    if (mq.addEventListener) mq.addEventListener('change', onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }
}
