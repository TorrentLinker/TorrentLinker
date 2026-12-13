"use strict";
// ---- #284 Jellyfin and Plex (Services) --------------------------------------------------------------
async function settingsMediaServers(parent) {
  const saved = await connectionApi("media-servers");
  const card = plainCard(
    say("Media servers", "Serveurs multimédia"),
    say("TorrentLinker only reads each user's watched state, and never writes to the server. A film watched by every user of the server counts as watched by everyone. Items are recognised by their path (with the folder correspondence) or by their TMDb/IMDb ids. Plex: reads come from the server's history.",
      "TorrentLinker lit seulement l’état « vu » de chaque utilisateur, jamais il n’écrit sur le serveur. Un film vu par tous les utilisateurs du serveur compte comme vu par tout le monde. Les éléments sont reconnus par leur chemin (avec la correspondance des dossiers) ou par leurs identifiants TMDb/IMDb. Plex : les lectures sont celles de l’historique du serveur."),
  );
  card.id = "media-servers-card";
  const redraw = async () => { const fresh = element("div"); await settingsMediaServers(fresh); card.replaceWith(fresh.firstChild); };
  for (const kind of ["jellyfin", "plex"]) {
    const row = saved[kind], name = kind === "plex" ? "Plex" : "Jellyfin";
    const block = element("div", undefined, "media-server");
    const head = element("div", undefined, "indexer-head");
    const title = element("div");
    title.append(element("b", name));
    const tags = element("div");
    tags.append(tag(row ? say("Connected", "Connecté") : say("Off", "Hors ligne"), row ? "on" : ""), tag(say("Read only", "Lecture seule")));
    head.append(title, tags);
    const url = inputOf("text", row?.url || "", kind === "plex" ? "http://plex:32400" : "http://jellyfin:8096");
    const key = inputOf("password"); key.autocomplete = "new-password";
    key.placeholder = row?.key_hint ? `${row.key_hint} · ${say("empty keeps it", "vide = la garder")}` : "";
    const fields = element("div", undefined, "settings-fields");
    fields.append(labelled(say("Address", "Adresse"), url), labelled(kind === "plex" ? say("Token", "Jeton") : say("API key", "Clé API"), key));
    // Folder correspondence: what the server sees, what TorrentLinker sees.
    const maps = (row?.path_mappings || []).map((m) => ({ ...m }));
    const mapBox = element("div", undefined, "settings-field");
    mapBox.append(element("span", say("Folder correspondence", "Correspondance des dossiers")));
    const mapList = element("div", undefined, "map-list");
    const drawMaps = () => {
      mapList.replaceChildren(...maps.map((m, i) => {
        const line = element("div", undefined, "map-row");
        const a = inputOf("text", m.server, say("Folder seen by the server", "Dossier vu par le serveur")), b = inputOf("text", m.local, say("Folder seen by TorrentLinker", "Dossier vu par TorrentLinker"));
        a.setAttribute("aria-label", a.placeholder); b.setAttribute("aria-label", b.placeholder);
        a.oninput = () => (m.server = a.value); b.oninput = () => (m.local = b.value);
        const rm = element("button", say("Remove", "Retirer"), "quiet"); rm.type = "button"; rm.onclick = () => { maps.splice(i, 1); drawMaps(); };
        line.append(a, element("span", "→", "muted"), b, rm);
        return line;
      }));
    };
    drawMaps();
    const addMap = element("button", say("Add a correspondence", "Ajouter une correspondance"), "quiet"); addMap.type = "button";
    addMap.onclick = () => { maps.push({ server: "", local: "" }); drawMaps(); };
    mapBox.append(mapList, addMap);
    const result = element("p", undefined, "test-result"); result.setAttribute("role", "status");
    const show = (info) => {
      result.classList.add("test-result", "ok");
      result.textContent = `${say("Users read", "Utilisateurs lus")} : ${info.users.join(", ") || "—"}`;
      if (info.scope === "token-account-only" && info.note)
        result.append(element("span", say(" This key sees only its own account: only its played state is used, not each user's.", " Cette clé ne voit que son propre compte : seul son état de lecture est utilisé, pas celui de chaque utilisateur."), "note-warn"));
    };
    const body = () => ({ url: url.value.trim(), api_key: secretValue(key) || key.value || undefined, path_mappings: maps });
    const actions = element("div", undefined, "settings-actions");
    actions.append(
      button(say("Test", "Tester"), async () => { show(await connectionApi(`media-servers/${kind}/test`, body())); }),
      button(say("Save", "Enregistrer"), async () => { await connectionApi(`media-servers/${kind}/connect`, body()); await redraw(); }, "primary"),
    );
    if (row) actions.append(button(say("Disconnect", "Déconnecter"), async () => { await connectionApi(`media-servers/${kind}/disconnect`, {}); await redraw(); }));
    block.append(head, fields, mapBox, actions, result);
    if (row) show(row);
    card.append(block);
  }
  parent.append(card);
}
