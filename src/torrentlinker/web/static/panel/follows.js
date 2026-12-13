"use strict";
/* The Owner's film follows (#245, #246, #247; ADR-0034), shared by Médias (the Suivre switch and the
   "Sur TMDb" row) and the RSS page (the Suivis tab). Each host defines say(), api() and TLInfo/TLToast. */
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
  const info = (text) => { const h = document.createElement("span"); h.innerHTML = TLInfo.html(text, say("More info", "Plus d’infos")); return h.firstChild; };
  const btn = (text, fn, cls) => { const b = el("button", text, cls); b.type = "button"; b.onclick = () => (typeof guard === "function" ? guard(fn, b) : fn()); return b; };
  const GB = 1e9;
  const size = (n) => `${(n / GB).toFixed(1).replace(".", say(".", ","))} ${say("GB", "Go")}`;
  const toast = (t) => TLToast.show(t, "ok");
  const ago = (ts) => {
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 3600) { const n = Math.max(1, Math.round(s / 60)); return say(`${n} min ago`, `il y a ${n} min`); }
    if (s < 86400) { const n = Math.round(s / 3600); return say(`${n} h ago`, `il y a ${n} h`); }
    const n = Math.round(s / 86400);
    return say(`${n} d ago`, `il y a ${n} j`);
  };
  const dateText = (iso) => new Date(iso + "T12:00:00").toLocaleDateString(say("en-GB", "fr-FR"), { day: "numeric", month: "long", year: "numeric" });
  const STATES = () => ({
    waiting: [say("Waiting", "En attente"), "wait"],
    found: [say("Found – to review", "Trouvé – à valider"), "found"],
    sent: [say("Sent", "Envoyé"), "sent"],
    library: [say("In the library", "Dans la bibliothèque"), "lib"],
  });
  // A film, series or music title imported from Radarr, Sonarr or Lidarr stays inactive until it stops (#256, #259).
  const heldText = (f) => say(`Starts when ${titleCase(f.held_source)} stops`, `Démarre quand ${titleCase(f.held_source)} s’arrête`);
  const titleCase = (name) => name ? name[0].toUpperCase() + name.slice(1) : "";
  const badge = (f, cls = "") => {
    if (f.held_until_takeover) return el("span", heldText(f), `follow-state wait ${cls}`);
    if (isSeries(f)) { const [t, k] = STATES()[seriesState(f)]; return el("span", t, `follow-state ${k} ${cls}`); }
    const [t, k] = STATES()[f.state]; return el("span", t, `follow-state ${k} ${cls}`);
  };
  const score = (r) => {
    const s = el("span", r.score === null || r.score === undefined ? "?" : String(r.score), `media-score score-${r.color || "grey"} follow-score`);
    s.title = "ReleaseScore"; return s;
  };
  const TEXT = () => ({
    follow: say("A follow keeps this film in sight on every Indexer (the c411 Catalogue, RSS, paced searches of the other Indexers), even before it is out or available anywhere.", "Un suivi garde ce film à l’œil sur tous les Indexers (Catalogue c411, RSS, recherches espacées des autres Indexers), même s’il n’est pas encore sorti ni disponible nulle part."),
    library: say("Each title keeps its library: the film is ranged into the one chosen here. Auto ranges it by its kind.", "Chaque titre garde sa bibliothèque : le film sera rangé dans celle choisie ici. Auto le range selon son type."),
    auto: say("On: the best verified release found is sent on its own, within the daily limits. Off: it waits for your approval in Suivis.", "Activé : la meilleure release vérifiée trouvée est envoyée seule, dans les limites journalières. Désactivé : elle attend votre validation dans Suivis."),
    delay: say("Wait before choosing, to let better releases arrive. None: the first accepted release is taken.", "Attente avant de choisir, pour laisser arriver de meilleures releases. Aucun : la première release acceptée est prise."),
    profile: say("The rules that choose the release come from this ReleaseScore profile.", "Les règles de choix de la release viennent de ce profil ReleaseScore."),
  });
  // the three switches (#247, #250, #251) and the upgrade cutoff.
  const SW = () => ({
    keep: [say("Each title keeps its library", "Chaque titre garde sa bibliothèque"), say("When a followed title finishes downloading in a shared Download Folder, Auto puts it in the follow’s library.", "Quand un titre suivi finit de télécharger dans un dossier de téléchargement partagé, Auto le range dans la bibliothèque du suivi.")],
    upgrade: [say("Upgrade automatically", "Mise à niveau automatique"), say("When a Catalogue release beats the film’s file and the cutoff is not met yet, Better versions replaces the file by itself. The old release keeps seeding.", "Quand une release du Catalogue bat le fichier du film et que le seuil n’est pas atteint, Meilleures versions remplace le fichier toute seule. L’ancienne release reste en partage.")],
    cutoff: [say("Cutoff", "Seuil"), say("A ReleaseScore score. Once the film’s file reaches it, it is no longer replaced.", "Un score ReleaseScore. Dès que le fichier du film l’atteint, il n’est plus remplacé.")],
    retry: [say("Try another release", "Essayer une autre release"), say("A download with no progress for the chosen delay counts as failed. A release holding an executable (exe, lnk, scr, bat, cmd, com, pif, msi, vbs, js) beside the media is dangerous: it is removed from the client without its data, blocked for every follow, and the next one is proposed. An uncertain send still waits for your review.", "Un téléchargement sans progression depuis le délai choisi est considéré comme échoué. Une release qui contient un fichier exécutable (exe, lnk, scr, bat, cmd, com, pif, msi, vbs, js) à côté du média est dangereuse : elle est retirée du client sans ses données, bloquée pour tous les suivis, et la suivante est proposée. Un envoi incertain attend toujours votre revue.")],
    stall: [say("No progress for", "Sans progrès depuis"), say("A download that has not moved for this many hours (1 to 720) counts as failed. A setting common to every follow, saved at once.", "Un téléchargement qui n’avance plus depuis ce nombre d’heures (1 à 720) est considéré comme échoué. Réglage commun à tous les suivis, enregistré tout de suite.")],
  });
  // Proposé (#253-#255): the three switches of a series follow.
  const SERIES_SW = () => ({
    newSeasons: [say("Follow new seasons", "Suivre les nouvelles saisons"), say("A season that comes out after this follow was made is followed too. Off: only the ticked seasons.", "Une saison qui sort après la création du suivi est suivie aussi. Désactivé : seulement les saisons cochées.")],
    specials: [say("Specials (season 0)", "Épisodes spéciaux (saison 0)"), say("Takes the specials of the series, the episodes of season 0. Off by default: they are rarely wanted.", "Prend les épisodes spéciaux de la série, ceux de la saison 0. Désactivé par défaut : ils sont rarement voulus.")],
    episodes: [say("Episodes as they air", "Épisodes à la diffusion"), say("Takes each episode as it appears instead of waiting for the season pack. A season that already has an episode never takes a pack later, except as an upgrade.", "Prend chaque épisode dès qu’il paraît au lieu d’attendre le pack de la saison. Une saison qui a déjà un épisode ne prend plus de pack ensuite, sauf en mise à niveau.")],
    seasons: [say("Seasons", "Saisons"), say("Tick the seasons this follow takes. A season already in the library, or already sent, is not taken again.", "Cochez les saisons que ce suivi prend. Une saison déjà dans la médiathèque, ou déjà envoyée, n’est pas reprise.")],
  });
  const SEASON_STATES = () => ({
    library: [say("In the library", "Dans la médiathèque"), "lib", "✓"],
    sent: [say("Sent", "Envoyée"), "sent", say("sent", "envoyé")],
    found: [say("To review", "À valider"), "found", say("to review", "à valider")],
    waiting: [say("Waiting", "En attente"), "wait", say("waiting", "en attente")],
    none: [say("Waiting", "En attente"), "wait", say("waiting", "en attente")],
  });
  const seasonKey = (st) => (!st.followed ? "off" : st.state);
  const seasonsShown = (f) => f.season_states.filter((st) => st.season > 0 || st.followed);
  // The state of a series follow as a whole, for its badge and the Suivis filters.
  const seriesState = (f) => {
    if (f.held_until_takeover) return "waiting";
    if (f.targets.some((t) => t.state === "found")) return "found";
    const followed = f.season_states.filter((st) => st.followed);
    if (followed.length && followed.every((st) => st.state === "library")) return "library";
    if (followed.some((st) => st.state === "sent")) return "sent";
    return "waiting";
  };
  const chip = (st) => {
    const [full, tone, short] = SEASON_STATES()[st.state] || SEASON_STATES().none;
    const off = !st.followed, label = off ? say("not followed", "non suivie") : short;
    const c = el("span", off ? `S${st.season} ${label}` : st.state === "library" ? `S${st.season} ✓` : `S${st.season} ${label}`, `follow-chip ${off ? "off" : tone}`);
    c.title = off ? say(`Season ${st.season}: not followed`, `Saison ${st.season} : non suivie`) : say(`Season ${st.season}: ${full}`, `Saison ${st.season} : ${full}`);
    return c;
  };
  const seasonChips = (f) => { const box = el("div", undefined, "follow-chips"); for (const st of seasonsShown(f)) box.append(chip(st)); return box; };
  const cutoffInput = (get, on) => { const i = el("input"); i.type = "number"; i.min = 0; i.max = 100; i.value = get(); i.setAttribute("aria-label", SW().cutoff[0]); i.className = "follow-cutoff"; i.onchange = () => on(Number(i.value)); return i; };
  const GLOBAL_TIP = () => ({
    auto: say("Starting value of new follows; each one can change it. Off: a release found waits for your approval.", "Valeur de départ des nouveaux suivis ; chacun peut la changer. Désactivé : une release trouvée attend votre validation."),
    limits: say("Daily caps on everything follows send on their own. Beyond them the release waits for your approval. The disk reserve always applies.", "Plafonds journaliers de tous les envois automatiques des suivis. Au-delà, la release attend votre validation. La réserve disque s’applique toujours."),
  });
  const delayLabel = (m) => (m === 0 ? say("None", "Aucun") : m < 1440 ? `${m / 60} h` : say(`${m / 1440} d`, `${m / 1440} j`));

  let cache = null, scache = null;
  // Proposé (#253-#255): the Owner's series follows come from their own route and are read beside the films'.
  const load = async () => { const [films, series] = await Promise.all([api("follows"), api("follows/series")]); scache = series; return (cache = films); };
  const seriesList = () => scache?.follows || [];
  const seriesByTmdb = (tmdb) => seriesList().find((f) => f.tmdb === String(tmdb));
  const isSeries = (f) => Array.isArray(f.season_states);
  const route = (f) => (isSeries(f) ? `follows/series/${f.id}` : `follows/${f.id}`);
  const list = () => cache?.follows || [];
  const byTmdb = (tmdb) => list().find((f) => f.tmdb === String(tmdb));
  const libraryName = (id, options = cache?.options) => (id === "auto" ? say("Auto", "Auto") : options?.libraries.find((l) => l.id === id)?.label || id);
  const posterNode = (f, cls = "") => {
    const base = typeof environment !== "undefined" ? environment.app_base : "";
    if (!f.poster || !base) return el("span", undefined, `follow-poster ${cls}`);
    const img = el("img", undefined, `follow-poster ${cls}`); img.alt = ""; img.loading = "lazy"; img.src = new URL(f.poster, base).href; return img;
  };

  // ---- The follow's sheet (Modifier…) -------------------------------------------------------
  function sheet(f) {
    if (isSeries(f)) return seriesSheet(f);
    const o = cache.options, d = { library: f.library, auto: f.auto, delay: f.delay, profile: f.profile, keep_library: f.keep_library, upgrade: f.upgrade, cutoff: f.cutoff, retry: f.retry };
    const dialog = el("dialog", undefined, "follow-dialog");
    const head = el("div", undefined, "follow-head");
    const title = el("div"); const h2 = el("h2", say("Follow of the film", "Suivi du film")); h2.append(" ", info(TEXT().follow));
    const when = f.release_date && f.release_date > new Date().toISOString().slice(0, 10) ? say(` · out on ${dateText(f.release_date)}`, ` · sortie le ${dateText(f.release_date)}`) : "";
    title.append(h2, el("p", `${f.title} (${f.year})${when}`, "follow-sub"));
    head.append(posterNode(f), title); dialog.append(head);
    const field = (label, tip, input) => { const l = el("label", undefined, "follow-field"); const t = el("span", label); t.append(" ", info(tip)); l.append(t, input); return l; };
    const select = (options, value, on) => { const n = el("select"); for (const [v, t] of options) n.append(new Option(t, v)); n.value = value; n.onchange = () => on(n.value); return n; };
    dialog.append(
      field(say("Library", "Bibliothèque"), TEXT().library, select(o.libraries.map((l) => [l.id, libraryName(l.id)]), d.library, (v) => (d.library = v))),
      (() => { const box = el("div", undefined, "follow-field follow-switch"); box.append(switchNode(d.auto, say("Download automatically", "Télécharger automatiquement"), TEXT().auto, (v) => (d.auto = v))); return box; })(),
      field(say("Delay before choosing", "Délai avant de choisir"), TEXT().delay, select(o.delays.map((m) => [String(m), delayLabel(m)]), String(d.delay), (v) => (d.delay = Number(v)))),
      field(say("ReleaseScore profile", "Profil ReleaseScore"), TEXT().profile, select([["", say(`Active profile (${o.profiles.active})`, `Profil actif (${o.profiles.active})`)], ...o.profiles.names.map((p) => [p, p])], d.profile, (v) => (d.profile = v))),
    );
    // the three switches of this follow (they start from the defaults).
    const own = (label, tip, key) => { const box = el("div", undefined, "follow-field follow-switch"); box.append(switchNode(d[key], label, tip, (v) => { d[key] = v; if (key === "upgrade") cutoffRow.hidden = !v; })); return box; };
    const cutoffRow = el("label", undefined, "follow-field follow-cutoff-row"); cutoffRow.hidden = !d.upgrade;
    { const t = el("span", SW().cutoff[0] + " ReleaseScore"); t.append(" ", info(SW().cutoff[1])); cutoffRow.append(t, cutoffInput(() => d.cutoff, (v) => (d.cutoff = v))); }
    dialog.append(el("div", undefined, "follow-sheet-rule"), own(SW().keep[0], SW().keep[1], "keep_library"), own(SW().upgrade[0], SW().upgrade[1], "upgrade"), cutoffRow, own(SW().retry[0], SW().retry[1], "retry"), stallRow());
    const actions = el("div", undefined, "follow-actions");
    actions.append(
      btn(say("Save", "Enregistrer"), async () => { await api(`follows/${f.id}`, d, "PATCH"); toast(say(`Follow saved: ${f.title}.`, `Suivi enregistré : ${f.title}.`)); dialog.close(); await changed(); }, "primary"),
      btn(say("Cancel", "Annuler"), () => dialog.close()),
      btn(say("Stop following", "Ne plus suivre"), async () => { await stop(f); dialog.close(); }, "follow-stop"),
    );
    dialog.append(actions);
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog); dialog.showModal();
    return dialog;
  }
  async function stop(f) { await api(route(f), undefined, "DELETE"); toast(say(`Follow stopped: ${f.title}.`, `Suivi arrêté : ${f.title}.`)); await changed(); }
  async function changed() { await load(); document.dispatchEvent(new CustomEvent("follows-changed")); }

  function switchNode(on, label, tip, onChange) {
    const t = el("div", undefined, "media-replace-toggle follow-toggle");
    t.setAttribute("role", "switch"); t.tabIndex = 0; t.setAttribute("aria-checked", String(!!on));
    const text = el("span"); text.append(label, " ", info(tip));
    t.append(el("span", undefined, "media-replace-switch"), text);
    const flip = async () => {
      const v = t.getAttribute("aria-checked") !== "true";
      t.setAttribute("aria-checked", String(v));
      try { await onChange(v); } catch (error) { t.setAttribute("aria-checked", String(!v)); TLToast.error?.(error); }
    };
    t.addEventListener("click", (e) => { if (e.target.closest(".info")) return; flip(); });
    t.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && e.target === t) { e.preventDefault(); flip(); } });
    return t;
  }

  // ---- Proposé (#253-#255): the sheet of a series follow (Modifier…) -------------------------------
  function seriesSheet(f) {
    const o = cache.options;
    const d = { seasons: [...f.seasons], new_seasons: f.new_seasons, specials: f.specials, episodes: f.episodes, library: f.library, auto: f.auto, delay: f.delay, profile: f.profile, keep_library: f.keep_library, upgrade: f.upgrade, cutoff: f.cutoff, retry: f.retry };
    const dialog = el("dialog", undefined, "follow-dialog follow-dialog-series");
    const head = el("div", undefined, "follow-head");
    const title = el("div"); const h2 = el("h2", say("Follow of the series", "Suivi de la série")); h2.append(" ", info(say("A follow keeps this series complete: it takes the seasons ticked here, and the new ones when the switch is on, from every Indexer.", "Un suivi garde cette série complète : il prend les saisons cochées ici, et les nouvelles si l’interrupteur est actif, sur tous les Indexers.")));
    const airing = f.status && !/ended|canceled/i.test(f.status) ? say(" · airing", " · en cours") : f.status ? say(" · ended", " · terminée") : "";
    title.append(h2, el("p", `${f.title} (${f.year})${airing}`, "follow-sub"));
    head.append(posterNode(f), title); dialog.append(head);
    // the seasons, each with its state
    const box = el("div", undefined, "follow-seasons");
    const lab = el("div", undefined, "follow-seasons-title"); lab.append(el("span", SERIES_SW().seasons[0]), " ", info(SERIES_SW().seasons[1])); box.append(lab);
    const known = f.season_states.filter((st) => st.season > 0);
    const list = el("ul", undefined, "follow-season-list");
    for (const st of known) {
      const li = el("li"), l = el("label", undefined, "follow-season"), c = el("input"); c.type = "checkbox"; c.checked = d.seasons.includes(st.season) || (d.new_seasons && st.season > f.baseline);
      c.onchange = () => { d.seasons = c.checked ? [...new Set([...d.seasons, st.season])].sort((a, b) => a - b) : d.seasons.filter((n) => n !== st.season); };
      const [full, tone] = SEASON_STATES()[st.state] || SEASON_STATES().none;
      l.append(c, el("span", say(`Season ${st.season}`, `Saison ${st.season}`), "follow-season-name"));
      li.append(l, el("span", c.checked ? full : say("Not followed", "Non suivie"), `follow-state ${c.checked ? tone : "off"} follow-season-state`));
      c.addEventListener("change", () => { li.lastChild.textContent = c.checked ? full : say("Not followed", "Non suivie"); li.lastChild.className = `follow-state ${c.checked ? tone : "off"} follow-season-state`; });
      list.append(li);
    }
    box.append(list); dialog.append(box);
    const own = (pair, key) => { const b = el("div", undefined, "follow-field follow-switch"); b.append(switchNode(d[key], pair[0], pair[1], (v) => { d[key] = v; })); return b; };
    dialog.append(own(SERIES_SW().newSeasons, "new_seasons"), own(SERIES_SW().specials, "specials"), own(SERIES_SW().episodes, "episodes"));
    const field = (label, tip, input) => { const l = el("label", undefined, "follow-field"); const t = el("span", label); t.append(" ", info(tip)); l.append(t, input); return l; };
    const select = (options, value, on) => { const n = el("select"); for (const [v, t] of options) n.append(new Option(t, v)); n.value = value; n.onchange = () => on(n.value); return n; };
    dialog.append(el("div", undefined, "follow-sheet-rule"),
      field(say("Library", "Bibliothèque"), TEXT().library.replace(/film/, "series"), select(o.libraries.map((l) => [l.id, libraryName(l.id)]), d.library, (v) => (d.library = v))),
      (() => { const b = el("div", undefined, "follow-field follow-switch"); b.append(switchNode(d.auto, say("Download automatically", "Télécharger automatiquement"), TEXT().auto, (v) => (d.auto = v))); return b; })(),
      field(say("Delay before choosing", "Délai avant de choisir"), TEXT().delay, select(o.delays.map((m) => [String(m), delayLabel(m)]), String(d.delay), (v) => (d.delay = Number(v)))),
      field(say("ReleaseScore profile", "Profil ReleaseScore"), TEXT().profile, select([["", say(`Active profile (${o.profiles.active})`, `Profil actif (${o.profiles.active})`)], ...o.profiles.names.map((p) => [p, p])], d.profile, (v) => (d.profile = v))));
    const own2 = (label, tip, key) => { const b = el("div", undefined, "follow-field follow-switch"); b.append(switchNode(d[key], label, tip, (v) => { d[key] = v; if (key === "upgrade") cutoffRow.hidden = !v; })); return b; };
    const cutoffRow = el("label", undefined, "follow-field follow-cutoff-row"); cutoffRow.hidden = !d.upgrade;
    { const t = el("span", SW().cutoff[0] + " ReleaseScore"); t.append(" ", info(SW().cutoff[1])); cutoffRow.append(t, cutoffInput(() => d.cutoff, (v) => (d.cutoff = v))); }
    dialog.append(own2(SW().keep[0], SW().keep[1], "keep_library"), own2(SW().upgrade[0], SW().upgrade[1], "upgrade"), cutoffRow, own2(SW().retry[0], SW().retry[1], "retry"), stallRow());
    const actions = el("div", undefined, "follow-actions");
    actions.append(
      btn(say("Save", "Enregistrer"), async () => { await api(`follows/series/${f.id}`, d, "PATCH"); toast(say(`Follow saved: ${f.title}.`, `Suivi enregistré : ${f.title}.`)); dialog.close(); await changed(); }, "primary"),
      btn(say("Cancel", "Annuler"), () => dialog.close()),
      btn(say("Stop following", "Ne plus suivre"), async () => { await stop(f); dialog.close(); }, "follow-stop"),
    );
    dialog.append(actions);
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog); dialog.showModal();
    return dialog;
  }

  // ---- Proposé: Suivre on the Owner's series panel (Médias, Séries) ---------------------------------
  function seriesActions(s, host) {
    const tmdb = String(s.tmdb || "");
    if (!/^\d{1,9}$/.test(tmdb) || (typeof state !== "undefined" && state.setup?.owner === false)) return;
    const box = el("div", undefined, "media-replace follow-line");
    const tip = () => say(
      `Follows every known season, plus the new ones as they come. Specials off, episodes as they air ${cache?.settings.episodes ? "on" : "off"}, the other settings by default. Edit the details afterwards in RSS > Suivis.`,
      `Suit toutes les saisons connues, et les nouvelles à leur sortie. Épisodes spéciaux désactivés, épisodes à la diffusion ${cache?.settings.episodes ? "activé" : "désactivé"}, autres réglages par défaut. Détails modifiables ensuite dans RSS > Suivis.`);
    const node = switchNode(!!seriesByTmdb(tmdb), say("Follow", "Suivre"), tip(), async (v) => {
      if (v) {
        await api("follows/series", { tmdb, title: s.title, year: String(s.year || ""), client_id: typeof mediaClient === "function" ? mediaClient() : undefined });
        toast(say(`Following: ${s.title}. All the seasons, editable in RSS > Suivis.`, `Suivi : ${s.title}. Toutes les saisons, modifiable dans RSS > Suivis.`));
      } else {
        const f = seriesByTmdb(tmdb);
        if (f) { await api(`follows/series/${f.id}`, undefined, "DELETE"); toast(say(`Follow stopped: ${s.title}.`, `Suivi arrêté : ${s.title}.`)); }
      }
      await changed();
    });
    node.dataset.follow = tmdb;
    box.append(node); host.append(box);
    if (!cache) load().then(() => { node.setAttribute("aria-checked", String(!!seriesByTmdb(tmdb))); }).catch(() => {});
    else node.setAttribute("aria-checked", String(!!seriesByTmdb(tmdb)));
  }

  // ---- Suivre on a film's panel (Médias) -----------------------------------------------------
  function followable(row) {
    const tmdb = String(row.tmdb || row.tmdb_id || "");
    return /^\d{1,9}$/.test(tmdb) && row.kind === "video" && !row.series && !row.episode ? tmdb : "";
  }
  function actions(row, host) {
    const tmdb = followable(row);
    if (!tmdb || (typeof state !== "undefined" && state.setup?.owner === false)) return;
    const box = el("div", undefined, "media-replace follow-line");
    const tip = () => say(
      `Follows this film with your default settings: library Auto, no delay, the active profile, automatic download ${cache?.settings.auto ? "on" : "off"}. Edit the details afterwards in RSS > Suivis.`,
      `Suit ce film avec vos réglages par défaut : bibliothèque Auto, délai aucun, profil actif, téléchargement automatique ${cache?.settings.auto ? "activé" : "désactivé"}. Détails modifiables ensuite dans RSS > Suivis.`);
    const node = switchNode(!!byTmdb(tmdb), say("Follow", "Suivre"), tip(), async (v) => {
      if (v) {
        const made = await api("follows", { tmdb, title: row.title, year: String(row.year || ""), client_id: typeof mediaClient === "function" ? mediaClient() : undefined });
        toast(say(`Following: ${row.title}. Default settings, editable in RSS > Suivis.`, `Suivi : ${row.title}. Réglages par défaut, modifiables dans RSS > Suivis.`));
        void made;
      } else {
        const f = byTmdb(tmdb);
        if (f) { await api(`follows/${f.id}`, undefined, "DELETE"); toast(say(`Follow stopped: ${row.title}.`, `Suivi arrêté : ${row.title}.`)); }
      }
      await changed();
    });
    node.dataset.follow = tmdb;
    box.append(node); host.append(box);
    if (!cache) load().then(() => { node.setAttribute("aria-checked", String(!!byTmdb(tmdb))); }).catch(() => {});
  }

  // ---- The Suivis tab's header (D3 variante B) ------------------------------------------------
  function numberInput(value, on, label, step = 1) { const i = el("input"); i.type = "number"; i.min = 0; i.step = step; i.value = value; i.setAttribute("aria-label", label); i.onchange = () => guard(async () => { await on(Number(i.value)); }, i); return i; }
  const setSettings = async (patch) => { await api("follows/settings", patch, "PUT"); await load(); };
  // the header folds to one line; the state is remembered in this browser.
  const folded = () => { try { return localStorage.getItem("tl-follow-header") === "folded"; } catch { return false; } };
  const fold = (v) => { try { localStorage.setItem("tl-follow-header", v ? "folded" : "open"); } catch { /* not remembered */ } };
  const chevron = (isFolded, bar) => {
    const b = el("button", isFolded ? "▸" : "▾", "follow-fold"); b.type = "button";
    b.setAttribute("aria-expanded", String(!isFolded)); b.title = isFolded ? say("Show the settings", "Afficher les réglages") : say("Fold the settings", "Replier les réglages");
    b.setAttribute("aria-label", b.title);
    b.onclick = () => { fold(!isFolded); bar.replaceWith(globalBar()); };
    return b;
  };
  function globalBar() {
    const o = cache.settings, bar = el("div", undefined, "follow-global");
    if (folded()) {
      bar.classList.add("folded");
      const on = [o.keep_library, o.upgrade, o.retry, o.episodes].filter(Boolean).length;
      bar.append(
        el("span", say(`Auto download: ${o.auto ? "on" : "off"}`, `Téléchargement auto : ${o.auto ? "activé" : "désactivé"}`), "follow-sum-main"),
        el("span", say(`${o.daily_gb} GB · ${o.daily_torrents} torrents a day · reserve ${o.reserve_gb} GB`, `${o.daily_gb} Go · ${o.daily_torrents} torrents/jour · réserve ${o.reserve_gb} Go`), "muted"),
        el("span", say(`New follows: ${on}/4 options`, `Nouveaux suivis : ${on}/4 options`), "muted"),
        chevron(true, bar));
      return bar;
    }
    bar.append(switchNode(o.auto, say("Download automatically", "Télécharger automatiquement"), GLOBAL_TIP().auto, (v) => setSettings({ auto: v })));
    const limits = el("div", undefined, "follow-limits");
    const part = (input) => { const l = el("label"); l.append(input); return l; };
    limits.append(
      el("span", say("Limits per day", "Limites par jour"), "follow-limits-title"),
      part(numberInput(o.daily_gb, (v) => setSettings({ daily_gb: v }), say("GB per day", "Go par jour"))), el("span", say("GB", "Go")),
      part(numberInput(o.daily_torrents, (v) => setSettings({ daily_torrents: v }), say("Torrents per day", "Torrents par jour"))), el("span", say("torrents", "torrents")),
      el("span", say("Disk reserve", "Réserve disque"), "follow-limits-title"),
      part(numberInput(o.reserve_gb, (v) => setSettings({ reserve_gb: v }), say("Disk reserve in GB", "Réserve disque en Go"))), el("span", say("GB", "Go")),
      info(GLOBAL_TIP().limits));
    bar.append(limits);
    bar.firstChild.after(el("span", undefined, "follow-spacer")); bar.firstChild.nextSibling.after(chevron(false, bar));
    {
      // The defaults of the three switches, in their own row.
      const row = el("div", undefined, "follow-defaults");
      const sw = (k, key) => switchNode(o[key], SW()[k][0], SW()[k][1], (v) => setSettings({ [key]: v }));
      const up = el("span", undefined, "follow-upgrade-group");
      const cut = el("label", undefined, "follow-cutoff-label"); cut.append(el("span", say("up to score", "jusqu’au score")), cutoffInput(() => o.upgrade_cutoff, (v) => setSettings({ upgrade_cutoff: v })));
      up.append(sw("upgrade", "upgrade"), cut);
      const eps = switchNode(o.episodes, SERIES_SW().episodes[0], SERIES_SW().episodes[1], (v) => setSettings({ episodes: v })); // Proposé: the default of new series follows
      eps.classList.add("follow-proposed");
      const retryGroup = el("span", undefined, "follow-upgrade-group"); retryGroup.append(sw("retry", "retry"), stallField(() => o.stall_hours ?? 72, (v) => setSettings({ stall_hours: v })));
      row.append(el("span", say("For new follows", "Pour les nouveaux suivis"), "follow-limits-title"), sw("keep", "keep_library"), up, retryGroup, eps);
      bar.append(row);
    }
    return bar;
  }

  // ---- A follow in the list -----------------------------------------------------------------
  const foundLine = (f) => {
    const r = f.found || f.sent;
    if (!r) return null;
    const line = el("div", undefined, "follow-release");
    const name = el("span", r.name, "follow-release-name"); name.title = r.name;
    const nzb = r.protocol === "usenet";
    const destination = r.usenet?.client;
    const where = r.indexer === "c411" ? "c411" : (cache?.indexers?.[r.indexer] || r.indexer);
    line.append(score(r));
    if (nzb) line.append(el("span", "Usenet", "follow-nzb"));
    line.append(name, el("span", `${size(r.size)} · ${nzb ? "NZB" : say(`${r.seeders} seeders`, `${r.seeders} sources`)} · ${where}${destination ? say(` · Sent to ${destination}`, ` · Envoyé à ${destination}`) : ""}`, "follow-release-facts"));
    return line;
  };
  // The backend's English failure reasons, said in French.
  const failReason = (detail) => {
    const text = String(detail || "");
    let m;
    if ((m = /^Dangerous file: (.*)$/s.exec(text))) return say(`Dangerous file: ${m[1]}`, `Fichier dangereux : ${m[1]}`);
    if ((m = /^No progress for (\d+) hours?\.?$/.exec(text))) return say(`No progress for ${m[1]} h.`, `Sans progrès depuis ${m[1]} h.`);
    return text;
  };
  const stallRow = () => { const row = el("div", undefined, "follow-field follow-cutoff-row"); row.append(stallField(() => cache.settings.stall_hours ?? 72, (v) => api("follows/settings", { stall_hours: v }, "PUT").then(() => { cache.settings.stall_hours = v; }))); return row; };
  // « Sans progrès depuis [N] h », beside Essayer une autre release.
  const stallField = (get, on) => {
    const box = el("label", undefined, "follow-cutoff-label follow-stall");
    const i = el("input"); i.type = "number"; i.min = 1; i.max = 720; i.value = get(); i.className = "follow-cutoff"; i.setAttribute("aria-label", SW().stall[0] + " (h)");
    i.onchange = () => guard(async () => { await on(Math.min(720, Math.max(1, Math.round(Number(i.value) || 72)))); }, i);
    box.append(el("span", SW().stall[0]), i, el("span", say("h", "h")), info(SW().stall[1]));
    return box;
  };
  // A failed send says why under its state, in French, whatever the release line shows.
  const failLine = (f) => (f.note === "failed" ? say(`Failed: ${failReason(f.detail)}`, `Échec : ${failReason(f.detail)}`) : "");
  const stateNote = (f) => {
    const date = f.release_date && f.release_date > new Date().toISOString().slice(0, 10) ? say(`Out on ${dateText(f.release_date)}. `, `Sortie le ${dateText(f.release_date)}. `) : "";
    if (f.state === "library") return say("In the library", "Dans la bibliothèque");
    if (f.state === "sent" && f.note === "failed") return say(`Failed: ${failReason(f.detail)}`, `Échec : ${failReason(f.detail)}`);
    if (f.state === "sent") {
      const s = f.sent;
      if (["refused", "failed", "uncertain"].includes(s.queue_status)) return say(`The send did not go through (${s.queue_status}). Check the download queue.`, `L’envoi n’a pas abouti (${s.queue_status}). Vérifiez la file de téléchargement.`);
      return say(`Sent ${ago(s.at)}${s.auto ? " automatically" : ""}.`, `Envoyé ${ago(s.at)}${s.auto ? " automatiquement" : ""}.`);
    }
    if (f.state === "found") {
      if (f.note === "blocked") return say(`Waiting: ${failReason(f.detail)}`, `En attente : ${failReason(f.detail)}`);
      return f.note === "unverified" ? say("Only its title and year match: confirm it is the right film.", "Seuls son titre et son année correspondent : vérifiez que c’est le bon film.") : say("A release waits for your approval.", "Une release attend votre validation.");
    }
    if (f.note === "unreleased") return date + say("Not out yet.", "Pas encore sorti.");
    if (f.note === "delay") { const at = new Date(Number(f.detail) * 1000).toLocaleString(say("en-GB", "fr-FR"), { dateStyle: "short", timeStyle: "short" }); return say(`A release was seen; the choice is made after the delay, ${at}.`, `Une release a été vue ; le choix se fait après le délai, ${at}.`); }
    if (f.note === "ignored") return say("Release ignored; the search goes on.", "Release ignorée ; la recherche continue.");
    return date + (f.detail ? say(`No release found (${f.detail}).`, `Aucune release trouvée (${f.detail}).`) : say("No release on the Indexers.", "Aucune release sur les Indexers."));
  };
  const held = (f, node) => { if (f.held_until_takeover) { node.disabled = true; node.title = heldText(f); } return node; };
  function review(f) {
    const box = el("span", undefined, "follow-review");
    box.append(
      held(f, btn(say("Approve", "Valider"), async () => { const r = await api(`follows/${f.id}/validate`, {}); toast(say(`Sent: ${f.found?.name || f.title}.`, `Envoyé : ${f.found?.name || f.title}.`)); void r; await changed(); }, "primary follow-validate")),
      btn(say("Ignore", "Ignorer"), async () => { await api(`follows/${f.id}/ignore`, {}); toast(say(`Release ignored: ${f.title}. The search goes on.`, `Release ignorée : ${f.title}. La recherche continue.`)); await changed(); }, "follow-ignore"),
    );
    return box;
  }
  // Proposé: the targets of a series follow awaiting the Owner (a season pack, or an episode when they air).
  const targetLabel = (t) => (t.kind === "episode" ? `S${t.season}E${t.episode}` : t.kind === "integrale" ? say("Complete", "Intégrale") : `S${t.season}`);
  const targetLine = (f, t) => {
    const r = t.release, line = el("div", undefined, "follow-release");
    const name = el("span", r.name, "follow-release-name"); name.title = r.name;
    const nzb = r.protocol === "usenet";
    line.append(el("span", targetLabel(t), "follow-target"), score(r));
    if (nzb) line.append(el("span", "Usenet", "follow-nzb"));
    line.append(name, el("span", `${size(r.size)} · ${nzb ? "NZB" : say(`${r.seeders} seeders`, `${r.seeders} sources`)} · ${r.indexer}`, "follow-release-facts"));
    return line;
  };
  const seriesNote = (f) => {
    const waiting = f.targets.filter((t) => t.state === "waiting");
    if (f.note === "blocked") return say(`Waiting: ${failReason(f.detail)}`, `En attente : ${failReason(f.detail)}`);
    if (waiting.length) return say("A release was seen; the choice is made after the delay.", "Une release a été vue ; le choix se fait après le délai.");
    if (f.season_states.length && seriesState(f) === "library") return say("Every followed season is in the library.", "Toutes les saisons suivies sont dans la médiathèque.");
    const last = f.sent[f.sent.length - 1];
    if (seriesState(f) === "sent" && last) return say(`Sent ${ago(last.at)}${last.auto ? " automatically" : ""}: ${last.name}`, `Envoyé ${ago(last.at)}${last.auto ? " automatiquement" : ""} : ${last.name}`);
    return say("No release on the Indexers.", "Aucune release sur les Indexers.");
  };
  function seriesReview(f, t) {
    const box = el("span", undefined, "follow-review");
    box.append(
      held(f, btn(say("Approve", "Valider"), async () => { await api(`follows/series/${f.id}/validate`, { target: t.target }); toast(say(`Sent: ${t.release.name}.`, `Envoyé : ${t.release.name}.`)); await changed(); }, "primary follow-validate")),
      btn(say("Ignore", "Ignorer"), async () => { await api(`follows/series/${f.id}/ignore`, { target: t.target }); toast(say(`Release ignored: ${f.title} ${targetLabel(t)}. The search goes on.`, `Release ignorée : ${f.title} ${targetLabel(t)}. La recherche continue.`)); await changed(); }, "follow-ignore"),
    );
    box.firstChild.title = `${say("Approve", "Valider")} ${targetLabel(t)}`; box.lastChild.title = `${say("Ignore", "Ignorer")} ${targetLabel(t)}`;
    return box;
  }
  function menuItems(f) {
    return [
      [say("Edit…", "Modifier…"), () => sheet(f)],
      [say("Search now", "Chercher maintenant"), async () => { await api(`${route(f)}/search`, {}); toast(say(`Search done: ${f.title}.`, `Recherche faite : ${f.title}.`)); await changed(); }, !!f.held_until_takeover, f.held_until_takeover ? heldText(f) : ""],
      [say("Stop following", "Ne plus suivre"), () => stop(f)],
    ];
  }

  window.TLFollow = { failLine, seriesList, seriesByTmdb, isSeries, seriesState, seasonChips, targetLine, seriesNote, seriesReview, seriesActions, SERIES_SW, SW, cutoffInput, load, list, byTmdb, el, info, btn, badge, score, size, ago, toast, sheet, actions, globalBar, switchNode, foundLine, stateNote, review, menuItems, posterNode, libraryName, followable, changed, cache: () => cache };
})();
