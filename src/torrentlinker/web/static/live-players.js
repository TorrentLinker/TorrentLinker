"use strict";

const livePlayers = (() => {
  let dialog;
  function card(id) {
    const node = element("article", undefined, "live-player-card");
    let player;
    const send = (action, values = {}) => api("media/players/" + encodeURIComponent(id) + "/command", {action, ...values});
    const header = element("div", undefined, "live-player-line");
    const device = element("h3"), status = element("span"), viewer = element("p", undefined, "muted");
    const title = element("h4"), times = element("div", undefined, "live-player-line muted");
    const elapsed = element("span"), duration = element("span");
    times.append(elapsed, duration);
    const slider = (label, max) => {
      const field = element("input"); field.type = "range"; field.min = "0"; field.max = max;
      field.setAttribute("aria-label", label); return field;
    };
    const position = slider(say("Position", "Position"), "0");
    position.oninput = () => { elapsed.textContent = mediaTime(position.value); };
    position.onchange = () => guard(() => send("seek", {position: Number(position.value)}));
    const actions = element("div", undefined, "live-player-actions");
    const back = button("−10 s", () => send("back"));
    back.setAttribute("aria-label", say("Back 10 seconds", "Reculer de 10 secondes"));
    const toggle = button("", () => send(player.paused ? "play" : "pause"), "primary");
    const forward = button("+10 s", () => send("forward"));
    forward.setAttribute("aria-label", say("Forward 10 seconds", "Avancer de 10 secondes"));
    const next = button(say("Next", "Suivant"), () => send("next"));
    actions.append(back, toggle, forward, next);
    const footer = element("div", undefined, "live-player-line");
    const volumeLabel = element("label", "Volume"), volume = slider("Volume", "100");
    const level = element("span", undefined, "muted");
    volume.oninput = () => { level.textContent = volume.value + " %"; };
    volume.onchange = () => guard(() => send("volume", {volume: Number(volume.value) / 100}));
    volumeLabel.append(volume, level);
    footer.append(volumeLabel, button(say("Stop", "Arrêter"), () => send("stop"), "danger"));
    header.append(device, status);
    node.append(header, viewer, title, times, position, actions, footer);
    function update(row) {
      player = row;
      const here = id === media.session?.id || id === readingAudio.sessionId();
      device.textContent = row.screen || (here ? say("This browser", "Ce navigateur")
        : row.platform === "desktop" ? say("Desktop app", "Application de bureau") : say("Web browser", "Navigateur web"));
      status.textContent = row.paused ? say("Paused", "En pause") : say("Playing", "En lecture");
      status.className = row.paused ? "muted" : "live-player-playing";
      viewer.textContent = row.viewer; title.textContent = row.title;
      toggle.textContent = row.paused ? say("Play", "Lecture") : say("Pause", "Pause");
      next.disabled = !row.has_next;
      position.max = String(Math.floor(row.duration));
      position.disabled = !row.duration;
      duration.textContent = mediaTime(row.duration);
      if (!position.matches(":active")) {
        position.value = String(Math.floor(row.position)); elapsed.textContent = mediaTime(row.position);
      }
      if (!volume.matches(":active")) {
        volume.value = String(Math.round(row.volume * 100)); level.textContent = volume.value + " %";
      }
    }
    return {node, update};
  }

  async function open() {
    if (!state.actor || state.actor.viewer || $("workspace").hidden || dialog?.open) return;
    const panel = dialog = element("dialog", undefined, "live-players");
    const title = element("h2", say("Active players", "Lecteurs actifs"));
    title.id = "live-players-title"; panel.setAttribute("aria-labelledby", title.id);
    const head = element("div", undefined, "live-player-line");
    head.append(title, button(say("Close", "Fermer"), () => panel.close()));
    const list = element("div"), message = element("p", undefined, "muted");
    message.setAttribute("role", "status");
    panel.append(head, message, list);
    document.body.append(panel);
    panel.showModal();
    const cards = new Map();
    let pending = false;
    async function refresh() {
      if (pending || !panel.open) return;
      pending = true;
      try {
        const {players} = await api("media/players");
        if (!panel.open) return;
        const live = new Set(players.map(row => row.id));
        for (const [id, item] of cards) {
          if (!live.has(id)) { item.node.remove(); cards.delete(id); }
        }
        for (const row of players) {
          if (!cards.has(row.id)) {
            const item = card(row.id); cards.set(row.id, item); list.append(item.node);
          }
          cards.get(row.id).update(row);
        }
        message.textContent = players.length ? "" : say("No active players.", "Aucun lecteur actif.");
      } catch (error) {
        if (panel.open) { cards.clear(); list.replaceChildren(); message.textContent = error.message; }
      } finally { pending = false; }
    }
    const timer = setInterval(refresh, 1000);
    panel.addEventListener("close", () => { clearInterval(timer); panel.remove(); }, {once: true});
    await refresh();
  }
  const close = () => { if (dialog?.open) dialog.close(); };
  document.addEventListener("tl-logout", close);
  new MutationObserver(() => { if ($("workspace").hidden) close(); })
    .observe($("workspace"), {attributes: true, attributeFilter: ["hidden"]});
  return {open};
})();
