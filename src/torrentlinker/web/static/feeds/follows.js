"use strict";
/* The Suivis tab of the RSS page, beside Abonnements (#245): one row per followed film, its state, its
   last search, the release found, and Valider / Ignorer / ⋯. The header holds the automatic-download
   default and the daily limits (#246). */
let TLKinds;
const feedFollow = { tab: "subs", filter: "all", kind: "all" }; // Proposé: kind = the kind filter (all, films, series, music, books, comics, adult)
// Proposé (#253-#255): a series follow is listed beside the films; its state is the one of the whole.
const feedFollowState = (f) => (TLKinds.isKind(f) ? TLKinds.stateOf(f) : TLFollow.isSeries(f) ? TLFollow.seriesState(f) : f.state);
const feedFollowFilters = () => [
  ["all", feedText("All", "Tous"), () => true],
  ["found", feedText("To review", "À valider"), (f) => feedFollowState(f) === "found"],
  ["waiting", feedText("Waiting", "En attente"), (f) => feedFollowState(f) === "waiting"],
  ["sent", feedText("Sent", "Envoyés"), (f) => feedFollowState(f) === "sent"],
  ["library", feedText("In the library", "Dans la bibliothèque"), (f) => feedFollowState(f) === "library"],
];
// Remove the private view immediately, including any edit sheet or action notice.
function leaveAdultFollows() {
  document.querySelectorAll("[data-adult-follow]").forEach(node => node.remove());
  if (feedFollow.kind !== "adult") return false;
  ++loadSequence;
  feedFollow.kind = "all";
  TLKinds = undefined;
  $("follows-body")?.remove();
  return true;
}
// Called by loadFeeds once the side head is drawn; true when the Suivis tab took the page over.
async function feedFollowsHook(sequence) {
  const head = $("feeds-side-head");
  const kinds = followKindsPanel();
  const [coreError] = await Promise.all([
    TLFollow.load().then(() => null, error => error.message),
    kinds.refresh(feedFollow.tab === "follows" && feedFollow.kind === "adult"),
  ]);
  if (sequence !== loadSequence) return true;
  if (feedFollow.kind === "adult" && !kinds.adultOn()) leaveAdultFollows();
  TLKinds = kinds;
  const list = coreError ? kinds.all() : [...TLFollow.list(), ...TLFollow.seriesList(), ...kinds.all()];
  const toValidate = list.filter((f) => feedFollowState(f) === "found").length;
  const tabs = element("div", undefined, "follow-tabs");
  tabs.setAttribute("role", "tablist");
  const tab = (id, label, extra) => {
    const b = element("button", label, "follow-tab");
    b.type = "button"; b.setAttribute("role", "tab"); b.setAttribute("aria-selected", String(feedFollow.tab === id)); b.dataset.tab = id;
    if (extra) b.append(element("span", String(extra), "follow-tab-count"));
    b.onclick = () => { if (id !== "follows") leaveAdultFollows(); feedFollow.tab = id; feedFollow.filter = "all"; loadFeeds(); };
    return b;
  };
  tabs.append(tab("subs", feedText("Subscriptions", "Abonnements")), tab("follows", feedText("Follows", "Suivis"), toValidate));
  head.firstElementChild.replaceWith(tabs);
  if (feedFollow.tab !== "follows") { $("follows-body")?.remove(); return false; }
  head.lastElementChild.hidden = true; // « Nouvel abonnement » does not apply here
  $("feeds-community").hidden = true; $("feeds-empty").hidden = true; $("feeds-body").hidden = true;
  const kindTest = (f) => feedFollow.kind === "all" || TLKinds.kindOfRow(f) === feedFollow.kind;
  $("feeds-sidebar").replaceChildren(...feedFollowFilters().map(([id, label, test]) => {
    const b = element("button", undefined, "feed-row");
    b.type = "button"; b.setAttribute("aria-current", String(feedFollow.filter === id));
    const n = list.filter(test).filter(kindTest).length; // Proposé: counts follow the kind filter
    b.append(element("span", label, "feed-row-name"), element("span", "", "feed-row-detail muted"), element("span", n ? String(n) : "", "feed-row-badge" + (id === "found" && n ? " has-unread" : "")));
    b.onclick = () => { feedFollow.filter = id; loadFeeds(); };
    return b;
  }));
  feedFollowsBody(list.filter(kindTest), toValidate, list, coreError);
  return true;
}
function feedFollowsBody(list, toValidate, every, coreError) {
  let body = $("follows-body");
  if (!body) { body = element("div", undefined, "follows-body"); body.id = "follows-body"; document.querySelector(".feed-main").append(body); }
  const [, label, test] = feedFollowFilters().find(([id]) => id === feedFollow.filter), rows = list.filter(test);
  const titles = element("div", undefined, "feed-titles");
  titles.append(
    element("h2", feedFollow.filter === "all" ? feedText("Follows", "Suivis") : label),
    element("p", (() => { const n = (k) => every.filter((f) => TLKinds.kindOfRow(f) === k).length, others = n("music") + n("books") + n("comics") + n("adult"); return feedText(`${n("films")} followed films · ${n("series")} series${others ? ` · ${others} others` : ""}${toValidate ? ` · ${toValidate} to review` : ""}`, `${n("films")} films suivis · ${n("series")} séries${others ? ` · ${others} autres` : ""}${toValidate ? ` · ${toValidate} à valider` : ""}`); })(), "muted"),
  );
  const info = element("span");
  info.innerHTML = TLInfo.html(feedText(
    "A follow is the Owner’s wish to have a film or a series: it looks on every Indexer (the c411 Catalogue, RSS, paced searches) and waits for your approval, or sends the best verified release on its own when Download automatically is on. You follow a film or a series from Médias.",
    "Un suivi est la volonté de l’Owner d’avoir un film ou une série : il cherche sur tous les Indexers (Catalogue c411, RSS, recherches espacées) et attend votre validation, ou envoie seul la meilleure release vérifiée si Télécharger automatiquement est actif. On suit un film ou une série depuis Médias."), feedText("More info", "Plus d’infos"));
  const header = element("div", undefined, "feed-header");
  header.append(titles, info.firstChild, TLKinds.newButton(feedFollow.kind)); // Proposé: Suivre… and the kind filter
  body.replaceChildren(header, TLKinds.kindBar(every, feedFollow.kind, id => { if (id !== "adult") leaveAdultFollows(); feedFollow.kind = id; loadFeeds(); }));
  if (!coreError) body.append(TLFollow.globalBar());
  const errors = TLKinds.loadErrors(feedFollow.kind);
  if (coreError && ["all", "films", "series"].includes(feedFollow.kind))
    errors.unshift(feedText("Films and series", "Films et séries") + " · " + coreError);
  for (const detail of errors) {
    const notice = element("p", feedText("Could not load follows", "Impossible de charger les suivis") + " · " + detail);
    notice.setAttribute("role", "alert");
    body.append(notice);
  }
  const wrap = element("div", undefined, "table-wrap"), table = element("table"), thead = element("thead"), hr = element("tr");
  for (const h of [feedText("Title", "Titre"), feedText("State", "État"), feedText("Release found", "Release trouvée"), ""]) hr.append(element("th", h));
  thead.append(hr); table.append(thead);
  const tbody = element("tbody");
  if (!rows.length && !errors.length) { const tr = element("tr"), td = element("td", feedText("No follow here.", "Aucun suivi ici."), "muted"); td.colSpan = 4; tr.append(td); tbody.append(tr); }
  for (const f of rows) {
    const series = TLFollow.isSeries(f);
    const tr = element("tr"); tr.dataset.follow = f.id;
    if (TLKinds.isKind(f)) {
      const cells = { film: element("td"), stateCell: element("td"), releaseCell: element("td"), actions: element("td", undefined, "follow-row-actions") };
      TLKinds.fillRow(f, cells); cells.actions.append(feedIconMenu(TLKinds.menuItems(f)));
      tr.append(cells.film, cells.stateCell, cells.releaseCell, cells.actions); tbody.append(tr); continue;
    }
    const film = element("td"), cell = element("div", undefined, "follow-film"), name = element("div");
    const title = element("strong", f.title); if (series) title.append(element("span", feedText("Series", "Série"), "follow-kind"));
    name.append(title, element("div", `${f.year} · ${TLFollow.libraryName(f.library)}${f.auto ? feedText(" · auto", " · auto") : ""}`, "muted"));
    cell.append(TLFollow.posterNode(f), name); film.append(cell);
    const stateCell = element("td"), releaseCell = element("td"), actions = element("td", undefined, "follow-row-actions");
    stateCell.append(TLFollow.badge(f));
    if (TLFollow.failLine(f)) { const why = element("div", TLFollow.failLine(f), "follow-failed"); why.title = TLFollow.failLine(f); stateCell.append(why); }
    if (series) {
      stateCell.append(TLFollow.seasonChips(f)); // a chip per season
      const found = f.targets.filter((t) => t.state === "found");
      if (found.length > 1) {
        // several targets: each release carries its own Valider / Ignorer on its line
        for (const t of found) { const line = element("div", undefined, "follow-target-row"); line.append(TLFollow.targetLine(f, t), TLFollow.seriesReview(f, t)); releaseCell.append(line); }
      } else {
        for (const t of found) { releaseCell.append(TLFollow.targetLine(f, t)); actions.append(TLFollow.seriesReview(f, t)); }
      }
      if (!found.length) releaseCell.append(element("span", TLFollow.seriesNote(f), "muted"));
    } else {
      stateCell.append(element("div", f.last_search ? feedText("Search ", "Recherche ") + TLFollow.ago(f.last_search) : feedText("Not searched yet", "Pas encore cherché"), "muted follow-last"));
      const line = TLFollow.foundLine(f);
      if (line) releaseCell.append(line); else releaseCell.append(element("span", TLFollow.stateNote(f), "muted"));
      if (f.state === "found") actions.append(TLFollow.review(f));
    }
    actions.append(feedIconMenu(TLFollow.menuItems(f)));
    tr.append(film, stateCell, releaseCell, actions);
    tbody.append(tr);
  }
  table.append(tbody); wrap.append(table); body.append(wrap);
}
document.addEventListener("follows-changed", () => { if (environment.active) loadFeeds(); });
