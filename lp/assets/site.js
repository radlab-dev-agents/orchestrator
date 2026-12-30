// What both pages share: the theme switch, the copy buttons and the system in the console.
const root = document.documentElement;

document.querySelectorAll('[data-theme-toggle]').forEach((button) => {
  button.addEventListener('click', () => {
    const dark = root.dataset.theme ? root.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
    root.dataset.theme = dark ? 'light' : 'dark';
    try { localStorage.setItem('syqenza_lp_theme', root.dataset.theme); } catch { /* lasts for this page */ }
    dispatchEvent(new Event('themechange'));
  });
});

document.querySelectorAll('[data-copy]').forEach((button) => {
  const label = button.textContent;
  button.addEventListener('click', async () => {
    const pre = button.parentElement.querySelector('pre');
    try { await navigator.clipboard.writeText(pre.textContent); } catch {
      // No clipboard on a plain http page: at least select the text, ready for Ctrl+C.
      getSelection().selectAllChildren(pre);
      return;
    }
    button.textContent = button.dataset.done;
    setTimeout(() => { button.textContent = label; }, 1600);
  });
});

// The console starts with the reader's own system, or the one they picked before.
const systems = [...document.querySelectorAll('input[name="os"]')];
if (systems.length) {
  const agent = navigator.userAgent;
  let own = /Windows/.test(agent) ? 'win' : /Mac OS X/.test(agent) ? 'mac' : 'linux';
  try { own = localStorage.getItem('syqenza_lp_os') || own; } catch { /* the guess will do */ }
  systems.forEach((input) => {
    if (input.value === own) input.checked = true;
    input.addEventListener('change', () => {
      try { localStorage.setItem('syqenza_lp_os', input.value); } catch { /* lasts for this page */ }
    });
  });
}
