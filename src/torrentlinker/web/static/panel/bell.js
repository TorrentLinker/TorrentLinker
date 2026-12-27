"use strict";
// The one notifications bell, and the labels of a notification line. Loaded by the shell page and by the Médias
// frame: both mount the same component. The server sends event codes and CURRENT states, never text; the words
// come from here, in French and English.
(() => {
  const BELL = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg><b hidden></b>';
  const LIMIT = 6;
  const fr = (lang) => lang === "fr";
  const plural = (_lang, n, one, many) => `${n} ${n === 1 ? one : many}`;
  const STATES = {
    pending: ["En attente", "Pending"], accepted: ["Acceptée", "Accepted"], sent: ["Acceptée", "Accepted"],
    send_failed: ["En attente d’envoi", "Waiting to be sent"], downloading: ["En téléchargement", "Downloading"],
    available: ["Disponible", "Available"], refused: ["Refusée", "Refused"], cancelled: ["Annulée", "Cancelled"],
    expired: ["Expirée", "Expired"], partial: ["Partielle", "Partial"],
  };
  const EVENT_STATES = { "new-request": "pending", "new-wish": "pending", cancelled: "cancelled", "request-cancelled": "cancelled", accepted: "accepted", refused: "refused", available: "available", "wish-resolved": "accepted" };
  // The stored notes are English; the ones the server writes itself are translated here.
  const NOTES = {
    "Covered by the series follow.": "Couverte par le suivi de la série.",
    "Its data is missing from disk": "Ses données sont absentes du disque",
    "Its files are missing from disk": "Ses fichiers sont absents du disque",
    "The Torrent Client reports an error on this torrent": "Le client torrent signale une erreur sur ce torrent",
    "The torrent left the Torrent Client": "Le torrent a quitté le client torrent",
  };
  // Pills read lower case, like "vérifiés" and the approved preview.
  const stateLabel = (lang, code) => (STATES[code] ? STATES[code][fr(lang) ? 0 : 1].toLowerCase() : "");
  const noteLabel = (lang, note) => (fr(lang) && NOTES[note]) || note || "";
  function seasons(lang, list) {
    if (!list || !list.length) return "";
    const runs = [];
    for (const n of list) { const last = runs.at(-1); if (last && n === last[1] + 1) last[1] = n; else runs.push([n, n]); }
    const text = runs.map(([a, b]) => (a === b ? String(a) : `${a}–${b}`)).join(", ");
    return (list.length > 1 ? (fr(lang) ? "saisons " : "seasons ") : (fr(lang) ? "saison " : "season ")) + text;
  }
  // The words of a line: {who, text (after the name), pill}. `lang` is "fr" or "en".
  function words(g, lang) {
    const F = fr(lang), n = g.count || 1;
    const system = F ? "Système" : "System";
    const what = [g.title, seasons(lang, g.seasons)].filter(Boolean).join(" · ");
    const pill = (g.state && stateLabel(lang, g.state)) || "";
    switch (g.kind) {
      case "ask":
        if (g.mine) return { who: F ? "Vous" : "You", text: g.wish ? (F ? ` avez fait un vœu : ${g.title}` : ` made a wish: ${g.title}`) : (F ? ` avez demandé ${what}` : ` asked for ${what}`), pill };
        return { who: g.who, text: g.wish ? (F ? ` fait un vœu : ${g.title}` : ` makes a wish: ${g.title}`) : (F ? ` demande ${what}` : ` asks for ${what}`), pill };
      case "member":
        return g.event === "locked"
          ? { who: g.title, text: F ? " a été bloqué après trop d’essais de connexion" : " was locked after too many sign-in attempts", pill: "" }
          : { who: g.title, text: F ? " a accepté son invitation" : " accepted their invitation", pill: "" };
      case "batch":
        if (g.event === "cross-added") return { who: system, text: ` · ${F ? plural(lang, n, "torrent ajouté", "torrents ajoutés") + " en cross-seed" : plural(lang, n, "torrent", "torrents") + " added by cross-seed"}`, pill: F ? (n > 1 ? "vérifiés" : "vérifié") : "verified" };
        if (g.event === "torrent-damaged") return { who: system, text: ` · ${F ? "Fichier abîmé, partage arrêté" : "Damaged file, sharing stopped"} · ${g.title}`, pill: "" };
        if (g.event === "cross-failed") return { who: system, text: ` · ${F ? plural(lang, n, "torrent non vérifié", "torrents non vérifiés") + " en cross-seed" : plural(lang, n, "torrent", "torrents") + " not verified by cross-seed"}`, pill: F ? "échec" : "failed" };
        if (g.event === "cross-review") return { who: system, text: ` · ${F ? plural(lang, n, "torrent", "torrents") + " à revoir" : plural(lang, n, "torrent", "torrents") + " to review"}`, pill: g.note ? `tracker ${g.note}` : "" };
        return { who: system, text: ` · ${F ? plural(lang, n, "torrent sans fichiers", "torrents sans fichiers") + " sur le disque" : plural(lang, n, "torrent", "torrents") + " with no files on disk"}`, pill: "" };
      case "replacements": {
        const count = (k, a, b) => (k ? `${k} ${k === 1 ? a : b}` : "");
        const summary = [count(g.removed, F ? "torrent retiré" : "torrent removed", F ? "torrents retirés" : "torrents removed"), count(g.superseded, F ? "nouvelle version" : "new version", F ? "nouvelles versions" : "new versions")].filter(Boolean).join(" · ");
        return { who: system, text: ` · ${F ? "Remplacements c411 : " : "c411 replacements: "}${summary}`, pill: "" };
      }
      default:
        if (g.event === "screen") return { who: system, text: ` · ${F ? "Nouvel écran partagé" : "New shared screen"} · ${g.title}`, pill: "" };
        if (g.event === "c411-session") return { who: system, text: ` · ${F ? "La session c411 se termine demain" : "The c411 session ends tomorrow"}`, pill: "" };
        if (g.event === "margin") return { who: system, text: ` · ${F ? "Marge de téléchargement sous le seuil" : "Download margin below the threshold"}`, pill: "" };
        if (g.event === "report-handled") return { who: system, text: ` · ${F ? "Votre signalement a été traité" : "Your report was handled"}`, pill: "" };
        return { who: g.who || system, text: ` · ${g.title}`, pill: stateLabel(lang, EVENT_STATES[g.event]) };
    }
  }
  const pad = (v) => String(v).padStart(2, "0");
  const locale = (lang) => (fr(lang) ? "fr-FR" : "en-GB");
  const hour = (t) => { const d = new Date(t * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const when = (t, lang) => { const d = new Date(t * 1000); return d.toDateString() === new Date().toDateString() ? hour(t) : d.toLocaleDateString(locale(lang), { day: "numeric", month: "short" }); };
  const h = (doc, tag, cls, text) => { const node = doc.createElement(tag); if (cls) node.className = cls; if (text !== undefined) node.textContent = text; return node; };
  window.TLNotices = { words, stateLabel, noteLabel, hour, when, locale, h };

  // ---- the bell ----
  const bells = [];
  let latest = { unread: 0, groups: [] };
  function closeAll() {
    for (const bell of bells) {
      bell.panel?.remove(); bell.panel = null;
      bell.button.setAttribute("aria-expanded", "false");
    }
  }
  function paint(data) {
    latest = data;
    for (const bell of bells) {
      const badge = bell.button.querySelector("b"), lang = bell.options.lang();
      badge.textContent = String(data.unread); badge.hidden = !data.unread;
      const label = fr(lang) ? (data.unread ? `Notifications (${data.unread} nouvelles)` : "Notifications") : (data.unread ? `Notifications (${data.unread} new)` : "Notifications");
      bell.button.setAttribute("aria-label", label); bell.button.title = "Notifications";
    }
  }
  async function toggle(bell) {
    const was = bell.panel; closeAll(); if (was) return;
    const { doc, button, options } = bell, lang = options.lang(), F = fr(lang);
    const data = await options.call("notifications"), lines = data.groups.slice(0, LIMIT);
    const panel = h(doc, "div", "nf-panel"); panel.id = "nf-panel"; panel.setAttribute("role", "dialog"); panel.setAttribute("aria-label", "Notifications");
    const list = h(doc, "div", "nf-plist");
    for (const g of lines) {
      const row = h(doc, "button", "nf-pline"); row.type = "button"; row.dataset.group = g.id;
      const dot = h(doc, "span", "nf-dot" + (g.new ? " on" : "")); if (g.new) dot.setAttribute("role", "img"), dot.setAttribute("aria-label", F ? "Nouveau" : "New");
      row.append(dot);
      const w = words(g, lang), text = h(doc, "span", "nf-ptext"); text.append(h(doc, "b", "", w.who), w.text);
      const meta = h(doc, "span", "nf-pmeta"); if (w.pill) meta.append(h(doc, "span", "nf-state", w.pill)); meta.append(h(doc, "time", "nf-time", when(g.created, lang)));
      row.append(text, meta); row.onclick = () => { closeAll(); options.go(g.target); };
      list.append(row);
    }
    if (!lines.length) list.append(h(doc, "p", "muted nf-empty", F ? "Aucune notification pour le moment." : "No notifications yet."));
    const foot = h(doc, "div", "nf-pfoot"), all = h(doc, "button", "nf-pall", F ? "Tout voir" : "See all"); all.type = "button";
    all.onclick = () => { closeAll(); options.go({ page: "notifications" }); };
    foot.append(all);
    if (options.requests?.()) { const mine = h(doc, "button", "nf-pall nf-mine", F ? "Mes demandes" : "My requests"); mine.type = "button"; mine.onclick = () => { closeAll(); options.openRequests(); }; foot.append(mine); }
    panel.append(list, foot);
    doc.body.append(panel); bell.panel = panel; button.setAttribute("aria-expanded", "true");
    const r = button.getBoundingClientRect(), w = doc.defaultView.innerWidth;
    if (w <= 640) Object.assign(panel.style, { left: "0", right: "0", width: "auto", top: r.bottom + 6 + "px" });
    else Object.assign(panel.style, { width: "400px", top: r.bottom + 6 + "px", left: Math.max(8, r.left + 400 > w - 8 ? r.right - 400 : r.left) + "px" });
    // Opening the panel reads the lines it shows; their dots stay until it closes.
    if (lines.some((g) => g.new)) {
      await options.call("notifications/seen", { ids: lines.flatMap((g) => g.ids) });
      await options.changed();
    }
  }
  // options: {doc, call(path, body), go(target), lang(), requests() -> bool, openRequests(), changed()}
  function mount(button, options) {
    const doc = options.doc || document, bell = { button, doc, panel: null, options };
    bells.push(bell);
    button.innerHTML = BELL; button.setAttribute("aria-haspopup", "dialog"); button.setAttribute("aria-expanded", "false");
    button.onclick = (event) => { event.stopPropagation(); Promise.resolve(toggle(bell)).catch((error) => options.fail?.(error)); };
    doc.addEventListener("keydown", (event) => { if (event.key === "Escape" && bell.panel) { closeAll(); button.focus(); } });
    doc.addEventListener("click", (event) => { if (bell.panel && !bell.panel.contains(event.target) && !button.contains(event.target)) closeAll(); });
    // A click inside another frame (Paramètres, Torrents, Médias…) is outside too.
    doc.defaultView.addEventListener("blur", () => { if (bell.panel) closeAll(); });
    paint(latest);
    return bell;
  }
  window.TLBell = { mount, paint, closeAll, count: () => latest.unread };
})();
