"use strict";
/* Requests and Wishes, the Member's side (layout B of docs/specs/members-media): "Ask the
   owner" instead of Download on a tracker film, "Make a wish", and a drawer ("Mes demandes", opened
   from the notifications bell of Médias' bar) that lists each Request and Wish with its state and the approver's note.
   The server checks the Permissions and caps again; hiding is only presentation. */
const requests = {rows: [], follows: [], following: [], household: [], quota: null, unread: 0, loaded: false, timer: 0, sequence: 0};
const requestPermission = name => state.setup?.owner === false && (state.setup.permissions || []).includes(name);
// An account holder (the Owner too, on the Web) also answers the asks of their Viewers. Without
// Members there is nobody to ask, and the server has no such route.
const requestsHolder = () => !!state.setup?.web && !!state.setup.members && !state.setup.viewer && (state.setup.owner || requestPermission("request"));
const requestsShown = () => requestPermission("request") || requestPermission("wish") || requestsHolder();
const requestStates = () => ({
  pending: [say("Pending", "En attente"), "wait"], accepted: [say("Accepted", "Acceptée"), ""], sent: [say("Accepted", "Acceptée"), ""],
  send_failed: [say("Waiting to be sent", "En attente d’envoi"), "wait"], downloading: [say("Downloading", "En téléchargement"), ""],
  available: [say("In Media", "Dans Médias"), ""], refused: [say("Refused", "Refusée"), "no"],
  cancelled: [say("Cancelled", "Annulée"), "no"], expired: [say("Expired", "Expirée"), "no"],
});
function requestState(row) {
  if (row.origin === "wish" && row.state === "pending") return [say("Wish · pending", "Vœu · en attente"), "wait"];
  return requestStates()[row.state] || [row.state, ""];
}
const requestSize = bytes => `${Math.max(0, Math.floor(bytes / 1e9))} ${say("GB", "Go")}`;
const requestDay = seconds => new Date(seconds * 1000).toLocaleDateString(language === "fr" ? "fr-FR" : "en-GB", {weekday: "long", day: "numeric", month: "long"});
// The request still open for a Tracker Film, if any.
const requestFor = film => requests.rows.find(row => row.film === film && !["refused", "cancelled", "expired"].includes(row.state));
// Why a new Request would be refused, or "" while the caps allow one of this size.
function requestBlocked(size = 0) {
  const quota = requests.quota;
  if (!quota) return "";
  if (quota.pending_left === 0) return say("Too many Requests are waiting for an answer: wait until one is answered.", "Trop de demandes attendent une réponse : attendez qu’une soit traitée.");
  if (quota.requests_left === 0) return say(`Weekly quota reached. Next Request possible on ${requestDay(quota.reset)}.`, `Quota atteint cette semaine. Prochaine demande possible ${requestDay(quota.reset)}.`);
  if (quota.bytes_left !== null && size > quota.bytes_left) return say(`Only ${requestSize(quota.bytes_left)} left this week. More on ${requestDay(quota.reset)}.`, `Il ne reste que ${requestSize(quota.bytes_left)} cette semaine. Davantage ${requestDay(quota.reset)}.`);
  return "";
}
function requestQuotaLine(size = 0) {
  const blocked = requestBlocked(size), quota = requests.quota || {};
  if (blocked) return element("p", blocked, "media-quota full");
  const parts = [];
  if (quota.requests_left !== null && quota.requests_left !== undefined) parts.push(say(`${quota.requests_left} Request${quota.requests_left > 1 ? "s" : ""}`, `${quota.requests_left} demande${quota.requests_left > 1 ? "s" : ""}`));
  if (quota.bytes_left !== null && quota.bytes_left !== undefined) parts.push(requestSize(quota.bytes_left));
  if (!parts.length) return element("p", say("No weekly limit on your Requests.", "Pas de limite hebdomadaire à vos demandes."), "media-quota");
  return element("p", say(`You have ${parts.join(" and ")} left this week.`, `Il vous reste ${parts.join(" et ")} cette semaine.`), "media-quota");
}
async function requestsLoad(result) {
  if (!requestsShown()) return;
  const sequence = ++requests.sequence;
  const [found, follows] = await Promise.all([
    result || api("requests"), requestPermission("request") ? api("member-follows") : {follows: []}
  ]);
  if (sequence !== requests.sequence) return; // a later answer is on its way
  const before = new Map(requests.rows.map(row => [row.id, row.state]));
  const fresh = found.requests.filter(row => row.unread && requests.loaded && before.get(row.id) !== row.state);
  Object.assign(requests, {follows: follows.follows, following: found.following || [], rows: found.requests, household: found.household || [], quota: found.quota, unread: found.unread, loaded: true});
  // A new answer shows a short notice, then waits in the drawer until it is seen.
  for (const row of fresh) toast(`${row.title} · ${requestState(row)[0]}${row.answer ? ` · « ${row.answer} »` : ""}`);
  requestsWatch();
  if (!$("media-requests").hidden) requestsDrawer();
  if (fresh.length) { mediaRenderFeature(); mediaRenderHome(); }
  if (exploreOn()) exploreBadges();
}
function requestsWatch() {
  if (!requestsShown()) $("media-requests").hidden = true;
  clearInterval(requests.timer);
  // Answers come from the approvers; look for them while Médias is open.
  if (requestsShown()) requests.timer = setInterval(() => { if (state.view === "media") guard(() => requestsLoad()); }, 60000);
}
function requestsDrawer() {
  const root = $("media-requests"), header = element("div", undefined, "media-home-row-header");
  header.append(element("h2", say("My Requests", "Mes demandes")), button(say("Close", "Fermer"), () => { root.hidden = true; }, "quiet"));
  // A refresh that comes while a title is typed leaves the cursor where it was.
  const typed = document.activeElement?.closest?.("#media-requests .media-titles input"), cursor = typed && [typed.selectionStart, typed.selectionEnd];
  root.replaceChildren(header);
  if (requestPermission("request")) root.append(requestQuotaLine());
  if (requestTitleTypes().length) root.append(requestTitleSearch());
  if (typed) { const input = root.querySelector(".media-titles input"); input?.focus({preventScroll: true}); input?.setSelectionRange(...cursor); }
  if (requests.follows.length) root.append(requestMyFollows());
  if (requests.household.length) root.append(householdSection());
  if (!requests.rows.length && state.setup?.owner === false) root.append(element("p", say("Your Requests will appear here.", "Vos demandes apparaîtront ici."), "media-row-note"));
  for (const row of requests.rows) {
    const item = element("div", undefined, `media-request${row.unread ? " unread" : ""}`), copy = element("div");
    const [label] = requestState(row);
    copy.append(element("strong", [row.title, row.year].filter(Boolean).join(" · ")), element("small", `${label} · ${mediaAge(row.updated)}`));
    if (row.origin === "wish" || row.origin === "follow") {
      const origin = row.origin === "wish" ? say("Wish", "Souhait") : say("Follow", "Suivi");
      copy.firstChild.append(" ", element("span", origin, "media-origin-tag"));
    }
    if (row.answer) copy.append(element("p", `${row.answered_by || say("The owner", "Le propriétaire")} : « ${row.answer} »`, "media-request-note"));
    if (row.state === "pending") copy.append(button(say("Cancel the Request", "Annuler la demande"), () => requestCancel(row), "quiet"));
    item.append(mediaArt({title: row.title}), copy); root.append(item);
  }
  if (requestPermission("wish") && !requestTitleTypes().length) {
    const actions = element("div", undefined, "media-feature-actions");
    actions.append(button(say("Make a wish", "Faire un vœu"), requestWishDialog, "media-secondary")); root.append(actions);
  }
  // A Member tells the owner about a problem: Décrire only, the owner adds the logs (ADR-0038).
  if (state.setup?.owner === false && state.setup.web && !state.setup.viewer) {
    const report = element("div", undefined, "media-feature-actions");
    report.append(button(say("Report a problem", "Signaler un problème"), () => TLReport.open({member: true, call: api, save() {}, open() {}, fail: error => toast(error.message, "bad")}), "media-secondary"));
    root.append(report);
  }
}
// "Household asks": what a Viewer on a Shared Screen asks for, above the holder's own Requests.
function householdSection() {
  const box = element("section", undefined, "media-household");
  box.append(element("h3", say("My household's asks", "Demandes de mon foyer")));
  for (const ask of requests.household) {
    const item = element("div", undefined, "media-request"), copy = element("div");
    const where = [ask.viewer, ask.screen].filter(Boolean).join(" · ");
    const states = {pending: say("waiting", "en attente"), accepted: state.setup.owner ? say("accepted", "acceptée") : say("accepted, asked of the owner", "acceptée, demandée au propriétaire"), refused: say("refused", "refusée")};
    copy.append(element("strong", [ask.title, ask.year].filter(Boolean).join(" · ")), element("small", `${where} · ${states[ask.state] || ask.state}`));
    if (ask.state === "pending") {
      if (!state.setup.owner) copy.append(requestQuotaLine(ask.size));
      const actions = element("div", undefined, "media-feature-actions");
      actions.append(button(say("Accept", "Accepter"), () => guard(() => householdAnswer(ask, true)), "media-primary"), button(say("Refuse", "Refuser"), () => householdRefuse(ask, actions), "media-secondary"));
      copy.append(actions);
    } else if (ask.state === "accepted" && state.setup.owner) copy.append(button(say("Choose the release", "Choisir la release"), () => guard(() => filmsReleases({film: ask.film})), "quiet"));
    item.append(mediaArt({id: `film-${ask.film}`, title: ask.title, kind: "video", artwork_url: "tracker"}), copy); box.append(item);
  }
  return box;
}
async function householdAnswer(ask, accept, note = "") {
  await api(`household-asks/${encodeURIComponent(ask.id)}/${accept ? "accept" : "refuse"}`, accept ? {} : {note});
  await requestsLoad(); requestsDrawer();
  if (accept) {
    toast(state.setup.owner ? say(`${ask.title} accepted: choose its release.`, `${ask.title} accepté : choisissez sa release.`) : say(`${ask.title} asked of the owner`, `${ask.title} demandé au propriétaire`));
    // On the Owner's own account there is no Request: the release is chosen and downloaded here.
    if (state.setup.owner) { $("media-requests").hidden = true; await filmsReleases({film: ask.film}); }
  }
}
// "Refuse" asks for a word for the Viewer, optional.
function householdRefuse(ask, actions) {
  const note = element("input"); note.maxLength = 500; note.placeholder = say("A word for them (optional)", "Un mot pour lui ou elle (facultatif)"); note.setAttribute("aria-label", note.placeholder);
  const send = button(say("Send the refusal", "Envoyer le refus"), () => guard(() => householdAnswer(ask, false, note.value)), "media-secondary");
  actions.replaceChildren(note, send); note.focus();
}
// A Viewer's side: whom it asks, and where each ask stands.
const household = {asks: [], holder: "", can: false, timer: 0};
async function householdLoad() {
  if (!state.setup?.viewer) return;
  const found = await api("household-asks");
  Object.assign(household, {asks: found.asks, holder: found.holder, can: found.can_ask});
  clearInterval(household.timer);
  household.timer = setInterval(() => { if (state.view === "media") guard(householdLoad); }, 60000);
  mediaRenderFeature(); mediaRenderHome();
}
const householdFor = film => household.asks.find(ask => ask.film === film && ask.state !== "cancelled");
const householdName = () => household.holder || say("the owner", "le propriétaire");
function householdState(ask) {
  const who = householdName();
  if (ask.state === "pending") return [say(`Waiting for ${who}`, `En attente de ${who}`), "wait"];
  if (ask.state === "refused") return [say(`${who} refused`, `${who} a refusé`), "no"];
  if (ask.request_state && ask.request_state !== "pending") return requestStates()[ask.request_state] || [ask.request_state, ""];
  return [household.holder ? say(`${who} asked the owner`, `${who} l’a demandé au propriétaire`) : say("Accepted", "Accepté"), ""];
}
function householdActions(row, copy, actions) {
  const ask = householdFor(row.film);
  if (ask) {
    const [label, tone] = householdState(ask), line = element("div", undefined, "media-request-state");
    line.append(element("span", label, `media-poster-badge ${tone}`), element("span", ask.state === "refused" && ask.note ? `« ${ask.note} »` : ""));
    copy.append(line);
    if (ask.state === "pending") actions.append(button(say("Cancel the ask", "Annuler la demande"), () => guard(async () => { await api(`household-asks/${encodeURIComponent(ask.id)}/cancel`, {}); await householdLoad(); }), "media-secondary"));
  } else if (household.can) {
    copy.append(element("p", say(`${householdName()} decides, then asks the owner.`, `${householdName()} décide, puis demande au propriétaire.`), "media-quota"));
    actions.append(button(say(`Ask ${householdName()}`, `Demander à ${householdName()}`), () => guard(async () => {
      await api("household-asks", {film: row.film});
      toast(say(`Ask sent for ${row.title}`, `Demande envoyée pour ${row.title}`));
      await householdLoad();
    }), "media-primary"));
  }
  copy.append(actions);
}
async function requestsOpen() {
  const root = $("media-requests");
  if (!root.hidden) { root.hidden = true; return; }
  root.hidden = false; requestsDrawer();
  // Opening the drawer shows the latest answers, and they are seen.
  await requestsLoad();
  if (requests.unread) await requestsLoad(await api("requests/seen", {}));
  root.querySelector("button")?.focus();
}
async function requestCancel(row) {
  await api(`requests/${encodeURIComponent(row.id)}/cancel`, {});
  toast(say("Request cancelled", "Demande annulée"));
  await requestsLoad(); mediaRenderFeature(); mediaRenderHome();
}
// The Tracker Film's panel for a Member: "Ask the owner", or the state of their Request. The
// quota is checked against the release the owner pre-selected, shared with whoever asked too.
function mediaRequestActions(row, copy, actions) {
  const asked = requestFor(row.film);
  // The latest answer stays on the panel, a refusal's note included; asking again is allowed.
  const latest = asked || requests.rows.find(item => item.film === row.film && item.state !== "cancelled");
  if (latest) {
    const [label, tone] = requestState(latest), line = element("div", undefined, "media-request-state");
    const said = latest.answer ? `${latest.answered_by || say("The owner", "Le propriétaire")} : « ${latest.answer} »` : "";
    line.append(element("span", label, `media-poster-badge ${tone}`), element("span", latest.state === "pending" ? say(`Asked ${mediaAge(latest.created)}.`, `Demandé ${mediaAge(latest.created)}.`) : said));
    copy.append(line);
  }
  if (asked) {
    if (asked.state === "pending" && asked.shared_with) copy.append(element("p", say(`Asked together with ${asked.shared_with} other member${asked.shared_with > 1 ? "s" : ""}: ${mediaFileSize(asked.size)} count against your quota, your share of the ${mediaFileSize(asked.quoted)} pre-selected release.`, `Demandé avec ${asked.shared_with} autre${asked.shared_with > 1 ? "s" : ""} membre${asked.shared_with > 1 ? "s" : ""} : ${mediaFileSize(asked.size)} comptés sur votre quota, votre part des ${mediaFileSize(asked.quoted)} de la release pré-sélectionnée.`), "media-quota"));
    if (asked.state === "pending") actions.append(button(say("Cancel the Request", "Annuler la demande"), () => requestCancel(asked), "media-secondary"));
  } else {
    if (requestPermission("request")) {
      const blocked = requestBlocked(row.quote);
      const line = requestQuotaLine(row.quote);
      line.textContent += say(" The quota counts the release the owner pre-selected; if they choose a bigger one, it costs you nothing more.", " Le quota compte la release que le propriétaire a pré-sélectionnée ; s’il en choisit une plus lourde, cela ne vous coûte rien de plus.");
      copy.append(line);
      const ask = button(say("Ask the owner", "Demander au propriétaire"), async () => {
        ask.disabled = true;
        try {
          await api("requests", {film: row.film});
          toast(say(`Request sent for ${row.title}`, `Demande envoyée pour ${row.title}`));
        } finally { await requestsLoad(); mediaRenderFeature(); mediaRenderHome(); }
      }, "media-primary");
      ask.disabled = !!blocked; if (blocked) ask.title = blocked;
      actions.append(ask);
    }
    if (requestPermission("wish") && !requestTitleTypes().length) actions.append(button(say("Make a wish", "Faire un vœu"), () => requestWishDialog(), "media-secondary"));
  }
  copy.append(actions);
}
// The poster badge of a tracker film the Member asked for.
function mediaRequestBadge(item, art) {
  const heard = item.film && state.setup?.viewer && householdFor(item.film);
  if (heard) { const [label, tone] = householdState(heard); art.append(element("span", label, `media-poster-badge ${tone}`)); return; }
  const asked = item.film && requestsShown() && requestFor(item.film);
  if (!asked) return;
  const [label, tone] = requestState(asked);
  art.append(element("span", label, `media-poster-badge ${tone}`));
}
function requestWishDialog() {
  const dialog = $("media-wish"), form = element("form"), fields = {};
  form.method = "dialog";
  form.append(element("h2", say("Make a wish", "Faire un vœu")), element("p", say("A film you cannot find? The owner will look for the right release.", "Un film introuvable ? Le propriétaire cherchera la bonne release."), "media-row-note"));
  for (const [key, en, fr, tag] of [["title", "Title", "Titre", "input"], ["year", "Year (optional)", "Année (facultatif)", "input"], ["note", "A word for the owner", "Un mot pour le propriétaire", "textarea"]]) {
    const label = element("label", undefined, "media-wish-field"), input = document.createElement(tag);
    label.append(element("span", say(en, fr)), input); fields[key] = input; form.append(label);
  }
  fields.title.required = true; fields.title.maxLength = 200;
  fields.year.inputMode = "numeric"; fields.year.maxLength = 4; fields.year.pattern = "[0-9]{4}";
  fields.note.rows = 3; fields.note.maxLength = 500;
  const actions = element("div", undefined, "media-feature-actions"), send = element("button", say("Send the wish", "Envoyer le vœu"), "media-primary");
  send.type = "submit";
  actions.append(send, button(say("Cancel", "Annuler"), () => dialog.close(), "media-secondary"));
  form.append(actions);
  form.onsubmit = event => {
    event.preventDefault();
    guard(async () => {
      await api("wishes", {title: fields.title.value, year: fields.year.value, note: fields.note.value});
      dialog.close(); toast(say("Wish sent", "Vœu envoyé")); await requestsLoad();
    });
  };
  dialog.replaceChildren(form); dialog.showModal(); fields.title.focus();
}

const titleSearch = {type: "", query: "", rows: [], pending: false, timer: 0, version: 0, selected: new Map()};
function requestTitleTypes() {
  if (!requestPermission("request")) return [];
  const types = [];
  if (requestPermission("films")) types.push(["movie", say("Films", "Films")]);
  if (requestPermission("series") || requestPermission("anime")) types.push(["tv", say("Series", "Séries")]);
  return types;
}
function requestHelp(en, fr) {
  const box = document.createElement("span");
  box.innerHTML = TLInfo.html(say(en, fr), say("More info", "Plus d’infos"));
  return box.firstElementChild;
}
function autoFollowHelp() {
  return requestHelp("After approval each download counts towards your quota at its actual size, shared equally with the other members following the series. Downloads over quota wait for the approver. Stop following to end future downloads.", "Après validation, chaque téléchargement compte sur votre quota pour sa taille réelle, partagée à parts égales avec les autres membres qui suivent la série. Si votre quota ne suffit pas, le téléchargement attend le validateur. Arrêter le suivi arrête les téléchargements suivants.");
}
function requestTitleSearch() {
  const types = requestTitleTypes();
  if (!types.some(([type]) => type === titleSearch.type)) titleSearch.type = types[0][0];
  const box = element("section", undefined, "media-titles"), head = element("h3", say("Ask for a title", "Demander un titre"));
  head.append(" ", requestHelp("The approver chooses a release from the available sources. Its actual size counts towards your quota when approved.", "Le validateur choisit la release parmi les sources disponibles. Sa taille réelle compte sur votre quota à l’acceptation."));
  const tabs = element("div", undefined, "media-titles-tabs"), input = element("input"), list = element("div", undefined, "media-titles-list");
  input.type = "search"; input.value = titleSearch.query;
  input.placeholder = say("Search for a film or series", "Chercher un film ou une série"); input.setAttribute("aria-label", input.placeholder);
  function search() {
    clearTimeout(titleSearch.timer);
    const version = ++titleSearch.version;
    titleSearch.query = input.value;
    titleSearch.rows = []; titleSearch.selected.clear();
    const params = new URLSearchParams({q: input.value.trim(), type: titleSearch.type});
    titleSearch.pending = params.get("q").length >= 2;
    drawRequestTitles(list);
    if (!titleSearch.pending) return;
    titleSearch.timer = setTimeout(() => guard(async () => {
      try {
        const found = await api("requests/titles?" + params);
        if (version === titleSearch.version) titleSearch.rows = found.titles;
      } finally {
        if (version === titleSearch.version) {
          titleSearch.pending = false;
          const current = $("media-requests").querySelector(".media-titles-list");
          if (current) drawRequestTitles(current);
        }
      }
    }), 250);
  }
  for (const [type, label] of types) {
    const tab = button(label, () => {
      titleSearch.type = type;
      for (const node of tabs.children) node.setAttribute("aria-pressed", String(node === tab));
      search();
    }, "media-titles-tab");
    tab.setAttribute("aria-pressed", String(type === titleSearch.type)); tabs.append(tab);
  }
  input.oninput = search;
  box.append(head, tabs, input, list); drawRequestTitles(list); return box;
}
function drawRequestTitles(list) {
  list.replaceChildren();
  if (!titleSearch.rows.length) {
    if (titleSearch.query.trim().length >= 2) list.append(element("p", titleSearch.pending ? say("Searching…", "Recherche…") : say("No title found.", "Aucun titre trouvé."), "media-row-note"));
    return;
  }
  for (const title of titleSearch.rows) {
    const item = element("div", undefined, "media-title"), copy = element("div"), actions = element("div", undefined, "media-feature-actions");
    if (title.poster) {
      const img = element("img"); img.alt = ""; img.loading = "lazy"; img.referrerPolicy = "no-referrer";
      const url = new URL("api/requests/poster", environment.app_base);
      url.searchParams.set("path", title.poster); img.src = url.href; item.append(img);
    }
    copy.append(element("strong", [title.title, title.year && `(${title.year})`].filter(Boolean).join(" ")), element("p", title.overview, "media-title-overview"));
    const tv = title.type === "tv", key = tv ? `tv-${title.tmdb_id}` : `tmdb-${title.tmdb_id}`;
    const chosen = titleSearch.selected.get(key) || new Set();
    titleSearch.selected.set(key, chosen);
    const ask = button(say("Ask", "Demander"), async () => {
      const seasons = [...chosen].sort((a, b) => a - b);
      await api("requests/title", {tmdb_id: String(title.tmdb_id), type: title.type, seasons});
      titleSearch.selected.delete(key);
      toast(say(`Request sent for ${title.title}`, `Demande envoyée pour ${title.title}`));
      await requestsLoad();
    }, "media-primary");
    if (tv) {
      const chips = element("div", undefined, "media-season-chips");
      for (const season of title.season_numbers) {
        const already = !!requestFor(`${key}:${season}`);
        if (already) chosen.delete(season);
        const chip = button(say(`Season ${season}`, `Saison ${season}`), () => {
          if (chosen.has(season)) chosen.delete(season); else chosen.add(season);
          chip.setAttribute("aria-pressed", String(chosen.has(season)));
          ask.disabled = !chosen.size || !!requestBlocked();
        }, "media-season-chip");
        chip.disabled = already; chip.setAttribute("aria-pressed", String(already || chosen.has(season))); chips.append(chip);
      }
      copy.append(chips);
    }
    const asked = tv ? title.season_numbers.length > 0 && title.season_numbers.every(n => requestFor(`${key}:${n}`)) : !!requestFor(key);
    if (asked) ask.textContent = say("Asked", "Demandé");
    ask.disabled = asked || (tv && !chosen.size) || !!requestBlocked();
    actions.append(ask); copy.append(actions); item.append(copy); list.append(item);
  }
}
function requestMyFollows() {
  const box = element("section", undefined, "media-myfollows"), head = element("h3", say("My follows", "Mes suivis"));
  head.append(" ", autoFollowHelp()); box.append(head);
  for (const f of requests.follows) {
    const item = element("div", undefined, "media-request"), copy = element("div");
    copy.append(element("strong", [f.title, f.year].filter(Boolean).join(" · ")), element("small", f.episodes ? say("Episodes as they air", "Épisodes à la diffusion") : say("Complete seasons", "Saisons complètes")));
    const line = element("div", undefined, "media-request-state");
    const states = {pending: [say("Awaiting approval", "En attente de validation"), "wait"], active: [say("Active", "Actif"), ""], refused: [say("Refused", "Refusé"), "no"]};
    const [label, tone] = states[f.state] || [f.state, ""];
    line.append(element("span", label, `media-poster-badge ${tone}`));
    if (f.answer) line.append(element("span", f.answer));
    copy.append(line);
    if (f.waiting_for_approver > 0) copy.append(element("p", say(`Waiting for quota approval · ${f.waiting_for_approver}`, `Téléchargements en attente du validateur (quota atteint) · ${f.waiting_for_approver}`), "media-quota full"));
    if (f.state !== "refused") copy.append(button(say("Stop following", "Arrêter de suivre"), async () => {
      await api(`member-follows/${encodeURIComponent(f.id)}/stop`, {}); await requestsLoad(); mediaRenderFeature();
    }, "quiet"));
    item.append(mediaArt({title: f.title}), copy); box.append(item);
  }
  return box;
}
