"use strict";
// Only in the desktop app: what its window does better than the page it shows. Folders open in the
// system's own dialog, films in the window's player, and sound plays through it: the page's engine
// reads neither H.264 nor AAC.
window.tlDesktop = (() => {
  const seed = document.currentScript.dataset;
  for (const [key, value] of [["tl-language", seed.language], ["tl-theme", seed.theme]])
    if (value && !localStorage.getItem(key)) localStorage.setItem(key, value);
  const post = async (path, body) => {
    const answer = await fetch(`api/desktop/${path}`, {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-TorrentLinker": "1"}, body: JSON.stringify(body),
    });
    const value = await answer.json().catch(() => ({}));
    if (!answer.ok) throw Error(typeof value.detail === "string" ? value.detail : "The window did not answer.");
    return value;
  };
  let last = 0, sent = Promise.resolve();
  const playing = new Map(); // token → the element whose sound the window plays

  // An <audio> element driven by the window's player: same properties, same events.
  function sound(element) {
    const s = {token: 0, src: "", at: 0, duration: NaN, paused: true, ended: false, volume: 1, muted: false, rate: 1, ready: 0, error: null, waiting: null};
    const tell = (name) => element.dispatchEvent(new Event(name));
    // One command at a time, in order: "play" must not overtake the sound it plays.
    const send = (action, value = 0, url = "") => {
      const body = {token: s.token, action, value, url};
      return (sent = sent.catch(() => {}).then(() => post("sound", body)));
    };
    const quiet = (promise) => promise.catch(() => {});
    const settle = (error) => { const w = s.waiting; s.waiting = null; if (w) error ? w.reject(error) : w.resolve(); };
    const loud = () => quiet(send("volume", s.muted ? 0 : s.volume));
    const reset = () => {
      const had = s.token;
      if (had) { quiet(send("stop")); playing.delete(had); }
      Object.assign(s, {token: 0, at: 0, duration: NaN, paused: true, ended: false, ready: 0, error: null});
      settle(new DOMException("Interrupted.", "AbortError"));
      if (had) tell("emptied");
    };
    const failed = (text) => {
      s.error = {code: 4, message: text}; s.paused = true;
      settle(new DOMException(text, "NotSupportedError"));
      tell("error");
    };
    const load = () => {
      reset();
      if (!s.src) return;
      s.token = ++last; playing.set(s.token, heard);
      const token = s.token;
      send("load", 0, s.src).then(loud, (error) => { if (token === s.token) failed(error.message); });
    };
    const heard = (event) => {
      if (event.name === "loaded") { s.duration = event.duration; s.ready = 4; tell("durationchange"); tell("loadedmetadata"); tell("canplay"); }
      else if (event.name === "duration") { s.duration = event.duration; tell("durationchange"); }
      else if (event.name === "time") { s.at = event.at; tell("timeupdate"); }
      else if (event.name === "playing") { const was = s.paused; s.paused = s.ended = false; if (was) tell("play"); settle(); tell("playing"); }
      else if (event.name === "paused") { if (!s.paused) { s.paused = true; tell("pause"); } }
      else if (event.name === "ended") { s.paused = s.ended = true; s.at = s.duration || s.at; tell("pause"); tell("ended"); }
      else if (event.name === "error") failed(event.text);
    };
    const define = (name, get, set) => Object.defineProperty(element, name, {configurable: true, get, set});
    define("src", () => s.src, (value) => { s.src = new URL(value, location.href).href; load(); });
    define("currentSrc", () => s.src);
    define("currentTime", () => s.at, (value) => { s.at = Math.max(0, Number(value) || 0); s.ended = false; quiet(send("seek", s.at).then(() => tell("seeked"))); });
    define("duration", () => s.duration);
    define("paused", () => s.paused);
    define("ended", () => s.ended);
    define("readyState", () => s.ready);
    define("error", () => s.error);
    define("volume", () => s.volume, (value) => { s.volume = Math.min(1, Math.max(0, Number(value))); if (s.token) loud(); tell("volumechange"); });
    define("muted", () => s.muted, (value) => { s.muted = Boolean(value); if (s.token) loud(); tell("volumechange"); });
    define("playbackRate", () => s.rate, (value) => { s.rate = Number(value) || 1; if (s.token) quiet(send("rate", s.rate)); });
    element.load = () => { if (!s.src) reset(); };
    element.pause = () => { if (s.token && !s.paused) quiet(send("pause")); else settle(new DOMException("Paused.", "AbortError")); };
    element.play = () => new Promise((resolve, reject) => {
      if (!s.token) { reject(new DOMException("Nothing to play.", "NotSupportedError")); return; }
      if (s.error) { reject(new DOMException(s.error.message, "NotSupportedError")); return; }
      settle(new DOMException("Interrupted.", "AbortError"));
      s.waiting = {resolve, reject};
      if (s.ended) s.at = 0;
      send("play").catch((error) => settle(error));
    });
    const remove = element.removeAttribute.bind(element);
    element.removeAttribute = (name) => { if (name === "src") { s.src = ""; reset(); } remove(name); };
    return element;
  }

  // The same element with its own buttons: the browser's controls only know the browser's sound.
  function controls(element) {
    sound(element);
    element.controls = false;
    const bar = document.createElement("div"), button = document.createElement("button"),
      line = document.createElement("input"), time = document.createElement("span");
    const clock = (value) => {
      const t = Math.max(0, Math.floor(value || 0)), two = (n) => String(n).padStart(2, "0");
      return t >= 3600 ? `${Math.floor(t / 3600)}:${two(Math.floor(t / 60) % 60)}:${two(t % 60)}` : `${Math.floor(t / 60)}:${two(t % 60)}`;
    };
    const french = document.documentElement.lang === "fr";
    let held = false;
    const draw = () => {
      button.textContent = element.paused ? "▶" : "❚❚";
      button.setAttribute("aria-label", element.paused ? (french ? "Lire" : "Play") : "Pause");
      line.max = Number.isFinite(element.duration) ? element.duration : 0;
      if (!held) line.value = element.currentTime;
      time.textContent = `${clock(held ? line.value : element.currentTime)} / ${clock(element.duration)}`;
    };
    bar.className = "desktop-sound"; button.type = "button"; line.type = "range"; line.min = 0; line.step = 1;
    line.setAttribute("aria-label", french ? "Position" : "Position");
    button.onclick = () => { if (element.paused) element.play().catch(() => {}); else element.pause(); };
    line.oninput = () => { held = true; draw(); };
    line.onchange = () => { held = false; element.currentTime = Number(line.value); draw(); };
    for (const name of ["timeupdate", "play", "pause", "durationchange", "emptied", "seeked", "ended"]) element.addEventListener(name, draw);
    bar.append(button, line, time);
    draw();
    return bar;
  }

  return {
    sound, controls,
    event: (event) => playing.get(event.token)?.(event),
    choose: async (path = "", file = false) => (await post("choose", {path, file})).selected,
    // Whether the window plays it: films do, music stays in the page.
    play: async (client_id, media_ids, index = 0, preview = false) => (await post("play", {client_id, media_ids, index, preview})).native,
  };
})();
