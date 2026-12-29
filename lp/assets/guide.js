// The guide: a finder of clicks, the current chapter in the contents, spots on screenshots.
const input = document.querySelector('#finder-input');
const rows = [...document.querySelectorAll('#finder-list li')];
const none = document.querySelector('#finder-none');
// "zatwierdzic" finds "zatwierdzić"; ł has no decomposed form, so it is changed by hand.
const fold = (text) => text.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replaceAll('ł', 'l');
const texts = rows.map((row) => fold(row.textContent));

input.addEventListener('input', () => {
  const words = fold(input.value).split(/\s+/).filter(Boolean);
  let found = 0;
  rows.forEach((row, i) => {
    row.hidden = !words.every((word) => texts[i].includes(word));
    if (!row.hidden) found += 1;
  });
  none.hidden = found > 0;
});

const links = [...document.querySelectorAll('#toc a')];
const chapters = links.map((link) => document.querySelector(link.hash));
function where() {
  const line = innerHeight * .3;
  let current = -1;
  chapters.forEach((chapter, i) => { if (chapter.getBoundingClientRect().top <= line) current = i; });
  if (scrollY + innerHeight >= document.documentElement.scrollHeight - 4) current = chapters.length - 1;
  links.forEach((link, i) => link.classList.toggle('on', i === current));
}
addEventListener('scroll', where, { passive: true });
where();

document.querySelectorAll('.shot').forEach((shot) => {
  const spots = [...shot.querySelectorAll('.spot')];
  const items = [...shot.querySelectorAll('li')];
  const light = (i, on) => { spots[i]?.classList.toggle('on', on); items[i]?.classList.toggle('on', on); };
  [spots, items].forEach((list) => list.forEach((el, i) => {
    el.addEventListener('pointerenter', () => light(i, true));
    el.addEventListener('pointerleave', () => light(i, false));
  }));
});
