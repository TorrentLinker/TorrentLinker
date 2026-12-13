"use strict";

// Keyboard, TV remote and standard gamepad use the same controls as the pointer.
(() => {
  const selector = 'button:not(:disabled), a[href], summary, input:not(:disabled), select:not(:disabled), [tabindex="0"]';
  const directions = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"];
  const active = () => environment.active && environment.center_mode;
  const visible = node => node?.getClientRects().length && !node.closest('[inert], [hidden]') &&
    getComputedStyle(node).visibility === "visible";
  const controls = root => [...root.querySelectorAll(selector)].filter(visible);
  let frame = 0, needsInitialFocus = true;
  const held = new Map();
  let editingSelect = null;

  function focus(node) {
    if (!node) return;
    document.querySelector('[data-remote-focus]')?.removeAttribute('data-remote-focus');
    node.dataset.remoteFocus = "";
    node.focus({preventScroll: true});
    node.scrollIntoView({block: "nearest", inline: "nearest"});
  }

  function move(key, scope) {
    const choices = controls(scope), current = document.activeElement;
    if (!choices.includes(current)) { focus(choices[0]); return; }
    const vertical = key === "ArrowDown" || key === "ArrowUp";
    const sign = key === "ArrowDown" || key === "ArrowRight" ? 1 : -1;
    if (vertical && scope.id === "view-media") {
      const firstPoster = controls($("media-home-rows")).find(node => node.matches(".media-row-card"));
      const banner = controls($("media-feature")), feature = banner.find(node => node.matches(".media-primary")) || banner[0];
      if (sign > 0 && current.closest(".media-topbar") && (feature || firstPoster)) {
        focus(feature || firstPoster); return;
      }
      if (current.closest("#media-feature")) {
        const next = sign > 0 ? firstPoster : document.querySelector(".media-browse-nav [aria-current=page]");
        if (next && visible(next)) { focus(next); return; }
      }
    }
    if (scope.id === "media-watch-tracks") {
      const index = choices.indexOf(current) + sign;
      focus(choices[Math.max(0, Math.min(choices.length - 1, index))]);
      return;
    }
    const shelf = current.closest(".media-home-row");
    if (shelf && current.matches(".media-row-card")) {
      const shelves = [...scope.querySelectorAll(".media-home-row")].filter(visible);
      const cards = [...shelf.querySelectorAll(".media-row-card")], index = cards.indexOf(current);
      const next = vertical ? shelves[shelves.indexOf(shelf) + sign] : shelf;
      const targets = next ? [...next.querySelectorAll(".media-row-card")] : [];
      const target = targets[vertical ? Math.min(index, targets.length - 1) : index + sign];
      if (target) { focus(target); return; }
    }
    const midpoint = node => {
      const r = node.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2];
    };
    const [x, y] = midpoint(current);
    let next, best = Infinity;
    for (const choice of choices) {
      const [cx, cy] = midpoint(choice);
      const forward = sign * (vertical ? cy - y : cx - x);
      const sideways = Math.abs(vertical ? cx - x : cy - y);
      if (forward <= 1 || sideways > forward * 3) continue;
      const distance = forward + 3 * sideways;
      if (distance < best) { best = distance; next = choice; }
    }
    focus(next);
  }

  function activate(target) {
    if (!target || target === document.body) { focus(controls($("view-media"))[0]); return; }
    if (target.matches(".media-row-card, .media-focus-choice, .media-poster-button")) {
      target.click();
      const item = media.selected;
      if (item && item.id === target.dataset.id && !(item.series_card || item.film || item.tmdbOnly || item.tracker) &&
          !document.querySelector("dialog[open]") && media.kind === "video") {
        if (mediaCanPreview(item)) guard(() => mediaPreview(item.id));
        else if (item.available !== false) guard(() => mediaStart([item.id]));
      }
      return;
    }
    target.click();
  }

  function handle(key, gamepad = false) {
    if (!active()) return false;
    const target = document.activeElement;
    if (target instanceof HTMLSelectElement) {
      if (!gamepad && key !== "Escape") return false;
      if (gamepad && key === "Enter") {
        editingSelect = editingSelect === target ? null : target;
        return true;
      }
      if (editingSelect === target) {
        if (key === "Escape") { editingSelect = null; return true; }
        if (key === "ArrowUp" || key === "ArrowDown") {
          const options = [...target.options].filter(option => !option.disabled && !option.hidden);
          const index = options.indexOf(target.selectedOptions[0]) + (key === "ArrowUp" ? -1 : 1);
          if (options[index]) {
            target.value = options[index].value;
            target.dispatchEvent(new Event("change", {bubbles: true}));
          }
          return true;
        }
      }
    } else editingSelect = null;
    const dialog = document.querySelector("dialog[open]");
    const menu = !$("watch-settings-menu").hidden && $("watch-settings-menu");
    const options = $("media-library-options").open && $("media-library-options");
    const scope = dialog || menu || options;
    if (scope) {
      if (key === "Escape") {
        if (dialog) dialog.close();
        else if (menu) watchSettingsClose();
        else { options.open = false; focus(options.querySelector("summary")); }
      } else if (directions.includes(key)) move(key, scope);
      else if (key === "Enter") activate(target);
      else return false;
      return true;
    }
    if (target?.matches("textarea, input:not([type=range]), [contenteditable=true]") &&
        !["ArrowDown", "ArrowUp", "Escape"].includes(key)) return false;

    if (target === $("media-center-mode") && (key === "Escape" || key === "Enter")) {
      if (key === "Escape" && environment.mode === "web") guard(() => host("escape-fullscreen"));
      else target.click();
      return true;
    }

    const play = watchPlayback();
    if (play) {
      watchReveal();
      if (key === " " || key === "Enter") $("watch-toggle").click();
      else if (key === "ArrowLeft" || key === "ArrowRight") $(key === "ArrowLeft" ? "watch-rew" : "watch-fwd").click();
      else if (key === "ArrowUp" || key === "ArrowDown") {
        guard(() => watchSend("volume", {volume: Math.max(0, Math.min(1, (play.volume ?? 1) + (key === "ArrowUp" ? 0.1 : -0.1)))}));
      } else if (key.toLowerCase() === "t") watchTracksDialog();
      else if (key === "Escape") {
        if (play.full) guard(() => watchSend("fullscreen"));
        else $("watch-stop").click();
      } else return false;
      return true;
    }
    if (directions.includes(key)) move(key, $("view-media"));
    else if (key === "Enter") activate(target);
    else if (key === "Escape") {
      const back = $("media-home-back");
      if (visible(back)) back.click();
      else if (media.kind === "video" && media.view !== "recent") document.querySelector('[data-media-view="recent"]').click();
      else guard(() => host("center"));
    } else return false;
    return true;
  }

  document.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
    const key = event.key;
    if (!directions.includes(key) && !["Enter", "Escape", " ", "t", "T"].includes(key)) return;
    if (event.repeat && !directions.includes(key)) {
      if (active() && !event.target.matches?.("input, textarea, select, [contenteditable=true]")) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
      return;
    }
    if (handle(key)) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  document.addEventListener("pointerdown", () =>
    document.querySelector('[data-remote-focus]')?.removeAttribute('data-remote-focus'), true);

  const buttons = new Map([[0, "Enter"], [1, "Escape"], [3, "t"], [9, " "],
    [12, "ArrowUp"], [13, "ArrowDown"], [14, "ArrowLeft"], [15, "ArrowRight"]]);
  function poll(now) {
    frame = 0;
    if (!active() || document.hidden) { held.clear(); return; }
    if (needsInitialFocus && !$("view-media").inert) {
      const first = controls($("view-media"))[0];
      if (first) {
        if (document.activeElement === document.body) focus(first);
        needsInitialFocus = false;
      }
    }
    let pads = [];
    if (document.hasFocus()) {
      try { pads = navigator.getGamepads?.() || []; } catch { /* Gamepad access can be disabled. */ }
    }
    for (const [index, key] of buttons) {
      const pressed = Array.from(pads).some(pad => pad?.mapping === "standard" && pad.connected && pad.buttons[index]?.pressed);
      if (!pressed) { held.delete(index); continue; }
      const repeatAt = held.get(index);
      if (repeatAt === undefined || (directions.includes(key) && now >= repeatAt)) {
        held.set(index, now + (repeatAt === undefined ? 420 : 150));
        handle(key, true);
      }
    }
    frame = requestAnimationFrame(poll);
  }
  function update() {
    if (active() && !document.hidden) {
      if (!frame) frame = requestAnimationFrame(poll);
    } else {
      cancelAnimationFrame(frame); frame = 0; held.clear(); needsInitialFocus = true;
      document.querySelector('[data-remote-focus]')?.removeAttribute('data-remote-focus');
    }
  }
  addEventListener("media-environment", update);
  document.addEventListener("visibilitychange", update);
})();
