"use strict";
// What a panel does with "Radarr (Films) manages this folder." (HTTP 409, #241): a confirm dialog
// naming the owner, Cancel by default, that sends the same request again with override: true.
const TLOverride = (() => {
  const refusal = (e) => /^(.+?) (?:manages this folder|gère ce dossier)\.?$/.exec(String(e?.message ?? e));
  const french = () => {
    try { return (parent.document.documentElement.lang || document.documentElement.lang || "fr") === "fr"; } catch { return true; }
  };
  const say = (en, fr) => (french() ? fr : en);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  function dialog(owner, again) {
    const d = document.createElement("dialog");
    d.className = "tl-guard-dialog";
    const note = say(
      "This action touches a folder that a connected app manages. It is done once only: the protection stays on afterwards.",
      "Cette action touche un dossier qu’un logiciel connecté gère. Elle n’est faite qu’une fois : la protection reste active ensuite.",
    );
    d.innerHTML = `<h2>${esc(say(`${owner} manages this folder.`, `${owner} gère ce dossier.`))}</h2>
      <p class="row">${esc(say("Do it anyway, this once?", "Le faire quand même, cette fois ?"))} ${TLInfo.html(note, say("Details", "Détails"))}</p>
      <div class="foot"><button type="button" class="cancel" autofocus>${esc(say("Cancel", "Annuler"))}</button><button type="button" class="danger go">${esc(say("Do it anyway", "Le faire quand même"))}</button></div>`;
    d.querySelector(".cancel").onclick = () => d.close();
    d.querySelector(".go").onclick = () => { d.close(); again(); };
    d.addEventListener("close", () => d.remove());
    document.body.append(d);
    d.showModal();
  }
  // True when the error is such a refusal and the dialog was opened; `again` resends the request.
  function offer(error, again) {
    const found = refusal(error);
    if (!found) return false;
    dialog(found[1], again);
    return true;
  }
  return { offer, refused: (e) => !!refusal(e) };
})();
