"use strict";
/* Musique's player: the bar at the bottom of Médias, its queue, the full-screen player, and a phone's
   navigation. The sound itself is the host's (player_host.js); everything here is drawn from what it
   sends and asked of it. */
const musicPlayer = {drawn: "", queue: false, full: false, from: "", sleep: 0, seeking: false, asked: ""};
const musicNow = () => environment.mode === "web" ? environment.music : null;
function musicDo(action, values = {}) {
  const now = musicNow(); if (!now) return;
  return host("player", {action, values, client_id: now.client_id, media_id: now.media_id, source_token: now.source_token, queue_revision: now.queue_revision});
}
// ---- Asking for music ---------------------------------------------------------------------------------------------------
async function musicPlay(tracks, at = 0, from = "") {
  if (!tracks.length) return;
  const start = tracks.length > MUSIC_QUEUE ? Math.max(0, Math.min(at - 50, tracks.length - MUSIC_QUEUE)) : 0;
  musicPlayer.from = from || {album: music.byAlbum.get(music.album)?.name, artist: music.artist, genre: music.genre, playlist: musicList(music.playlist)?.name}[media.view] || "";
  await mediaStart(tracks.slice(start, start + MUSIC_QUEUE).map(track => track.id), at - start);
}
async function musicAdd(tracks, next) {
  const now = musicNow(), ids = tracks.map(track => track.id), queue = environment.queue || [];
  if (!now || now.client_id !== mediaClient()) return musicPlay(tracks);
  const room = Math.max(0, 1000 - queue.length), added = ids.slice(0, room);
  await musicDo("queue-set", {ids: next ? [...queue.slice(0, now.index + 1), ...added, ...queue.slice(now.index + 1)] : [...queue, ...added], index: now.index});
  toast(next ? say("Plays next", "Sera lu ensuite") : say("Added to the queue", "Ajouté à la file"));
}
const musicToggle = () => musicDo("toggle");
// Back to the start of a track that has been playing, else to the one before.
const musicPrevious = () => musicNow().position > 3 || !musicNow().index && musicNow().repeat !== "all" ? musicDo("seek", {position: 0}) : musicDo("previous");
const musicRepeat = () => musicDo("repeat", {repeat: {off: "all", all: "one", one: "off"}[musicNow().repeat]});
// Another client's music plays on while this one's is looked at; only its own page can heart or keep it.
const musicHere = () => music.client === musicNow()?.client_id;
// The track of an id: the library's, or what the host says of the playing one.
function musicTrack(id) {
  const now = musicNow(), known = musicHere() && music.tracks.get(id);
  if (known) return known;
  if (id !== now?.media_id) return null;
  const album = {id, name: now.album || now.title, by: now.artist, artist: now.artist, named: false, artwork_url: now.artwork_url, quality: "", tracks: []};
  return {id, title: now.title, by: now.artist, seconds: now.duration, album};
}
function musicQueued() { return (environment.queue || []).map((id, index) => ({track: musicTrack(id), index})).slice(musicNow().index).filter(entry => entry.track); }
const musicAlbumLink = (track, className, before = () => {}) => track.album.tracks.length ? button(track.title, () => { before(); return musicOpen("album", {album: track.album.id}); }, className) : element("span", track.title, className);
const musicByName = (track, before = () => {}) => track.by && (track.album.named || track.by !== track.album.by) ? button(track.by, () => { before(); return musicOpen("artist", {artist: track.by}); }, "mu-link") : element("span", track.by, "mu-facts");
// From a film's page too: the bar leads into Musique.
async function musicOpen(view, values) {
  if (media.kind !== "music") { media.kind = "music"; await host("kind", {kind: "music"}); }
  return musicGo(view, values);
}
// ---- The bar --------------------------------------------------------------------------------------------------------------------
const musicSleepLeft = () => musicPlayer.sleep ? Math.max(1, Math.ceil((musicPlayer.sleep - Date.now()) / 60000)) : 0;
const musicSleepText = () => { const left = musicSleepLeft(); return left ? say(`Stops in ${left} min`, `Arrêt dans ${left} min`) : ""; };
function musicSync() {
  const now = musicNow(), shown = !!now && environment.active && (media.kind === "music" || now.playing);
  document.body.classList.toggle("mu-listening", shown);
  if (!shown) {
    if (musicPlayer.drawn) { document.querySelector("#mu-bar")?.remove(); document.querySelector(".mu-queue")?.remove(); musicPlayer.drawn = ""; }
    if (!now) musicPlayer.full = false;
    document.querySelector(".ma-full")?.remove(); return;
  }
  // The bar shows over films too, where the music has not been read yet.
  if (music.client !== mediaClient() && musicPlayer.asked !== mediaClient()) { musicPlayer.asked = mediaClient(); musicLoad().then(musicSync, () => {}); }
  const drawn = JSON.stringify([now.media_id, now.source_token, now.queue_revision, now.index, now.playing, now.shuffle, now.repeat, now.error, language, music.client, music.revision, musicPlayer.queue, musicPlayer.full, musicSleepLeft()]);
  if (drawn !== musicPlayer.drawn) { musicPlayer.drawn = drawn; musicBar(); musicQueue(); musicFull(); musicMark(); }
  musicTick();
}
window.addEventListener("media-environment", musicSync);
function musicKeys() {
  const now = musicNow(), keys = element("div", undefined, "mu-keys"), shuffle = cardIcon("shuffle", say("Shuffle", "Aléatoire"), () => musicDo("shuffle", {shuffle: !now.shuffle}), now.shuffle ? "on" : "");
  const repeats = {off: say("Repeat: off", "Répéter : non"), all: say("Repeat: the queue", "Répéter : la file"), one: say("Repeat: this track", "Répéter : cette piste")};
  shuffle.setAttribute("aria-pressed", String(now.shuffle));
  keys.append(shuffle, cardIcon("prev", say("Previous", "Précédent"), musicPrevious), cardIcon(now.playing ? "pause" : "play", now.playing ? "Pause" : say("Play", "Lire"), musicToggle, "mu-main"),
    cardIcon("next", say("Next", "Suivant"), () => musicDo("next")), cardIcon("repeat", repeats[now.repeat], musicRepeat, `${now.repeat !== "off" ? "on" : ""} ${now.repeat}`));
  return keys;
}
// A slider follows the sound until a hand is on it; the sound moves when it is let go.
function musicSlider(className) {
  const seek = element("input", undefined, className); seek.type = "range"; seek.min = 0; seek.step = 1; seek.setAttribute("aria-label", say("Position", "Position"));
  seek.oninput = () => { musicPlayer.seeking = true; musicTick(Number(seek.value)); };
  seek.onchange = () => guard(async () => { try { await musicDo("seek", {position: Number(seek.value)}); } finally { musicPlayer.seeking = false; } });
  return seek;
}
function musicTick(wanted) {
  const now = musicNow(); if (!now || musicPlayer.seeking && wanted === undefined) return;
  const at = wanted ?? now.position, length = now.duration || musicTrack(now.media_id)?.seconds || 0, done = `${length ? Math.min(100, at / length * 100) : 0}%`;
  document.querySelector("#mu-bar")?.style.setProperty("--done", done);
  for (const seek of document.querySelectorAll(".mu-line input, .ma-seek")) { seek.max = Math.max(1, Math.floor(length)); if (wanted === undefined) seek.value = at; seek.style.setProperty("--done", done); seek.setAttribute("aria-valuetext", `${musicTime(at) || "0:00"} / ${musicTime(length)}`); }
  for (const text of document.querySelectorAll(".mu-pos")) text.textContent = musicTime(at) || "0:00";
  for (const text of document.querySelectorAll(".mu-length")) text.textContent = musicTime(length);
  const volume = document.querySelector(".mu-volume");
  if (volume && document.activeElement !== volume) { volume.value = Math.round(now.volume * 100); volume.style.setProperty("--done", `${volume.value}%`); }
}
function musicBar() {
  const now = musicNow(), track = musicTrack(now.media_id), album = track.album;
  let bar = $("mu-bar");
  if (!bar) { bar = element("section", undefined, "mu-bar"); bar.id = "mu-bar"; document.body.append(bar); }
  bar.setAttribute("aria-label", say("Music player", "Lecteur de musique"));
  // A button pressed here is drawn again: the focus stays on it.
  const focus = [...bar.querySelectorAll("button, input")].indexOf(document.activeElement);
  const left = element("div", undefined, "mu-bar-track"), names = element("div"), open = button("", () => musicFullOpen(true), "ma-expand");
  open.setAttribute("aria-label", say("Open the player", "Ouvrir le lecteur")); open.append(musicCover(album));
  names.append(musicAlbumLink(track, "mu-link strong"), now.error ? musicError(now) : musicByName(track));
  left.append(open, names); if (musicHere()) left.append(musicHeart("track", track.id));
  const mid = element("div", undefined, "mu-bar-mid"), line = element("div", undefined, "mu-line");
  line.append(element("span", "", "mu-pos"), musicSlider(), element("span", "", "mu-length")); mid.append(musicKeys(), line);
  const right = element("div", undefined, "mu-bar-right"), volume = element("input", undefined, "mu-volume"), queue = cardIcon("queue", say("Queue", "File de lecture"), () => { musicPlayer.queue = !musicPlayer.queue; musicSync(); }, musicPlayer.queue ? "on" : "");
  volume.type = "range"; volume.min = 0; volume.max = 100; volume.setAttribute("aria-label", "Volume"); queue.setAttribute("aria-expanded", String(musicPlayer.queue));
  volume.oninput = () => { volume.style.setProperty("--done", `${volume.value}%`); return guard(() => musicDo("volume", {volume: Number(volume.value) / 100})); };
  const sound = cardIcon(now.volume ? "volume" : "muted", now.volume ? say("Mute", "Couper le son") : say("Sound on", "Remettre le son"), async () => {
    const loud = musicNow().volume; if (loud) musicPlayer.loud = loud;
    await musicDo("volume", {volume: loud ? 0 : musicPlayer.loud || 0.8}); musicPlayer.drawn = ""; musicSync();
  }, "mu-vol");
  if (musicPlayer.sleep) right.append(element("span", musicSleepText(), "mu-facts ma-sleep"));
  right.append(queue, sound, volume);
  const mini = element("div", undefined, "ma-mini");
  mini.append(cardIcon(now.playing ? "pause" : "play", now.playing ? "Pause" : say("Play", "Lire"), musicToggle), cardIcon("next", say("Next", "Suivant"), () => musicDo("next")));
  bar.replaceChildren(left, mid, right, mini);
  if (focus >= 0) bar.querySelectorAll("button, input")[focus]?.focus({preventScroll: true});
}
// What went wrong, and in the full-screen player the way out: the file itself.
function musicError(now, full) {
  const text = element("p", now.error, "mu-partial"); text.title = now.error;
  if (full && now.external_url) { const link = element("a", say("Open the file in another player", "Ouvrir le fichier dans un autre lecteur")); link.href = now.external_url; link.target = "_blank"; link.rel = "noopener"; text.append(" ", link); }
  return text;
}
// One line of the queue: a click goes to it, × takes it out.
function musicQueueRow({track, index}, playing) {
  const row = element("li", undefined, playing ? "now" : ""), title = button(track.title, () => playing ? undefined : musicDo("queue-play", {index}), "mu-t");
  title.append(element("small", track.by)); row.append(musicCover(track.album), title);
  if (playing) return row;
  const out = button("×", () => musicDo("queue-remove", {index}), "mu-x"); out.setAttribute("aria-label", say(`Remove ${track.title}`, `Retirer ${track.title}`));
  row.append(element("span", musicTime(track.seconds), "mu-s"), out); return row;
}
const musicQueueSave = () => button(say("Save as a playlist", "Enregistrer en playlist"), () => musicPick((environment.queue || []).map(musicTrack).filter(Boolean)), "mu-link");
function musicQueue() {
  const old = document.querySelector(".mu-queue"), top = old?.scrollTop || 0; old?.remove();
  if (!musicPlayer.queue || musicPlayer.full) return;
  const panel = element("aside", undefined, "mu-queue"), head = element("div", undefined, "mu-row-head"), list = element("ol", undefined, "mu-tracks");
  panel.setAttribute("aria-label", say("Queue", "File de lecture")); head.append(element("h2", say("Queue", "File de lecture"))); if (musicHere()) head.append(musicQueueSave());
  list.append(...musicQueued().slice(0, 60).map((entry, i) => musicQueueRow(entry, !i)));
  panel.append(head, list); document.body.append(panel); panel.scrollTop = top;
}
// ---- Full screen ------------------------------------------------------------------------------------------------------------------
function musicFullOpen(on) { musicPlayer.full = on; musicSync(); if (!on) document.querySelector(".ma-expand")?.focus({preventScroll: true}); }
function musicFull() {
  const old = document.querySelector(".ma-full"), now = musicNow();
  if (!musicPlayer.full) { old?.remove(); return; }
  const track = musicTrack(now.media_id), album = track.album, still = old?.dataset.id === track.id, close = () => musicFullOpen(false);
  const page = element("section", undefined, `ma-full ${old ? "still" : ""}`), top = element("div", undefined, "ma-full-top"), main = element("div", undefined, "ma-full-main"), info = element("div", undefined, "ma-full-info");
  page.dataset.id = track.id; page.setAttribute("aria-label", say("Player", "Lecteur")); page.setAttribute("role", "dialog"); musicTint(page, album);
  const from = element("p"); if (musicPlayer.from) from.append(element("small", say("Playing from", "Lecture depuis")), element("strong", musicPlayer.from));
  const sleep = minutes => () => { musicPlayer.sleep = minutes ? Date.now() + minutes * 60000 : 0; musicSync(); };
  top.append(cardIcon("down", say("Close the player", "Fermer le lecteur"), close), from, cardIcon("more", say("More", "Plus"), node => cardMenu(node, [
    ...(album.tracks.length ? [[say("Add to a playlist…", "Ajouter à une playlist…"), () => musicPick([track])]] : []),
    ...(track.by && album.tracks.length ? [[`Mix ${track.by}`, () => musicMix(album, track, track.by)], [say("See the album", "Voir l’album"), () => { close(); return musicOpen("album", {album: album.id}); }], [say("See the artist", "Voir l’artiste"), () => { close(); return musicOpen("artist", {artist: track.by}); }]] : []),
    ...[15, 30, 60].map(minutes => [say(`Stop in ${minutes} min`, `Arrêter dans ${minutes} min`), sleep(minutes)]),
    ...(musicPlayer.sleep ? [[say("Do not stop", "Ne pas arrêter"), sleep(0)]] : []),
  ])));
  const names = element("div", undefined, "ma-names"), label = element("div"), line = element("div", undefined, "ma-line"), times = element("div", undefined, "ma-times"), art = element("div", undefined, "ma-art");
  label.append(element("h2", track.title), musicByName(track, close)); if (now.error) label.append(musicError(now, true));
  names.append(label); if (musicHere()) names.append(musicHeart("track", track.id));
  times.append(element("span", "", "mu-pos"), element("span", [album.quality, musicSleepText()].filter(Boolean).join(" · "), "ma-quality"), element("span", "", "mu-length"));
  line.append(musicSlider("ma-seek"), times); info.append(names, line, musicKeys());
  art.append(musicCover(album, "hero"));
  // A swipe on the cover: down closes, to the side changes track.
  let start = null;
  art.onpointerdown = event => { start = [event.clientX, event.clientY]; };
  art.onpointerup = event => {
    if (!start) return;
    const x = event.clientX - start[0], y = event.clientY - start[1]; start = null;
    if (y > 80 && y > Math.abs(x)) close(); else if (Math.abs(x) > 60) guard(() => x < 0 ? musicDo("next") : musicDo("previous"));
  };
  art.onpointercancel = () => { start = null; };
  const next = element("div", undefined, "ma-next"), head = element("div", undefined, "mu-row-head"), list = element("ol", undefined, "mu-tracks");
  head.append(element("h3", say("Next", "À suivre"))); if (musicHere()) head.append(musicQueueSave());
  list.append(...musicQueued().slice(1, 41).map(entry => musicQueueRow(entry)));
  if (!list.childElementCount) list.append(element("li", say("Nothing after this track.", "Rien après cette piste."), "mu-facts"));
  next.append(head, list); main.append(art, info); page.append(top, main, next);
  const at = old?.scrollTop || 0, focus = old ? [...old.querySelectorAll("button, input")].indexOf(document.activeElement) : 0;
  old ? old.replaceWith(page) : document.body.append(page);
  page.scrollTop = still ? at : 0;
  if (focus >= 0) page.querySelectorAll("button, input")[focus]?.focus({preventScroll: true});
}
// The sleep timer pauses the music, whatever page is open.
setInterval(() => {
  if (!musicPlayer.sleep) return;
  if (Date.now() >= musicPlayer.sleep) { musicPlayer.sleep = 0; if (musicNow()?.playing) guard(musicToggle); }
  musicSync();
}, 2000);
// ---- Under the thumb: a phone's pages, and which of the page's tabs is on ---------------------------------------------------------------
const musicTab = () => MUSIC_MINE.includes(media.view) || MUSIC_INSIDE[media.view] ? "albums" : media.view;
function musicNav() {
  const on = !!state.setup?.web && media.kind === "music"; let nav = $("ma-nav");
  document.body.classList.toggle("ma-music", on);
  if (!on) { nav?.remove(); return; }
  for (const tab of document.querySelectorAll("[data-media-music-view]")) { const chosen = tab.dataset.mediaMusicView === musicTab(); tab.classList.toggle("active", chosen); tab.setAttribute("aria-current", chosen ? "page" : "false"); }
  if (!nav) { nav = element("nav", undefined, "ma-nav"); nav.id = "ma-nav"; document.body.append(nav); }
  nav.setAttribute("aria-label", say("Music", "Musique"));
  const go = async view => { music.trail = []; music.find = ""; $("media-search").value = ""; if (view === "tracker") { exploreReset(); explore.tab = "albums"; } media.view = view; mediaViews(); await loadMedia(); cardScrollTop(); };
  nav.replaceChildren(...[["home", say("Home", "Accueil"), "home"], ["search", say("Search", "Chercher"), "search"], ["mine", say("My music", "Ma musique"), "albums"], ...(musicOwner() ? [["tracker", "Tracker", "tracker"]] : [])].map(([icon, label, view]) => {
    const tab = cardIcon(icon, label, () => go(view), musicTab() === view ? "on" : ""); tab.append(element("span", label));
    if (musicTab() === view) tab.setAttribute("aria-current", "page");
    return tab;
  }));
}
// Keyboard: space, Shift with the arrows, M for the full-screen player, / to search.
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && musicPlayer.full && !document.querySelector("dialog[open], .mu-menu")) { event.preventDefault(); event.stopImmediatePropagation(); return musicFullOpen(false); }
  if (media.kind !== "music" || !environment.active || /^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName) || event.ctrlKey || event.metaKey || event.altKey || document.querySelector("dialog[open]")) return;
  const act = action => { event.preventDefault(); return guard(action); };
  if (event.key === "/") return act(() => musicGo("search"));
  if (!musicNow()) return;
  if (event.key === " " && event.target.tagName !== "BUTTON") act(musicToggle);
  else if (event.shiftKey && event.key === "ArrowRight") act(() => musicDo("next"));
  else if (event.shiftKey && event.key === "ArrowLeft") act(musicPrevious);
  else if (event.key.toLowerCase() === "m") musicFullOpen(!musicPlayer.full);
}, true);
