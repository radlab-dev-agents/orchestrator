// What both pages share: the theme switch and the copy buttons.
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
