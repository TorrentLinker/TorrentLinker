"use strict";
const requestReview = {rows: [], selected: "", query: "", member: "", history: false, margin: {}, members: [], picks: new Map(), wishResults: new Map(), generation: 0, client: "", storage: null, destination: "", destinationId: "", storageKey: "", storageVersion: 0, updateImpact: null};
function requestNode(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function requestBytes(value) { return value == null ? say("Unavailable", "Indisponible") : (value / (value >= 2 ** 40 ? 2 ** 40 : 2 ** 30)).toLocaleString(say("en","fr"),{minimumFractionDigits:3,maximumFractionDigits:3}) + (value >= 2 ** 40 ? say(" TiB"," To") : say(" GiB"," Go")); }
function requestState(value) {
  return ({complete: say("Complete", "Terminé"), pending: say("Pending", "En attente"), accepted: say("Sending", "Envoi"),
    sent: say("Sent", "Envoyée"), downloading: say("Downloading", "Téléchargement"),
    available: say("Available", "Disponible"), refused: say("Refused", "Refusée"),
    send_failed: say("Waiting to send", "En attente d’envoi"), cancelled: say("Cancelled", "Annulée"),
    expired: say("Expired", "Expirée")})[value] || value;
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
    text.append(requestNode("strong", m.name), requestNode("small", [
      requestRemaining(m.bytes_limit, m.bytes_used, requestBytes),
      `${requestRemaining(m.count_limit, m.count_used, String)} ${say(m.count_limit - m.count_used === 1 ? "request left" : "requests left", m.count_limit - m.count_used === 1 ? "demande restante" : "demandes restantes")}`,
      `${m.pending} ${say("pending", "en attente")}`,
    ].join(" · ")));
    const quota = requestNode("span", m.bytes_limit === null ? "∞" : "", "request-ring");
    const left = m.bytes_limit > 0 ? Math.max(0, Math.min(1, 1 - m.bytes_used / m.bytes_limit)) : 0;
    quota.style.setProperty("--remaining", (100 * left) + "%");
    if (m.bytes_limit === null) quota.classList.add("unlimited");
    quota.setAttribute("aria-hidden", "true");
    card.append(avatar, text, quota); group.append(card);
  }
  return group;
}
async function loadRequests() {
  const generation = ++requestReview.generation, client = requestClient();
  if (client !== requestReview.client) { requestReview.destination = ""; requestReview.destinationId = ""; }
  const result = await api("requests/review?" + new URLSearchParams({client_id: client}));
  if (generation !== requestReview.generation || client !== requestClient()) return;
  requestReview.queue = result.queue || []; requestReview.rows = result.requests; requestReview.members = result.members;
  requestReview.margin = result.margin; requestReview.client = client;
  requestReview.picks.clear(); requestReview.wishResults.clear(); requestReview.storage = null; requestReview.storageKey = "";
  renderRequests();
}
function renderRequests() {
  const root = $("view-requests"); root.replaceChildren();
  const stats = requestNode("section", undefined, "request-stats"); stats.id = "request-capacity";
  root.append(stats, requestMembers());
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
    if (!rows.some(r => r.id === requestReview.selected)) requestReview.selected = rows[0]?.id || "";
    for (const row of rows) {
      const button = requestButton(undefined, () => {requestReview.selected = row.id; drawQueue();}, "request-row");
      button.setAttribute("aria-pressed", String(row.id === requestReview.selected));
      const image = requestCover(row); if (image) button.append(image);
      const title = requestNode("span");
      title.append(requestNode("strong", row.title), requestNode("small", row.requester), requestNode("small", requestState(row.state)));
      button.append(title); list.append(button);
    }
    const row = rows.find(r => r.id === requestReview.selected);
    inspector.hidden = !row;
    if (row) requestInspector(inspector, row);
    else { list.append(requestNode("p", say("No Requests here.", "Aucune demande ici."))); requestCapacity([]); void loadRequestStorage(); }
  }
  drawQueue();
}
function requestInspector(panel, row) {
  const hero = requestNode("header", undefined, "request-hero");
  const image = requestCover(row); if (image) hero.append(image);
  const text = requestNode("div"), catalogue = row.catalogue || {};
  text.append(requestNode("small", `${row.requester} · ${requestState(row.state)}`), requestNode("h3", [row.title, row.year].filter(Boolean).join(" ")));
  const age = catalogue.age_rating?.rating || (typeof catalogue.age_rating === "string" ? catalogue.age_rating : "");
  const meta = [catalogue.genre, catalogue.duration && `${catalogue.duration} min`, age].filter(Boolean).join(" · ");
  if (meta) text.append(requestNode("small", meta));
  if (catalogue.description) text.append(requestNode("p", catalogue.description));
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
  if (!row.film && row.state === "pending") {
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
      if (selected?.catalogue && row.kind === "wish") {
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
