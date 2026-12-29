// The icons an agent can wear, grouped by what the agent does. Each comes with the words
// it is found by (English and Polish). Single characters only, no joined sequences, so
// they look the same on older systems — and every one appears once.
import { esc, foldName, icon } from './ui.js';

export const EMOJI_GROUPS = [
  ['Building', [
    ['🤖', 'robot agent bot'], ['💻', 'laptop code developer programista kod'], ['⌨️', 'keyboard terminal cli klawiatura'],
    ['🛠️', 'tools build narzędzia'], ['🔧', 'wrench fix naprawa klucz'], ['🔨', 'hammer build młotek'], ['🪛', 'screwdriver śrubokręt'],
    ['🧰', 'toolbox skrzynka'], ['⚙️', 'gear engine backend silnik'], ['🧩', 'puzzle module plugin moduł'], ['🧱', 'bricks foundation cegły'],
    ['🏗️', 'construction architecture budowa architektura'], ['📐', 'design architect projekt'], ['🪚', 'saw refactor piła'],
    ['🌿', 'branch git gałąź'], ['🔀', 'merge git scalanie'], ['🔗', 'link integration api integracja'], ['🔌', 'plug connector wtyczka'],
    ['📱', 'mobile phone app telefon'], ['🖥️', 'desktop frontend ekran'], ['🕸️', 'web network sieć'], ['🐍', 'python wąż'],
    ['🦀', 'rust krab'], ['☕', 'java coffee kawa'], ['🐹', 'go golang chomik'], ['🐘', 'php postgres słoń'], ['💎', 'ruby gem diament'],
  ]],
  ['Testing and review', [
    ['🧪', 'test lab experiment testy'], ['🔬', 'microscope analysis analiza mikroskop'], ['🔍', 'search review przegląd lupa'],
    ['🔎', 'inspect details szczegóły'], ['🐞', 'bug debug błąd'], ['🪲', 'beetle bug robak'], ['✅', 'check done approve gotowe'],
    ['☑️', 'checklist lista'], ['🎯', 'target goal cel'], ['⚖️', 'judge decision ocena waga'], ['🚦', 'gate quality światła bramka'],
    ['🧐', 'reviewer critic krytyk'], ['👀', 'watch look oczy'], ['🩺', 'diagnose health diagnoza'], ['🧹', 'cleanup lint sprzątanie'],
    ['♻️', 'refactor recycle porządki'], ['🚨', 'alert incident alarm'], ['⏱️', 'performance time wydajność czas'],
  ]],
  ['Data and AI', [
    ['🧠', 'brain ai think mózg'], ['🔮', 'predict forecast prognoza'], ['📊', 'chart report wykres raport'], ['📈', 'growth metrics trend wzrost'],
    ['📉', 'decline analysis spadek'], ['🧮', 'calculate math obliczenia'], ['🔢', 'numbers liczby'], ['🗃️', 'database records baza'],
    ['🗄️', 'archive storage archiwum'], ['🧬', 'dna model genes geny'], ['🌡️', 'measure monitor pomiar'], ['📡', 'signal data sygnał'],
    ['🕳️', 'pipeline etl hole'], ['🧊', 'cache cold lód'], ['🌊', 'stream lake strumień'], ['🎲', 'random sampling losowe'],
  ]],
  ['Operations and cloud', [
    ['🚀', 'deploy launch release wdrożenie rakieta'], ['🛰️', 'satellite remote zdalny satelita'], ['☁️', 'cloud chmura'],
    ['🐳', 'docker container kontener wieloryb'], ['☸️', 'kubernetes helm ster'], ['📦', 'package release paczka'], ['🚚', 'delivery migrate dostawa'],
    ['🏭', 'factory ci pipeline fabryka'], ['🔁', 'loop retry automation pętla'], ['⚡', 'fast energy szybki'], ['🔥', 'fire hotfix ogień'],
    ['🧯', 'incident rescue gaśnica'], ['🖧', 'network servers serwery'], ['🌐', 'web internet dns'], ['🗓️', 'schedule cron harmonogram'],
    ['🔋', 'battery capacity bateria'], ['🎛️', 'control panel sterowanie'], ['🪝', 'webhook hook hak'],
  ]],
  ['Security', [
    ['🛡️', 'shield defense ochrona tarcza'], ['🔐', 'secure lock bezpieczeństwo'], ['🔒', 'lock private kłódka'], ['🔑', 'key secret klucz'],
    ['🕵️', 'detective audit audyt detektyw'], ['🥷', 'ninja pentest'], ['👮', 'police policy compliance zgodność'], ['🚧', 'barrier wip blokada'],
    ['⚠️', 'warning risk ryzyko'], ['☣️', 'hazard threat zagrożenie'], ['🧿', 'watch protect oko'], ['📛', 'badge identity tożsamość'],
  ]],
  ['Writing and knowledge', [
    ['📝', 'notes write notatki'], ['✍️', 'writing author pisanie'], ['📚', 'books library docs dokumentacja'], ['📖', 'read manual czytanie'],
    ['📜', 'changelog history historia'], ['📰', 'news press artykuł'], ['🗞️', 'newsletter gazeta'], ['📋', 'plan clipboard lista'],
    ['📑', 'contract spec specyfikacja'], ['🧾', 'invoice summary podsumowanie'], ['🗂️', 'organize index porządek'], ['🔖', 'bookmark tag zakładka'],
    ['🎓', 'teacher learn nauka'], ['🏫', 'school training szkolenie'], ['🌍', 'translate language tłumaczenie'], ['💬', 'chat support rozmowa'],
    ['🗣️', 'speak presentation mowa'], ['❓', 'questions faq pytania'],
  ]],
  ['Design and media', [
    ['🎨', 'design ui colors grafika'], ['🖌️', 'brush style pędzel'], ['✏️', 'sketch draw szkic'], ['🖼️', 'image picture obraz'],
    ['📷', 'photo screenshot zdjęcie'], ['🎬', 'video film'], ['🎞️', 'animation frames animacja'], ['🎧', 'audio sound dźwięk'],
    ['🎙️', 'podcast voice głos'], ['✨', 'polish magic dopracowanie'], ['🪄', 'magic wand różdżka'], ['💅', 'css style styl'], ['🧵', 'thread craft nić'],
  ]],
  ['Business and planning', [
    ['🧭', 'strategy direction kierunek kompas'], ['🗺️', 'roadmap map mapa'], ['📌', 'pin priority priorytet'], ['📅', 'calendar meeting kalendarz'],
    ['💼', 'business work biznes'], ['💰', 'money budget cost budżet koszt'], ['💳', 'payments płatności'], ['🛒', 'shop ecommerce sklep'],
    ['🤝', 'agreement partner umowa'], ['📣', 'marketing announce ogłoszenie'], ['📧', 'email mail poczta'], ['📞', 'phone support telefon'],
    ['🏆', 'win best sukces'], ['💡', 'idea pomysł'], ['🏥', 'health medical medycyna'], ['🏦', 'bank finance finanse'], ['🚗', 'car transport samochód'], ['🏠', 'home real estate dom'],
  ]],
  ['Characters', [
    ['👷', 'worker builder pracownik'], ['🧙', 'wizard czarodziej'], ['🦸', 'hero bohater'], ['🫡', 'ready salute salut'], ['👑', 'lead king szef'],
    ['🦉', 'owl wise sowa'], ['🦊', 'fox smart lis'], ['🐺', 'wolf wilk'], ['🐙', 'octopus multitask ośmiornica'], ['🐝', 'bee busy pszczoła'],
    ['🐧', 'penguin linux pingwin'], ['🦅', 'eagle overview orzeł'], ['🐢', 'turtle careful żółw'], ['🐇', 'rabbit quick królik'], ['🦄', 'unicorn jednorożec'],
    ['🐉', 'dragon smok'], ['🌟', 'star gwiazda'], ['🌈', 'rainbow tęcza'],
  ]],
];

/** The button wearing the current icon and the panel that opens under it. */
export function emojiFieldHtml(value) {
  return `<button type="button" class="emoji-btn" id="emoji-open" aria-haspopup="true" aria-expanded="false"
      title="Choose an icon"><span id="emoji-now">${esc(value || '🤖')}</span><span class="emoji-edit">${icon('chevronDown', 11)}</span></button>`;
}

export function emojiPanelHtml(value) {
  return `<div class="emoji-panel" id="emoji-panel" hidden>
    <div class="row gap-6">
      <input type="search" id="emoji-search" placeholder="Search: test, python, security…" aria-label="Search icons" autocomplete="off">
      <input type="text" id="f-emoji" value="${esc(value)}" maxlength="4" title="Or paste any emoji" aria-label="Icon — or paste any emoji">
    </div>
    <div class="emoji-groups">${EMOJI_GROUPS.map(([name, list]) => `<section><h4>${esc(name)}</h4>
      <div class="emoji-grid">${list.map(([char, words]) => `<button type="button" class="emoji${char === value ? ' sel' : ''}" data-emoji="${char}"
        data-words="${esc(foldName(`${words} ${name}`))}" title="${esc(words.split(' ')[0])}">${char}</button>`).join('')}</div></section>`).join('')}
      <p class="tiny faint" id="emoji-none" hidden>Nothing found — paste any emoji in the field on the right.</p></div>
  </div>`;
}

export function wireEmoji(root) {
  const open = root.querySelector('#emoji-open');
  const now = root.querySelector('#emoji-now');
  const panel = root.querySelector('#emoji-panel');
  const search = root.querySelector('#emoji-search');
  const input = root.querySelector('#f-emoji');
  const show = (on) => {
    panel.hidden = !on;
    open.setAttribute('aria-expanded', String(on));
    if (on) search.focus();
  };
  const paint = () => {
    const value = input.value.trim();
    now.textContent = value || '🤖';
    panel.querySelectorAll('[data-emoji]').forEach((btn) => btn.classList.toggle('sel', btn.dataset.emoji === value));
  };
  open.onclick = () => show(panel.hidden);
  input.oninput = paint;
  panel.querySelectorAll('[data-emoji]').forEach((btn) => {
    btn.onclick = () => {
      input.value = btn.dataset.emoji;
      paint();
      show(false);
      open.focus();
    };
  });
  search.oninput = () => {
    const words = foldName(search.value).split(/\s+/).filter(Boolean);
    let any = false;
    panel.querySelectorAll('section').forEach((section) => {
      let found = false;
      section.querySelectorAll('[data-emoji]').forEach((btn) => {
        btn.hidden = !words.every((word) => btn.dataset.words.includes(word));
        found = found || !btn.hidden;
      });
      section.hidden = !found;
      any = any || found;
    });
    root.querySelector('#emoji-none').hidden = any;
  };
  panel.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { event.stopPropagation(); show(false); open.focus(); }
    if (event.key === 'Enter' && event.target === search) {
      event.preventDefault();
      panel.querySelector('section:not([hidden]) [data-emoji]:not([hidden])')?.click();
    }
  });
}
