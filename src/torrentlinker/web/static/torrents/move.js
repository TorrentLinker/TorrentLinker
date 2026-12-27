"use strict";
// « Transférer… » when TorrentLinker's own client is one of the clients: the torrents go on there,
// their files staying where they are. Today's copy to another client stays one button away.
const moveWhy = {
  incomplete: () => t("pas encore complets", "not complete yet"),
  missing: () => t("fichiers introuvables pour TorrentLinker", "files TorrentLinker cannot find"),
  busy: () => t("en cours de vérification", "being checked"),
  there: () => t("déjà dans TorrentLinker", "already in TorrentLinker"),
  replacing: () => t("en cours de remplacement", "being replaced"),
  torrent: () => t("sans fichier .torrent : ce client ne le donne pas", "without a .torrent file: this client does not give it"),
  piece: () => t("un morceau du fichier ne correspond pas", "a piece of the file does not match"),
  size: () => t("un fichier n’a pas la bonne taille", "a file does not have the right size"),
  gone: () => t("retirés entre-temps", "removed in the meantime"),
  client: () => t("un des clients a refusé", "one of the clients refused"),
};
const moving = { review: null, state: null, items: [], full: false, timer: 0, drawn: "" };
const movePlural = (n, one, more) => `${count(n)} ${n < 2 ? one : more}`;
const moveTorrents = (n) => movePlural(n, "torrent", "torrents");
const moveTime = (s) =>
  s < 5400 ? `${Math.max(1, Math.round(s / 60))} min` : s < 129600 ? `${Math.round(s / 3600)} h` : movePlural(Math.round(s / 86400), t("jour", "day"), t("jours", "days"));
const moveNames = (from) => new Intl.ListFormat(lang === "fr" ? "fr" : "en").format(from.map(escape));
const moveLeft = (stay) => stay.reduce((sum, group) => sum + group.count, 0);

async function openTransfer() {
  const items = [...selected].map(itemOf), own = snapshot.own_client;
  if (!own || items.some((item) => item.client_id === own)) return copyTransfer();
  if (snapshot.moving?.state === "running") return openMove();
  moving.review = await request("move-review", { items });
  Object.assign(moving, { state: null, items, full: false });
  showMove();
}
async function openMove() {
  moving.review = null;
  moving.state = await request("move-state");
  showMove();
}
function showMove() {
  moving.drawn = "";
  const d = $("dialog");
  d.className = "move-dialog";
  d.onclose = () => { d.className = ""; d.onclose = null; clearTimeout(moving.timer); };
  drawMove();
  if (!d.open) d.showModal();
}
const moveOpen = () => $("dialog").open && $("dialog").classList.contains("move-dialog");
async function moveDo(action, body) {
  moving.state = await request(action, body);
  moving.review = null;
  if (moveOpen()) drawMove();
}
function drawMove() {
  const d = $("dialog"), s = moving.state, open = [...d.querySelectorAll("details")].map((x) => x.open), was = moving.drawn;
  d.innerHTML = moving.review ? moveAsk(moving.review) : s.state === "done" || s.state === "none" ? moveDone(s) : moveRunning(s);
  moving.drawn = moving.review ? "review" : s.state;
  if (was === moving.drawn) d.querySelectorAll("details").forEach((x, i) => (x.open = open[i] ?? x.open));
  const on = (id, act) => { if ($(id)) $(id).onclick = (event) => guard(async () => act(), event.currentTarget); };
  const close = () => d.close();
  on("move-close", close);
  on("move-cancel", close);
  on("move-copy", () => { close(); return copyTransfer(); });
  on("move-start", async () => {
    await moveDo("move-start", { items: moving.items, full: moving.full });
    selected.clear();
    manualSelection();
    render();
    await load(false);
  });
  on("move-pause", () => moveDo("move-pause"));
  on("move-continue", () => moveDo("move-continue"));
  on("move-drop", () => moveDo("move-drop"));
  on("move-again", () => moveDo("move-again"));
  d.querySelectorAll("[name=move-check]").forEach((input) => (input.onchange = () => { moving.full = input.value === "full"; }));
  clearTimeout(moving.timer);
  if (!moving.review && s.state === "running") moving.timer = setTimeout(moveTick, 1000);
  if (!moving.review && s.state === "done" && !s.seen) guard(async () => { moving.state = await request("move-seen"); await load(false); });
}
// Every second, only the figures change: a button is never replaced under the finger.
async function moveTick() {
  const before = moving.state;
  try {
    moving.state = await request("move-state");
  } catch {
    moving.state = before; // the next one will tell
  }
  if (!moveOpen() || moving.review) return;
  const s = moving.state;
  if (s.state !== before.state || moveLeft(s.stayed) !== moveLeft(before.stayed) || s.error !== before.error) return drawMove();
  $("move-count").textContent = `${count(s.done)} / ${count(s.total)}`;
  $("move-bar").value = s.done;
  $("move-left").textContent = moveRemains(s);
  $("move-now").textContent = moveNow(s);
  moving.timer = setTimeout(moveTick, 1000);
}
const moveHead = (title) => `<div class="transfer-heading"><h2>${title}</h2><button id="move-close" aria-label="${t("Fermer", "Close")}">✕</button></div>`;
// `named`: a few torrents are each shown with their reason, instead of counted by reason.
const moveStay = (title, groups, open, named) =>
  groups.length
    ? `<details class="move-stay" ${open ? "open" : ""}><summary>${title}</summary>${groups.map((g) => named && g.count <= 5 ? g.names.map((name) => `<p>${escape(name)}<br><small>${(moveWhy[g.why] || moveWhy.client)()}</small></p>`).join("") : `<p><b>${count(g.count)}</b> ${(moveWhy[g.why] || moveWhy.client)()}<br><small>${g.names.slice(0, 20).map(escape).join(", ")}${g.count > Math.min(g.names.length, 20) ? "…" : ""}</small></p>`).join("")}</details>`
    : "";
function moveReach(reach) {
  if (reach.state === "reached") return "";
  const text = reach.state === "behind"
    ? t("Derrière un VPN ou un proxy, personne ne peut se connecter à vous : vous partagerez moins.", "Behind a VPN or a proxy nobody can connect to you: you will share less.")
    : t(`Port ${reach.port} : personne ne s’est encore connecté de l’extérieur. Tant qu’il est fermé, vous partagerez moins.`, `Port ${reach.port}: nobody has connected from outside yet. While it is closed, you will share less.`);
  return `<p class="move-port">⚠ ${text}</p>`;
}
function moveAsk(r) {
  const from = moveNames(r.from), left = moveLeft(r.stay);
  const choice = (value, title, seconds, text) =>
    `<label class="move-choice"><input type="radio" name="move-check" value="${value}" ${moving.full === (value === "full") ? "checked" : ""}><span><b>${title}</b><small>${text}</small></span><em>≈ ${moveTime(seconds)}</em></label>`;
  return moveHead(t("Passer au client TorrentLinker", "Move to TorrentLinker’s client")) +
    `<p class="move-sum"><b>${moveTorrents(r.ready)}</b> ${t("de", "from")} ${from} · ${formatBytes(r.bytes)} ${TLInfo.html(t(`Un par un : TorrentLinker l’ajoute à l’arrêt et le vérifie, puis ${from} le suspend, TorrentLinker le partage, et ${from} l’oublie. Si une étape échoue, il reste dans ${from} et y reprend.`, `One by one: TorrentLinker adds it stopped and checks it, then ${from} pauses it, TorrentLinker shares it, and ${from} forgets it. If a step fails, it stays in ${from} and resumes there.`), t("Déroulement", "How it goes"))}</p>` +
    `<p class="muted">${t("Les fichiers restent où ils sont. Catégorie, tags, ratio et temps de partage sont gardés.", "The files stay where they are. Category, tags, ratio and seeding time are kept.")}</p>` +
    `<fieldset class="move-choices"><legend>${t("Vérification", "Check")}</legend>${choice("quick", t("Rapide", "Quick"), r.quick, t("Noms, tailles et quelques morceaux. Le reste est vérifié avant d’être envoyé.", "Names, sizes and a few pieces. The rest is checked before it is sent."))}${choice("full", t("Complète", "Full"), r.full, t("Relit tous les fichiers en entier.", "Reads every file in full."))}</fieldset>` +
    moveReach(r.reach) +
    moveStay(t(`${count(left)} ${left < 2 ? "reste" : "restent"} dans ${from}`, `${count(left)} ${left < 2 ? "stays" : "stay"} in ${from}`), r.stay, !r.ready) +
    `<div class="transfer-footer"><button id="move-copy" class="link">${t("Copier vers un autre client…", "Copy to another client…")}</button><span class="move-end"><button id="move-cancel">${t("Annuler", "Cancel")}</button><button id="move-start" class="primary" ${r.ready ? "" : "disabled"}>${t(`Passer ${moveTorrents(r.ready)}`, `Move ${moveTorrents(r.ready)}`)}</button></span></div>`;
}
const moveStayed = (s, open) => {
  const n = moveLeft(s.stayed), from = moveNames(s.from);
  return moveStay(t(`${count(n)} ${n < 2 ? "resté" : "restés"} dans ${from}`, `${count(n)} stayed in ${from}`), s.stayed, open, true);
};
const moveRemains = (s) => (s.state === "paused" ? t("Suspendu", "Paused") : `${t("reste", "left")} ≈ ${moveTime(s.left)}`);
const moveNow = (s) => (s.now ? `${t("Vérification", "Checking")} · ${s.now}` : "");
function moveRunning(s) {
  const paused = s.state === "paused";
  const error = s.error ? `<p class="move-port" role="alert">⚠ ${t(`${escape(s.error)} ne répond plus. Rien n’est perdu : continuez quand il est revenu.`, `${escape(s.error)} no longer answers. Nothing is lost: continue once it is back.`)}</p>` : "";
  return moveHead(t("Passage au client TorrentLinker", "Moving to TorrentLinker’s client")) +
    `<div class="transfer-progress"><div><strong id="move-count">${count(s.done)} / ${count(s.total)}</strong><span id="move-left">${moveRemains(s)}</span></div><progress id="move-bar" max="${s.total}" value="${s.done}"></progress></div>` +
    `<p class="muted move-now" id="move-now">${escape(moveNow(s))}</p>${error}${moveStayed(s, false)}` +
    `<div class="transfer-footer">${paused ? `<button id="move-drop" class="link">${t("Arrêter là", "Stop here")}</button>` : `<span class="muted">${t("Vous pouvez fermer : le passage continue.", "You can close this: the move goes on.")}</span>`}<span class="move-end">${paused ? `<button id="move-continue">${t("Continuer", "Continue")}</button>` : `<button id="move-pause">${t("Suspendre", "Pause")}</button>`}<button id="move-cancel" class="primary">${t("Fermer", "Close")}</button></span></div>`;
}
function moveDone(s) {
  const moved = s.moved || 0, stayed = s.stayed || [];
  return moveHead(t(movePlural(moved, "torrent passé", "torrents passés"), `${moveTorrents(moved)} moved`)) +
    (moved ? `<p>${t("TorrentLinker s’en occupe maintenant. Aucun fichier n’a bougé.", "TorrentLinker looks after them now. No file has moved.")}</p>` : "") +
    (stayed.length ? moveStayed(s, true) : "") +
    (s.default && moved ? `<p class="note">${t(`Les nouveaux téléchargements vont toujours dans ${escape(s.default)}, votre client par défaut.`, `New downloads still go to ${escape(s.default)}, your default client.`)}</p>` : "") +
    `<div class="transfer-footer"><span class="move-end">${stayed.length ? `<button id="move-again">${t("Réessayer", "Try again")}</button>` : ""}<button id="move-cancel" class="primary">${t("Fermer", "Close")}</button></span></div>`;
}
// The list's status line: how far it is, and the way back to it.
function moveStatus() {
  const m = snapshot.moving;
  if (!m) return "";
  const phone = phoneList.matches, name = phone ? t("Passage", "Move") : t("Passage à TorrentLinker", "Moving to TorrentLinker");
  const text = m.state === "done" ? (phone ? t("Passage terminé", "Move done") : t("Passage à TorrentLinker terminé", "Move to TorrentLinker done"))
    : m.state === "paused" ? `${name} ${t("suspendu", "paused")}`
    : `${name} ${phone ? `${Math.floor((m.done / Math.max(m.total, 1)) * 100)} %` : `${count(m.done)} / ${count(m.total)}`}`;
  return `<button id="move-status" class="link">${text}</button>`;
}
document.addEventListener("click", (event) => { if (event.target.id === "move-status") guard(openMove, event.target); });
