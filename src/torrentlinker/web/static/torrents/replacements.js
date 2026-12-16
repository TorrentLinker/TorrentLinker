"use strict";
/* « Remplacements c411 » (#299, #322, #323, #324): the torrents c411 removed or superseded that a
   client still holds, read from the member's c411 notifications, in their own tab of Torrents. A
   torrent c411 removed with no replacement can be taken out of its client (« Retirer du client »);
   one with a new version can be replaced (« Remplacer »: the new torrent downloads, then the files
   are swapped and the old torrent is removed). Both ask first, and both then sit under
   « Terminés ». */
const repl = { on: false, data: null, loading: false, client: undefined, failed: undefined, error: "", timer: 0, sel: new Set() };
const replMonthsFr = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."];
const replMonthsEn = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const replDate = (seconds) => {
  const d = new Date(seconds * 1000);
  return lang === "fr" ? `${d.getUTCDate()} ${replMonthsFr[d.getUTCMonth()]}` : `${replMonthsEn[d.getUTCMonth()]} ${d.getUTCDate()}`;
};
const replReasons = () => ({
  uploader_request: t("retiré par son uploader", "removed by its uploader"),
});
// The list comes ordered by the server (free download first, soonest deadline first).
async function replacements_load(refresh) {
  const asked = environment.client;
  repl.loading = true; repl.error = "";
  render();
  try {
    repl.data = await request(refresh ? "replacement-refresh" : "replacements", { client_id: asked });
    repl.client = asked; repl.failed = undefined;
    return true;
  } catch (error) {
    repl.error = error.message; repl.failed = asked;
    if (refresh) notify(error.message);
    return false;
  } finally { repl.loading = false; render(); }
}
function replInfoText(r) {
  const why = r.kind === "superseded" ? t("Remplacé par une nouvelle version validée", "Replaced by a validated new version") : t("Retiré de c411", "Removed from c411");
  const reason = replReasons()[r.reason_code] || r.reason || r.reason_code;
  return `${why}${reason ? ` : ${reason}` : ""}.` + (r.note ? ` ${t("Note de l’uploader", "Uploader’s note")} : « ${r.note} »` : "");
}
function replDeadline(r, now) {
  if (r.free_until == null) return "";
  const date = replDate(r.free_until);
  if (r.passed) return `<span class="repl-deadline late">${t(`Gratuit jusqu’au ${date} · dépassé : compte maintenant dans votre download`, `Free until ${date} · passed: now counts in your download`)}</span>`;
  const days = Math.ceil((r.free_until - now) / 86400), soon = days <= 3;
  return `<span class="repl-deadline ${soon ? "soon" : ""}">${t(`Gratuit jusqu’au ${date}`, `Free until ${date}`)}${soon ? ` · ${t(`${days} j`, `${days} d`)}` : ""}</span>`;
}
function replError(r) {
  if (!r.error) return "";
  const e = r.error;
  const text = r.error_kind === "replace"
    ? (r.uncertain
      ? t(`Résultat incertain : le client n’a pas confirmé l’envoi du remplaçant (${e}). Rien n’est renvoyé tout seul : vérifiez le client, puis actualisez.`, `Uncertain result: the client did not confirm the replacement (${e}). Nothing is sent again by itself: check the client, then refresh.`)
      : t(`Remplacement impossible : ${e} Le torrent d’origine et vos fichiers n’ont pas été touchés.`, `Could not replace it: ${e} The original torrent and your files were not touched.`))
    : r.error_kind === "swap"
      ? t(`L’échange des fichiers n’a pas abouti : ${e} Le torrent d’origine et vos fichiers sont intacts.`, `The file swap did not complete: ${e} The original torrent and your files are intact.`)
      : r.uncertain
        ? t(`Résultat incertain : le client n’a pas confirmé le retrait (${e}). Rien n’est renvoyé tout seul : vérifiez le client, puis actualisez.`, `Uncertain result: the client did not confirm the removal (${e}). Nothing is sent again by itself: check the client, then refresh.`)
        : t(`Retrait impossible : ${e}`, `Could not remove it: ${e}`);
  return `<div class="repl-error" role="alert">${escape(text)}</div>`;
}
function replRow(r, now) {
  const done = r.state === "removed" || r.state === "swapped", working = r.state === "downloading";
  const percent = r.progress == null ? "" : ` · ${Math.round(r.progress * 100)} %`;
  const tag = r.state === "swapped" ? t("Fichiers échangés", "Files swapped") : done ? t("Retiré du client", "Removed from the client")
    : working ? `${t("Téléchargement du remplaçant", "Downloading the replacement")}${percent}`
    : r.kind === "superseded" ? t("Nouvelle version", "New version") : t("Retiré", "Removed");
  const season = (r.season != null ? ` · ${t(`saison ${r.season}`, `season ${r.season}`)}` : "") + (r.part != null ? ` · ${t(`partie ${r.part}`, `part ${r.part}`)}` : "");
  const meta = [r.quality, r.client_name].filter(Boolean).map(escape).join(" · ");
  const replacement = r.replacement ? (r.replacement.quality || r.replacement.name) : "";
  const action = done || working ? "" : r.replaceable ? `<button type="button" class="primary" data-repl-replace="${escape(r.key)}">${t("Remplacer", "Replace")}</button>`
    : r.removable ? `<button type="button" data-repl-remove="${escape(r.key)}">${t("Retirer du client", "Remove from the client")}</button>` : "";
  const progress = working ? `<div class="progress"><i style="width:${Math.round((r.progress || 0) * 100)}%"></i></div><small class="muted">${t("L’ancien torrent sera retiré quand celui-ci sera terminé.", "The old torrent is removed when this one completes.")}</small>` : "";
  const ending = r.ending ? `<small class="muted">${t("L’ancien torrent finit son partage avant d’être retiré (Fin du partage).", "The old torrent finishes its share before it is removed (Fin du partage).")}</small>` : "";
  const pick = done || working || !(r.replaceable || r.removable) ? "" : `<input type="checkbox" class="repl-pick" data-repl-pick="${escape(r.key)}" ${repl.sel.has(r.key) ? "checked" : ""} aria-label="${escape(t(`Sélectionner ${r.title}`, `Select ${r.title}`))}" />`;
  return `<li class="repl-row ${done ? "done" : ""} ${pick ? "pickable" : ""}" data-repl="${escape(r.key)}">
    ${pick}<div class="repl-main">
      <div class="repl-title"><b>${escape(r.title)}</b>${r.year ? ` <span class="muted">${r.year}</span>` : ""}${escape(season)}</div>
      <div class="repl-meta">${meta}${r.library ? ` · <span class="repl-lib">${t("Aussi dans votre Bibliothèque", "Also in your Library")}</span>` : ""}</div>
      <div class="repl-state"><span class="repl-tag ${done ? "ok" : working ? "work" : r.kind}">${tag}</span><span class="info-slot">${TLInfo.html(replInfoText(r), t("Pourquoi c411 a retiré ce torrent", "Why c411 removed this torrent"))}</span>${done ? "" : replDeadline(r, now)}</div>
      ${done ? "" : replError(r)}
      ${replacement && r.state !== "removed" ? `<div class="repl-new">${t("Remplaçant", "Replacement")} : ${escape(replacement)}</div>` : ""}
      ${progress}${ending}
    </div>
    <div class="repl-actions" data-repl-actions="${escape(r.key)}">${action}</div>
  </li>`;
}
function replEmptyText(d) {
  if (!d.companion && !d.read_at) return t("Connectez le companion et gardez un onglet c411 ouvert pour lire vos notifications.", "Connect the companion and keep a c411 tab open to read your notifications.");
  if (!d.read_at) return t("Vos notifications c411 n’ont pas encore été lues. Appuyez sur Actualiser.", "Your c411 notifications have not been read yet. Press Refresh.");
  return t("Aucun remplacement à traiter.", "No replacement to handle.");
}
function replPanel() {
  const d = repl.data, box = document.createElement("div");
  box.className = "unreg-panel repl-panel"; box.id = "repl-panel";
  if (!d) {
    box.innerHTML = repl.error ? `<div class="empty">${escape(TLToast.translate(repl.error))}<p><button type="button" id="repl-retry">${t("Réessayer", "Retry")}</button></p></div>` : `<div class="empty">${t("Lecture des notifications c411…", "Reading the c411 notifications…")}</div>`;
    const retry = box.querySelector("#repl-retry");
    if (retry) retry.onclick = () => guard(() => replacements_load(false));
    return box;
  }
  const finished = (r) => r.state === "removed" || r.state === "swapped";
  const open = d.items.filter((r) => !finished(r)), done = d.items.filter(finished);
  const ago = d.read_at ? Math.max(1, Math.round((d.now - d.read_at) / 60)) : 0;
  box.innerHTML = `<div class="unreg-head"><b>${t("Remplacements c411", "c411 replacements")}</b><span class="unreg-count">${d.count}</span>
      <span class="info-slot">${TLInfo.html(t("Torrents que c411 a retirés, ou remplacés par une version validée, lus dans vos notifications c411 sans les marquer comme lues. Seuls ceux que vos clients partagent encore sont listés. Le téléchargement du remplaçant est souvent gratuit jusqu’à une date limite : le plus proche d’abord.", "Torrents c411 removed, or replaced by a validated version, read from your c411 notifications without marking them read. Only those your clients still share are listed. The replacement is often free to download until a deadline: the nearest first."), t("Aide sur les remplacements c411", "Help on c411 replacements"))}</span>
      ${replSelectHead(open)}
      ${d.read_at ? `<small class="muted">${t(`Lu il y a ${ago} min`, `Read ${ago} min ago`)}</small>` : ""}
      <button type="button" class="link" id="repl-refresh" ${d.companion && !repl.loading ? "" : "disabled"} ${repl.loading ? 'aria-busy="true"' : ""}>${repl.loading ? t("Lecture des notifications…", "Reading the notifications…") : t("Actualiser", "Refresh")}</button></div>
    ${replQuickPicks(open)}
    ${open.length ? `<ul class="repl-list">${open.map((r) => replRow(r, d.now)).join("")}</ul>` : `<div class="empty">${replEmptyText(d)}</div>`}
    ${done.length ? `<h3 class="repl-sub">${t("Terminés", "Done")}</h3><ul class="repl-list">${done.map((r) => replRow(r, d.now)).join("")}</ul>` : ""}
    <div class="repl-bar" id="repl-bar" role="region" aria-label="${t("Sélection", "Selection")}" hidden></div>`;
  replWire(box, open, d);
  box.querySelector("#repl-refresh").onclick = (e) => guard(async () => { if (await replacements_load(true)) { const n = repl.data.new || 0; notify(n ? t(`Notifications c411 relues : ${n} nouvelle(s).`, `c411 notifications read: ${n} new.`) : t("Notifications c411 relues : rien de nouveau.", "c411 notifications read: nothing new."), "ok"); } }, e.currentTarget);
  box.querySelectorAll("[data-repl-remove]").forEach((b) => (b.onclick = () => replConfirmRemove(d.items.find((r) => r.key === b.dataset.replRemove))));
  box.querySelectorAll("[data-repl-replace]").forEach((b) => (b.onclick = () => replConfirmReplace(d.items.find((r) => r.key === b.dataset.replReplace), d.now)));
  replPoll();
  return box;
}
// Nothing is sent to the client before this dialog is confirmed.
function replConfirmRemove(r) {
  const dlg = $("dialog"), asked = environment.client;
  dlg.innerHTML = `<h2>${t("Retirer du client ?", "Remove from the client?")}</h2>
    <p><b>${escape(r.title)}</b>${r.year ? ` <span class="muted">${r.year}</span>` : ""}<br><small>${[r.quality, r.client_name].filter(Boolean).map(escape).join(" · ")}</small></p>
    <p>${t(`Le torrent est retiré de ${escape(r.client_name)}. ${r.library ? "Vos fichiers de la Bibliothèque restent en place." : "Ses fichiers ne sont pas supprimés."}`, `The torrent is removed from ${escape(r.client_name)}. ${r.library ? "Your Library files stay where they are." : "Its files are not deleted."}`)}</p>
    <p class="muted">${t("Il n’y a pas de remplaçant sur c411 : plus personne ne peut le recevoir de vous.", "There is no replacement on c411: nobody can get it from you any more.")}</p>
    <p><button id="repl-cancel">${t("Annuler", "Cancel")}</button> <button id="repl-ok" class="primary">${t("Retirer du client", "Remove from the client")}</button></p>`;
  dlg.showModal();
  $("repl-cancel").onclick = () => dlg.close();
  $("repl-ok").onclick = (e) => guard(async () => {
    $("repl-ok").disabled = true;
    try {
      const state = await request("replacement-remove", { id: r.key, client_id: asked, confirmed: true });
      repl.data = state; repl.client = asked;
      const { outcome, detail } = state.result;
      if (outcome === "removed") notify(t(`« ${r.title} » retiré de ${r.client_name}.`, `“${r.title}” removed from ${r.client_name}.`), "ok");
      else if (outcome === "uncertain") notify(t("Résultat incertain : le client n’a pas confirmé. Rien n’est renvoyé.", "Uncertain result: the client did not confirm. Nothing is sent again."));
      else notify(detail || t("Retrait impossible.", "Could not remove it."));
    } finally { dlg.close(); render(); }
  }, e.currentTarget);
  $("repl-cancel").focus();
}
// Nothing is sent to the client before this dialog is confirmed.
function replConfirmReplace(r, now) {
  const dlg = $("dialog"), asked = environment.client, rep = r.replacement;
  dlg.innerHTML = `<h2>${t("Remplacer par la nouvelle version ?", "Replace with the new version?")}</h2>
    <p><b>${escape(r.title)}</b>${r.year ? ` <span class="muted">${r.year}</span>` : ""}</p>
    <div class="kv"><span>${t("Téléchargé", "Downloaded")}</span><b>${escape(rep.quality || rep.name)}</b></div>
    <div class="kv"><span>${t("Où", "Where")}</span><b>${escape(r.client_name)}</b></div>
    <div class="kv"><span>${t("Ancien torrent", "Old torrent")}</span><b>${escape(r.quality || r.name)}</b></div>
    <p>${t("L’ancien torrent n’est retiré qu’une fois le nouveau terminé : tant que le téléchargement n’est pas fini, vous continuez de partager l’ancien.", "The old torrent is removed only once the new one completes: until the download ends, you keep seeding the old one.")}</p>
    ${r.library ? `<p>${t("Les fichiers de votre Bibliothèque sont échangés avec le remplaçant (parcours « Remplacer » habituel).", "Your Library files are swapped with the replacement (the usual Replace flow).")}</p>` : `<p>${t("Les fichiers de votre Bibliothèque ne sont pas touchés.", "Your Library files are not touched.")}</p>`}
    ${r.free_until == null ? "" : r.passed ? `<p class="repl-warn">${t(`Le délai gratuit (${replDate(r.free_until)}) est dépassé : ce téléchargement compte dans votre download.`, `The free period (${replDate(r.free_until)}) has passed: this download counts against your download.`)}</p>` : `<p>${t(`Gratuit jusqu’au ${replDate(r.free_until)} : ce téléchargement ne compte pas dans votre download.`, `Free until ${replDate(r.free_until)}: this download does not count against your download.`)}</p>`}
    <p><button id="repl-cancel">${t("Annuler", "Cancel")}</button> <button id="repl-ok" class="primary">${t("Remplacer", "Replace")}</button></p>`;
  dlg.showModal();
  $("repl-cancel").onclick = () => dlg.close();
  $("repl-ok").onclick = (e) => guard(async () => {
    $("repl-ok").disabled = true;
    try {
      const state = await request("replacement-replace", { id: r.key, client_id: asked, confirmed: true });
      repl.data = state; repl.client = asked;
      const { outcome, detail } = state.result;
      if (outcome === "replacing") notify(t("Téléchargement du remplaçant lancé.", "Replacement download started."), "ok");
      else if (outcome === "uncertain") notify(t("Résultat incertain : le client n’a pas confirmé. Rien n’est renvoyé.", "Uncertain result: the client did not confirm. Nothing is sent again."));
      else notify(detail || t("Remplacement impossible.", "Could not replace it."));
    } finally { dlg.close(); render(); }
  }, e.currentTarget);
  $("repl-cancel").focus();
}
// While a replacement downloads, the list reads its progress again every few seconds.
function replPoll() {
  if (repl.timer || !repl.on || !repl.data || !repl.data.items.some((r) => r.state === "downloading")) return;
  repl.timer = setTimeout(async () => {
    repl.timer = 0;
    if (!repl.on) return;
    const asked = repl.client, before = repl.data.items.filter((r) => r.state === "downloading").map((r) => r.key);
    try { repl.data = await request("replacements", { client_id: asked }); } catch { return; }
    render();
    for (const r of repl.data.items) if (before.includes(r.key) && r.state === "swapped") notify(r.ending
      ? t(`« ${r.title} » : fichiers échangés, l’ancien torrent finit son partage.`, `“${r.title}”: files swapped, the old torrent finishes its share.`)
      : t(`« ${r.title} » : fichiers échangés, ancien torrent retiré.`, `“${r.title}”: files swapped, old torrent removed.`), "ok");
  }, 3000);
}
// Called at the end of every paint: a tab strip above the Torrents screen.
function replacements_inject() {
  // Read when the screen opens, and again when the target client changes (the list follows the client).
  if (!repl.loading && repl.client !== environment.client && repl.failed !== environment.client) {
    repl.loading = true;
    const asked = environment.client;
    request("replacements", { client_id: asked }).then(
      (d) => { repl.data = d; repl.client = asked; repl.loading = false; render(); },
      () => { repl.failed = asked; repl.loading = false; },
    );
  }
  const count = repl.data ? `<span class="unreg-count">${repl.data.count}</span>` : "";
  const app = $("app");
  const tabs = document.createElement("div");
  tabs.className = "tabs repl-tabs"; tabs.setAttribute("role", "tablist");
  tabs.innerHTML = `<button type="button" role="tab" id="tab-torrents" class="${repl.on ? "" : "selected"}" aria-selected="${!repl.on}">Torrents</button><button type="button" role="tab" id="tab-repl" class="${repl.on ? "selected" : ""}" aria-selected="${repl.on}">${t("Remplacements c411", "c411 replacements")} ${count}</button>`;
  app.prepend(tabs);
  $("tab-torrents").onclick = () => { repl.on = false; render(); };
  $("tab-repl").onclick = () => guard(async () => {
    repl.on = true;
    await replacements_load(false);
    // Never read yet: read once, as the Owner would by pressing Actualiser.
    if (repl.data && !repl.data.read_at && repl.data.companion) await replacements_load(true);
  });
  if (!repl.on) return;
  [...app.children].forEach((n) => { if (n !== tabs) n.style.display = "none"; });
  const wrap = document.createElement("section");
  wrap.className = "panel repl-tab-panel"; wrap.append(replPanel());
  app.append(wrap);
}

// ---- Group actions: pick rows, then replace or remove them in one confirmation. ----
const replCan = { replace: (r) => r.replaceable && r.state !== "downloading", remove: (r) => !r.replaceable && r.removable };
function replSelectHead(open) {
  const pickable = open.filter((r) => replCan.replace(r) || replCan.remove(r));
  if (!pickable.length) return "";
  return `<label class="repl-all"><input type="checkbox" id="repl-all" /> ${t("Tout sélectionner", "Select all")}</label>
    <span class="info-slot">${TLInfo.html(t("Cochez des lignes pour les traiter d’un coup : « Remplacer » ne s’applique qu’aux torrents qui ont une nouvelle version, « Retirer du client » à ceux qui n’en ont pas. Chaque action demande confirmation, et aucun fichier n’est supprimé.", "Tick rows to handle them together: “Replace” only applies to torrents with a new version, “Remove from the client” to those without. Each action asks first, and no file is deleted."), t("Aide sur la sélection", "Help on selecting"))}</span>`;
}
function replQuickPicks(open) {
  const rp = open.some(replCan.replace), gone = open.some(replCan.remove);
  if (!rp && !gone) return "";
  return `<p class="repl-quick">${rp ? `<button type="button" class="link" id="repl-pick-replace">${t("Sélectionner les remplaçables", "Select replaceable")}</button>` : ""}${gone ? `<button type="button" class="link" id="repl-pick-gone">${t("Sélectionner les retirés sans remplaçant", "Select removed, no replacement")}</button>` : ""}</p>`;
}
function replSyncBar(box, open) {
  const rows = open.filter((r) => repl.sel.has(r.key)), rp = rows.filter(replCan.replace), rm = rows.filter(replCan.remove);
  box.querySelectorAll("[data-repl-pick]").forEach((c) => (c.checked = repl.sel.has(c.dataset.replPick)));
  const pickable = open.filter((r) => replCan.replace(r) || replCan.remove(r)), all = box.querySelector("#repl-all");
  if (all) { all.checked = pickable.length > 0 && rows.length === pickable.length; all.indeterminate = rows.length > 0 && rows.length < pickable.length; }
  const bar = box.querySelector("#repl-bar");
  bar.hidden = !rows.length;
  bar.innerHTML = `<b>${t(`${rows.length} sélectionné${rows.length > 1 ? "s" : ""}`, `${rows.length} selected`)}</b>
    <span class="repl-bar-actions"><button type="button" class="primary" id="repl-bulk-replace" ${rp.length ? "" : "disabled"}>${t(`Remplacer (${rp.length})`, `Replace (${rp.length})`)}</button>
    <button type="button" id="repl-bulk-remove" ${rm.length ? "" : "disabled"}>${t(`Retirer du client (${rm.length})`, `Remove from the client (${rm.length})`)}</button>
    <button type="button" class="link" id="repl-bulk-clear">${t("Annuler la sélection", "Clear selection")}</button></span>`;
  bar.querySelector("#repl-bulk-replace").onclick = () => replConfirmReplaceMany(rp, repl.data.now);
  bar.querySelector("#repl-bulk-remove").onclick = () => replConfirmRemoveMany(rm);
  bar.querySelector("#repl-bulk-clear").onclick = () => { repl.sel.clear(); replSyncBar(box, open); };
}
function replWire(box, open) {
  const keys = new Set(open.map((r) => r.key));
  repl.sel = new Set([...repl.sel].filter((k) => keys.has(k)));
  const sync = () => replSyncBar(box, open);
  box.querySelectorAll("[data-repl-pick]").forEach((c) => (c.onchange = () => { c.checked ? repl.sel.add(c.dataset.replPick) : repl.sel.delete(c.dataset.replPick); sync(); }));
  const pick = (test) => () => { repl.sel = new Set(open.filter(test).map((r) => r.key)); sync(); };
  const all = box.querySelector("#repl-all");
  if (all) all.onchange = () => { repl.sel = all.checked ? new Set(open.filter((r) => replCan.replace(r) || replCan.remove(r)).map((r) => r.key)) : new Set(); sync(); };
  const a = box.querySelector("#repl-pick-replace"), b = box.querySelector("#repl-pick-gone");
  if (a) a.onclick = pick(replCan.replace);
  if (b) b.onclick = pick(replCan.remove);
  sync();
}
// One row after the other through the single-row actions; a failure stops nothing (the row shows its own error).
async function replRunMany(rows, action, okOutcome, asked) {
  let ok = 0, failed = 0;
  const bar = document.getElementById("repl-bar");
  for (const [i, r] of rows.entries()) {
    if (bar) bar.innerHTML = `<b aria-live="polite">${i + 1} / ${rows.length}…</b>`;
    try {
      const state = await request(action, { id: r.key, client_id: asked, confirmed: true });
      repl.data = state; repl.client = asked;
      if (state.result && state.result.outcome === okOutcome) ok++; else failed++;
    } catch { failed++; }
  }
  repl.sel.clear();
  const msg = action === "replacement-remove"
    ? t(`${ok} torrent(s) retiré(s) du client`, `${ok} torrent(s) removed from the client`)
    : t(`${ok} téléchargement(s) de remplaçant lancé(s)`, `${ok} replacement download(s) started`);
  notify(failed ? t(`${msg}, ${failed} en échec.`, `${msg}, ${failed} failed.`) : `${msg}.`, failed ? "bad" : "ok");
}
const replTitles = (rows) => `<ul class="repl-names">${rows.map((r) => `<li><b>${escape(r.title)}</b>${r.year ? ` <span class="muted">${r.year}</span>` : ""}${r.season != null ? ` <span class="muted">· ${t(`saison ${r.season}`, `season ${r.season}`)}</span>` : ""}</li>`).join("")}</ul>`;
// Nothing is sent to the client before this dialog is confirmed.
function replConfirmRemoveMany(rows) {
  const dlg = $("dialog"), asked = environment.client, n = rows.length;
  dlg.innerHTML = `<h2>${t(`Retirer ${n} torrent${n > 1 ? "s" : ""} du client ?`, `Remove ${n} torrent${n > 1 ? "s" : ""} from the client?`)}</h2>
    ${replTitles(rows)}
    <p>${t("Les torrents sont retirés du client. Leurs fichiers ne sont pas supprimés, et ceux de votre Bibliothèque restent en place.", "The torrents are removed from the client. Their files are not deleted, and your Library files stay where they are.")}</p>
    <p class="muted">${t("Il n’y a pas de remplaçant sur c411 : plus personne ne peut les recevoir de vous.", "There is no replacement on c411: nobody can get them from you any more.")}</p>
    <p><button id="repl-cancel">${t("Annuler", "Cancel")}</button> <button id="repl-ok" class="primary">${t(`Retirer (${n})`, `Remove (${n})`)}</button></p>`;
  dlg.showModal();
  $("repl-cancel").onclick = () => dlg.close();
  $("repl-ok").onclick = (e) => guard(async () => {
    $("repl-ok").disabled = true;
    try {
      dlg.close();
      await replRunMany(rows, "replacement-remove", "removed", asked);
    } finally { dlg.close(); render(); }
  }, e.currentTarget);
  $("repl-cancel").focus();
}
// Nothing is sent to the client before this dialog is confirmed.
function replConfirmReplaceMany(rows, now) {
  const dlg = $("dialog"), asked = environment.client, n = rows.length;
  const free = rows.filter((r) => r.free_until != null && !r.passed), late = rows.filter((r) => r.free_until != null && r.passed);
  const line = (r) => `<li><b>${escape(r.title)}</b>${r.year ? ` <span class="muted">${r.year}</span>` : ""}${r.season != null ? ` <span class="muted">· ${t(`saison ${r.season}`, `season ${r.season}`)}</span>` : ""}<br><small class="muted">${escape((r.replacement && (r.replacement.quality || r.replacement.name)) || "")}</small></li>`;
  dlg.innerHTML = `<h2>${t(`Remplacer ${n} torrent${n > 1 ? "s" : ""} ?`, `Replace ${n} torrent${n > 1 ? "s" : ""}?`)}</h2>
    ${free.length ? `<h3 class="repl-group">${t(`Encore gratuits (${free.length})`, `Still free (${free.length})`)}</h3><ul class="repl-names">${free.map(line).join("")}</ul><p class="muted">${t("Ces téléchargements ne comptent pas dans votre download.", "These downloads do not count against your download.")}</p>` : ""}
    ${late.length ? `<h3 class="repl-group late">${t(`Délai dépassé (${late.length})`, `Past the deadline (${late.length})`)}</h3><ul class="repl-names">${late.map(line).join("")}</ul><p class="repl-warn">${t("Ces téléchargements comptent maintenant dans votre download.", "These downloads now count against your download.")}</p>` : ""}
    <p>${t("Chaque ancien torrent n’est retiré qu’une fois le nouveau terminé : d’ici là, vous continuez de partager l’ancien. Vos fichiers ne sont pas supprimés.", "Each old torrent is removed only once the new one completes: until then, you keep seeding the old one. Your files are not deleted.")}</p>
    <p><button id="repl-cancel">${t("Annuler", "Cancel")}</button> <button id="repl-ok" class="primary">${t(`Remplacer (${n})`, `Replace (${n})`)}</button></p>`;
  dlg.showModal();
  $("repl-cancel").onclick = () => dlg.close();
  $("repl-ok").onclick = (e) => guard(async () => {
    $("repl-ok").disabled = true;
    try {
      dlg.close();
      await replRunMany(rows, "replacement-replace", "replacing", asked);
    } finally { dlg.close(); render(); }
  }, e.currentTarget);
  $("repl-cancel").focus();
}
