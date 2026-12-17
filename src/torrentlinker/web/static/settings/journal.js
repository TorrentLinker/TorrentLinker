"use strict";
// Settings > Journal (Owner only): what the app logged, its slow pages, jobs and Members' reports,
// and "Signaler un problème". Short labels; the details sit behind the ⓘ.
const JR_KINDS = () => [["", say("All", "Tout")], ["error", say("Errors", "Erreurs")], ["slow", say("Slow pages", "Pages lentes")], ["job", say("Tasks", "Tâches")], ["report", say("Reports", "Signalements")]];
const JR_ROUTES = () => [
  [/^\/api\/requests/, say("Requests", "Demandes")],
  [/^\/api\/media/, say("Media", "Médias")],
  [/^\/api\/torrents/, "Torrents"],
  [/^\/api\/jobs/, say("Tasks", "Tâches")],
  [/^\/api\/settings/, say("Settings", "Paramètres")],
  [/^\/api\/(search|zen)/, say("Search", "Recherche")],
  [/^\/api\/files/, say("Files", "Fichiers")],
];
const jrInfo = (text) => { const s = element("span"); s.innerHTML = TLInfo.html(text, say("More info", "Plus d’infos")); return s.firstChild; };
const jrCall = (path, body, method) => request("journal", { path, body, method: method || (body === undefined ? "GET" : "POST") });
const jrLocale = () => (language === "fr" ? "fr-FR" : "en-GB");
const jrTime = (t, now) => {
  const d = new Date(t * 1000), n = new Date(now * 1000);
  const hm = d.toLocaleTimeString(jrLocale(), { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === n.toDateString() ? hm : d.toLocaleDateString(jrLocale(), { day: "2-digit", month: "2-digit" }) + " " + hm;
};
const jrStatus = (s) => ({ completed: say("done", "terminée"), running: say("running", "en cours"), failed: say("failed", "échouée"), cancelled: say("cancelled", "annulée"), queued: say("waiting", "en attente"), partial: say("partial", "partielle"), interrupted: say("interrupted", "interrompue") })[s] || s;
const jrSeconds = (s) => s.toLocaleString(jrLocale(), { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " s";
const jrDownload = (name, text) => {
  if (environment.mode !== "web") return request("save-text", { name, text });
  const a = element("a"); a.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};
const jrOpen = (url) => environment.mode === "web" ? window.open(url, "_blank", "noopener") : request("open-url", { url });
const jrReport = (start = {}) => TLReport.open({ member: false, call: jrCall, save: jrDownload, open: jrOpen, fail: (error) => guard(() => { throw error; }), ...start });
async function settingsJournal(root) {
  root.className = "jr";
  const lang = language === "en" ? "en" : "fr";
  let kind = "", q = "", shown = 12, data = await jrCall(`journal?lang=${lang}`), open = new Set(), timer = 0, confirming = false;
  const load = async () => { shown = 12; data = await jrCall(`journal?lang=${lang}&kind=${encodeURIComponent(kind)}&q=${encodeURIComponent(q)}`); draw(); };
  const download = async () => { const r = await jrCall("journal/download"); await jrDownload(r.name, r.text); };
  function actions() {
    const bar = element("div", undefined, "jr-actions");
    const report = element("button", say("Report a problem", "Signaler un problème"), "primary"); report.type = "button";
    report.onclick = () => guard(() => jrReport());
    const dl = button(say("Download the logs", "Télécharger les journaux"), download);
    const clear = confirming ? element("span", undefined, "jr-confirm") : button(say("Clear", "Effacer"), () => { confirming = true; draw(); });
    if (confirming) {
      const yes = element("button", say("Clear the journal", "Effacer le journal"), "danger"), no = element("button", say("Cancel", "Annuler")); yes.type = no.type = "button";
      yes.onclick = () => guard(async () => { await jrCall("journal/clear", {}); confirming = false; await load(); });
      no.onclick = () => { confirming = false; draw(); };
      clear.append(element("span", say("Clear everything?", "Tout effacer ?")), yes, no);
    }
    const sw = element("label", undefined, "jr-switch");
    const box = element("input"); box.type = "checkbox"; box.setAttribute("role", "switch"); box.checked = !!data.verbose_until;
    box.onchange = () => guard(async () => { await jrCall("journal/verbose", { on: box.checked }); await load(); });
    const left = element("span", undefined, "jr-remaining muted");
    const tick = () => {
      const s = Math.max(0, Math.round(data.verbose_until - Date.now() / 1000));
      left.textContent = data.verbose_until ? say(`${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s left`, `reste ${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`) : "";
      if (data.verbose_until && s === 0) { clearInterval(timer); guard(load); }
    };
    tick(); clearInterval(timer); if (data.verbose_until) timer = setInterval(() => (root.isConnected ? tick() : clearInterval(timer)), 1000);
    sw.append(box, element("span", say("Detailed journal · 1 h", "Journal détaillé · 1 h")), jrInfo(say("Records more details for one hour, then switches itself off. Useful to understand a problem that keeps coming back.", "Enregistre plus de détails pendant une heure, puis s’éteint tout seul. Utile pour comprendre un problème qui revient.")), left);
    bar.append(report, dl, jrInfo(say("The complete file, as it is recorded. It may contain titles and paths: read it before sharing it. For a cleaned report, use “Report a problem”.", "Fichier complet, tel qu’il est enregistré. Il peut contenir des noms de titres et des chemins : relisez-le avant de le partager. Pour un rapport nettoyé, utilisez « Signaler un problème».")), clear, sw);
    return bar;
  }
  function filters() {
    const bar = element("div", undefined, "jr-filters");
    const pills = element("div", undefined, "jr-pills"); pills.setAttribute("role", "group"); pills.setAttribute("aria-label", say("Filter", "Filtrer"));
    for (const [key, label] of JR_KINDS()) {
      const b = element("button", undefined, "jr-pill"); b.type = "button"; b.setAttribute("aria-pressed", String(kind === key));
      b.append(label + " ", element("small", String(data.counts[key || "all"] ?? 0)));
      b.onclick = () => guard(() => { kind = key; return load(); });
      pills.append(b);
    }
    const search = element("input"); search.type = "search"; search.placeholder = say("Search", "Rechercher"); search.value = q; search.setAttribute("aria-label", say("Search the journal", "Rechercher dans le journal"));
    let wait = 0; search.oninput = () => { clearTimeout(wait); wait = setTimeout(() => guard(async () => { q = search.value; await load(); document.getElementById("jr-search")?.focus(); }), 250); };
    search.id = "jr-search";
    const size = String(data.size_mb).replace(".", language === "fr" ? "," : ".");
    bar.append(pills, search, jrInfo(say(`The journal keeps ${data.retention.days} days at most and ${data.retention.max_mb} MB at most, in files that rotate: the oldest are replaced. It is now at ${size} MB.`, `Le journal garde ${data.retention.days} jours au plus et ${data.retention.max_mb} Mo au maximum, en fichiers qui tournent : les plus anciens sont remplacés. Il est actuellement à ${size} Mo.`)));
    return bar;
  }
  function detail(e) {
    const box = element("div", undefined, "jr-detail");
    if (e.kind === "slow") {
      const head = element("div", undefined, "jr-detail-head");
      head.append(element("b", say("What was the app doing?", "Que faisait l’application ?")), jrInfo(say("When this page took more than 2 seconds, this is what each background task was doing. It helps to find what blocks.", "Au moment où cette page a mis plus de 2 secondes, voici ce que faisait chaque tâche en arrière-plan. Cela aide à trouver ce qui bloque.")));
      box.append(head);
      if (!e.threads.length) box.append(element("small", say("No snapshot for this page: one is taken at most every 10 seconds.", "Pas d’instantané pour cette page : un seul est pris toutes les 10 secondes au plus."), "muted"));
      const list = element("div", undefined, "jr-threads");
      e.threads.forEach((t) => {
        const row = element("div", undefined, "jr-thread");
        row.append(element("b", t.thread), element("code", t.frames.join(" → ")), element("small", t.file, "muted"));
        if (t.waiting) row.append(element("span", say("waits for a lock", "attend un verrou"), "jr-wait"));
        list.append(row);
      });
      if (e.threads.length) box.append(list);
    } else if (e.kind === "error") {
      box.append(element("p", e.text), element("small", say(`Seen ${e.count} times · ${e.where.join(", ")}`, `Vu ${e.count} fois · ${e.where.join(", ")}`), "muted"));
    } else if (e.kind === "job") {
      box.append(element("small", `${say("Task", "Tâche")} « ${e.raw} » · ${jrStatus(e.status)}${e.detail ? " · " + e.detail : ""}`, "muted"));
    } else if (e.kind === "report") {
      const dl = element("dl", undefined, "jr-report");
      for (const [k, v] of [[say("What happened", "Ce qui s’est passé"), e.what], [say("What was expected", "Ce qui était attendu"), e.expected || "–"], [say("When", "Quand"), jrTime(e.when, data.now)]]) dl.append(element("dt", k), element("dd", v));
      box.append(dl);
      const acts = element("div", undefined, "jr-own-actions");
      acts.append(element("b", say("The member’s latest actions", "Dernières actions du membre")));
      const ul = element("ul"); for (const a of e.actions) ul.append(element("li", `${a.title}${a.year ? " (" + a.year + ")" : ""} · ${a.state === "available" ? say("available", "disponible") : say("waiting", "en attente")}`));
      acts.append(ul); box.append(acts);
      if (e.state !== "done") {
        const row = element("div", undefined, "jr-report-actions");
        const fwd = element("button", say("Add the logs and forward", "Ajouter les journaux et transférer"), "primary"); fwd.type = "button";
        fwd.onclick = () => guard(() => jrReport({ what: e.what, expected: e.expected, when: e.when, step: 2 }));
        row.append(fwd, button(say("Mark as handled", "Marquer comme traité"), async () => { await jrCall(`journal/reports/${e.report}/done`, {}); await load(); }),
          jrInfo(say("Forwarding opens the report with the member’s description already filled in; you add the logs and check before sending. Marking it handled tells the member.", "Transférer ouvre le rapport avec la description du membre déjà remplie ; vous ajoutez les journaux et vérifiez avant d’envoyer. Marquer comme traité prévient le membre.")));
        box.append(row);
      }
    }
    return box;
  }
  function row(e) {
    const wrap = element("div", undefined, `jr-entry kind-${e.kind}${e.state === "done" ? " done" : ""}`);
    const head = element("button", undefined, "jr-row"); head.type = "button";
    const on = open.has(e.id); head.setAttribute("aria-expanded", String(on));
    const chip = { error: say("Error", "Erreur"), slow: say("Slow page", "Page lente"), job: say("Task", "Tâche"), report: say("Report", "Signalement") }[e.kind];
    const mapped = e.kind === "slow" ? JR_ROUTES().find(([re]) => re.test(e.route)) : null;
    const main = e.kind === "slow" ? (mapped ? mapped[1] : `${e.method} ${e.route}`) : e.kind === "job" ? e.job : e.kind === "report" ? `${e.from} · ${e.what}` : e.text;
    const meta = e.kind === "slow" ? jrSeconds(e.seconds) : e.kind === "job" ? jrStatus(e.status) : e.kind === "report" ? (e.state === "done" ? say("handled", "traité") : say("new", "nouveau")) : e.count > 1 ? `×${e.count}` : "";
    head.append(element("time", jrTime(e.at, data.now), "muted"), element("span", chip, "jr-chip"), element("span", main, "jr-main"), element("span", meta, "jr-meta"), element("span", on ? "▾" : "▸", "jr-caret"));
    if (mapped) head.querySelector(".jr-main").append(element("code", `${e.method} ${e.route}`, "jr-route"));
    head.onclick = () => { on ? open.delete(e.id) : open.add(e.id); draw(); };
    wrap.append(head);
    if (on) wrap.append(detail(e));
    return wrap;
  }
  function draw() {
    const list = element("div", undefined, "jr-list");
    if (!data.entries.length) list.append(element("p", say("Nothing to show.", "Rien à afficher."), "muted jr-empty"));
    for (const e of data.entries.slice(0, shown)) list.append(row(e));
    if (data.entries.length > shown) { const more = element("button", say(`Show more (${data.entries.length - shown})`, `Afficher plus (${data.entries.length - shown})`), "jr-more"); more.type = "button"; more.onclick = () => { shown += 20; draw(); }; list.append(more); }
    root.replaceChildren(actions(), filters(), list);
  }
  draw();
}
