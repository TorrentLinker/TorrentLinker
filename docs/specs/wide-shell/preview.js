"use strict";
// Wide-shell preview (issue #165): switch Avant / Après and show what scrolls.
(() => {
  const key = "wide-shell-preview";
  const asked = new URLSearchParams(location.search).get("layout");
  let layout = asked === "before" || asked === "after" ? asked : "after";
  try { if (!asked) layout = localStorage.getItem(key) || layout; } catch {}
  const root = document.documentElement;
  const bar = document.createElement("div");
  bar.id = "wide-shell-bar";
  bar.innerHTML =
    '<button type="button" data-layout="before">Avant</button>' +
    '<button type="button" data-layout="after">Après</button><span></span>';
  bar.style.cssText =
    "position:fixed;top:6px;left:50%;transform:translateX(-50%);z-index:2147483647;" +
    "display:flex;gap:4px;align-items:center;padding:4px 6px;border-radius:8px;" +
    "background:#000c;color:#fff;font:12px system-ui;box-shadow:0 4px 20px #0008";
  const readout = bar.querySelector("span");
  readout.style.cssText = "padding:0 6px;white-space:nowrap";
  function apply(value) {
    layout = value;
    root.dataset.wideShell = value;
    try { localStorage.setItem(key, value); } catch {}
    for (const button of bar.querySelectorAll("button")) {
      const on = button.dataset.layout === value;
      button.style.cssText =
        "padding:3px 10px;border-radius:6px;border:0;cursor:pointer;font:inherit;" +
        (on ? "background:#80d6c5;color:#0b1416;font-weight:600" : "background:#ffffff1a;color:#fff");
    }
    dispatchEvent(new Event("resize"));
  }
  function activePanel() {
    return [...document.querySelectorAll("#workspace main iframe")].find(frame =>
      frame.id.endsWith("-frame") && !frame.id.startsWith("shell-") &&
      !/^(player|player-details)-frame$/.test(frame.id) && frame.offsetParent !== null);
  }
  function measure() {
    const main = document.querySelector("#workspace main");
    if (!main) return;
    const page = document.scrollingElement;
    const pageScrolls = page.scrollHeight > innerHeight + 1;
    const panel = activePanel();
    let panelScrolls = null;
    try {
      const inner = panel?.contentDocument?.scrollingElement;
      if (inner) panelScrolls = inner.scrollHeight > inner.clientHeight + 1;
    } catch {}
    const right = Math.round(innerWidth - main.getBoundingClientRect().right);
    readout.textContent =
      `${innerWidth}×${innerHeight} · vide à droite ${Math.max(0, right)} px · ` +
      `page ↕ ${pageScrolls ? "oui" : "non"}` +
      (panel ? ` · panneau ↕ ${panelScrolls === null ? "?" : panelScrolls ? "oui" : "non"}` : "");
  }
  bar.addEventListener("click", event => {
    const value = event.target.closest("button")?.dataset.layout;
    if (value) apply(value);
  });
  root.dataset.wideShell = layout;
  addEventListener("DOMContentLoaded", () => {
    document.body.append(bar);
    apply(layout);
    setInterval(measure, 500);
  });
})();
