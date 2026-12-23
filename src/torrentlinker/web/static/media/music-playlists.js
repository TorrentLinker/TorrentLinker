"use strict";
/* Musique's playlists: create, describe, sort, reorder, act on several tracks, add to several
   playlists at once, automatic playlists, import and export of .m3u8. Each change is saved as it is
   made and can be taken back for a few seconds. */
const musicFavourites = () => ({id: "hearts", name: say("Favourites", "Favoris"), description: "", rules: null, media_ids: [...music.hearts]});
const musicList = id => id === "hearts" ? musicFavourites() : music.playlists.find(list => list.id === id);
const musicListTracks = list => list.media_ids.map(id => music.tracks.get(id)).filter(Boolean);
const musicManual = list => list.id !== "hearts" && !list.rules;
function musicListCover(tracks) {
  const art = element("div", undefined, "mu-art mu-quad"), albums = [...new Set(tracks.map(track => track.album))].filter(album => album.artwork_url);
  art.append(...(albums.length >= 4 ? albums.slice(0, 4) : albums.slice(0, 1)).map(album => musicCover(album)));
  if (!albums.length) art.append(element("span", "♪", "mu-noart"));
  return art;
}
// ---- Saving ---------------------------------------------------------------------------------------------------------
async function musicSave(list) {
  const body = {name: list.name, media_ids: list.rules ? [] : list.media_ids, description: list.description || "", rules: list.rules || null, sort: list.sort || ""};
  if (list.id) body.id = list.id;
  const saved = await api("media/playlists", body);
  music.playlists = [saved, ...music.playlists.filter(other => other.id !== saved.id)];
  return saved;
}
// The same playlist with other tracks; answers what puts it back.
async function musicSetTracks(list, ids) {
  const before = list.media_ids;
  await musicSave({...list, media_ids: ids});
  return () => { const now = musicList(list.id); return now && musicSave({...now, media_ids: before}); };
}
function musicUndo(text, undo) {
  document.querySelector(".mu-undo")?.remove();
  const box = element("div", undefined, "mu-undo"); box.setAttribute("role", "status");
  box.append(element("span", text), button(say("Undo", "Annuler"), async () => { await undo(); box.remove(); if (musicOn()) musicDraw(true); }));
  document.body.append(box); setTimeout(() => box.remove(), 8000);
}
async function musicDelete(list) {
  await api(`media/playlists/${encodeURIComponent(list.id)}?${mediaQuery({})}`, undefined, "DELETE");
  music.playlists = music.playlists.filter(other => other.id !== list.id);
  if (media.view === "playlist") { media.view = "playlists"; music.trail = []; mediaViews(); await loadMedia(); } else if (musicOn()) musicDraw(true);
  musicUndo(say(`${list.name} deleted`, `${list.name} supprimée`), () => musicSave({...list, id: ""}));
}
// ---- Dialogs ----------------------------------------------------------------------------------------------------------
function musicDialog(title, tip) {
  const dialog = element("dialog", undefined, "mu-dialog"), heading = element("h2", title);
  if (tip) heading.insertAdjacentHTML("beforeend", " " + TLInfo.html(tip, say("More info", "Plus d’infos")));
  dialog.setAttribute("aria-label", title); dialog.append(heading);
  dialog.onclose = () => dialog.remove(); dialog.onclick = event => { if (event.target === dialog) dialog.close(); };
  document.body.append(dialog); return dialog;
}
function musicActions(dialog, label, save) {
  const row = element("div", undefined, "mu-dialog-actions");
  row.append(button(say("Cancel", "Annuler"), () => dialog.close()), button(label, save, "primary"));
  return row;
}
function musicField(label, input) { const field = element("label", undefined, "mu-field"); field.append(element("span", label), input); return field; }
function musicInput(value, {placeholder = "", max = 100, type = "text"} = {}) {
  const input = element("input"); input.type = type; input.value = value; input.placeholder = placeholder; if (type === "text") input.maxLength = max; return input;
}
// Enter in a dialog's field is its main button.
const musicEnter = dialog => dialog.addEventListener("keydown", event => { if (event.key === "Enter" && event.target.matches("input:not([type=checkbox])")) { event.preventDefault(); dialog.querySelector(".mu-dialog-actions .primary").click(); } });
function musicNew(ids = [], done) {
  const dialog = musicDialog(say("New playlist", "Nouvelle playlist")), name = musicInput("");
  dialog.append(musicField(say("Name", "Nom"), name), musicActions(dialog, say("Create", "Créer"), async () => {
    if (!name.value.trim()) return name.focus();
    const list = await musicSave({name: name.value.trim(), media_ids: ids}); dialog.close();
    return done ? done(list) : musicGo("playlist", {playlist: list.id});
  }));
  musicEnter(dialog); dialog.showModal(); name.focus();
}
function musicEdit(list) {
  const dialog = musicDialog(say("Edit the playlist", "Modifier la playlist")), name = musicInput(list.name), description = musicInput(list.description, {placeholder: say("Optional", "Facultatif"), max: 1000});
  dialog.append(musicField(say("Name", "Nom"), name), musicField("Description", description), musicActions(dialog, say("Save", "Enregistrer"), async () => {
    if (!name.value.trim()) return name.focus();
    await musicSave({...list, name: name.value.trim(), description: description.value.trim()}); dialog.close(); musicDraw(true);
  }));
  musicEnter(dialog); dialog.showModal();
}
// Add tracks to one or several playlists; a ticked one holds them all.
function musicPick(tracks) {
  const ids = [...new Set(tracks.map(track => track.id))], dialog = musicDialog(say("Add to a playlist", "Ajouter à une playlist")), rows = element("div", undefined, "mu-picks");
  const lists = music.playlists.filter(musicManual), held = new Map(lists.map(list => [list.id, ids.filter(id => list.media_ids.includes(id)).length])), want = new Map(lists.map(list => [list.id, held.get(list.id) === ids.length]));
  const find = musicInput("", {placeholder: say("Find a playlist", "Chercher une playlist")}); find.setAttribute("aria-label", find.placeholder);
  dialog.append(element("p", ids.length === 1 ? `${tracks[0].title} · ${tracks[0].by}` : musicTracksText(ids.length), "mu-facts"));
  const draw = () => {
    rows.replaceChildren(button(`+ ${say("New playlist", "Nouvelle playlist")}`, () => { dialog.close(); musicNew(ids, list => { toast(say(`Added to ${list.name}`, `Ajouté à ${list.name}`)); if (musicOn()) musicDraw(true); }); }, "mu-pick new"));
    for (const list of lists.filter(found => musicPlain(found.name).includes(musicPlain(find.value)))) {
      const row = element("label", undefined, "mu-pick"), box = element("input"), text = element("span"), n = held.get(list.id);
      box.type = "checkbox"; box.checked = want.get(list.id); box.onchange = () => want.set(list.id, box.checked);
      text.append(element("strong", list.name), element("small", n === ids.length ? say("Already there", "Déjà dedans") : n ? say(`${n} already there, only the others are added`, `${n} déjà dedans, seules les autres seront ajoutées`) : musicTracksText(list.media_ids.length)));
      row.append(musicListCover(musicListTracks(list)), text, box); rows.append(row);
    }
  };
  if (lists.length > 6) { find.oninput = draw; dialog.append(find); }
  draw();
  dialog.append(rows, musicActions(dialog, say("Done", "Terminé"), async () => {
    const undo = [], names = [];
    for (const list of lists) {
      const add = want.get(list.id);
      if (add === (held.get(list.id) === ids.length)) continue;
      undo.push(await musicSetTracks(list, add ? [...list.media_ids, ...ids.filter(id => !list.media_ids.includes(id))] : list.media_ids.filter(id => !ids.includes(id))));
      names.push(list.name);
    }
    dialog.close();
    if (!names.length) return;
    if (musicOn()) musicDraw(true);
    musicUndo(say(`Changed: ${names.join(", ")}`, `Modifié : ${names.join(", ")}`), async () => { for (const back of undo) await back(); });
  }));
  dialog.showModal();
}
// ---- Automatic playlists ------------------------------------------------------------------------------------------------
const musicRuleNames = () => ({genre: "Genre", artist: say("Artist", "Artiste"), after: say("Released since", "Sorti depuis"), before: say("Released before", "Sorti avant"), heart: say("Favourite", "Favori")});
function musicRules(list) {
  const dialog = musicDialog(list ? say("Rules", "Règles") : say("Automatic playlist", "Playlist automatique"), say("It fills itself with the tracks that follow the rules, and stays up to date when music is added.", "Elle se remplit seule avec les pistes qui suivent les règles, et reste à jour quand de la musique arrive."));
  const genres = music.genres.filter(genre => genre.named).map(genre => genre.name), blank = {genre: genres[0] || "", artist: "", after: "2000", before: "1990", heart: ""};
  const name = musicInput(list?.name || ""), rules = list ? structuredClone(list.rules) : {match: "all", limit: 0, rules: [genres.length ? {field: "genre", value: genres[0]} : {field: "after", value: "2000"}]};
  const box = element("div", undefined, "mu-rules"), count = element("p", "", "mu-facts"), match = element("select"), limit = musicInput(rules.limit || "", {type: "number", placeholder: say("No limit", "Sans limite")});
  count.setAttribute("role", "status");
  match.append(new Option(say("All the rules", "Toutes les règles"), "all"), new Option(say("At least one rule", "Au moins une règle"), "any")); match.value = rules.match;
  match.onchange = () => { rules.match = match.value; tell(); };
  limit.min = 1; limit.max = 1000; limit.oninput = () => { rules.limit = Math.max(0, Math.min(1000, Math.floor(Number(limit.value)) || 0)); tell(); };
  const complete = () => rules.rules.length && rules.rules.every(rule => rule.field === "heart" || rule.field === "after" || rule.field === "before" ? rule.field === "heart" || /^\d{1,4}$/.test(rule.value) : rule.value.trim());
  // How many tracks follow the rules now, as the server counts them.
  let wait, asked = 0;
  const tell = () => {
    clearTimeout(wait); const turn = ++asked;
    if (!complete()) { count.textContent = say("Complete the rules.", "Complétez les règles."); return; }
    wait = setTimeout(() => api("media/playlists/match", {rules}).then(found => {
      if (turn !== asked) return;
      const tracks = found.media_ids.map(id => music.tracks.get(id)).filter(Boolean);
      count.textContent = say(`${musicTracksText(tracks.length)} now`, `${musicTracksText(tracks.length)} actuellement`) + (tracks.length ? ` · ${musicLength(tracks)}` : "");
    }).catch(error => { if (turn === asked) count.textContent = error.message; }), 250);
  };
  const draw = () => {
    box.replaceChildren(...rules.rules.map((rule, i) => {
      const row = element("div", undefined, "mu-rule"), field = element("select");
      field.append(...Object.entries(musicRuleNames()).map(([value, label]) => new Option(label, value))); field.value = rule.field; field.setAttribute("aria-label", say("Rule", "Règle"));
      field.onchange = () => { rule.field = field.value; rule.value = blank[field.value]; draw(); };
      let value = element("span");
      if (rule.field === "genre") {
        value = element("select"); value.append(...[...new Set([...genres, rule.value])].filter(Boolean).map(genre => new Option(genre, genre))); value.value = rule.value; value.onchange = () => { rule.value = value.value; tell(); };
      } else if (rule.field !== "heart") {
        value = musicInput(rule.value, {placeholder: rule.field === "artist" ? say("Name", "Nom") : say("Year", "Année")}); if (rule.field !== "artist") value.inputMode = "numeric"; value.oninput = () => { rule.value = value.value.trim(); tell(); };
      }
      if (rule.field !== "heart") value.setAttribute("aria-label", say("Value", "Valeur"));
      const out = button("×", () => { rules.rules.splice(i, 1); draw(); }, "mu-x"); out.setAttribute("aria-label", say("Remove the rule", "Retirer la règle"));
      row.append(field, value, out); return row;
    }));
    if (rules.rules.length < 20) box.append(button(`+ ${say("Add a rule", "Ajouter une règle")}`, () => { rules.rules.push({field: "after", value: "2000"}); draw(); }, "mu-link"));
    tell();
  };
  draw();
  dialog.append(musicField(say("Name", "Nom"), name), musicField(say("Keep the tracks that follow", "Garder les pistes qui suivent"), match), box, musicField(say("At most", "Au plus"), limit), count,
    musicActions(dialog, list ? say("Save", "Enregistrer") : say("Create", "Créer"), async () => {
      if (!name.value.trim()) return name.focus();
      if (!complete()) return;
      const saved = await musicSave({...(list || {media_ids: []}), name: name.value.trim(), rules}); dialog.close();
      return list ? musicDraw(true) : musicGo("playlist", {playlist: saved.id});
    }));
  musicEnter(dialog); dialog.showModal(); if (!list) name.focus();
}
// ---- Files --------------------------------------------------------------------------------------------------------------------
async function musicExport(list) {
  const {text} = await api("media/playlists/export", {media_ids: musicListTracks(list).map(track => track.id)});
  const link = element("a"); link.href = URL.createObjectURL(new Blob([text], {type: "audio/x-mpegurl"}));
  link.download = `${list.name.replace(/[\\/:*?"<>|]+/g, " ").trim() || "playlist"}.m3u8`; link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}
function musicImport() {
  const pick = element("input"); pick.type = "file"; pick.accept = ".m3u,.m3u8";
  pick.onchange = () => guard(async () => {
    const file = pick.files[0]; if (!file) return;
    const {media_ids, missing} = await api("media/playlists/import", {text: await file.text()});
    if (!media_ids.length) throw Error(say("None of these tracks is in your library.", "Aucune de ces pistes n’est dans votre bibliothèque."));
    const list = await musicSave({name: file.name.replace(/\.\w+$/, "").slice(0, 100) || "Playlist", media_ids});
    await musicGo("playlist", {playlist: list.id});
    toast(`${say(`${musicTracksText(media_ids.length)} imported`, `${musicTracksText(media_ids.length)} importée${media_ids.length > 1 ? "s" : ""}`)}${missing.length ? say(`, ${missing.length} not in your library`, `, ${missing.length} absente${missing.length > 1 ? "s" : ""} de votre bibliothèque`) : ""}`);
  });
  pick.click();
}
// ---- The list of playlists --------------------------------------------------------------------------------------------------------
function musicListMenu(list) {
  const tracks = musicListTracks(list);
  return [
    ...(list.id === "hearts" ? [] : list.rules ? [[say("Change the rules…", "Modifier les règles…"), () => musicRules(list)]] : [[say("Edit…", "Modifier…"), () => musicEdit(list)]]),
    ...(tracks.length ? [[say("Add to queue", "Ajouter à la file"), () => musicAdd(tracks, false)],
      [say("Duplicate", "Dupliquer"), async () => musicGo("playlist", {playlist: (await musicSave({name: say(`${list.name} (copy)`, `${list.name} (copie)`).slice(0, 100), description: list.description, media_ids: tracks.map(track => track.id)})).id})],
      [say("Export (.m3u8)", "Exporter (.m3u8)"), () => musicExport(list)]] : []),
    ...(list.id === "hearts" ? [] : [[say("Delete", "Supprimer"), () => musicDelete(list)]]),
  ];
}
const musicMenuButton = (list, className) => cardIcon("more", say("More", "Plus"), node => cardMenu(node, musicListMenu(list)), className);
const musicListFacts = tracks => musicTracksText(tracks.length) + (tracks.length ? ` · ${musicLength(tracks)}` : "");
musicPages.playlists = root => {
  musicTabs(root);
  const head = element("div", undefined, "mu-title-row ma-left");
  head.append(button(say("New playlist", "Nouvelle playlist"), () => musicNew(), "primary"), cardIcon("more", say("More", "Plus"), node => cardMenu(node, [
    [say("Automatic playlist…", "Playlist automatique…"), () => musicRules()], [say("Import a file (.m3u8)…", "Importer un fichier (.m3u8)…"), musicImport]])));
  root.append(head);
  musicGridIn(root, [musicFavourites(), ...music.playlists], list => {
    const tracks = musicListTracks(list), card = element("article", undefined, "mu-card"), art = musicListCover(tracks), open = element("button", undefined, "mu-open over"), line = element("div", undefined, "mu-card-line"), menu = musicListMenu(list);
    open.type = "button"; open.setAttribute("aria-label", list.name); open.onclick = () => guard(() => musicGo("playlist", {playlist: list.id})); art.append(open);
    if (list.rules) art.append(element("span", say("Automatic", "Automatique"), "mu-badge"));
    if (tracks.length) art.append(cardIcon("play", say(`Play ${list.name}`, `Lire ${list.name}`), () => musicPlay(tracks, 0, list.name), "mu-play"));
    line.append(element("strong", list.name)); if (menu.length) line.append(musicMenuButton(list, "small"));
    card.append(art, line, element("span", musicListFacts(tracks), "mu-facts")); return card;
  });
};
// ---- One playlist -------------------------------------------------------------------------------------------------------------------
const musicEditing = {id: "", q: "", sort: "", picked: new Set()};
musicPages.playlist = root => {
  const list = musicList(music.playlist), here = musicEditing;
  musicBack(root);
  if (!list) return root.append(musicNote("This playlist is gone.", "Cette playlist n’existe plus."));
  if (here.id !== list.id) Object.assign(here, {id: list.id, q: "", sort: list.sort || "", picked: new Set()});
  const all = musicListTracks(list), manual = musicManual(list), absent = list.media_ids.length - all.length;
  const head = element("header", undefined, "mu-head"), text = element("div"), tools = element("div", undefined, "mu-tools"), body = element("div"), menu = musicListMenu(list);
  for (const id of here.picked) if (!list.media_ids.includes(id)) here.picked.delete(id);
  if (all.length) tools.append(button(say("Play", "Lire"), () => musicPlay(sorted(), 0, list.name), "primary"), button(say("Shuffle", "Aléatoire"), () => musicPlay(musicShuffled(all), 0, list.name)));
  if (menu.length) tools.append(musicMenuButton(list));
  text.append(element("h1", list.name)); if (list.description) text.append(element("p", list.description));
  text.append(element("p", [list.rules && say("Automatic", "Automatique"), musicListFacts(all), absent > 0 && say(`${absent} not found on the disks`, `${absent} introuvable${absent > 1 ? "s" : ""} sur les disques`)].filter(Boolean).join(" · "), "mu-facts"), tools);
  const cover = musicListCover(all); cover.classList.add("mu-head-art"); head.append(cover, text); root.append(head);
  const orders = {title: musicBy(track => track.title), artist: musicBy(track => track.by), album: (a, b) => musicBy(track => track.album.name)(a, b) || a.album.tracks.indexOf(a) - b.album.tracks.indexOf(b), seconds: (a, b) => a.seconds - b.seconds};
  const sorted = () => orders[here.sort] ? [...all].sort(orders[here.sort]) : all;
  if (all.length) {
    const bar = element("div", undefined, "mu-list-tools"), find = musicInput(here.q, {placeholder: say("Find in this playlist", "Chercher dans la playlist")}), sort = element("select");
    find.type = "search"; find.setAttribute("aria-label", find.placeholder); find.oninput = () => { here.q = find.value; draw(); };
    const own = list.id === "hearts" ? say("Newest first", "Les plus récents") : list.rules ? say("Library order", "Ordre de la bibliothèque") : say("My order", "Mon ordre");
    sort.append(...[["", own], ["title", say("Title", "Titre")], ["artist", say("Artist", "Artiste")], ["album", "Album"], ["seconds", say("Length", "Durée")]].map(([value, label]) => new Option(label, value)));
    sort.value = orders[here.sort] ? here.sort : ""; sort.setAttribute("aria-label", say("Sort", "Trier"));
    // The order a playlist is looked at in stays its own.
    sort.onchange = () => { here.sort = sort.value; draw(); if (list.id !== "hearts") guard(async () => { await musicSave({...musicList(list.id), sort: here.sort}); }); };
    bar.append(find, sort); root.append(bar);
  }
  root.append(body);
  const change = async (ids, message) => { const undo = await musicSetTracks(musicList(list.id), ids); musicDraw(true); musicUndo(message, undo); };
  const remove = ids => { here.picked.clear(); return change(list.media_ids.filter(id => !ids.includes(id)), say(`${musicTracksText(ids.length)} removed from ${list.name}`, `${musicTracksText(ids.length)} retirée${ids.length > 1 ? "s" : ""} de ${list.name}`)); };
  const moved = say("Track moved", "Piste déplacée");
  // The tracks seen, in their new order; one whose disk is away keeps its place among them.
  const arrange = ids => { const seen = new Set(ids), next = [...ids]; return list.media_ids.map(id => seen.has(id) ? next.shift() : id); };
  function draw() {
    const q = musicPlain(here.q), shown = sorted().filter(track => !q || musicPlain(`${track.title} ${track.by} ${track.album.name}`).includes(q)), movable = manual && !here.sort && !q;
    body.replaceChildren();
    if (!shown.length) body.append(element("p", all.length ? say("Nothing found.", "Aucun résultat.") : list.id === "hearts" ? say("The heart next to a track puts it here.", "Le cœur à côté d’une piste la range ici.") : list.rules ? say("No track follows these rules yet.", "Aucune piste ne suit ces règles pour l’instant.") : say("This playlist is empty. Add some of the tracks below.", "Cette playlist est vide. Ajoutez des pistes ci-dessous."), "mu-facts"));
    else musicGrow(body, element("ol", undefined, "mu-tracks mu-editable"), shown, (track, i) => {
      const row = element("li", undefined, here.picked.has(track.id) ? "picked" : ""), box = element("input"), title = button(track.title, () => musicPlay(shown, i, list.name), "mu-t"), at = all.indexOf(track);
      row.dataset.track = track.id;
      box.type = "checkbox"; box.checked = here.picked.has(track.id); box.setAttribute("aria-label", say(`Select ${track.title}`, `Sélectionner ${track.title}`));
      box.onchange = () => { box.checked ? here.picked.add(track.id) : here.picked.delete(track.id); row.classList.toggle("picked", box.checked); bulk(); };
      title.append(element("small", `${track.by} · ${track.album.name}`));
      const to = place => { const ids = all.map(other => other.id); ids.splice(at, 1); ids.splice(place, 0, track.id); return change(arrange(ids), moved); };
      row.append(box, musicCover(track.album), title, musicHeart("track", track.id), musicMore(() => [track], track.by, [
        ...(movable ? [[say("Move to the top", "Mettre en premier"), () => to(0)], [say("Move to the end", "Mettre en dernier"), () => to(all.length)]] : []),
        ...(manual ? [[say("Remove from the playlist", "Retirer de la playlist"), () => remove([track.id])]] : []),
      ]), element("span", musicTime(track.seconds), "mu-s"));
      if (movable) row.append(grip(row));
      return row;
    }, 1000);
    bulk(); musicMark();
  }
  // Drag by the handle, with a mouse or a finger; the arrow keys move it too.
  function grip(row) {
    const handle = element("span", "⠿", "mu-grip"), box = document.querySelector(".media-scroll");
    const save = () => { const ids = [...row.parentElement.children].map(other => other.dataset.track); return ids.join() === all.map(track => track.id).join() ? undefined : guard(() => change(arrange(ids), moved)); };
    handle.title = say("Drag to move", "Glisser pour déplacer"); handle.tabIndex = 0; handle.setAttribute("role", "button"); handle.setAttribute("aria-label", say("Move with the arrow keys", "Déplacer avec les flèches"));
    handle.onkeydown = event => {
      const by = {ArrowUp: -1, ArrowDown: 1}[event.key], other = by && (by < 0 ? row.previousElementSibling : row.nextElementSibling);
      if (!other) return;
      event.preventDefault(); event.stopPropagation(); const id = row.dataset.track;
      by < 0 ? row.after(other) : row.before(other);
      Promise.resolve(save()).then(() => document.querySelector(`.mu-editable [data-track="${CSS.escape(id)}"] .mu-grip`)?.focus());
    };
    handle.onpointerdown = event => {
      event.preventDefault(); handle.setPointerCapture(event.pointerId); row.classList.add("dragged");
      let y = event.clientY;
      // The neighbours move around the dragged row, never the row itself: moving it would end the drag.
      const place = () => {
        for (let other = row.nextElementSibling; other && y > other.getBoundingClientRect().top + other.offsetHeight / 2; other = row.nextElementSibling) row.before(other);
        for (let other = row.previousElementSibling; other && y < other.getBoundingClientRect().top + other.offsetHeight / 2; other = row.previousElementSibling) row.after(other);
      };
      const timer = setInterval(() => { const by = y < 130 ? -9 : y > innerHeight - 160 ? 9 : 0; if (by) { box.scrollBy(0, by); window.scrollBy(0, by); place(); } }, 16);
      handle.onpointermove = move => { y = move.clientY; place(); };
      handle.onpointerup = handle.onpointercancel = () => { clearInterval(timer); handle.onpointermove = handle.onpointerup = handle.onpointercancel = null; row.classList.remove("dragged"); save(); };
    };
    return handle;
  }
  function bulk() {
    root.querySelector(".mu-bulk")?.remove();
    if (!here.picked.size) return;
    const tracks = all.filter(track => here.picked.has(track.id)), n = tracks.length, bar = element("div", undefined, "mu-bulk");
    bar.append(element("strong", say(`${n} selected`, `${n} sélectionnée${n > 1 ? "s" : ""}`)), button(say("Play", "Lire"), () => musicPlay(tracks, 0, list.name)), button(say("Add to a playlist…", "Ajouter à une playlist…"), () => musicPick(tracks)),
      ...(manual ? [button(say("Remove", "Retirer"), () => remove(tracks.map(track => track.id)))] : []),
      button(say("Select all", "Tout sélectionner"), () => { all.forEach(track => here.picked.add(track.id)); draw(); }, "mu-link"), button(say("Cancel", "Annuler"), () => { here.picked.clear(); draw(); }, "mu-link"));
    body.before(bar);
  }
  draw();
  if (manual) musicSuggest(root, list, all);
};
// Six tracks to add: other albums of the playlist's artists, then their genres; any for an empty one.
function musicSuggest(root, list, all) {
  const held = new Set(list.media_ids), artists = new Set(all.map(track => musicKey(track.by))), genres = new Set(all.map(track => musicPlain(track.album.genre)).filter(Boolean));
  const pool = [...music.tracks.values()].filter(track => !held.has(track.id)), seed = held.size || 1;
  // The same six while the playlist does not change: a redraw does not shuffle them.
  const some = tracks => tracks.length <= 6 ? tracks : Array.from({length: 6}, (_, i) => tracks[(seed * 7 + i * Math.max(1, Math.floor(tracks.length / 6))) % tracks.length]);
  const close = some(pool.filter(track => artists.has(musicKey(track.by)))), near = some(pool.filter(track => genres.has(musicPlain(track.album.genre)) && !artists.has(musicKey(track.by))));
  const mixed = all.length ? close.flatMap((track, i) => [track, near[i]]).concat(near.slice(close.length)) : some(pool), tracks = [...new Set(mixed.filter(Boolean))].slice(0, 6);
  if (!tracks.length) return;
  const box = element("ol", undefined, "mu-tracks");
  for (const track of tracks) {
    const row = element("li"), title = button(track.title, () => musicPlay([track]), "mu-t"); title.append(element("small", `${track.by} · ${track.album.name}`)); row.dataset.track = track.id;
    row.append(musicCover(track.album), title, button(say("Add", "Ajouter"), async () => { await musicSetTracks(musicList(list.id), [...musicList(list.id).media_ids, track.id]); musicDraw(true); }, "mu-add")); box.append(row);
  }
  root.append(element("h2", say("Suggestions from your library", "Suggestions de votre bibliothèque")), box);
}
