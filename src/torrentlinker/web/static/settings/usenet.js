"use strict";
// ---- #289 Usenet clients (Clients) -------------------------------------------------------------------
async function settingsUsenetClients(parent) {
  const list = (await connectionApi("usenet-clients")).clients;
  const card = plainCard(
    say("Usenet clients", "Clients Usenet"),
    say("A Usenet client downloads, then hands back the finished folder: nothing is shared afterwards. It therefore appears in neither sharing, end of sharing, verification nor cross-seed.",
      "Un client Usenet télécharge puis rend le dossier terminé : rien n’est partagé ensuite. Il n’apparaît donc ni dans le partage, ni dans la fin du partage, ni dans la vérification, ni dans le cross-seed."),
  );
  card.id = "usenet-card";
  const redraw = async () => { const fresh = element("div"); await settingsUsenetClients(fresh); card.replaceWith(fresh.firstChild); };
  const table = element("div", undefined, "usenet-table");
  const header = element("div", undefined, "usenet-row usenet-header");
  for (const text of [say("Name", "Nom"), "Type", say("Category", "Catégorie"), say("On", "Activé"), ""]) header.append(element("span", text));
  table.append(header);
  for (const client of list) {
    const row = element("div", undefined, "usenet-row");
    const on = element("input"); on.type = "checkbox"; on.checked = client.enabled;
    on.setAttribute("aria-label", `${say("Enable", "Activer")} ${client.name}`);
    on.onchange = () => guard(async () => { await connectionApi(`usenet-clients/${client.id}`, { name: client.name, kind: client.kind, host: client.host, enabled: on.checked }); redraw(); });
    const result = element("p", undefined, "test-result usenet-result"); result.setAttribute("role", "status");
    const acts = element("span", undefined, "usenet-actions");
    acts.append(
      button(say("Test", "Tester"), async () => { const r = await connectionApi(`usenet-clients/${client.id}/test`, {}); showUsenetReport(result, r); }),
      button(say("Edit", "Modifier"), () => usenetDialog(client, redraw)),
      button(say("Remove", "Retirer"), async () => {
        if (!confirm(say(`Remove ${client.name}?`, `Retirer ${client.name} ?`))) return;
        await connectionApi(`usenet-clients/${client.id}/remove`, {}); redraw();
      }),
    );
    const who = element("div");
    who.append(element("b", client.name), element("p", client.host, "muted usenet-host"));
    row.append(who, tag(client.kind_label), element("span", client.category || "—", "muted"), on, acts);
    table.append(row, result);
  }
  if (!list.length) table.append(element("p", say("No Usenet client yet.", "Aucun client Usenet."), "muted"));
  card.append(table);
  const add = element("div", undefined, "settings-actions");
  add.append(button(say("Add a Usenet client", "Ajouter un client Usenet"), () => usenetDialog(null, redraw), "primary"));
  card.append(add);
  parent.append(card);
}
function showUsenetReport(node, report) {
  node.classList.add("test-result", "ok");
  node.textContent = `${say("Connected", "Connecté")} · ${report.version} · ${say("categories", "catégories")} : ${report.categories.join(", ") || "—"}`;
  const kinds = { completed: say("completed", "terminés"), incomplete: say("in progress", "en cours"), category: say("category", "catégorie") };
  if (report.folders.length) {
    const folders = element("ul", undefined, "usenet-folders");
    for (const f of report.folders) folders.append(element("li", `${f.name} · ${f.path} · ${kinds[f.kind] || f.kind}`));
    node.append(folders);
  }
}
function usenetDialog(client, done) {
  const { dialog, form } = aDialog(client ? `${say("Edit", "Modifier")} ${client.name}` : say("Add a Usenet client", "Ajouter un client Usenet"));
  const name = inputOf("text", client?.name || "", "SABnzbd salon");
  const kind = element("select");
  for (const [v, t] of [["sabnzbd", "SABnzbd"], ["nzbget", "NZBGet"]]) { const o = element("option", t); o.value = v; kind.append(o); }
  kind.value = client?.kind || "sabnzbd";
  const host = inputOf("text", client?.host || "", "http://sabnzbd:8080");
  const username = inputOf("text", client?.username || "");
  const password = inputOf("password"); const apiKey = inputOf("password");
  password.placeholder = client?.has_password ? "••••••••" : ""; apiKey.placeholder = client?.has_api_key ? "••••••••" : "";
  const category = element("select");
  const categories = (list) => { category.replaceChildren(); for (const c of ["", ...list]) { const o = element("option", c || say("— none —", "— aucune —")); o.value = c; category.append(o); } };
  categories(client?.category ? [client.category] : []); category.value = client?.category || "";
  const maps = (client?.path_mappings || []).map((m) => ({ ...m }));
  const fields = element("div", undefined, "settings-fields");
  const rowUser = labelled(say("Username", "Identifiant"), username), rowPass = labelled(say("Password", "Mot de passe"), password), rowKey = labelled(say("API key", "Clé API"), apiKey);
  fields.append(labelled(say("Name", "Nom"), name), labelled("Type", kind), labelled(say("Address", "Adresse"), host), rowUser, rowPass, rowKey, labelled(say("Send category", "Catégorie d’envoi"), category));
  const sync = () => { const nzb = kind.value === "nzbget"; rowUser.hidden = rowPass.hidden = !nzb; rowKey.hidden = nzb; };
  kind.onchange = sync; sync();
  const mapBox = element("div", undefined, "settings-field");
  mapBox.append(element("span", say("Path mappings", "Correspondances de chemins")));
  const mapList = element("div", undefined, "map-list");
  const drawMaps = () => mapList.replaceChildren(...maps.map((m, i) => {
    const line = element("div", undefined, "map-row");
    const a = inputOf("text", m.local, say("Path here", "Chemin ici")), b = inputOf("text", m.qbit, say("Path at the client", "Chemin chez le client"));
    a.setAttribute("aria-label", a.placeholder); b.setAttribute("aria-label", b.placeholder);
    a.oninput = () => (m.local = a.value); b.oninput = () => (m.qbit = b.value);
    const rm = element("button", say("Remove", "Retirer"), "quiet"); rm.type = "button"; rm.onclick = () => { maps.splice(i, 1); drawMaps(); };
    line.append(a, element("span", "→", "muted"), b, rm); return line;
  }));
  drawMaps();
  const addMap = element("button", say("Add a path mapping", "Ajouter une correspondance"), "quiet"); addMap.type = "button";
  addMap.onclick = () => { maps.push({ local: "", qbit: "" }); drawMaps(); };
  mapBox.append(mapList, addMap);
  const result = element("p", undefined, "test-result"); result.setAttribute("role", "status");
  const body = () => ({ name: name.value.trim(), kind: kind.value, host: host.value.trim(), username: username.value.trim(), password: password.value || undefined, api_key: apiKey.value || undefined, category: category.value, path_mappings: maps });
  const footer = element("div", undefined, "settings-actions");
  footer.append(
    button(say("Test", "Tester"), async () => {
      const report = await connectionApi(client ? `usenet-clients/${client.id}/probe` : "usenet-clients/probe", body());
      const keep = category.value; categories(report.categories); category.value = report.categories.includes(keep) ? keep : "";
      showUsenetReport(result, report);
    }),
    button(client ? say("Save", "Enregistrer") : say("Add", "Ajouter"), async () => { await connectionApi(client ? `usenet-clients/${client.id}` : "usenet-clients", body()); dialog.close(); done(); }, "primary"),
    button(say("Cancel", "Annuler"), () => dialog.close()),
  );
  form.onsubmit = (event) => event.preventDefault();
  form.append(fields, mapBox, result, footer);
}
