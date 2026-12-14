"use strict";
// Two new tabs of Fichiers, both Owner only, next to Corbeille.
//   Orphelins (#263): files in the download folders that no torrent uses, sent to the Corbeille.
//   Nettoyage (#273): cleanup rules on watch state, what is listed during the grace period, what is kept.
// Loaded after view.js, which owns S, say, esc, size, tip, fail, api, render and load.

const PX = { orph: null, orphSel: new Set(), orphError: "", clean: null, cleanError: "" };
const plural = (n, one, many) => `${n} ${n > 1 ? many : one}`;
const sumSize = (rows) => rows.reduce((a, r) => a + r.size, 0);

// ---- Orphelins (#263) ----------------------------------------------------------------------
async function orphansLoad() {
  PX.orphError = "";
  try {
    PX.orph = await api("orphans");
    PX.orphSel = new Set([...PX.orphSel].filter((p) => PX.orph.orphans.some((o) => o.path === p)));
  } catch (e) { PX.orph = null; PX.orphError = e.message; } // 409: a client does not answer, nothing is listed
}
function orphansHTML() {
  const head = `<div class="row x-head"><h2>${say("Orphaned files", "Fichiers orphelins")}</h2>${tip("Files in the download folders that no torrent of any client uses. A file whose other name (hard link) is used by a torrent is not an orphan. Nothing is deleted: the files go to the Corbeille and can be restored.", "Fichiers des dossiers de téléchargement qu’aucun torrent d’aucun client n’utilise. Un fichier dont un autre nom (lien physique) est utilisé par un torrent n’est pas orphelin. Rien n’est supprimé : les fichiers vont à la Corbeille et peuvent être restaurés.", say("Help on orphaned files", "Aide sur les fichiers orphelins"))}`;
  if (PX.orphError) return `${head}</div><div class="note warn row">${esc(PX.orphError)}</div>`;
  const o = PX.orph;
  if (!o) return `${head}</div><div class="empty">…</div>`;
  const picked = o.orphans.filter((r) => PX.orphSel.has(r.path));
  const all = o.orphans.length > 0 && picked.length === o.orphans.length;
  return `${head}<span class="grow"></span>${o.count ? `<span class="muted x-total">${plural(o.count, say("file", "fichier"), say("files", "fichiers"))}, ${size(o.size)}</span>` : ""}
    <button type="button" data-x="orph-refresh">${say("Refresh", "Actualiser")}</button>
    <button type="button" class="danger" data-x="orph-trash" ${picked.length ? "" : "disabled"}>${say("Send to the Corbeille", "Envoyer à la Corbeille")}${picked.length ? ` (${picked.length} · ${size(sumSize(picked))})` : ""}</button></div>
    ${o.orphans.length ? `<div class="panel"><table class="list x-list"><thead><tr><th style="width:34px"><input type="checkbox" data-x="orph-all" ${all ? "checked" : ""} aria-label="${say("Select all", "Tout sélectionner")}"></th><th>${say("Name", "Nom")}</th><th>${say("Folder", "Dossier")}</th><th class="num">${say("Size", "Taille")}</th></tr></thead><tbody>
      ${o.orphans.map((r) => `<tr class="${PX.orphSel.has(r.path) ? "sel" : ""}"><td><input type="checkbox" data-x="orph-pick" data-p="${esc(r.path)}" ${PX.orphSel.has(r.path) ? "checked" : ""} aria-label="${esc(r.name)}"></td>
        <td class="name" title="${esc(r.path)}">${esc(r.name)}${r.linked ? ` <span class="badge">${say("linked", "lié")}</span>${tip("Another name of this file exists elsewhere (a hard link) and no torrent uses it. Trashing this name keeps the other one.", "Un autre nom de ce fichier existe ailleurs (lien physique) et aucun torrent ne l’utilise. Mettre ce nom à la Corbeille garde l’autre.", say("Details", "Détails"))}` : ""}</td>
        <td class="muted">${esc(r.folder)}</td><td class="num">${size(r.size)}</td></tr>`).join("")}</tbody></table></div>`
      : `<div class="empty">${say("No orphaned file.", "Aucun fichier orphelin.")}</div>`}`;
}

// ---- Nettoyage (#273) ---------------------------------------------------------------------
const DAYS = 86400;
async function cleanupLoad() {
  PX.cleanError = "";
  try { S.org ||= await api("organisation"); PX.clean = await api("cleanup"); } catch (e) { PX.clean = null; PX.cleanError = e.message; }
}
const finText = (f) => {
  const parts = [];
  if (f.use_time) parts.push(f.hours % 24 === 0 ? `${f.hours / 24} ${say("d", "j")}` : `${f.hours} h`);
  if (f.use_ratio) parts.push(`ratio ${f.ratio}`);
  if (!parts.length) return say("no wait", "sans attente");
  return parts.join(parts.length === 2 ? (f.combine === "all" ? say(" and ", " et ") : say(" or ", " ou ")) : "");
};
const SCOPES = { films: ["Films", "Films"], series: ["Series (seasons)", "Séries (saisons)"], both: ["Both", "Les deux"] };
const libraryOf = (rule) => S.org?.libraries.find((l) => l.path === rule.folder);
const ruleTitle = (r) => (r.folder ? `${say("Library", "Bibliothèque")} ${libraryOf(r) ? oname(libraryOf(r)) : r.folder.split("/").filter(Boolean).pop()}` : say("Every library", "Toutes les bibliothèques"));
const num = (v) => String(v).replace(".", fr() ? "," : ".");
function ruleSentence(r) {
  const bits = [
    say(...SCOPES[r.scope]),
    r.watched_by === "everyone" ? say("watched by every account", "vus par tous les comptes") : say("watched by at least one account", "vus par au moins un compte"),
    say(`older than ${r.older_days} d since ${r.basis === "added" ? "the addition" : "the last watch"}`, `plus anciens que ${r.older_days} j depuis ${r.basis === "added" ? "l’ajout" : "le dernier visionnage"}`),
  ];
  if (r.min_size) bits.push(say(`at least ${size(r.min_size)}`, `au moins ${size(r.min_size)}`));
  if (r.min_rating) bits.push(say(`rated ${num(r.min_rating)} or more`, `noté ${num(r.min_rating)} ou plus`));
  if (r.max_rating) bits.push(say(`rated ${num(r.max_rating)} or less`, `noté ${num(r.max_rating)} ou moins`));
  return bits.join(" · ");
}
function candidateStatus(c) {
  if (c.state === "waiting-share") return `<span class="badge warn">${say("Waiting for the end of sharing", "En attente de la fin du partage")}</span>${tip(`${c.reason || ""} The torrent is never cut short: it leaves with its Fin du partage rule.`.trim(), `${c.reason || ""} Le torrent n’est jamais coupé en avance : il part avec sa règle de fin du partage.`.trim(), say("Details", "Détails"))}`;
  if (c.state === "failed") return `<span class="badge bad">${say("Failed", "Échec")}</span>${tip(c.reason, c.reason, say("Details", "Détails"))}`;
  const days = Math.max(0, Math.ceil((c.trash_at - Date.now() / 1000) / DAYS));
  return `<span class="badge">${days <= 0 ? say("Tonight", "Ce soir") : say(`In ${days} d`, `Dans ${days} j`)}</span>`;
}
const kindWord = (k) => (k === "season" ? say("Season", "Saison") : say("Film", "Film"));
function cleanupHTML() {
  const head = `<div class="row x-head"><h2>${say("Cleanup", "Nettoyage")}</h2>${tip("A film or a season that matches a rule is listed during the grace period, then goes to the Corbeille, where you can restore it. A kept item never matches again. A torrent that still shares waits for the rule’s end of sharing: it is never cut short. An item restored from the Corbeille is kept.", "Un film ou une saison qui correspond à la règle est listé pendant le délai, puis part à la Corbeille, d’où tu peux le restaurer. Un élément gardé ne correspond plus jamais. Un torrent qui partage encore attend la règle de fin du partage : il n’est jamais coupé en avance. Un élément restauré depuis la Corbeille est gardé.", say("Help on cleanup", "Aide sur le nettoyage"))}<span class="grow"></span>
    <button type="button" data-x="clean-eval">${say("Evaluate now", "Évaluer maintenant")}</button><button type="button" class="primary" data-x="clean-add">${say("Add a rule", "Ajouter une règle")}</button></div>`;
  if (PX.cleanError) return `${head}<div class="note warn row">${esc(PX.cleanError)}</div>`;
  const c = PX.clean;
  if (!c) return `${head}<div class="empty">…</div>`;
  // The media servers the last pass could not read (#48).
  const SERVER = { plex: "Plex", jellyfin: "Jellyfin" };
  const unread = (c.unreadable || []).map((k) => esc(SERVER[k] || k)).join(", ");
  const warn = unread ? `<div class="note warn row">${say(`${unread} couldn’t be read at the last pass.`, `${unread} n’a pas pu être lu au dernier passage.`)}${tip(
    `What only ${unread} had seen as watched keeps its place and its grace period, and nothing goes to the Corbeille on its word alone until it answers again.`,
    `Ce que seul ${unread} avait vu garde sa place et son délai, et rien ne part à la Corbeille sur sa seule parole tant qu’il ne répond pas.`,
    say("Details", "Détails"))}</div>` : "";
  const rules = c.rules.length ? c.rules.map((r) => `<div class="card x-rule ${r.enabled ? "" : "off"}"><div class="row"><b class="grow">${esc(r.name || ruleTitle(r))}${r.folder ? ` <small class="muted">${esc(r.folder)}</small>` : ""}</b>
      <label class="og-auto">${osw(r.enabled, `data-x="rule-on" data-id="${r.id}"`, say("Enabled", "Activée"))}<span>${say("Enabled", "Activée")}</span></label>
      <button type="button" class="small" data-x="clean-edit" data-id="${r.id}">${say("Edit", "Modifier")}</button><button type="button" class="small quiet danger" data-x="rule-del" data-id="${r.id}" aria-label="${say("Delete the rule", "Supprimer la règle")}">✕</button></div>
      <p class="muted">${ruleSentence(r)}</p><p class="muted"><small>${say(`Trash after ${r.grace_days} d · end of sharing: ${finText(r.fin)}`, `Corbeille après ${r.grace_days} j · fin du partage : ${finText(r.fin)}`)}</small></p></div>`).join("")
    : `<div class="empty">${say("No rule yet: nothing is ever cleaned up on its own.", "Aucune règle : rien n’est jamais nettoyé tout seul.")}</div>`;
  const row = (cells) => `<tr>${cells.map((x) => `<td ${x[1] || ""}>${x[0]}</td>`).join("")}</tr>`;
  const coming = c.candidates.length ? `<div class="panel"><table class="list x-list"><thead><tr><th>${say("Title", "Titre")}</th><th>${say("Type", "Type")}</th><th class="num">${say("Size", "Taille")}</th><th>${say("Status", "État")}</th><th></th></tr></thead><tbody>
      ${c.candidates.map((x) => row([[`<span class="x-label" title="${esc(x.paths?.[0] || "")}">${esc(x.label)}</span>`, 'class="name"'], [kindWord(x.kind)], [size(x.size), 'class="num"'], [candidateStatus(x)], [`<button type="button" class="small" data-x="cand-keep" data-id="${x.id}">${say("Keep", "Garder")}</button>`, 'class="num"']])).join("")}</tbody></table></div>`
    : `<div class="empty">${say("Nothing is coming up.", "Rien à venir.")}</div>`;
  const kept = c.kept.length ? `<div class="panel"><table class="list x-list"><tbody>${c.kept.map((k) => row([[esc(k.label), 'class="name"'], [`<small>${ago(k.at)}</small>`], [`<button type="button" class="small quiet" data-x="kept-del" data-id="${k.id}">${say("Stop keeping", "Ne plus garder")}</button>`, 'class="num"']])).join("")}</tbody></table></div>` : `<div class="empty">${say("Nothing kept.", "Rien de gardé.")}</div>`;
  const trashed = c.trashed.length ? `<div class="panel"><table class="list x-list"><tbody>${c.trashed.map((t) => row([[esc(t.label), 'class="name"'], [kindWord(t.kind)], [size(t.size), 'class="num"'], [`<small>${ago(t.acted)}</small>`]])).join("")}</tbody></table></div>
      <p class="muted"><button type="button" class="small quiet" data-tab="trash">${say("Open the Corbeille", "Ouvrir la Corbeille")}</button> ${say("Restoring an item there keeps it.", "Restaurer un élément là-bas le garde.")}</p>` : `<div class="empty">${say("Nothing sent to the Corbeille.", "Rien mis à la Corbeille.")}</div>`;
  return `${head}${warn}<section class="sect"><h3>${say("Rules", "Règles")} <span class="badge">${c.rules.length}</span></h3><div class="x-rules">${rules}</div></section>
    <section class="sect"><h3>${say("Coming up", "À venir")} <span class="badge ${c.candidates.length ? "warn" : ""}">${c.candidates.length}</span></h3>${coming}</section>
    <section class="sect"><h3>${say("Kept", "Gardés")} <span class="badge">${c.kept.length}</span></h3>${kept}</section>
    <section class="sect"><h3>${say("Sent to the Corbeille", "Mis à la Corbeille")} <span class="badge">${c.trashed.length}</span></h3>${trashed}</section>`;
}
// The rule's sheet: every field of POST /api/media/cleanup/rules.
function ruleSheet(rule) {
  const r = rule || { folder: "", name: "", scope: "films", watched_by: "everyone", older_days: 60, basis: "added", min_size: 0, min_rating: 0, max_rating: 0, grace_days: 7, fin: { use_time: true, hours: 168, use_ratio: true, ratio: 1, combine: "any" }, enabled: true };
  const folders = (S.org?.libraries || []).map((l) => ({ path: l.path, label: `${oname(l)} · ${l.path}` })); // the organised libraries of the board
  const opt = (v, cur, label) => `<option value="${esc(v)}" ${String(v) === String(cur) ? "selected" : ""}>${label}</option>`;
  const field = (label, html, help) => `<label class="x-field"><span>${label}${help ? ` ${help}` : ""}</span>${html}</label>`;
  const num = (k, v, extra = "") => `<input type="number" min="0" data-f="${k}" value="${v}" ${extra}>`;
  const d = $("dialog");
  d.className = "sheet"; d.dataset.rule = rule ? rule.id : ""; d.onclick = (ev) => { if (ev.target.closest("[data-close]")) d.close(); };
  d.innerHTML = `<div class="row between"><h2>${rule ? say("Edit the rule", "Modifier la règle") : say("Add a rule", "Ajouter une règle")}</h2><button type="button" class="quiet" data-close aria-label="${say("Close", "Fermer")}">✕</button></div>
    <div class="x-form">
    ${field(say("Library folder", "Dossier de la bibliothèque"), `<select data-f="folder">${opt("", r.folder, say("Every library", "Toutes les bibliothèques"))}${folders.map((f) => opt(f.path, r.folder, esc(f.label))).join("")}</select>`)}
    ${field(say("Content", "Contenu"), `<select data-f="scope">${Object.entries(SCOPES).map(([v, t]) => opt(v, r.scope, say(...t))).join("")}</select>`)}
    ${field(say("Watched by", "Vu par"), `<select data-f="watched_by">${opt("everyone", r.watched_by, say("Every account", "Tous les comptes"))}${opt("any", r.watched_by, say("At least one account", "Au moins un compte"))}</select>`, tip("Médias keeps who watched what, per account and Viewer. Jellyfin and Plex count too once connected.", "Médias garde qui a vu quoi, par compte et par Viewer. Jellyfin et Plex comptent aussi une fois connectés.", say("Details", "Détails")))}
    ${field(say("Older than (days)", "Plus ancien que (jours)"), `<span class="x-pair">${num("older_days", r.older_days)}<select data-f="basis">${opt("added", r.basis, say("since the addition", "depuis l’ajout"))}${opt("watched", r.basis, say("since the last watch", "depuis le dernier visionnage"))}</select></span>`)}
    ${field(say("Minimum size (GB)", "Taille minimale (Go)"), num("min_size_gb", r.min_size ? +(r.min_size / 1e9).toFixed(1) : 0, 'step="0.1"'), tip("0 means no limit.", "0 : sans limite.", say("Details", "Détails")))}
    ${field(say("Minimum / maximum rating", "Note minimale / maximale"), `<span class="x-pair">${num("min_rating", r.min_rating, 'max="10" step="0.1"')}${num("max_rating", r.max_rating, 'max="10" step="0.1"')}</span>`, tip("0 means no limit.", "0 : sans limite.", say("Details", "Détails")))}
    ${field(say("Delay before the Corbeille (days)", "Délai avant la Corbeille (jours)"), num("grace_days", r.grace_days), tip("The item is listed in “Coming up” during this delay. Keep it there to protect it.", "L’élément est listé dans « À venir » pendant ce délai. Gardez-le là pour le protéger.", say("Details", "Détails")))}
    <fieldset class="x-fin"><legend>${say("End of sharing", "Fin du partage")} ${tip("Same rule as when an old version is replaced: a seed that still shares waits for it before it leaves.", "Même règle que pour une ancienne version remplacée : un seed qui partage encore l’attend avant de partir.", say("Details", "Détails"))}</legend>
      <label class="row"><input type="checkbox" data-f="fin_use_time" ${r.fin.use_time ? "checked" : ""}> ${say("After", "Après")} ${num("fin_hours", r.fin.hours, 'style="width:90px"')} h</label>
      <label class="row"><input type="checkbox" data-f="fin_use_ratio" ${r.fin.use_ratio ? "checked" : ""}> ${say("Ratio of", "Ratio de")} ${num("fin_ratio", r.fin.ratio, 'step="0.1" style="width:90px"')}</label>
      <label class="row">${say("Both conditions", "Conditions")} <select data-f="fin_combine">${opt("any", r.fin.combine, say("either one", "l’une ou l’autre"))}${opt("all", r.fin.combine, say("both", "les deux"))}</select></label></fieldset>
    <label class="row"><input type="checkbox" data-f="enabled" ${r.enabled ? "checked" : ""}> ${say("Enabled", "Activée")}</label></div>
    <div class="dialog-foot"><button type="button" data-close>${say("Cancel", "Annuler")}</button><button type="button" class="primary" data-x="rule-save">${say("Save", "Enregistrer")}</button></div>`;
  d.showModal();
}
function ruleBody() {
  const d = $("dialog"), v = (k) => d.querySelector(`[data-f="${k}"]`);
  const n = (k) => Number(v(k).value) || 0;
  return { folder: v("folder").value, name: "", scope: v("scope").value, watched_by: v("watched_by").value, older_days: n("older_days"), basis: v("basis").value, min_size: Math.round(n("min_size_gb") * 1e9), min_rating: n("min_rating"), max_rating: n("max_rating"), grace_days: n("grace_days"),
    fin: { use_time: v("fin_use_time").checked, hours: n("fin_hours") || 168, use_ratio: v("fin_use_ratio").checked, ratio: n("fin_ratio") || 1, combine: v("fin_combine").value }, enabled: v("enabled").checked };
}

// ---- Wires -----------------------------------------------------------------------------------
async function px(fn) { try { await fn(); } catch (e) { fail(e); } }
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-x]");
  if (!t) return;
  const k = t.dataset.x, id = t.dataset.id;
  const again = async () => { await (S.tab === "orphans" ? orphansLoad() : cleanupLoad()); render(); };
  if (k === "orph-refresh") return px(again);
  if (k === "orph-trash") {
    const rows = PX.orph.orphans.filter((r) => PX.orphSel.has(r.path)), d = $("dialog");
    d.className = "";
    d.innerHTML = `<h2>${say("Send to the Corbeille", "Envoyer à la Corbeille")}</h2><p>${plural(rows.length, say("orphaned file", "fichier orphelin"), say("orphaned files", "fichiers orphelins"))}, ${size(sumSize(rows))}.</p>
      <div class="note row">${say("Nothing is deleted: the files stay in the Corbeille for the retention delay and can be restored from there or from the Task’s undo.", "Rien n’est supprimé : les fichiers restent dans la Corbeille pendant le délai de conservation et peuvent être restaurés de là ou depuis l’annulation de la Tâche.")}</div>
      <div class="dialog-foot"><button type="button" data-close>${say("Cancel", "Annuler")}</button><button type="button" class="primary danger-fill" data-x="orph-go">${say("Send to the Corbeille", "Envoyer à la Corbeille")}</button></div>`;
    d.onclick = (ev) => { if (ev.target.closest("[data-close]")) d.close(); };
    return d.showModal();
  }
  if (k === "orph-go") return px(async () => { const paths = [...PX.orphSel]; $("dialog").close(); await api("orphans/trash", { paths }); PX.orphSel.clear(); TLToast.show(say("Started: follow it in Tasks.", "Lancé : suivez-le dans Tâches.")); await again(); });
  if (k === "clean-eval") return px(async () => { const r = await api("cleanup/evaluate", {}); TLToast.show(say(`${r.trashed} item(s) sent to the Corbeille.`, `${r.trashed} élément(s) mis à la Corbeille.`)); await again(); });
  if (k === "clean-add") return ruleSheet(null);
  if (k === "clean-edit") return ruleSheet(PX.clean.rules.find((r) => String(r.id) === id));
  if (k === "rule-save") return px(async () => { const rid = $("dialog").dataset.rule, body = ruleBody(); $("dialog").close(); await (rid ? api(`cleanup/rules/${rid}`, { ...body, _method: "PUT" }) : api("cleanup/rules", body)); TLToast.show(say("Rule saved.", "Règle enregistrée.")); await again(); });
  if (k === "rule-on") { const r = PX.clean.rules.find((x) => String(x.id) === id); return px(async () => { await api(`cleanup/rules/${id}`, { ...r, enabled: !r.enabled, _method: "PUT" }); await again(); }); }
  if (k === "rule-del") return px(async () => { await api(`cleanup/rules/${id}`, { _method: "DELETE" }); await again(); });
  if (k === "cand-keep") return px(async () => { await api(`cleanup/candidates/${id}/keep`, {}); TLToast.show(say("Kept: it never matches again.", "Gardé : il ne correspond plus jamais.")); await again(); });
  if (k === "kept-del") return px(async () => { await api(`cleanup/kept/${id}`, { _method: "DELETE" }); await again(); });
});
document.addEventListener("change", (e) => {
  const k = e.target.dataset?.x;
  if (k === "orph-all") { PX.orphSel = e.target.checked ? new Set(PX.orph.orphans.map((r) => r.path)) : new Set(); render(); }
  if (k === "orph-pick") { e.target.checked ? PX.orphSel.add(e.target.dataset.p) : PX.orphSel.delete(e.target.dataset.p); render(); }
});
