"use strict";
/* Musique's pages: Accueil, Ma musique (playlists, albums, artists, tracks, genres), an artist, an
   album, a genre, and the search. Playlists are in music-playlists.js, the player in music-player.js. */
const MUSIC_HUES = ["#0b8177,#174b57", "#7a8a1d,#2f5d2b", "#c0532d,#5b2333", "#4b59b5,#2c2358"];
const musicPages = {};

// ---- What loadMedia draws -------------------------------------------------------------------------------------
async function musicView() {
  media.rows = []; media.homeRows = []; media.continueRows = []; media.next = null; media.films = null; media.featureId = null; media.selected = null;
  $("media-more").hidden = true; mediaStatus("");
  mediaRender();
  const known = music.client === mediaClient(), place = JSON.stringify(musicPlace());
  let changed;
  try { changed = await musicLoad(); } catch (error) { if (known || !musicOn()) throw error; music.failed = error.message; changed = true; }
  // What changed meanwhile is drawn, unless a hand is on the page: then it waits for the next one.
  if (musicOn() && (!known || changed && !musicBusy() && place === JSON.stringify(musicPlace()))) musicDraw(true);
}
const musicBusy = () => !!document.querySelector("dialog[open], .mu-menu, .mu-tracks li.dragged, .mu-bulk") || /^(INPUT|SELECT)$/.test(document.activeElement?.tagName);
// `keep`: the same page again, where it was.
function musicDraw(keep = false) {
  const box = document.querySelector(".media-scroll"), top = box.scrollTop, y = window.scrollY;
  musicPage($("media-results"));
  if (keep) { box.scrollTop = top; window.scrollTo(0, y); }
}
function musicPage(root) {
  const page = element("div", undefined, "mu-page"), typed = $("media-search").value.trim();
  if (music.client !== mediaClient()) page.append(element("p", music.failed || say("Reading your music…", "Lecture de votre musique…"), "mu-facts"));
  else if (typed || media.view === "search") musicPages.search(page);
  else if (!music.albums.length && !["playlists", "playlist"].includes(media.view)) musicEmpty(page);
  else musicPages[media.view](page);
  root.replaceChildren(page); musicMark(); musicNav();
}
function musicEmpty(page) {
  page.append(element("h1", say("Your music", "Votre musique")), element("p", music.scanning
    ? say("Your folders are being read. The music appears here as it is found.", "Lecture de vos dossiers en cours. La musique apparaît ici au fur et à mesure.")
    : say("No music yet. Add a Library Folder of music in Settings.", "Pas encore de musique. Ajoutez un dossier de bibliothèque de musique dans les Paramètres."), "mu-facts"));
  if (musicOwner() && !music.scanning) page.append(button(say("Add Library Folder", "Ajouter un dossier de bibliothèque"), () => navigate("setup"), "mu-back"));
}
// The library is read again while it is being filled, and when a scan ends.
setInterval(() => { if (musicOn() && state.view === "media" && !document.hidden && music.scanning) guard(musicView); }, 5000);

// ---- Playing around something ------------------------------------------------------------------------------------
// A mix: this artist and what is of the same genre in the library, `first` leading.
function musicMix(album, first, name = album.by) {
  const near = musicTracksBy(name), like = musicSameGenre(album).filter(other => musicKey(other.artist) !== musicKey(name)).flatMap(other => other.tracks);
  const pool = musicShuffled([...musicShuffled(near).slice(0, 15), ...musicShuffled(like).slice(0, 35)]).filter(track => track !== first);
  return musicPlay([...(first ? [first] : []), ...pool], 0, `Mix ${name}`);
}

// ---- Accueil ----------------------------------------------------------------------------------------------------
musicPages.home = root => {
  const hour = new Date().getHours();
  root.append(element("h1", hour < 5 || hour >= 18 ? say("Good evening", "Bonsoir") : say("Hello", "Bonjour")));
  const played = music.albums.filter(musicAlbumLast).sort((a, b) => musicAlbumLast(b) - musicAlbumLast(a));
  const quick = element("div", undefined, "ma-quick");
  const tile = (name, art, open, play) => {
    const box = element("div", undefined, "ma-tile");
    box.append(art, button(name, open, "ma-tile-name"));
    if (play) box.append(cardIcon("play", say(`Play ${name}`, `Lire ${name}`), play, "ma-tile-play"));
    quick.append(box);
  };
  for (const list of [musicFavourites(), ...music.playlists.slice(0, 3)]) {
    const tracks = musicListTracks(list);
    tile(list.name, musicListCover(tracks), () => musicGo("playlist", {playlist: list.id}), tracks.length && (() => musicPlay(tracks, 0, list.name)));
  }
  for (const album of [...played, ...music.albums.filter(album => !played.includes(album))].slice(0, 8 - quick.childElementCount)) {
    const art = element("div", undefined, "mu-art"); art.append(musicCover(album));
    tile(album.name, art, () => musicGo("album", {album: album.id}), () => musicPlay(album.tracks, 0, album.name));
  }
  const mixes = element("div", undefined, "mu-mixes");
  for (const [i, [name, albums]] of [[say("All my music", "Toute ma musique"), music.albums], ...music.genres.filter(genre => genre.named).slice(0, 3).map(genre => [genre.name, genre.albums])].entries()) {
    const mix = button("", () => musicPlay(musicShuffled(albums.flatMap(album => album.tracks)), 0, name), "mu-mix");
    mix.style.background = `linear-gradient(120deg,${MUSIC_HUES[i]})`;
    mix.append(element("strong", name), element("span", say("Shuffle", "Lecture aléatoire"))); mixes.append(mix);
  }
  root.append(quick, element("h2", "Mix"), mixes, ...musicRow(say("Recently played", "Écoutés récemment"), played.slice(0, 14).map(musicAlbumCard)));
  const round = (title, artists, more) => { for (const row of musicRow(title, artists.slice(0, 14).map(musicArtistCard), {more})) { row.classList.add("ma-round"); root.append(row); } };
  round(say("Your artists", "Vos artistes"), [...music.artists.values()].sort((a, b) => musicArtistPlays(b) - musicArtistPlays(a) || b.albums.length - a.albums.length), () => musicGo("artists"));
  const last = played.find(album => album.named && album.genre);
  if (last) root.append(...musicRow(say(`Because you play ${last.by}`, `Parce que vous écoutez ${last.by}`), musicSameGenre(last).filter(album => album.artist !== last.artist).slice(0, 14).map(musicAlbumCard),
    {tip: say("Albums of your library close to this artist.", "Albums de votre bibliothèque proches de cet artiste.")}));
  root.append(...musicRow(say("Recently added", "Ajoutés récemment"), music.albums.slice(0, 14).map(musicAlbumCard), {more: () => { music.sorts.albums = "added"; return musicGo("albums"); }}));
  const month = Date.now() / 1000 - 30 * 86400, left = music.albums.filter(album => musicAlbumLast(album) < month);
  // Once there is something to compare with: albums played before first, then those never opened.
  if (played.length >= 3) root.append(...musicRow(say("Not played for a long time", "À redécouvrir"), left.sort((a, b) => musicAlbumPlays(b) - musicAlbumPlays(a) || a.added - b.added).slice(0, 14).map(musicAlbumCard)));
  const tracker = element("div"); root.append(tracker);
  musicTracker(tracker, `media/explore?${mediaQuery({scope: "albums"})}`, found => {
    const rows = found.rows.find(row => row.key === "yours")?.rows || [];
    return musicRow(say("By your artists, on the tracker", "De vos artistes, sur le tracker"), rows.map(row => exploreCard("albums", row)), {more: () => musicTrackerPage({}),
      tip: say("Albums by the artists of your library, that you do not have.", "Albums des artistes de votre bibliothèque, que vous n’avez pas.")});
  });
};
// A row from the Trackers joins the page when it is read. The Owner's alone.
async function musicTracker(place, path, draw) {
  if (!musicOwner()) return;
  try { const found = await api(path); if (place.isConnected) place.replaceChildren(...draw(found)); } catch { /* the page does without */ }
}
function musicTrackerPage(filters, q = "") {
  $("media-search").value = ""; exploreReset(); Object.assign(explore, {tab: "albums", q, f: {...filters}});
  return musicGo("tracker");
}

// ---- Ma musique: one head for its five lists ------------------------------------------------------------------------
const musicSections = () => ({playlists: "Playlists", albums: "Albums", artists: say("Artists", "Artistes"), tracks: say("Tracks", "Pistes"), genres: "Genres"});
function musicTabs(root) {
  const tabs = element("div", undefined, "ma-tabs"), check = document.querySelector('[data-media-music-view="check"] .music-count');
  for (const [view, label] of Object.entries(musicSections())) {
    const tab = button(label, async () => { music.find = ""; music.trail = []; media.view = view; mediaViews(); await loadMedia(); }, "media-chip");
    tab.setAttribute("aria-pressed", String(media.view === view)); tabs.append(tab);
  }
  if (check && musicOwner()) tabs.append(button(`${say("To check", "À vérifier")} · ${check.textContent}`, () => musicGo("check"), "media-chip ma-phone"));
  root.append(tabs);
}
// A list that is filtered and sorted in place. `draw(body)` draws it again.
function musicTools(root, {placeholder, sorts, more = [], draw}) {
  const bar = element("div", undefined, "mu-list-tools"), find = element("input"), sort = element("select"), body = element("div"), view = media.view;
  find.type = "search"; find.value = music.find; find.placeholder = placeholder; find.setAttribute("aria-label", placeholder);
  sort.append(...Object.entries(sorts).map(([value, label]) => new Option(label, value))); sort.setAttribute("aria-label", say("Sort", "Trier"));
  sort.value = music.sorts[view] ||= Object.keys(sorts)[0];
  const again = () => { body.replaceChildren(); draw(body); musicMark(); };
  let wait;
  find.oninput = () => { clearTimeout(wait); wait = setTimeout(() => { music.find = find.value; again(); }, 120); };
  sort.onchange = () => { music.sorts[view] = sort.value; again(); };
  bar.append(find, sort, ...more); root.append(bar, body); draw(body);
}
const musicHas = (...texts) => { const q = musicPlain(music.find); return !q || musicPlain(texts.join(" ")).includes(q); };
const musicBy = key => (a, b) => key(a).localeCompare(key(b), language, {numeric: true, sensitivity: "base"});
musicPages.albums = root => {
  musicTabs(root);
  const orders = {added: () => 0, played: (a, b) => musicAlbumPlays(b) - musicAlbumPlays(a), album: musicBy(a => a.name), artist: (a, b) => musicBy(x => x.by)(a, b) || a.year.localeCompare(b.year), year: (a, b) => Number(b.year || 0) - Number(a.year || 0)};
  const partial = music.albums.filter(album => album.total && album.matched < album.total);
  const incomplete = button(`${say("Incomplete", "Incomplets")} · ${partial.length}`, () => { music.partial = !music.partial; musicDraw(true); }, "media-chip");
  incomplete.setAttribute("aria-pressed", String(!!music.partial));
  incomplete.title = say("Albums with missing tracks, compared with the edition found on MusicBrainz or Discogs.", "Albums avec des pistes manquantes, par rapport à l’édition trouvée sur MusicBrainz ou Discogs.");
  if (!partial.length) music.partial = false;
  const swap = cardIcon(music.list ? "grid" : "list", music.list ? say("Covers", "Pochettes") : say("List", "Liste"), () => { music.list = !music.list; musicDraw(true); });
  musicTools(root, {
    placeholder: say("Filter the albums", "Filtrer les albums"), more: [...(partial.length ? [incomplete] : []), swap],
    sorts: {added: say("Recently added", "Ajoutés récemment"), played: say("Most played", "Les plus écoutés"), album: say("Title", "Titre"), artist: say("Artist", "Artiste"), year: say("Year", "Année")},
    draw: body => {
      const rows = (music.partial ? partial : music.albums).filter(album => musicHas(album.name, album.by, album.year)).sort(orders[music.sorts.albums]);
      if (!rows.length) return body.append(musicNothing());
      if (!music.list) return musicGridIn(body, rows, musicAlbumCard);
      musicGrow(body, element("ol", undefined, "mu-tracks ma-rows"), rows, album => {
        const row = element("li"), title = button(album.name, () => musicGo("album", {album: album.id}), "mu-t"); title.append(element("small", album.by));
        row.append(musicCover(album), title, ...[album.year, musicTracksText(album.tracks.length), album.quality].map(text => element("span", text, "ma-col")),
          cardIcon("play", say(`Play ${album.name}`, `Lire ${album.name}`), () => musicPlay(album.tracks, 0, album.name)), musicMore(() => album.tracks, album.named && album.by));
        return row;
      }, 150);
    },
  });
};
musicPages.artists = root => {
  musicTabs(root);
  const orders = {name: () => 0, played: (a, b) => musicArtistPlays(b) - musicArtistPlays(a), albums: (a, b) => b.albums.length - a.albums.length};
  musicTools(root, {
    placeholder: say("Filter the artists", "Filtrer les artistes"),
    sorts: {name: say("Name", "Nom"), played: say("Most played", "Les plus écoutés"), albums: say("Number of albums", "Nombre d’albums")},
    draw: body => {
      const rows = [...music.artists.values()].filter(artist => musicHas(artist.name)).sort(musicBy(artist => artist.name)).sort(orders[music.sorts.artists]);
      rows.length ? musicGridIn(body, rows, musicArtistCard) : body.append(musicNothing());
    },
  });
};
musicPages.tracks = root => {
  musicTabs(root);
  const orders = {title: musicBy(track => track.title), artist: musicBy(track => track.by), album: musicBy(track => track.album.name), played: (a, b) => musicPlays(b) - musicPlays(a), seconds: (a, b) => a.seconds - b.seconds};
  musicTools(root, {
    placeholder: say("Filter the tracks", "Filtrer les pistes"),
    sorts: {title: say("Title", "Titre"), artist: say("Artist", "Artiste"), album: "Album", played: say("Most played", "Les plus écoutées"), seconds: say("Length", "Durée")},
    draw: body => {
      const rows = [...music.tracks.values()].filter(track => musicHas(track.title, track.by, track.album.name)).sort(orders[music.sorts.tracks]);
      if (!rows.length) return body.append(musicNothing());
      const tools = element("div", undefined, "mu-tools"), name = say("My tracks", "Mes pistes");
      tools.append(button(say("Shuffle all", "Tout en aléatoire"), () => musicPlay(musicShuffled(rows), 0, name), "primary"), element("span", `${musicTracksText(rows.length)} · ${musicLength(rows)}`, "mu-facts"));
      body.append(tools);
      musicListIn(body, rows, {cover: true, from: name, className: "ma-table", extra: track => button(track.album.name, () => musicGo("album", {album: track.album.id}), "ma-col link")});
    },
  });
};
function musicGenreTiles() {
  const box = element("div", undefined, "ex-tiles");
  music.genres.forEach((genre, i) => {
    const tile = button("", () => musicGo("genre", {genre: genre.name}), "ex-tile");
    tile.style.setProperty("--h", EXPLORE_HUES[i % EXPLORE_HUES.length]);
    tile.append(element("strong", genre.name), element("span", musicAlbumsText(genre.albums.length)));
    const pictured = genre.albums.find(album => album.artwork_url); if (pictured) tile.append(musicCover(pictured));
    box.append(tile);
  });
  return box;
}
function musicGenrePage(root) {
  const decades = new Map();
  for (const album of music.albums) { const from = Math.floor(Number(album.year) / 10) * 10; if (from > 1000) decades.set(from, [...decades.get(from) || [], album]); }
  root.append(musicGenreTiles(), ...[...decades].sort((a, b) => b[0] - a[0]).flatMap(([from, albums]) => musicRow(say(`${from}s`, `Années ${from}`), albums.slice(0, 40).map(musicAlbumCard))));
}
musicPages.genres = root => { musicTabs(root); musicGenrePage(root); };
musicPages.genre = root => {
  musicBack(root);
  const genre = music.genres.find(found => found.name === music.genre);
  if (!genre) return root.append(musicNothing());
  const tracks = genre.albums.flatMap(album => album.tracks), tools = element("div", undefined, "mu-tools"), tracker = element("div");
  tools.append(button(say("Shuffle", "Aléatoire"), () => musicPlay(musicShuffled(tracks), 0, genre.name), "primary"), element("span", `${musicAlbumsText(genre.albums.length)} · ${musicLength(tracks)}`, "mu-facts"));
  root.append(element("h1", genre.name), tools);
  musicTracker(tracker, `media/explore/titles?${mediaQuery({kind: "albums", genre: genre.name, absent: true, sort: "shared", limit: 24, offset: 0})}`, found =>
    musicRow(say("On the tracker", "Sur le tracker"), found.rows.map(row => exploreCard("albums", row)), {more: () => musicTrackerPage({genre: genre.name})}));
  const box = element("div"); root.append(box, tracker); musicGridIn(box, genre.albums, musicAlbumCard);
};

// ---- Search: titles as you type -----------------------------------------------------------------------------------------
musicPages.search = root => {
  const above = $("media-search").value.trim(), find = element("input", undefined, "ex-find"), body = element("div");
  find.type = "search"; find.maxLength = 200; find.placeholder = say("Track, album, artist, playlist…", "Piste, album, artiste, playlist…");
  find.setAttribute("aria-label", say("Search my music", "Chercher dans ma musique"));
  if (above) music.q = above; else { find.value = music.q; root.append(find); }
  root.append(body);
  const draw = () => {
    const q = musicPlain(music.q); body.replaceChildren();
    if (!q) return musicGenrePage(body);
    // Each word begins a word of the title or of the name.
    const words = q.split(" "), has = (...texts) => { const text = ` ${musicPlain(texts.join(" "))}`; return words.every(word => text.includes(` ${word}`)); };
    const songs = [...music.tracks.values()].filter(track => has(track.title)).sort((a, b) => musicPlays(b) - musicPlays(a));
    const albums = music.albums.filter(album => has(album.name, album.by)).sort((a, b) => has(b.name) - has(a.name));
    const artists = [...music.artists.values()].filter(artist => has(artist.name)).sort((a, b) => b.albums.length - a.albums.length);
    const lists = music.playlists.filter(list => has(list.name)), best = element("div", undefined, "ma-best");
    const top = (name, kind, cover, open, play) => {
      const card = element("article", undefined, "ma-top");
      card.append(cover, button(name, open, "ma-top-name"), element("span", kind, "mu-facts"), cardIcon("play", say(`Play ${name}`, `Lire ${name}`), play, "mu-play"));
      best.append(card);
    };
    if (artists[0]) top(artists[0].name, say("Artist", "Artiste"), musicCover(artists[0].albums[0]), () => musicGo("artist", {artist: artists[0].name}), () => musicPlay(artists[0].albums.flatMap(album => album.tracks), 0, artists[0].name));
    else if (albums[0]) top(albums[0].name, `Album · ${albums[0].by}`, musicCover(albums[0]), () => musicGo("album", {album: albums[0].id}), () => musicPlay(albums[0].tracks, 0, albums[0].name));
    if (songs.length) musicListIn(best, songs.slice(0, 5), {cover: true, from: music.q});
    if (best.childElementCount) body.append(best);
    for (const row of artists.length > 1 ? musicRow(say("Artists", "Artistes"), artists.slice(0, 20).map(musicArtistCard)) : []) { row.classList.add("ma-round"); body.append(row); }
    body.append(...musicRow("Albums", albums.slice(0, 40).map(musicAlbumCard)));
    if (lists.length) { const box = element("div", undefined, "mu-chips"); box.append(...lists.map(list => button(list.name, () => musicGo("playlist", {playlist: list.id}), "media-chip"))); body.append(element("h2", "Playlists"), box); }
    if (songs.length > 5) { body.append(element("h2", `${say("Tracks", "Pistes")} · ${songs.length}`)); musicListIn(body, songs.slice(5, 60), {cover: true, from: music.q}); }
    if (!body.childElementCount) body.append(element("p", say(`“${music.q}” is not in your music.`, `« ${music.q} » n’est pas dans votre musique.`), "mu-facts"));
    if (musicOwner()) body.append(button(say(`Search “${music.q}” on the tracker`, `Chercher « ${music.q} » sur le tracker`), () => musicTrackerPage({}, music.q), "ma-elsewhere"));
    musicMark();
  };
  let wait;
  find.oninput = () => { clearTimeout(wait); wait = setTimeout(() => { music.q = find.value.trim(); draw(); }, 120); };
  draw();
  if (!above) setTimeout(() => find.isConnected && find.focus({preventScroll: true}));
};

// ---- An artist: one discography -------------------------------------------------------------------------------------------
musicPages.artist = root => {
  const name = music.artists.get(musicKey(music.artist))?.name || music.artist, own = musicMine(name), tracks = musicTracksBy(name);
  const head = element("header", undefined, "mu-head round ma-hero"), text = element("div"), tools = element("div", undefined, "mu-tools"), first = own.find(album => album.artwork_url) || own[0] || tracks[0]?.album;
  musicBack(root);
  if (first) musicTint(head, first);
  if (tracks.length) tools.append(button(say("Play", "Lire"), () => musicPlay(tracks, 0, name), "primary"), button(say("Shuffle", "Aléatoire"), () => musicPlay(musicShuffled(tracks), 0, name)), button("Mix", () => musicMix(first, null, name)));
  musicFollow(tools, name);
  text.append(element("h1", name), element("p", [musicAlbumsText(own.length), musicTracksText(tracks.length), tracks.length ? musicLength(tracks) : ""].filter(Boolean).join(" · "), "mu-facts"), tools);
  const face = element("div", undefined, "mu-head-art mu-art"); face.append(first ? musicCover(first, "hero") : cardImage("", name, "")); head.append(face, text); root.append(head);
  const heard = tracks.filter(musicPlays).sort((a, b) => musicPlays(b) - musicPlays(a)).slice(0, 5);
  if (heard.length) { root.append(element("h2", say("Most played", "Les plus écoutés"))); musicListIn(root, heard, {cover: true, from: name}); }
  const bar = element("div", undefined, "mu-title-row"), chips = element("div", undefined, "ma-tabs"), body = element("div");
  bar.append(element("h2", say("Discography", "Discographie")), chips); root.append(bar, body);
  let out = [];
  const draw = () => {
    const all = [...own.map(album => ({year: Number(album.year) || 0, album})), ...out.map(row => ({year: Number(row.year) || 0, row}))].sort((a, b) => b.year - a.year);
    const shown = all.filter(entry => music.disco === "all" || (music.disco === "own" ? entry.album : entry.row));
    chips.replaceChildren(...(out.length ? [["all", say("All", "Tout"), all.length], ["own", say("Mine", "Les miens"), own.length], ["out", say("Missing", "Manquants"), out.length]] : []).map(([key, label, count]) => {
      const chip = button(`${label} · ${count}`, () => { music.disco = key; draw(); }, "media-chip"); chip.setAttribute("aria-pressed", String(music.disco === key)); return chip;
    }));
    body.replaceChildren();
    if (!shown.length) return body.append(musicNote("No album of this artist.", "Aucun album de cet artiste."));
    musicGridIn(body, shown, ({album, row, year}) => {
      const card = album ? musicAlbumCard(album) : exploreCard("albums", row), facts = [year || "", album ? album.quality : say("Missing", "Manquant")].filter(Boolean).join(" · ");
      if (row) card.classList.add("ma-out");
      card.querySelector(":scope > .mu-link, :scope > .mu-facts")?.remove(); card.querySelector(":scope > .mu-facts")?.remove();
      card.querySelector(":scope > strong").after(element("span", facts, "mu-facts"));
      return card;
    });
  };
  draw();
  musicTracker(body, `media/explore/artist?${mediaQuery({name})}`, found => { out = (found.rows || []).filter(row => !row.in_library); if (out.length) draw(); return [...body.childNodes]; });
  for (const row of musicRow(say("Close to this artist, in your library", "Proches, dans votre bibliothèque"), musicClose(name).slice(0, 14).map(musicArtistCard))) { row.classList.add("ma-round"); root.append(row); }
};
// Following is the Owner's, in RSS › Suivis; the artist's page only starts and stops it.
async function musicFollow(tools, name) {
  if (!musicOwner()) return;
  try { music.follows ||= (await api("follows/music")).follows; } catch { return; } // Follows are off
  await null; // the page this belongs to is attached right after it is drawn
  if (!tools.isConnected) return;
  const held = () => music.follows.find(follow => follow.kind === "artist" && musicKey(follow.artist) === musicKey(name));
  const start = async found => {
    const follow = await api("follows/music", {artist_mbid: found.mbid, artist: found.name});
    // Followed under the library's spelling too: MusicBrainz may write the name otherwise.
    music.follows.push({...follow, artist: name}); mark(); toast(say(`${name}: new albums are watched in RSS › Follows.`, `${name} : les nouveaux albums sont guettés dans RSS › Suivis.`));
  };
  const node = button("", async () => {
    const follow = held();
    if (follow) return cardMenu(node, [[say("Stop following", "Ne plus suivre"), async () => { await api(`follows/music/${follow.id}`, undefined, "DELETE"); music.follows = music.follows.filter(other => other !== follow); mark(); }]]);
    const {results} = await api(`follows/music-search?${new URLSearchParams({q: name, type: "artist"})}`), same = results.filter(found => musicKey(found.name) === musicKey(name)), known = same.length ? same : results;
    if (!known.length) throw Error(say(`MusicBrainz does not know ${name}.`, `MusicBrainz ne connaît pas ${name}.`));
    if (same.length === 1) return start(same[0]);
    cardMenu(node, known.slice(0, 6).map(found => [[found.name, found.detail].filter(Boolean).join(" · "), () => start(found)]));
  });
  const mark = () => { node.textContent = held() ? say("Followed", "Suivi") : say("Follow", "Suivre"); node.setAttribute("aria-pressed", String(!!held())); };
  mark(); tools.append(node);
}

// ---- An album --------------------------------------------------------------------------------------------------------------------
musicPages.album = root => {
  const album = music.byAlbum.get(music.album);
  musicBack(root);
  if (!album) return root.append(musicNote("This album is no longer in your library.", "Cet album n’est plus dans votre bibliothèque."));
  const head = element("header", undefined, "mu-head ma-hero"), text = element("div"), line = element("p", undefined, "mu-facts"), tools = element("div", undefined, "mu-tools");
  musicTint(head, album);
  line.append(musicByLink(album), ` · ${[album.year, album.genre, musicTracksText(album.tracks.length), musicLength(album.tracks)].filter(Boolean).join(" · ")}`);
  if (album.quality) line.append(" · ", element("span", album.quality, "ma-quality"));
  tools.append(button(say("Play", "Lire"), () => musicPlay(album.tracks, 0, album.name), "primary"), button(say("Shuffle", "Aléatoire"), () => musicPlay(musicShuffled(album.tracks), 0, album.name)));
  if (album.named) tools.append(button("Mix", () => musicMix(album)));
  tools.append(musicHeart("album", album.id), musicMore(() => album.tracks, album.named && album.by));
  text.append(element("h1", album.name), line, tools);
  const face = element("div", undefined, "mu-head-art mu-art"); face.append(musicCover(album, "hero")); head.append(face, text);
  const list = element("div"); root.append(head, list);
  musicListIn(list, album.tracks, {number: true, from: album.name});
  musicAlbumMissing(list, album);
  if (!album.named) return;
  root.append(...musicRow(say(`By ${album.by}, in your library`, `De ${album.by}, dans votre bibliothèque`), musicMine(album.artist).filter(other => other !== album).map(musicAlbumCard)));
  const tracker = element("div"); root.append(tracker);
  musicTracker(tracker, `media/explore/artist?${mediaQuery({name: album.artist})}`, found =>
    musicRow(say(`More by ${album.by}, on the tracker`, `Plus de ${album.by}, sur le tracker`), found.rows.filter(row => !row.in_library).slice(0, 20).map(row => exploreCard("albums", row))));
};
// The tracks this edition has and the files do not, in their place among the others.
async function musicAlbumMissing(list, album) {
  const found = await api(`music/albums/${encodeURIComponent(album.tracks[0].id)}`).catch(() => ({}));
  if (!found.missing || !list.isConnected || music.album !== album.id) return;
  const rows = new Map([...list.querySelectorAll("[data-track]")].map(row => [row.dataset.track, row])), box = list.querySelector("ol");
  const summary = musicMissingLine(found, {artist: album.artist, album: album.name, id: album.tracks[0].id});
  if (rows.size < album.tracks.length) return box.before(...summary); // a very long album: its rows are still being drawn
  const discs = new Set(found.tracks.map(track => track.disc)).size > 1, drawn = [];
  for (const track of found.tracks) {
    const number = discs ? `${track.disc}-${track.number}` : String(track.number);
    if (rows.has(track.media_id)) { const row = rows.get(track.media_id); row.querySelector(".mu-n").textContent = number; rows.delete(track.media_id); drawn.push(row); continue; }
    const row = element("li", undefined, "missing");
    row.append(element("span", number, "mu-n"), element("span", track.title || say("Untitled", "Sans titre"), "mu-t"), element("span", say("Missing", "Manquante"), "mu-partial"), element("span", musicTime(track.duration), "mu-s"));
    drawn.push(row);
  }
  box.replaceChildren(...drawn, ...rows.values()); box.before(...summary);
  if (found.source === "Discogs") box.after(musicCredit(found.record));
  musicMark();
}
