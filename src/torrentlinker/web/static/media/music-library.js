"use strict";
/* Médias › Musique on the Web: what the pages are drawn from, and the pieces they share. The library
   is read once, as albums with their tracks, and again only when it changed; sorting, filtering and
   searching stay in the browser. The Qt desktop keeps its own Albums, Artists and Tracks. */
const MUSIC_MINE = ["playlists", "albums", "artists", "tracks", "genres"];
const MUSIC_INSIDE = {playlist: "playlists", album: "albums", artist: "artists", genre: "genres"};
const MUSIC_VIEWS = ["home", "search", ...MUSIC_MINE, ...Object.keys(MUSIC_INSIDE)];
const MUSIC_QUEUE = 500; // more tracks than one evening plays; each one is in every report of the player
const music = {
  client: "", language: "", revision: "", raw: [], read: 0, loading: null, failed: "",
  albums: [], byAlbum: new Map(), tracks: new Map(), artists: new Map(), genres: [],
  plays: {}, hearts: new Set(), albumHearts: new Set(), playlists: [], scanning: false,
  album: "", artist: "", playlist: "", genre: "", q: "", find: "", sorts: {}, list: false, disco: "all",
  trail: [], follows: null,
};
const musicOn = () => !!state.setup?.web && media.kind === "music" && MUSIC_VIEWS.includes(media.view);
const musicKey = text => (text || "").toLowerCase().normalize("NFC").replace(/[^\p{L}\p{N}_]+/gu, "");
const musicPlain = text => (text || "").toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
const musicTime = seconds => seconds ? `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}` : "";
const musicShuffled = list => {
  const out = [...list];
  for (let i = out.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [out[i], out[j]] = [out[j], out[i]]; }
  return out;
};
function musicLength(tracks) {
  const minutes = Math.round(tracks.reduce((sum, track) => sum + track.seconds, 0) / 60);
  return minutes >= 60 ? `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")}` : `${minutes} min`;
}
const musicTracksText = n => say(`${n} track${n === 1 ? "" : "s"}`, `${n} piste${n > 1 ? "s" : ""}`);
const musicAlbumsText = n => `${n} album${n > 1 ? "s" : ""}`;

// ---- Reading ------------------------------------------------------------------------------------------------
function musicIndex() {
  const various = say("Various artists", "Artistes variés"), unknown = say("Unknown artist", "Artiste inconnu");
  music.language = language; music.byAlbum = new Map(); music.tracks = new Map(); music.artists = new Map();
  music.albums = music.raw.map(raw => {
    const album = {...raw, name: raw.album || say("Unknown album", "Album inconnu"), named: !raw.several && !!raw.artist};
    album.by = raw.several ? various : raw.artist || unknown;
    album.tracks = raw.tracks.map(([id, title, seconds, number, artist]) => ({id, title, seconds, number, by: artist || album.by, album}));
    music.byAlbum.set(album.id, album);
    for (const track of album.tracks) music.tracks.set(track.id, track);
    if (album.named) {
      const key = musicKey(raw.artist), artist = music.artists.get(key) || {key, name: raw.artist, albums: []};
      artist.albums.push(album); music.artists.set(key, artist);
    }
    return album;
  });
  const genres = new Map();
  for (const album of music.albums) {
    const key = musicPlain(album.genre), genre = genres.get(key) || {name: album.genre || say("No genre", "Sans genre"), named: !!key, albums: []};
    genre.albums.push(album); genres.set(key, genre);
  }
  music.genres = [...genres.values()].sort((a, b) => b.named - a.named || b.albums.length - a.albums.length || a.name.localeCompare(b.name));
}
// Answers whether the albums, plays, favourites or playlists moved since they were last drawn.
async function musicLoad(now = false) {
  const client = mediaClient();
  if (music.client === client && music.language !== language) musicIndex();
  if (!now && music.client === client && Date.now() - music.read < 10000) return false;
  if (music.loading?.client === client) return music.loading.request;
  const read = async () => {
    const [found, lists] = await Promise.all([
      api(`media/music?${mediaQuery({revision: music.client === client ? music.revision : ""})}`),
      api(`media/playlists?${mediaQuery({})}`),
    ]);
    if (client !== mediaClient()) return false;
    const before = JSON.stringify([music.client, music.revision, music.plays, [...music.hearts], [...music.albumHearts], music.playlists, music.scanning]);
    if (found.albums) { music.raw = found.albums; music.revision = found.revision; music.client = client; musicIndex(); }
    music.plays = found.plays; music.scanning = found.scanning;
    music.hearts = new Set(found.favourites.tracks); music.albumHearts = new Set(found.favourites.albums);
    music.playlists = (lists.rows || lists).sort((a, b) => b.updated - a.updated);
    music.read = Date.now(); music.failed = "";
    return before !== JSON.stringify([music.client, music.revision, music.plays, [...music.hearts], [...music.albumHearts], music.playlists, music.scanning]);
  };
  const request = read().finally(() => { music.loading = null; });
  music.loading = {client, request};
  return request;
}

// ---- Asking the library --------------------------------------------------------------------------------------
const musicMine = name => music.artists.get(musicKey(name))?.albums || [];
// An artist's tracks, those on compilations included.
const musicTracksBy = name => { const key = musicKey(name); return [...music.tracks.values()].filter(track => musicKey(track.by) === key); };
const musicPlays = track => music.plays[track.id]?.[0] || 0;
const musicAlbumPlays = album => album.tracks.reduce((sum, track) => sum + musicPlays(track), 0);
const musicAlbumLast = album => album.tracks.reduce((last, track) => Math.max(last, music.plays[track.id]?.[1] || 0), 0);
const musicSameGenre = album => album.genre ? music.albums.filter(other => musicPlain(other.genre) === musicPlain(album.genre)) : [];
// The artists of one genre but this one, the most played first.
function musicClose(name) {
  const key = musicKey(name), genres = new Set(musicMine(name).map(album => musicPlain(album.genre)).filter(Boolean));
  return [...music.artists.values()].filter(artist => artist.key !== key && artist.albums.some(album => genres.has(musicPlain(album.genre))))
    .sort((a, b) => musicArtistPlays(b) - musicArtistPlays(a) || b.albums.length - a.albums.length);
}
const musicArtistPlays = artist => artist.albums.reduce((sum, album) => sum + musicAlbumPlays(album), 0);
const musicOwner = () => !!state.setup?.owner && !state.setup.viewer;

// ---- Moving between pages -------------------------------------------------------------------------------------
const musicPlace = () => ({view: media.view, album: music.album, artist: music.artist, playlist: music.playlist, genre: music.genre, find: music.find, disco: music.disco, top: Math.max(document.querySelector(".media-scroll").scrollTop, window.scrollY)});
async function musicGo(view, values = {}) {
  closeCardMenu();
  if (musicOn() || exploreOn()) music.trail = [...music.trail.slice(-30), musicPlace()];
  // An album is opened at the top of the album list, not filtered by what was typed there.
  Object.assign(music, {find: "", disco: "all"}, values);
  $("media-search").value = ""; media.view = view;
  mediaViews(); await loadMedia(); cardScrollTop();
}
async function musicReturn() {
  const {view, top, ...values} = music.trail.pop() || {view: MUSIC_INSIDE[media.view] || "home", top: 0};
  Object.assign(music, values); media.view = view;
  mediaViews(); await loadMedia();
  document.querySelector(".media-scroll").scrollTop = top; window.scrollTo(0, top);
}
const musicBack = root => root.append(button("‹ " + say("Back", "Retour"), musicReturn, "mu-back"));

// ---- Pieces ------------------------------------------------------------------------------------------------------
Object.assign(cardIcons, {
  next: "M6 5v14l9-7zM16 5h2v14h-2z", prev: "M18 5v14l-9-7zM6 5h2v14H6z",
  heart: "M12 20s-7-4.6-9-9c-1.3-3.2.6-6.5 4-6.5 2.2 0 3.9 1.2 5 3 1.1-1.8 2.8-3 5-3 3.4 0 5.3 3.3 4 6.5-2 4.4-9 9-9 9z",
  shuffle: "M16 4l4 3-4 3V8h-2.5l-7 9H3v-2h2.5l7-9H16zM3 7h3.5l2 2.6-1.3 1.6L5.5 9H3zm8.8 6.8L13.5 16H16v-2l4 3-4 3v-2h-3.5l-2-2.6z",
  repeat: "M7 7h9V4l5 4-5 4V9H8v4H6V8a1 1 0 0 1 1-1zm10 10H8v3l-5-4 5-4v3h8v-4h2v5a1 1 0 0 1-1 1z",
  queue: "M4 6h12v2H4zm0 5h12v2H4zm0 5h8v2H4zm13-1V8l5 1v2l-3-.6V17a2.5 2.5 0 1 1-2-2.4z",
  volume: "M4 9v6h4l5 4V5L8 9zm12 0a4 4 0 0 1 0 6z", muted: "M4 9v6h4l5 4V5L8 9zm11.5.9L17 8.4l2 2 2-2 1.5 1.5-2 2 2 2-1.5 1.5-2-2-2 2-1.5-1.5 2-2z",
  home: "M12 3 3 10.5V21h6v-6h6v6h6V10.5z", mine: "M4 4h2v16H4zM9 4h2v16H9zM14.2 4.6l1.9-.5 4.1 15.4-1.9.5z",
  tracker: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm4.2 5.8-2.5 5.9-5.9 2.5 2.5-5.9z",
  search: "M10 3a7 7 0 1 0 4.3 12.5l5.1 5.1 1.4-1.4-5.1-5.1A7 7 0 0 0 10 3zm0 2a5 5 0 1 1 0 10 5 5 0 0 1 0-10z",
  down: "M6 9l6 6 6-6-1.5-1.5L12 12 7.5 7.5z", list: "M4 6h16v2H4zm0 5h16v2H4zm0 5h16v2H4z",
  grid: "M4 4h7v7H4zm9 0h7v7h-7zM4 13h7v7H4zm9 0h7v7h-7z",
});
const musicCover = (album, size = "grid") => cardImage(album.id, album.name, album.artwork_url, size);
const musicNote = (en, fr) => element("p", say(en, fr), "mu-facts");
const musicNothing = () => musicNote("Nothing found.", "Aucun résultat.");
const musicArtistLink = name => button(name, () => musicGo("artist", {artist: name}), "mu-link");
// A compilation's "various artists" and a file without artist lead nowhere.
const musicByLink = album => album.named ? musicArtistLink(album.by) : element("span", album.by, "mu-facts");
function musicHeart(kind, id) {
  const held = () => kind === "track" ? music.hearts : music.albumHearts;
  const label = kind === "track" ? say("Favourite", "Favori") : say("Favourite album", "Album favori");
  const node = cardIcon("heart", label, async () => {
    const on = !held().has(id), mark = value => {
      value ? held().add(id) : held().delete(id);
      for (const other of document.querySelectorAll(`.mu-heart[data-heart="${CSS.escape(id)}"]`)) { other.classList.toggle("on", value); other.setAttribute("aria-pressed", String(value)); }
    };
    mark(on);
    try { await api("media/music/favourites", {kind, id, on}); } catch (error) { mark(!on); throw error; }
    if (kind === "track" && on) music.hearts = new Set([id, ...music.hearts]); // the newest first
  }, `mu-heart ${held().has(id) ? "on" : ""}`);
  node.dataset.heart = id; node.setAttribute("aria-pressed", String(held().has(id)));
  return node;
}
const musicMore = (tracks, artist, more = []) => cardIcon("more", say("More", "Plus"), node => cardMenu(node, [
  [say("Play next", "Lire ensuite"), () => musicAdd(tracks(), true)],
  [say("Add to queue", "Ajouter à la file"), () => musicAdd(tracks(), false)],
  [say("Add to a playlist…", "Ajouter à une playlist…"), () => musicPick(tracks())],
  ...more,
  ...(artist ? [[say("See the artist", "Voir l’artiste"), () => musicGo("artist", {artist})]] : []),
]), "mu-more");
function musicAlbumCard(album) {
  const card = element("article", undefined, "mu-card"), art = element("div", undefined, "mu-art"), open = element("button", undefined, "mu-open over");
  open.type = "button"; open.setAttribute("aria-label", `${album.name}, ${album.by}`);
  open.onclick = () => guard(() => musicGo("album", {album: album.id}));
  art.append(musicCover(album), open, cardIcon("play", say(`Play ${album.name}`, `Lire ${album.name}`), () => musicPlay(album.tracks, 0, album.name), "mu-play"));
  card.title = `${album.name} · ${album.by}`;
  card.append(art, element("strong", album.name), musicByLink(album));
  if (album.total && album.matched < album.total) card.append(element("span", say(`${album.matched} of ${album.total} tracks`, `${album.matched} pistes sur ${album.total}`), "mu-partial"));
  return card;
}
function musicArtistCard(artist) {
  const card = element("button", undefined, "mu-artist"); card.type = "button";
  card.onclick = () => guard(() => musicGo("artist", {artist: artist.name}));
  card.append(musicCover(artist.albums.find(album => album.artwork_url) || artist.albums[0]), element("strong", artist.name), element("span", musicAlbumsText(artist.albums.length), "mu-facts"));
  return card;
}
const musicRow = (title, cards, options) => cards.length ? [cardRow(title, cards, options)] : [];
// A long list is drawn as it scrolls, so a large library opens as fast as a small one.
function musicGrow(root, box, items, draw, step) {
  let at = 0;
  const more = () => { box.append(...items.slice(at, at + step).map((item, i) => draw(item, at + i))); at += step; musicMark(); return at < items.length; };
  root.append(box);
  if (more()) cardMore(root, more);
  return box;
}
const musicGridIn = (root, items, draw) => musicGrow(root, element("div", undefined, "mu-grid"), items, draw, 90);
// `cover` shows each track's album; `number` its place on the album; `extra(track)` a cell after the title.
function musicListIn(root, tracks, {cover = false, number = false, extra, from, className = ""} = {}) {
  return musicGrow(root, element("ol", undefined, `mu-tracks ${className}`), tracks, (track, i) => {
    const row = element("li"), title = button(track.title, () => musicPlay(tracks, i, from), "mu-t");
    row.dataset.track = track.id;
    if (cover) title.append(element("small", extra ? track.by : `${track.by} · ${track.album.name}`));
    else if (track.by !== track.album.by) title.append(element("small", track.by));
    row.append(cover ? musicCover(track.album) : element("span", String(number ? track.number || i + 1 : i + 1), "mu-n"), title);
    if (extra) row.append(extra(track));
    row.append(musicHeart("track", track.id), musicMore(() => [track], track.album.named || track.by !== track.album.by ? track.by : ""), element("span", musicTime(track.seconds), "mu-s"));
    return row;
  }, 150);
}
// The track being played, wherever it is listed.
function musicMark() {
  const id = environment.music?.media_id;
  for (const row of document.querySelectorAll("[data-track]")) row.classList.toggle("now", row.dataset.track === id);
}
// The colour of a cover, behind the page's head and the full-screen player.
const musicTints = new Map();
function musicTint(node, album) {
  const set = colour => node.style.setProperty("--mu-tint", colour);
  if (!album?.artwork_url) return;
  if (musicTints.has(album.id)) return set(musicTints.get(album.id));
  const image = new Image();
  image.onload = () => {
    const canvas = element("canvas"), size = 16; canvas.width = canvas.height = size;
    const context = canvas.getContext("2d"); context.drawImage(image, 0, 0, size, size);
    const pixels = context.getImageData(0, 0, size, size).data;
    let best = [90, 100, 110], score = -1;
    for (let i = 0; i < pixels.length; i += 4) {
      const rgb = [pixels[i], pixels[i + 1], pixels[i + 2]], top = Math.max(...rgb);
      const vivid = (top - Math.min(...rgb)) * (top > 60 ? 1 : 0.3);
      if (vivid > score) { score = vivid; best = rgb; }
    }
    // Dark enough for white text.
    const dim = Math.min(1, 120 / Math.max(1, ...best)), colour = `rgb(${best.map(part => Math.round(part * dim)).join(",")})`;
    musicTints.set(album.id, colour); set(colour);
  };
  const url = new URL(album.artwork_url, environment.app_base); url.searchParams.set("size", "grid"); image.src = url.href;
}
