"use strict";
// Notifications: the bell of the top bar (panel/bell.js is the component, shared with Médias), the page, and where a line leads.
const noticeState = {unread: 0};
const noticeShown = () => !!state.setup?.members_enabled && !!state.actor && !state.actor.viewer;
// "Mes demandes" (Médias' drawer) is for those who ask: Members with a Request or Wish Permission, and an account with household asks.
const noticeRequests = () => noticeShown() && (state.actor.asks || (signedInMember() && ["request", "wish"].some(name => (state.actor.permissions || []).includes(name))));
const noticeFrame = () => $("media-frame")?.contentWindow;
async function refreshNotices() {
  const button = $("notice-count"), shown = noticeShown();
  button.hidden = !shown;
  const data = shown ? await api("notifications") : {unread: 0, groups: []};
  noticeState.unread = data.unread;
  TLBell.paint(data);
  // On a phone the bell is in the ☰ menu: ☰ carries a dot while anything is unread, the menu entry the count.
  $("navigation-toggle").classList.toggle("has-activity", data.unread > 0);
  shellEnvironment();
  if (typeof mediaEnvironment === "function") mediaEnvironment();
}
// Médias' requests drawer, from the bell's "Mes demandes" (it opens Médias first when needed).
async function noticeMyRequests() {
  if (state.view !== "media") await navigate("media");
  for (let i = 0; i < 50 && !(noticeFrame()?.requestsOpen && noticeFrame().document.getElementById("media-requests")); i++) await new Promise(done => setTimeout(done, 100));
  const frame = noticeFrame();
  if (frame?.document.getElementById("media-requests").hidden) await frame.requestsOpen();
}
// Where a line leads: the page where its reader acts.
async function noticeGo(target) {
  if (!target) return;
  if (target.page === "setup") return navigate("setup", target.section);
  if (target.page === "requests") { requestReview.focus = {ask: target.ask || "", request: target.request || ""}; return navigate("requests"); }
  if (target.page === "media") return target.drawer ? noticeMyRequests() : navigate("media");
  if (target.replacements) {
    await navigate("torrents");
    await shellSelectClient("all");
    torrentsCommand = {id: ++torrentsSequence, replacements: true};
    return torrentsEnvironment();
  }
  return navigate(target.page);
}
TLBell.mount($("notice-count"), {call: api, go: target => guard(() => noticeGo(target)), lang: () => language, requests: noticeRequests, openRequests: () => guard(noticeMyRequests), changed: refreshNotices, fail: error => toast(error.message, "bad")});
setInterval(() => {if (!$("workspace").hidden) refreshNotices().catch(() => {});}, 30000);

const noticeFilter = {key: "all"};
const noticeCategories = () => [["all", say("All", "Tout")], ["requests", say("Requests", "Demandes")], ["members", say("Members", "Membres")], ["torrents", "Torrents"], ["system", say("System", "Système")]];
function noticeDay(seconds) {
  const midnight = time => { const d = new Date(time); d.setHours(0, 0, 0, 0); return d.getTime(); };
  const diff = Math.round((midnight(Date.now()) - midnight(seconds * 1000)) / 86400000);
  if (diff === 0) return say("Today", "Aujourd’hui");
  if (diff === 1) return say("Yesterday", "Hier");
  return new Date(seconds * 1000).toLocaleDateString(TLNotices.locale(language), {weekday: "long", day: "numeric", month: "long"});
}
async function loadNotifications() {
  const data = await api("notifications"), root = $("view-notifications");
  noticeFilter.key = "all";
  root.replaceChildren();
  // A Member holds no Members, Torrents or System lines of the Owner's: only the chips that can have lines.
  const shown = noticeCategories().filter(([key]) => key === "all" || key === "requests" || (state.actor?.owner ? true : data.groups.some(g => g.category === key)));
  const wrap = requestNode("div", undefined, "nf"), bar = requestNode("div", undefined, "nf-bar"), pills = requestNode("div", undefined, "nf-pills");
  pills.setAttribute("role", "group"); pills.setAttribute("aria-label", say("Filter", "Filtrer"));
  const list = requestNode("div", undefined, "nf-list");
  function draw() {
    list.replaceChildren();
    const rows = data.groups.filter(g => noticeFilter.key === "all" || g.category === noticeFilter.key);
    if (!rows.length) { list.append(requestNode("p", data.groups.length ? say("No notifications in this category.", "Aucune notification dans cette catégorie.") : say("No notifications yet.", "Aucune notification pour le moment."), "muted nf-empty")); return; }
    let day = "";
    for (const g of rows) {
      const label = noticeDay(g.created);
      if (label !== day) { day = label; list.append(requestNode("h3", label, "nf-day")); }
      list.append(noticeEntry(g));
    }
  }
  for (const [key, label] of shown) {
    const chip = requestNode("button", undefined, "nf-pill"); chip.type = "button"; chip.dataset.cat = key;
    chip.setAttribute("aria-pressed", String(key === noticeFilter.key));
    chip.append(label + " ", requestNode("small", String(data.groups.filter(g => key === "all" || g.category === key).length)));
    chip.onclick = () => { noticeFilter.key = key; draw(); for (const other of pills.children) other.setAttribute("aria-pressed", String(other.dataset.cat === key)); };
    pills.append(chip);
  }
  const help = document.createElement("span");
  help.innerHTML = TLInfo.html(say(`Read notifications are removed after ${data.retention_days} days.`, `Les notifications lues sont supprimées au bout de ${data.retention_days} jours.`), say("More info", "Plus d’infos"));
  const settings = requestNode("button", say("Notification settings", "Paramètres des notifications"), "nf-settings");
  settings.onclick = event => guard(() => navigate("setup", "notifications"), event.currentTarget);
  bar.append(pills, help.firstChild, settings);
  draw(); wrap.append(bar, list); root.append(wrap);
  // Opening the page reads what it shows; the dots stay until the next visit.
  const fresh = data.groups.filter(g => g.new).flatMap(g => g.ids);
  if (fresh.length) { await api("notifications/seen", {ids: fresh}); await refreshNotices(); }
}
function noticeEntry(g) {
  const words = TLNotices.words(g, language), entry = requestNode("div", undefined, "nf-entry"), row = requestNode("div", undefined, "nf-row");
  entry.dataset.group = g.id;
  const dot = requestNode("span", undefined, "nf-dot" + (g.new ? " on" : ""));
  if (g.new) { dot.setAttribute("role", "img"); dot.setAttribute("aria-label", say("New", "Nouveau")); }
  const open = requestNode("button", undefined, "nf-open"); open.type = "button";
  open.append(requestNode("b", words.who), requestNode("span", words.text, "nf-what"));
  open.onclick = () => guard(() => noticeGo(g.target));
  const meta = requestNode("span", undefined, "nf-meta");
  if (words.pill) meta.append(requestNode("span", words.pill, "nf-state"));
  meta.append(requestNode("time", TLNotices.hour(g.created), "nf-time"));
  const caret = requestNode("button", undefined, "nf-caret"); caret.type = "button"; caret.hidden = g.items.length < 2;
  caret.setAttribute("aria-expanded", "false"); caret.setAttribute("aria-label", say("Show the detail", "Voir le détail"));
  caret.onclick = () => {
    const was = caret.getAttribute("aria-expanded") === "true";
    caret.setAttribute("aria-expanded", String(!was));
    entry.querySelector(".nf-items")?.remove();
    if (was) return;
    const items = requestNode("ul", undefined, "nf-items");
    for (const item of g.items) {
      const li = requestNode("li", undefined, "nf-item"), title = requestNode("button", item.title); title.type = "button";
      title.onclick = () => guard(() => noticeGo(g.target));
      li.append(title, requestNode("small", TLNotices.noteLabel(language, item.note)));
      if (item.state) li.append(requestNode("span", TLNotices.stateLabel(language, item.state), "nf-state"));
      items.append(li);
    }
    entry.append(items);
  };
  row.append(dot, open, meta, caret); entry.append(row);
  return entry;
}
async function notificationsLogout() {
  if (!("serviceWorker" in navigator)) return;
  const registration = await navigator.serviceWorker.getRegistration();
  const subscription = await registration?.pushManager.getSubscription();
  if (subscription) {
    await api("notifications/subscription", {endpoint: subscription.endpoint}, "DELETE").catch(() => {});
    await subscription.unsubscribe();
  }
  $("notice-count").hidden = true;
}
