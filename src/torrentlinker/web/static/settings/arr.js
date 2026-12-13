"use strict";

const importApps = {
  sonarr: ["Sonarr", "http://sonarr:8989"], radarr: ["Radarr", "http://radarr:7878"],
  lidarr: ["Lidarr", "http://lidarr:8686"], readarr: ["Readarr", "http://readarr:8787"],
  whisparr: ["Whisparr", "http://whisparr:6969"], mylar: ["Mylar3", "http://mylar:8090"],
  kapowarr: ["Kapowarr", "http://kapowarr:5656"],
};
let importTab = "sonarr";
async function arrConnections(root) {
  const tabs = ["sonarr", "radarr", "lidarr", "readarr"];
  if (snapshot.general.adult_content) tabs.push("whisparr");
  tabs.push("comics");
  if (environment.mode === "web") tabs.push("seerr");
  if (!tabs.includes(importTab)) importTab = "sonarr";
  const bar = element("div", undefined, "conn-tabs");
  bar.setAttribute("role", "tablist");
  bar.setAttribute("aria-label", say("Import source", "Source de l’import"));
  bar.onkeydown = tabKeydown;
  const panel = element("div");
  async function select(id) {
    importTab = id;
    for (const tab of bar.children) {
      const active = tab.dataset.app === id;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
    }
    const content = element("div");
    panel.replaceChildren(content);
    if (id === "seerr") {
      const fields = box(content, "Seerr / Ombi");
      if (!environment.members_enabled) {
        fields.append(note(say("Enable member accounts on this server to import users.", "Activez les comptes membres sur ce serveur pour importer les utilisateurs.")));
        return;
      }
      fields.append(button(say("Import from Seerr / Ombi", "Importer depuis Seerr / Ombi"), seerrDialog));
      return;
    }
    const sources = await request("arr", { action: "state" });
    if (!content.isConnected) return;
    for (const app of id === "comics" ? ["mylar", "kapowarr"] : [id])
      arrConnection(content, app, sources[app], () => content.isConnected && select(id));
  }
  for (const id of tabs) {
    const label = { comics: "Mylar3 / Kapowarr", seerr: "Seerr / Ombi" }[id] || importApps[id][0];
    const tab = element("button", label);
    tab.type = "button";
    tab.setAttribute("role", "tab");
    tab.dataset.app = id;
    tab.onclick = () => guard(() => select(id));
    bar.append(tab);
  }
  root.replaceChildren(bar, panel);
  await select(importTab);
}

function arrConnection(root, id, saved, reload) {
  const [app, placeholder] = importApps[id];
  const fields = box(root, app);
  const url = inputOf("url", saved?.url || "", placeholder);
  const key = inputOf("password");
  const statusText = (status) => [status.instance_name, status.version && app + " " + status.version,
    status.line && say("based on ", "basé sur ") + (status.line === "sonarr" ? "Sonarr" : "Radarr")].filter(Boolean).join(" · ");
  const result = note(saved ? statusText(saved) : "");
  result.setAttribute("role", "status");
  fields.append(labelled(say("Address", "Adresse"), url), labelled(say("API key", "Clé API"), key));
  const actions = element("div", undefined, "settings-actions");
  for (const [action, label] of [
    ["test", say("Test", "Tester")],
    ["connect", say("Save connection", "Enregistrer la connexion")],
  ]) {
    actions.append(button(label, async () => {
      const value = { url: url.value.trim(), api_key: key.value || undefined };
      const status = await request("arr", { action, app: id, value });
      if (action === "connect") await reload();
      else result.textContent = statusText(status);
    }));
  }
  if (saved) actions.append(button(say("Disconnect", "Déconnecter"), async () => {
    await request("arr", { action: "disconnect", app: id });
    await reload();
  }));
  const preview = element("div");
  const folders = ["readarr", "mylar", "kapowarr"].includes(id);
  const flow = folders ? folderImportFlow(id) : saved ? arrImportFlow(id) : null;
  if (saved) actions.append(button(say("Preview import", "Simuler l’importation"), async () => {
    const report = await request("arr", {action: "preview", app: id});
    showImportPreview(preview, report);
    flow?.showControls?.(report);
  }));
  fields.append(actions, result, preview);
  if (flow) fields.append(flow.node);
}

function showImportPreview(root, report) {
  root.replaceChildren();
  const relations = {
    docker_path_alias: say("Docker path alias", "Alias de chemin Docker"),
    hardlink: say("Hardlink", "Lien physique"),
    independent_copy: say("Independent copy", "Copie indépendante"),
  };
  for (const mapping of report.roots) {
    const details = element("details"), proof = mapping.proof;
    details.append(element("summary", mapping.source + " → " +
      (mapping.local || say("Unmapped", "Sans correspondance")) + " · " +
      (proof ? relations[proof.relationship] : say("Unverified", "Non vérifié"))));
    if (proof) details.append(element("p", proof.source_path + " → " + proof.local_path),
      element("p", proof.client_id + " · " + proof.download_id + " · " + proof.size + " B"),
      element("p", proof.client_path + " → " + proof.torrent_local_path));
    root.append(details);
  }
  const buckets = {
    imported: say("Ready to import", "Prêts à importer"), skipped: say("Skipped", "Ignorés"),
    conflicted: say("Conflicts", "Conflits"), unsupported: say("Unsupported", "Non pris en charge"),
  };
  for (const [bucket, label] of Object.entries(buckets)) {
    const details = element("details");
    details.append(element("summary", label + " · " + report.counts[bucket]));
    for (const row of report.records[bucket].slice(0, 20))
      details.append(element("p", [row.kind, row.title || "#" + row.id, row.reason.replaceAll("_", " ")].join(" · ")));
    root.append(details);
  }
  root.append(button(say("Download full report", "Télécharger le rapport complet"), async () => {
    await request("arr", {action: "download-preview", value: report});
  }));
}
