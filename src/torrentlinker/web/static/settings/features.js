"use strict";
// Settings > Fonctionnalités. One switch per feature; short labels, details behind the ⓘ.
const featureRows = () => ({
  acting: [
    ["cross-seed", say("Cross-seed", "Cross-seed"), say("Searches the other Indexers for what you already seed and adds the safe matches by itself.", "Cherche sur les autres indexeurs ce que vous partagez déjà et ajoute seul les correspondances sûres.")],
    ["files", say("Files", "Fichiers"), say("Browse, move, rename and trash files under your storage roots. Off: nothing is moved or trashed, and the page, the trash, the tasks and cleanup are gone.", "Parcourir, déplacer, renommer et mettre à la corbeille les fichiers de vos dossiers de stockage. Désactivé : rien n’est déplacé ni supprimé, et la page, la corbeille, les tâches et le nettoyage disparaissent.")],
    ["organisation", say("Organisation", "Organisation"), say("The board of folder roles and links. Needs Files.", "Le tableau des rôles de dossiers et des liens. Nécessite Fichiers.")],
    ["ranger", say("Ranger and Auto", "Ranger et Auto"), say("Moves and renames releases into your organised libraries, and does it by itself for finished downloads when Auto is on. Needs Organisation.", "Déplace et renomme les releases dans vos bibliothèques organisées, seul pour les téléchargements terminés quand Auto est activé. Nécessite Organisation.")],
    ["disks", say("Disks", "Disques"), say("Disk report and rebalancing, which moves films between disks. Needs Files.", "Rapport des disques et rééquilibrage, qui déplace des films d’un disque à l’autre. Nécessite Fichiers.")],
  ],
  pages: [
    ["zen", "Zen", say("Zen and Plans.", "Zen et Plans.")],
    ["search", say("Search", "Recherche"), say("Search and its queue.", "La recherche et sa file.")],
    ["upload", "Upload", say("Prepare and send uploads.", "Préparer et envoyer des uploads.")],
    ["feeds", "RSS", say("Feeds. Approved automatic downloads keep running while the page is hidden.", "Les flux. Les téléchargements automatiques déjà approuvés continuent quand la page est masquée.")],
    ["media", say("Media", "Médias"), say("The media center and the reading room.", "Le centre média et le salon de lecture.")],
    ["assistant", "Assistant", say("The chat assistant.", "L’assistant de discussion.")],
    ["community", say("Community", "Communauté"), say("The Community tab of Zen.", "L’onglet Communauté de Zen.")],
    ["profile", say("Profile", "Profil"), say("The Profile tab of Zen.", "L’onglet Profil de Zen.")],
  ],
});
async function settingsFeatures(root) {
  // The web server has routes; the desktop reads and writes its own settings.
  const call = (path, body) =>
    environment.mode === "web"
      ? request("features", { path, body, method: body === undefined ? "GET" : "POST" })
      : path === "settings/features"
        ? request("features")
        : request("set-feature", { name: path.split("/").pop(), enabled: body.enabled });
  let status = await call("settings/features");
  const label = (key) => Object.values(featureRows()).flat().find((row) => row[0] === key)?.[1] || key;
  function row([key, title, help]) {
    const info = status[key];
    const box = element("label", undefined, "settings-check feature-row"), input = element("input");
    input.type = "checkbox";
    input.checked = info.choice;
    input.disabled = info.locked;
    input.onchange = () => guard(async () => {
      input.disabled = true;
      try { status = await call(`settings/features/${key}`, { enabled: input.checked }); }
      finally { draw(); }
    });
    const name = element("b", title), state = element("span", undefined, "feature-state muted");
    const parentOff = info.requires && !status[info.requires].enabled;
    state.textContent = info.locked ? say("Locked by the server", "Verrouillé par le serveur")
      : parentOff ? (info.choice ? say(`Waiting for ${label(info.requires)}`, `En attente de ${label(info.requires)}`) : say(`Needs ${label(info.requires)}`, `Nécessite ${label(info.requires)}`)) : "";
    const tip = element("span"); tip.innerHTML = TLInfo.html(help, say("More info", "Plus d’infos"));
    box.append(input, name, tip.firstChild, state);
    if (info.requires) box.classList.add("child");
    return box;
  }
  function draw() {
    root.replaceChildren();
    const acting = element("section", undefined, "settings-card");
    acting.append(element("h3", say("Acts on its own", "Agit seul")),
      element("p", say("Moves or deletes files, or adds and removes torrents without a click. New ones start off.", "Déplace ou supprime des fichiers, ou ajoute et retire des torrents sans clic. Les nouveautés démarrent désactivées."), "muted"));
    featureRows().acting.forEach((r) => acting.append(row(r)));
    const pages = element("section", undefined, "settings-card");
    pages.append(element("h3", say("Pages", "Pages")),
      element("p", say("Hide what you do not use. Settings, history and approved actions are kept; turn it back on here.", "Masquez ce que vous n’utilisez pas. Les réglages, l’historique et les actions approuvées sont conservés ; réactivez ici."), "muted"));
    featureRows().pages.forEach((r) => pages.append(row(r)));
    root.append(acting, pages);
  }
  draw();
}
