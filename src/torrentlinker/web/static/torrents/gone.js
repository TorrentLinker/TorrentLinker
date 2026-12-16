"use strict";
/* « Trackers disparus » (#50) in Torrents. The torrents whose every tracker was removed from
   TorrentLinker or has not answered for N days, split by what removing them means. Removing never
   deletes a file; the obsolete tags can go from the torrents that stay. Both ask first. */
const gone = { on: false, data: null, loading: false, client: undefined, failed: undefined, picked: new Set(), deadPicked: new Set(), repl: {}, stopped: "" };
const goneSize = (n) => `${(n / 1073741824).toFixed(1).replace(".", t(",", "."))} ${t("Go", "GB")}`;
async function gone_load(days) {
  const asked = environment.client;
  gone.loading = true; render();
  try {
    gone.data = await request("gone-trackers", { client_id: asked, ...(days ? { days } : {}) });
    gone.client = asked; gone.failed = undefined; gone.error = "";
  } catch (error) {
    gone.failed = asked; gone.error = error.message;
  } finally { gone.loading = false; render(); }
}
/* Every tracker of the torrent with its state (r.trackers), not only the first. */
function goneState(x) {
  if (x.state === "removed") return t("retiré de TorrentLinker", "removed from TorrentLinker");
  if (x.state === "silent") return t(`sans réponse depuis ${x.silent_days} jours`, `no answer for ${x.silent_days} days`);
  return t("répond", "answers");
}
function goneTrackers(list) {
  return list.map((x) => `<span class="gone-tk ${x.state}"><b>${escape(x.host)}</b> : ${goneState(x)}</span>`).join(" · ");
}
/* One plain line on what the action does to this row. */
function goneEffect(r, group) {
  if (group === "crossseed") {
    return r.partner
      ? t(`Retirer ce torrent : « ${escape(r.partner.name)} », un autre torrent, continue de partager les mêmes fichiers sur <b>${escape(r.partner.tracker)}</b>. Aucun fichier supprimé.`, `Remove this torrent: “${escape(r.partner.name)}”, another torrent, keeps sharing the same files on <b>${escape(r.partner.tracker)}</b>. No file deleted.`)
      : t(`Retirer ce torrent : la Bibliothèque garde les mêmes fichiers (${escape(r.library)}). Aucun fichier supprimé.`, `Remove this torrent: the Library keeps the same files (${escape(r.library)}). No file deleted.`);
  }
  return t(`Retirer ce torrent : ses fichiers restent dans ${escape(r.folder)}.`, `Remove this torrent: its files stay in ${escape(r.folder)}.`);
}
function goneRow(r, group) {
  return `<li class="repl-row"><label class="gone-pick"><input type="checkbox" data-gone-pick="${escape(r.key)}" ${gone.picked.has(r.key) ? "checked" : ""}></label>
    <div class="repl-main"><div class="repl-title"><b>${escape(r.name)}</b></div>
      <div class="repl-meta">${escape(r.client_name)} · ${goneSize(r.size)}</div>
      <div class="repl-meta gone-tks">${goneTrackers(r.trackers)}</div>
      <div class="gone-effect">${goneEffect(r, group)}</div>${goneReplLine(r)}</div>
    <div class="gone-row-act"><button type="button" data-gone-find="${escape(r.key)}">${t("Chercher un remplaçant", "Find a replacement")}</button></div></li>`;
}
/* The replacement search (#53), per row, then per bar. */
const goneReason = (s) => (s || "").split("; ").map((p) => TLToast.translate(p)).join(" ; ") || t("Aucun remplaçant trouvé", "No replacement found");
function goneReplLine(r) {
  const x = gone.repl[r.key];
  if (!x) return "";
  if (x.error) return `<div class="repl-meta gone-none">${escape(TLToast.translate(x.error))}</div>`;
  if (x.checking) return `<div class="repl-meta gone-found">${t("Vérification en cours", "Checking")}</div>`;
  if (x.found && x.proposals?.length) return `<div class="repl-meta gone-found"><b>${t(`${x.found} remplaçant trouvé`, `${x.found} replacement found`)}</b> <button type="button" data-gone-add="${escape(r.key)}">${t("Ajouter", "Add")}</button></div>`;
  return `<div class="repl-meta gone-none">${escape(goneReason(x.reason))}</div>`;
}
function goneAdd(r) {
  const dlg = $("dialog"), x = gone.repl[r.key], proposal = x.proposals[0];
  dlg.innerHTML = `<h2>${t("Ajouter le remplaçant ?", "Add the replacement?")}</h2>
    <ul class="gone-sum"><li>${t("Pour", "For")} <b>${escape(r.name)}</b></li><li>${t("Client", "Client")} : ${escape(r.client_name)}</li><li>${t("Dossier", "Save path")} : ${escape(proposal.save_path)}</li></ul>
    <p>${t("Le torrent est ajouté arrêté, puis ses fichiers sont vérifiés. Rien n’est téléchargé.", "The torrent is added stopped, then its files are checked. Nothing is downloaded.")}</p>
    <p><button id="gone-cancel">${t("Annuler", "Cancel")}</button> <button id="gone-ok" class="primary">${t("Ajouter", "Add")}</button></p>`;
  dlg.showModal();
  $("gone-cancel").onclick = () => dlg.close();
  $("gone-ok").onclick = (e) => guard(async () => {
    try {
      await request("replace-add", { id: proposal.id, client_id: r.key.split(":")[0] });
      gone.repl[r.key] = { checking: true };
    } catch (error) { gone.repl[r.key] = { ...x, error: error.message }; }
    finally { dlg.close(); render(); }
  }, e.currentTarget);
  $("gone-cancel").focus();
}
async function goneJob(id) {
  for (;;) {
    const job = await request("replace-job", { id });
    if (job.status === "completed") return job.result;
    if (!["queued", "running"].includes(job.status)) throw new Error(job.error || "Operation cancelled.");
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
}
async function goneFind(rows) {
  const opts = await request("replace-indexers", { client_id: rows[0].key.split(":")[0] });
  const dlg = $("dialog");
  dlg.innerHTML = `<h2>${t("Chercher un remplaçant", "Find a replacement")} <span class="unreg-count">${rows.length}</span></h2>
    <p>${t("Seul un torrent avec les mêmes fichiers et tailles est proposé. Rien n’est téléchargé ; chaque ajout est confirmé.", "Only a torrent with the same files and sizes is proposed. Nothing is downloaded; each add is confirmed.")}</p>
    <p class="muted">${t("Indexers à interroger", "Indexers to search")}</p>
    <ul class="gone-sum gone-idx">${opts.indexers.map((i) => `<li><label><input type="checkbox" data-gone-idx="${escape(i.id)}" ${opts.last.includes(i.id) ? "checked" : ""}> ${escape(i.name)}</label></li>`).join("")}</ul>
    <p><button id="gone-cancel">${t("Annuler", "Cancel")}</button> <button id="gone-ok" class="primary">${t("Chercher", "Search")}</button></p>`;
  dlg.showModal();
  const ok = $("gone-ok"), ids = () => [...dlg.querySelectorAll("[data-gone-idx]:checked")].map((c) => c.dataset.goneIdx);
  const sync = () => (ok.disabled = !ids().length);
  dlg.querySelectorAll("[data-gone-idx]").forEach((c) => (c.onchange = sync)); sync();
  $("gone-cancel").onclick = () => dlg.close();
  ok.onclick = (e) => guard(async () => {
    try {
      gone.stopped = "";
      const byClient = {};
      rows.forEach((r) => (byClient[r.key.split(":")[0]] ||= []).push(r));
      for (const [client_id, list] of Object.entries(byClient)) {
        const { id } = await request("replace-search", { client_id, hashes: list.map((r) => r.key.split(":")[1]), indexer_ids: ids() });
        const result = await goneJob(id);
        for (const x of result.torrents) gone.repl[client_id + ":" + x.hash] = { found: x.found, reason: x.reason, proposals: x.proposals || [] };
        if (result.stopped) gone.stopped = result.stopped;
      }
    } finally { dlg.close(); render(); }
  }, e.currentTarget);
}
function goneGroup(id, title, help, rows) {
  if (!rows.length) return "";
  const all = rows.every((r) => gone.picked.has(r.key));
  return `<h3 class="repl-sub gone-sub"><label><input type="checkbox" data-gone-all="${id}" ${all ? "checked" : ""}> ${title}</label> <span class="unreg-count">${rows.length}</span>
      <span class="info-slot">${TLInfo.html(help, title)}</span></h3>
    <ul class="repl-list">${rows.map((r) => goneRow(r, id)).join("")}</ul>`;
}
function gonePanel() {
  const d = gone.data, box = document.createElement("div");
  box.className = "unreg-panel repl-panel"; box.id = "gone-panel";
  if (!d) {
    box.innerHTML = gone.error ? `<div class="empty">${escape(TLToast.translate(gone.error))}<p><button type="button" id="gone-retry">${t("Réessayer", "Retry")}</button></p></div>` : `<div class="empty">${t("Lecture des trackers…", "Reading the trackers…")}</div>`;
    const retry = box.querySelector("#gone-retry");
    if (retry) retry.onclick = () => guard(() => gone_load());
    return box;
  }
  const rows = [...d.crossseed, ...d.sole];
  for (const k of [...gone.picked]) if (!rows.some((r) => r.key === k)) gone.picked.delete(k);
  const n = gone.picked.size;
  for (const k of [...gone.deadPicked]) if (!(d.dead || []).some((r) => r.key === k && r.can_untrack)) gone.deadPicked.delete(k);
  box.innerHTML = `<div class="unreg-head"><b>${t("Trackers disparus", "Gone trackers")}</b><span class="unreg-count">${d.count}</span>
      <span class="info-slot">${TLInfo.html(t("Torrents dont chaque tracker a été retiré de TorrentLinker, ou ne répond plus depuis le nombre de jours choisi. Un torrent privé sans tracker ne trouve plus de pairs : il ne partage plus rien. Les retirer d’ici ne supprime jamais de fichier.", "Torrents whose every tracker was removed from TorrentLinker, or has not answered for the chosen number of days. A private torrent with no tracker finds no peers: it no longer shares anything. Removing them from here never deletes a file."), t("Aide sur les trackers disparus", "Help on gone trackers"))}</span>
      <span class="grow"></span>
      <label class="gone-days">${t("Sans réponse depuis", "No answer for")} <input type="number" id="gone-days" min="1" max="365" value="${d.days}"> ${t("jours", "days")}</label></div>
    ${gone.stopped ? `<p class="gone-stopped" role="status">${t("Recherche arrêtée", "Search stopped")} : ${escape(TLToast.translate(gone.stopped))}</p>` : ""}
    ${rows.length ? `${goneGroup("crossseed", t("Cross-seeds", "Cross-seeds"), t("Leurs fichiers servent aussi à un autre torrent ou à la Bibliothèque : les retirer ne fait rien perdre, l’original continue son partage.", "Their files are also used by another torrent or the Library: removing them loses nothing, the original keeps seeding."), d.crossseed)}
      ${goneGroup("sole", t("Seuls à détenir leurs fichiers", "Sole holders of their files"), t("Aucun autre torrent n’utilise ces fichiers (un téléchargement ou un upload fait sur ce tracker). Le torrent peut partir ; ses fichiers restent où ils sont, dans la Bibliothèque ou le dossier de téléchargement.", "No other torrent uses these files (a download or an upload made on that tracker). The torrent can go; its files stay where they are, in the Library or the download folder."), d.sole)}
      <div class="gone-bar"><span>${n ? t(`${n} sélectionné(s) · ${goneSize(rows.filter((r) => gone.picked.has(r.key)).reduce((a, r) => a + r.size, 0))}`, `${n} selected · ${goneSize(rows.filter((r) => gone.picked.has(r.key)).reduce((a, r) => a + r.size, 0))}`) : t("Cochez les torrents à retirer.", "Tick the torrents to remove.")}</span>
        <button type="button" id="gone-find" ${n ? "" : "disabled"}>${n ? t(`Chercher un remplaçant (${n})`, `Find a replacement (${n})`) : t("Chercher un remplaçant", "Find a replacement")}</button>
        <button type="button" class="primary" id="gone-remove" ${n ? "" : "disabled"}>${n ? t(`Retirer les torrents (${n})`, `Remove the torrents (${n})`) : t("Retirer les torrents", "Remove the torrents")}</button></div>`
      : `<div class="empty">${t("Aucun torrent d’un tracker disparu.", "No torrent of a gone tracker.")}</div>`}
    ${goneDead(d.dead || [])}
    ${d.tagged.length ? `<h3 class="repl-sub gone-sub">${t("Étiquettes obsolètes", "Obsolete tags")} <span class="unreg-count">${d.tagged.length}</span>
        <span class="info-slot">${TLInfo.html(t("Ces torrents restent : ils partagent sur un tracker actif, mais portent encore l’étiquette d’un tracker disparu ou « cross-seed ». Seules ces étiquettes sont retirées.", "These torrents stay: they seed on an active tracker, but still carry the tag of a gone tracker or « cross-seed ». Only those tags are removed."), t("Aide sur les étiquettes obsolètes", "Help on obsolete tags"))}</span></h3>
      <ul class="repl-list">${d.tagged.map((r) => `<li class="repl-row"><div class="repl-main"><div class="repl-title"><b>${escape(r.name)}</b></div><div class="repl-meta">${escape(r.client_name)} · ${r.tags.map((x) => `<span class="repl-tag removed">${escape(x)}</span>`).join(" ")}</div></div></li>`).join("")}</ul>
      <p class="gone-actions"><button type="button" id="gone-untag">${t(`Retirer ces étiquettes (${d.tagged.length})`, `Remove these tags (${d.tagged.length})`)}</button></p>` : ""}`;
  box.querySelectorAll("[data-gone-pick]").forEach((c) => (c.onchange = () => { c.checked ? gone.picked.add(c.dataset.gonePick) : gone.picked.delete(c.dataset.gonePick); render(); }));
  box.querySelectorAll("[data-gone-all]").forEach((c) => (c.onchange = () => { d[c.dataset.goneAll].forEach((r) => (c.checked ? gone.picked.add(r.key) : gone.picked.delete(r.key))); render(); }));
  const days = box.querySelector("#gone-days");
  if (days) days.onchange = () => guard(() => gone_load(Number(days.value)));
  box.querySelectorAll("[data-gone-find]").forEach((b) => (b.onclick = () => guard(() => goneFind(rows.filter((r) => r.key === b.dataset.goneFind)), b)));
  box.querySelectorAll("[data-gone-add]").forEach((b) => (b.onclick = () => goneAdd(rows.find((r) => r.key === b.dataset.goneAdd))));
  const find = box.querySelector("#gone-find");
  if (find) find.onclick = () => guard(() => goneFind(rows.filter((r) => gone.picked.has(r.key))), find);
  const remove = box.querySelector("#gone-remove");
  if (remove) remove.onclick = () => goneConfirmRemove(rows.filter((r) => gone.picked.has(r.key)));
  box.querySelectorAll("[data-gone-deadone]").forEach((b) => (b.onclick = () => goneConfirmDead(d.dead.filter((r) => r.key === b.dataset.goneDeadone))));
  box.querySelectorAll("[data-gone-deadpick]").forEach((c) => (c.onchange = () => { c.checked ? gone.deadPicked.add(c.dataset.goneDeadpick) : gone.deadPicked.delete(c.dataset.goneDeadpick); render(); }));
  const deadall = box.querySelector("#gone-deadall");
  if (deadall) deadall.onclick = () => goneConfirmDead(d.dead.filter((r) => gone.deadPicked.has(r.key)));
  const untag = box.querySelector("#gone-untag");
  if (untag) untag.onclick = () => goneConfirmUntag(d.tagged);
  return box;
}
// Nothing is sent to the client before this dialog is confirmed. There is no "delete files" here.
function goneConfirmRemove(rows) {
  const dlg = $("dialog"), cs = rows.filter((r) => gone.data.crossseed.includes(r)), sole = rows.filter((r) => !cs.includes(r));
  const clients = [...new Set(rows.map((r) => r.client_name))];
  const size = goneSize(rows.reduce((a, r) => a + r.size, 0));
  dlg.innerHTML = `<h2>${t(`Retirer ${rows.length} torrent${rows.length > 1 ? "s" : ""} de ${escape(clients.join(", "))} ?`, `Remove ${rows.length} torrent${rows.length > 1 ? "s" : ""} from ${escape(clients.join(", "))}?`)}</h2>
    <ul class="gone-sum">
      ${cs.length ? `<li>${t(`<b>${cs.length}</b> cross-seed(s) : leurs originaux continuent leur partage`, `<b>${cs.length}</b> cross-seed(s): their originals keep seeding`)}</li>` : ""}
      ${sole.length ? `<li>${t(`<b>${sole.length}</b> seul(s) à détenir leurs fichiers : les fichiers restent en place`, `<b>${sole.length}</b> sole holder(s): their files stay where they are`)}</li>` : ""}
      <li>${escape(clients.join(", "))} · ${size}</li>
    </ul>
    <p>${t("Aucun fichier n’est supprimé.", "No file is deleted.")}</p>
    <ul class="gone-dlg gone-dlg-open">${rows.map((r) => `<li>${escape(r.name)}<br><small class="muted">${t("Trackers", "Trackers")} : ${goneTrackers(r.trackers)}</small></li>`).join("")}</ul>
    <p><button id="gone-cancel">${t("Annuler", "Cancel")}</button> <button id="gone-ok" class="primary">${t("Retirer les torrents", "Remove the torrents")}</button></p>`;
  dlg.showModal();
  $("gone-cancel").onclick = () => dlg.close();
  $("gone-ok").onclick = (e) => guard(async () => {
    try {
      const res = await request("gone-remove", { keys: rows.map((r) => r.key), client_id: environment.client, confirmed: true });
      gone.picked.clear();
      notify(t(`${res.removed} torrent(s) retiré(s). Aucun fichier supprimé.`, `${res.removed} torrent(s) removed from the client. No file deleted.`), "ok");
      await gone_load();
    } finally { dlg.close(); }
  }, e.currentTarget);
  $("gone-cancel").focus();
}
function goneConfirmUntag(rows) {
  const dlg = $("dialog");
  dlg.innerHTML = `<h2>${t("Retirer les étiquettes obsolètes ?", "Remove the obsolete tags?")}</h2>
    <p>${t(`Les étiquettes d’un tracker disparu et « cross-seed » sont retirées de ${rows.length} torrent(s). Les torrents restent dans leur client et continuent leur partage.`, `The tags of a gone tracker and « cross-seed » are removed from ${rows.length} torrent(s). The torrents stay in their client and keep seeding.`)}</p>
    <p><button id="gone-cancel">${t("Annuler", "Cancel")}</button> <button id="gone-ok" class="primary">${t("Retirer les étiquettes", "Remove the tags")}</button></p>`;
  dlg.showModal();
  $("gone-cancel").onclick = () => dlg.close();
  $("gone-ok").onclick = (e) => guard(async () => {
    try {
      const res = await request("gone-untag", { keys: rows.map((r) => r.key), client_id: environment.client, confirmed: true });
      notify(t(`Étiquettes retirées de ${res.untagged} torrent(s).`, `Tags removed from ${res.untagged} torrent(s).`), "ok");
      await gone_load();
    } finally { dlg.close(); }
  }, e.currentTarget);
  $("gone-cancel").focus();
}
/* Torrents that still have a working tracker but also carry a removed or silent one. Only the dead
   tracker addresses leave the torrent ("gone-untracker"); a client that cannot do it has no button. */
function goneDeadRow(r) {
  const dead = escape(r.dead.map((x) => x.host).join(", ")), alive = escape(r.alive.map((x) => x.host).join(", "));
  const effect = r.can_untrack
    ? t(`Retirer le tracker : seule l’adresse de <b>${dead}</b> quitte ce torrent. Il continue de partager sur ${alive}.`, `Remove the tracker: only the address of <b>${dead}</b> leaves this torrent. It keeps seeding on ${alive}.`)
    : t(`Ce client ne permet pas de retirer un tracker d’ici : retirez <b>${dead}</b> dans le client.`, `This client cannot remove a tracker from here: remove <b>${dead}</b> in the client.`);
  return `<li class="repl-row">${r.can_untrack ? `<label class="gone-pick"><input type="checkbox" data-gone-deadpick="${escape(r.key)}" ${gone.deadPicked.has(r.key) ? "checked" : ""}></label>` : ""}
    <div class="repl-main"><div class="repl-title"><b>${escape(r.name)}</b></div>
      <div class="repl-meta">${escape(r.client_name)} · ${goneSize(r.size)}</div>
      <div class="repl-meta gone-tks">${goneTrackers(r.trackers)}</div>
      <div class="gone-effect">${effect}</div></div>
    ${r.can_untrack ? `<div class="gone-row-act"><button type="button" data-gone-deadone="${escape(r.key)}">${t("Retirer le tracker", "Remove the tracker")}</button></div>` : ""}</li>`;
}
function goneDead(rows) {
  if (!rows.length) return "";
  const ticked = rows.filter((r) => gone.deadPicked.has(r.key)), n = ticked.reduce((a, r) => a + r.dead.length, 0);
  return `<h3 class="repl-sub gone-sub">${t("Trackers morts sur des torrents actifs", "Dead trackers on active torrents")} <span class="unreg-count">${rows.length}</span>
      <span class="info-slot">${TLInfo.html(t("Ces torrents ont encore un tracker qui répond et continuent de partager. Ils portent aussi un tracker retiré de TorrentLinker ou muet : seule cette adresse est retirée du torrent.", "These torrents still have a working tracker and keep seeding. They also carry a tracker removed from TorrentLinker or silent: only that address is removed from the torrent."), t("Aide sur les trackers morts", "Help on dead trackers"))}</span></h3>
    <ul class="repl-list">${rows.map(goneDeadRow).join("")}</ul>
    <p class="gone-actions"><button type="button" id="gone-deadall" ${n ? "" : "disabled"}>${n ? t(`Retirer ces trackers (${n})`, `Remove these trackers (${n})`) : t("Retirer ces trackers", "Remove these trackers")}</button>
      ${n ? "" : `<span class="muted">${t("Cochez les torrents à nettoyer.", "Tick the torrents to clean up.")}</span>`}</p>`;
}
function goneConfirmDead(rows) {
  const dlg = $("dialog"), n = rows.reduce((a, r) => a + r.dead.length, 0), clients = [...new Set(rows.map((r) => r.client_name))];
  dlg.innerHTML = `<h2>${t(`Retirer ${n} tracker${n > 1 ? "s" : ""} de ${rows.length} torrent${rows.length > 1 ? "s" : ""} ?`, `Remove ${n} tracker${n > 1 ? "s" : ""} from ${rows.length} torrent${rows.length > 1 ? "s" : ""}?`)}</h2>
    <p>${t("Seules ces adresses de tracker sont retirées. Les torrents restent dans leur client et continuent leur partage sur leurs trackers actifs. Aucun fichier supprimé.", "Only these tracker addresses are removed. The torrents stay in their client and keep seeding on their working trackers. No file deleted.")}</p>
    <ul class="gone-dlg gone-dlg-open">${rows.map((r) => `<li>${escape(r.name)}<br><small class="muted">${t("Retiré", "Removed")} : ${goneTrackers(r.dead)} · ${t("reste", "stays")} : ${escape(r.alive.map((x) => x.host).join(", "))}</small></li>`).join("")}</ul>
    <p class="muted">${escape(clients.join(", "))}</p>
    <p><button id="gone-cancel">${t("Annuler", "Cancel")}</button> <button id="gone-ok" class="primary">${t(`Retirer ${n > 1 ? "ces trackers" : "ce tracker"}`, `Remove ${n > 1 ? "these trackers" : "this tracker"}`)}</button></p>`;
  dlg.showModal();
  $("gone-cancel").onclick = () => dlg.close();
  $("gone-ok").onclick = (e) => guard(async () => {
    try {
      const res = await request("gone-untracker", { keys: rows.map((r) => r.key), client_id: environment.client, confirmed: true });
      gone.deadPicked.clear();
      notify(t(`${res.removed} tracker(s) retiré(s). Les torrents continuent leur partage.`, `${res.removed} tracker(s) removed. The torrents keep seeding.`), "ok");
      await gone_load();
    } finally { dlg.close(); }
  }, e.currentTarget);
  $("gone-cancel").focus();
}
// Called after replacements_inject: a third tab in the strip it builds.
function gone_inject() {
  if (!gone.loading && gone.client !== environment.client && gone.failed !== environment.client) {
    gone.loading = true;
    const asked = environment.client;
    request("gone-trackers", { client_id: asked }).then((d) => { gone.data = d; gone.client = asked; gone.failed = undefined; gone.loading = false; render(); }, () => { gone.failed = asked; gone.loading = false; });
  }
  const tabs = document.querySelector(".repl-tabs");
  if (!tabs) return;
  const count = gone.data ? `<span class="unreg-count">${gone.data.count}</span>` : "";
  tabs.insertAdjacentHTML("beforeend", `<button type="button" role="tab" id="tab-gone" class="${gone.on ? "selected" : ""}" aria-selected="${gone.on}">${t("Trackers disparus", "Gone trackers")} ${count}</button>`);
  for (const id of ["tab-torrents", "tab-repl"]) {
    const b = $(id), click = b.onclick;
    b.onclick = (e) => { gone.on = false; return click(e); };
    if (gone.on) { b.classList.remove("selected"); b.setAttribute("aria-selected", "false"); }
  }
  $("tab-gone").onclick = () => guard(async () => { gone.on = true; repl.on = false; await gone_load(); });
  if (!gone.on) return;
  const app = $("app");
  [...app.children].forEach((n) => { if (n !== tabs) n.style.display = "none"; });
  const wrap = document.createElement("section");
  wrap.className = "panel repl-tab-panel gone-tab-panel"; wrap.append(gonePanel());
  app.append(wrap);
}
