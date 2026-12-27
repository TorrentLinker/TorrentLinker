"use strict";

// A Reading room player owns one Media session as the listener moves between chapters.
const readingAudio = (() => {
  let active = null;
  let generation = 0;
  let saved = Promise.resolve();

  function report(player, closing = false) {
    const {audio, row, session} = player;
    if (!player.started || !Number.isFinite(audio.duration)) return saved;
    row.position = audio.currentTime;
    row.progress_updated = Date.now() / 1000;
    row.watched = row.watched || row.position >= audio.duration * 0.95;
    const body = {
      token: session.token,
      report: {report_sequence: ++player.reportSequence, queue: player.queue, current_id: row.id,
        index: 0, position: row.position, duration: audio.duration, volume: audio.volume,
        paused: audio.paused || (closing && !state.actor?.screen), command_ack: player.sequence},
    };
    const path = "media/sessions/" + session.id;
    if (closing) {
      return fetch("api/" + path, {method: "POST", keepalive: true, credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-TorrentLinker": "1"},
        body: JSON.stringify(body)});
    }
    const sent = saved.catch(() => {}).then(() => api(path, body));
    saved = sent;
    return sent.then(result => {
      for (const command of result.commands) {
        if (active !== player || command.sequence <= player.sequence) continue;
        player.sequence = command.sequence;
        player.apply(command);
      }
    });
  }

  function stop() {
    generation++;
    const player = active;
    active = null;
    if (player) {
      clearInterval(player.heartbeat);
      player.audio.pause();
      report(player).catch(error => toast(error.message, "bad"));
      // Keep the chapter bookmark, then withdraw this player from the live list.
      const body = {token: player.session.token, report: {report_sequence: ++player.reportSequence,
        current_id: "", queue: [], index: 0, paused: true, command_ack: player.sequence}};
      saved = saved.catch(() => {}).then(() => api("media/sessions/" + player.session.id, body));
      player.audio.removeAttribute("src");
      player.audio.load();
      player.host.replaceChildren();
    }
    return saved.catch(error => toast(error.message, "bad"));
  }

  async function play(book, index, host, onProgress, playback = null) {
    const previous = stop();
    const version = generation;
    const client = state.clientId || state.setup?.default_client_id || "default";
    await previous;
    if (!host.isConnected || version !== generation) return;
    await mediaReleaseSharedPlayer();
    if (!host.isConnected || version !== generation) return;
    const session = await api("media/sessions", {client_id: client});
    if (version !== generation || !host.isConnected) return;

    $("media-audio").pause();
    $("media-video").pause();
    const audio = element("audio");
    audio.controls = true;
    const bar = window.tlDesktop?.controls(audio);
    const player = {host, audio, session, started: false, reportSequence: 0, sequence: 0};
    active = player;
    const title = element("h3", book.title);
    const choose = element("select");
    choose.setAttribute("aria-label", say("Chapter", "Chapitre"));
    book.chapters.forEach((chapter, i) => {
      const option = new Option((i + 1) + ". " + chapter.title, String(i));
      option.disabled = !chapter.available;
      choose.add(option);
    });
    let next = -1, startPlaying = true, seekTo = 0;
    function openChapter(i, restore = null) {
      if (active !== player || i < 0) return;
      if (player.started) { guard(() => report(player)); onProgress(); }
      player.started = false;
      player.row = book.chapters[i];
      next = book.chapters.findIndex((chapter, n) => n > i && chapter.available);
      player.queue = next < 0 ? [player.row.id] : [player.row.id, book.chapters[next].id];
      choose.selectedIndex = i;
      seekTo = restore ? restore.position : player.row.watched ? 0 : player.row.position || 0;
      startPlaying = !restore?.paused;
      audio.setAttribute("aria-label", player.row.title);
      audio.src = "api/media/items/" + encodeURIComponent(player.row.id) + "/stream?client_id=" + encodeURIComponent(client);
    }
    function resume() {
      audio.play().catch(error => {
        if (error.name !== "NotAllowedError" && error.name !== "AbortError" && active === player) toast(error.message, "bad");
      });
    }
    player.apply = command => {
      if (command.action === "volume") audio.volume = command.volume;
      if (command.action === "pause") { startPlaying = false; audio.pause(); }
      if (command.action === "play") { startPlaying = true; if (player.started) resume(); }
      if (command.action === "seek") { seekTo = command.position; if (player.started) audio.currentTime = seekTo; }
      if (command.action === "next") openChapter(next);
      if (command.action === "queue" && !command.media_ids.length) stop();
    };
    choose.onchange = () => openChapter(choose.selectedIndex);
    host.replaceChildren(title, choose, audio, ...(bar ? [bar] : []));
    audio.onloadedmetadata = () => {
      if (active !== player) return;
      if (seekTo > 0 && seekTo < audio.duration) audio.currentTime = seekTo;
      player.started = true;
      if (startPlaying) resume();
    };
    const save = () => {
      if (active === player && player.started) guard(() => report(player));
    };
    audio.onpause = audio.onseeked = () => { if (active === player) { save(); onProgress(); } };
    audio.onended = () => {
      if (active !== player) return;
      if (next >= 0) openChapter(next); else { onProgress(); stop(); }
    };
    audio.onerror = () => {
      if (active === player) toast(say("This audio file could not be played.", "Impossible de lire ce fichier audio."), "bad");
    };
    let polling = false;
    player.heartbeat = setInterval(async () => {
      if (polling || active !== player || !player.started) return;
      polling = true;
      try { await report(player); } catch (error) { toast(error.message, "bad"); }
      finally { polling = false; }
    }, 1000);
    openChapter(index, playback);
  }
  window.addEventListener("pagehide", () => { if (active) report(active, true).catch(() => {}); });
  return {play, stop, sessionId: () => active?.session.id};
})();
