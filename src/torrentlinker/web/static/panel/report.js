"use strict";
// "Signaler un problème": the report builder (Owner: Décrire > Vérifier > Envoyer) and the Member's short
// form. The server cleans and builds the text; this only shows it, strikes lines and joins what is left, so
// the text shown in Vérifier is exactly the text that is exported. Needs the frame's say() and TLInfo.
(() => {
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const info = (t) => TLInfo.html(t, say("More info", "Plus d’infos"));
  const pad = (n) => String(n).padStart(2, "0");
  const localInput = (t) => { const d = new Date(t * 1000); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const locale = () => (say("en", "fr") === "fr" ? "fr-FR" : "en-GB");
  const fmtDate = (t) => new Date(t * 1000).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });
  const titleGone = () => `«${say("title removed", "titre retiré")}»`;
  const flat = (segs, noTitles) => segs.map((s) => (s.t === "title" && noTitles ? titleGone() : s.v)).join("");
  const html = (segs, noTitles) => segs.map((s) =>
    s.t === "rep" ? `<span class="rp-rep" title="${esc(say("Replaced", "Remplacé"))}">${esc(s.v)}</span>`
    : s.t === "title" ? (noTitles ? `<span class="rp-rep rp-rep-title">${esc(titleGone())}</span>` : `<mark class="rp-title">${esc(s.v)}</mark>`)
    : esc(s.v)).join("");

  let dlg, S, O;
  const dialog = () => {
    if (!dlg) {
      dlg = document.createElement("dialog"); dlg.id = "tl-report"; dlg.className = "rp-box";
      dlg.setAttribute("aria-label", say("Report a problem", "Signaler un problème"));
      document.body.append(dlg); dlg.addEventListener("close", () => { S = null; });
      // Esc first closes an open ⓘ box (info.js), and only the next Esc closes the dialog.
      let tipOpen = false;
      dlg.addEventListener("keydown", (e) => { if (e.key === "Escape") tipOpen = !!dlg.querySelector("#tl-tip:not([hidden])"); }, true);
      dlg.addEventListener("cancel", (e) => { if (tipOpen) { e.preventDefault(); tipOpen = false; } });
    }
    return dlg;
  };
  const steps = () => [say("Describe", "Décrire"), say("Check", "Vérifier"), say("Send", "Envoyer")];
  const head = () => `<div class="rp-head"><h2>${esc(say("Report a problem", "Signaler un problème"))}</h2><button type="button" class="rp-x" data-act="close" aria-label="${esc(say("Close", "Fermer"))}">✕</button></div>`;
  const stepper = () => O.member ? "" : `<ol class="rp-steps">${steps().map((s, i) => `<li ${S.step === i + 1 ? 'aria-current="step"' : ""} class="${S.step > i + 1 ? "done" : ""}"><span>${i + 1}</span>${s}</li>`).join("")}</ol>`;

  function step1() {
    const member = O.member;
    return `<div class="rp-body rp-form">
      <label>${esc(say("What happened", "Ce qui s’est passé"))}<textarea id="rp-what" rows="3">${esc(S.what)}</textarea></label>
      <label>${esc(say("What you expected", "Ce que vous attendiez"))}<textarea id="rp-expected" rows="2">${esc(S.expected)}</textarea></label>
      <label><span>${esc(say("When?", "Quand ?"))} ${info(say("Leave the current time if it just happened. ", "Laissez l’heure actuelle si le problème vient d’arriver. ") + (member ? say("The owner will look at their journal at that time.", "Le propriétaire regardera son journal à ce moment-là.") : say("The journal is read around that time.", "Le journal est lu autour de cette heure.")))}</span>
        <input id="rp-when" type="datetime-local" value="${localInput(S.when)}"></label>
      ${member ? `<div class="rp-actions-list"><b>${esc(say("Your latest actions", "Vos dernières actions"))} ${info(say("They are attached to help the owner. No log is sent, only this short list.", "Elles sont jointes pour aider le propriétaire. Aucun journal n’est envoyé, seulement cette courte liste."))}</b>
        <ul>${S.actions.map((a) => `<li><b>${esc(a.title)}</b>${a.year ? " (" + esc(a.year) + ")" : ""} <span class="muted">· ${a.state === "available" ? say("available", "disponible") : say("waiting", "en attente")} · ${fmtDate(a.created)}</span></li>`).join("") || `<li class="muted">${esc(say("No request yet.", "Aucune demande pour l’instant."))}</li>`}</ul></div>` : ""}
    </div>
    <div class="rp-foot"><button type="button" data-act="close">${esc(say("Cancel", "Annuler"))}</button>
      ${member ? `<button type="button" class="primary" data-act="send-owner">${esc(say("Send to the owner", "Envoyer au propriétaire"))}</button>` : `<button type="button" class="primary" data-act="to2">${esc(say("Next", "Suivant"))}</button>`}</div>`;
  }
  const dones = () => `<div class="rp-body rp-sent"><b>${esc(say("Sent to the owner", "Envoyé au propriétaire"))}</b><span class="muted">${esc(say("They will see your report in their journal.", "Il verra votre signalement dans son journal."))}</span></div><div class="rp-foot"><button type="button" class="primary" data-act="close">${esc(say("Close", "Fermer"))}</button></div>`;

  const allLines = () => S.blocks.flatMap((b) => b.lines);
  const reportText = () => S.blocks.map((b) => `## ${b.title}\n` + b.lines.filter((l) => !S.struck.has(l.id)).map((l) => flat(l.segs, S.noTitles)).join("\n")).join("\n\n") + "\n";
  function step2() {
    const lines = allLines(), reps = lines.reduce((n, l) => n + l.segs.filter((s) => s.t === "rep").length, 0), titles = lines.reduce((n, l) => n + l.segs.filter((s) => s.t === "title").length, 0);
    const struck = S.struck.size;
    return `<div class="rp-body">
      <div class="rp-tools">
        <button type="button" data-act="titles" aria-pressed="${S.noTitles}">${esc(S.noTitles ? say("Put the titles back", "Remettre les titres") : say("Remove all titles", "Retirer tous les titres"))}</button>
        <span class="rp-legend"><span class="rp-rep">«${esc(say("key removed", "clé retirée"))}»</span> ${esc(say("cleaned", "nettoyé"))} · <mark class="rp-title">${esc(say("Title", "Titre"))}</mark> ${esc(say("stays readable", "reste lisible"))}</span>
        <span class="muted rp-count">${reps} ${esc(say("cleaned", "nettoyés"))} · ${titles} ${esc(say("titles", "titres"))} · ${struck} ${esc(struck > 1 ? say("lines struck", "lignes barrées") : say("line struck", "ligne barrée"))}</span>
        ${info(say("Keys, passwords, passkeys, IP addresses and e-mails are removed, and paths shortened. Titles (films, series, torrents) stay readable so the problem can be understood: remove them all with one button, or strike a line with ✕. What you see here is exactly what will be sent.", "Les clés, mots de passe, passkeys, adresses IP et e-mails sont retirés, et les chemins raccourcis. Les titres (films, séries, torrents) restent lisibles pour que le problème se comprenne : retirez-les tous d’un bouton, ou barrez une ligne avec ✕. Ce que vous voyez ici est exactement ce qui sera envoyé."))}
      </div>
      <div class="rp-lines" role="list">${S.blocks.map((b) => `<div class="rp-section">${esc(b.title)}</div>` + b.lines.map((l) => `<div class="rp-line${S.struck.has(l.id) ? " struck" : ""}" role="listitem">
        <button type="button" class="rp-strike" data-line="${l.id}" aria-label="${esc(S.struck.has(l.id) ? say("Put this line back", "Remettre cette ligne") : say("Strike this line", "Barrer cette ligne"))}" title="${esc(S.struck.has(l.id) ? say("Put back", "Remettre") : say("Strike", "Barrer"))}">${S.struck.has(l.id) ? "↺" : "✕"}</button><span class="rp-text">${html(l.segs, S.noTitles)}</span></div>`).join("")).join("")}</div>
    </div><div class="rp-foot"><button type="button" data-act="to1">${esc(say("Back", "Retour"))}</button><button type="button" class="primary" data-act="to3">${esc(say("Next", "Suivant"))}</button></div>`;
  }
  function step3() {
    return `<div class="rp-body"><div class="rp-cards">
      <section class="rp-card"><h3>${esc(say("Export the file", "Exporter le fichier"))} ${info(say("Downloads the cleaned report, as you checked it. Nothing is sent: you attach it to your message yourself.", "Télécharge le rapport nettoyé, tel que vous l’avez vérifié. Rien n’est envoyé : vous le joignez vous-même à votre message."))}</h3>
        <button type="button" class="primary" data-act="export">${esc(say("Export the file", "Exporter le fichier"))}</button>${S.exported ? `<span class="rp-ok">✓ ${esc(S.file)}</span>` : ""}</section>
      <section class="rp-card"><h3>${esc(say("Open a GitHub issue", "Ouvrir un ticket GitHub"))} ${info(say("Opens an issue already filled in on TorrentLinker/TorrentLinker with your description. A GitHub link cannot hold the logs: attach the exported file to the issue.", "Ouvre un ticket déjà rempli sur TorrentLinker/TorrentLinker avec votre description. Un lien GitHub ne peut pas contenir les journaux : joignez le fichier exporté au ticket."))}</h3>
        <button type="button" data-act="github">${esc(say("Open a GitHub issue", "Ouvrir un ticket GitHub"))}</button>
        <span class="${S.opened ? "rp-ok" : "muted"}">${esc(S.opened ? say("✓ Issue opened · attach the file", "✓ Ticket ouvert · joignez le fichier") : say("Attach the exported file", "Joignez le fichier exporté"))}</span></section>
    </div></div><div class="rp-foot"><button type="button" data-act="to2">${esc(say("Back", "Retour"))}</button><button type="button" class="primary" data-act="close">${esc(say("Done", "Terminer"))}</button></div>`;
  }
  function draw() {
    const d = dialog(), keep = d.querySelector(".rp-lines")?.scrollTop || 0;
    d.classList.toggle("rp-tall", S.step === 2 && !S.sent);
    d.innerHTML = head() + stepper() + (S.sent ? dones() : S.step === 1 ? step1() : S.step === 2 ? step2() : step3());
    const l = d.querySelector(".rp-lines"); if (l) l.scrollTop = keep;
  }
  const read = () => {
    const g = (id) => dlg.querySelector(id);
    if (g("#rp-what")) { S.what = g("#rp-what").value; S.expected = g("#rp-expected").value; const t = Date.parse(g("#rp-when").value); if (!isNaN(t)) S.when = t / 1000; }
  };
  const lang = () => say("en", "fr");
  async function go(step) {
    read();
    if (step > 1 && !S.what.trim()) { dlg.querySelector("#rp-what")?.focus(); dlg.querySelector("#rp-what").classList.add("invalid"); return; }
    if (step === 2) {
      const r = await O.call("journal/report", { what: S.what, expected: S.expected, when: S.when, language: lang() }, "POST");
      S.blocks = r.blocks; S.file = r.file; S.github = r.github; S.struck = new Set();
    }
    S.step = step; draw();
  }
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("#tl-report [data-act], #tl-report [data-line]"); if (!b || !S) return;
    try {
      if (b.dataset.line !== undefined) { const id = +b.dataset.line; S.struck.has(id) ? S.struck.delete(id) : S.struck.add(id); draw(); return; }
      const a = b.dataset.act;
      if (a === "close") dlg.close();
      else if (a === "to1") go(1); else if (a === "to2") go(2); else if (a === "to3") { S.step = 3; draw(); }
      else if (a === "titles") { S.noTitles = !S.noTitles; draw(); }
      else if (a === "export") { await O.save(S.file, reportText()); S.exported = true; draw(); }
      else if (a === "github") { await O.open(S.noTitles ? S.github.no_titles : S.github.titles); S.opened = true; draw(); }
      else if (a === "send-owner") {
        read(); if (!S.what.trim()) { dlg.querySelector("#rp-what").classList.add("invalid"); return; }
        await O.call("reports", { what: S.what, expected: S.expected, when: S.when, language: lang() }, "POST");
        S.sent = true; draw();
      }
    } catch (error) { O.fail?.(error); }
  });
  // options: call(path, body, method), save(name, text), open(url), member, and a start (what, expected,
  // when, step) for a Member's report the owner forwards.
  window.TLReport = {
    async open(options) {
      O = options;
      S = { step: 1, what: options.what || "", expected: options.expected || "", when: options.when || Date.now() / 1000, struck: new Set(), noTitles: false, exported: false, opened: false, sent: false, actions: [] };
      if (O.member) S.actions = (await O.call("reports/recent-actions")).actions;
      draw(); dialog().showModal();
      if (options.step === 2) await go(2);
    },
  };
})();
