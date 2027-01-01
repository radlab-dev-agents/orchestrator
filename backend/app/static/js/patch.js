// Redraw a piece of the page from HTML without touching what has not changed: an open block,
// a scrolled box, a selection or a half-typed answer stays while the rest of a live message grows.

const isBlank = (node) => node.nodeType === 8 || (node.nodeType === 3 && !node.data.trim());
// Whether a block is open is set on the node itself: opening it is no reason to draw it again.
const source = (node, deep = true) => {
  if (node.nodeType !== 1) return node.data;
  if (node.localName !== 'details') return deep ? node.outerHTML : node.cloneNode(false).outerHTML;
  const copy = node.cloneNode(deep);
  copy.removeAttribute('open');
  return copy.outerHTML;
};

/** `into`: selector of the elements to go into; any other element is kept or replaced as a whole. */
export function patchHtml(host, html, into = '') {
  const holder = document.createElement('template');
  holder.innerHTML = html;
  patch(host, holder.content, into);
}

function patch(host, next, into) {
  let parts = host._parts || [];
  // Somebody else drew here in the meantime: start over.
  if (!parts.length || parts.some((part) => part.node.parentNode !== host)) {
    host.textContent = '';
    parts = [];
  }
  const fresh = [...next.childNodes].filter((node) => !isBlank(node));
  fresh.forEach((node, i) => {
    const old = parts[i];
    const src = source(node);
    if (old && node.localName === 'details' && old.node.open !== node.open) old.node.open = node.open;
    if (old?.src === src) return;
    const goInto = Boolean(into) && node.nodeType === 1 && node.matches(into);
    if (old && goInto && old.node.nodeType === 1 && old.shell === source(node, false)) {
      patch(old.node, node, into);
      old.src = src;
      return;
    }
    let drawn = node;
    if (goInto) {
      drawn = node.cloneNode(false);
      patch(drawn, node, into);
    }
    if (old) old.node.replaceWith(drawn);
    else host.appendChild(drawn);
    parts[i] = { node: drawn, src, shell: goInto ? source(node, false) : null };
  });
  parts.splice(fresh.length).forEach((part) => part.node.remove());
  host._parts = parts;
}
