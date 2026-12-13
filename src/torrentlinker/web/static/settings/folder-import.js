"use strict";

// Readarr, Mylar3 and Kapowarr can also import the library folders of an offline instance.
function folderImportFlow(app) {
  const name = importApps[app][0], comics = app !== "readarr";
  const send = (action, value) => request("arr", { app, action, value });
  const node = element("div", undefined, "ai-flow");
  const roots = document.createElement("textarea");
  roots.rows = 2;
  roots.placeholder = comics ? "/data/comics" : "/data/books";
  const config = inputOf("text", "", { readarr: "/config/readarr.db", mylar: "/config/config.ini", kapowarr: "/config/kapowarr.db" }[app]);
  const fields = element("div", undefined, "ai-fields");
  fields.append(
    labelled(comics ? say("Comic folders (one per line)", "Dossiers de comics (un par ligne)") :
      say("Root folders (one per line)", "Dossiers racines (un par ligne)"), roots),
    labelledInfo(say("Configuration folder or file", "Dossier ou fichier de configuration") + " (" + config.placeholder.split("/").pop() + ")", config,
      say("Read from the configuration when the application is offline. The source database is opened read-only.",
        "Si l’application est arrêtée, TorrentLinker lit sa configuration. La base source est ouverte en lecture seule.")),
  );
  const summary = element("section", undefined, "ai-card ai-summary");
  summary.hidden = true;
  const title = say(name + " import", "Import de " + name);
  const sheet = element("dialog", undefined, "ai-sheet");
  const head = element("div", undefined, "ai-sheet-head");
  head.append(element("h3", title), element("span", say("Done", "Terminé"), "ai-badge ai-done"),
    button(say("Close", "Fermer"), () => sheet.close()));
  const content = element("div", undefined, "ai-sheet-content");
  sheet.append(head, content);
  const count = element("p", undefined, "muted");
  const text = element("div"); text.append(element("h3", title), count);
  summary.append(text, button(say("See the import", "Voir l’import"), () => sheet.showModal()));
  function render(run) {
    if (!run?.status) return;
    summary.hidden = false;
    count.textContent = say("Folders", "Dossiers") + " · " + run.folders.length;
    const body = element("div", undefined, "ai-body");
    const stage = element("section", undefined, "ai-stage ai-done ai-wide");
    stage.append(element("h4", run.running ? say("Library imported", "Bibliothèque importée") :
      say("Folders scanned", "Dossiers analysés")));
    if (comics && run.running && !run.taken_over)
      stage.append(note(say("Follows start when " + name + " stops.", "Les suivis démarrent quand " + name + " s’arrête.")));
    body.append(stage);
    const results = element("section");
    results.append(element("h4", say("Result", "Résultat")));
    const labels = {
      authors: say("Authors", "Auteurs"), books: say("Books", "Livres"), series: say("Series", "Séries"),
      no_new_items: say("New books are not monitored", "Les nouveaux livres ne sont pas surveillés"),
      held: say("Already owned", "Déjà possédé"), no_isbn: say("No ISBN", "Sans ISBN"),
      unmonitored: say("Not monitored", "Non surveillé"), no_name: say("No name", "Sans nom"),
      no_comicvine_id: say("No ComicVine ID", "Sans identifiant ComicVine"),
    };
    function bucket(label, entries, total, open = false) {
      const bucket = element("details", undefined, "ai-bucket");
      const summary = element("summary");
      summary.append(element("span", label), element("strong", arrNumber(total)));
      bucket.append(summary); bucket.open = open;
      for (const [label, amount] of entries) {
        const row = element("div", undefined, "ai-reason");
        row.append(element("span", labels[label] || label), element("b", arrNumber(amount)));
        bucket.append(row);
      }
      results.append(bucket);
      return bucket;
    }
    const made = Object.entries(run.follows.made).map(([kind, ids]) => [kind, ids.length]);
    bucket(say("Imported", "Importés"), made, made.reduce((total, [, n]) => total + n, 0), true);
    const skipped = Object.values(run.follows.skipped), reasons = new Map();
    for (const reason of skipped) reasons.set(reason, (reasons.get(reason) || 0) + 1);
    bucket(say("Skipped", "Ignorés"), reasons, skipped.length, Boolean(skipped.length));
    const list = bucket(say("Folders", "Dossiers"), [], run.folders.length, true);
    const states = { registered: say("Registered", "Enregistré"), already_registered: say("Already registered", "Déjà enregistré"),
      unmapped_root: say("Path not found", "Chemin introuvable") };
    for (const folder of run.folders) {
      const row = element("div", undefined, "ai-reason"), path = element("span");
      path.append(element("code", folder.source), " ", element("span", states[folder.reason] || folder.reason,
        folder.local ? "ai-chip" : "ai-chip ai-chip-warn"));
      if (folder.local) path.title = folder.local;
      row.append(path);
      if (folder.local) row.append(element("b", arrNumber(folder.books) + (comics ? " comics" : say(" books", " livres"))));
      list.append(row);
    }
    body.append(results); content.replaceChildren(body);
  }
  let started = false;
  const go = button(say("Import", "Importer"), async () => {
    started = true;
    const run = await send("import", { roots: roots.value.split("\n").map(line => line.trim()).filter(Boolean), config: config.value.trim() });
    render(run);
    if (sheet.isConnected) sheet.showModal();
  }, "primary");
  node.append(go, fields, summary, sheet);
  guard(async () => {
    const run = await send("import-status");
    if (!started && node.isConnected) render(run);
  });
  return { node };
}
