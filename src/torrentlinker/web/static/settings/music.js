"use strict";
// The Musique tab (#46). Looking up the albums of the Library on MusicBrainz, and an
// optional Discogs token for the albums MusicBrainz does not know.
async function settingsMusic(root) {
  const data = await connectionApi("music/lookup");
  let on = data.on, token = null;
  const number = (value) => new Intl.NumberFormat(language).format(value);
  const card = plainCard(say("My albums", "Mes albums"));
  const choice = element("label", undefined, "settings-check");
  const box = element("input");
  box.type = "checkbox"; box.checked = on; box.id = "music-on";
  box.onchange = () => { on = box.checked; dirty(); };
  const caption = element("span", `${say("Complete my albums with MusicBrainz", "Compléter mes albums avec MusicBrainz")} `);
  choice.append(box, caption);
  caption.append(infoNode(say("Finds the tracklist, date and cover of the albums in your library, to spot missing tracks and new albums. Only the artist and album names are sent, or the folder name when the files have none. MusicBrainz allows one request a second: about an hour for 1,000 albums, once.",
      "Trouve la liste des titres, la date et la pochette des albums de votre bibliothèque, pour repérer les titres manquants et les nouveaux albums. Seuls les noms d’artiste et d’album sont envoyés, ou le nom du dossier si les fichiers n’en ont pas. MusicBrainz accepte une requête par seconde : environ une heure pour 1 000 albums, une seule fois.")));
  const run = element("div");
  card.append(choice, run);
  function drawRun(state) {
    run.replaceChildren();
    if (!state.on) return;
    const line = element("div", undefined, "music-run"), left = Math.max(1, Math.round(((state.total - state.done) * 3) / 60));
    const finished = state.done >= state.total;
    if (!finished) {
      const bar = element("progress", undefined, "music-progress");
      bar.max = state.total; bar.value = state.done;
      bar.setAttribute("aria-label", say("Albums looked up", "Albums traités"));
      run.append(bar);
    }
    line.append(element("p", finished
      ? say(`${number(state.total)} albums looked up. New albums are looked up as they arrive.`, `${number(state.total)} albums traités. Les nouveaux le seront à leur arrivée.`)
      : state.paused
        ? say(`Paused at ${number(state.done)} of ${number(state.total)} albums`, `En pause à ${number(state.done)} albums sur ${number(state.total)}`)
        : state.busy
          ? say(`${number(state.done)} of ${number(state.total)} albums · ${state.busy} is busy, trying again on its own`, `${number(state.done)} albums sur ${number(state.total)} · ${state.busy} est surchargé, nouvel essai automatique`)
          : say(`${number(state.done)} of ${number(state.total)} albums · about ${left} min left`, `${number(state.done)} albums sur ${number(state.total)} · encore ${left} min environ`), "muted"));
    if (!finished) line.append(button(state.paused ? say("Resume", "Reprendre") : say("Pause", "Mettre en pause"), async () => drawRun(await connectionApi("music/lookup/pause", { paused: !state.paused }))));
    const counts = element("ul", undefined, "music-counts");
    for (const [key, label, name] of [["found", say("Recognised", "Reconnus")], ["unsure", say("To check", "À vérifier"), "wait"], ["unknown", say("Not found", "Introuvables")]]) {
      const item = element("li", undefined, name && state[key] ? name : "");
      if (name && state[key]) {
        const open = button("", () => { parent.location.hash = "#/media/music/check"; }, "music-open");
        open.append(element("b", number(state[key])), label, element("span", "›", "music-arrow"));
        item.append(open);
      } else item.append(element("b", number(state[key])), label);
      counts.append(item);
    }
    run.append(line, counts);
  }
  drawRun(data);
  // Folders of samples, drum kits or recordings that are not albums.
  const skipped = [...data.ignored];
  const folders = element("div", undefined, "music-skip");
  const skipTitle = element("h4", `${say("Folders to skip", "Dossiers à ignorer")} `);
  skipTitle.append(infoNode(say("Samples, drum kits, your own projects… Nothing in these folders is looked up. The files stay in your library.",
    "Samples, kits de batterie, vos propres projets… Rien n’est recherché dans ces dossiers. Les fichiers restent dans votre bibliothèque.")));
  const chips = element("div", undefined, "sub-chips");
  const drawChips = () => chips.replaceChildren(...skipped.map((path) => {
    const chip = element("span", undefined, "sub-chip"), remove = element("button", "×", "quiet");
    remove.type = "button"; remove.setAttribute("aria-label", `${say("Remove", "Retirer")} ${path}`);
    remove.onclick = () => { skipped.splice(skipped.indexOf(path), 1); dirty(); drawChips(); };
    chip.append(path, remove);
    return chip;
  }), add);
  const add = inputOf("text", "", say("Add a folder name…", "Ajouter un nom de dossier…"));
  add.className = "sub-add"; add.setAttribute("aria-label", say("Folder to skip", "Dossier à ignorer"));
  add.onkeydown = (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const name = add.value.trim();
    if (name && !skipped.some((path) => path.toLowerCase() === name.toLowerCase())) { skipped.push(name); dirty(); }
    add.value = ""; drawChips(); add.focus();
  };
  drawChips();
  folders.append(skipTitle, chips);
  card.append(folders);
  const discogs = plainCard(say("Discogs, for vinyl", "Discogs, pour les vinyles"), say("Optional. Best source for vinyl: finds a record by its catalogue number, such as MACKITEK 24. Asked only about the albums MusicBrainz does not know. Create a free token on discogs.com, in Settings, Developers.",
    "Facultatif. La meilleure source pour les vinyles : retrouve un disque par son numéro de catalogue, par exemple MACKITEK 24. Interrogé seulement pour les albums que MusicBrainz ne connaît pas. Créez un jeton gratuit sur discogs.com, dans Settings, Developers."));
  const input = inputOf("password"); input.id = "music-token"; input.autocomplete = "new-password";
  input.placeholder = data.discogs_token || say("Not saved", "Non enregistré");
  input.oninput = () => { token = input.value; dirty(); };
  const field = labelled(say("Discogs token (optional)", "Jeton Discogs (facultatif)") + (data.discogs_refused ? ` · ${say("refused by Discogs", "refusé par Discogs")}` : data.discogs_token ? ` · ${say("saved", "enregistré")}` : ""), input);
  field.classList.add("music-token");
  discogs.append(field);
  const actions = element("div", undefined, "settings-actions music-actions");
  actions.append(button(say("Save", "Enregistrer"), async () => {
    await connectionApi("music/lookup", { on, ignored: skipped, ...(token ? { discogs_token: token } : {}) });
    $("settings-status").textContent = "";
    TLToast.show(say("Music saved", "Musique enregistrée"), "ok");
    clearInterval(timer);
    root.replaceChildren(); await settingsMusic(root);
  }, "primary"));
  const dirty = () => { $("settings-status").textContent = say("Unsaved changes", "Modifications non enregistrées"); };
  root.append(card, discogs, actions);
  const timer = setInterval(async () => {
    if (!card.isConnected) return clearInterval(timer);
    const state = await connectionApi("music/lookup");
    if (card.isConnected && !run.contains(document.activeElement)) drawRun(state);
  }, 2000);
}
