import { esc } from '../ui.js';
import { tagsDefinitionSection } from './definitions/tags.js';

// The "Definitions" hub under System. Tags are the first definition type;
// future definitions live beside `views/definitions/tags.js` and are added
// to `DEFINITION_SECTIONS` below. Deep links follow `#/definitions/<key>`
// (`#/definitions` opens the first section).

export const DEFINITION_SECTIONS = [
  {
    key: 'tags',
    label: 'Tags',
    description: 'Global colored labels assignable across entities.',
    render: tagsDefinitionSection,
  },
];

function resolveSection(args) {
  const requested = Array.isArray(args) ? String(args[0] || '').trim().toLowerCase() : '';
  return DEFINITION_SECTIONS.find((section) => section.key === requested) || DEFINITION_SECTIONS[0];
}

export async function definitionsView(args, ctx) {
  const active = resolveSection(args);
  const tabsHtml = DEFINITION_SECTIONS.map((section) => {
    const on = section.key === active.key ? ' on' : '';
    return `<div class="tab${on}" data-def-tab="${esc(section.key)}" title="${esc(section.description || '')}">${esc(section.label)}</div>`;
  }).join('');

  ctx.view.innerHTML = `
    ${DEFINITION_SECTIONS.length > 1 ? `<div class="proj-tabs mt-0" id="def-tabs">${tabsHtml}</div>` : ''}
    <div id="def-section"></div>`;

  ctx.view.querySelectorAll('[data-def-tab]').forEach((tab) => {
    tab.onclick = () => {
      const key = tab.dataset.defTab;
      if (key !== active.key) ctx.navigate(`#/definitions/${key}`);
    };
  });

  const sectionEl = ctx.view.querySelector('#def-section');
  const sectionCtx = {
    view: sectionEl,
    get stale() { return ctx.stale; },
    setChrome(_title, actionsHtml = '', infoHtml = '', stateHtml = '') {
      ctx.setChrome(active.label, actionsHtml, infoHtml, stateHtml);
    },
    flush(fullscreen) { ctx.flush?.(fullscreen); },
    navigate(hash) { ctx.navigate(hash); },
  };
  await active.render(sectionCtx);
}
