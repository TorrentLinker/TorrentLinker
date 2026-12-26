"use strict";
/* « Sur le tracker »: one page for the films, series and albums the Trackers hold. Search a title or
   a person across all of it, or browse by genre, year, language and quality. A film or a series opens
   today's panel above the page (tracker-films.js, tracker-series.js); the page itself stays drawn.
   The Web's alone: the desktop keeps its Tracker Films page. */
const explore = {tab: "all", q: "", f: {}, kinds: null, open: null, page: null, key: "", data: null, poll: {}, visible: new Set(), sent: ""};
const EXPLORE_PAGE = 60;
const exploreOn = () => !!state.setup?.web && media.view === "tracker";
const exploreAllowed = () => filmsOwner() || ["films", "series", "anime"].some(name => (state.setup?.permissions || []).includes(name));
const exploreNumber = value => value.toLocaleString(say("en-GB", "fr-FR"));
const exploreKinds = () => ({films: "Films", series: say("Series", "Séries"), albums: say("Music", "Musique")});
function exploreCount(kind, total) {
  const n = exploreNumber(total), s = total > 1 ? "s" : "";
  return {films: `${n} film${s}`, series: say(`${n} series`, `${n} série${s}`), albums: `${n} album${s}`}[kind];
}
const exploreSorts = kind => [
  ["new", say("Newest first", "Nouveautés")], ["shared", say("Most shared", "Les plus partagés")],
  ...(kind === "albums" ? [] : [["rated", say("Best rated", "Les mieux notés")]]),
  ["year", say("Year", "Année")], ["title", say("Title", "Titre")],
];
const exploreFiltered = () => Object.values(explore.f).some(Boolean);
const exploreSort = () => explore.f.sort || (explore.f.person ? "year" : "shared");
const exploreKey = () => JSON.stringify([explore.tab, explore.q, explore.f, mediaClient(), language]);

// ---- What the page shows, from the server ---------------------------------------------------------------
function exploreTitles(offset, limit = EXPLORE_PAGE) {
  const {year, ...others} = explore.f, query = {kind: explore.tab, offset, limit, sort: exploreSort()};
  if (year) [query.year_from, query.year_to] = year.split("-");
  for (const [key, value] of Object.entries(others)) if (value) query[key] = value;
  return api(`media/explore/titles?${mediaQuery(query)}`);
}
const exploreFind = (scope, offset, limit) => api(`media/explore/search?${mediaQuery({q: explore.q, scope, offset, limit})}`);
// Every page of a grid drawn so far, read again in as few requests as possible.
async function exploreReread(read, wanted) {
  let first, rows = [], offset = 0;
  do {
    const page = await read(offset, Math.min(100, Math.max(EXPLORE_PAGE, wanted - offset)));
    first ||= page; rows.push(...page.rows); offset = page.next_offset;
    first.has_more = page.has_more; first.next_offset = offset;
  } while (first.has_more && rows.length < wanted);
  return {...first, rows};
}
// No title here has these words: c411's own search forgives spelling and knows English titles.
async function exploreNear(data) {
  if (data.people.length || data.loading.length || data.results?.length || data.rows?.length || explore.tab === "albums" || explore.q.length < 3) return data;
  const {results} = await api(`media/explore/near?${mediaQuery({q: explore.q, scope: explore.tab})}`).catch(() => ({results: []}));
  return results.length ? {mode: "search", near: true, people: [], loading: [], results} : data;
}
async function exploreFetch(drawn = 0) {
  if (explore.q) {
    if (explore.tab === "all") return exploreNear({mode: "search", ...await exploreFind("all", 0, 24)});
    let answer;
    const page = await exploreReread(async (offset, limit) => {
      answer = await exploreFind(explore.tab, offset, limit);
      const found = answer.results[0] || {rows: [], total: 0, has_more: false};
      return {...found, next_offset: offset + limit};
    }, drawn);
    return exploreNear({mode: "found", people: answer.people, loading: answer.loading, ...page});
  }
  if (explore.tab !== "all" && exploreFiltered()) return {mode: "grid", ...await exploreReread(exploreTitles, drawn)};
  return {mode: "landing", ...await api(`media/explore?${mediaQuery({scope: explore.tab})}`)};
}

// ---- Cards ------------------------------------------------------------------------------------------------
const exploreRow = row => row.tseries ? {...row, film: row.tseries} : row;
function exploreCard(kind, row) {
  const music = kind === "albums", card = element("article", undefined, `mu-card${music ? "" : " ex-poster"}`);
  const art = element("div", undefined, "mu-art media-art-slot"), open = element("button", undefined, "mu-open over");
  card.dataset.id = row.id; card.title = row.title; mediaItems.set(row.id, row);
  open.type = "button"; open.setAttribute("aria-label", row.artist ? `${row.title}, ${row.artist}` : row.title);
  open.onclick = () => guard(() => music ? exploreAlbum(row, open) : exploreShow(row));
  art.append(cardImage(row.id, row.title, music ? row.artwork && "album" : row.artwork_url), open);
  exploreBadge(row, art);
  card.append(art, element("strong", row.title));
  if (row.artist) card.append(exploreArtistLink(row.artist));
  const facts = music ? [row.year, row.releases[0]?.quality] : [row.year, row.audience_score ? `★ ${Number(row.audience_score).toFixed(1)}` : ""];
  card.append(element("span", facts.filter(Boolean).join(" · "), "mu-facts"));
  return card;
}
function exploreBadge(row, art) {
  art.querySelector(".mu-badge, .media-poster-badge")?.remove();
  if (filmsOwner() && row.in_library) art.append(element("span", say("In the Library", "Dans la bibliothèque"), "mu-badge own"));
  else if (!row.artist) filmsBadge(exploreRow(row), art);
}
// A Member's Requests changed: their state on the cards already drawn.
function exploreBadges() {
  for (const card of explore.page?.querySelectorAll(".ex-poster[data-id]") || []) exploreBadge(mediaItems.get(card.dataset.id), card.querySelector(".mu-art"));
}
const exploreArtistLink = artist => button(artist, () => exploreArtist(artist), "mu-link");
// Until Musique has an artist's page, their albums on the Trackers are a search.
function exploreArtist(artist) {
  if (typeof musicGo === "function") return exploreMusic(() => musicGo("artist", {artist}));
  explore.q = artist; explore.f = {}; return exploreTab("albums", true);
}
// An album: what can be sent, the best of each quality first.
function exploreAlbum(row, anchor) {
  const offered = new Map();
  for (const release of row.releases) if (!offered.has(release.quality)) offered.set(release.quality, release);
  const facts = release => [release.quality, mediaFileSize(release.size), say(`${release.seeders} seeder${release.seeders === 1 ? "" : "s"}`, `${release.seeders} source${release.seeders > 1 ? "s" : ""}`)].filter(Boolean).join(" · ");
  cardMenu(anchor, [
    ...[...offered.values()].slice(0, 3).map(release => [`${say("Download", "Télécharger")} · ${facts(release)}`, async () => {
      await api(`media/tracker/${encodeURIComponent(release.hash)}/download`, {});
      toast(say(`Sending ${row.title} to the client.`, `Envoi de ${row.title} au client.`));
    }]),
    [say("See the artist", "Voir l’artiste"), () => exploreArtist(row.artist)],
  ]);
}
// ---- A film's or a series' panel ----------------------------------------------------------------------------
async function exploreShow(row) {
  if (media.kind !== "video") await exploreKind("video");
  explore.open = exploreRow(row); mediaItems.set(row.id, explore.open);
  mediaSelectFeature(explore.open);
  // The panel is above the page: bring it into view unless it is already there.
  const box = $("media-feature").getBoundingClientRect();
  if (box.top < 0 || box.top > innerHeight / 2) cardScrollTop();
}
function exploreClose() {
  if (!explore.open) return;
  explore.open = null; media.featureId = null; media.selected = null;
  mediaRenderFeature(); $("media-episodes").hidden = true;
}
// "Director" and "Cast" on the panel: each name leads to what else they are in.
function explorePeople(names) {
  return names.split(", ").flatMap((name, i) => [i ? ", " : "", button(name, () => explorePerson(name), "mu-link ex-person")]);
}
function explorePerson(person) {
  explore.q = ""; explore.f = {person};
  return exploreTab(["films", "series"].includes(explore.tab) ? explore.tab : explore.kinds?.includes("films") === false ? "series" : "films", true);
}

// ---- Moving around ------------------------------------------------------------------------------------------
async function exploreKind(kind) {
  if (media.kind === kind) return;
  media.kind = kind; await host("kind", {kind}); media.view = "tracker";
  mediaViews(); mediaRender();
}
const exploreMusic = then => exploreKind("music").then(then);
// `keep`: the words or filters were set by the caller.
async function exploreTab(tab, keep = false) {
  exploreClose();
  if (!keep) explore.f = {};
  explore.tab = tab;
  if (tab !== "all") await exploreKind(tab === "albums" ? "music" : "video");
  await exploreDraw(); cardScrollTop();
}
function exploreSet(values) { Object.assign(explore.f, values); return exploreDraw(); }
function exploreAll(kind, filters) { explore.q = ""; explore.f = {...filters}; return exploreTab(kind, true); }
// The tab chosen again: back to the page's first look.
const exploreFirst = () => explore.kinds?.length === 1 ? explore.kinds[0] : "all";
function exploreReset() { explore.tab = exploreFirst(); explore.q = ""; explore.f = {}; explore.key = ""; exploreClose(); }
// "See all" on Accueil's and Séries' « Sur le tracker » row.
const exploreDesktopLanding = filmsOpenLanding;
filmsOpenLanding = function () {
  if (!state.setup?.web) return exploreDesktopLanding();
  exploreReset(); explore.tab = media.view === "series" ? "series" : "films";
  media.gridMode = false; media.films = null; media.view = "tracker";
  return (async () => { mediaViews(); await loadMedia(); cardScrollTop(); })();
};

// ---- The page -----------------------------------------------------------------------------------------------
function exploreSelect(label, value, options, change) {
  const select = element("select", undefined, value ? "on" : ""); select.setAttribute("aria-label", label);
  select.append(new Option(label, ""), ...options.map(([key, text]) => new Option(text, key)));
  select.value = value || ""; select.onchange = () => guard(() => change(select.value));
  return select;
}
function exploreFilters(kind, genres) {
  const bar = element("div", undefined, "ex-filters"), f = explore.f, now = new Date().getFullYear();
  const years = [[`${now - 1}-${now}`, `${now - 1} – ${now}`], ...[2020, 2010, 2000, 1990, 1980, 1970, 1960].map(from => [`${from}-${from + 9}`, say(`${from}s`, `Années ${from}`)]), ["1-1959", say("Before 1960", "Avant 1960")]];
  const known = f.genre && !genres.includes(f.genre) ? [f.genre, ...genres] : genres;
  const add = (label, key, options) => bar.append(exploreSelect(label, f[key], options, value => exploreSet({[key]: value})));
  bar.setAttribute("role", "group"); bar.setAttribute("aria-label", say("Filters", "Filtres"));
  add("Genre", "genre", known.map(genre => [genre, genre]));
  add(say("Year", "Année"), "year", years);
  if (kind === "albums") {
    add(say("Kind", "Type"), "type", [["album", "Album"], ["ep", "EP"], ["live", "Live"], ["compilation", "Compilation"]]);
    add("Format", "format", [["FLAC", "FLAC"], ["MP3", "MP3"]]);
  } else {
    add(say("Language", "Langue"), "language", [["fr", say("French", "Français")], ["vfq", say("Quebec French", "Québécois")], ["vostfr", "VOSTFR"], ["vo", say("Original version", "Version originale")]]);
    add(say("Quality", "Qualité"), "quality", [["2160p", "4K"], ["1080p", "1080p"], ["720p", "720p"]]);
    add(say("Rating", "Note"), "rating", [["6", "★ 6 +"], ["7", "★ 7 +"], ["8", "★ 8 +"]]);
  }
  const absent = button(say("Hide what I have", "Masquer ce que j’ai"), () => exploreSet({absent: !f.absent}), "ex-toggle");
  absent.setAttribute("aria-pressed", String(!!f.absent)); bar.append(absent);
  if (exploreFiltered()) bar.append(button(say("Clear", "Effacer"), () => { explore.f = {}; return exploreDraw(); }, "mu-link"));
  return bar;
}
function exploreList(kind, rows) {
  const grid = cardGrid(rows.map(row => exploreCard(kind, row)));
  grid.dataset.list = "grid"; grid.dataset.kind = kind;
  if (kind !== "albums") grid.classList.add("ex-posters");
  return grid;
}
// A grid that goes on as it scrolls; `read` answers one more page.
function exploreGrid(root, kind, data, read) {
  const grid = exploreList(kind, data.rows); root.append(grid);
  if (!data.has_more) return;
  const key = explore.key;
  cardMore(root, async () => {
    if (key !== explore.key || !data.has_more) return false;
    const page = await read(data.next_offset);
    if (key !== explore.key) return false;
    const known = new Set(data.rows.map(row => row.id)), rows = page.rows.filter(row => !known.has(row.id));
    data.rows.push(...rows); data.has_more = page.has_more; data.next_offset = page.next_offset;
    grid.append(...rows.map(row => exploreCard(kind, row))); exploreObserve();
    return data.has_more;
  });
}
function exploreTitle(row, all) {
  if (all) return {"new films": say("New films", "Nouveaux films"), "new series": say("New series and episodes", "Nouveautés séries"), "yours albums": say("Music by your artists", "Musique de vos artistes"), "new albums": say("New music", "Nouveautés musique")}[`${row.key} ${row.kind}`];
  return {yours: say("By your artists", "De vos artistes"), new: say("New", "Nouveautés"), shared: say("Most shared", "Les plus partagés"), rated: say("Well rated, not in your library", "Bien notés, absents de votre bibliothèque")}[row.key];
}
const exploreMoreOf = {new: {sort: "new"}, shared: {sort: "shared"}, rated: {rating: "7", absent: true, sort: "shared"}};
function exploreStrip(title, kind, rows, more) {
  const row = cardRow(title, rows.map(item => exploreCard(kind, item)), {more}), strip = row.querySelector(".mu-strip");
  strip.dataset.list = title; strip.dataset.kind = kind;
  if (kind !== "albums") row.classList.add("ex-posters");
  return row;
}
const EXPLORE_HUES = [168, 24, 280, 210, 350, 90, 45, 320, 190, 130, 255, 10];
function exploreTiles(tiles) {
  const box = element("div", undefined, "ex-tiles");
  tiles.forEach((tile, i) => {
    const open = button("", () => exploreAll(tile.kind, {genre: tile.genre}), "ex-tile");
    open.style.setProperty("--h", EXPLORE_HUES[i % EXPLORE_HUES.length]);
    open.append(element("strong", tile.genre));
    if (tile.picture) open.append(cardImage(tile.picture, tile.genre, "tile"));
    box.append(open);
  });
  return box;
}
function exploreLanding(root, data) {
  const all = explore.tab === "all";
  if (!all) root.append(exploreFilters(explore.tab, data.genres || []));
  for (const row of data.rows) {
    const more = exploreMoreOf[row.key];
    root.append(exploreStrip(exploreTitle(row, all), row.kind, row.rows, more && (() => exploreAll(row.kind, more))));
  }
  if (data.tiles.length) {
    const kind = data.tiles[0].kind;
    const heading = !all ? say("Browse by genre", "Parcourir par genre") : kind === "films" ? say("Films by genre", "Films par genre") : say("Series by genre", "Séries par genre");
    root.append(element("h2", heading), exploreTiles(data.tiles));
  }
  if (!data.rows.length && !data.loading.length) root.append(element("p", say("Nothing on the Trackers yet. The page fills in as the Catalogue is read.", "Rien sur les trackers pour l’instant. La page se remplit à mesure que le Catalogue est lu."), "mu-facts"));
}
function exploreFiltersPage(root, data) {
  const kind = explore.tab;
  if (explore.f.person) root.append(element("h1", explore.f.person));
  root.append(exploreFilters(kind, data.genres || []));
  const head = element("div", undefined, "ex-count"), sort = element("select");
  for (const [value, label] of exploreSorts(kind)) sort.append(new Option(label, value));
  sort.value = exploreSort(); sort.setAttribute("aria-label", say("Sort", "Trier"));
  sort.onchange = () => guard(() => exploreSet({sort: sort.value}));
  head.append(element("strong", exploreCount(kind, data.total)), sort); root.append(head);
  if (data.rows.length) exploreGrid(root, kind, data, exploreTitles);
  else if (!data.loading.length) root.append(element("p", say("Nothing matches these filters.", "Rien ne correspond à ces filtres."), "mu-facts"));
}
function exploreFound(root, data) {
  if (data.people.length) {
    const box = element("div", undefined, "mu-chips");
    for (const {name, count} of data.people) box.append(button(`${name} · ${count}`, () => explorePerson(name), "media-chip"));
    root.append(element("h2", say("People", "Personnes")), box);
  }
  const results = data.mode === "search" ? data.results : [];
  if (data.near) root.append(element("p", say(`No title matches “${explore.q}”. Did you mean:`, `Aucun titre ne correspond à « ${explore.q} ». Vouliez-vous dire :`), "ex-empty"));
  for (const {kind, total, rows, has_more} of results) root.append(exploreStrip(data.near ? exploreKinds()[kind] : `${exploreKinds()[kind]} · ${exploreNumber(total)}`, kind, rows, has_more && (() => exploreTab(kind, true))));
  if (data.mode === "found" && data.rows.length) {
    root.append(element("p", exploreCount(explore.tab, data.total), "ex-count"));
    exploreGrid(root, explore.tab, data, async offset => {
      const page = (await exploreFind(explore.tab, offset, EXPLORE_PAGE)).results[0] || {rows: [], has_more: false};
      return {...page, next_offset: offset + EXPLORE_PAGE};
    });
  }
  if (!data.people.length && !results.length && !data.rows?.length && !data.loading.length) root.append(element("p", say(`Nothing on the Trackers for “${explore.q}”.`, `Rien sur les trackers pour « ${explore.q} ».`), "ex-empty"));
  if (filmsOwner()) root.append(button(say("Search every tracker in Search", "Chercher sur tous les trackers dans Recherche"), () => host("search", {query: explore.q}), "mu-link ex-elsewhere"));
}
function exploreShell() {
  const page = element("div", undefined, "mu-page ex-page"), head = element("div", undefined, "ex-head"), find = element("input", undefined, "ex-find"), tabs = element("div", undefined, "ex-tabs");
  find.type = "search"; find.maxLength = 200; tabs.setAttribute("role", "tablist");
  let wait;
  find.oninput = () => { clearTimeout(wait); wait = setTimeout(() => guard(() => { exploreClose(); explore.q = find.value.trim(); explore.f = {}; return exploreDraw(); }), 200); };
  head.append(find, tabs); page.append(head, element("div", undefined, "ex-body"));
  return page;
}
function exploreHead() {
  // On a phone the view tabs scroll: the chosen one shows whole.
  const chosen = document.querySelector(":is([data-media-view], [data-media-music-view]).active"), nav = chosen?.parentElement;
  if (nav && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = chosen.offsetLeft - nav.offsetLeft - 60;
  const find = explore.page.querySelector(".ex-find"), tabs = explore.page.querySelector(".ex-tabs");
  find.placeholder = filmsOwner() ? say("A title, an actor, a director, an artist…", "Un titre, un acteur, un réalisateur, un artiste…") : say("A title, an actor, a director…", "Un titre, un acteur, un réalisateur…");
  find.setAttribute("aria-label", say("Search the Trackers", "Chercher sur les trackers"));
  if (document.activeElement !== find) find.value = explore.q;
  const shown = Object.entries(exploreKinds()).filter(([kind]) => !explore.kinds || explore.kinds.includes(kind));
  tabs.replaceChildren(...[...(shown.length > 1 ? [["all", say("All", "Tout")]] : []), ...shown].map(([tab, label]) => {
    const choice = button(label, () => { explore.q = ""; return exploreTab(tab); });
    choice.setAttribute("role", "tab"); choice.setAttribute("aria-selected", String(explore.tab === tab));
    return choice;
  }));
}
function exploreBody(data) {
  const root = element("div");
  if (data.loading.length) root.append(element("p", say("Reading the Trackers…", "Lecture des trackers…"), "mu-facts ex-loading"));
  ({landing: exploreLanding, grid: exploreFiltersPage, search: exploreFound, found: exploreFound})[data.mode](root, data);
  explore.page.querySelector(".ex-body").replaceChildren(root);
  exploreProgress(); exploreObserve();
}
// What is asked for now. The page before stays until the answer is here.
async function exploreDraw() {
  if (!exploreOn()) return;
  const key = explore.key = exploreKey(), body = explore.page.querySelector(".ex-body");
  exploreHead();
  if (!body.childElementCount) body.append(element("p", say("Reading the Trackers…", "Lecture des trackers…"), "mu-facts"));
  body.setAttribute("aria-busy", "true");
  try {
    const data = await exploreFetch();
    if (key !== explore.key || !exploreOn()) return;
    explore.data = data; explore.poll = {};
    if (data.kinds && !explore.kinds) {
      explore.kinds = data.kinds;
      // A Member of one kind alone has nothing to choose: the page is that kind's.
      if (data.kinds.length === 1 && explore.tab === "all") { explore.tab = data.kinds[0]; return exploreDraw(); }
      exploreHead();
    }
    exploreBody(data);
  } finally { if (key === explore.key) body.removeAttribute("aria-busy"); }
}
// What loadMedia draws for this view: the page once, then what changed in it.
async function explorePage() {
  media.rows = []; media.homeRows = []; media.continueRows = []; media.next = null; media.films = null;
  $("media-more").hidden = true; mediaStatus("");
  if (media.featureId === null && explore.open) exploreClose(); // a corrected film
  if (media.kind === "music" && !["all", "albums"].includes(explore.tab)) explore.tab = "albums";
  if (media.kind === "video" && explore.tab === "albums") explore.tab = exploreFirst();
  explore.page ||= exploreShell();
  const again = explore.page.isConnected && explore.data && explore.key === exploreKey();
  mediaRender();
  if (again) return exploreRefresh();
  return exploreDraw();
}

// ---- The indexes fill while the page is looked at --------------------------------------------------------------
/* A changed card is replaced where it stands and new titles join at the end: nothing else moves. */
async function exploreRefresh() {
  const key = explore.key, drawn = explore.data.rows && explore.data.mode !== "landing" ? explore.data.rows.length : 0;
  const data = await exploreFetch(drawn);
  if (key !== explore.key || !exploreOn()) return;
  const lists = explore.page.querySelectorAll("[data-list]"), before = exploreLists(explore.data), after = exploreLists(data);
  const same = data.mode === explore.data.mode && before.length === after.length && lists.length === after.length && before.every((list, i) => list.name === after[i].name && list.rows.length);
  if (!same) { explore.data = data; exploreBody(data); return; }
  explore.data.loading = data.loading; if (!data.loading.length) explore.page.querySelector(".ex-loading")?.remove();
  after.forEach((list, i) => {
    const node = lists[i], previous = new Map(before[i].rows.map(row => [row.id, row])), across = node.classList.contains("mu-strip");
    list.rows = filmsSteady(before[i].rows, list.rows); before[i].source.rows = list.rows;
    filmsKeepPlace(across ? node : document.querySelector(".media-scroll"), [...node.children], across, () => filmsPatchCards(node, ".mu-card", list.rows, previous, row => exploreCard(node.dataset.kind, row)));
  });
  if (data.total !== undefined && data.total !== explore.data.total) {
    explore.data.total = data.total;
    const count = explore.page.querySelector(".ex-count strong, p.ex-count"); if (count) count.textContent = exploreCount(explore.tab, data.total);
  }
  explore.data.has_more = data.has_more; exploreObserve();
}
function exploreLists(data) {
  if (data.mode === "landing") return data.rows.map(row => ({name: `${row.key} ${row.kind}`, rows: row.rows, source: row}));
  if (data.mode === "search") return data.results.map(row => ({name: row.kind, rows: row.rows, source: row}));
  return data.rows.length ? [{name: "grid", rows: data.rows, source: data}] : [];
}
const exploreIndexes = () => (explore.tab === "all" ? ["films", "series"] : [explore.tab]).filter(kind => kind !== "albums" && (!explore.kinds || explore.kinds.includes(kind)));
async function explorePoll() {
  if (!exploreOn() || state.view !== "media" || document.hidden || !explore.data || explore.busy) return;
  explore.busy = true;
  try {
    let moved = !!explore.data.loading.length;
    for (const kind of exploreIndexes()) {
      const answer = await api(`media/tracker-${kind}/revision?${mediaQuery(kind === "series" ? {scope: "series"} : {})}`), last = explore.poll[kind];
      if (last && last.revision !== answer.revision) moved = true;
      explore.poll[kind] = answer;
    }
    if (moved && exploreOn()) await exploreRefresh();
    exploreProgress();
  } catch { /* The page shows what it has; the next tick asks again. */ } finally { explore.busy = false; }
}
setInterval(explorePoll, 4000);
// The Owner's line while a kind is being identified.
function exploreProgress() {
  const answer = explore.poll[explore.tab], body = explore.page.querySelector(".ex-body");
  body.querySelector(".ex-progress")?.remove();
  if (!filmsOwner() || explore.data?.mode !== "landing" || !(answer?.running || answer?.resume_at) || !(answer.identified < answer.total)) return;
  const resume = answer.running ? "" : new Date(answer.resume_at * 1000).toLocaleTimeString(say("en-GB", "fr-FR"), {hour: "2-digit", minute: "2-digit"});
  const what = explore.tab === "series" ? say("Series identification", "Identification des séries") : say("Film identification", "Identification des films");
  const line = element("p", `${what}${say(":", " :")} ${exploreNumber(answer.identified)} / ${exploreNumber(answer.total)}${resume ? say(` · paused, resumes at ${resume}`, ` · en pause, reprend à ${resume}`) : ""}`, "ex-progress mu-facts");
  body.querySelector(".ex-filters")?.after(line);
}
// The unidentified titles on screen are identified first.
const exploreSeen = new IntersectionObserver(entries => {
  for (const entry of entries) explore.visible[entry.isIntersecting ? "add" : "delete"](entry.target.dataset.id);
  clearTimeout(explore.wait); explore.wait = setTimeout(exploreFocus, 400);
});
function exploreObserve() {
  exploreSeen.disconnect(); explore.visible.clear();
  if (!filmsOwner()) return;
  for (const card of explore.page.querySelectorAll(".ex-poster[data-id]")) if (mediaItems.get(card.dataset.id)?.identified === false) exploreSeen.observe(card);
}
async function exploreFocus() {
  const rows = [...explore.visible].map(id => mediaItems.get(id)).filter(Boolean), key = rows.map(row => row.id).sort().join();
  if (key === explore.sent || !exploreOn()) return;
  explore.sent = key;
  const films = rows.filter(row => !row.tseries).map(row => row.film), series = rows.filter(row => row.tseries).map(row => row.tseries);
  try {
    if (films.length) await api("media/tracker-films/focus", {client_id: mediaClient(), films});
    if (series.length) await api("media/tracker-series/focus", {client_id: mediaClient(), films: series});
  } catch { explore.sent = ""; }
}
