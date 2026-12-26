/* Shared Media browsing. The host keeps the player, its queue and the chat. */
const media = {kind: "video", view: "recent", rows: [], homeRows: [], gridMode: false, selected: null, featureId: null, continueRows: [], next: null, scan: "", request: 0};
const mediaItems = new Map();
const mediaPreferences = window.mediaHostPreferences || localStorage;
media.layout = mediaLayoutValue(mediaPreferences.getItem("tl-media-layout"));
media.horizon = "home"; // Horizon's view, chosen in Settings
// "See all" from Horizon's Home shows the Wall: compact posters that load as they scroll.
const mediaHorizonScreen = () => media.gridMode && media.horizon === "home" ? "wall" : media.horizon;
const mediaHorizon = view => media.layout === "horizon" && mediaHorizonScreen() === view;
function mediaSetLayout(value) {
  media.layout = mediaLayoutValue(value);
  mediaPreferences.setItem("tl-media-layout", media.layout);
  $("view-media").dataset.layout = media.layout;
  $("media-layout-switch").value = media.layout;
  guard(loadMedia); // Horizon's Home draws rows the other views do not
}
function mediaSetHorizon(value) {
  media.horizon = mediaHorizonValue(value);
  mediaPreferences.setItem("tl-media-horizon", media.horizon);
  guard(loadMedia);
}
function mediaStatus(text) { $("media-status").textContent = text; }
function mediaViews() {
  rememberMediaView();
  $("media-layout-switch").setAttribute("aria-label", say("Media layout", "Disposition des médias"));
  $("media-search").placeholder = say("Search your media", "Rechercher dans vos médias");
  $("media-playlist-name").placeholder = say("Playlist name", "Nom de la playlist");
  const select = $("media-view"); select.replaceChildren();
  const choices = media.kind === "video" ? [["recent", say("Recent", "Récents")], ["continue", say("Continue watching", "Reprendre")], ["films", say("Films", "Films")], ["series", say("Series", "Séries")], ["rated", say("Highly rated", "Les mieux notés")], ["unwatched", say("Not watched yet", "Pas encore vus")], ["all", say("All videos", "Toutes les vidéos")], ...(typeof filmsAllowed === "function" && filmsAllowed() ? [["tracker", say("On the tracker", "Sur le tracker")]] : []), ...(state.setup?.adult_content ? [["adult", "XXX"]] : [])] : [...(state.setup?.web ? [["home", say("Home", "Accueil")], ...Object.entries(musicSections()), ["search", say("Search", "Chercher")]] : [["albums", say("Albums", "Albums")], ["artists", say("Artists", "Artistes")], ["tracks", say("Tracks", "Pistes")]]), ...(musicLookupHere() ? [["check", say("To check", "À vérifier")]] : [])];
  for (const [value, label] of choices) mediaOption(select, value, label);
  select.value = MUSIC_INSIDE[media.view] || media.view;
  $("media-video-tab").setAttribute("aria-selected", String(media.kind === "video"));
  $("media-music-tab").setAttribute("aria-selected", String(media.kind === "music"));
  $("media-music-nav").hidden = media.kind !== "music";
  $("media-music-nav").setAttribute("aria-label", say("Music browsing", "Navigation musicale"));
  for (const item of document.querySelectorAll("[data-media-music-view]")) if (item.dataset.mediaMusicView !== "check") item.textContent = ({home: say("Home", "Accueil"), search: say("Search", "Chercher"), albums: state.setup?.web ? say("My music", "Ma musique") : say("Albums", "Albums"), artists: say("Artists", "Artistes"), tracks: say("Tracks", "Pistes"), tracker: say("On the tracker", "Sur le tracker")})[item.dataset.mediaMusicView];
  document.querySelector('[data-media-view="tracker"]').hidden = !state.setup?.web || !exploreAllowed();
  document.querySelector('[data-media-music-view="tracker"]').hidden = !state.setup?.web || !filmsOwner();
  for (const view of ["home", "search", "artists", "tracks"]) document.querySelector(`[data-media-music-view="${view}"]`).hidden = ["home", "search"].includes(view) === !state.setup?.web;
  if (media.kind === "music") musicCheckCount().catch(() => {});
  musicNav();
  $("media-playlists").hidden = media.kind !== "music";
}
function rememberMediaView() {
  const defaultView = mediaViewsByKind[media.kind][0];
  rememberTab("media", media.kind, media.view === defaultView ? undefined : media.view);
}
async function loadMedia(append = false) {
  rememberMediaView();
  if (!append) media.tmdbRows = []; // « Sur TMDb » is read again for the search this load answers
  if (!$("media-view").options.length) mediaViews();
  // "On the tracker" is the Tracker Films' own page: genre rows, or one genre's grid.
  // On the Web it is « Sur le tracker », films, series and albums on one page (explore.js).
  if (exploreOn()) return explorePage();
  if (musicOn()) return musicView();
  if (media.kind === "video" && media.view === "tracker") return filmsLoad(append);
  const version = ++media.request;
  if (media.kind === "music" && media.view === "check") { media.rows = []; mediaRender(); return musicCheckPage($("media-results")); }
  // The XXX panel is its own view: recent first, from XXX folders only.
  const adult = media.view === "adult";
  const query = {indexed: true, kind: media.kind, view: adult ? "recent" : media.view, q: $("media-search").value, offset: append ? media.next || 0 : 0, limit: 100};
  const trackerGrid = media.gridMode && media.homeReturn?.tracker;
  if (trackerGrid) query.view = trackerGrid;
  if (adult) query.adult = true;
  // The Anime panel likewise, or one of its rows' See all; Films and Series leave anime to it.
  // Films and Séries hold everything; the "Animés" and "OAV" chips narrow the list (no Animés view any more).
  Object.assign(query, mediaChipQuery());
  if (media.kind === "music" && media.view === "albums" && media.incomplete) query.incomplete = true;
  for (const key of ["genre", "year", "language", "availability"]) if ($(`media-${key}`).value) query[key] = $(`media-${key}`).value;
  const mediaHomeScope = () => ({films: "films", series: "series", adult: "adult"}[media.view] || "home");
  const queryKey=JSON.stringify({client:mediaClient(),grid:media.gridMode,...query,offset:0});
  const keepCount=!append&&media.queryKey===queryKey?media.rows.length:0;
  const home = !append && mediaHomeActive();
  const opening = !append && !media.gridMode && media.kind === "video" && ["recent", "films", "series", "adult"].includes(media.view)
    && media.queryKey !== queryKey && !query.q && !["genre", "year", "language", "availability"].some(key => query[key]);
  let localShelves;
  const completeShelves = ["series"].includes(media.view);
  if (opening) {
    const openingRows = await api(`media/home?${mediaQuery({scope: mediaHomeScope(), include: "opening", limit: completeShelves ? 20 : 12, ...mediaChipQuery()})}`).catch(() => null);
    if (version !== media.request) return;
    if (completeShelves && openingRows) localShelves = openingRows;
    if (openingRows?.rows.length) {
      media.queryKey = undefined;
      media.rows = openingRows.rows[0].rows;
      media.continueRows = [];
      media.homeRows = openingRows.rows;
      media.next = null;
      $("media-more").hidden = true;
      for (const shelf of openingRows.rows) for (const row of shelf.rows) mediaItems.set(row.id, row);
      mediaRender(true);
    }
  }
  const firstPage = api(`media?${mediaQuery(query)}`);
  if (home && !opening && media.queryKey !== queryKey) {
    const first = await firstPage;
    if (version !== media.request) return;
    if (first.rows.length) {
      media.rows = first.rows;
      media.continueRows = [];
      for (const row of first.rows) mediaItems.set(row.id, row);
      const {view, adult, anime, oav} = query;
      media.homeRows = [{key: "recent", title: "", total: first.total, rows: first.rows.slice(0, 20), filters: {view, adult, anime, oav}}];
      mediaRender(true);
    }
  }
  const [result, continuing, rows] = await Promise.all([
    firstPage,
    media.kind === "video" ? api(`media?${mediaQuery({...query, view: "continue", resume_shelf: true, offset: 0, limit: 8})}`) : Promise.resolve({rows: []}),
    // Only the library's own shelves are waited for. What c411 has takes about as long as
    // all of them together, so it is asked for after and appended when it lands.
    home ? localShelves ?? api(`media/home?${mediaQuery({scope: mediaHomeScope(), include: "library", ...mediaChipQuery()})}`) : {rows: []},
  ]);
  if (version !== media.request) return;
  while(result.has_more&&result.rows.length<keepCount){
    const page=await api(`media?${mediaQuery({...query,offset:result.next_offset,limit:Math.min(200,keepCount-result.rows.length)})}`);
    if(version!==media.request)return;
    result.rows.push(...page.rows);result.has_more=page.has_more;result.next_offset=page.next_offset;
  }
  media.queryKey=queryKey;
  if (media.kind === "music") media.incompleteTotal = result.incomplete || 0;
  if (!append) { media.editRatings = !!result.edit_ratings; media.unrated = result.unrated || 0; if (typeof mediaRatingsNav === "function") mediaRatingsNav(); }
  media.continueRows = continuing.rows;
  if (!append) {
    media.homeRows = rows.rows.filter(row => row.key !== "continue");
    if (home && !adult) mediaTrackerShelves(version);
  }
  for (const row of [...result.rows, ...continuing.rows, ...media.homeRows.flatMap(r => r.rows)]) mediaItems.set(row.id, row);
  media.rows = append ? [...media.rows, ...result.rows] : result.rows;
  media.next = result.has_more ? result.next_offset : null;
  $("media-more").hidden = !result.has_more;
  for (const key of ["genre", "year", "language", "availability"]) {
    const select = $(`media-${key}`), old = select.value;
    select.replaceChildren(); mediaOption(select, "", say(`All ${key === "availability" ? "availability" : key === "year" ? "years" : key === "language" ? "languages" : "genres"}`, ({availability: "Toute disponibilité", year: "Toutes les années", language: "Toutes les langues", genre: "Tous les genres"})[key]));
    for (const entry of result.filters?.[key] || result.filters?.[`${key}s`] || (key === "availability" ? ["available", "unavailable", "unfinished"] : [])) mediaOption(select, typeof entry === "object" ? entry.value : entry, typeof entry === "object" ? entry.label : entry);
    select.value = old;
  }
  const noun = media.kind === "video" ? "video" : media.view === "albums" ? "album" : media.view === "artists" ? "artist" : "track";
  mediaStatus(result.scanning ? say("Scanning Library Folders...", "Analyse des dossiers de bibliothèque…") : `${result.total} ${say(noun, ({video:"vidéo",album:"album",artist:"artiste",track:"piste"})[noun])}${result.total === 1 ? "" : "s"}${result.errors?.length ? say(" · Some folders are unavailable. Previous items were kept.", " · Certains dossiers sont indisponibles. Les médias précédents sont conservés.") : ""}`);
  const scroller=document.querySelector(".media-scroll"),savedScroll=window.scrollY,savedInner=scroller.scrollTop;
  mediaRender();
  window.scrollTo(0,savedScroll);scroller.scrollTop=savedInner;
  if(version!==media.request)return;
  followsAfterLoad(version);
  if (media.kind === "music") await mediaPlaylists();
}
function mediaCanPreview(row) {
  return row.kind === "video" && row.availability === "unfinished" && row.preview_supported === true;
}
function mediaPreviewAction(row, className = "") {
  return button(say("Preview downloaded portion", "Prévisualiser la partie téléchargée"), () => mediaPreview(row.id), className);
}
function mediaSelectFeature(row) { media.featureId = row.id; media.selected = row; mediaRenderFeature(); mediaMarkSelected(); mediaRenderEpisodes(row).catch(() => {}); }
// Every card of the featured title is pressed, wherever it is, so that Horizon can grow it.
function mediaMarkSelected() {
  for (const card of document.querySelectorAll(".media-row-card[data-id], .media-poster-button[data-id]")) card.setAttribute("aria-pressed", String(card.dataset.id === media.featureId));
}
// A chosen series unfolds under its description: one tab per season, then its episodes.
let episodeRenderRevision = 0, episodeShelfSignature;
async function mediaRenderEpisodes(row) {
  const revision = ++episodeRenderRevision;
  const root = $("media-episodes");
  if (!row || media.kind !== "video" || !row.series) { root.hidden = true; root.replaceChildren(); episodeShelfSignature = undefined; return; }
  const version=media.request;
  const detail = await api(`media/items/${encodeURIComponent(row.id)}?${mediaQuery({indexed: true})}`);
  if (revision !== episodeRenderRevision || media.featureId !== row.id || version!==media.request) return;
  const episodes = detail.episodes || [];
  mediaDrawEpisodes(row, detail, episodes);
  // A long series comes in pages (Doctor Who: 802 episodes). The first page is drawn at once
  // and each next one as it comes: waiting for all of them showed nothing for a minute.
  for (let next = detail.episodes_next_offset, more = detail.episodes_has_more; more;) {
    const page = await api(`media/items/${encodeURIComponent(row.id)}?${mediaQuery({indexed: true, episodes_offset: next, limit: 200})}`);
    // Only another title (or a new draw of this one) stops the pages: a refresh of the rows
    // around it used to throw away the pages read so far, and start again.
    if (revision !== episodeRenderRevision || media.featureId !== row.id) return;
    episodes.push(...(page.episodes || [])); next = page.episodes_next_offset; more = page.episodes_has_more && (page.episodes || []).length > 0;
    // The header already names every season (season_progress): only the shown season's cards
    // change, so an open season list stays open while the pages come.
    root.refreshEpisodes?.(episodes);
  }
}
function mediaDrawEpisodes(row, detail, episodes) {
  const root = $("media-episodes");
  const owner = JSON.stringify([mediaClient(), row.series, !!row.oav]);
  const sameSeries = root.dataset.owner === owner;
  const signature = JSON.stringify([owner, language, row.id, row.artwork_url, episodes.map(e => [
    e.id, e.episode, e.episode_numbers, e.season, e.episode_title, e.release, e.title,
    e.duration, e.position, e.watched, e.available, e.availability, e.preview_supported,
  ]), (detail.oav_episodes || []).map(o => [o.id, o.watched, o.after_season]), detail.season_progress]);
  // An opening shelf temporarily hides a series even when its episode list is cached.
  root.hidden = !episodes.length;
  if (sameSeries && episodeShelfSignature === signature) return;
  const previousSeason = sameSeries ? Number(root.dataset.shownSeason) : row.season;
  const previousList = sameSeries && root.querySelector(".media-episode-track");
  const previousScroll = previousList ? previousList.scrollLeft : 0;
  episodeShelfSignature = signature;
  root.dataset.owner = owner;
  if (!previousList || !episodes.length) root.replaceChildren();
  if (!episodes.length) return;
  const header = element("div", undefined, "media-episodes-header"), list = previousList || element("div", undefined, "media-row-track media-episode-track");
  header.append(element("h2", detail.series));
  const seasons = [...new Set([...episodes.map(e => e.season), ...Object.keys(detail.season_progress || {}).map(Number)].filter(s => s !== null && s !== undefined))].sort((a, b) => a - b);
  // The series OAV, sent with it (oav_episodes), are placed in the timeline when "Afficher les OAV" is on.
  const oavs = detail.oav_episodes || [];
  const inSeason = season => episodes.filter(e => e.season === season);
  // Watched and total per season come from the server (derived from each episode's progress).
  const progress = season => detail.season_progress?.[season] || {watched: inSeason(season).filter(e => e.watched).length, total: inSeason(season).length};
  const seenIn = season => progress(season).watched;
  const counts = season => say(`${seenIn(season)}/${progress(season).total} watched`, `${seenIn(season)}/${progress(season).total} vus`);
  const seasonName = season => season === 0 ? "OAV" : say(`Season ${season}`, `Saison ${season}`);
  // Where an OAV goes: the server says after which season (the last season that began in or before its year,
  // else the last one; media.py place_oavs), at the end of that season, in OAV order.
  const placement = oav => ({season: seasons.includes(oav.after_season) ? oav.after_season : seasons[seasons.length - 1], after: Infinity});
  const timeline = season => {
    const out = [], here = oavs.map(o => ({o, at: placement(o)})).filter(x => x.at.season === season).sort((a, b) => a.at.after - b.at.after || a.o.episode - b.o.episode);
    for (const e of inSeason(season)) { out.push(e); for (const x of here) if (x.at.after === e.episode) out.push({...x.o, placedAfter: e.episode}); }
    const last = inSeason(season).at(-1)?.episode ?? 0;
    for (const x of here) if (x.at.after > last || !Number.isFinite(x.at.after)) out.push({...x.o, placedAfter: x.at.after > last && Number.isFinite(x.at.after) ? last : null});
    return out;
  };
  let current;
  const show = season => {
    current = season; root.dataset.shownSeason = season;
    for (const tab of header.querySelectorAll("button[data-season]")) tab.setAttribute("aria-pressed", String(Number(tab.dataset.season) === season));
    header.querySelector(".media-season-current")?.replaceChildren(`${seasonName(season)} · ${counts(season)}`);
    header.querySelector(".media-season-prev")?.toggleAttribute("disabled", season === seasons[0]);
    header.querySelector(".media-season-next")?.toggleAttribute("disabled", season === seasons.at(-1));
    for (const option of header.querySelectorAll("[role=option]")) option.setAttribute("aria-selected", String(Number(option.dataset.season) === season));
    list.replaceChildren();
    const shown = season === undefined ? episodes : media.showOav ? timeline(season) : inSeason(season);
    shown.forEach(episode => {
      const preview = mediaCanPreview(episode);
      const card = button("", () => preview ? mediaPreview(episode.id) : mediaStartQueue(episodes, episode.id), "media-episode-card");
      const number = episode.episode_numbers?.join(" + ") || (episode.episode ?? null);
      const isOav = !!episode.oav;
      const name = isOav ? `OAV ${number}${episode.episode_title ? `. ${episode.episode_title}` : ""}` : episode.episode_title ? `${number !== null ? `${number}. ` : ""}${episode.episode_title}` : number !== null ? say(`Episode ${number}`, `Épisode ${number}`) : episode.release || episode.title;
      const placed = isOav ? (episode.placedAfter ? say(`after episode ${episode.placedAfter}`, `après l’épisode ${episode.placedAfter}`) : episode.year ? say(`released ${episode.year}`, `sortie ${episode.year}`) : "") : "";
      const facts = [placed, episode.duration ? mediaTime(episode.duration) : "", episode.watched ? say("watched", "vu") : episode.position ? say(`resume at ${mediaTime(episode.position)}`, `reprendre à ${mediaTime(episode.position)}`) : "", episode.available === false ? say("unavailable", "indisponible") : ""].filter(Boolean).join(" · ");
      const still = mediaArt({...row, title: name}, "media-episode-still");
      if (isOav) { still.append(element("span", "OAV", "media-oav-badge")); card.classList.add("is-oav"); }
      if (episode.duration && episode.position && !episode.watched) {
        const progress = element("progress"); progress.max = episode.duration; progress.value = episode.position; still.append(progress);
      }
      card.append(still, element("strong", name), element("span", facts));
      if (preview) card.append(element("span", say("Preview downloaded portion", "Prévisualiser la partie téléchargée")));
      card.setAttribute("aria-label", preview ? `${say("Preview", "Prévisualiser")}: ${name}` : name); card.disabled = episode.available === false && !preview;
      list.append(card);
    });
  };
  // Buttons up to six seasons, a dropdown with previous/next arrows above.
  const popup = (trigger, content, className) => {
    const box = element("div", undefined, `media-pop ${className || ""}`); content.hidden = true; content.classList.add("media-pop-body");
    trigger.setAttribute("aria-expanded", "false");
    const close = () => { content.hidden = true; trigger.setAttribute("aria-expanded", "false"); document.removeEventListener("pointerdown", outside, true); };
    const outside = event => { if (!box.contains(event.target)) close(); };
    trigger.onclick = () => { const open = content.hidden; if (open) { content.hidden = false; trigger.setAttribute("aria-expanded", "true"); document.addEventListener("pointerdown", outside, true); content.querySelector("[aria-selected=true]")?.scrollIntoView({block: "center"}); } else close(); };
    content.addEventListener("keydown", event => { if (event.key === "Escape") { close(); trigger.focus(); } });
    box.append(trigger, content); box.close = close; return box;
  };
  const markSeason = async (watchedValue) => {
    await api(`media/items/${encodeURIComponent(row.id)}/season-watched`, {client_id: mediaClient(), season: current, watched: watchedValue});
    toast(watchedValue ? say(`${seasonName(current)} marked as watched`, `${seasonName(current)} marquée comme vue`) : say(`${seasonName(current)} marked as unwatched`, `${seasonName(current)} marquée comme non vue`));
    await loadMedia();
  };
  if (seasons.length > 6) {
    const group = element("div", undefined, "media-season-picker");
    const prev = button("‹", () => show(seasons[seasons.indexOf(current) - 1]), "icon-button media-season-prev"), next = button("›", () => show(seasons[seasons.indexOf(current) + 1]), "icon-button media-season-next");
    prev.setAttribute("aria-label", say("Previous season", "Saison précédente")); next.setAttribute("aria-label", say("Next season", "Saison suivante"));
    const trigger = element("button", undefined, "media-season-current-button"); trigger.type = "button"; trigger.setAttribute("aria-haspopup", "listbox");
    trigger.append(element("span", undefined, "media-season-current"), element("span", "▾", "media-season-caret"));
    const menu = element("div", undefined, "media-season-list"); menu.setAttribute("role", "listbox"); menu.setAttribute("aria-label", say("Seasons", "Saisons"));
    const pop = popup(trigger, menu, "media-season-pop");
    for (const season of seasons) {
      const option = element("button", undefined, "media-season-option"); option.type = "button"; option.setAttribute("role", "option"); option.dataset.season = season;
      option.append(element("span", seasonName(season)), element("span", counts(season) + (seenIn(season) === progress(season).total ? " ✓" : ""), "media-season-count"));
      option.onclick = () => { pop.close(); show(season); };
      menu.append(option);
    }
    group.append(prev, pop, next); header.append(group);
  } else if (seasons.length > 1 || (seasons.length === 1 && seasons[0] !== 0)) {
    const tabs = element("div", undefined, "media-season-buttons");
    for (const season of seasons) {
      const tab = button("", () => show(season), "quiet media-season-button");
      tab.append(element("span", seasonName(season)), element("small", counts(season)));
      tab.dataset.season = season; tabs.append(tab);
    }
    header.append(tabs);
  }
  // Season actions, in a menu.
  if (seasons.some(s => s !== 0)) {
    const more = element("button", "⋯", "icon-button media-season-more"); more.type = "button"; more.setAttribute("aria-haspopup", "menu");
    more.setAttribute("aria-label", say("Season actions", "Actions de la saison")); more.title = more.getAttribute("aria-label");
    const menu = element("div", undefined, "media-season-menu"); menu.setAttribute("role", "menu");
    const pop = popup(more, menu, "media-season-actions");
    const all = button(say("Mark the season as watched", "Marquer la saison comme vue"), async () => { pop.close(); await markSeason(true); }, "media-season-item"), none = button(say("Mark the season as unwatched", "Marquer la saison comme non vue"), async () => { pop.close(); await markSeason(false); }, "media-season-item");
    all.setAttribute("role", "menuitem"); none.setAttribute("role", "menuitem");
    menu.append(all, none); header.append(pop);
    pop.querySelector("button").addEventListener("click", () => { all.disabled = seenIn(current) === progress(current).total; none.disabled = seenIn(current) === 0; });
  }
  // "Afficher les OAV" puts the OAV cards in their place in the order.
  if (oavs.length) {
    const label = element("label", undefined, "media-oav-toggle"), box = element("input"); box.type = "checkbox"; box.checked = !!media.showOav;
    box.onchange = () => { media.showOav = box.checked; show(current); };
    label.append(box, element("span", say(`Show OAV`, `Afficher les OAV`)), element("small", String(oavs.length)));
    header.append(label);
  }
  // The episodes scroll like the home rows: the wheel moves them sideways, and ‹ › step a screen.
  if (!previousList) list.addEventListener("wheel", event => mediaRowWheel(list, event), {passive: false});
  const step = direction => list.scrollBy({left: direction * Math.max(180, list.clientWidth - 180), behavior: "smooth"});
  const back = button("‹", () => step(-1), "icon-button"), forward = button("›", () => step(1), "icon-button");
  back.setAttribute("aria-label", say("Scroll left", "Défiler à gauche")); forward.setAttribute("aria-label", say("Scroll right", "Défiler à droite"));
  const arrows = element("span", undefined, "media-episode-arrows"); arrows.append(back, forward);
  header.append(arrows);
  if (previousList) root.firstElementChild.replaceWith(header);
  else root.append(header, list);
  const season = seasons.includes(previousSeason) ? previousSeason : seasons.includes(detail.season) ? detail.season : seasons[0];
  show(season);
  if (season === previousSeason && previousScroll) list.scrollLeft = previousScroll;
  // A new draw may have kept this header (same first page): hand it the list being filled.
  root.refreshEpisodes = more => { if (more !== episodes) episodes.splice(0, episodes.length, ...more); const left = list.scrollLeft; show(current); list.scrollLeft = left; };
}
function mediaFileSize(value) {
  const bytes = Number(value);
  if (!Number.isFinite(bytes) || bytes < 0 || value == null) return "";
  const units = language === "fr" ? ["o", "ko", "Mo", "Go", "To"] : ["B", "KB", "MB", "GB", "TB"];
  const unit = Math.min(units.length - 1, Math.max(0, Math.floor(Math.log10(bytes || 1) / 3)));
  return `${new Intl.NumberFormat(language, {maximumFractionDigits: unit ? 1 : 0}).format(bytes / 1000 ** unit)} ${units[unit]}`;
}
// Keep the synopsis and its ancestors connected during a refresh. Detaching the focused
// scroll container interrupts the browser's native End/PageDown animation.
function mediaFeatureSlot(parent, className) {
  const slot = parent.querySelector(`:scope > .${className}`) || element("div", undefined, className);
  for (const child of [...parent.children]) if (child !== slot) child.remove();
  if (!slot.parentNode) parent.append(slot);
  return slot;
}
function mediaRenderFeature(opening = false) {
  const root = $("media-feature");
  const candidates = exploreOn() ? [explore.open].filter(Boolean) : [...media.rows, ...(media.tmdbRows || []), ...media.continueRows, ...media.homeRows.flatMap(r => r.rows)];
  const row = candidates.find(item => item.id === media.featureId) || candidates.find(item => item.available !== false && item.artwork_url) || candidates.find(item => item.available !== false) || candidates[0];
  root.hidden = media.kind !== "video" || !row;
  $("view-media").dataset.feature = root.hidden ? "hidden" : "shown";
  if (root.hidden) {
    if (media.selected?.kind !== media.kind) media.selected = null;
    if(typeof mediaSelectionChanged === "function")mediaSelectionChanged(media.selected);
    return;
  }
  // Another film fades in behind its title; nothing moves.
  const changed = media.shownFeature !== undefined && media.shownFeature !== row.id;
  media.shownFeature = row.id;
  root.classList.remove("fade"); if (changed) { void root.offsetWidth; root.classList.add("fade"); }
  media.featureId = row.id; media.selected = row;
  if(typeof mediaSelectionChanged === "function")mediaSelectionChanged(row);
  const scroll = root.querySelector(".media-focus-strip")?.scrollLeft || 0;
  const focused = document.activeElement?.closest?.(".media-focus-choice")?.dataset.id;
  if (changed) root.replaceChildren();
  const copy = mediaFeatureSlot(root, "media-feature-copy");
  const content = mediaFeatureSlot(copy, "media-feature-content");
  const description = mediaFeatureSlot(content, "media-feature-description");
  const art = mediaArt(row, "media-feature-art", opening ? "grid" : "hero"); root.prepend(art);
  // Horizon draws the featured artwork, blurred, behind the whole page.
  const backdrop = art.querySelector("img"), page = $("view-media");
  if (!backdrop) page.style.removeProperty("--horizon-art");
  else backdrop.addEventListener("load", () => { if (media.featureId === row.id) page.style.setProperty("--horizon-art", `url("${backdrop.src}")`); }, {once: true});
  // The poster sits left of the title and description, over the same artwork backdrop.
  copy.classList.add("has-poster"); copy.prepend(mediaArt(row, "media-feature-poster", opening ? "grid" : "hero"));
  description.before(element("h2", row.title));
  const facts = [row.year, row.duration > 0 ? mediaTime(row.duration) : "", row.rating ? `★ ${row.rating}` : ""].filter(Boolean);
  const meta = element("p", facts.join(" · "), "media-feature-meta");
  if (typeof mediaRatingBadge === "function") mediaRatingBadge(row, meta);
  description.before(meta);
  if (media.layout === "horizon" && typeof mediaFlags === "function") {
    const flags = element("ul", undefined, "media-feature-flags");
    for (const [text, strong] of mediaFlags(row)) flags.append(element("li", text, strong ? "strong" : ""));
    if (flags.childElementCount) description.before(flags);
  }
  description.tabIndex = 0; description.setAttribute("aria-label", say("Full synopsis", "Synopsis complet"));
  const synopsis = row.description || say("No local synopsis available.", "Aucun synopsis local disponible.");
  const paragraph = description.firstElementChild || description.appendChild(element("p"));
  if (paragraph.textContent !== synopsis) paragraph.textContent = synopsis;
  while (paragraph.nextElementSibling) paragraph.nextElementSibling.remove();
  const tags = element("dl", undefined, "media-feature-tags"); tags.id = "media-feature-details";
  const flags = typeof mediaFlags === "function" ? mediaFlags({...row, release: row.tracker?.name || row.release}) : [];
  const languages = row.language || flags.map(([text]) => text).find(text => ["MULTI", "VF", "VOSTFR"].includes(text));
  for (const [label, value] of [[say("Languages", "Langues"), languages], [say("Genre", "Genre"), row.genre], ...(row.film && state.setup?.owner === false ? [] : [[say("Version", "Version"), flags.map(([text]) => text).join(" · ")], [say("File size", "Poids"), mediaFileSize(row.tracker?.size ?? row.size)]])]) {
    const tag = element("div", undefined, "media-feature-tag");
    tag.append(element("dt", label), element("dd", value || say("Unknown", "Inconnu"))); tags.append(tag);
  }
  content.append(tags);
  const actions = element("div", undefined, "media-feature-actions");
  if (row.tmdbOnly) { followsTmdbFeature(row, content, description, actions); content.append(actions); return; }
  if (row.film) { filmsFeature(row, content, description, actions); content.append(actions); return; }
  if (row.tracker) {
    // A film on c411, not in the library: its best release, and a way to queue it.
    description.append(mediaTrackerRelease(row.tracker));
    // A Member asks instead (requests.js).
    if (state.setup?.owner === false) { mediaRequestActions(row, description, actions); content.append(actions); return; }
    const queue = button(say("Download", "Télécharger"), () => guard(async () => {
      queue.disabled = true;
      const upgrade = row.tracker.own_score !== undefined;
      // A refusal "… manages this folder" offers to replace once anyway (override: true).
      const send = async (override) => {
        try {
          await api(`media/tracker/${encodeURIComponent(row.tracker.hash)}/download`, upgrade ? {...mediaReplaceBody(), ...(override ? {override: true} : {})} : {});
          toast(say(`Sending ${row.tracker.name} to the client.`, `Envoi de ${row.tracker.name} au client.`));
          if (upgrade) await mediaReplaceRefresh?.();
        } catch (error) { if (upgrade && TLOverride.offer(error, () => guard(() => send(true)))) return; throw error; }
      };
      try { await send(false); } finally { queue.disabled = false; }
    }), "media-primary");
    actions.append(queue); content.append(actions);
    // A better version of a library film: the Owner may replace the old one (replace.js).
    if (row.tracker.own_score !== undefined && typeof mediaReplaceCard === "function") mediaReplaceCard(row, actions, queue);
    return;
  }
  const play = mediaCanPreview(row) ? mediaPreviewAction(row, "media-primary") : button(row.position > 0 && !row.watched ? say("Resume", "Reprendre") : say("Play", "Lire"), () => mediaStart([row.id]), "media-primary"); play.disabled = row.available === false && !mediaCanPreview(row);
  const seen = button("", () => guard(async () => {
    seen.disabled = true;
    try {
      await api(`media/items/${encodeURIComponent(row.id)}/watched`, {client_id: mediaClient(), watched: !row.watched});
      toast(row.watched ? say("Marked as unwatched", "Marqué comme non vu") : say("Marked as watched", "Marqué comme vu"));
      await loadMedia();
    } finally { seen.disabled = false; }
  }), "media-secondary media-seen");
  seen.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>';
  seen.title = row.watched ? say("Mark unwatched", "Marquer comme non vu") : say("Mark watched", "Marquer comme vu");
  seen.setAttribute("aria-label", seen.title);
  seen.setAttribute("aria-pressed", String(!!row.watched));
  const info = element("details", undefined, "media-selection-info"), summary = element("summary", "ⓘ");
  summary.setAttribute("aria-label", say("About this selection", "À propos de la sélection"));
  const infoBody = element("div", undefined, "media-selection-info-body");
  infoBody.append(element("p", say("A poster selects this banner. Play starts the selected film. The banner stays pinned while the rows scroll.", "Une affiche change cette bannière. Lire lance le film sélectionné. La bannière reste épinglée pendant le défilement des rangées.")));
  if (row.identity_source === "filename") infoBody.append(element("p", say("Filename metadata", "Métadonnées du nom de fichier"), "media-metadata-source"));
  if (typeof mediaRatingEditor === "function") mediaRatingEditor(row, infoBody);
  infoBody.append(button(say("File details", "Détails du fichier"), () => mediaDetails(row.id), "media-secondary"));
  if (row.available === false) infoBody.append(element("p", row.reason || say("Unavailable", "Indisponible"), "media-availability-note"));
  info.append(summary, infoBody); info.open = !!media.infoOpen;
  info.ontoggle = () => { if (info.isConnected) media.infoOpen = info.open; };
  actions.append(play, seen, info);
  TLFollow.actions(row, actions); // Suivre
  content.append(actions);
  const strip = element("div", undefined, "media-focus-strip"); strip.id = "media-focus-strip"; strip.setAttribute("aria-label", say("Select a featured title", "Choisir le titre mis en avant"));
  for (const item of media.rows) {
    const choice = button("", () => mediaSelectFeature(item), "media-focus-choice");
    choice.dataset.id = item.id; choice.setAttribute("aria-label", item.title); choice.setAttribute("aria-pressed", String(item.id === row.id));
    choice.ondblclick = () => guard(() => mediaStart([item.id]));
    choice.append(mediaArt(item), element("span", item.title)); strip.append(choice);
  }
  root.append(strip); strip.scrollLeft = scroll;
  if (focused) strip.querySelector(`[data-id="${CSS.escape(focused)}"]`)?.focus({preventScroll: true});
  // Horizon's Showcase keeps the chosen poster in view as the carousel grows it.
  if (mediaHorizon("showcase")) strip.querySelector('[aria-pressed="true"]')?.scrollIntoView({block: "nearest", inline: "center", behavior: "smooth"});
  // ...and fetches the next titles before the selection reaches the end.
  if (mediaHorizon("showcase") && media.next && !media.loadingMore && media.rows.findIndex(item => item.id === row.id) >= media.rows.length - 8) {
    media.loadingMore = true; guard(() => loadMedia(true)).finally(() => { media.loadingMore = false; });
  }
}
// "2 days ago", from a Unix time in seconds; empty when c411 gave no date.
function mediaAge(seconds) {
  if (!seconds) return "";
  const days = (seconds * 1000 - Date.now()) / 86400000, format = new Intl.RelativeTimeFormat(language === "fr" ? "fr" : "en", {numeric: "auto"});
  if (days > -1) return format.format(Math.round(days * 24), "hour");
  if (days > -30) return format.format(Math.round(days), "day");
  if (days > -365) return format.format(Math.round(days / 30.4), "month");
  return format.format(Math.round(days / 365), "year");
}
function mediaTrackerRelease(release) {
  const box = element("div", undefined, "media-tracker-release");
  const pill = element("span", String(release.score ?? "?"), `media-score score-${release.color || "green"}`);
  pill.title = "ReleaseScore";
  const size = release.size >= 1e9 ? `${(release.size / 1e9).toFixed(1)} ${say("GB", "Go")}` : `${Math.round(release.size / 1e6)} ${say("MB", "Mo")}`;
  box.append(pill, element("span", release.name, "media-tracker-name"), element("span", [size, say(`${release.seeders} seeders`, `${release.seeders} sources`), mediaAge(release.published_at)].filter(Boolean).join(" · "), "media-tracker-facts"));
  if (release.own_score !== undefined) box.append(element("span", say(`Your file scores ${release.own_score}`, `Votre fichier obtient ${release.own_score}`), "media-tracker-facts"));
  return box;
}
function mediaRenderContinue() {
  const root = $("media-continue-items"); root.replaceChildren();
  $("media-continue").hidden = media.kind !== "video" || !media.continueRows.length;
  for (const row of media.continueRows) {
    const choice = button("", () => row.series ? mediaStartInSeries(row.id) : mediaStart([row.id]), "media-resume-card"); choice.setAttribute("aria-label", `${say("Resume", "Reprendre")} ${row.title}`);
    const art = mediaArt(row); const progress = element("progress"); progress.max = row.duration || Math.max(row.position, 1); progress.value = row.position || 0;
    choice.append(art, progress, element("strong", row.title), element("span", mediaTime(row.position), "media-resume-position"));
    const card = element("div", undefined, "media-resume-item");
    const remove = button("×", async () => {
      remove.disabled = true;
      try {
        await api(`media/items/${encodeURIComponent(row.id)}/forget-progress`, {});
        await loadMedia();
      } finally { remove.disabled = false; }
    }, "media-resume-remove");
    remove.title = say("Remove from Continue watching", "Retirer de la reprise");
    remove.setAttribute("aria-label", remove.title);
    card.append(choice, remove); root.append(card);
  }
}
// The video home shows rows (genres, series…); each row's "See all" opens the grid with its filters.
/* What c411 has, asked for once the library's own shelves are on screen and appended when it
   arrives. They land after the library rather than in the middle of it: the order changes,
   and in exchange the library no longer waits on the tracker. A stale answer is dropped, as
   anywhere else here, by the request version. */
async function mediaTrackerShelves(version) {
  try {
    const extra = await api(`media/home?${mediaQuery({scope: {films: "films", series: "series", adult: "adult"}[media.view] || "home", include: "tracker", ...mediaChipQuery()})}`);
    if (version !== media.request || !extra.rows?.length) return;
    for (const row of extra.rows.flatMap(r => r.rows)) mediaItems.set(row.id, row);
    media.homeRows = [...media.homeRows, ...extra.rows.map(row => ({...row, chips: {...mediaChipQuery()}}))];
    const scroller = document.querySelector(".media-scroll"), savedScroll = window.scrollY, savedInner = scroller?.scrollTop;
    mediaRender();
    window.scrollTo(0, savedScroll);
    if (scroller) scroller.scrollTop = savedInner;
  } catch {
    /* The library is shown; what the tracker has is not worth an error over. */
  }
}

function mediaHomeActive() {
  if (exploreOn()) return false;
  if (media.kind === "video" && media.view === "tracker") return !media.films?.grid;
  return media.kind === "video" && ["recent", "films", "series", "adult"].includes(media.view) && !media.gridMode && (media.layout === "cinematic" || mediaHorizon("home")) && !$("media-search").value.trim()
    && ["genre", "year", "language", "availability"].every(key => !$(`media-${key}`).value);
}
const mediaRowTitle = row => row.key === "genre" ? row.title : row.key === "tracker" && row.chips?.anime && row.chips?.oav ? say("Anime OAV on the tracker", "OAV animés sur le tracker") : row.key === "tracker" && row.chips?.anime ? say("Anime on the tracker", "Animés sur le tracker") : row.key === "tracker" && row.chips?.oav ? say("OAV on the tracker", "OAV sur le tracker") : ({recent: say("Recently added", "Récemment ajoutés"), series: say("Series", "Séries"), oav: say("OAV", "OAV"), films: say("Films", "Films"), rated: say("Highly rated", "Les mieux notés"), unwatched: say("Not watched yet", "Pas encore vus"), tracker: say("On the tracker", "Sur le tracker"), "tracker-new": say("New on the tracker", "Nouveautés sur le tracker"), "tracker-shared": say("Most shared", "Les plus partagés"), upgrades: say("Better versions on the tracker", "Meilleures versions sur le tracker")})[row.key] || row.title;
const mediaRowKey = row => `${row.key}:${row.title}`;
// Horizon's Home shows one category at a time, chosen from its title.
const mediaHorizonRow = () => media.homeRows.find(row => mediaRowKey(row) === media.horizonRow) || media.homeRows[0];
function mediaRenderHome() {
  const root = $("media-home-rows"), active = mediaHomeActive() && media.homeRows.length > 0;
  root.hidden = !active; document.querySelector(".media-library-layout").hidden = active;
  $("view-media").dataset.home = String(active);
  const scroll = new Map([...root.querySelectorAll(".media-home-row")].map(section =>
    [section.dataset.shelf, section.querySelector(".media-row-track").scrollLeft]));
  const focus = root.contains(document.activeElement) ? document.activeElement.closest(".media-row-card") : null;
  const focusedShelf = focus?.closest(".media-home-row")?.dataset.shelf;
  root.replaceChildren();
  if (!active) return;
  const horizon = media.layout === "horizon";
  for (const row of horizon ? [mediaHorizonRow()] : media.homeRows) {
    const section = element("section", undefined, "media-home-row"), header = element("div", undefined, "media-home-row-header");
    const title = mediaRowTitle(row);
    section.setAttribute("aria-label", title);
    section.dataset.shelf = mediaRowKey(row);
    const track = element("div", undefined, "media-row-track");
    const step = direction => track.scrollBy({left: direction * Math.max(180, track.clientWidth - 180), behavior: "smooth"});
    track.addEventListener("wheel", event => mediaRowWheel(track, event), {passive: false});
    const back = button("‹", () => step(-1), "icon-button"), forward = button("›", () => step(1), "icon-button");
    back.setAttribute("aria-label", say("Scroll left", "Défiler à gauche")); forward.setAttribute("aria-label", say("Scroll right", "Défiler à droite"));
    const all = button(say("See all", "Voir tout"), () => guard(() => mediaSeeAll(row.filters)), "quiet media-see-all");
    all.dataset.total = String(row.total || row.rows.length);
    if (row.filters?.view?.startsWith("tracker-") && row.total) all.dataset.trackerGrid = "true";
    let heading = element("h2", title);
    if (horizon && media.homeRows.length > 1) {
      heading = document.createElement("select"); heading.className = "media-row-category"; heading.setAttribute("aria-label", say("Category", "Catégorie"));
      for (const other of media.homeRows) heading.append(new Option(mediaRowTitle(other), mediaRowKey(other)));
      heading.value = mediaRowKey(row);
      heading.onchange = () => {
        media.horizonRow = heading.value; mediaRenderHome();
        root.querySelector(".media-row-card")?.click(); // the category's first title
        root.querySelector(".media-row-category")?.focus();
      };
    }
    header.append(heading, element("span", row.state && row.state !== "ready" ? "" : say(`${row.total} titles`, `${row.total} titres`), "media-home-row-count"));
    if (row.filters?.tracker === "films") filmsRowActions(row, header);
    else if (!row.filters?.tracker || row.filters.view?.startsWith("tracker-")) header.append(all);
    header.append(back, forward);
    for (const item of row.rows) track.append(mediaRowCard(item, row, track));
    if (!row.rows.length && row.state) track.append(...mediaRowPlaceholder(row));
    section.append(header, track); root.append(section);
    track.scrollLeft = scroll.get(section.dataset.shelf) || 0;
    if (focus && focusedShelf === section.dataset.shelf) [...track.children].find(card => card.dataset.id === focus.dataset.id)?.focus({preventScroll: true});
    if (horizon && !track.scrollLeft) requestAnimationFrame(() => track.querySelector('[aria-pressed="true"]')?.scrollIntoView({block: "nearest", inline: "center"}));
  }
  if (media.view === "tracker") filmsLandingHead(root);
  // Rows can be drawn while the page is hidden; measure again whenever a row's size changes.
  mediaRowObserver ||= new ResizeObserver(mediaRowArrows);
  mediaRowObserver.disconnect();
  for (const track of root.querySelectorAll(".media-row-track")) mediaRowObserver.observe(track);
}
// A tracker row shows before its first answer: pulsing cards, or why it is empty.
function mediaRowPlaceholder(row) {
  if (row.state === "unavailable") {
    const why = {
      key: say("Add your c411 API key in Settings to list the tracker's releases.", "Ajoutez votre clé API c411 dans les paramètres pour lister les releases du tracker."),
      refused: say("c411 refused your API key. Check it in Settings.", "c411 a refusé votre clé API. Vérifiez-la dans les paramètres."),
      limit: say("c411 asked to wait; the tracker's releases will load on a later refresh.", "c411 demande d’attendre ; les releases du tracker se chargeront à une prochaine actualisation."),
      unreachable: say("c411 is not answering; the tracker's releases will load on a later refresh.", "c411 ne répond pas ; les releases du tracker se chargeront à une prochaine actualisation."),
    }[row.reason] || say("The tracker's releases are not available yet.", "Les releases du tracker ne sont pas encore disponibles.");
    const note = element("p", why, "media-row-note");
    return ["key", "refused"].includes(row.reason) ? [note, button(say("Open Settings", "Ouvrir les paramètres"), navigate, "quiet")] : [note];
  }
  if (row.state === "empty" && row.filters?.view === "tracker-available") return [element("p", say("No more films available on the tracker.", "Aucun autre film disponible sur le tracker."), "media-row-note")];
  if (row.state === "empty") return [element("p", say(`No release reaches ${row.threshold} with this ReleaseScore profile.`, `Aucune release n’atteint ${row.threshold} avec ce profil ReleaseScore.`), "media-row-note")];
  const note = element("p", row.key === "upgrades" ? say("Comparing your films with the Catalogue…", "Comparaison de vos films avec le Catalogue…") : say("Reading the tracker's latest releases…", "Lecture des dernières releases du tracker…"), "media-row-note");
  const cards = Array.from({length: 6}, () => { const card = element("div", undefined, "media-row-skeleton"); card.setAttribute("aria-hidden", "true"); return card; });
  return [note, ...cards];
}
function mediaRowCard(item, row, track) {
  const card = button("", () => {
    mediaSelectFeature(item);
    for (const other of $("media-home-rows").querySelectorAll(".media-row-card")) other.setAttribute("aria-pressed", String(other.dataset.id === item.id));
    if (media.layout === "horizon") {
      // Horizon's row is a carousel: the chosen poster comes to the middle, and the
      // rest of the category arrives before the end is reached.
      card.scrollIntoView({block: "nearest", inline: "center", behavior: "smooth"});
      if ([...track.children].indexOf(card) >= track.childElementCount - 8) guard(() => mediaRowMore(row, track));
    }
  }, "media-row-card");
  card.dataset.id = item.id;
  card.setAttribute("aria-label", item.title); card.setAttribute("aria-pressed", String(item.id === media.featureId));
  if (!item.tracker && !item.film && !item.tmdbOnly) card.ondblclick = () => guard(() => mediaStart([item.id]));
  const art = mediaArt(item); if (item.oav) art.append(element("span", "OAV", "media-oav-badge")); if (item.film) filmsBadge(item, art); else if (typeof mediaRequestBadge === "function") mediaRequestBadge(item, art);
  card.append(art, element("strong", item.title), element("span", item.series_card ? say(`${item.episode_count} episodes`, `${item.episode_count} épisodes`) : [item.year, item.rating ? `★ ${item.rating}` : ""].filter(Boolean).join(" · ")));
  return card;
}
async function mediaRowMore(row, track) {
  if (row.loading || row.rows.length >= row.total) return;
  row.loading = true;
  try {
    const {tracker, ...filters} = row.filters;
    const catalogue = tracker === "films" && !filters.view;
    const page = catalogue
      ? await filmsPage(filters, row.rows.length, 40)
      : await api(`media?${mediaQuery({kind: "video", ...filters, offset: row.rows.length, limit: 40})}`);
    const known = new Set(row.rows.map(item => item.id));
    for (const item of page.rows) {
      if (known.has(item.id)) continue;
      row.rows.push(item); mediaItems.set(item.id, item);
      if (track.isConnected) track.append(mediaRowCard(item, row, track));
    }
    if (!page.has_more) row.total = row.rows.length;
  } finally { row.loading = false; }
}
let mediaRowObserver = null, mediaPinnedObserver = null;
function mediaWatchLayout() {
  if (mediaPinnedObserver) return;
  // The top bar sits over the film: the title leaves room for it.
  mediaPinnedObserver = new ResizeObserver(() => {
    const style = document.documentElement.style;
    style.setProperty("--media-topbar-height", `${document.querySelector(".media-topbar").offsetHeight}px`);
    style.setProperty("--media-nav-height", `${document.querySelector(".media-browse-nav").offsetHeight}px`);
  });
  for (const node of [document.querySelector(".media-topbar"), document.querySelector(".media-browse-nav")]) mediaPinnedObserver.observe(node);
  addEventListener("wheel", mediaHorizonWheel, {passive: false});
}
// Horizon's Home and Showcase fill one screen, like a living-room interface: the wheel moves
// the selection along the posters, one title per step, instead of scrolling anything.
let mediaWheelTotal = 0;
function mediaHorizonWheel(event) {
  const home = mediaHorizon("home") && $("view-media").dataset.home === "true", showcase = mediaHorizon("showcase");
  if (media.kind !== "video" || !(home || showcase) || event.ctrlKey) return;
  if (event.target.closest?.("dialog, .media-options-panel, select, #media-episodes, #media-search")) return;
  const delta = (Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY) * (event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? 400 : 1);
  event.preventDefault();
  mediaWheelTotal += delta;
  if (Math.abs(mediaWheelTotal) < 50) return;
  const step = Math.sign(mediaWheelTotal); mediaWheelTotal = 0;
  const cards = [...document.querySelectorAll(home ? "#media-home-rows .media-row-card" : "#media-focus-strip .media-focus-choice")];
  const index = cards.findIndex(card => card.dataset.id === media.featureId);
  cards[Math.max(0, Math.min(cards.length - 1, index + step))]?.click();
}
// The wheel over a row only ever scrolls that row, even at its ends.
function mediaRowWheel(track, event) {
  if (media.layout === "horizon" || event.shiftKey || event.ctrlKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return;
  event.preventDefault();
  const delta = event.deltaY * (event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? track.clientWidth : 1);
  // Snapping would pull small wheel steps back to the same card; it returns once the wheel rests.
  track.style.scrollSnapType = "none";
  track.scrollLeft += delta;
  clearTimeout(track.wheelRest);
  track.wheelRest = setTimeout(() => { track.style.scrollSnapType = ""; }, 250);
}
function mediaRowArrows() {
  // The arrows appear only when a row is wider than the page.
  for (const section of document.querySelectorAll(".media-home-row")) {
    const track = section.querySelector(".media-row-track"), overflow = track.scrollWidth > track.clientWidth + 2;
    for (const arrow of section.querySelectorAll(".media-home-row-header .icon-button")) arrow.hidden = !overflow;
    const all = section.querySelector(".media-see-all");
    if (all) all.hidden = !all.dataset.trackerGrid && !overflow && Number(all.dataset.total) <= track.querySelectorAll(".media-row-card").length;
  }
}
async function mediaSeeAll(filters) {
  media.homeReturn = {view: media.view, filters: Object.fromEntries(["genre", "year", "language", "availability"].map(key => [key, $(`media-${key}`).value]))};
  media.homeReturn.tracker = filters.tracker && filters.view;
  const genre = $("media-genre");
  if (filters.genre) {
    if (![...genre.options].some(option => option.value === filters.genre)) mediaOption(genre, filters.genre, filters.genre);
    genre.value = filters.genre;
  }
  // The grid stays until a browse tab is chosen again.
  media.gridMode = true;
  media.view = filters.adult ? "adult" : (filters.tracker ? "all" : filters.view || "all"); $("media-view").value = media.view;
  await loadMedia();
  window.scrollTo({top: 0}); document.querySelector(".media-scroll").scrollTop = 0;
}
// The two chips at the top of Films and Séries. "Animés" is Japanese animation (Western animation stays
// in the list, reachable by the Animation genre); "OAV" keeps only the OAV and specials. They apply to the list,
// its rows and the "Sur le tracker" row alike.
media.chips = {anime: false, oav: false};
const mediaChipView = () => media.kind === "video" && ["films", "series"].includes(media.view);
const mediaChipQuery = () => mediaChipView() ? {...(media.chips.anime ? {anime: true} : {}), ...(media.chips.oav ? {oav: true} : {})} : {};
function mediaRenderChips() {
  let bar = $("media-chips");
  if (!bar) { bar = element("div", undefined, "media-chips"); bar.id = "media-chips"; $("media-status").before(bar); }
  if (media.kind === "music") return musicChips(bar);
  bar.hidden = !mediaChipView();
  if (bar.hidden) return;
  bar.replaceChildren();
  bar.setAttribute("role", "group"); bar.setAttribute("aria-label", say("Filters", "Filtres"));
  for (const [key, label] of [["anime", say("Anime", "Animés")], ["oav", "OAV"]]) {
    const chip = button(label, async () => { media.chips[key] = !media.chips[key]; media.gridMode = false; media.homeReturn = null; await loadMedia(); }, "media-chip");
    chip.setAttribute("aria-pressed", String(media.chips[key]));
    bar.append(chip);
  }
  bar.append(mediaTip("Animés: Japanese animation. Western animation (The Simpsons…) stays in the list: use the Animation genre. OAV: only the OAV and special episodes. The Sur le tracker row follows the chips.", "Animés : l’animation japonaise. L’animation occidentale (Les Simpson…) reste dans la liste : utilisez le genre Animation. OAV : seulement les OAV et les épisodes spéciaux. La rangée Sur le tracker suit les filtres."));
}
function mediaRender(opening = false) {
  if (typeof watchRender === "function") watchRender();
  $("view-media").dataset.kind = media.kind; $("view-media").dataset.layout = media.layout; $("view-media").dataset.horizon = mediaHorizonScreen(); mediaWatchLayout();
  $("media-layout-switch").value = media.layout; // the saved layout, also when the view loads
  $("media-horizon-control").hidden = media.layout !== "horizon"; $("media-horizon-switch").value = media.horizon;
  // Horizon is a cinema skin: dark whatever the app's theme, like Kodi's.
  document.documentElement.dataset.theme = media.layout === "horizon" ? "dark" : environment.theme || "dark";
  $("view-media").dataset.musicView = media.view; $("view-media").dataset.explore = String(exploreOn() || musicOn());
  $("view-media").dataset.empty = String(media.rows.length === 0);
  for (const item of document.querySelectorAll("[data-media-view]")) { item.classList.toggle("active", item.dataset.mediaView === media.view); item.setAttribute("aria-current", item.dataset.mediaView === media.view ? "page" : "false"); }
  for (const item of document.querySelectorAll("[data-media-music-view]")) { item.classList.toggle("active", item.dataset.mediaMusicView === media.view); item.setAttribute("aria-current", item.dataset.mediaMusicView === media.view ? "page" : "false"); if (item.dataset.mediaMusicView === "check") item.hidden = media.view !== "check" && !item.querySelector(".music-count"); }
  mediaRenderChips();
  mediaRenderFeature(opening); mediaRenderContinue(); mediaRenderHome();
  // Without a featured title, the episodes of the one selected on the page before are not shown.
  if (!opening || !media.selected?.series) mediaRenderEpisodes($("media-feature").hidden ? null : media.selected).catch(() => {});
  else $("media-episodes").hidden = true;
  $("media-shelf-title").textContent = media.kind === "music" ? ({albums: say("Albums", "Albums"), artists: say("Artists", "Artistes"), tracks: say("Tracks", "Pistes"), check: say("Albums to check", "Albums à vérifier")})[media.view] : ({recent: say("Recently added", "Récemment ajoutés"), continue: say("Continue watching", "Reprendre la lecture"), films: say("Films", "Films"), series: say("Series", "Séries"), adult: "XXX"})[media.view] || say("Your videos", "Vos vidéos");
  $("media-shelf-count").textContent = say("From your Library Folders", "Dans vos dossiers de bibliothèque");
  if (media.gridMode && media.homeReturn?.tracker) {
    $("media-shelf-title").textContent = mediaRowTitle({key: media.homeReturn.tracker === "tracker-upgrades" ? "upgrades" : "tracker"});
    $("media-shelf-count").textContent = "";
  }
  filmsShelf();
  $("media-home-back")?.remove();
  if (media.kind === "video" && media.gridMode && media.homeReturn) {
    const back = button(say("Back to rows", "Retour aux rangées"), () => guard(async () => {
      const previous = media.homeReturn;
      media.gridMode = false; media.view = previous.view;
      for (const [key, value] of Object.entries(previous.filters)) $(`media-${key}`).value = value;
      $("media-view").value = media.view;
      await loadMedia();
    }), "media-see-all");
    back.id = "media-home-back"; $("media-shelf-count").after(back);
  }
  const root = $("media-results");
  if (exploreOn()) { if (!explore.page.isConnected) root.replaceChildren(explore.page); musicNav(); return; }
  if (musicOn()) return musicPage(root);
  root.replaceChildren();
  if (!media.rows.length && media.gridMode && media.homeReturn?.tracker) {
    root.append(element("p", say("No matching tracker films.", "Aucun film du tracker ne correspond."), "media-empty"));
    return;
  }
  if (!media.rows.length && media.view === "tracker") { root.append(element("p", say("No film on the tracker yet. The list fills in as the Catalogue is read and the films are identified.", "Aucun film sur le tracker pour l’instant. La liste se remplit à mesure que le Catalogue est lu et que les films sont identifiés."), "media-empty")); return; }
  if (media.view === "check") return;
  if (!media.rows.length) { root.append(element("p", say("No media found. Add a Library Folder in Library options, then refresh the inventory.", "Aucun média trouvé. Ajoutez un dossier dans les options de bibliothèque, puis actualisez les médias."), "media-empty")); root.append(button(say("Add Library Folder", "Ajouter un dossier de bibliothèque"), () => navigate("setup"))); return; }
  if (media.kind === "music" && media.view === "tracks") { mediaRenderTracks(root); return; }
  const groups = new Map();
  for (const row of media.rows) {
    const key = media.kind === "music" && media.view === "albums" ? row.album_id || row.id : media.kind === "music" && media.view === "artists" ? row.artist || say("Unknown artist", "Artiste inconnu") : media.kind === "video" ? row.content_id || row.id : row.id;
    if (!groups.has(key)) groups.set(key, []); groups.get(key).push(row);
  }
  for (const rows of groups.values()) root.append(mediaCard(rows));
}
// One card of the grid: also what the tracker films' live merge draws in place of a plain one.
function mediaCard(rows) {
  const row = rows[0], card = element("article", undefined, `media-card ${media.kind === "music" ? "media-music-card" : "media-video-card"}`);
  const title = media.kind === "music" && media.view === "albums" ? row.album || say("Unknown album", "Album inconnu") : media.kind === "music" && media.view === "artists" ? row.artist || say("Unknown artist", "Artiste inconnu") : row.title;
  // A series card unfolds its episodes; any other card opens its details.
  const wall = media.kind === "video" && mediaHorizon("wall");
  // A video's poster shows it in the banner above, as in the rows; Détails keeps the full sheet.
  const banner = () => { mediaSelectFeature(row); $("media-feature").scrollIntoView({block: "nearest", behavior: "smooth"}); };
  const artwork = button("", () => wall ? mediaSelectFeature(row) : row.film ? filmsShow(row) : row.series_card || media.kind === "video" ? banner() : mediaDetails(row.id), "media-poster-button"); artwork.setAttribute("aria-label", wall ? title : `${say("Details", "Détails")}: ${title}`);
  if (media.kind === "video") artwork.dataset.id = row.id;
  if (wall) { artwork.setAttribute("aria-pressed", String(row.id === media.featureId)); artwork.ondblclick = row.tracker || row.film ? banner : () => guard(() => mediaDetails(row.id)); }
  if (media.kind === "music" && media.view === "artists") {
    const initials = title.split(/\s+/).slice(0, 2).map(part => [...part][0]).join("");
    const portrait = element("div", undefined, "media-artist-art"); portrait.append(element("span", initials)); artwork.append(portrait); card.classList.add("media-artist-card");
  } else artwork.append(mediaArt({...row, title}));
  const badge = element("span", row.available === false ? row.availability === "unfinished" ? say("Downloading", "Téléchargement") : say("Unavailable", "Indisponible") : say("Available", "Disponible"), "media-poster-badge");
  if (media.kind === "video" || row.available === false) artwork.append(badge);
  if (row.oav) artwork.append(element("span", "OAV", "media-oav-badge"));
  card.append(artwork, element("h3", title));
  card.append(element("p", media.kind === "music" && media.view === "artists" ? say("Artist", "Artiste") : row.series_card ? say(`${row.episode_count} episodes`, `${row.episode_count} épisodes`) : [row.artist, row.year, row.genre].filter(Boolean).join(" · "), "media-card-meta"));
  if (media.kind === "music" && row.track_count) card.append(musicTrackCount(row));
  if (row.identity_source === "filename") card.append(element("p", say("Filename metadata", "Métadonnées du nom de fichier"), "media-card-source"));
  if (row.series || row.episode) card.append(element("p", `${row.series || "Episode"} ${row.season ? `S${row.season}` : ""}${row.episode ? ` E${row.episode}` : ""}`, "media-card-meta"));
  const actions = element("div", undefined, "media-card-actions");
  const play = mediaCanPreview(row) ? mediaPreviewAction(row) : button(say("Play", "Lire"), () => mediaStart(mediaGroupIds(rows))); play.disabled = row.available === false && !mediaCanPreview(row);
  actions.append(play, button(say("Details", "Détails"), () => mediaDetails(row.id)));
  if (media.kind === "music") actions.append(button(say("Add to queue", "Ajouter à la file"), async () => mediaEnqueue(await mediaGroupIds(rows))));
  if (row.tracker && !row.film) actions.replaceChildren(button(say("Details", "Détails"), banner));
  if (row.film) { filmsDecorate(row, artwork, actions); card.dataset.id = row.id; }
  card.append(actions); return card;
}
function mediaRenderTracks(root) {
  const heading = element("div", undefined, "media-track-heading");
  for (const label of [say("Play", "Lire"), say("Title / artist", "Titre / artiste"), say("Album", "Album"), say("Duration", "Durée"), say("Actions", "Actions")]) heading.append(element("span", label));
  root.append(heading);
  for (const row of media.rows) {
    const item = element("article", undefined, "media-track-row");
    const play = button("▶", () => mediaStart([row.id]), "media-track-play"); play.setAttribute("aria-label", `${say("Play", "Lire")} ${row.title}`); play.disabled = row.available === false;
    const title = element("div", undefined, "media-track-title"), copy = element("div");
    const details = button(row.title, () => mediaDetails(row.id), "media-track-name");
    copy.append(details, element("span", row.artist || say("Unknown artist", "Artiste inconnu")));
    title.append(mediaArt(row), copy);
    const actions = element("div", undefined, "media-track-actions");
    actions.append(button(say("Add to queue", "Ajouter à la file"), () => mediaEnqueue([row.id])));
    if (row.available === false) copy.append(element("span", row.reason || say("Unavailable", "Indisponible"), "media-error"));
    item.append(play, title, element("span", row.album || say("Unknown album", "Album inconnu"), "media-track-album"), element("span", row.duration > 0 ? row.duration < 1 ? "<0:01" : mediaTime(row.duration) : "—", "media-track-duration"), actions); root.append(item);
  }
}
async function mediaTrackGroup(row, view) {
  if (view === "albums" && !row.album_id) return [row];
  const found = []; let offset = 0;
  do {
    const page = await api(`media?${mediaQuery({kind: "music", view: "tracks", offset, limit: 200, ...(view === "albums" ? {album_id: row.album_id} : {artist: row.artist || ""})})}`);
    for (const item of page.rows) mediaItems.set(item.id, item);
    found.push(...page.rows.filter(item => view === "albums" ? item.album_id === row.album_id : item.artist === row.artist));
    offset = page.has_more ? page.next_offset : null;
  } while (offset !== null);
  return found;
}
async function mediaGroupIds(rows) {
  if (media.kind !== "music" || media.view === "tracks") return rows.map(item => item.id);
  return (await mediaTrackGroup(rows[0], media.view)).map(item => item.id);
}
// What follows an episode: the series' playable episodes in order, from the one chosen.
// Unavailable and preview-only files are left out; the server already limits the list to what this viewer may see.
function mediaEpisodeQueue(episodes, id, chosen) {
  const playable = episodes.filter(e => e.id === id || (e.available !== false && !mediaCanPreview(e)));
  let index = playable.findIndex(e => e.id === id);
  const ids = playable.map(e => e.id);
  // Another copy of an episode the list shows once: it takes that episode's place.
  if (index < 0 && chosen && chosen.episode !== null && chosen.episode !== undefined) {
    index = playable.findIndex(e => e.season === chosen.season && e.episode === chosen.episode);
    if (index >= 0) ids[index] = id;
  }
  return index < 0 ? {ids: [id], index: 0} : {ids, index};
}
function mediaStartQueue(episodes, id, chosen) { const queue = mediaEpisodeQueue(episodes, id, chosen); return mediaStart(queue.ids, queue.index); }
async function mediaStartInSeries(id, seriesId = id) {
  const detail = await api(`media/items/${encodeURIComponent(seriesId)}?${mediaQuery({indexed: true})}`);
  const episodes = [...(detail.episodes || [])];
  for (let next = detail.episodes_next_offset, more = detail.episodes_has_more; more;) {
    const page = await api(`media/items/${encodeURIComponent(seriesId)}?${mediaQuery({indexed: true, episodes_offset: next, limit: 200})}`);
    episodes.push(...(page.episodes || [])); next = page.episodes_next_offset; more = page.episodes_has_more && (page.episodes || []).length > 0;
  }
  const chosen = episodes.some(e => e.id === id) ? undefined : await api(`media/items/${encodeURIComponent(id)}?${mediaQuery({})}`).catch(() => undefined);
  return mediaStartQueue(episodes, id, chosen);
}
async function mediaDetails(id) {
  const row = await api(`media/items/${encodeURIComponent(id)}?${mediaQuery({})}`); media.selected = row;
  if(typeof mediaSelectionChanged === "function")mediaSelectionChanged(row);
  const root = $("media-details"); root.replaceChildren(); root.hidden = false;
  root.append(mediaArt(row, "media-detail-art"));
  if (!root.open) root.showModal();
  root.append(button(say("Close details", "Fermer les détails"), () => { root.close(); }), element("h2", row.title));
  root.append(element("p", row.description || say("No local synopsis available.", "Aucun synopsis local disponible.")));
  if (row.identity_source) root.append(element("p", say(`Metadata: ${row.identity_source}`, `Métadonnées : ${row.identity_source}`), "muted"));
  if (row.release) root.append(element("p", say(`Release: ${row.release}`, `Version : ${row.release}`), "muted"));
  if (row.kind === "video") {
    const subtitles = element("section", undefined, "media-subtitle-availability");
    subtitles.append(element("h3", say("External subtitle files", "Fichiers de sous-titres externes")));
    if (row.subtitles?.length) {
      const list = element("ul");
      for (const subtitle of row.subtitles) list.append(element("li", subtitle.label || subtitle.language || say("Unknown language", "Langue inconnue")));
      subtitles.append(list);
    } else subtitles.append(element("p", say("No external subtitle files are known for this release.", "Aucun fichier de sous-titres externe n’est connu pour cette version.")));
    if (row.embedded_subtitles?.length) {
      subtitles.append(element("h3", say("Embedded subtitle tracks", "Pistes de sous-titres intégrées")));
      const embedded = element("ul");
      for (const track of row.embedded_subtitles) embedded.append(element("li", [track.label || track.language || say("Unknown language", "Langue inconnue"), track.format].filter(Boolean).join(" · ")));
      subtitles.append(embedded, element("p", say("These embedded tracks are file metadata. They may not appear in this browser’s subtitle controls. Use an external player for tracks the browser does not expose.", "Ces pistes intégrées sont des métadonnées du fichier. Elles peuvent ne pas apparaître dans les commandes de sous-titres de ce navigateur. Utilisez un lecteur externe pour les pistes non proposées.")));
    } else subtitles.append(element("p", say("Embedded subtitle tracks may also be available during playback, depending on the file and player.", "Des pistes de sous-titres intégrées peuvent aussi être disponibles pendant la lecture, selon le fichier et le lecteur.")));
    root.append(subtitles);
    if (state.setup?.owner) await mediaSubtitleTools(root, id);
    if (row.language) root.append(element("p", say(`Audio languages from file metadata: ${row.language}. Playback support depends on the selected player.`, `Langues audio d’après les métadonnées du fichier : ${row.language}. La prise en charge dépend du lecteur choisi.`)));
    if (row.available !== false && !(typeof environment !== "undefined" && environment.mode === "desktop")) {
      const external = element("a", say("Open / download the original for an external player", "Ouvrir / télécharger l’original pour un lecteur externe"));
      external.href = typeof mediaExternalURL === "function" ? mediaExternalURL(id) : `api/media/items/${encodeURIComponent(id)}/stream?${mediaQuery({})}`; external.target = "_blank"; external.rel = "noopener"; external.download = ""; root.append(external);
    }
  }
  if (mediaCanPreview(row)) {
    root.append(element("p", say("Preview is optional. Only a verified downloaded prefix from a sequential qBittorrent single-file download can play. Some formats require the missing end of the file.", "L’aperçu est facultatif. Seul le début vérifié d’un téléchargement séquentiel qBittorrent à fichier unique peut être lu. Certains formats exigent la fin du fichier."), "muted"));
    root.append(button(say("Preview downloaded portion", "Prévisualiser la partie téléchargée"), () => { root.close(); return mediaPreview(id); }));
  }
  if (row.kind === "video" && row.available !== false) root.append(button(say("Play", "Lire"), () => { root.close(); return row.series ? mediaStartInSeries(id) : mediaStart([id]); }, "media-primary"));
  if (row.kind === "video") root.append(button(row.watched ? say("Mark unwatched", "Marquer comme non vu") : say("Mark watched", "Marquer comme vu"), async () => { await api(`media/items/${encodeURIComponent(id)}/watched`, {client_id: mediaClient(), watched: !row.watched}); await mediaDetails(id); await loadMedia(); }));
  for (const [key, label] of [["releases", say("Releases", "Versions")], ["episodes", say("Episodes", "Épisodes")]]) {
    if (!row[key]?.length) continue;
    const group = element("section"), list = element("div", undefined, "media-detail-choices");
    group.append(element("h3", label), list); root.append(group);
    const append = items => {
      for (const item of items) {
        const preview = mediaCanPreview(item), title = item.release || item.title;
        const choice = button(preview ? `${say("Preview", "Prévisualiser")}: ${title}` : title, () => { root.close(); return preview ? mediaPreview(item.id) : key === "episodes" && row.series ? mediaStartInSeries(item.id, id) : mediaStart([item.id]); });
        choice.disabled = item.available === false && !preview; choice.title = item.reason || ""; list.append(choice);
      }
    };
    append(row[key]);
    let next = row[`${key}_next_offset`];
    const more = button(key === "episodes" ? say("More episodes", "Plus d’épisodes") : say("More releases", "Plus de versions"), async () => {
      more.disabled = true;
      try {
        const page = await api(`media/items/${encodeURIComponent(id)}?${mediaQuery({[`${key}_offset`]: next, limit: 200})}`);
        if (media.selected?.id !== id || !group.isConnected || !root.open) return;
        append(page[key] || []); next = page[`${key}_next_offset`]; more.hidden = !page[`${key}_has_more`];
      } finally { more.disabled = false; }
    });
    more.hidden = !row[`${key}_has_more`]; group.append(more);
  }
  if (row.kind === "music") {
    const artistView = media.view === "artists";
    const tracks = await mediaTrackGroup(row, artistView ? "artists" : "albums");
    if (media.selected?.id !== id || !root.open) return;
    const ids = tracks.map(item => item.id);
    root.append(element("h3", artistView ? row.artist || say("Unknown artist", "Artiste inconnu") : row.album || say("Track", "Piste")), button(artistView ? say("Play artist", "Lire cet artiste") : say("Play album", "Lire cet album"), () => { root.close(); return mediaStart(ids); }), button(say("Add to queue", "Ajouter à la file"), () => mediaEnqueue(ids)));
    const list = element("ol");
    tracks.forEach((item, index) => { const entry = element("li"); entry.append(button(`${item.title}${artistView ? ` · ${item.album || say("Unknown album", "Album inconnu")}` : ""}`, () => { root.close(); return mediaStart(ids, index); }), element("span", item.duration > 0 ? ` ${mediaTime(item.duration)}` : say(" Duration unknown", " Durée inconnue"), "muted")); list.append(entry); });
    root.append(list);
    if (!artistView) await musicTracklist(root, list, row, ids);
  }
}
// Horizon follows the focus, as with a remote: a poster reached with the keyboard becomes the featured title.
let mediaFocusTimer;
document.addEventListener("focusin", event => {
  const card = event.target.closest?.(".media-row-card[data-id], .media-focus-choice[data-id], .media-poster-button[data-id]");
  if (media.layout !== "horizon" || !card || card.dataset.id === media.featureId || !card.matches(":focus-visible")) return;
  clearTimeout(mediaFocusTimer);
  mediaFocusTimer = setTimeout(() => {
    const row = mediaItems.get(card.dataset.id);
    if (row && document.activeElement === card) mediaSelectFeature(row);
  }, 180);
});
// Horizon's clock, as on a living-room screen.
function mediaClock() {
  const clock = $("media-clock"); if (!clock) return;
  const now = new Date();
  clock.textContent = now.toLocaleTimeString(language === "fr" ? "fr-FR" : "en-GB", {hour: "2-digit", minute: "2-digit"});
  clock.dateTime = now.toISOString();
}
mediaClock(); setInterval(mediaClock, 15000);

// The Owner's subtitle tools of an item. « Pistes intégrées » lists the tracks inside the
// video with « Extraire en .srt » for a text one; « Chercher des sous-titres » asks the providers on demand.
const mediaTip = (en, french) => { const holder = element("span"); holder.innerHTML = TLInfo.html(say(en, french), say("More info", "Plus d’infos")); return holder; };
const mediaLanguageName = code => ({fr: "Français", en: "Anglais", es: "Espagnol", de: "Allemand", it: "Italien", ja: "Japonais"})[code] || code || say("Unknown language", "Langue inconnue");
async function mediaSubtitleTools(root, id) {
  const box = element("section", undefined, "media-sub-tools"), client = encodeURIComponent(mediaClient());
  const head = element("h3", say("Embedded tracks", "Pistes intégrées"));
  head.append(mediaTip("The .srt file is written beside the video. The video is not modified and the .srt is not added to the torrent. An existing file is never overwritten: the next one is called Name.fr.2.srt.", "Le fichier .srt est écrit à côté de la vidéo. La vidéo n’est pas modifiée et le .srt n’est pas ajouté au torrent. Un fichier existant n’est jamais écrasé : le suivant s’appelle Nom.fr.2.srt."));
  const list = element("div"), result = element("p", undefined, "media-sub-result"); result.hidden = true;
  const draw = async () => {
    const {tracks} = await api(`media/items/${encodeURIComponent(id)}/embedded-subtitles?client_id=${client}`);
    list.replaceChildren();
    if (!tracks.length) list.append(element("p", say("No subtitle track inside this video.", "Aucune piste de sous-titres dans cette vidéo."), "muted"));
    for (const track of tracks) {
      const line = element("div", undefined, `media-sub-track ${track.extractable ? "" : "image"}`);
      line.append(element("span", `${mediaLanguageName(track.language)}${track.language ? ` (${track.language})` : ""} · ${track.format}`, "grow"));
      if (track.forced) line.append(element("span", say("forced", "forcé"), "media-sub-tag"));
      if (track.sdh) line.append(element("span", "SDH", "media-sub-tag"));
      if (track.extractable) line.append(button(say("Extract as .srt", "Extraire en .srt"), () => guard(async () => {
        const done = await api(`media/items/${encodeURIComponent(id)}/embedded-subtitles/${track.number}/extract`, {client_id: mediaClient()});
        result.hidden = false; result.textContent = say(`Written: ${done.path}`, `Écrit : ${done.path}`); await draw();
      })));
      else line.append(element("small", say("Image (PGS/VobSub): cannot be extracted", "Image (PGS/VobSub) : non extractible"), "muted"));
      list.append(line);
    }
  };
  try { await draw(); } catch (error) { list.append(element("p", error.message, "muted")); }
  const find = element("div", undefined, "media-sub-search"), output = element("div"), search = button(say("Search for subtitles", "Chercher des sous-titres"), () => guard(async () => {
    search.disabled = true; output.replaceChildren(element("p", say("Searching…", "Recherche…"), "muted"));
    try {
      const found = await api(`media/items/${encodeURIComponent(id)}/subtitles/search`, {client_id: mediaClient()});
      const lines = element("div", undefined, "media-sub-result");
      for (const added of found.added) lines.append(element("span", `${say("Added", "Ajouté")} : ${mediaLanguageName(added.language)} · ${added.provider}${added.hash_match ? say(" · by file fingerprint", " · par empreinte du fichier") : ""} (${added.file})`));
      if (found.missing.length) lines.append(element("span", `${say("Missing", "Manquant")} : ${found.missing.map(mediaLanguageName).join(", ")}`));
      for (const failure of found.errors) lines.append(element("span", `${failure.provider || "—"} : ${failure.message}`, "bad"));
      const quotas = element("div", undefined, "media-sub-quota");
      for (const provider of found.providers.filter(p => p.configured)) {
        const parts = [provider.label];
        if (provider.quota_remaining != null) parts.push(say(`Downloads left: ${provider.quota_remaining} of ${provider.quota_allowed}, reset on ${isNaN(Date.parse(provider.quota_reset)) ? provider.quota_reset : new Date(provider.quota_reset).toLocaleDateString("en-GB", {day: "numeric", month: "long"})}`, `Téléchargements restants : ${provider.quota_remaining} sur ${provider.quota_allowed}, remise à zéro le ${isNaN(Date.parse(provider.quota_reset)) ? provider.quota_reset : new Date(provider.quota_reset).toLocaleDateString("fr-FR", {day: "numeric", month: "long"})}`));
        if (provider.rate_limited_for) parts.push(say(`Rate limit: wait ${provider.rate_limited_for} s`, `Limite de débit : attendre ${provider.rate_limited_for} s`));
        quotas.append(element("div", parts.join(" · ")));
      }
      output.replaceChildren(lines, quotas);
    } catch (error) { output.replaceChildren(element("p", error.message, "media-sub-result")); }
    finally { search.disabled = false; }
  }));
  find.append(search, " ", mediaTip("Subtitles are searched first by the file’s fingerprint, then by TMDb number and episode. Your key stays in the server’s credentials.", "Les sous-titres sont cherchés d’abord par empreinte du fichier, puis par numéro TMDb et épisode. Ta clé reste dans les identifiants du serveur."), output);
  box.append(head, list, result, find); root.append(box);
}
