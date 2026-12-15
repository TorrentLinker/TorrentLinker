let queryTimer;
const STEP = 100;
const sizeUnits = { sizeMin: "GiB", sizeMax: "GiB" };
const $ = (id) => document.getElementById(id),
  q = new URLSearchParams(location.search);
let lang = "en",
  mode = q.get("mode") || "desktop",
  theme = q.get("theme") || "dark",
  scenario = "loading",
  shown = 100, // rows loaded so far; scrolling loads STEP more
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
  },
  rowCache = new Map();
function matching() {
  return data;
}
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
  return ` <span class="ending-badge">${t("en fin de partage", "ending its share")} · ${t("règle", "rule")} : ${escape(text)}</span>`;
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

function paint() {
  const actionDisabled = selected.size || pendingSelection ? "" : "disabled";
  const selectionStatus = pendingSelection
    ? t("Sélection en cours…", "Selecting…")
    : everyMatch()
      ? t(`Les ${count(snapshot.total)} torrents correspondants sont sélectionnés`, `All ${count(snapshot.total)} matching torrents selected`)
      : `${count(selected.size)} ${t("sélectionné(s)", "selected")}`;

  document.documentElement.dataset.theme = theme;
  const rows = matching(),
    slice = rows;
  const multi = client === "all";
  $("app").innerHTML =
    `${
      multi
        ? `<div class="stats">${[
            [
              snapshot.summary.count || 0,
              t("Torrents · tous les clients", "Torrents · all clients"),
            ],
            [
              formatBytes(snapshot.summary.download || 0) + "/s",
              t("Réception cumulée", "Total download"),
            ],
            [
              formatBytes(snapshot.summary.upload || 0) + "/s",
              t("Envoi cumulé", "Total upload"),
            ],
          ]
            .map(
              ([v, k]) =>
                `<div class="panel stat"><small>${k}</small><strong>${v}</strong></div>`,
            )
            .join("")}</div>`
        : ""
    }<div class="toolbar"><button id="columns">${t("Colonnes", "Columns")}</button><button id="refresh">${t("Actualiser", "Refresh")}</button><button id="tracker-updates">${t("Trackers c411…", "c411 trackers…")}</button><button id="audit-history">${t("Audit c411", "c411 audit")}</button><button id="transfer-history">${t("Transferts", "Transfers")}</button><button id="trackers">${t("Vue par tracker", "Group by tracker")}</button><span class="muted">${t("Actualisation toutes les 5 s · sélection conservée", "Refresh every 5 s · selection preserved")}</span></div><div class="workspace"><section class="panel">${TLTorrentFilters.controls({ query, filters, language: lang, options: { state: ["seeding", "downloading", "paused", "checking", "error", "other"], category: snapshot.categories, tracker: snapshot.trackers, tag: snapshot.tags } })}${metricControls()}<div class="status"><span>${selectionStatus}</span><div class="toolbar"><button data-action="resume" ${actionDisabled}>${t("Reprendre", "Resume")}</button><button data-action="pause" ${actionDisabled}>${t("Suspendre", "Pause")}</button><button id="transfer-selection" ${actionDisabled}>${t("Transférer…", "Transfer…")}</button><button id="more-actions" ${actionDisabled}>${t("Plus…", "More…")}</button><button data-action="remove" ${actionDisabled}>${t("Retirer…", "Remove…")}</button></div></div>${
      scenario === "normal"
        ? `<div class="table-scroll"><table class="torrent-list"><thead><tr><th><input type="checkbox" id="select-page" aria-label="${t(`Tout sélectionner (${count(snapshot.total)})`, `Select all (${count(snapshot.total)})`)}" title="${t(`Tout sélectionner (${count(snapshot.total)})`, `Select all (${count(snapshot.total)})`)}" ${pendingSelection || everyMatch() ? "checked" : ""}></th>${sortHeader("name", t("Torrent / état", "Torrent / state"))}${Object.entries(
            cols,
          )
            .filter(([, v]) => v)
            .map(([k]) => sortHeader(k, labels[k]()))
            .join(
              "",
            )}</tr></thead><tbody>${!slice.length ? `<tr><td colspan="${2 + Object.values(cols).filter(Boolean).length}" class="empty">${t("Aucun torrent pour ces filtres.", "No torrents match these filters.")}</td></tr>` : ""}${slice
            .map(
              (r) =>
                `<tr class="${focus === r.id ? "active" : ""}"><td><input data-select="${escape(r.id)}" type="checkbox" ${selected.has(r.id) ? "checked" : ""} aria-label="${escape(r.name)}"></td><td class="name"><button class="link" data-open="${escape(r.id)}">${escape(r.name)}</button><br><small>${stateText(r.state)} · ${escape(r.category)}${endingBadge(r.raw.ending)}</small></td>${Object.entries(
                  cols,
                )
                  .filter(([, v]) => v)
                  .map(
                    ([k]) =>
                      `<td>${{ client: escape(r.client), size: formatBytes(r.raw.size), progress: r.progress + '%<div class="progress"><i style="width:' + r.progress + '%"></i></div>', down: formatBytes(r.raw.download) + "/s", up: formatBytes(r.raw.upload) + "/s", ratio: r.ratio.toFixed(2), note: r.note == null ? "—" : r.note.toFixed(2), zen: r.zen == null ? "—" : "≈ " + r.zen.toFixed(2), weight: r.weight == null ? "—" : r.weight.toFixed(3), seeds: peerText(r.raw.seeds, r.raw.total_seeds) + " / " + peerText(r.raw.peers, r.raw.total_peers), seedtime: r.seedtime.toFixed(1) + " " + t("jours", "days") }[k]}</td>`,
                  )
                  .join("")}</tr>`,
            )
            .join("")}</tbody></table></div>`
        : `<div class="empty">${{ empty: t("Aucun torrent pour ces filtres.", "No torrents match these filters."), loading: t("Chargement des torrents…", "Loading torrents…"), error: escape(TLToast.translate(lastError)) }[scenario]}${scenario === "error" ? `<p><button id="retry">${t("Réessayer", "Retry")}</button></p>` : ""}</div>`
    }<div class="status"><small>${data.length < snapshot.total ? t(`${count(data.length)} sur ${count(snapshot.total)} torrents affichés · la suite se charge au défilement`, `${count(data.length)} of ${count(snapshot.total)} torrents shown · more load as you scroll`) : t(`${count(snapshot.total)} torrents, tous affichés`, `All ${count(snapshot.total)} torrents shown`)}</small></div></section><section class="panel inspector" id="inspector"></section></div>`;
  unregistered_inject();
  replacements_inject();
  gone_inject();
  bind();
  inspect();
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
  const holder = document.querySelector(".table-scroll") || document.querySelector(".panel > .empty");
  document.querySelectorAll(".panel > .status").forEach((n, i, all) => { if (i === all.length - 1) n.hidden = true; });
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
  box.querySelector("#unreg-open").onclick = () => guard(async () => { hashes = rows.map((r) => r.hash); unreg.on = false; shown = STEP; await load(); });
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
        confirmAction(r.state === "paused" ? "resume" : "pause", [r]), event.currentTarget);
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
              confirmAction(action, [r], {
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
  const chosen = [...selected].map((k) => rowCache.get(k)).filter(Boolean),
    d = $("dialog");
  const actions = [
    ["recheck", t("Vérifier les fichiers", "Recheck files")],
    ["reannounce", t("Réannoncer", "Reannounce")],
    ["limits", t("Limites de vitesse", "Speed limits")],
    ["category", t("Catégorie et tags", "Category and tags")],
    ["location", t("Changer le dossier", "Change location")],
  ];
  d.innerHTML = `<h2>${t("Actions sur la sélection", "Selection actions")}</h2><p>${chosen.length} torrents</p><div class="toolbar">${actions.map(([a, n]) => `<button data-more="${a}" ${chosen.every((r) => r.raw.capabilities.includes(a)) ? "" : `disabled title="${t("Non pris en charge par un client sélectionné", "Unsupported by a selected client")}"`}>${n}</button>`).join("")}</div><p class="muted">${t("Les opérations non prises en charge sont désactivées.", "Unsupported operations are disabled.")}</p><button id="close-more">${t("Fermer", "Close")}</button>`;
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
  $("refresh").onclick = (event) => guard(load, event.currentTarget);
  $("tracker-updates").onclick = (event) => guard(openTrackerUpdates, event.currentTarget);
  $("audit-history").onclick = (event) => guard(openAudit, event.currentTarget);
  document.querySelectorAll("[data-sort]").forEach(
    (b) =>
      (b.onclick = () => {
        sortDir = sortKey === b.dataset.sort ? -sortDir : 1;
        sortKey = b.dataset.sort;
        shown = STEP;
        guard(load);
      }),
  );
  document.querySelectorAll("[data-metric]").forEach(
    (e) =>
      (e.onchange = () => {
        metrics[e.dataset.metric] = e.value;
        shown = STEP;
        guard(load);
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
      shown = STEP;
      render();
      guard(load);
    };
  });
  $("clear-filters").onclick = () => {
    Object.keys(metrics).forEach((k) => (metrics[k] = ""));
    Object.keys(filters).forEach((k) => (filters[k] = ""));
    query = "";
    hashes = [];
    shown = STEP;
    guard(load);
  };
  $("more-actions").onclick = (event) => guard(() => withSelection(moreActions), event.currentTarget);
  $("transfer-selection").onclick = (event) => guard(() => withSelection(openTransfer), event.currentTarget);
  $("transfer-history").onclick = (event) => guard(transferHistory, event.currentTarget);
  $("query").oninput = (e) => {
    query = e.target.value;
    hashes = [];
    shown = STEP;
    clearTimeout(queryTimer);
    queryTimer = setTimeout(() => guard(load), 200);
  };
  document.querySelectorAll("[data-filter]").forEach(
    (s) =>
      (s.onchange = () => {
        filters[s.dataset.filter] = s.value;
        shown = STEP;
        guard(load);
      }),
  );
  document.querySelectorAll("[data-open]").forEach(
    (b) =>
      (b.onclick = () => {
        focus = b.dataset.open;
        render();
      }),
  );
  // One row ticked or unticked by hand makes the selection a plain list again.
  document.querySelectorAll("[data-select]").forEach(
    (c) =>
      (c.onchange = () => {
        manualSelection();
        c.checked
          ? selected.add(c.dataset.select)
          : selected.delete(c.dataset.select);
        render();
      }),
  );
  const head = $("select-page");
  if (head) {
    head.indeterminate = !head.checked && selected.size > 0;
    head.onchange = () =>
      guard(async () => {
        if (head.checked) {
          const ready = selectAll();
          render();
          await ready;
        } else {
          selected.clear();
          manualSelection();
        }
        render();
      });
  }
  const scroller = document.querySelector(".table-scroll");
  if (scroller)
    scroller.onscroll = () => {
      if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 400)
        guard(loadMore);
    };
  $("retry") &&
    ($("retry").onclick = () => {
      guard(load);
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
async function confirmAction(
  action,
  chosen,
  extra = {},
) {
  const version = selectionVersion, signature = JSON.stringify(listBody()), bulk = !chosen;
  chosen ??= [...selected].map((k) => rowCache.get(k)).filter(Boolean);
  const d = $("dialog"),
    payload = {
      action,
      items: chosen.map((r) => ({
        client_id: r.raw.client_id,
        hash: r.raw.hash,
      })),
      ...extra,
    };
  const review = await request("review", payload);
  if (bulk && (version !== selectionVersion || signature !== JSON.stringify(listBody()))) return;
  d.innerHTML = `<h2>${actionLabel(action)}</h2><p>${review.rows.length} torrents</p><div style="max-height:200px;overflow:auto">${review.rows.map((r) => `<p>${escape(r.name)} · ${escape(r.client_name)}<br><small>${escape(r.folder)}</small>${r.files ? `<ul>${r.files.map((f) => `<li>${escape(f.name)} · ${formatBytes(f.size)}</li>`).join("")}</ul>` : ""}</p>`).join("")}</div><p>${action === "delete" ? t("Les fichiers seront définitivement supprimés. D’autres torrents peuvent les utiliser.", "Files will be permanently deleted. Other torrents may use them.") : action === "remove" ? t("Les fichiers seront conservés.", "Files will be kept.") : t("Appliquer aux torrents affichés ci-dessus ?", "Apply to the torrents listed above?")}</p>${action === "remove" ? `<label><input type="checkbox" id="delete-files">${t("Supprimer aussi les fichiers", "Also delete files")}</label>` : ""}${reviewParameters(extra)}<p><button id="cancel">${t("Annuler", "Cancel")}</button> <button id="confirm" class="primary">${t("Confirmer", "Confirm")}</button></p>`;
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
        const names = new Map(chosen.map((c) => [`${c.raw.client_id}:${c.raw.hash}`, c.name])),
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
    scrollLeft = scroller?.scrollLeft || 0;
  const expanded = document.querySelector(".metric-filters")?.open;
  const active = document.activeElement,
    id = active?.id,
    metric = active?.dataset?.metric,
    sorting = active?.dataset?.sort,
    filtering = active?.dataset?.filter,
    selecting = active?.dataset?.select,
    unit = active?.dataset?.unit,
    draftValue = active?.value,
    selectionStart = active?.selectionStart,
    selectionEnd = active?.selectionEnd;
  paint();
  if (expanded !== undefined)
    document.querySelector(".metric-filters").open = expanded;
  const next = document.querySelector(".table-scroll");
  if (next) {
    next.scrollTop = scrollTop;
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
