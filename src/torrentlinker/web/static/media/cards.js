"use strict";
/* The pieces « Sur le tracker » and Musique are made of: covers, cards, rows that scroll sideways,
   grids, round icon buttons and the small menu. */
const cardIcons = {
  play: "M8 5v14l11-7z", pause: "M7 5h4v14H7zM13 5h4v14h-4z",
  more: "M6 10.5a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3zm6 0a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3zm6 0a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3z",
};
function cardIcon(icon, label, action, className = "") {
  const node = button("", event => action(node, event), `mu-icon ${className}`);
  node.title = label; node.setAttribute("aria-label", label);
  node.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${cardIcons[icon]}"/></svg>`;
  return node;
}
// A cover, or the title's first letter when there is none.
function cardImage(id, title, link, size = "grid") {
  const letter = () => element("span", (title || "?").trim().slice(0, 1).toUpperCase(), "mu-noart");
  if (!link) return letter();
  const image = element("img"); image.alt = "";
  image.onerror = () => image.replaceWith(letter());
  mediaImage(image, {id, artwork_url: link}, size);
  return image;
}
function cardRow(title, cards, {more, tip} = {}) {
  const row = element("section", undefined, "mu-row"), head = element("div", undefined, "mu-row-head"), heading = element("h2", title);
  row.setAttribute("aria-label", title);
  if (tip) heading.insertAdjacentHTML("beforeend", " " + TLInfo.html(tip, say("More info", "Plus d’infos")));
  head.append(heading);
  if (more) head.append(button(say("See all", "Tout voir"), more, "mu-link"));
  const strip = element("div", undefined, "mu-strip");
  for (const [sign, by, label] of [["‹", -1, say("Previous", "Précédent")], ["›", 1, say("Next", "Suivant")]]) {
    const arrow = button(sign, () => strip.scrollBy({left: by * strip.clientWidth * 0.8, behavior: "smooth"}), "mu-arrow");
    arrow.setAttribute("aria-label", label); head.append(arrow);
  }
  strip.append(...cards); row.append(head, strip);
  return row;
}
function cardGrid(cards) { const grid = element("div", undefined, "mu-grid"); grid.append(...cards); return grid; }
// `items`: [label, action]. One menu at a time; a click elsewhere, a scroll or Escape closes it.
let closeCardMenu = () => {};
function cardMenu(anchor, items) {
  closeCardMenu();
  const menu = element("div", undefined, "mu-menu"), entries = [];
  menu.setAttribute("role", "menu");
  for (const [label, action] of items) {
    const entry = button(label, () => { close(); return action(); });
    entry.setAttribute("role", "menuitem"); entries.push(entry); menu.append(entry);
  }
  $("view-media").append(menu);
  const at = anchor.getBoundingClientRect(), below = at.bottom + menu.offsetHeight + 8 <= innerHeight;
  menu.style.left = `${Math.max(8, Math.min(innerWidth - menu.offsetWidth - 8, at.right - menu.offsetWidth))}px`;
  menu.style.top = `${Math.max(8, below ? at.bottom + 4 : at.top - menu.offsetHeight - 4)}px`;
  const outside = event => { if (!menu.contains(event.target)) close(); };
  const keys = event => {
    const step = {ArrowDown: 1, ArrowUp: -1}[event.key];
    if (event.key === "Escape" || event.key === "Tab") { close(); anchor.focus(); }
    else if (step) entries[(entries.indexOf(document.activeElement) + step + entries.length) % entries.length].focus();
    else return;
    event.preventDefault(); event.stopPropagation();
  };
  function close() {
    menu.remove(); closeCardMenu = () => {};
    document.removeEventListener("pointerdown", outside, true); document.removeEventListener("keydown", keys, true);
    document.removeEventListener("scroll", close, true);
  }
  closeCardMenu = close;
  document.addEventListener("pointerdown", outside, true); document.addEventListener("keydown", keys, true);
  document.addEventListener("scroll", close, true);
  entries[0]?.focus({preventScroll: true});
}
// Calls `next` each time the end of a grid comes near, until it answers false.
function cardMore(root, next) {
  const mark = element("div", undefined, "ex-more"); root.append(mark);
  let busy = false;
  const seen = new IntersectionObserver(async entries => {
    if (busy || !entries.some(entry => entry.isIntersecting)) return;
    busy = true;
    try {
      if (await next() === false) { seen.disconnect(); mark.remove(); return; }
      seen.unobserve(mark); seen.observe(mark); // still in view: go on
    } catch (error) { TLToast.error(error); } finally { busy = false; }
  }, {rootMargin: "800px"});
  seen.observe(mark);
}
const cardScrollTop = () => { document.querySelector(".media-scroll").scrollTop = 0; window.scrollTo(0, 0); };
