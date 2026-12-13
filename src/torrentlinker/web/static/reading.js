"use strict";

const readingRoom = (() => {
  const root = $("view-reading");
  let generation = 0;
  let section = "books";
  let filter = "all";
  let search = "";
  let author = "";
  let books = [];
  let audiobooks = [];
  let list, controls, player, reader;

  function groupAudio(rows) {
    const groups = new Map();
    for (const row of rows) {
      const key = row.book_id || row.id;
      if (!groups.has(key)) groups.set(key, {title: row.book || row.title, author: row.author, chapters: []});
      groups.get(key).chapters.push(row);
    }
    const compare = (a, b) => a.localeCompare(b, undefined, {numeric: true});
    for (const book of groups.values()) {
      book.chapters.sort((a, b) => a.track - b.track || compare(a.title, b.title));
    }
    return [...groups.values()].sort((a, b) => compare(a.title, b.title));
  }

  function resumeChapter(chapters) {
    // The last saved position can be in an earlier chapter after a reader goes back.
    const playable = chapters.filter(chapter => chapter.available);
    const latest = playable.filter(chapter => chapter.watched || chapter.position > 0)
      .sort((a, b) => (b.progress_updated || 0) - (a.progress_updated || 0))[0];
    if (latest && !latest.watched) return {row: latest, continuing: true};
    if (latest) {
      const after = playable.slice(playable.indexOf(latest) + 1);
      const next = after.find(chapter => !chapter.watched) || playable.find(chapter => !chapter.watched);
      if (next) return {row: next, continuing: true};
    }
    return {row: playable[0], continuing: false};
  }

  function tab(label, pressed, action) {
    const control = button(label, action);
    control.setAttribute("aria-pressed", String(pressed));
    return control;
  }

  function empty(message) { list.append(element("p", message, "muted")); }

  function renderList() {
    list.replaceChildren();
    const needle = search.trim().toLocaleLowerCase();
    const matches = text => text.toLocaleLowerCase().includes(needle);
    if (section !== "audio") {
      const comics = section === "comics";
      for (const book of books) {
        if (["cbz", "cbr"].includes(book.format) !== comics || !matches(book.title)) continue;
        const card = element("article");
        card.append(button(book.title, () => read(book), "reading-title"),
          element("p", [book.format.toUpperCase(), ...(book.category || [])].join(" · "), "muted"));
        list.append(card);
      }
    } else {
      const available = audiobooks.filter(book => matches(book.title + " " + (book.author || "")));
      if (filter === "authors" && !author) {
        const authors = new Set(available.map(book => book.author || say("Unknown author", "Auteur inconnu")));
        for (const name of [...authors].sort((a, b) => a.localeCompare(b))) {
          list.append(button(name, () => { author = name; renderList(); }));
        }
      } else {
        if (filter === "authors") list.append(button(say("All authors", "Tous les auteurs"), () => { author = ""; renderList(); }));
        for (const book of available) {
          const name = book.author || say("Unknown author", "Auteur inconnu");
          if (filter === "authors" && name !== author) continue;
          const chapters = book.chapters;
          const {row, continuing} = resumeChapter(chapters);
          if (filter === "resume" && !continuing) continue;
          const index = chapters.indexOf(row);
          const count = chapters.length;
          const card = element("article");
          const chapterCount = count === 1 ? say("1 chapter", "1 chapitre") : say(count + " chapters", count + " chapitres");
          card.append(element("h3", book.title), element("p", name + " · " + chapterCount, "muted"));
          if (index >= 0) {
            const sec = row.watched ? 0 : Math.floor(row.position || 0);
            const stamp = Math.floor(sec / 60) + " min " + String(sec % 60).padStart(2, "0") + " s";
            const label = sec > 0 ? say("Resume at ", "Reprendre à ") + stamp
              : continuing ? say("Resume", "Reprendre") : say("Listen", "Écouter");
            card.append(button(label, () => readingAudio.play(book, index, player, renderList)));
            if (count > 1) card.append(element("p", say("Chapter " + (index + 1) + " of " + count,
              "Chapitre " + (index + 1) + " sur " + count), "muted"));
          } else card.append(element("p", say("File unavailable", "Fichier indisponible"), "muted"));
          list.append(card);
        }
      }
    }
    if (!list.childElementCount) empty(search ? say("No matching titles.", "Aucun titre correspondant.")
      : section === "audio" && filter === "resume" ? say("No audiobooks in progress.", "Aucun livre audio en cours.")
      : say("No titles in this shelf.", "Aucun titre sur cette étagère."));
  }

  async function read(book) {
    const version = ++generation;
    const url = "reading-room/books/" + encodeURIComponent(book.id);
    const details = await api(url);
    if (version !== generation) return;
    list.hidden = controls.hidden = true;
    const title = element("h2", details.title);
    const back = button(say("Back to shelf", "Retour à l’étagère"), () => {
      generation++;
      reader.replaceChildren();
      list.hidden = controls.hidden = false;
    });
    const pane = element("article", undefined, "reading-reader");
    const toolbar = element("div", undefined, "reading-actions");
    const content = element("div", undefined, "reading-page");
    reader.replaceChildren(pane);
    pane.append(back, title, toolbar, content);
    if (!details.page_count) {
      content.textContent = say("This book has no pages.", "Ce livre ne contient aucune page.");
      return;
    }
    const key = "tl-reading-page:" + book.id;
    let page = Math.min(details.page_count - 1, Math.max(0, Number(localStorage.getItem(key)) || 0));
    const previous = element("button", say("Previous", "Précédent"));
    const next = element("button", say("Next", "Suivant"));
    previous.type = next.type = "button";
    previous.onclick = () => show(page - 1).catch(error => toast(error.message, "bad"));
    next.onclick = () => show(page + 1).catch(error => toast(error.message, "bad"));
    const jump = element(details.chapters.length ? "select" : "input");
    const label = element("label", say("Page ", "Page "));
    label.append(jump, " / " + details.page_count);
    if (details.chapters.length) details.chapters.forEach((name, i) => jump.add(new Option(name, String(i + 1))));
    else { jump.type = "number"; jump.min = "1"; jump.max = String(details.page_count); }
    jump.onchange = () => guard(() => show(Number(jump.value) - 1));
    toolbar.append(previous, label, next);
    async function show(index) {
      index = Math.max(0, Math.min(Math.trunc(index) || 0, details.page_count - 1));
      const revision = ++generation;
      const path = "api/" + url + "/pages/" + index;
      let body;
      if (details.format === "epub") {
        const response = await fetch(path, {credentials: "same-origin"});
        if (!response.ok) throw Error(say("Unable to read this page.", "Impossible de lire cette page."));
        body = document.createTextNode(await response.text());
      } else {
        body = element("img");
        body.alt = "Page " + (index + 1);
        body.src = path;
        try { await body.decode(); }
        catch { throw Error(say("Unable to read this page.", "Impossible de lire cette page.")); }
      }
      if (revision !== generation) return;
      content.replaceChildren(body);
      page = index;
      jump.value = String(index + 1);
      previous.disabled = index === 0;
      next.disabled = index === details.page_count - 1;
      localStorage.setItem(key, String(index));
      root.scrollTop = 0;
    }
    await show(page);
  }

  function audioTabs() {
    const tabs = element("nav");
    tabs.setAttribute("aria-label", say("Audiobook views", "Vues des livres audio"));
    for (const [key, en, fr] of [["all", "Books", "Livres"], ["resume", "Resume", "Reprendre"], ["authors", "Authors", "Auteurs"]]) {
      tabs.append(tab(say(en, fr), key === filter, () => {
        filter = key;
        author = "";
        tabs.replaceWith(audioTabs());
        renderList();
      }));
    }
    return tabs;
  }

  async function load(sectionName = "books", playback = null) {
    const version = ++generation;
    const finished = readingAudio.stop();
    section = sectionName;
    filter = "all";
    author = search = "";
    books = [];
    audiobooks = [];
    const panel = element("div", undefined, "reading-room");
    const navigation = element("nav");
    navigation.setAttribute("aria-label", say("Shelves", "Étagères"));
    for (const [key, en, fr] of [["books", "Books", "Livres"], ["comics", "Comics", "BD et comics"], ["audio", "Audiobooks", "Livres audio"]]) {
      navigation.append(tab(say(en, fr), key === section, () => load(key)));
    }
    controls = element("div");
    const toolbar = element("div", undefined, "reading-actions");
    const input = element("input");
    input.type = "search";
    input.placeholder = section === "audio" ? say("Search audiobooks", "Rechercher un livre audio") : say("Search titles", "Rechercher un titre");
    input.setAttribute("aria-label", input.placeholder);
    input.oninput = () => { search = input.value; renderList(); };
    toolbar.append(input);
    if (section === "audio") {
      controls.append(audioTabs());
      const scan = button(say("Scan library", "Analyser la bibliothèque"), async () => {
        const job = await api("media/scan", {client_id: state.clientId});
        await waitForJob(job.id);
        if (version === generation) await load("audio");
      });
      toolbar.append(scan);
    }
    controls.append(toolbar);
    list = element("div");
    list.textContent = say("Loading…", "Chargement…");
    player = element("section", undefined, "reading-player");
    reader = element("section");
    panel.append(navigation, controls, reader, player, list);
    root.replaceChildren(panel);
    await finished;
    if (version !== generation) return;
    try {
      if (section === "audio") {
        const rows = [];
        const query = new URLSearchParams({kind: "audiobook", client_id: state.clientId, limit: "200"});
        let offset = 0;
        do {
          query.set("offset", String(offset));
          const batch = await api("media?" + query);
          if (version !== generation) return;
          rows.push(...batch.rows);
          offset = batch.has_more ? batch.next_offset : null;
        } while (offset !== null);
        audiobooks = groupAudio(rows);
      } else {
        const shelf = await api("reading-room/books");
        if (version !== generation) return;
        books = shelf.books;
        if (shelf.unavailable) controls.append(element("p", say("Unavailable folders: ", "Dossiers indisponibles : ") + shelf.unavailable, "muted"));
      }
      renderList();
      if (section === "audio" && playback) {
        for (const book of audiobooks) {
          const index = book.chapters.findIndex(row => row.id === playback.current_id && row.available);
          if (index >= 0) {
            await readingAudio.play(book, index, player, renderList, playback);
            break;
          }
        }
      }
    } catch (error) {
      if (version === generation) list.textContent = say("The shelf could not be loaded.", "Impossible de charger l’étagère.");
      throw error;
    }
  }

  function leave() {
    generation++;
    const finished = readingAudio.stop();
    root.replaceChildren();
    return finished;
  }
  document.addEventListener("tl-language-changed", () => { if (state.view === "reading") guard(() => load(section)); });
  document.addEventListener("tl-client-changed", () => { if (state.view === "reading") guard(leave); });
  return {load, leave};
})();
