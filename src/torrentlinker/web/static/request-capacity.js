"use strict";
function requestReleaseTable(options, selected, choose) {
  const scroll = requestNode("div", undefined, "request-comparison");
  const table = requestNode("table"), heading = table.createTHead().insertRow();
  for (const label of ["Release", "Tracker", say("Size", "Taille"), say("Seeds", "Sources"), "ReleaseScore¹", say("C411 contribution", "Contribution C411")]) {
    const th = requestNode("th", label); th.scope = "col"; heading.append(th);
  }
  const body = table.createTBody();
  const best = Math.max(...options.map(r => r.score ?? -Infinity));
  for (const release of options) {
    const tr = body.insertRow(), label = requestNode("label"), input = requestNode("input");
    input.type = "radio"; input.name = "request-release"; input.checked = release.hash === selected;
    input.onchange = () => choose(release.hash);
    label.append(input, document.createTextNode(release.name)); tr.insertCell().append(label);
    if (release.score != null && release.score === best) label.append(" ", requestNode("span", say("Best score", "Meilleur score"), "request-best"));
    const tracker = tr.insertCell();
    if (release.tracker) tracker.append(requestNode("span", release.tracker, `tag tracker ${release.tracker === "c411" ? "c411" : "indexer"}`));
    else tracker.textContent = "—";
    for (const value of [requestGio(release.size), release.seeders ?? "—", release.score ?? "—"]) tr.insertCell().textContent = value;
    const fixed = (v, n) => Number(v).toLocaleString(say("en", "fr"), {minimumFractionDigits: n, maximumFractionDigits: n});
    const contribution = tr.insertCell();
    if (release.torrent_note != null || release.estimated_zen_per_day != null)
      contribution.append(requestNode("span", [release.torrent_note != null && `Note ${fixed(release.torrent_note, 2)}`, release.estimated_zen_per_day != null && `≈ ${fixed(release.estimated_zen_per_day, 3)} Zen/${say("day", "j")}`].filter(Boolean).join(" · "), "request-zen"));
    else contribution.textContent = "—";
  }
  scroll.append(table, requestNode("p", say("¹ Score estimated when the data allows it.", "¹ Score estimé si les données le permettent."), "request-footnote"));
  const assumptions = options.find(r => r.hash === selected)?.zen_assumptions;
  if (assumptions) {
    const details = requestNode("details"); details.append(requestNode("summary", say("C411 estimate assumptions", "Hypothèses de l’estimation C411")));
    const a = assumptions;
    details.append(requestNode("p", typeof a === "string" ? a : [
      a.class, `${a.seed_hours} h/j`, `${a.seed_days} ${say("days seeded", "jours de partage")}`,
      `+${a.additional_seeders} ${say("seeders", "sources")}`,
      `${say("Tree bonus", "Bonus arbre")} ${(a.tree_bonus * 100).toLocaleString()} %`, `${say("Badge bonus", "Bonus badge")} ${(a.badge_bonus * 100).toLocaleString()} %`,
      say("Standalone estimate; current seeding portfolio excluded.", "Estimation individuelle hors portefeuille en seed."),
    ].join(" · "))); scroll.append(details);
  }
  return scroll;
}
function requestTotals(selection) {
  const releases = [...new Map(selection.map(s => [s.release.hash, s.release])).values()];
  const c411 = release => String(release.tracker || "").toLowerCase().includes("c411");
  const selectedIds = new Set(selection.map(s => s.row.id)), hashes = new Set(releases.map(r => r.hash));
  const margin = requestReview.margin;
  const transferring = new Set((margin.transfers || []).filter(t => !t.client_id || t.client_id === margin.client_id).map(t => t.hash));
  const other = Array.isArray(margin.reservations)
    ? margin.reservations.filter(r => c411(r) && !transferring.has(r.hash) && !hashes.has(r.hash) && !r.request_ids.every(id => selectedIds.has(id))).reduce((n,r) => n + c411ProjectedVolume(r, margin), 0)
    : Math.max(0, (margin.pending || 0) - selection.reduce((n,s) => n + (s.row.size || 0), 0));
  const known = releases.every(r => Number.isFinite(r.size));
  const size = known ? releases.reduce((n,r) => n+r.size, 0) : null;
  const debit = known && releases.every(r => r.tracker) ? releases.filter(r => c411(r) && !transferring.has(r.hash)).reduce((n,r) => n+c411ProjectedVolume(r, margin), 0) : null;
  const free = Number.isFinite(margin.capacity) && Number.isFinite(margin.downloading) ? margin.capacity - c411ProjectedVolume({size: margin.downloading}, margin) - other : null;
  return {size, debit, other, free, after: free != null && debit != null ? free - debit : null};
}
function requestStat(label, value, detail) {
  const card = requestNode("article", undefined, "pf-panel request-stat");
  card.append(requestNode("small", label), requestNode("strong", value), requestNode("span", detail));
  return card;
}
function requestCapacity(selection) {
  const root = $("request-capacity"); if (!root) return;
  const chosenIds = new Set(selection.map(s => s.row.id));
  const covered = new Set(chosenIds), reserved = [];
  const prior = new Map();
  for (const release of requestReview.margin.reservations || [])
    for (const id of release.request_ids) prior.set(id,release);
  for (const row of requestReview.rows) {
    if (row.state !== "pending" || chosenIds.has(row.id)) continue;
    const options = requestReview.wishResults.get(row.id) || row.releases;
    const release = requestReview.picks.has(row.id)
      ? options.find(r => r.hash === requestReview.picks.get(row.id)) : prior.get(row.id);
    if (release) { reserved.push(release); covered.add(row.id); }
  }
  renderCapacityForecast(root, {storage:requestReview.storage, margin:requestReview.margin,
    queue:requestReview.queue, selected:selection.map(s => s.release), reservations:reserved,
    missing:requestReview.rows.filter(r => r.state === "pending" && !covered.has(r.id)).length, say, plain:true, format:requestGio});
  requestDiskDetails();
  requestDestinationControl(selection.length > 0);
}
function requestImpactBox(label, value, detail) {
  const box = requestNode("article", undefined, "pf-panel request-stat");
  box.append(requestNode("small", label), requestNode("strong", value));
  if (detail) box.append(requestNode("span", detail));
  return box;
}
// The selection's effect on the three budgets, from the numbers the forecast uses.
function requestImpact(panel, selection) {
  panel.replaceChildren();
  if (!selection.length) return;
  panel.append(requestNode("h3", say("Selection impact", "Impact de la sélection")));
  const band = requestNode("div", undefined, "request-impact-band"); panel.append(band);
  const t = requestTotals(selection), sel = say("Selection", "Sélection");
  const verdict = after => after < 0 ? `${say("Short by", "Manque")} ${requestGio(-after)}` : `${say("Left", "Reste")} ${requestGio(after)}`;
  const margin = t.after != null
    ? requestImpactBox(say("C411 margin", "Marge C411"), verdict(t.after), `${sel} ${requestGio(t.debit)} ${say("to plan", "à prévoir")}`)
    : requestImpactBox(say("C411 margin", "Marge C411"), `${requestGio(t.debit)} ${say("to plan", "à prévoir")}`, say("Balance not measured", "Solde non mesuré"));
  if (t.after != null && t.after < 0) margin.classList.add("request-warning");
  band.append(margin);
  for (const {free, stale, paths, bytes} of requestDiskImpact(selection)) {
    const after = free != null && bytes != null ? free - bytes : null;
    const disk = requestImpactBox(say("Available at destination after selection", "Disponible à destination après sélection"),
      after == null ? say("Unavailable", "Indisponible") : verdict(after),
      [...paths, `${requestGio(bytes)} ${say("required", "requis")}`, stale && say("Stale", "Ancienne")].filter(Boolean).join(" · "));
    if (after == null || stale) disk.append(requestNode("small", say("A current verified destination is required.", "Une mesure vérifiée et à jour est requise.")));
    if (after != null && after < 0) disk.classList.add("request-warning");
    band.append(disk);
  }
  const groupSizes = new Map(), members = new Map();
  for (const {release} of selection) groupSizes.set(release.hash, (groupSizes.get(release.hash) || 0) + 1);
  for (const {row,release} of selection) {
    const size = Math.ceil(release.size / groupSizes.get(release.hash));
    const share = Math.ceil(Math.min(size, row.quoted ?? size) / row.participants.length);
    for (const p of row.participants) {
      const item = members.get(p.account) || {reserved: 0, charge: 0, count: 0, limits: p.limits};
      item.reserved += p.reserved; item.charge += share; item.count++; members.set(p.account, item);
    }
  }
  const charges = [...members.values()].map(v => v.charge), same = charges.every(c => c === charges[0]);
  const quota = requestImpactBox(say("Quota charged per member", "Quota imputé par membre"), same ? requestGio(charges[0]) : say("See each member", "Voir chaque membre"),
    `${members.size} ${say(members.size === 1 ? "member" : "members", members.size === 1 ? "membre" : "membres")} · ${say("reservation already included", "réservation déjà incluse")}`);
  for (const [id, item] of members) {
    const m = requestReview.members.find(v => v.id === id);
    const line = requestNode("small", `${m?.name || id} · ${say("Member charge", "Part du membre")} ${requestGio(item.charge)} · ${say("Already reserved", "Déjà réservé")} ${requestGio(item.reserved)} · ${say("left", "reste")} ${requestRemaining(m?.bytes_limit, m ? m.bytes_used - item.reserved + item.charge : undefined, requestGio)}`);
    quota.append(line);
    if ((item.limits.bytes_left != null && item.charge > item.limits.bytes_left) || (item.limits.count_left != null && item.count > item.limits.count_left)) {
      quota.classList.add("request-warning");
      quota.append(requestNode("strong", say("Weekly quota exceeded. The override will be recorded.", "Quota hebdomadaire dépassé. La dérogation sera consignée.")));
    }
  }
  band.append(quota);
}
function requestDestinationUsable(destination) {
  return destination && (destination.verified || destination.verify_on_accept);
}
function requestDiskImpact(selection) {
  const charges = new Map(), unique = new Map(selection.map(s => [s.release.hash, s.release]));
  for (const release of unique.values()) {
    const s = requestReview.storageByCategory?.get(String(release.category || ""));
    const d = s?.destination;
    const disk = requestDestinationUsable(d) && s.disks.find(v => v.id === d.disk_id);
    const id = disk?.id || "?";
    const charge = charges.get(id) || {free: disk?.available_bytes, stale: disk?.stale, paths: new Set(), bytes: 0};
    charge.paths.add(d?.client_path || say("Destination unknown", "Destination inconnue"));
    charge.bytes = charge.bytes == null || release.size == null ? null : charge.bytes + release.size;
    charges.set(id, charge);
  }
  return [...charges.values()];
}
async function loadRequestStorage(category = "", selection = []) {
  const client = requestReview.client;
  const categories = [...new Set([String(category || ""), ...selection.map(s => String(s.release.category || ""))])];
  const key = JSON.stringify([client, categories, requestReview.destinationId || ""]);
  if (requestReview.storageKey === key) return;
  const version = ++requestReview.storageVersion;
  requestReview.storageKey = key; requestReview.storage = null; requestReview.storageByCategory = null;
  const results = await Promise.all(categories.map(async value => {
    const query = new URLSearchParams({client_id:client});
    if (value) query.set("category", value);
    if (requestReview.destinationId) query.set("destination_id", requestReview.destinationId);
    let result;
    try { result = await api("requests/storage-options?" + query); }
    catch { result = {disks: [], transfers: [], destinations: [], clients: []}; }
    result.destination = result.destinations.find(d => d.id === result.selected_id);
    return [value, result];
  }));
  if (requestReview.storageVersion !== version || requestReview.client !== client) return;
  requestReview.storageByCategory = new Map(results);
  const result = results[0][1]; requestReview.storage = result;
  requestReview.destination = requestReview.destinationId && requestDestinationUsable(result.destination) ? result.destination.local_path : "";
  const refresh = requestReview.updateImpact;
  if (refresh) refresh(); else requestCapacity([]);
}
const requestDiskBytes = value => requestGio(value);
function requestDiskDetails() {
  const body = $("request-disks-body"); if (!body) return;
  const storage = requestReview.storage, margin = requestReview.margin;
  body.replaceChildren();
  const line = (k, v) => { const row = requestNode("p", undefined, "request-detail-line"); row.append(requestNode("span", k), requestNode("b", v)); body.append(row); };
  for (const disk of storage?.disks || []) {
    body.append(requestNode("h4", (disk.folders || []).join(" · ")));
    for (const [key, title] of [["total_bytes", "Total"], ["free_bytes", say("Free", "Libre")], ["margin_bytes", say("Safety margin", "Marge de sécurité")], ["reserved_bytes", say("Reserved", "Réservé")], ["available_bytes", say("Usable", "Utilisable")]]) line(title, requestGio(disk[key]));
  }
  for (const dest of storage?.destinations || []) if (!dest.verified) line(dest.local_path, say("Unverified", "Non vérifiée"));
  for (const path of storage?.unavailable_folders || []) line(path, say("Unavailable", "Indisponible"));
  for (const t of storage?.transfers || []) line(`${t.source_path} → ${t.destination_path}`, requestGio(t.reserved_bytes));
  if (margin && Object.keys(margin).length) {
    body.append(requestNode("h4", say("C411 download margin", "Marge C411")));
    line("Upload", requestGio(margin.uploaded)); line(say("Included credit", "Dont crédit"), requestGio(margin.upload_credit)); line("Download", requestGio(margin.downloaded));
    line(say("Upload ÷ 0.8 − download", "Upload ÷ 0,8 − download"), requestGio(margin.counted_margin ?? margin.capacity));
  }
}
function requestDestinationControl(show) {
  const s = requestReview.storage, detail = $("request-storage");
  if (!detail) return;
  detail.replaceChildren();
  if (!s || !show) return;
  const controls = requestNode("div", undefined, "toolbar");
  const destination = requestNode("select"); destination.setAttribute("aria-label", say("Destination", "Destination"));
  destination.append(new Option(say("Automatic destination", "Destination automatique"), ""));
  for (const d of s.destinations) {
    const option = new Option(d.client_path || d.local_path, d.id); option.disabled = !requestDestinationUsable(d); destination.append(option);
  }
  destination.value = requestReview.destinationId || "";
  destination.onchange = () => {
    requestReview.destinationId = destination.value; requestReview.destination = "";
    if (requestReview.updateImpact) requestReview.updateImpact();
    else { void loadRequestStorage(); requestCapacity([]); }
  };

  if (s.destinations.length) controls.append(destination);
  const unchecked = new Map();
  for (const board of requestReview.storageByCategory?.values() || []) {
    const d = board.destination;
    if (d && !d.verified) unchecked.set(d.id, d);
  }
  for (const d of unchecked.values()) {
    const client = requestReview.client;
    const path = d.client_path || d.local_path;
    const message = requestNode("small", d.verify_on_accept ? say(
      `${path} will be verified when you accept.`,
      `${path} sera vérifié lors de l’acceptation.`
    ) : say(
      `The torrent client must verify ${path} before acceptance.`,
      `Le client torrent doit vérifier ${path} avant l’acceptation.`
    ));
    const verify = requestButton(say(`Verify ${path}`, `Vérifier ${path}`), e => guard(async () => {
      try {
        await api("requests/storage-options/verify", {client_id: client, destination_id: d.id});
      } catch (error) {
        message.textContent = error.message;
        return;
      }
      if (requestReview.client === client) {
        requestReview.storageKey = "";
        requestReview.updateImpact?.();
      }
    }, e.currentTarget));
    controls.append(message, verify);
  }
  detail.append(controls);
}
