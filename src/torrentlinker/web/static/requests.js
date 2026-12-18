"use strict";
const requestReview = {rows: [], selected: "", query: "", member: "", history: false, margin: {}, members: [], picks: new Map(), wishResults: new Map(), generation: 0, client: "", storage: null, destination: "", destinationId: "", storageKey: "", storageVersion: 0, updateImpact: null, checks: new Map(), changing: "", follow: new Map(), leftover: "wait", focus: null, landed: ""};
function requestNode(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function requestBytes(value) { return value == null ? say("Unavailable", "Indisponible") : (value / (value >= 2 ** 40 ? 2 ** 40 : 2 ** 30)).toLocaleString(say("en","fr"),{minimumFractionDigits:3,maximumFractionDigits:3}) + (value >= 2 ** 40 ? say(" TiB"," To") : say(" GiB"," Go")); }
function requestState(value) {
  return ({complete: say("Complete", "Terminé"), pending: say("Pending", "En attente"), accepted: say("Sending", "Envoi"),
    handled: say("Handled", "Traité"), sent: say("Sent", "Envoyée"), downloading: say("Downloading", "Téléchargement"),
    available: say("Available", "Disponible"), refused: say("Refused", "Refusée"),
    send_failed: say("Waiting to send", "En attente d’envoi"), cancelled: say("Cancelled", "Annulée"),
    expired: say("Expired", "Expirée")})[value] || value;
}
// Sizes on Demandes: no forced decimals, one below 100, none from 100 (the approved design).
function requestGio(value, unit = true) {
  if (!Number.isFinite(value)) return say("Unavailable", "Indisponible");
  const large = Math.abs(value) >= 2 ** 40, scaled = value / (large ? 2 ** 40 : 2 ** 30);
  const text = scaled.toLocaleString(say("en", "fr"), {maximumFractionDigits: Math.abs(scaled) >= 100 ? 0 : 1});
  return unit ? text + (large ? say(" TiB", " Tio") : say(" GiB", " Gio")) : text;
}
const requestClient = () => state.clientId && state.clientId !== "all" ? state.clientId : state.setup?.default_client_id || "default";
const requestOpen = row => ["pending", "send_failed", "accepted"].includes(row.state);
const requestButton = (text, callback, cls) => {
  const button = requestNode("button", text, cls);
  button.type = "button";
  button.onclick = callback;
  return button;
};
function requestCover(row) {
  const src = row.artwork_url || row.catalogue?.artwork_url || (row.infohash && `api/requests/artwork/${encodeURIComponent(row.infohash)}`);
  if (!src) return null;
  const url = new URL(src.replace(/^\/api\//, "api/"), document.baseURI);
  if (url.origin !== location.origin) return null;
  const img = requestNode("img", undefined, "request-cover");
  img.alt = ""; img.loading = "lazy"; img.src = url.href; img.onerror = () => img.remove();
  return img;
}
function requestRemaining(limit, used, format) {
  if (limit === null) return say("Unlimited", "Illimité");
  if (!Number.isFinite(limit) || !Number.isFinite(used)) return say("Unknown", "Inconnu");
  return format(Math.max(0, limit - used));
}
// One state per Member, so the card never reads "Unlimited requests left".
function requestQuotaState(m) {
  const known = (limit, used) => limit === null || (Number.isFinite(limit) && Number.isFinite(used));
  if (!known(m.bytes_limit, m.bytes_used) || !known(m.count_limit, m.count_used)) return "unknown";
  if (m.bytes_limit === null && m.count_limit === null) return "unlimited";
  const spent = (limit, used) => limit !== null && used >= limit;
  return spent(m.bytes_limit, m.bytes_used) || spent(m.count_limit, m.count_used) ? "exhausted" : "limited";
}
function requestQuotaText(m, quota) {
  const left = (limit, used, format) => limit === null ? null : `${requestRemaining(limit, used, format)} / ${format(limit)}`;
  const big = Number.isFinite(m.bytes_limit) && m.bytes_limit >= 2 ** 40, scale = big ? 2 ** 40 : 2 ** 30;
  const number = v => (v / scale).toLocaleString(say("en", "fr"), {maximumFractionDigits: Math.abs(v / scale) >= 100 ? 0 : 1});
  const bytes = left(m.bytes_limit, m.bytes_used, number), count = left(m.count_limit, m.count_used, String);
  const unit = big ? say(" TiB", " Tio") : say(" GiB", " Gio");
  const state = {
    unlimited: say("Unlimited quota", "Quota illimité"), unknown: say("Quota unknown", "Quota inconnu"),
    exhausted: say("Quota exhausted", "Quota épuisé"),
  }[quota];
  const remaining = quota === "unknown" ? [] : [
    bytes && `${bytes}${unit} ${say("left", "restants")}`,
    count && `${count} ${say("requests left", "demandes restantes")}`,
  ];
  return [state, ...remaining, `${m.pending} ${say("pending", "en attente")}`].filter(Boolean).join(" · ");
}
function requestMembers() {
  const group = requestNode("div", undefined, "request-members");
  const select = id => { requestReview.member = id; renderRequests(); };
  const all = requestButton(say("All members", "Tous les membres"), () => select(""));
  all.setAttribute("aria-pressed", String(!requestReview.member)); group.append(all);
  for (const m of requestReview.members) {
    const card = requestButton(undefined, () => select(m.id), "request-member");
    card.setAttribute("aria-pressed", String(requestReview.member === m.id));
    const avatar = requestNode("span", m.name.trim().slice(0, 1).toLocaleUpperCase(), "pf-avatar");
    avatar.setAttribute("aria-hidden", "true");
    const text = requestNode("span");
    const state = requestQuotaState(m);
    text.append(requestNode("strong", m.name), requestNode("small", requestQuotaText(m, state)));
    const quota = requestNode("span", ({unlimited: "∞", unknown: "?"})[state] || "", "request-ring");
    const left = m.bytes_limit === null ? Number(state !== "exhausted") : m.bytes_limit > 0 ? Math.max(0, Math.min(1, 1 - m.bytes_used / m.bytes_limit)) : 0;
    quota.style.setProperty("--remaining", (100 * left) + "%");
    quota.classList.add(state);
    quota.setAttribute("aria-hidden", "true");
    card.append(avatar, text, quota); group.append(card);
  }
  return group;
}
async function loadRequests() {
  const generation = ++requestReview.generation, client = requestClient();
  if (client !== requestReview.client) { requestReview.destination = ""; requestReview.destinationId = ""; }
  if (!requestReview.rows.length) {
    const loading = requestNode("p", say("Searching Indexers…", "Recherche sur les Indexers…"), "request-searching");
    loading.setAttribute("role", "status");
    $("view-requests").replaceChildren(loading);
  }
  const [result, follows] = await Promise.all([
    api("requests/review?" + new URLSearchParams({client_id: client})), api("member-follows/review")
  ]);
  if (generation !== requestReview.generation || client !== requestClient()) return;
  requestReview.follows = follows;
  requestReview.queue = result.queue || []; requestReview.rows = result.requests; requestReview.members = result.members;
  requestReview.margin = result.margin; requestReview.client = client;
  // A notification line leads to its ask: show the list it is in, select it, and light it up once drawn.
  const landing = requestReview.focus; requestReview.focus = null;
  const landed = landing && result.requests.find(row => (landing.ask && row.ask_id === landing.ask) || row.id === landing.request);
  if (landed) { requestReview.history = !requestOpen(landed); requestReview.selected = landed.id; requestReview.landed = landed.id; }
  requestReview.picks.clear(); requestReview.wishResults.clear(); requestReview.checks.clear(); requestReview.follow.clear(); requestReview.changing = ""; requestReview.storage = null; requestReview.storageKey = "";
  renderRequests();
}
const requestSeasonOf = row => { const m = /^(.+):(\d+)$/.exec(row.film || ""); return m ? Number(m[2]) : null; };
// One card per pending ask: the season rows the server gave one `ask_id` (a Member's ask). Answered rows stay one each.
function requestAsks(rows) {
  const groups = new Map();
  for (const row of rows) {
    const season = requestSeasonOf(row);
    const key = season != null && row.ask_id && row.state === "pending" ? row.ask_id : row.id;
    if (!groups.has(key)) groups.set(key, {id: row.id, rows: []});
    groups.get(key).rows.push(row);
  }
  return [...groups.values()].map(ask => {
    ask.rows.sort((a, b) => (requestSeasonOf(a) ?? 0) - (requestSeasonOf(b) ?? 0));
    return Object.assign(ask, {row: ask.rows[0], id: ask.rows[0].id, series: requestSeasonOf(ask.rows[0]) != null});
  });
}
function requestSeasonList(seasons) {
  const runs = [];
  for (const n of seasons) { const last = runs.at(-1); if (last && n === last[1] + 1) last[1] = n; else runs.push([n, n]); }
  const parts = runs.flatMap(([a, b]) => b - a >= 2 ? [say(`${a} to ${b}`, `${a} à ${b}`)] : a === b ? [String(a)] : [String(a), String(b)]);
  const text = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} ${say("and", "et")} ${parts.at(-1)}` : parts[0];
  return (seasons.length > 1 ? say("seasons ", "saisons ") : say("season ", "saison ")) + text;
}
// What the member asked: the whole series when every season of the series is in the ask.
function requestAskScope(ask) {
  if (!ask.series) return say("Film", "Film");
  const bad = ask.rows.filter(r => r.airing === "impossible"), good = ask.rows.length - bad.length;
  const seasons = ask.rows.filter(r => r.airing !== "impossible").map(requestSeasonOf);
  const base = ask.row.scope === "series" ? say(`The complete series · ${good} seasons`, `La série complète · ${good} saisons`)
    : seasons.length === 1 ? say(`Season ${seasons[0]}`, `Saison ${seasons[0]}`) : requestSeasonList(seasons).replace(/^./, c => c.toLocaleUpperCase());
  return bad.length ? base + say(` + ${requestSeasonList(bad.map(requestSeasonOf))} (impossible)`, ` + ${requestSeasonList(bad.map(requestSeasonOf))} (impossible)`) : base;
}
const requestAskTitle = row => (row.catalogue?.title || row.title.replace(/ · saison \d+$/, ""));
function requestAgo(seconds) {
  const age = Date.now() / 1000 - seconds;
  if (age < 3600) return say(`${Math.max(1, Math.floor(age / 60))} min ago`, `il y a ${Math.max(1, Math.floor(age / 60))} min`);
  if (age < 86400) return say(`${Math.floor(age / 3600)} h ago`, `il y a ${Math.floor(age / 3600)} h`);
  const days = Math.floor(age / 86400);
  return days === 1 ? say("yesterday", "hier") : say(`${days} days ago`, `il y a ${days} jours`);
}
const requestShort = (name, max = 46) => name.length <= max ? name : name.slice(0, max - 16) + "…" + name.slice(-15);

function renderRequests() {
  const root = $("view-requests"); root.replaceChildren();
  const stats = requestNode("section", undefined, "request-stats"); stats.id = "request-capacity";
  const disks = requestNode("details", undefined, "request-disks"), summary = requestNode("summary", say("Disks, folders and transfers detail", "Détail des disques, dossiers et transferts"));
  disks.append(summary, requestNode("div")); disks.lastChild.id = "request-disks-body";
  root.append(stats, disks, requestMembers());
  requestFollowsReview(root);
  const controls = requestNode("div", undefined, "toolbar");
  const search = requestNode("input"); search.type = "search"; search.placeholder = say("Find a title", "Rechercher un titre"); search.value = requestReview.query;
  search.setAttribute("aria-label", search.placeholder);
  search.oninput = () => { requestReview.query = search.value; drawQueue(); };
  const history = requestButton(requestReview.history ? say("Pending", "En attente") : say("History", "Historique"), () => {requestReview.history = !requestReview.history; renderRequests();});
  controls.append(search, history, requestButton(say("Refresh", "Actualiser"), e => guard(loadRequests, e.currentTarget)));
  const layout = requestNode("div", undefined, "request-review-layout"), sidebar = requestNode("aside", undefined, "pf-panel"), list = requestNode("div", undefined, "request-list"), inspector = requestNode("section", undefined, "pf-panel request-inspector");
  sidebar.append(requestNode("h3", requestReview.history ? say("History", "Historique") : say("Pending requests", "Demandes en attente")), controls, list);
  layout.append(sidebar, inspector); root.append(layout);
  function drawQueue() {
    list.replaceChildren(); inspector.replaceChildren(); requestReview.updateImpact = null;
    const rows = requestReview.rows.filter(row => requestOpen(row) !== requestReview.history && (!requestReview.member || row.participants.some(p => p.account === requestReview.member)) && `${row.title} ${row.release}`.toLocaleLowerCase().includes(requestReview.query.toLocaleLowerCase()));
    const asks = requestAsks(rows);
    if (!asks.some(a => a.rows.some(r => r.id === requestReview.selected))) requestReview.selected = asks[0]?.id || "";
    for (const ask of asks) {
      const row = ask.row, open = ask.rows.some(r => r.id === requestReview.selected);
      const button = requestButton(undefined, () => {requestReview.selected = ask.id; requestReview.changing = ""; drawQueue();}, "request-row");
      button.setAttribute("aria-pressed", String(open));
      if (requestReview.landed && ask.rows.some(r => r.id === requestReview.landed)) button.dataset.landed = "true";
      const image = requestCover(row); if (image) button.append(image);
      const title = requestNode("span");
      if (ask.series) title.append(requestNode("strong", row.year ? `${requestAskTitle(row)} (${row.year})` : requestAskTitle(row)),
        requestNode("small", `${row.requester} → ${requestSeasonList(ask.rows.map(requestSeasonOf))}`), requestNode("small", requestState(row.state)));
      else title.append(requestNode("strong", requestAskTitle(row)), requestNode("small", row.requester), requestNode("small", requestState(row.state)));
      button.append(title); list.append(button);
    }
    list.querySelector("[data-landed]")?.scrollIntoView({block: "nearest"});
    requestReview.landed = "";
    const ask = asks.find(a => a.rows.some(r => r.id === requestReview.selected));
    inspector.hidden = !ask;
    if (ask) { if (ask.row.state === "pending") requestAskInspector(inspector, ask); else requestInspector(inspector, ask.row); }
    else { list.append(requestNode("p", say("No Requests here.", "Aucune demande ici."))); requestCapacity([]); void loadRequestStorage(); }
  }
  drawQueue();
}

function requestAskInspector(panel, ask) {
  const rows = ask.rows, row = ask.row, catalogue = row.catalogue || {}, multi = ask.series;
  const hero = requestNode("header", undefined, "request-hero");
  const image = requestCover(row); if (image) hero.append(image);
  const text = requestNode("div");
  text.append(requestNode("h3", row.year ? `${requestAskTitle(row)} (${row.year})` : requestAskTitle(row)));   // the only place the title appears
  const meta = [catalogue.genre, catalogue.duration && `${Math.round(catalogue.duration / 60)} min`].filter(Boolean).join(" · ");
  if (meta) text.append(requestNode("small", meta));
  if (catalogue.description) text.append(requestNode("p", catalogue.description));
  hero.append(text); panel.append(hero);
  // Demande: who, when, what was asked, the member's note. One line.
  const ask1 = requestNode("p", undefined, "request-ask");
  ask1.append(requestNode("b", say("Request", "Demande")), requestNode("span", row.requester), requestNode("span", requestAgo(row.created)),
    requestNode("strong", requestAskScope(ask) + (rows.some(r => r.follow_requested) ? say(" · follow the rest", " · suivre la suite") : "")));
  ask1.children[2].title = new Date(row.created * 1000).toLocaleString();
  if (row.note) ask1.append(requestNode("q", row.note, "request-ask-note"));
  panel.append(ask1);
  if (row.in_library) panel.append(requestNode("p", say("Already in the Library.", "Déjà dans la bibliothèque.")));
  const optionsOf = r => {
    let found = requestReview.wishResults.get(r.id) || r.releases || [];
    if (r.infohash && !found.some(o => o.hash === r.infohash)) found = [...found, {hash: r.infohash, name: r.release, size: r.chosen_size ?? r.size, score: r.score}];
    return found;
  };
  const chosenOf = r => optionsOf(r).find(o => o.hash === (requestReview.picks.get(r.id) ?? r.preselected ?? r.infohash));
  const checked = r => requestReview.checks.has(r.id) ? requestReview.checks.get(r.id) : !!chosenOf(r);
  const selection = () => rows.flatMap(r => checked(r) && chosenOf(r) ? [{row: r, release: chosenOf(r)}] : []);
  const covering = r => (chosenOf(r)?.covered_request_ids || [r.id]).filter(id => rows.some(x => x.id === id));
  function toggle(r, value) { for (const id of covering(r)) requestReview.checks.set(id, value); draw(); }
  function pick(r, hash) {
    const release = optionsOf(r).find(o => o.hash === hash), covered = release.covered_request_ids || [r.id];
    for (const {row: sibling, release: old} of selection()) {
      if (!covered.includes(sibling.id) && old.covered_request_ids?.some(id => covered.includes(id))) {
        const pack = sibling.releases.find(o => o.covered_request_ids?.length === 1);
        requestReview.picks.set(sibling.id, pack?.hash || "");
      }
    }
    for (const id of covered) { requestReview.picks.set(id, hash); if (rows.some(x => x.id === id)) requestReview.checks.set(id, true); }
    requestReview.picks.set(r.id, hash); requestReview.checks.set(r.id, true);
    requestReview.changing = ""; draw();
  }
  const description = requestNode("p"), feedback = requestNode("p", "", "field-error");
  feedback.setAttribute("role", "alert");
  if (row.origin === "wish") {
    const search = requestNode("input"); search.value = row.title; search.type = "search";
    search.setAttribute("aria-label", say("Find a release", "Chercher une release"));
    panel.append(search, requestButton(say("Find releases", "Chercher les releases"), e => guard(async () => {
      const client = requestReview.client;
      const result = await api("requests/releases?" + new URLSearchParams({q: search.value, client_id: client}));
      if (!panel.contains(search) || requestReview.client !== client) return;
      requestReview.wishResults.set(row.id, result.releases); requestReview.picks.set(row.id, ""); draw();
    }, e.currentTarget)));
  }
  // À télécharger: one row per asked season (or the film), the release it will use.
  const download = requestNode("section", undefined, "request-download"), impact = requestNode("div", undefined, "request-impact");
  const leftover = requestNode("fieldset", undefined, "request-leftover");
  const storageControls = requestNode("div"); storageControls.id = "request-storage";
  const reason = requestNode("textarea"); reason.maxLength = 500; reason.placeholder = say("Note for the member", "Note pour le membre"); reason.setAttribute("aria-label", reason.placeholder);
  const buttons = requestNode("div", undefined, "toolbar request-send");
  let send;
  // A season with no pack is "airing" (episodes out), "unaired" (nothing yet), "impossible" or "none" (the server says which).
  const kindOf = r => chosenOf(r) ? "pack" : (r.airing || "none");
  const waits = r => kindOf(r) === "airing" || kindOf(r) === "unaired";
  const airingSeries = rows.some(r => kindOf(r) === "airing");   // the airing rule, decided by the server (row.airing)
  const episodesOk = multi && /^tv-/.test(row.film);   // a Member follow by episodes needs the series' TMDb id
  const followMode = () => !airingSeries ? "none" : requestReview.follow.get(ask.id) ?? (rows.some(r => r.follow_requested) ? "seasons" : "none");
  const waitingSeasons = () => followMode() === "none" ? [] : rows.filter(waits).map(requestSeasonOf);
  const episodeRows = () => followMode() === "episodes" ? rows.filter(r => kindOf(r) === "airing") : [];
  const followRows = () => followMode() === "seasons" ? rows.filter(waits) : [];
  const episodeRelease = r => ({hash: `eps-${r.id}`, name: `${requestAskTitle(r)} S${String(requestSeasonOf(r)).padStart(2, "0")} ${say("episodes", "épisodes")}`, size: r.episodes.size, category: 5000, tracker: "c411", covered_request_ids: [r.id]});
  const everything = () => [...selection(), ...episodeRows().map(r => ({row: r, release: episodeRelease(r)}))];
  const act = (path, label, cls) => buttons.append(requestButton(label, async () => {
    const client = requestReview.client, destination = requestReview.destination;
    if (client !== requestClient() || shellState.clientBusy) return;
    for (const b of buttons.children) b.disabled = true;
    try {
      if (path === "accept") {
        const chosen = selection(), sends = [...new Map(chosen.map(s => [s.release.hash, s])).values()];
        // Only the checked rows go: the server sends nothing else of this ask.
        const result = await api("requests/asks/answer", {
          ask: rows.map(r => r.id),
          sends: sends.map(s => ({id: s.row.id, infohash: s.release.hash, covered_request_ids: s.release.covered_request_ids})),
          follow: followMode() === "none" ? null : {mode: followMode(), seasons: waitingSeasons()},
          leftover: requestReview.leftover === "refuse" ? "refuse" : "keep", leftover_ids: leftoverRows().map(r => r.id),
          note: reason.value, client_id: client, destination,
        });
        if (result.requests.some(r => r.state === "send_failed")) toast(say("A send failed. Check the client and retry.", "Un envoi a échoué. Vérifiez le client et réessayez."), "bad");
      } else for (const r of rows) await api(`requests/${r.id}/refuse`, {infohash: "", note: reason.value, client_id: client, destination});
      await loadRequests();
    } catch (error) { toast(error.message, "bad"); await loadRequests(); }
  }, cls));
  act("accept", "", "primary"); send = buttons.lastChild;
  act("refuse", multi ? say("Refuse the request", "Refuser la demande") : say("Refuse", "Refuser"));
  const events = rows.flatMap(r => r.events.map(e => ({...e, season: multi ? `S${requestSeasonOf(r)} · ` : ""}))).sort((a, b) => a.at - b.at);
  const timeline = requestNode("details"), items = requestNode("ol");
  const seen = new Set();
  for (const e of events) { const k = `${e.at}|${e.state}`; if (multi && seen.has(k)) continue; seen.add(k);
    items.append(requestNode("li", `${new Date(e.at * 1000).toLocaleString()} · ${requestState(e.state)} ${e.note || ""}`)); }
  timeline.append(requestNode("summary", say("History", "Historique")), items);
  const followBlock = requestNode("fieldset", undefined, "request-follow-block");
  const match = requestNode("div");   // a Wish: the film its chosen release was matched to
  panel.append(match, download, followBlock, leftover, storageControls, impact, reason, feedback, buttons, timeline);

  const packIds = () => new Set(selection().flatMap(s => s.release.covered_request_ids || [s.row.id]));
  // Rows nothing will happen to: unchecked packs and seasons with nothing, unless the owner chose to leave them pending.
  const leftoverRows = () => rows.filter(r => !packIds().has(r.id) && (kindOf(r) === "pack" || kindOf(r) === "none" || kindOf(r) === "impossible"));
  function draw() {
    const packs = selection(), active = everything(), sizes = new Map(active.map(s => [s.release.hash, s.release.size]));
    const total = [...sizes.values()].reduce((n, v) => n + v, 0), count = packs.length;
    const eps = episodeRows(), follows = followRows(), epCount = eps.reduce((n, r) => n + r.episodes.count, 0);
    match.replaceChildren();
    const card = row.origin === "wish" ? chosenOf(row)?.catalogue : null;
    if (card) {
      const found = requestNode("div", undefined, "request-hero"), info = requestNode("div"), img = requestCover(card);
      if (img) found.append(img);
      info.append(requestNode("strong", [card.title, card.year].filter(Boolean).join(" ")));
      if (card.description) info.append(requestNode("p", card.description));
      found.append(info); match.append(found);
    }
    download.replaceChildren(requestNode("h3", say("To download", "À télécharger")));
    const table = requestNode("table", undefined, "request-ask-table"), head = table.createTHead().insertRow();
    const cols = [["", "request-col-check"], [multi ? say("Season", "Saison") : "", "request-col-season"], ["Release", ""], [say("Size", "Taille"), "request-col-size"], ["", "request-col-action"]];
    for (const [label, cls] of cols) { const th = requestNode("th", label, cls); th.scope = "col"; head.append(th); }
    head.cells[0].append(requestNode("span", say("Included", "Inclus"), "sr-only"));
    head.cells[4].append(requestNode("span", say("Change", "Changer"), "sr-only"));
    const body = table.createTBody(), done = new Set();
    const capital = text => text.replace(/^./, c => c.toLocaleUpperCase());
    for (const r of rows) {
      if (done.has(r.id)) continue;
      const release = chosenOf(r), span = release ? covering(r) : [r.id];
      span.forEach(id => done.add(id));
      const seasons = span.map(id => requestSeasonOf(rows.find(x => x.id === id))).sort((x, y) => x - y);
      const tr = body.insertRow(), kind = kindOf(r), on = kind === "pack" && checked(r);
      tr.classList.toggle("request-off", !on && kind === "pack");
      const box = requestNode("input"); box.type = "checkbox"; box.checked = on; box.disabled = kind !== "pack";
      box.setAttribute("aria-label", multi ? say(`Include ${requestSeasonList(seasons)}`, `Inclure ${requestSeasonList(seasons)}`) : say("Include", "Inclure"));
      box.onchange = () => toggle(r, box.checked);
      tr.insertCell().append(box); tr.cells[0].className = "request-col-check";
      const season = tr.insertCell(); season.className = "request-col-season"; if (multi) season.textContent = capital(requestSeasonList(seasons));
      const name = tr.insertCell(); name.className = "request-col-release";
      const size = tr.insertCell(); size.className = "request-col-size";
      if (kind === "pack") {
        const label = requestNode("span", requestShort(release.name), "request-release-name"); label.title = release.name;
        name.append(label);
        if (release.tracker) name.append(requestNode("span", release.tracker, `tag tracker ${release.tracker === "c411" ? "c411" : "indexer"}`));
        if (release.published) name.append(requestNode("small", say("published ", "publiée le ") + new Date(release.published * 1000).toLocaleDateString(say("en", "fr"), {day: "numeric", month: "short", year: "numeric"})));
        size.textContent = requestGio(release.size);
      } else if (kind === "impossible") {
        name.append(requestNode("span", say("Impossible season", "Saison impossible"), "request-nopack"),
          requestNode("small", say("The series has no such season, nothing can be downloaded. Refuse it or leave it pending.", "La série n’a pas de saison de ce numéro : rien à télécharger. À refuser ou à laisser en attente.")));
        size.textContent = "—";
      } else if (kind === "none" && optionsOf(r).length) {
        name.append(requestNode("span", say("Choose a release", "Choisir une release"), "request-nopack"));   // a Wish's search results
        size.textContent = "—";
      } else if (kind === "none") {
        name.append(requestNode("span", say("No pack", "Aucun pack"), "request-nopack"), requestNode("small", say("No release found on the Indexers · left out", "Aucune release trouvée sur les indexers · exclue")));
        size.textContent = "—";
      } else {
        const airing = kind === "airing";
        name.append(requestNode("span", airing ? say(`Airing · ${r.episodes.count} episodes out`, `En diffusion · ${r.episodes.count} épisodes sortis`) : say("Not aired yet", "Pas encore diffusée"), "request-airing"),
          requestNode("small", airing ? say("No complete pack yet", "Pas encore de pack complet") + say(" · last episode ", " · dernier épisode le ") + new Date(r.episodes.last * 1000).toLocaleDateString(say("en", "fr"), {day: "numeric", month: "short"}) : say("Nothing on the Indexers yet", "Rien sur les indexers pour l’instant")));
        name.append(requestNode("small", followMode() === "none" ? say("Not followed · stays pending", "Non suivie · reste en attente") : say("Covered by the series follow", "Couverte par le suivi de la série"), "request-covered"));
        size.textContent = "—";
      }
      const action = tr.insertCell(); action.className = "request-col-action";
      const change = requestButton(say("Change", "Changer"), () => { requestReview.changing = requestReview.changing === r.id ? "" : r.id; draw(); });
      change.setAttribute("aria-expanded", String(requestReview.changing === r.id)); action.append(change);
      tr.dataset.id = r.id;
      if (requestReview.changing === r.id) {
        const picker = body.insertRow(); picker.className = "request-picker";
        const cell = picker.insertCell(); cell.colSpan = cols.length;
        const found = optionsOf(r);
        cell.append(requestNode("h4", multi ? say(`Release for ${requestSeasonList(seasons)}`, `Release pour ${requestSeasonList(seasons)}`) : say("Choose a release", "Choisir une release")));
        if (found.length) cell.append(requestReleaseTable(found, release?.hash, hash => pick(r, hash)));
        else cell.append(requestNode("p", say("No matching release.", "Aucune release correspondante.")));
        if (release?.tracker === "c411") cell.append(requestButton(say("Read the torrent description", "Lire la description du torrent"), e => guard(async () => {
          const result = await api(`requests/releases/${release.hash}/description?client_id=${encodeURIComponent(requestReview.client)}`);
          description.textContent = result.unavailable ? say("Description unavailable.", "Description indisponible.") : result.text;
        }, e.currentTarget)), description);
      }
    }
    download.append(requestNode("div", undefined, "request-comparison request-ask-scroll"));
    download.lastChild.append(table);
    // The unchecked seasons: wait or refuse.
    const left = leftoverRows();
    leftover.replaceChildren(); leftover.hidden = !multi || !left.length;
    if (!leftover.hidden) {
      const legend = requestNode("legend", left.length === 1 ? say("1 season not sent", "1 saison non envoyée") : say(`${left.length} seasons not sent`, `${left.length} saisons non envoyées`));
      leftover.append(legend);
      for (const [value, label] of [["wait", say("Leave pending", "Laisser en attente")], ["refuse", say("Refuse", "Refuser")]]) {
        const input = requestNode("input"); input.type = "radio"; input.name = "request-leftover"; input.checked = requestReview.leftover === value;
        input.onchange = () => { requestReview.leftover = value; draw(); };
        const lab = requestNode("label"); lab.append(input, document.createTextNode(label)); leftover.append(lab);
      }
    }
    // Suivre la série: only for an airing series. Covers the current season and the next ones.
    followBlock.replaceChildren(); followBlock.hidden = !airingSeries;
    if (airingSeries) {
      const legend = requestNode("legend", say("Follow the series", "Suivre la série")), tip = document.createElement("span");
      tip.innerHTML = TLInfo.html(say("The follow covers the current season and the next ones. Complete seasons: each new full season pack becomes a pending request, charged to the member's quota when you send it. Episodes as they air: the episodes already out are sent now, then each new episode automatically; every download is charged to the member's quota. Do not follow: only the checked seasons are sent.",
        "Le suivi couvre la saison en cours et les suivantes. Saisons complètes : chaque nouveau pack de saison complète devient une demande à valider, facturée au quota du membre quand vous l’envoyez. Épisodes à la diffusion : les épisodes déjà sortis sont envoyés maintenant, puis chaque nouvel épisode part tout seul ; chaque téléchargement est facturé au quota du membre. Ne pas suivre : seules les saisons cochées sont envoyées."), say("More info", "Plus d’infos"));
      legend.append(" ", tip.firstChild); followBlock.append(legend);
      const outNow = rows.filter(r => kindOf(r) === "airing"), outCount = outNow.reduce((n, r) => n + r.episodes.count, 0), outSize = outNow.reduce((n, r) => n + r.episodes.size, 0);
      for (const [value, label, hint] of [
        ["seasons", say("Complete seasons", "Saisons complètes"), say("each new full season pack becomes a request", "chaque nouveau pack de saison complète devient une demande")],
        ["episodes", say("Episodes as they air", "Épisodes à la diffusion"), episodesOk ? say(`${outCount} episodes already out · ${requestGio(outSize)}, then each new one`, `${outCount} épisodes déjà sortis · ${requestGio(outSize)}, puis chaque nouveau`) : say("needs TMDb to identify the series", "demande que TMDb identifie la série")],
        ["none", say("Do not follow", "Ne pas suivre"), ""]]) {
        const input = requestNode("input"); input.type = "radio"; input.name = "request-follow"; input.checked = followMode() === value; input.disabled = value === "episodes" && !episodesOk;
        input.onchange = () => { requestReview.follow.set(ask.id, value); draw(); };
        const lab = requestNode("label"); lab.append(input, requestNode("span", label)); if (hint) lab.append(requestNode("small", hint)); followBlock.append(lab);
      }
    }
    // The one button: what it sends, what it follows. The episodes already out count in the total and in the quota card.
    const packsTotal = [...new Map(packs.map(s => [s.release.hash, s.release.size])).values()].reduce((n, v) => n + v, 0);
    const packText = !count ? "" : !multi ? say("Send", "Envoyer") : count === 1 ? `${say("Send season", "Envoyer la saison")} ${requestSeasonOf(packs[0].row)}` : `${say("Send", "Envoyer")} ${count} ${say("seasons", "saisons")}`;
    const followText = followMode() === "none" ? "" : say("follow the series", "suivre la série") + (eps.length ? ` · ${epCount} ${say("episodes already out", "épisodes déjà sortis")} · ${requestGio(total - packsTotal)}` : "");
    send.textContent = !count && !followText ? say("Nothing to send", "Rien à envoyer")
      : [count ? `${packText} · ${requestGio(packsTotal)}` : "", followText ? `${count ? "+ " : ""}${count ? followText : capital(followText)}` : ""].filter(Boolean).join(" ");
    requestReview.updateImpact = () => {
      void loadRequestStorage(active[0]?.release.category || row.releases?.[0]?.category || "", active);
      requestCapacity(active); requestImpact(impact, active);
      send.disabled = (!count && followMode() === "none") || (requestReview.destinationId && (!requestReview.destination || !requestReview.storage)) ||
        requestDiskImpact(active).some(d => d.stale || d.free == null || d.bytes == null || d.bytes > d.free);
    };
    for (const b of buttons.children) if (b !== send) b.disabled = false;
    requestReview.updateImpact();
  }
  draw();
}
function requestInspector(panel, row) {
  const hero = requestNode("header", undefined, "request-hero");
  const image = requestCover(row); if (image) hero.append(image);
  const text = requestNode("div"), catalogue = row.catalogue || {};
  text.append(requestNode("small", `${row.requester} · ${requestState(row.state)}`), requestNode("h3", [row.title, row.year].filter(Boolean).join(" ")));
  const age = catalogue.age_rating?.rating || (typeof catalogue.age_rating === "string" ? catalogue.age_rating : "");
  const meta = [catalogue.genre, catalogue.duration && `${Math.round(catalogue.duration / 60)} min`, age].filter(Boolean).join(" · ");
  if (meta) text.append(requestNode("small", meta));
  if (catalogue.description) text.append(requestNode("p", catalogue.description));
  if (row.film && !row.catalogue && row.state === "pending" && !row.releases?.some(r => r.tracker === "c411")) {
    text.append(requestNode("p", say("No release on c411 yet", "Aucune release sur c411 pour l’instant"), "request-nocatalogue"));
  }
  if (row.note) text.append(requestNode("p", row.note));
  hero.append(text); panel.append(hero);
  if (row.below_threshold) panel.append(requestNode("p", say("Best release below the ReleaseScore threshold.", "La meilleure release est sous le seuil ReleaseScore.")));
  if (row.in_library) panel.append(requestNode("p", say("Already in the Library.", "Déjà dans la bibliothèque.")));
  const releases = requestNode("div"), impact = requestNode("div", undefined, "request-impact");
  const description = requestNode("p"), feedback = requestNode("p", "", "field-error");
  feedback.setAttribute("role", "alert");
  let options = requestReview.wishResults.get(row.id) || row.releases || [];
  if (row.infohash && !options.some(r => r.hash === row.infohash)) options = [...options, {hash: row.infohash, name: row.release, size: row.chosen_size ?? row.size, score: row.score}];
  const chosen = () => options.find(r => r.hash === (requestReview.picks.get(row.id) ?? row.preselected ?? row.infohash));
  const seasons = row.series_id && row.state === "pending" ? requestReview.rows.filter(r => r.state === "pending" && r.series_id === row.series_id).sort((a,b) => a.season-b.season) : [];
  function selection() {
    if (!seasons.length) return chosen() && row.state === "pending" ? [{row, release: chosen()}] : [];
    return seasons.flatMap(r => {
      const hash = requestReview.picks.get(r.id) ?? r.preselected;
      const release = r.releases.find(option => option.hash === hash);
      return release ? [{row: r, release}] : [];
    });
  }
  function pick(hash) {
    const release = options.find(r => r.hash === hash);
    const covered = release.covered_request_ids || [row.id];
    for (const {row: sibling, release: old} of selection()) {
      if (!covered.includes(sibling.id) && old.covered_request_ids?.some(id => covered.includes(id))) {
        const pack = sibling.releases.find(r => r.covered_request_ids?.length === 1);
        requestReview.picks.set(sibling.id, pack?.hash || "");
      }
    }
    for (const id of covered) requestReview.picks.set(id, hash);
    requestReview.picks.set(row.id, hash); draw();
  }
  if ((!row.film || row.origin === "wish") && row.state === "pending") {
    const search = requestNode("input"); search.value = row.title; search.type = "search";
    search.setAttribute("aria-label", say("Find a release", "Chercher une release"));
    const find = requestButton(say("Find releases", "Chercher les releases"), e => guard(async () => {
      const client = requestReview.client;
      const result = await api("requests/releases?" + new URLSearchParams({q: search.value, client_id: client}));
      if (!panel.contains(search) || requestReview.client !== client) return;
      options = result.releases; requestReview.wishResults.set(row.id, options); requestReview.picks.set(row.id, "");
      draw(); if (!options.length) releases.append(requestNode("p", say("No matching release.", "Aucune release correspondante.")));
    }, e.currentTarget));
    panel.append(search, find);
  }
  const storageControls = requestNode("div"); storageControls.id = "request-storage";
  panel.append(releases, description, storageControls, impact);
  const reason = requestNode("textarea"); reason.maxLength = 500; reason.placeholder = say("Note for the member", "Note pour le membre"); reason.setAttribute("aria-label", reason.placeholder);
  const buttons = requestNode("div", undefined, "toolbar");
  function action(path, label) {
    const button = requestButton(label, async () => {
      const client = requestReview.client, destination = requestReview.destination;
      if (client !== requestClient() || shellState.clientBusy) return;
      const sends = path === "accept" ? [...new Map(selection().map(s => [s.release.hash, s])).values()] : [{row}];
      for (const b of buttons.children) b.disabled = true;
      try {
        for (const s of sends) {
          const result = await api(`requests/${s.row.id}/${path}`, {infohash: s.release?.hash || "", covered_request_ids: s.release?.covered_request_ids, note: reason.value, client_id: path === "retry" ? "" : client, destination: path === "retry" ? "" : destination});
          if (result.state === "send_failed") break;
        }
        await loadRequests();
      } catch (error) {
        toast(error.message, "bad");
        await loadRequests();
      }
    });
    buttons.append(button); return button;
  }
  let accept;
  if (row.state === "pending") {
    accept = action("accept", say("Accept", "Accepter")); action("refuse", say("Refuse", "Refuser"));
  } else if (row.state === "send_failed") action("retry", say("Retry", "Réessayer"));
  const timeline = requestNode("details"), items = requestNode("ol");
  for (const event of row.events) items.append(requestNode("li", `${new Date(event.at * 1000).toLocaleString()} · ${requestState(event.state)} ${event.note || ""}`));
  timeline.append(requestNode("summary", say("History", "Historique")), items);
  panel.append(timeline);
  if (buttons.children.length) panel.append(reason, feedback, buttons);
  function draw() {
    const selected = chosen();
    releases.replaceChildren(); description.textContent = "";
    if (row.state === "pending" && options.length) {
      releases.append(requestNode("h3", say("Choose a release", "Choisir une release")), requestReleaseTable(options, selected?.hash, pick));
      if (selected?.catalogue && row.origin === "wish") {
        const match = requestNode("div", undefined, "request-hero"), info = requestNode("div");
        const img = requestCover(selected.catalogue); if (img) match.append(img);
        const card = selected.catalogue;
        info.append(requestNode("strong", [card.title, card.year].filter(Boolean).join(" ")));
        if (card.description) info.append(requestNode("p", card.description));
        match.append(info); releases.prepend(match);
      }
      if (selected && selected.tracker === "c411") {
        const read = requestButton(say("Read the torrent description", "Lire la description du torrent"), e => guard(async () => {
          const result = await api(`requests/releases/${selected.hash}/description?client_id=${encodeURIComponent(requestReview.client)}`);
          if (chosen()?.hash === selected.hash) description.textContent = result.unavailable ? say("Description unavailable.", "Description indisponible.") : result.text;
        }, e.currentTarget));
        releases.append(read);
      }
    }
    const active = selection();
    if (seasons.length) {
      const list = requestNode("ul");
      for (const season of seasons) {
        const release = active.find(s => s.row.id === season.id)?.release;
        const li = requestNode("li");
        li.append(requestButton(`S${season.season} · ${release?.name || say("Choose a pack", "Choisir un pack")}`, () => {requestReview.selected = season.id; renderRequests();}));
        list.append(li);
      }
      releases.append(list);
    }
    requestReview.updateImpact = () => {
      void loadRequestStorage(selected?.category || "", active);
      requestCapacity(active); requestImpact(impact, active);
      if (accept) accept.disabled = !selected || (seasons.length > 0 && active.length !== seasons.length) ||
        (requestReview.destinationId && (!requestReview.destination || !requestReview.storage)) ||
        requestDiskImpact(active).some(d => d.stale || d.free == null || d.bytes == null || d.bytes > d.free);
    };
    for (const b of buttons.children) b.disabled = false;
    requestReview.updateImpact();
  }
  draw();
}

function requestFollowsReview(host) {
  const found = requestReview.follows;
  if (!found || (!found.follows.length && !found.waiting.length)) return;
  const section = requestNode("section", undefined, "pf-panel request-follows"), head = requestNode("h3", say("Series follows", "Suivis de séries"));
  const tip = document.createElement("span");
  tip.innerHTML = TLInfo.html(say("Approving a follow allows automatic downloads. Each download counts equally towards the quotas of the members following the series. Downloads over quota wait here.", "Un suivi validé une fois envoie ensuite chaque épisode ou chaque saison complète tout seul. Chaque téléchargement est facturé aux membres qui suivent la série, à parts égales, sur leur quota ; au-delà, il attend ici."), say("More info", "Plus d’infos"));
  head.append(" ", tip.firstChild); section.append(head);
  for (const f of found.follows) {
    const card = requestNode("div", undefined, "request-follow"), text = requestNode("div");
    text.append(requestNode("strong", `${f.title} (${f.year})`), requestNode("small", `${f.member} · ${f.episodes ? say("Episodes as they air", "Épisodes à la diffusion") : say("Complete seasons", "Saisons complètes")}`));
    if (f.owner_follows) text.append(requestNode("small", say("Followed by the owner · no quota charge", "Suivi du propriétaire : non facturé"), "request-follow-free"));
    card.append(text);
    if (f.state === "pending") {
      const actions = requestNode("div", undefined, "toolbar");
      actions.append(requestButton(say("Approve follow", "Valider le suivi"), () => guard(async () => { await api(`member-follows/${encodeURIComponent(f.id)}/approve`, {}); await loadRequests(); }), "primary"), requestButton(say("Refuse", "Refuser"), () => guard(async () => { await api(`member-follows/${encodeURIComponent(f.id)}/refuse`, {}); await loadRequests(); })));
      card.append(actions);
    } else card.append(requestNode("span", f.state === "active" ? say("Active", "Actif") : say("Refused", "Refusé"), "request-follow-state"));
    section.append(card);
  }
  if (found.waiting.length) {
    section.append(requestNode("h4", say("Downloads waiting for quota", "Téléchargements en attente (quota)")), requestNode("p", say("These members have reached their quota. Sending anyway charges them for this download.", "Ces membres ont atteint leur quota. « Envoyer quand même » les facture au-delà de leur quota."), "muted"));
    const table = requestNode("table"), body = table.createTBody();
    for (const w of found.waiting) {
      const tr = body.insertRow(), target = (m => m ? `S${m[1].padStart(2, "0")}E${m[2].padStart(2, "0")}` : w.target)(/^s(\d+)e(\d+)$/.exec(w.target));
      tr.insertCell().append(requestNode("strong", `${w.title} · ${target}`), requestNode("small", w.release));
      tr.insertCell().append(requestNode("span", w.tracker, "tag"), requestNode("small", requestGio(w.size)));
      tr.insertCell().textContent = `${say("Charged to", "Facturé à")} · ${w.members.join(", ")}`;
      tr.insertCell().append(requestButton(say("Send anyway", "Envoyer quand même"), () => guard(async () => { await api(`member-follows/series/${encodeURIComponent(w.series_id)}/send`, {target: w.target}); await loadRequests(); })));
    }
    section.append(table);
  }
  host.append(section);
}
