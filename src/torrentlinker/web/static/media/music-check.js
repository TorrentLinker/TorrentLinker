"use strict";
// Médias › Musique › "À vérifier" (#46), the Owner's, on the Web. One album at a time: the files, the possible
// albums, and the titles side by side for the one selected.
const musicLookupHere = () => !!state.setup?.web && !!state.setup.owner && !state.setup.viewer;
async function musicCheckCount() {
  const { albums } = musicLookupHere() ? await api("music/lookup/check") : { albums: [] }, tab = document.querySelector('[data-media-music-view="check"]');
  tab.hidden = !albums.length && media.view !== "check";
  tab.replaceChildren(say("To check", "À vérifier"));
  if (albums.length) tab.append(" ", element("span", String(albums.length), "music-count"));
  if (media.kind === "music" && media.view === "check") tab.scrollIntoView({ block: "nearest", inline: "nearest" });
  return albums;
}
async function musicCheckPage(root) {
  const albums = await musicCheckCount();
  const total = albums.length;
  let at = 0, answered = 0;
  const reasons = { reopened: say("Edition to choose", "Édition à choisir"),
    name: say("No album name in the files", "Pas de nom d’album dans les fichiers"),
    untitled: say("Untitled tracks", "Titres sans nom"),
    artist: say("Different artist", "Artiste différent"),
    titles: say("Titles spelled differently", "Titres écrits autrement"),
    numbers: say("Titles do not match", "Titres qui ne correspondent pas"),
  };
  const formats = musicFormats();
  // An album's candidates are read when it comes up, and the next one's meanwhile: they come from
  // MusicBrainz and Discogs, a second or more each.
  const asked = new Map();
  const possible = (album) => {
    if (!album) return;
    if (!asked.has(album.id)) { const request = api(`music/lookup/check/${album.id}`); request.catch(() => asked.delete(album.id)); asked.set(album.id, request); }
    return asked.get(album.id);
  };
  const time = (seconds) => seconds ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}` : "";
  const where = element("span", "", "music-where"), body = element("div", undefined, "music-check-body");
  root.replaceChildren(body);
  const heading = $("media-shelf-count");
  heading.innerHTML = TLInfo.html(say("Your choice is used to spot missing tracks and new albums, and to show the cover. Your files are not renamed or moved.",
    "Votre choix sert à repérer les titres manquants et les nouveaux albums, et à afficher la pochette. Vos fichiers ne sont ni renommés ni déplacés."));
  heading.append(" ", where);

  // A cover or a disc label; a click shows it large.
  function picture(src, name) {
    const node = element("button", undefined, "music-picture"), image = element("img");
    node.type = "button"; node.title = say("Enlarge", "Agrandir"); node.setAttribute("aria-label", `${say("Enlarge", "Agrandir")} · ${name}`);
    image.src = new URL(src, environment.app_base).href; image.alt = ""; image.loading = "lazy";
    image.onerror = () => { // no cover there: the blank disc, as for an album without pictures
      const holder = node.parentElement; node.remove();
      if (holder && !holder.children.length) holder.append(blank(node.dataset.format));
    };
    node.append(image);
    node.onclick = (event) => {
      event.preventDefault(); event.stopPropagation();
      const large = element("dialog", undefined, "music-large"), full = element("img");
      full.src = image.src; full.alt = name;
      large.append(full, button(say("Close", "Fermer"), () => large.close()));
      large.onclick = (e) => { if (e.target === large) large.close(); };
      large.onclose = () => { large.remove(); node.focus(); };
      document.body.append(large); large.showModal();
    };
    return node;
  }
  function blank(format) {
    const node = element("span", undefined, `music-blank ${format === "Vinyl" ? "vinyl" : ""}`);
    node.setAttribute("aria-hidden", "true");
    return node;
  }
  function pictures(sources, name, format) {
    const holder = element("span", undefined, "music-pictures");
    holder.append(...sources.map((src) => { const node = picture(src, name); node.dataset.format = format || ""; return node; }));
    if (!sources.length) holder.append(blank(format));
    return holder;
  }

  function next() {
    if (at < albums.length) return open(albums[at]);
    where.textContent = "";
    const left = total - answered;
    body.replaceChildren(element("p", left
      ? say(`${left} left for later.`, `${left} gardé${left > 1 ? "s" : ""} pour plus tard.`)
      : say("Every album is checked.", "Tous les albums sont vérifiés."), "music-end"));
  }
  async function answer(album, choice) {
    await api("music/lookup/choose", { id: album.id, choice });
    answered++; at++; await musicCheckCount(); next();
  }
  async function open(album) {
    where.textContent = `${at + 1} / ${total}`;
    body.replaceChildren(element("p", say("Looking for the possible albums…", "Recherche des albums possibles…"), "music-end muted"));
    try {
      const found = await possible(album);
      if (albums[at] !== album || !body.isConnected) return;
      draw({ ...album, ...found });
      possible(albums[at + 1])?.catch(() => {});
    } catch (error) {
      if (albums[at] !== album || !body.isConnected) return;
      const actions = element("p", undefined, "music-end");
      actions.append(button(say("Try again", "Réessayer"), () => open(album)), " ", button(say("Later", "Plus tard"), () => { at++; next(); }));
      body.replaceChildren(element("p", error.message, "music-end muted"), actions);
    }
  }
  function draw(album) {
    let shown = album.candidates, picked = shown[0] || null;
    const mine = element("section", undefined, "music-mine");
    const line = element("p", undefined, "music-tags");
    line.append(element("b", album.album || say("No title", "Pas de titre")), album.artist ? ` · ${album.artist}` : "", album.year ? ` · ${album.year}` : "");
    const words = element("div");
    words.append(element("h4", say("Your files", "Vos fichiers")), line,
      element("code", album.folder), element("span", reasons[album.why], "music-why"));
    mine.append(words);
    if (album.images.length) mine.append(pictures(album.images, album.album));
    const list = element("div", undefined, "music-candidates"), compare = element("section", undefined, "music-compare");
    list.setAttribute("role", "radiogroup"); list.setAttribute("aria-label", say("Possible albums", "Albums possibles"));
    const yes = button(say("This is the album", "C’est cet album"), () => answer(album, picked.id), "primary");

    function drawList() {
      list.replaceChildren(...shown.map((c) => {
        const row = element("label", undefined, "music-candidate"), radio = element("input");
        radio.type = "radio"; radio.name = "music-candidate"; radio.checked = c === picked;
        radio.onchange = () => { picked = c; drawCompare(); };
        const text = element("span", undefined, "music-text");
        text.append(element("b", c.title + (c.year ? ` (${c.year})` : "")),
          element("span", [c.artist, formats[c.format] || c.format, c.catno].filter(Boolean).join(" · "), "muted"));
        const chips = element("span", undefined, "music-chips");
        chips.append(element("span", c.missing
          ? say(`${c.matched} of ${c.total} titles`, `${c.matched} titre${c.matched > 1 ? "s" : ""} sur ${c.total}`)
          : say(`All ${c.total} titles`, `Les ${c.total} titres`), c.missing ? "music-chip wait" : "music-chip ok"));
        if (c.extra) chips.append(element("span", say(`${c.extra} of yours not on it`, `${c.extra} en trop chez vous`), "music-chip wait"));
        if (c.in_image) chips.append(element("span", say("Number in your image's name", "Numéro dans le nom de votre image"), "music-chip ok"));
        else if (c.in_folder) chips.append(element("span", say("Number in the folder name", "Numéro dans le nom du dossier"), "music-chip ok"));
        if (c.pressings > 1) chips.append(element("span", say(`${c.pressings} pressings`, `${c.pressings} pressages`), "music-chip"));
        chips.append(element("span", c.sources.join(", "), "music-chip"));
        text.append(chips);
        row.append(radio, pictures(c.images, c.title, c.format), text);
        return row;
      }));
      if (!shown.length) list.append(element("p", say("Nothing found.", "Rien trouvé."), "muted"));
    }
    function drawCompare() {
      yes.disabled = !picked;
      if (!picked) return compare.replaceChildren();
      const table = element("table"), header = element("tr");
      header.append(element("th", "#"), element("th", say("Your files", "Vos fichiers")), element("th", say("This album", "Cet album")));
      const top = element("thead"), rows = element("tbody"); top.append(header);
      for (const r of picked.rows) {
        const row = element("tr", undefined, r.state);
        const cell = (title, seconds, empty) => {
          const node = element("td");
          if (title === null || title === undefined) { node.append(element("span", empty, "music-none")); return node; }
          node.append(!title || /^untitled$/i.test(title) ? say("Untitled", "Sans titre") : title);
          if (seconds) node.append(" ", element("span", time(seconds), "muted"));
          return node;
        };
        row.append(element("td", r.number || ""), cell(r.mine, r.mine_seconds, say("Missing", "Manquant")),
          cell(r.title, r.seconds, say("Not on this album", "Absent de cet album")));
        rows.append(row);
      }
      table.append(top, rows);
      const parts = [table];
      if (picked.source === "Discogs") parts.push(musicCredit(picked.id));
      compare.replaceChildren(...parts);
    }
    const query = element("input");
    query.type = "search"; query.placeholder = say("Artist, album or catalogue number", "Artiste, album ou numéro de catalogue");
    query.setAttribute("aria-label", query.placeholder);
    const find = button(say("Search", "Chercher"), async () => {
      if (!query.value.trim()) return query.focus();
      list.replaceChildren(element("p", say("Searching…", "Recherche…"), "muted"));
      try {
        shown = (await api("music/lookup/search", { id: album.id, query: query.value.trim() })).candidates;
        picked = shown[0] || null;
      } finally { drawList(); drawCompare(); }
    });
    query.onkeydown = (event) => { if (event.key === "Enter") { event.preventDefault(); find.click(); } };
    const search = element("div", undefined, "music-search"); search.append(query, find);
    const left = element("section", undefined, "music-choose");
    left.append(element("h4", say("Possible albums", "Albums possibles")), list, search);
    const actions = element("div", undefined, "music-check-actions");
    actions.append(yes, button(say("None of these", "Aucun de ceux-là"), () => answer(album, null)),
      button(say("Later", "Plus tard"), () => { at++; next(); }, "quiet"));
    drawList(); drawCompare();
    body.replaceChildren(mine, left, compare, actions);
    document.querySelector(".media-scroll").scrollTop = 0;
  }
  next();
}
