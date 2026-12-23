"use strict";

function followKindsPanel() {
  const F = window.TLFollow, { el, info, btn, switchNode, ago, toast } = F;
  const KEYS = ["music", "books", "comics", "adult"];
  const META = {
    music: { tab: say("Music", "Musique"), glyph: "♪" },
    books: { tab: say("Books", "Livres"), glyph: "❡" },
    comics: { tab: "Comics", glyph: "▤" },
    adult: { tab: "XXX", glyph: "18" },
  };
  const SOURCE = { lidarr: "Lidarr", readarr: "Readarr", whisparr: "Whisparr", mylar: "Mylar3", kapowarr: "Kapowarr" };
  const cache = {};
  const failures = new Map();
  async function load(adultView) {
    await Promise.all(KEYS.map(async kind => {
      try {
        const path = kind === "adult" && !adultView ? "adult/enabled" : kind;
        cache[kind] = await api("follows/" + path);
      } catch (error) {
        failures.set(kind, error.message);
      }
    }));
  }
  function loadErrors(kind) {
    return [...failures].filter(([key]) => (kind === "all" && key !== "adult") || kind === key)
      .map(([key, detail]) => META[key].tab + " · " + detail);
  }
  const adultOn = () => !!cache.adult?.enabled;
  const all = () => KEYS.flatMap(k => (cache[k]?.follows || []).map(f => ({ ...f, _k: k })));
  const isKind = (f) => !!f._k;
  const sz = (n) => (n >= 1e9 ? `${(n / 1e9).toFixed(1).replace(".", say(".", ","))} ${say("GB","Go")}` : `${Math.round(n / 1e6)} ${say("MB","Mo")}`);

  // ---- Names, tags and states ----------------------------------------------------------------------
  const nameOf = (f) => (f._k === "music" ? (f.kind === "album" ? f.title : f.artist) : f._k === "books" ? (f.kind === "author" ? f.author : f.title) : f.title);
  const tagOf = (f) => (f._k === "music" ? (f.kind === "album" ? "Album" : say("Artist", "Artiste")) : f._k === "books" ? (f.kind === "author" ? say("Author", "Auteur") : say("Book", "Livre")) : f._k === "comics" ? "Comic" : "XXX");
  const subOf = (f) => {
    const lib = F.libraryName(f.library, cache[f._k]?.options);
    if (f._k === "music") return [f.kind === "album" ? f.artist : "", f.year, lib].filter(Boolean).join(" · ");
    if (f._k === "books") return [f.kind === "book" ? f.author : "", f.year, lib].filter(Boolean).join(" · ");
    if (f._k === "comics") return [f.publisher, f.year, lib].filter(Boolean).join(" · ");
    return [f.studio, f.year, lib].filter(Boolean).join(" · ");
  };
  const STATES = { waiting: [say("Waiting", "En attente"), "wait"], found: [say("Found – to review", "Trouvé – à valider"), "found"], sent: [say("Sent", "Envoyé"), "sent"], library: [say("In the library", "Dans la bibliothèque"), "lib"], none: [say("Waiting", "En attente"), "wait"] };
  const stateOf = (f) => (f.held_until_takeover ? "waiting" : f.targets.some((t) => t.state === "found") ? "found" : ["managed", "none"].includes(f.state) ? "waiting" : f.state);
  const badge = (f) => {
    if (f.held_until_takeover) {
      const who = SOURCE[f.held_source] || f.held_source;
      return el("span", f._k === "music" || f._k === "books" ? say(`Starts when ${who} stops`, `Démarre quand ${who} s’arrête`) : say(`Managed by ${who}`, `Géré par ${who}`), "follow-state wait");
    }
    const [text, tone] = STATES[stateOf(f)] || STATES.waiting;
    return el("span", text, `follow-state ${tone}`);
  };
  const glyph = (f) => el("span", META[f._k].glyph, "follow-poster follow-glyph");

  // ---- A release and its target ---------------------------------------------------------------------
  const VERIFIED = {
    comics: [say("Verified issue", "Numéro vérifié"), say("Matching name, review required", "Nom correspondant, à vérifier"), say("A name match or an issue missing from ComicVine always needs approval.", "Une release dont seul le nom ressemble à la série, ou dont le numéro n’est pas dans la liste de ComicVine, n’est jamais téléchargée sans votre validation.")],
    adult: [say("Verified identity", "Identité vérifiée"), say("Matching title, review required", "Titre correspondant, à vérifier"), say("A release matched only by title always needs approval.", "Une release dont seul le nom ressemble au titre n’est jamais téléchargée sans votre validation.")],
  };
  const targetChip = (f, t) => {
    const r = t.release;
    if (f._k === "music") return r.title ? `${r.title}${r.year ? ` (${r.year})` : ""}` : "";
    if (f._k === "books") return r.format || "";
    if (f._k === "comics") return t.target === "review" ? say("To review", "À vérifier") : `#${t.target}`;
    return "";
  };
  const line = (f, t) => {
    const r = t.release, box = el("div", undefined, "follow-release");
    const chip = targetChip(f, t);
    if (chip) box.append(el("span", chip, "follow-target"));
    const name = el("span", r.name, "follow-release-name"); name.title = r.name; box.append(name);
    box.append(el("span", `${sz(r.size)} · ${say(`${r.seeders} seeders`, `${r.seeders} sources`)} · ${r.indexer}`, "follow-release-facts"));
    if (VERIFIED[f._k]) {
      const [ok, warn, tip] = VERIFIED[f._k], v = el("span", r.verified ? ok : warn, `follow-verified ${r.verified ? "ok" : "warn"}`);
      const wrap = el("span", undefined, "follow-verified-row"); wrap.append(v, " ", info(tip)); box.append(wrap);
    }
    return box;
  };
  const noteOf = (f) => {
    const out = el("span", undefined, "muted");
    if (f.note === "comicvine") { out.append(say("ComicVine did not respond. The known issues are kept until the next attempt in 15 minutes. ", "ComicVine n’a pas répondu ; la liste des numéros connue est gardée, nouvel essai dans un quart d’heure. "), info(say("ComicVine allows about 200 requests an hour. The issue list refreshes every six hours.", "ComicVine limite à environ 200 requêtes par heure ; la liste d’une série est relue toutes les 6 heures."))); return out; }
    if (f.held_until_takeover) { out.textContent = say(`Managed by ${SOURCE[f.held_source]} until it stops.`, `Suivi par ${SOURCE[f.held_source]} jusqu’à son arrêt.`); return out; }
    if (f.state === "library") { out.textContent = say("In the library", "Dans la bibliothèque"); return out; }
    if (f.note === "failed") return out; // The failure reason is displayed beside the state.
    if (f.state === "sent" && f.sent.length) { const s = f.sent[f.sent.length - 1]; out.textContent = say(`Sent ${ago(s.at)}: ${s.name}`, `Envoyé ${ago(s.at)} : ${s.name}`); return out; }
    if (f.targets.length) { out.textContent = say("A release was found. The choice waits until the delay expires.", "Une release a été vue ; le choix se fait après le délai."); return out; }
    out.textContent = say("No releases on the Indexers.", "Aucune release sur les Indexers."); return out;
  };
  function notify(f, message) {
    if (f._k !== "adult") return toast(message);
    if (feedFollow.kind === "adult" && environment.active) {
      const node = toast(message);
      if (node) node.dataset.adultFollow = "";
    }
  }
  const review = (f, t) => {
    const box = el("span", undefined, "follow-review");
    const kind = f._k;
    box.append(
      btn(say("Approve", "Valider"), async () => { await api(`follows/${kind}/${f.id}/validate`, { target: t.target }); notify(f, say(`Sent: ${t.release.name}.`, `Envoyé : ${t.release.name}.`)); await changed(); }, "primary follow-validate"),
      btn(say("Ignore", "Ignorer"), async () => { await api(`follows/${kind}/${f.id}/ignore`, { target: t.target }); notify(f, say(`Release ignored: ${nameOf(f)}. The search continues.`, `Release ignorée : ${nameOf(f)}. La recherche continue.`)); await changed(); }, "follow-ignore"),
    );
    if (f.held_until_takeover) for (const b of box.children) b.disabled = true;
    return box;
  };
  // Fills the three cells of a row of the Suivis table.
  function fillRow(f, { film, stateCell, releaseCell, actions }) {
    const cell = el("div", undefined, "follow-film"), name = el("div"), title = el("strong", nameOf(f));
    title.append(el("span", tagOf(f), "follow-kind"));
    name.append(title, el("div", subOf(f), "muted"));
    cell.append(glyph(f), name); film.append(cell);
    stateCell.append(badge(f));
    if (f._k === "music" && f.missing) stateCell.append(btn(say(`${f.missing} missing album${f.missing > 1 ? "s" : ""}`, `${f.missing} album${f.missing > 1 ? "s" : ""} manquant${f.missing > 1 ? "s" : ""}`), () => missingAlbums(f), "follow-missing"));
    if (f.note === "failed") stateCell.append(el("div", F.failLine(f), "follow-failed"));
    const found = f.targets.filter((t) => t.state === "found");
    if (found.length > 1) for (const t of found) { const row = el("div", undefined, "follow-target-row"); row.append(line(f, t), review(f, t)); releaseCell.append(row); }
    else for (const t of found) { releaseCell.append(line(f, t)); actions.append(review(f, t)); }
    if (!found.length) releaseCell.append(noteOf(f));
  }
  const menuItems = (f) => [
    [say("Edit…", "Modifier…"), () => sheet(f)],
    [say("Search now", "Chercher maintenant"), async () => { await api(`follows/${f._k}/${f.id}/search`, {}); notify(f, say(`Search complete: ${nameOf(f)}.`, `Recherche faite : ${nameOf(f)}.`)); await changed(); }, !!f.held_until_takeover, f.held_until_takeover ? say(`Starts when ${SOURCE[f.held_source]} stops`, `Démarre quand ${SOURCE[f.held_source]} s’arrête`) : ""],
    [say("Stop following", "Ne plus suivre"), () => stop(f)],
  ];
  async function stop(f) { await api(`follows/${f._k}/${f.id}`, undefined, "DELETE"); notify(f, say(`Stopped following ${nameOf(f)}.`, `Suivi arrêté : ${nameOf(f)}.`)); await changed(); }
  function changed() { document.dispatchEvent(new CustomEvent("follows-changed")); }

  // ---- The kind filter above the list ---------------------------------------------------------------
  const KIND_TABS = () => [["all", say("All", "Tous")], ["films", "Films"], ["series", say("Series", "Séries")], ["music", say("Music", "Musique")], ["books", say("Books", "Livres")], ["comics", "Comics"], ...(adultOn() ? [["adult", "XXX"]] : [])];
  const kindOfRow = (f) => f._k || (F.isSeries(f) ? "series" : "films");
  function kindBar(list, current, pick) {
    const bar = el("div", undefined, "follow-kindbar"); bar.setAttribute("role", "tablist");
    for (const [id, label] of KIND_TABS()) {
      const n = id === "all" ? list.filter(f => kindOfRow(f) !== "adult").length : list.filter((f) => kindOfRow(f) === id).length;
      const b = el("button", label, "follow-kindtab"); b.type = "button"; b.setAttribute("role", "tab"); b.setAttribute("aria-selected", String(current === id)); b.dataset.kind = id;
      if (!failures.has(id) && (id !== "adult" || current === "adult")) b.append(el("span", String(n), "follow-kindcount"));
       b.onclick = () => pick(id); bar.append(b);
    }
    return bar;
  }
  const newButton = kind => btn(say("Follow…", "Suivre…"), () => create(KEYS.includes(kind) ? kind : "music"), "primary follow-new");

  // ---- Fields shared by the sheet and the creation form --------------------------------------------
  const field = (label, tip, input) => { const l = el("label", undefined, "follow-field"); const t = el("span", label); if (tip) t.append(" ", info(tip)); l.append(t, input); return l; };
  const select = (options, value, on) => { const n = el("select"); for (const [v, t] of options) n.append(new Option(t, v)); n.value = value; n.onchange = () => on(n.value); return n; };
  const text = (value, on, placeholder = "") => { const n = el("input"); n.type = "text"; n.value = value || ""; n.placeholder = placeholder; n.oninput = () => on(n.value); return n; };
  const own = (label, tip, value, on) => { const b = el("div", undefined, "follow-field follow-switch"); b.append(switchNode(value, label, tip, on)); return b; };
  const check = (label, tip, value, on) => {
    const l = el("label", undefined, "follow-check"), c = el("input"); c.type = "checkbox"; c.checked = !!value; c.onchange = () => on(c.checked);
    const t = el("span", label); if (tip) t.append(" ", info(tip)); l.append(c, t); return l;
  };
  const TIPS = {
    auto: "Activé : la meilleure release trouvée est envoyée seule, dans les limites journalières. Désactivé : elle attend votre validation dans Suivis.",
    delay: say("Wait before choosing a release. With no delay, the first accepted release is taken.", "Attente avant de choisir, pour laisser arriver de meilleures releases. Aucun : la première release acceptée est prise."),
    library: say("Keep each title in the selected library. Auto sorts by content kind.", "Chaque titre garde sa bibliothèque : il sera rangé dans celle choisie ici. Auto le range selon son type."),
    retry: say("If a client reports an error, verification fails or a download stalls, the follow proposes the next release.", "Un téléchargement qui échoue franchement (erreur du client, vérification ratée, bloqué trop longtemps) est écarté, et le suivi propose la release suivante."),
    keep: say("Auto moves finished downloads from a shared folder into the follow’s library.", "Quand un titre suivi finit de télécharger dans un dossier partagé, Auto le met dans la bibliothèque du suivi."),
    quality: say("Without a preference the first accepted release wins. Lossless prefers FLAC or equivalent, and lossy prefers MP3 or equivalent.", "Sans préférence : la première release acceptée. Lossless : FLAC et équivalents d’abord. Avec perte : MP3 et équivalents d’abord."),
    types: say("Artist follows look for albums by default. Select EPs, singles, live albums or compilations to include them.", "Un artiste suivi ne prend par défaut que les albums, comme le profil de métadonnées par défaut de Lidarr. EP, singles, concerts et compilations sont à cocher."),
    existingArtist: say("Include albums already released when the follow starts.", "Coché : les albums déjà sortis sont repris eux aussi. Décoché : seuls les nouveaux albums le sont."),
    existingBook: say("New books are followed as they appear. Select this to include earlier books.", "Un nouveau livre de cet auteur est proposé dès qu’il paraît ; les livres déjà sortis au moment du suivi sont ignorés. Coché : ils sont repris."),
    existingComic: say("Include previously published issues.", "Coché : les numéros déjà parus sont repris aussi. Décoché : seuls les prochains numéros le sont."),
    formats: say("Try the selected formats in this order.", "Le format préféré passe en premier ; un autre format est pris s’il n’y a que celui-là."),
  };
  const MUSIC_TYPES = ["album", "ep", "single", "live", "compilation", "other"];
  const BOOK_FORMATS = ["EPUB", "PDF", "CBZ", "CBR", "MOBI", "AZW3", "DJVU", "FB2"];
  // « Mise à niveau » is never offered: none of these four kinds has a ReleaseScore to compare.
  const NO_UPGRADE = { music: say("Music has no ReleaseScore for comparing versions.", "Un album n’est pas remplacé par une meilleure version : la musique n’a pas de ReleaseScore."), books: say("Books have no ReleaseScore for comparing versions.", "Un livre n’est pas remplacé par une meilleure version : les livres n’ont pas de ReleaseScore."), comics: say("Comics have no ReleaseScore for comparing versions.", "Un comic n’a pas de ReleaseScore : il n’est pas remplacé par une meilleure version."), adult: say("Adult titles have no ReleaseScore for comparing versions.", "Un titre adulte n’a pas de ReleaseScore : il n’est pas remplacé par une meilleure version.") };
  const note = (label, value, tip) => { const row = el("div", undefined, "follow-field follow-note-line"), t = el("span", label); t.append(" ", info(tip)); row.append(t, el("span", value, "muted")); return row; };


  // Ordered formats: the order of the ticked ones is the preference (field `formats`).
  function formatPicker(d) {
    const box = el("div", undefined, "follow-formats");
    const draw = () => {
      box.replaceChildren();
      const order = [...d.formats, ...BOOK_FORMATS.filter((x) => !d.formats.includes(x))];
      order.forEach((fmt) => {
        const on = d.formats.includes(fmt), li = el("div", undefined, "follow-format" + (on ? " on" : ""));
        const c = el("input"); c.type = "checkbox"; c.checked = on; c.setAttribute("aria-label", fmt);
        c.onchange = () => { d.formats = c.checked ? [...d.formats, fmt] : d.formats.filter((x) => x !== fmt); draw(); };
        li.append(c, el("span", fmt, "follow-format-name"));
        if (on) {
          const rank = el("span", String(d.formats.indexOf(fmt) + 1), "follow-format-rank"), up = el("button", "▲", "follow-format-move"), dn = el("button", "▼", "follow-format-move");
          up.type = dn.type = "button"; up.setAttribute("aria-label", say(`Move ${fmt} up`, `${fmt} : plus haut`)); dn.setAttribute("aria-label", say(`Move ${fmt} down`, `${fmt} : plus bas`));
          const at = d.formats.indexOf(fmt);
          up.disabled = at === 0; dn.disabled = at === d.formats.length - 1;
          up.onclick = () => { [d.formats[at - 1], d.formats[at]] = [d.formats[at], d.formats[at - 1]]; draw(); };
          dn.onclick = () => { [d.formats[at + 1], d.formats[at]] = [d.formats[at], d.formats[at + 1]]; draw(); };
          li.prepend(rank); li.append(up, dn);
        }
        box.append(li);
      });
    };
    draw(); return box;
  }
  const typePicker = (d) => {
    const box = el("div", undefined, "follow-types");
    for (const t of MUSIC_TYPES) {
      const l = el("label", undefined, "follow-type"), c = el("input"); c.type = "checkbox"; c.checked = d.types.includes(t);
      c.onchange = () => { d.types = c.checked ? MUSIC_TYPES.filter((x) => d.types.includes(x) || x === t) : d.types.filter((x) => x !== t); if (!d.types.length) { d.types = [t]; c.checked = true; } };
      l.append(c, el("span", { album: "Album", ep: "EP", single: "Single", live: "Live", compilation: "Compilation", other: say("Other", "Autre") }[t])); box.append(l);
    }
    return box;
  };

  // ---- The albums of a followed artist the library does not have ----
  async function missingAlbums(f) {
    let found = await api(`follows/music/${f.id}/missing`), changedSome = false;
    const dialog = el("dialog", undefined, "follow-dialog follow-dialog-kind follow-albums");
    const head = el("div", undefined, "follow-head"), title = el("div"), h2 = el("h2", say("Missing albums", "Albums manquants")), sub = el("p", "", "follow-sub");
    h2.append(" ", info(say("The artist’s albums on MusicBrainz that your library does not have, of the types chosen in Edit…. The list is read again every week. Follow makes this follow look for the album as it does for a new one: the release found waits for your approval, or is sent within your daily limits when Download automatically is on.",
      "Les albums de l’artiste sur MusicBrainz que votre bibliothèque n’a pas, parmi les types choisis dans Modifier…. La liste est relue chaque semaine. Suivre : ce suivi cherche l’album comme il le fait pour une nouveauté ; la release trouvée attend votre validation, ou part dans vos limites journalières si « Télécharger automatiquement » est actif.")));
    title.append(h2, sub); head.append(glyph({ ...f, _k: "music" }), title);
    const list = el("div", undefined, "follow-album-list"), actions = el("div", undefined, "follow-actions");
    const want = async (groups, on) => { found = await api(`follows/music/${f.id}/want`, { groups, on }); changedSome = true; draw(); };
    const draw = () => {
      const left = found.albums.filter((a) => !a.wanted && !a.sent);
      sub.textContent = `${f.artist} · ${say(`${found.owned} in the library, ${left.length} missing`, `${found.owned} dans la bibliothèque, ${left.length} manquant${left.length > 1 ? "s" : ""}`)}`;
      list.replaceChildren(...found.albums.map((a) => {
        const row = el("div", undefined, "follow-album"), name = el("div", undefined, "follow-album-name");
        name.append(el("strong", a.title), el("span", a.release ? `${[a.release.indexer, a.release.format].filter(Boolean).join(" · ")} · ${sz(a.release.size)} · ${say(`${a.release.seeders} seeders`, `${a.release.seeders} sources`)}` : say("Not on the Indexers yet", "Pas encore sur les Indexers"), a.release ? "follow-album-has" : "muted"));
        const act = btn(a.sent ? say("Sent", "Envoyé") : a.wanted ? say("Followed", "Suivi") : say("Follow", "Suivre"), () => want([a.group], !a.wanted), a.wanted ? "on" : "");
        act.disabled = a.sent; act.setAttribute("aria-pressed", String(a.wanted)); act.setAttribute("aria-label", `${act.textContent} · ${a.title}`);
        row.append(el("span", a.year, "muted follow-album-year"), name, act); return row;
      }));
      const every = btn(say(`Follow all ${left.length}`, `Suivre les ${left.length}`), () => want(left.map((a) => a.group), true), "primary");
      actions.replaceChildren(...(left.length > 1 ? [every] : []), btn(say("Close", "Fermer"), () => dialog.close()));
    };
    draw(); dialog.append(head, list, actions);
    dialog.addEventListener("close", async () => { dialog.remove(); if (changedSome) await changed(); });
    document.body.append(dialog); dialog.showModal();
  }

  // ---- Modifier… ---------------------------------------------------------------------------------------
  const HEAD = { music: (f) => (f.kind === "album" ? say("Album follow", "Suivi de l’album") : say("Artist follow", "Suivi de l’artiste")), books: (f) => (f.kind === "author" ? say("Author follow", "Suivi de l’auteur") : say("Book follow", "Suivi du livre")), comics: () => say("Comic series follow", "Suivi de la série de comics"), adult: () => say("Title follow", "Suivi du titre") };
  const KIND_INFO = {
    music: say("An artist follow looks for new albums. An album follow matches its MusicBrainz release group. Albums already in the library are skipped. With automatic downloading off, releases wait for approval.", "Un artiste suivi prend chaque nouvel album trouvé sur un Tracker ou un Indexeur ; un album suivi prend la première version qui correspond à son groupe de sorties MusicBrainz. Un album que la bibliothèque a déjà n’est pas repris. Sans « Télécharger automatiquement », la version attend votre validation."),
    books: say("Book and author follows look for the preferred format. With automatic downloading off, releases wait for approval.", "Un livre ou un auteur suivi prend la première release trouvée dans le format préféré. Sans « Télécharger automatiquement », elle attend votre validation."),
    comics: say("Comic series follows use ComicVine’s issue list. With automatic downloading off, releases wait for approval.", "Une série suivie prend chaque numéro paru, lu dans la liste de ComicVine. Sans « Télécharger automatiquement », il attend votre validation."),
    adult: say("An adult follow looks for verified releases. A title-only match always needs approval.", "Un titre suivi prend la première release vérifiée trouvée. Une release dont seul le nom ressemble au titre attend toujours votre validation."),
  };
  function sheet(f) {
    const k = f._k, o = cache[k].options;
    const d = { library: f.library, auto: f.auto, delay: f.delay, retry: f.retry, keep_library: f.keep_library };
    if (k === "music") { d.quality = f.quality; d.types = [...f.types]; }
    if (k === "books") d.formats = [...f.formats];
    const dialog = el("dialog", undefined, "follow-dialog follow-dialog-series follow-dialog-kind");
    dialog.toggleAttribute("data-adult-follow", k === "adult");
    const head = el("div", undefined, "follow-head"), title = el("div"), h2 = el("h2", HEAD[k](f)); h2.append(" ", info(KIND_INFO[k]));
    title.append(h2, el("p", `${nameOf(f)} · ${subOf(f) || tagOf(f)}`, "follow-sub")); head.append(glyph(f), title); dialog.append(head);
    if (k === "music" && f.kind === "artist") dialog.append(field(say("Album types", "Types d’albums"), TIPS.types, typePicker(d)));
    if (k === "music") dialog.append(field(say("Quality", "Qualité"), TIPS.quality, select([["", say("No preference", "Sans préférence")], ["lossless", "Lossless (FLAC…)"], ["lossy", say("Lossy (MP3…)", "Avec perte (MP3…)")]], d.quality, (v) => (d.quality = v))));
    if (k === "books") dialog.append(field(say("Preferred format", "Format préféré"), TIPS.formats, formatPicker(d)));
    dialog.append(el("div", undefined, "follow-sheet-rule"),
      field(say("Library", "Bibliothèque"), TIPS.library, select(o.libraries.map((l) => [l.id, F.libraryName(l.id, o)]), d.library, (v) => (d.library = v))),
      own(say("Download automatically", "Télécharger automatiquement"), TIPS.auto, d.auto, (v) => (d.auto = v)),
      field(say("Delay before choosing", "Délai avant de choisir"), TIPS.delay, select(o.delays.map((m) => [String(m), m === 0 ? say("None", "Aucun") : m < 1440 ? `${m / 60} h` : say(`${m / 1440} d`, `${m / 1440} j`)]), String(d.delay), (v) => (d.delay = Number(v)))),
      el("div", undefined, "follow-sheet-rule"),
      own(say("Each title keeps its library", "Chaque titre garde sa bibliothèque"), TIPS.keep, d.keep_library, (v) => (d.keep_library = v)),
      own(say("Try another release", "Essayer une autre release"), TIPS.retry, d.retry, (v) => (d.retry = v)),
      note(say("Upgrade", "Mise à niveau"), say("No upgrades", "Pas de mise à niveau"), NO_UPGRADE[k]),
      note(say("Usenet releases", "Releases Usenet"), "Newznab", say(
        "An enabled SABnzbd or NZBGet client can receive a matching release from a configured Newznab Indexer.",
        "Un client SABnzbd ou NZBGet activé peut recevoir une release correspondante depuis un indexeur Newznab configuré."
      )));
    const actions = el("div", undefined, "follow-actions");
    actions.append(
      btn(say("Save", "Enregistrer"), async () => { await api(`follows/${k}/${f.id}`, d, "PATCH"); notify(f, say(`Saved follow: ${nameOf(f)}.`, `Suivi enregistré : ${nameOf(f)}.`)); dialog.close(); await changed(); }, "primary"),
      btn(say("Cancel", "Annuler"), () => dialog.close()),
      btn(say("Stop following", "Ne plus suivre"), async () => { await stop(f); dialog.close(); }, "follow-stop"));
    dialog.append(actions);
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog); dialog.showModal(); return dialog;
  }

  // ---- Suivre… : the creation form ----------------------------------------------------------------------
  const TITLES = { music: say("an artist or album", "un artiste ou un album"), books: say("a book or author", "un livre ou un auteur"), comics: say("a comic series", "une série de comics"), adult: say("an adult title", "un titre adulte") };
  function create(kind = "music") {
    const d = {
      kind, what: kind === "books" ? "book" : "artist", q: "", picked: null,
      auto: !!cache[kind]?.settings?.auto, existing: false, quality: "", types: ["album"],
      formats: ["EPUB", "PDF"], book: "", comicvine: "", title: "", stash: "", tpdb: "", studio: ""
    };
    const dialog = el("dialog", undefined, "follow-dialog follow-dialog-series follow-dialog-kind follow-create");
    const draw = () => {
      dialog.toggleAttribute("data-adult-follow", d.kind === "adult");
      dialog.replaceChildren();
      const head = el("div", undefined, "follow-head"), title = el("div"), h2 = el("h2", say("Follow", "Suivre")); h2.append(" ", info(say("A follow looks for a title across Indexers and waits for approval or sends the best verified release automatically. Follow films and series from Media and other titles here.", "Un suivi garde un titre à l’œil sur tous les Indexers et attend votre validation, ou envoie seul la meilleure release vérifiée. Les films et les séries se suivent depuis Médias ; les autres se suivent ici.")));
      title.append(h2, el("p", say(`Choose ${TITLES[d.kind]}.`, `Choisissez ${TITLES[d.kind]}.`), "follow-sub")); head.append(title); dialog.append(head);
      const tabs = el("div", undefined, "follow-kindbar follow-create-kinds"); tabs.setAttribute("role", "tablist");
      for (const key of KEYS.filter((x) => x !== "adult" || adultOn())) {
        const b = el("button", META[key].tab, "follow-kindtab"); b.type = "button"; b.setAttribute("role", "tab"); b.setAttribute("aria-selected", String(d.kind === key)); b.dataset.kind = key;
        b.onclick = () => { d.kind = key; d.what = key === "books" ? "book" : "artist"; d.q = ""; d.picked = null; d.book = ""; d.title = ""; d.existing = false; draw(); }; tabs.append(b);
      }
      dialog.append(tabs);
      if (d.kind === "music") drawMusic(); else if (d.kind === "books") drawBooks(); else if (d.kind === "comics") drawComics(); else drawAdult();
      dialog.append(own(say("Download automatically", "Télécharger automatiquement"), TIPS.auto, d.auto, (v) => (d.auto = v)));
      const actions = el("div", undefined, "follow-actions"), go = btn(say("Follow", "Suivre"), () => submit(), "primary follow-go");
      actions.append(go, btn(say("Cancel", "Annuler"), () => dialog.close()));
      dialog.append(actions);
      go.disabled = !ready();
    };
    function ready() {
      if (d.kind === "books") return !!(d.picked || d.book.trim());
      if (d.kind === "music") return !!d.picked;
      if (d.kind === "comics") return !!d.comicvine.trim();
      return !!(d.stash.trim() || d.tpdb.trim());
    }
    const refresh = () => { const g = dialog.querySelector(".follow-go"); if (g) g.disabled = !ready(); };
    const submit = async () => {
      const k = d.kind; let body = { auto: d.auto };
      if (k === "music") body = { ...body, [d.what === "artist" ? "artist_mbid" : "group_mbid"]: d.picked.mbid, quality: d.quality, ...(d.what === "artist" ? { types: d.types, existing: d.existing } : {}) };
      if (k === "books") body = { ...body, ...(d.picked?.ref || { isbn: d.book.trim() }), formats: d.formats, existing: d.existing };
      if (k === "comics") body = { ...body, comicvine: d.comicvine, title: d.title, existing: d.existing };
      if (k === "adult") body = { ...body, stash: d.stash, tpdb: d.tpdb, title: d.title, studio: d.studio };
      await api(`follows/${k}`, body); toast(say("Follow created.", "Suivi créé.")); dialog.close(); await changed();
    };
    function namePicker(source, choices, placeholder) {
      const tabs = el("div", undefined, "follow-seg");
      for (const [value, label] of choices) {
        const tab = btn(label, () => {
          d.what = value; d.q = ""; d.picked = null; d.book = ""; draw();
        }, "follow-segbtn");
        tab.setAttribute("aria-pressed", String(value === d.what)); tabs.append(tab);
      }
      const label = source === "music" ? say("Search MusicBrainz", "Chercher sur MusicBrainz") : say("Search the offline Open Library catalogue", "Chercher dans le catalogue Open Library hors ligne");
      dialog.append(field(label, undefined, tabs));
      const list = el("div", undefined, "follow-results"); list.setAttribute("aria-live", "polite");
      let timer, revision = 0;
      const q = text(d.q, value => {
        d.q = value; d.picked = null; d.book = ""; refresh();
        const isbn = dialog.querySelector(".follow-isbn"); if (isbn) isbn.value = "";
        list.replaceChildren(); clearTimeout(timer);
        const id = ++revision;
        if (value.trim().length >= 2) timer = setTimeout(() => lookup(value, id), 300);
      }, placeholder);
      q.setAttribute("aria-label", placeholder); q.className = "follow-wide"; dialog.append(q, list);
      async function lookup(value, id) {
        if (!dialog.contains(q)) return;
        try {
          const { results } = await api(`follows/${source}-search?${new URLSearchParams({ q: value, type: d.what })}`);
          if (id !== revision || !dialog.contains(q) || !dialog.open) return;
          if (!results.length) list.append(el("p", say("No matching name.", "Aucun nom correspondant."), "muted"));
          for (const result of results) {
            const b = el("button", undefined, "follow-result"); b.type = "button"; b.setAttribute("aria-pressed", "false");
            const name = el("span"); name.append(el("strong", result.name), el("small", [result.artist, result.detail].filter(Boolean).join(" · ")));
            const tick = el("span", "", "follow-result-tick");
            b.append(el("span", source === "music" ? "♪" : "❡", "follow-result-glyph"), name, tick);
            b.onclick = () => {
              for (const other of list.querySelectorAll("button")) { other.setAttribute("aria-pressed", "false"); other.lastChild.textContent = ""; }
              const isbn = dialog.querySelector(".follow-isbn"); if (isbn) isbn.value = "";
              d.picked = result; d.book = ""; b.setAttribute("aria-pressed", "true"); tick.textContent = "✓"; refresh();
            };
            list.append(b);
          }
        } catch (error) {
          if (id === revision && dialog.contains(q)) list.textContent = error.message;
        }
      }
    }
    function drawMusic() {
      namePicker("music", [["artist", say("Artist", "Artiste")], ["album", "Album"]], d.what === "artist" ? say("Artist name", "Nom de l’artiste") : say("Album title", "Titre de l’album"));
      if (d.what === "artist") dialog.append(field(say("Album types", "Types d’albums"), TIPS.types, typePicker(d)), check(say("Include existing albums", "Les albums déjà sortis"), TIPS.existingArtist, d.existing, v => d.existing = v));
      dialog.append(field(say("Quality", "Qualité"), TIPS.quality, select([["", say("No preference", "Sans préférence")], ["lossless", "Lossless (FLAC…)"], ["lossy", say("Lossy (MP3…)", "Avec perte (MP3…)")]], d.quality, v => d.quality = v)));
    }
    function drawBooks() {
      namePicker("book", [["book", say("Book", "Livre")], ["author", say("Author", "Auteur")]], d.what === "book" ? say("Book title", "Titre du livre") : say("Author name", "Nom de l’auteur"));
      if (d.what === "book") {
        const advanced = el("details");
        const isbn = text(d.book, value => {
          d.book = value; d.picked = null; refresh();
          dialog.querySelectorAll(".follow-result").forEach(b => { b.setAttribute("aria-pressed", "false"); b.lastChild.textContent = ""; });
        }, "9782070612758");
        isbn.className = "follow-wide follow-isbn";
        advanced.append(el("summary", say("Advanced", "Avancé")), field("ISBN", undefined, isbn)); dialog.append(advanced);
      } else {
        dialog.append(check(say("Include published books", "Livres déjà parus"), TIPS.existingBook, d.existing, v => d.existing = v));
      }
      dialog.append(field(say("Preferred format", "Format préféré"), TIPS.formats, formatPicker(d)));
    }
    function drawComics() {
      const i = text(d.comicvine, (v) => { d.comicvine = v; refresh(); }, say("4050-49864 or ComicVine URL", "4050-49864 ou adresse ComicVine")); i.className = "follow-wide";
      const t = text(d.title, (v) => { d.title = v; refresh(); }, say("If ComicVine is unavailable", "Seulement si ComicVine ne répond pas")); t.className = "follow-wide";
      dialog.append(field(say("ComicVine series (4050-123 or URL)", "Série ComicVine (identifiant 4050-123 ou adresse)"), undefined, i), field(say("Title", "Titre"), say("If ComicVine is unavailable, supply the title now. The issue list is retrieved on the next successful lookup.", "Si ComicVine ne répond pas, la série est suivie par son titre et ses numéros déjà parus sont lus au premier succès."), t),
        check(say("Include published issues", "Reprendre aussi les numéros déjà parus"), TIPS.existingComic, d.existing, (v) => (d.existing = v)));
    }
    function drawAdult() {
      const a = text(d.stash, (v) => { d.stash = v; refresh(); }, say("StashDB UUID or URL", "UUID ou adresse StashDB")); a.className = "follow-wide";
      const b = text(d.tpdb, (v) => { d.tpdb = v; refresh(); }, say("Optional TPDB ID", "Identifiant TPDB (facultatif)")); b.className = "follow-wide";
      dialog.append(field(say("StashDB ID (UUID or URL)", "Identifiant StashDB (UUID ou adresse)"), undefined, a), field(say("TPDB ID", "Identifiant TPDB"), say("You can supply both IDs. Enter the title and studio if the services are unavailable.", "Les deux peuvent être donnés. Si StashDB et TPDB ne répondent pas, le titre et le studio les remplacent."), b),
        field(say("Title", "Titre"), undefined, text(d.title, v => d.title = v)), field("Studio", undefined, text(d.studio, v => d.studio = v)));
    }
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog); draw(); dialog.showModal();
    return dialog;
  }

  return { refresh: load, loadErrors, stateOf, all, isKind, kindOfRow, kindBar, newButton, fillRow, menuItems, adultOn, create, sheet, nameOf };
}
