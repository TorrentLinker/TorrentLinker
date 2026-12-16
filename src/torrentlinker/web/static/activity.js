"use strict";
// Activité: what is happening now, the period's figures, who used what, what needs a look, and the
// grouped history of the jobs. Every figure comes from api/activity*; the jobs come from renderJobs.
window.TLActivity = (() => {
  const E = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
  const info = (text) => { const s = document.createElement("span"); s.innerHTML = window.TLInfo ? TLInfo.html(text) : ""; return s.firstChild || document.createTextNode(""); };
  const section = (id, title, ...kids) => { const s = E("section", null, "act-section"), head = E("div", null, "act-head"); s.id = id; head.append(E("h2", title)); s.append(head, ...kids); return s; };
  const times = (a, b) => { const l = E("div", null, "act-times"); l.append(E("span", a), E("span", b)); return l; };
  const bar = (value, max) => { const p = E("progress"); p.max = max; p.value = value; return p; };
  const locale = () => say("en-US", "fr-FR");
  const nf = (n, digits = 0) => Number(n).toLocaleString(locale(), { maximumFractionDigits: digits, minimumFractionDigits: digits });
  const signed = (n, text) => (n > 0 ? "+" : n < 0 ? "−" : "") + text(Math.abs(n));
  const size = (n) => {
    const units = say(["B", "KB", "MB", "GB", "TB", "PB"], ["o", "Ko", "Mo", "Go", "To", "Po"]);
    let i = 0, v = Number(n);
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return [nf(v, i && v < 100 ? (v < 10 ? 2 : 1) : 0), units[i]];
  };
  const sizeText = (n) => size(n).join(" ");
  const rate = (n) => size(n).join(" ") + say("/s", "/s");
  const duration = (seconds) => {
    const m = Math.round(seconds / 60), h = Math.floor(m / 60);
    if (seconds < 90) return nf(seconds) + " s";
    if (m < 90) return nf(m) + " min";
    return h >= 48 ? nf(h / 24, 1) + say(" days", " j") : nf(h) + " h" + (m % 60 ? " " + String(m % 60).padStart(2, "0") : "");
  };
  const clock = (seconds) => {
    const s = Math.max(0, Math.floor(seconds)), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return (h ? h + ":" + String(m).padStart(2, "0") : String(m)) + ":" + String(s % 60).padStart(2, "0");
  };
  const day = (iso) => new Date(iso + "T00:00:00").toLocaleDateString(locale(), { day: "numeric", month: "long" });
  const ownerName = (m) => m.owner ? say("Owner", "Propriétaire") : m.name;

  let period = 7, filter = "all", rows = [], figures = null, live = null, problem = "";
  let lastNow = 0, lastFigures = 0, host = null;

  // What each card is called, and its ⓘ.
  const cards = {
    uploaded: [["Shared upload", "Upload partagé"], ["Data other tracker members downloaded from you over the period.", "Données que les autres membres du tracker ont téléchargées chez vous sur la période."]],
    ratio: [["Ratio", "Ratio"], ["Uploaded over downloaded on c411, as the tracker counts it.", "Envoyé sur reçu sur c411, tel que le tracker le compte."]],
    buffer: [["c411 buffer", "Marge c411"], ["What you uploaded minus what you downloaded: how much you can still download before the ratio drops below 1.", "Ce que vous avez envoyé moins ce que vous avez reçu : de quoi télécharger encore avant que le ratio passe sous 1."]],
    seeding: [["Seeding", "En partage"], ["Torrents the tracker sees you seeding right now.", "Torrents que le tracker vous voit partager en ce moment."]],
    library: [["Library additions", "Ajouts à la bibliothèque"], ["Videos that appeared in your library over the period, counted from when each was first seen.", "Vidéos apparues dans votre bibliothèque sur la période, comptées depuis leur première détection."]],
    watched: [["Watched", "Vus"], ["Titles watched to the end by anyone. Counted every hour since this page began recording.", "Titres regardés jusqu’au bout, par tous. Compté chaque heure depuis que cette page enregistre."]],
    peak: [["Peak streams", "Pic de lectures"], ["The most players watching at the same time in a day.", "Le plus grand nombre de lecteurs en lecture au même moment dans une journée."]],
    transcode: [["Transcoded", "Transcodage"], ["Share of watching time where the server converted the picture for the player. Lower is lighter on the server.", "Part du temps de lecture où le serveur a converti l’image pour le lecteur. Plus bas, c’est plus léger pour le serveur."]],
    top: [["Most watched", "Les plus regardés"], ["The titles with the most watching time over the period.", "Les titres les plus regardés sur la période."]],
    fulfilled: [["Requests fulfilled", "Demandes satisfaites"], ["Requests that became available over the period, and how long they took from the request.", "Demandes devenues disponibles sur la période, et le temps écoulé depuis la demande."]],
    failed: [["Failed downloads", "Téléchargements en échec"], ["Downloads that could not be sent to a client over the period.", "Téléchargements qui n’ont pas pu être envoyés à un client sur la période."]],
    disk: [["Free space", "Espace libre"], ["Free space where downloads go. The estimate follows the pace it has been shrinking since recording began.", "Espace libre là où vont les téléchargements. L’estimation suit le rythme auquel il a diminué depuis le début de l’enregistrement."]],
    freed: [["Space freed", "Espace libéré"], ["Size of what the cleanup rules sent to the trash over the period.", "Taille de ce que les règles de nettoyage ont mis à la corbeille sur la période."]],
    community: [["Community", "Communauté"], ["Comments sent today out of today’s limit.", "Commentaires envoyés aujourd’hui sur la limite du jour."]],
    catalogue: [["Catalogue", "Catalogue"], ["How long ago the whole Catalogue was last refreshed.", "Il y a combien de temps le Catalogue entier a été actualisé."]],
  };

  const spark = (pts) => {
    const w = 120, h = 34, mx = Math.max(...pts), mn = Math.min(...pts), rg = mx - mn || 1;
    const xy = pts.map((v, i) => [i * w / Math.max(1, pts.length - 1), h - 3 - (v - mn) / rg * (h - 8)]);
    const line = xy.map((p) => p.map((n) => n.toFixed(1)).join(",")).join(" ");
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("class", "act-spark"); svg.setAttribute("aria-hidden", "true");
    svg.innerHTML = `<path d="M0,${h} L${line.replaceAll(" ", " L")} L${w},${h} Z"/><polyline points="${line}"/>`;
    return svg;
  };
  const format = {
    bytes: (v) => sizeText(v), number: (v) => nf(v), ratio: (v) => nf(v, 2), percent: (v) => nf(v) + " %",
  };
  const bigValue = (c) => {
    if (c.value == null) return E("div", "—", "act-big");
    const b = E("div", null, "act-big");
    if (c.kind === "bytes") { const [n, u] = size(c.value); b.append(n + " ", E("small", u)); }
    else if (c.key === "community") b.append(nf(c.value) + (c.facts.limit ? "/" + nf(c.facts.limit) : ""));
    else if (c.kind === "age") { b.append(c.facts.stale ? say("Out of date", "Ancien") : say("Up to date", "À jour")); b.classList.add(c.facts.stale ? "act-warn" : "act-ok"); }
    else b.append((format[c.kind] || format.number)(c.value));
    return b;
  };
  const notes = (c) => {
    const f = c.facts, out = [];
    if (c.key === "library") out.push(say(`${nf(f.films)} films · ${nf(f.episodes)} episodes`, `${nf(f.films)} films · ${nf(f.episodes)} épisodes`));
    if (c.key === "fulfilled" && f.median_wait != null) out.push(say("median wait ", "délai médian ") + duration(f.median_wait));
    if (c.key === "disk") {
      if (f.total) out.push(say("of ", "sur ") + sizeText(f.total));
      out.push(f.days_left != null ? say(`about ${nf(f.days_left)} days until full`, `environ ${nf(f.days_left)} jours avant saturation`) : say("not shrinking", "ne diminue pas"));
    }
    if (c.key === "community") {
      out.push(say("comments today", "commentaires aujourd’hui"));
      if (f.votes != null) out.push(say(`${nf(f.votes)} votes`, `${nf(f.votes)} votes`));
    }
    if (c.key === "catalogue" && c.value != null) out.push(say("refreshed ", "actualisé il y a ") + duration(c.value) + say(" ago", ""));
    return out;
  };
  const deltaLine = (c) => {
    if (c.delta == null) return null;
    const fmt = c.delta_kind === "bytes" ? sizeText : c.delta_kind === "ratio" ? (v) => nf(v, 2) : c.delta_kind === "percent" ? (v) => nf(v) + " %" : (v) => nf(v);
    const dir = Math.sign(c.delta) * c.good;
    return E("div", `${signed(c.delta, fmt)} ${c.compare === "previous" ? say("vs previous period", "vs période précédente") : say("over the period", "sur la période")}`, "act-delta " + (dir > 0 ? "up" : dir < 0 ? "down" : "flat"));
  };
  const card = (c) => {
    const [[en, fr], [hen, hfr]] = cards[c.key], el = E("div", null, "card act-kpi"), l = E("div", say(en, fr), "act-label");
    l.append(info(say(hen, hfr)));
    el.append(l);
    if (c.key === "top") {
      const list = E("ol", null, "act-top");
      (c.items || []).forEach((t) => list.append(E("li", `${t.title} · ${duration(t.seconds)}`)));
      el.append(list.children.length ? list : E("div", say("Collected since ", "Données collectées depuis le ") + day(c.since), "act-sub"));
      return el;
    }
    el.append(bigValue(c));
    notes(c).forEach((t) => el.append(E("div", t, "act-sub")));
    const d = deltaLine(c); if (d) el.append(d);
    if (c.spark && c.spark.length > 1) el.append(spark(c.spark));
    else if (c.since) el.append(E("div", say("Collected since ", "Données collectées depuis le ") + day(c.since), "act-sub"));
    return el;
  };

  const healthText = {
    indexer: (l) => l.seconds > 0 ? [say(`Indexers: rate limit reached, resuming in ${duration(l.seconds)}`, `Indexeurs : limite atteinte, reprise dans ${duration(l.seconds)}`), say("c411 asked us to wait. Searches resume by themselves; nothing to do.", "c411 demande d’attendre. Les recherches reprennent seules ; rien à faire.")]
      : [say("Indexers: available", "Indexeurs : disponibles"), say("c411 answers within its limits.", "c411 répond dans ses limites.")],
    session: (l) => l.level === "red" ? [say(`c411 session: refused, new attempt in ${duration(l.seconds)}`, `Session c411 : refusée, nouvel essai dans ${duration(l.seconds)}`), say("c411 refused the browser session. Sign in again on c411 in the paired browser; the app tries again by itself.", "c411 a refusé la session du navigateur. Reconnectez-vous à c411 dans le navigateur appairé ; l’application réessaie seule.")]
      : l.level === "amber" ? [say("c411 session: stale", "Session c411 : données anciennes"), say("The c411 profile could not be refreshed recently. It is read again every few minutes.", "Le profil c411 n’a pas pu être actualisé récemment. Il est relu toutes les quelques minutes.")]
      : [say("c411 session: OK", "Session c411 : OK"), say("The c411 profile is up to date.", "Le profil c411 est à jour.")],
    companion: (l) => [say(`Companion: ${l.level === "green" ? "connected" : "silent"}${l.version ? ", " + l.version : ""}`, `Compagnon : ${l.level === "green" ? "connecté" : "silencieux"}${l.version ? ", " + l.version : ""}`),
      l.current || !l.version ? say("The browser extension that reads c411 for the app.", "L’extension de navigateur qui lit c411 pour l’application.") : say("A newer version of the extension is bundled with the app. Update it in Settings.", "Une version plus récente de l’extension est fournie avec l’application. Mettez-la à jour dans Paramètres.")],
  };

  function paintNow() {
    const players = host.querySelector("#act-players"), clients = host.querySelector("#act-clients");
    players.replaceChildren(); clients.replaceChildren();
    const h = E("h3", say("Playbacks", "Lectures en cours")); h.append(E("span", String(live?.players.length ?? 0), "tag act-count")); players.append(h);
    if (problem && !live) players.append(E("p", problem, "muted"));
    (live?.players || []).forEach((p) => {
      const r = E("div", null, "act-row act-player"), poster = E("div", [...(p.title || "?")][0].toUpperCase(), "act-poster"), body = E("div", null, "act-bar"), line = E("div", null, "act-line");
      const mode = p.transcoding ? E("span", say("Transcoding", "Transcodage"), "tag tag-audio") : E("span", say("Direct", "Direct"), "tag tag-lang");
      line.append(E("strong", p.title), mode);
      const device = p.screen || (p.platform === "desktop" ? say("Desktop app", "Application de bureau") : say("Web", "Web"));
      const who = `${p.viewer || say("Owner", "Propriétaire")} · ${device}${p.bitrate ? " · " + nf(p.bitrate / 1e6, 1) + " Mb/s" : ""}${p.paused ? " · " + say("Paused", "En pause") : ""}`;
      body.append(line, E("div", who, "act-sub"), bar(p.position, p.duration || 1), times(clock(p.position), clock(p.duration)));
      r.append(poster, body); players.append(r);
    });
    if (live && !live.players.length) players.append(E("p", say("No playback.", "Aucune lecture."), "muted"));
    clients.append(E("h3", say("Torrent clients", "Clients torrent")));
    (live?.clients || []).forEach((c) => {
      const r = E("div", null, "act-row"), l = E("div", null, "act-line"); l.append(E("strong", c.name));
      if (!c.reachable) { l.append(E("span", say("Not responding", "Ne répond pas"), "tag act-bad")); r.append(l); clients.append(r); return; }
      const st = E("div", null, "act-sub"); st.append(say(`${nf(c.active)} active · `, `${nf(c.active)} actifs · `), E("span", say(`${nf(c.blocked)} stalled`, `${nf(c.blocked)} bloqués`), c.blocked ? "act-warn" : ""));
      r.append(l, E("div", `↓ ${rate(c.download)} · ↑ ${rate(c.upload)}`, "act-rate"), st); clients.append(r);
    });
    if (live && !live.clients.length) clients.append(E("p", say("No torrent client.", "Aucun client torrent."), "muted"));
  }
  function paintRunning() {
    const c = host.querySelector("#act-running"); c.replaceChildren(E("h3", say("Running tasks", "Tâches en cours")));
    const list = rows.filter(pendingJob);
    if (!list.length) c.append(E("p", say("No running task.", "Aucune tâche en cours."), "muted"));
    list.forEach((r) => {
      const row = E("div", null, "act-row"), l = E("div", null, "act-line"), p = r.progress || {}, name = state.setup?.clients?.find((x) => x.id === r.client_id)?.name || r.client_id;
      l.append(E("strong", jobTitle(r)));
      if (p.cancellable !== false) l.append(button(say("Stop", "Arrêter"), async () => { await api(`jobs/${r.id}/cancel`, {}); await pollJobs(); }));
      row.append(l, E("div", [jobSubject(r), r.kind === "catalogue" ? "" : name, jobStatus(r)].filter(Boolean).join(" · "), "act-sub"));
      if (p.total) row.append(bar(p.done, p.total), times(`${p.done}/${p.total}`, `${Math.round(100 * p.done / p.total)} %`));
      c.append(row);
    });
  }
  function paintKpis() {
    const box = host.querySelector("#act-kpis"); box.replaceChildren();
    if (!figures) { box.append(E("p", problem || say("Loading…", "Chargement…"), "muted")); return; }
    (figures.indicators || []).forEach((c) => box.append(card(c)));
    host.querySelectorAll("#act-period .chip").forEach((b) => { const on = Number(b.dataset.days) === period; b.classList.toggle("active", on); b.setAttribute("aria-pressed", on); });
  }
  function paintMembers() {
    const wrap = host.querySelector("#act-members"); wrap.replaceChildren();
    const heads = [say("Member", "Membre"), say("Hours watched", "Heures regardées"), say("Requests", "Demandes"), say("Streaming bandwidth", "Bande passante streaming")];
    const t = E("table"), head = E("thead"), tr = E("tr"); heads.forEach((h) => tr.append(E("th", h))); head.append(tr); t.append(head);
    const body = E("tbody");
    (figures?.members || []).forEach((m) => {
      const r = E("tr"), vals = [ownerName(m), m.seconds ? duration(m.seconds) : "—", nf(m.requests), m.bytes ? sizeText(m.bytes) : "—"];
      vals.forEach((v, i) => { const td = E("td", v, i ? "" : "name"); td.dataset.label = heads[i]; r.append(td); });
      body.append(r);
    });
    t.append(body); wrap.append(t);
  }
  function paintHealth() {
    const c = host.querySelector("#act-health"); c.replaceChildren();
    (figures?.health || []).forEach((l) => {
      const [text, detail] = healthText[l.key](l), r = E("div", null, "act-health-row");
      r.append(E("span", null, "act-dot " + (l.level === "green" ? "" : l.level)), E("span", text, "act-text"), info(detail)); c.append(r);
    });
    if (figures && !figures.health?.length) c.append(E("p", say("Nothing to report.", "Rien à signaler."), "muted"));
  }

  const midnight = () => new Date().setHours(0, 0, 0, 0) / 1000;
  const hhmm = (ts) => { const d = new Date(ts * 1000); return (ts < midnight() ? say("yesterday ", "hier ") : "") + String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0"); };
  const failed = (r) => ["failed", "interrupted", "partial"].includes(r.status);
  function groups() {
    const map = new Map();
    // The Catalogue's freshness is a figure above; only a Catalogue refresh that went wrong is a history line.
    rows.filter((r) => !pendingJob(r) && !(r.kind === "catalogue" && !failed(r))).forEach((r) => {
      const key = [r.kind, r.client_id, r.status, r.error || ""].join("|");
      const g = map.get(key) || { r, n: 0, today: 0, last: 0 };
      g.n++; if (r.created >= midnight()) g.today++; if (r.created > g.last) { g.last = r.created; g.r = r; } map.set(key, g);
    });
    return [...map.values()].sort((a, b) => b.last - a.last);
  }
  function paintHistory() {
    const list = host.querySelector("#act-history"), name = (id) => state.setup?.clients?.find((p) => p.id === id)?.name || id;
    let gs = groups();
    if (filter === "failed") gs = gs.filter((g) => failed(g.r));
    if (filter === "today") gs = gs.filter((g) => g.last >= midnight());
    list.replaceChildren();
    gs.slice(0, 8).forEach((g) => {
      const r = g.r, el = E("div", null, "card job" + (failed(r) ? " failed" : "")), text = E("div");
      const t = E("strong", `${jobTitle(r)}${r.kind === "catalogue" ? "" : " · " + name(r.client_id)}`);
      if (g.n > 1) t.append(" ", E("span", g.today === g.n ? say(`×${g.n} today`, `×${g.n} aujourd’hui`) : `×${g.n}`, "act-times-x"));
      text.append(t, E("p", `${g.n > 1 ? say("last ", "dernière ") : ""}${hhmm(g.last)} · ${jobStatus(r)}${r.error ? " · " + TLToast.translate(r.error) : ""}`));
      if (g.n === 1 && jobSubject(r)) text.append(E("small", jobSubject(r)));
      el.append(text, button(say("Details", "Détails"), () => showJobDetails(r)));
      list.append(el);
    });
    if (!gs.length) list.append(E("p", say("Nothing to show for this filter.", "Rien à afficher pour ce filtre."), "muted"));
    host.querySelectorAll("#act-filters .chip").forEach((b) => { const on = b.dataset.filter === filter; b.classList.toggle("active", on); b.setAttribute("aria-pressed", on); });
  }

  function skeleton() {
    host = $("activity-page");
    const chip = (text, data, on) => { const b = button(text, on); b.className = "chip"; Object.assign(b.dataset, data); return b; };
    const now = E("div", null, "act-now");
    for (const id of ["act-players", "act-clients", "act-running"]) now.append(E("div", null, "card act-panel")), now.lastChild.id = id;
    const periods = E("div", null, "act-switch"); periods.id = "act-period";
    [7, 30].forEach((d) => periods.append(chip(say(`${d} d`, `${d} j`), { days: d }, () => { period = d; figures = null; paintKpis(); lastFigures = 0; loadFigures(); })));
    const kpis = E("div", null, "act-kpis"); kpis.id = "act-kpis";
    const members = E("div", null, "card act-table"); members.id = "act-members";
    const health = E("div", null, "card act-health"); health.id = "act-health";
    const bar2 = E("div", null, "act-history-bar"); bar2.id = "act-filters";
    [["all", "All", "Tout"], ["failed", "Failures only", "Échecs seulement"], ["today", "Today", "Aujourd’hui"]].forEach(([k, en, fr]) => bar2.append(chip(say(en, fr), { filter: k }, () => { filter = k; paintHistory(); })));
    const history = E("div", null, "act-history"); history.id = "act-history";
    const hist = E("div"); hist.append(bar2, history);
    const indicators = section("act-s-kpis", say("Indicators", "Indicateurs"), kpis); indicators.querySelector(".act-head").append(periods);
    host.replaceChildren(section("act-s-now", say("Right now", "En ce moment"), now), indicators,
      section("act-s-members", say("By member", "Par membre"), members), section("act-s-health", say("Health", "Santé"), health), section("act-s-history", say("History", "Historique"), hist));
    host.dataset.language = language;
  }
  async function loadNow() { try { live = await api("activity/now"); problem = ""; } catch (e) { problem = e.message; } paintNow(); }
  async function loadFigures() {
    const asked = period;
    try { const result = await api(`activity?days=${asked}`); if (asked === period) { figures = result; problem = ""; } } catch (e) { problem = e.message; }
    paintKpis(); paintMembers(); paintHealth();
  }
  return {
    render(list) {
      rows = list;
      if (!host?.isConnected || host.dataset.language !== language) { skeleton(); paintNow(); paintKpis(); paintMembers(); paintHealth(); }
      paintRunning(); paintHistory();
      const t = Date.now();
      if (t - lastNow > 4000) { lastNow = t; loadNow(); }
      if (t - lastFigures > 60000) { lastFigures = t; loadFigures(); }
    },
  };
})();
