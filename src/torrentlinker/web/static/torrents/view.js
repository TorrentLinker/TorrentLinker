let queryTimer;
const sizeUnits = { sizeMin: "GiB", sizeMax: "GiB" };
const $ = (id) => document.getElementById(id),
  q = new URLSearchParams(location.search);
let lang = "en",
  mode = q.get("mode") || "desktop",
  theme = q.get("theme") || "dark",
  scenario = "loading",
  windowStart = 0, // place in the whole list of the first loaded row
  allMatching = false, // the head box is ticked: the selection is every match
  allSignature = "",
  focus = "",
  tab = "summary",
  selected = new Set(),
  query = "",
  hashes = [], // only these torrents, when RSS opens Torrents on the ones a feed has in a client
  filters = { state: "", category: "", tracker: "", tag: "" },
  client = "all",
  sortKey = "name",
  sortDir = 1,
  metrics = {
    scope: "",
    sizeMin: "",
    sizeMax: "",
    noteMin: "",
    zenMin: "",
    weightMin: "",
    seedMax: "",
    daysMin: "",
  };
const t = (fr, en) => (lang === "fr" ? fr : en);
const escape = (s) =>
  String(s).replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const cols = {
  client: true,
  size: true,
  progress: true,
  down: true,
  up: true,
  ratio: true,
  note: true,
  zen: true,
  weight: false,
  seeds: false,
  seedtime: false,
};
const labels = {
  client: () => t("Client", "Client"),
  size: () => t("Taille", "Size"),
  progress: () => t("Progression", "Progress"),
  down: () => t("Réception", "Download"),
  up: () => t("Envoi", "Upload"),
  ratio: () => t("Ratio", "Ratio"),
  note: () => t("Note c411", "c411 Note"),
  zen: () => t("≈ Zen / jour", "≈ Zen / day"),
  weight: () => t("Poids", "Weight"),
  seeds: () => t("Sources / pairs", "Seeders / peers"),
  seedtime: () => t("Durée de seed", "Seed time"),
};
let data = [],
  snapshot = {
    total: 0,
    clients: [],
    trackers: [],
    categories: [],
    tags: [],
    summary: {},
    capabilities: {},
  },
  rowCache = new Map(); // the loaded rows and the one in the details
// A torrent is named « client:hash » everywhere on this page.
const itemOf = (id) => ({ client_id: id.slice(0, -41), hash: id.slice(-40) });
function sortHeader(k, label) {
  return `<th aria-sort="${sortKey === k ? (sortDir === 1 ? "ascending" : "descending") : "none"}"><button class="sort-head" data-sort="${k}">${label} <span aria-hidden="true">${sortKey === k ? (sortDir === 1 ? "↑" : "↓") : "↕"}</span></button></th>`;
}
function metricControls() {
  return TLTorrentFilters.metrics({ metrics, sizeUnits, language: lang });
}

const count = (n) => n.toLocaleString(lang === "fr" ? "fr-FR" : "en-US");
// The head box is ticked only while the selection is every torrent the filters match.
const everyMatch = () => allMatching && snapshot.total > 0 && selected.size === snapshot.total;

// A replaced film's old release, kept seeding until its "Fin du partage" rule is met (#204).
function endingBadge(rule) {
  if (!rule) return "";
  const parts = [];
  if (rule.use_time) parts.push(rule.hours % 24 === 0 ? `${rule.hours / 24} ${t("j", "d")}` : `${rule.hours} h`);
  if (rule.use_ratio) parts.push(`ratio ${rule.ratio}`);
  const text = !parts.length ? t("sans attente", "no wait") : parts.join(parts.length === 2 ? (rule.combine === "all" ? t(" et ", " and ") : t(" ou ", " or ")) : "");
  const label = `${t("en fin de partage", "ending its share")} · ${t("règle", "rule")} : ${escape(text)}`;
  return ` <span class="ending-badge" title="${label}">${label}</span>`;
}
function stateText(s) {
  return {
    seeding: t("En partage", "Seeding"),
    paused: t("En pause", "Paused"),
    downloading: t("Téléchargement", "Downloading"),
    checking: t("Vérification", "Checking"),
    error: t("Erreur", "Error"),
    other: t("Autre", "Other"),
  }[s];
}
function notify(s, kind = "bad") {
  TLToast.show(s, kind);
}

// What the page shows beside the list: the ⋯ menu, the filters, the details of one torrent.
const listUi = { menu: false, filters: false, detail: false };
const STATE_ICON = { seeding: "▲", downloading: "▼", paused: "❚❚", checking: "↻", error: "!", other: "•" };
const phoneList = matchMedia("(max-width: 720px)");
// The details already say the rest: beside them the list keeps the columns that move.
const besideDetail = ["client", "size", "progress", "down", "up"];
const columnsShown = () =>
  Object.keys(cols).filter((k) => cols[k] && (k !== "client" || client === "all") && (!listUi.detail || besideDetail.includes(k)));
const activeFilters = () =>
  [...Object.values(filters), ...Object.values(metrics)].filter((v) => v !== "").length + (unreg.on ? 1 : 0) + (hashes.length ? 1 : 0);
const speed = (n) => formatBytes(n) + "/s";
const cellOf = {
  client: (r) => escape(r.client),
  size: (r) => formatBytes(r.raw.size),
  progress: (r) => `${r.progress}%<div class="progress"><i style="width:${r.progress}%"></i></div>`,
  down: (r) => (r.raw.download ? speed(r.raw.download) : "—"),
  up: (r) => (r.raw.upload ? speed(r.raw.upload) : "—"),
  ratio: (r) => r.ratio.toFixed(2),
  note: (r) => (r.note == null ? "—" : r.note.toFixed(2)),
  zen: (r) => (r.zen == null ? "—" : "≈ " + r.zen.toFixed(2)),
  weight: (r) => (r.weight == null ? "—" : r.weight.toFixed(3)),
  seeds: (r) => `${peerText(r.raw.seeds, r.raw.total_seeds)} / ${peerText(r.raw.peers, r.raw.total_peers)}`,
  seedtime: (r) => `${r.seedtime.toFixed(1)} ${t("jours", "days")}`,
};
function rowHtml(r) {
  const id = escape(r.id), name = escape(r.name), state = stateText(r.state), unfinished = r.progress < 100;
  const speeds = [r.raw.download ? "↓ " + speed(r.raw.download) : "", r.raw.upload ? "↑ " + speed(r.raw.upload) : ""].filter(Boolean).join(" ");
  // On a phone the row is a card: these facts stand for the columns.
  const facts = [state + (unfinished ? ` ${r.progress}%` : ""), formatBytes(r.raw.size), speeds || `ratio ${r.ratio.toFixed(2)}`, client === "all" ? escape(r.client) : "", r.raw.ending ? t("en fin de partage", "ending its share") : ""].filter(Boolean).join(" · ");
  return `<tr data-row="${id}" class="${listUi.detail && focus === r.id ? "active" : ""}"><td><input data-select="${id}" type="checkbox" ${selected.has(r.id) ? "checked" : ""} aria-label="${name}"></td><td class="name"><div class="row-main"><span class="state-icon state-${escape(r.state)}" role="img" aria-label="${state}" title="${state}">${STATE_ICON[r.state] || "•"}</span><button class="link" data-open="${id}" title="${name}" aria-label="${name}">${name.replace(/([.-])/g, "$1<wbr>")}</button>${endingBadge(r.raw.ending)}<small class="row-category">${escape(r.category)}</small></div><small class="row-facts">${facts}</small>${unfinished ? `<div class="progress row-progress"><i style="width:${r.progress}%"></i></div>` : ""}</td>${columnsShown().map((k) => `<td>${cellOf[k](r)}</td>`).join("")}</tr>`;
}
// Only the rows around the visible ones are in the page; empty space stands for the others.
const drawn = { start: 0, total: 0, rows: [], body: null };
const spaceRow = (rows) => (rows > 0 ? `<tr class="space" aria-hidden="true"><td colspan="${2 + columnsShown().length}" style="height:${rows * rowHeight()}px"></td></tr>` : "");
function drawRows() {
  const body = $("list-rows");
  if (!body) return;
  const rows = data.map(rowHtml), active = document.activeElement,
    kept = body.contains(active) ? ["select", "open"].find((k) => active.dataset[k]) : "",
    key = kept && active.dataset[kept];
  if (drawn.body === body && drawn.start === windowStart && drawn.total === snapshot.total && drawn.rows.length === rows.length) {
    const lead = windowStart > 0 ? 1 : 0;
    rows.forEach((html, i) => { if (html !== drawn.rows[i]) body.rows[i + lead].outerHTML = html; });
  } else {
    const fill = () => {
      body.innerHTML = spaceRow(windowStart) + rows.join("");
      $("list-rest").innerHTML = spaceRow(snapshot.total - windowStart - rows.length);
    };
    fill();
    if (measureRows()) fill();
    if (!rows.length) body.innerHTML = `<tr><td colspan="${2 + columnsShown().length}" class="empty">${t("Aucun torrent pour ces filtres.", "No torrents match these filters.")}</td></tr>`;
  }
  Object.assign(drawn, { start: windowStart, total: snapshot.total, rows, body });
  if (kept && document.activeElement !== active)
    body.querySelector(`[data-${kept}="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
}
// Every row has the same height, measured once drawn: the reader's own text size changes it.
let measured = 0;
const rowHeight = () => measured || (phoneList.matches ? 80 : 40);
function measureRows() {
  const rows = document.querySelectorAll("#list-rows tr[data-row]");
  if (!rows.length) return false;
  const height = (rows[rows.length - 1].getBoundingClientRect().bottom - rows[0].getBoundingClientRect().top) / rows.length;
  if (!height || Math.abs(height - rowHeight()) < 0.05) return false;
  measured = height;
  return true;
}
function statusLine() {
  const s = snapshot.summary, all = s.count || 0, shown = snapshot.total;
  const total = shown === all ? `${count(all)} torrents` : phoneList.matches ? `${count(shown)} / ${count(all)}` : t(`${count(shown)} sur ${count(all)} torrents`, `${count(shown)} of ${count(all)} torrents`);
  return `<span class="grow" id="list-count">${total}</span><span>↓ <b>${speed(s.download || 0)}</b></span><span>↑ <b>${speed(s.upload || 0)}</b></span>${moveStatus()}`;
}
// What the page shows around the rows; while it stays the same, a refresh only touches the rows.
const frameKey = () =>
  JSON.stringify([lang, theme, client, scenario, scenario === "normal" ? "" : lastError, cols, filters, metrics, sizeUnits, sortKey, sortDir, listUi, unreg.on, repl.on, gone.on, selected.size, !!pendingSelection, everyMatch(), snapshot.categories, snapshot.trackers, snapshot.tags, snapshot.total]);
let paintedKey = "", pickedCount = 0;
function refreshPage() {
  if (!$("list-rows") || frameKey() !== paintedKey) return render();
  // Typing sets the search at once; another page or « Effacer les filtres » can change it too.
  if ($("query").value !== query) $("query").value = query;
  drawRows();
  $("list-status").innerHTML = statusLine();
  // The file list is read from the client: it is read again when opened, not with every refresh.
  if (listUi.detail && tab === "summary") inspect();
}
function paint() {
  const picking = selected.size > 0 || !!pendingSelection, off = picking ? "" : "disabled", active = activeFilters();
  const item = (id, text) => `<button type="button" role="menuitem" id="${id}">${text}</button>`;
  const sorts = { name: () => t("Nom", "Name"), ...labels };
  const all = t(`Tout sélectionner (${count(snapshot.total)})`, `Select all (${count(snapshot.total)})`);
  const picked = pendingSelection
    ? t("Sélection en cours…", "Selecting…")
    : `${count(selected.size)} ${t(selected.size > 1 ? "sélectionnés" : "sélectionné", "selected")}`;

  document.documentElement.dataset.theme = theme;
  $("app").innerHTML =
    `<div class="list-commands" ${picking ? "hidden" : ""}><span id="query-slot"></span><button id="filters-toggle" aria-expanded="${listUi.filters}" class="${active ? "on" : ""}">${t("Filtres", "Filters")}${active ? ` · ${active}` : ""}</button><button id="list-menu-toggle" aria-haspopup="menu" aria-expanded="${listUi.menu}" aria-label="${t("Autres commandes", "More commands")}">⋯</button><div class="list-menu panel" role="menu" ${listUi.menu ? "" : "hidden"}>${item("columns", t("Colonnes…", "Columns…"))}${item("refresh", t("Actualiser", "Refresh"))}${item("trackers", t("Vue par tracker…", "Group by tracker…"))}${item("transfer-history", t("Transferts…", "Transfers…"))}${item("tracker-updates", t("Trackers c411…", "c411 trackers…"))}${item("audit-history", t("Audit c411…", "c411 audit…"))}</div></div>` +
    `<div class="list-commands list-picked" ${picking ? "" : "hidden"}><button id="clear-selection" aria-label="${t("Annuler la sélection", "Clear the selection")}">✕</button><strong id="list-picked-count" role="status">${picked}</strong><button id="select-every" class="link">${t(`Tout (${count(snapshot.total)})`, `All (${count(snapshot.total)})`)}</button><span class="grow"></span><button data-action="resume" ${off}>${t("Reprendre", "Resume")}</button><button data-action="pause" ${off}>${t("Suspendre", "Pause")}</button><button id="transfer-selection" ${off}>${t("Transférer…", "Transfer…")}</button><button id="more-actions" ${off}>${t("Plus…", "More…")}</button><button data-action="remove" ${off}>${t("Retirer…", "Remove…")}</button></div>` +
    `<section class="panel list-filters ${picking ? "picking" : ""}" ${listUi.filters ? "" : "hidden"}>${TLTorrentFilters.controls({ query, filters, language: lang, options: { state: ["seeding", "downloading", "paused", "checking", "error", "other"], category: snapshot.categories, tracker: snapshot.trackers, tag: snapshot.tags } })}<label class="list-sort">${t("Trier par", "Sort by")} <select id="list-sort">${Object.keys(sorts).map((k) => `<option value="${k}" ${sortKey === k ? "selected" : ""}>${sorts[k]()}</option>`).join("")}</select><button type="button" id="list-direction" aria-label="${t("Inverser l’ordre", "Reverse the order")}">${sortDir === 1 ? "↑" : "↓"}</button></label>${metricControls()}</section>` +
    `<div class="list-body ${listUi.detail ? "with-detail" : ""}"><section class="panel list-panel">${
      scenario === "normal"
        ? `<div class="table-scroll"><table class="torrent-list"><thead><tr><th><input type="checkbox" id="select-page" aria-label="${all}" title="${all}" ${pendingSelection || everyMatch() ? "checked" : ""}></th>${sortHeader("name", "Torrent")}${columnsShown().map((k) => sortHeader(k, labels[k]())).join("")}</tr></thead><tbody id="list-rows"></tbody><tfoot id="list-rest"></tfoot></table></div>`
        : `<div class="empty">${{ loading: t("Chargement des torrents…", "Loading torrents…"), error: escape(TLToast.translate(lastError)) }[scenario]}${scenario === "error" ? `<p><button id="retry">${t("Réessayer", "Retry")}</button></p>` : ""}</div>`
    }</section><section class="panel inspector" ${listUi.detail ? "" : "hidden"}><button id="detail-close" aria-label="${t("Fermer le détail", "Close the details")}">✕</button><div id="inspector"></div></section></div><footer class="list-status" id="list-status">${statusLine()}</footer>`;
  $("query-slot").replaceWith($("query"));
  // Beside a mouse the panel shows every filter at once; a phone keeps the seed ones folded.
  if (!phoneList.matches) document.querySelector(".metric-filters").open = true;
  drawRows();
  unregistered_inject();
  replacements_inject();
  gone_inject();
  document.querySelectorAll(".repl-tabs .unreg-count").forEach((n) => n.classList.toggle("zero", n.textContent === "0"));
  bind();
  if (listUi.detail) inspect();
  paintedKey = frameKey();
  pickedCount = selected.size;
}
function showDetail(open) {
  listUi.detail = open;
  render();
}
// The « Non enregistrés » filter. It reads GET /api/torrents/unregistered when chosen (not with
// every refresh); nothing is removed here: « Ouvrir dans la liste » hands the torrents to the usual actions.
const unreg = { on: false, data: null, loading: false };
async function unregistered_load(refresh = false) {
  unreg.loading = true; render();
  try { unreg.data = await request("unregistered", { refresh }); } finally { unreg.loading = false; render(); }
}
function unregistered_inject() {
  const filtersBox = document.querySelector(".filters");
  if (!filtersBox) return;
  const chip = document.createElement("button");
  chip.type = "button"; chip.id = "unreg-chip"; chip.className = "unreg-chip"; chip.setAttribute("aria-pressed", String(unreg.on));
  chip.innerHTML = `${t("Non enregistrés", "Unregistered")}${unreg.data ? ` <span class="unreg-count">${unreg.data.count}</span>` : ""}`;
  chip.onclick = () => guard(async () => { unreg.on = !unreg.on; if (unreg.on) await unregistered_load(); else render(); });
  filtersBox.append(chip);
  if (!unreg.on) return;
  const holder = document.querySelector(".table-scroll") || document.querySelector(".list-panel > .empty");
  const d = unreg.data, box = document.createElement("div");
  box.className = "unreg-panel";
  const rows = d?.torrents || [];
  box.innerHTML = `<div class="unreg-head"><b>${t("Non enregistrés", "Unregistered")}</b><span class="unreg-count">${rows.length}</span>
      <span class="info-slot">${TLInfoTorrents(t("Torrents dont le tracker répond qu’ils ne sont plus enregistrés (supprimés ou remplacés sur le tracker). Rien n’est retiré automatiquement : sur c411 et tr4ker, retirer un seed coûte des Zen ou des Crédits. Le résultat est gardé 5 minutes.", "Torrents whose tracker answers that they are no longer registered (deleted or replaced on the tracker). Nothing is removed automatically: on c411 and tr4ker, removing a seed costs Zen or Credits. The result is kept 5 minutes."))}</span>
      <button type="button" class="link" id="unreg-refresh">${t("Actualiser", "Refresh")}</button><span class="grow"></span>
      <button type="button" id="unreg-open" ${rows.length ? "" : "disabled"}>${t("Ouvrir dans la liste", "Open in the list")}</button></div>
    ${unreg.loading && !d ? `<div class="empty">${t("Lecture des trackers…", "Reading the trackers…")}</div>` : rows.length ? `<table class="torrent-list unreg-table"><thead><tr><th>${t("Torrent", "Torrent")}</th><th>${t("Client", "Client")}</th><th>${t("Message du tracker", "Tracker message")}</th></tr></thead><tbody>${rows.map((r) => `<tr><td class="name">${escape(r.name)}</td><td>${escape(r.client)}</td><td><code>${escape(r.message)}</code></td></tr>`).join("")}</tbody></table>` : `<div class="empty">${t("Aucun torrent non enregistré.", "No unregistered torrent.")}</div>`}
    ${(d?.unsupported || []).map((u) => `<p class="unreg-note">${escape(u.name)} ${t("ne communique pas les messages des trackers (rTorrent, uTorrent)", "does not report tracker messages (rTorrent, uTorrent)")}</p>`).join("")}
    ${(d?.errors || []).map((u) => `<p class="unreg-note bad">${escape(u.name)} ${t("ne répond pas", "does not answer")}</p>`).join("")}`;
  holder?.replaceWith(box);
  box.querySelector("#unreg-refresh").onclick = () => guard(() => unregistered_load(true));
  box.querySelector("#unreg-open").onclick = () => guard(async () => { hashes = rows.map((r) => r.hash); unreg.on = false; toTop(); await load(false); });
}
const TLInfoTorrents = (text) => TLInfo.html(text, t("Aide sur les torrents non enregistrés", "Help on unregistered torrents"));
function inspect() {
  const r = rowCache.get(focus);
  if (!r) {
    $("inspector").textContent = t(
      "Sélectionnez un torrent.",
      "Select a torrent.",
    );
    return;
  }
  const kv = (label, value) =>
    `<div class="kv"><span>${label}</span><b>${escape(value ?? "—")}</b></div>`;
  $("inspector").innerHTML =
    `<small>${t("LE TORRENT SÉLECTIONNÉ", "SELECTED TORRENT")}</small><h2>${escape(r.name)}</h2><p><span class="badge">${stateText(r.state)}</span> <small>${escape(r.client)}</small></p><div class="tabs">${[
      ["summary", t("Résumé", "Summary")],
      ["files", t("Fichiers", "Files")],
      ["trackers", "Trackers"],
    ]
      .map(
        ([id, n]) =>
          `<button data-tab="${id}" class="${tab === id ? "selected" : ""}">${n}</button>`,
      )
      .join("")}</div><div id="inspection-body"></div>`;
  const body = $("inspection-body");
  if (tab === "summary") {
    body.innerHTML =
      kv(t("Taille", "Size"), formatBytes(r.raw.size)) +
      kv("Ratio", r.ratio.toFixed(2)) +
      kv(t("Catégorie", "Category"), r.category) +
      kv("Tags", r.raw.tags.join(", ")) +
      `<h3>${t("Seed et récompenses", "Seed and rewards")}</h3>` +
      kv(
        t("Sources / pairs", "Seeders / peers"),
        peerText(r.raw.seeds, r.raw.total_seeds) +
          " / " +
          peerText(r.raw.peers, r.raw.total_peers),
      ) +
      kv(
        t("Durée de seed", "Seed time"),
        r.seedtime.toFixed(1) + " " + t("jours", "days"),
      ) +
      (r.c411
        ? kv("≈ Note c411", r.note?.toFixed(2)) +
          kv(t("≈ Poids", "≈ Weight"), r.weight?.toFixed(3)) +
          kv(t("≈ Zen / jour", "≈ Zen / day"), r.zen?.toFixed(2)) +
          `<p class="muted">${t("Estimation locale selon votre profil. Certaines règles Zen restent incertaines. Sources : client et catalogue ; ? = inconnu.", "Local estimate using your profile. Some Zen rules remain uncertain. Sources: client and catalogue; ? = unknown.")}</p>`
        : `<p class="muted">${t("Hors c411 : Note, poids et Zen non applicables.", "Non-c411: Note, weight and Zen are not applicable.")}</p>`) +
      `<p class="muted">${t("Client observé", "Client observed")}: ${r.raw.observed_at ? escape(new Date(r.raw.observed_at * 1000).toLocaleString(lang)) : "—"}</p>` +
      `<p class="muted">${escape(r.raw.folder)}</p><button id="focus-toggle">${r.state === "paused" ? t("Reprendre", "Resume") : t("Suspendre", "Pause")}</button>`;
    $("focus-toggle").onclick = (event) =>
      guard(() =>
        confirmAction(r.state === "paused" ? "resume" : "pause", [itemOf(r.id)]), event.currentTarget);
  } else if (tab === "trackers")
    body.textContent =
      r.raw.trackers.filter(Boolean).join(" · ") ||
      t("Aucun tracker", "No tracker");
  else {
    body.textContent = t("Chargement…", "Loading…");
    const key = focus;
    guard(async () => {
      const result = await request("files", {
        client_id: r.raw.client_id,
        hash: r.raw.hash,
      });
      if (focus !== key || tab !== "files") return;
      body.innerHTML = `<table class="files">${result.files.map((f) => `<tr><td>${escape(f.name)}<br><small>${formatBytes(f.size)}</small></td><td><select data-file="${f.index}" aria-label="${escape(f.name)}"><option value="want_files" ${f.wanted ? "selected" : ""}>${t("Télécharger", "Download")}</option><option value="skip_files" ${!f.wanted ? "selected" : ""}>${t("Ignorer", "Skip")}</option></select></td></tr>`).join("")}</table>`;
      body.querySelectorAll("[data-file]").forEach(
        (e) =>
          (e.onchange = () => {
            const action = e.value;
            const file = result.files.find(
              (f) => f.index === Number(e.dataset.file),
            );
            // Keep the observed state until the reviewed command succeeds.
            e.value = file.wanted ? "want_files" : "skip_files";
            guard(() =>
              confirmAction(action, [itemOf(r.id)], {
                file_indexes: [file.index],
              }),
            );
          }),
      );
    });
  }
  $("inspector")
    .querySelectorAll("[data-tab]")
    .forEach(
      (b) =>
        (b.onclick = () => {
          tab = b.dataset.tab;
          inspect();
        }),
    );
}
function moreActions() {
  const clients = [...new Set([...selected].map((id) => itemOf(id).client_id))],
    supported = (action) => clients.every((c) => snapshot.capabilities[c]?.includes(action)),
    d = $("dialog");
  const actions = [
    ["recheck", t("Vérifier les fichiers", "Recheck files")],
    ["reannounce", t("Réannoncer", "Reannounce")],
    ["limits", t("Limites de vitesse", "Speed limits")],
    ["category", t("Catégorie et tags", "Category and tags")],
    ["location", t("Changer le dossier", "Change location")],
  ];
  d.innerHTML = `<h2>${t("Actions sur la sélection", "Selection actions")}</h2><p>${count(selected.size)} torrents</p><div class="toolbar">${actions.map(([a, n]) => `<button data-more="${a}" ${supported(a) ? "" : `disabled title="${t("Non pris en charge par un client sélectionné", "Unsupported by a selected client")}"`}>${n}</button>`).join("")}</div><p class="muted">${t("Les opérations non prises en charge sont désactivées.", "Unsupported operations are disabled.")}</p><button id="close-more">${t("Fermer", "Close")}</button>`;
  d.showModal();
  $("close-more").onclick = () => d.close();
  d.querySelectorAll("[data-more]").forEach(
    (b) =>
      (b.onclick = () => {
        d.close();
        guard(() =>
          ["limits", "category", "location"].includes(b.dataset.more)
            ? editAction(b.dataset.more)
            : confirmAction(b.dataset.more),
        );
      }),
  );
}
function editAction(action) {
  const d = $("dialog");
  d.innerHTML = `<h2>${{ limits: t("Limites de vitesse", "Speed limits"), category: t("Catégorie et tags", "Category and tags"), location: t("Dossier du client actuel", "Current client folder") }[action]}</h2><p><label>${action === "limits" ? t("Réception KiB/s · 0 = illimité", "Download KiB/s · 0 = unlimited") : action === "category" ? t("Catégorie", "Category") : t("Chemin accessible au client", "Client-accessible path")}<input id="value" ${action === "limits" ? 'type="number" min="0" value="0"' : ""}></label></p>${action === "limits" ? `<label>${t("Envoi KiB/s", "Upload KiB/s")}<input id="second-value" type="number" min="0" value="0"></label>` : action === "category" ? `<label>Tags <input id="second-value"></label>` : ""}<p><button id="cancel-edit">${t("Annuler", "Cancel")}</button> <button id="apply-edit">${t("Examiner", "Review")}</button></p>`;
  d.showModal();
  $("cancel-edit").onclick = () => d.close();
  $("apply-edit").onclick = () => {
    const v = $("value").value,
      second = $("second-value")?.value;
    const payload =
      action === "limits"
        ? {
            download_limit: Number(v) * 1024,
            upload_limit: Number(second) * 1024,
          }
        : action === "category"
          ? {
              category: v,
              tags: (second || "")
                .split(",")
                .map((x) => x.trim())
                .filter(Boolean),
            }
          : { path: v };
    d.close();
    guard(() => confirmAction(action, undefined, payload));
  };
}
function bind() {
  const flip = (key) => () => { listUi[key] = !listUi[key]; render(); };
  $("filters-toggle").onclick = flip("filters");
  $("list-menu-toggle").onclick = flip("menu");
  $("detail-close").onclick = () => showDetail(false);
  $("clear-selection").onclick = () => { selected.clear(); manualSelection(); render(); };
  $("select-every").onclick = () => pickAll(true);
  const reorder = (key, direction) => { sortKey = key; sortDir = direction; toTop(); guard(() => load(false)); };
  $("list-sort").onchange = (e) => reorder(e.target.value, sortDir);
  $("list-direction").onclick = () => reorder(sortKey, -sortDir);
  $("refresh").onclick = (event) => guard(() => load(), event.currentTarget);
  $("tracker-updates").onclick = (event) => guard(openTrackerUpdates, event.currentTarget);
  $("audit-history").onclick = (event) => guard(openAudit, event.currentTarget);
  document.querySelectorAll("[data-sort]").forEach(
    (b) =>
      (b.onclick = () => {
        reorder(b.dataset.sort, sortKey === b.dataset.sort ? -sortDir : 1);
      }),
  );
  document.querySelectorAll("[data-metric]").forEach(
    (e) =>
      (e.onchange = () => {
        metrics[e.dataset.metric] = e.value;
        toTop();
        guard(() => load(false));
      }),
  );
  document.querySelectorAll("[data-unit]").forEach((button) => {
    button.onclick = () => {
      const key = button.dataset.unit;
      const input = document.querySelector(`[data-metric="${key}"]`);
      const value = input.value;
      const toMiB = sizeUnits[key] === "GiB";
      sizeUnits[key] = toMiB ? "MiB" : "GiB";
      metrics[key] =
        value === "" ? "" : String(Number(value) * (toMiB ? 1024 : 1 / 1024));
      toTop();
      render();
      guard(() => load(false));
    };
  });
  $("clear-filters").onclick = () => {
    Object.keys(metrics).forEach((k) => (metrics[k] = ""));
    Object.keys(filters).forEach((k) => (filters[k] = ""));
    query = "";
    hashes = [];
    toTop();
    guard(() => load(false));
  };
  $("more-actions").onclick = (event) => guard(() => withSelection(moreActions), event.currentTarget);
  $("transfer-selection").onclick = (event) => guard(() => withSelection(openTransfer), event.currentTarget);
  $("transfer-history").onclick = (event) => guard(transferHistory, event.currentTarget);
  $("query").oninput = (e) => {
    query = e.target.value;
    hashes = [];
    toTop();
    clearTimeout(queryTimer);
    queryTimer = setTimeout(() => guard(() => load(false)), 200);
  };
  document.querySelectorAll("[data-filter]").forEach(
    (s) =>
      (s.onchange = () => {
        filters[s.dataset.filter] = s.value;
        toTop();
        guard(() => load(false));
      }),
  );
  const head = $("select-page");
  if (head) {
    head.indeterminate = !head.checked && selected.size > 0;
    head.onchange = () => pickAll(head.checked);
  }
  const scroller = document.querySelector(".table-scroll");
  if (scroller) scroller.onscroll = () => guard(loadWindow, null);
  $("retry") &&
    ($("retry").onclick = () => {
      guard(() => load());
    });
  $("columns").onclick = () => {
    const d = $("dialog");
    d.innerHTML = `<h2>${t("Colonnes affichées", "Visible columns")}</h2><p class="muted">${t("Choix et largeurs conservés sur cet appareil.", "Choices and widths are saved on this device.")}</p>${Object.keys(
      cols,
    )
      .map(
        (k) =>
          `<label class="column"><input data-col="${k}" type="checkbox" ${cols[k] ? "checked" : ""}> ${labels[k]()}</label>`,
      )
      .join("")}<button id="done">${t("Terminé", "Done")}</button>`;
    d.showModal();
    d.querySelectorAll("[data-col]").forEach(
      (c) =>
        (c.onchange = () => {
          cols[c.dataset.col] = c.checked;
          savePreferences();
          render();
        }),
    );
    $("done").onclick = () => d.close();
  };
  $("trackers").onclick = () => {
    const d = $("dialog");
    d.innerHTML = `<h2>${t("Trackers et clients", "Trackers and clients")}</h2>${snapshot.trackers.map((tr) => `<details open><summary>${escape(tr)}</summary>${snapshot.clients.map((c) => `<p><button data-tr="${escape(tr)}" data-client="${escape(c.id)}">${escape(c.name)}</button></p>`).join("")}</details>`).join("")}<button id="close-tree">${t("Fermer", "Close")}</button>`;
    d.showModal();
    d.querySelectorAll("[data-tr]").forEach(
      (b) =>
        (b.onclick = () => {
          d.close();
          guard(() => request("target-client", {client_id:b.dataset.client, tracker:b.dataset.tr}));
        }),
    );
    $("close-tree").onclick = () => d.close();
  };
  document
    .querySelectorAll("[data-action]")
    .forEach(
      (b) => (b.onclick = (event) => guard(() => withSelection(() => confirmAction(b.dataset.action)), event.currentTarget)),
    );
}
const pickAll = (every) =>
  guard(async () => {
    if (every) {
      const ready = selectAll();
      render();
      await ready;
    } else {
      selected.clear();
      manualSelection();
    }
    render();
  });
// `chosen` names the torrents of one command; without it, the command takes the selection.
async function confirmAction(
  action,
  chosen,
  extra = {},
) {
  const version = selectionVersion, signature = JSON.stringify(listBody()), bulk = !chosen;
  chosen ??= [...selected].map(itemOf);
  const d = $("dialog"),
    payload = {
      action,
      items: chosen,
      ...extra,
    };
  const review = await request("review", payload);
  if (bulk && (version !== selectionVersion || signature !== JSON.stringify(listBody()))) return;
  d.innerHTML = `<h2>${actionLabel(action)}</h2><p>${review.rows.length} torrents</p><div class="review-rows">${review.rows.map((r) => `<p>${escape(r.name)} · ${escape(r.client_name)}<br><small>${escape(r.folder)}</small>${r.files ? `<ul>${r.files.map((f) => `<li>${escape(f.name)} · ${formatBytes(f.size)}</li>`).join("")}</ul>` : ""}</p>`).join("")}</div><p>${action === "delete" ? t("Les fichiers seront définitivement supprimés. D’autres torrents peuvent les utiliser.", "Files will be permanently deleted. Other torrents may use them.") : action === "remove" ? t("Les fichiers seront conservés.", "Files will be kept.") : t("Appliquer aux torrents affichés ci-dessus ?", "Apply to the torrents listed above?")}</p>${action === "remove" ? `<label><input type="checkbox" id="delete-files">${t("Supprimer aussi les fichiers", "Also delete files")}</label>` : ""}${reviewParameters(extra)}<p><button id="cancel">${t("Annuler", "Cancel")}</button> <button id="confirm" class="primary">${t("Confirmer", "Confirm")}</button></p>`;
  d.showModal();
  $("cancel").onclick = () => d.close();
  $("confirm").onclick = (event) =>
    guard(async () => {
      if (action === "remove" && $("delete-files").checked) {
        d.close();
        return confirmAction("delete", chosen);
      }
      $("confirm").disabled = true;
      try {
        const result = await request("apply", {
          ...payload,
          token: review.token,
        });
        d.close();
        selected.clear();
        manualSelection();
        await load();
        if (listUi.detail) inspect();
        const names = new Map(review.rows.map((r) => [`${r.client_id}:${r.hash}`, r.name])),
          outcomes = { failed: t("Échec", "Failed"), missing: t("Torrent absent", "Torrent no longer present"), verifying: t("Ignoré : vérification en cours", "Skipped: verification in progress"), sent: t("Envoyé", "Sent") },
          line = (r) => `${names.get(`${r.client_id}:${r.hash}`) || r.hash}: ${outcomes[r.outcome] || r.outcome}${r.detail ? " · " + r.detail : ""}`;
        // A few torrents are named one by one; thousands are counted, naming only the ones not sent.
        if (result.rows.length <= 10) notify(result.rows.map(line).join(" · "), "ok");
        else {
          const tally = {};
          for (const r of result.rows) tally[r.outcome] = (tally[r.outcome] || 0) + 1;
          const unsent = result.rows.filter((r) => r.outcome !== "sent");
          notify(
            [
              Object.entries(tally).map(([o, n]) => `${outcomes[o] || o}${t(" :", ":")} ${count(n)}`).join(" · "),
              ...unsent.slice(0, 5).map(line),
              unsent.length > 5 ? t(`… et ${count(unsent.length - 5)} autres`, `… and ${count(unsent.length - 5)} more`) : "",
            ]
              .filter(Boolean)
              .join(" · "),
            unsent.length ? "bad" : "ok",
          );
        }
      } catch (error) {
        d.close();
        throw error;
      }
    }, event.currentTarget);
  $("cancel").focus();
}
function reviewParameters(extra) {
  const fields = [
    [
      "download_limit",
      t("Réception", "Download"),
      (v) => (v ? formatBytes(v) + "/s" : t("Illimité", "Unlimited")),
    ],
    [
      "upload_limit",
      t("Envoi", "Upload"),
      (v) => (v ? formatBytes(v) + "/s" : t("Illimité", "Unlimited")),
    ],
    ["category", t("Catégorie", "Category"), (v) => v || t("Aucune", "None")],
    [
      "tags",
      t("Tags à ajouter", "Tags to add"),
      (v) => v.join(", ") || t("Aucun", "None"),
    ],
    ["path", t("Dossier de destination", "Destination folder"), (v) => v],
    [
      "file_indexes",
      t("Fichiers sélectionnés", "Selected files"),
      (v) => v.length,
    ],
  ];
  return fields
    .filter(([key]) => key in extra)
    .map(
      ([key, label, display]) =>
        `<p>${label}: ${escape(display(extra[key]))}</p>`,
    )
    .join("");
}
function actionLabel(a) {
  return {
    pause: t("Suspendre", "Pause"),
    resume: t("Reprendre", "Resume"),
    recheck: t("Vérifier les fichiers", "Recheck files"),
    reannounce: t("Réannoncer", "Reannounce"),
    remove: t("Retirer les torrents", "Remove torrents"),
    delete: t("Supprimer les fichiers", "Delete files"),
    skip_files: t("Ignorer les fichiers", "Skip files"),
    want_files: t("Télécharger les fichiers", "Download files"),
    limits: t("Limites de vitesse", "Speed limits"),
    category: t("Catégorie et tags", "Category and tags"),
    location: t("Changer le dossier", "Change location"),
  }[a];
}

function render() {
  const top = window.scrollY,
    scroller = document.querySelector(".table-scroll"),
    scrollTop = scroller?.scrollTop || 0,
    scrollLeft = scroller?.scrollLeft || 0,
    place = scroller?.getBoundingClientRect().top,
    picked = pickedCount;
  const expanded = document.querySelector(".metric-filters")?.open;
  const active = document.activeElement,
    id = active?.id,
    metric = active?.dataset?.metric,
    sorting = active?.dataset?.sort,
    filtering = active?.dataset?.filter,
    selecting = active?.dataset?.select,
    opening = active?.dataset?.open,
    unit = active?.dataset?.unit,
    draftValue = active?.value,
    selectionStart = active?.selectionStart,
    selectionEnd = active?.selectionEnd;
  paint();
  if (expanded !== undefined)
    document.querySelector(".metric-filters").open = expanded;
  const next = document.querySelector(".table-scroll");
  if (next) {
    // The commands of a selection take more lines than the search: the rows stay under the finger.
    const moved = scroller && picked !== pickedCount ? next.getBoundingClientRect().top - place : 0;
    next.scrollTop = scrollTop + moved;
    next.scrollLeft = scrollLeft;
  }
  window.scrollTo(0, top);
  const target = metric
    ? document.querySelector(`[data-metric="${metric}"]`)
    : sorting
      ? document.querySelector(`[data-sort="${sorting}"]`)
      : filtering
        ? document.querySelector(`[data-filter="${CSS.escape(filtering)}"]`)
        : selecting
          ? document.querySelector(`[data-select="${CSS.escape(selecting)}"]`)
          : opening
          ? document.querySelector(`[data-open="${CSS.escape(opening)}"]`)
          : unit
            ? document.querySelector(`[data-unit="${unit}"]`)
            : id
              ? $(id)
              : null;
  if (target && draftValue !== undefined && (metric || id === "query"))
    target.value = draftValue;
  target?.focus({ preventScroll: true });
  if (target && selectionStart != null && selectionEnd != null)
    target.setSelectionRange(selectionStart, selectionEnd);
  applyWidths();
}

// The rows come and go as the list scrolls, so their clicks are handled once, here.
document.addEventListener("click", (e) => {
  const row = e.target.closest("#list-rows tr[data-row]");
  if (row) {
    const box = row.querySelector("[data-select]");
    if (e.target === box) return;
    // The whole first cell ticks the row: the box alone is small under a finger.
    if (row.cells[0].contains(e.target)) return box.click();
    focus = row.dataset.row;
    return showDetail(true);
  }
  if (listUi.menu && !e.target.closest("#list-menu-toggle")) closeMenu();
});
document.addEventListener("change", (e) => {
  const id = e.target.dataset?.select;
  if (!id || !e.target.closest("#list-rows")) return;
  // One row ticked or unticked by hand makes the selection a plain list again.
  manualSelection();
  e.target.checked ? selected.add(id) : selected.delete(id);
  render();
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || $("dialog").open) return;
  if (listUi.menu) closeMenu();
  else if (listUi.detail) showDetail(false);
});
function closeMenu() {
  listUi.menu = false;
  document.querySelector(".list-menu").hidden = true;
  $("list-menu-toggle").setAttribute("aria-expanded", "false");
}
phoneList.addEventListener("change", () => { measured = 0; render(); guard(loadWindow, null); });
window.addEventListener("resize", () => guard(loadWindow, null));
