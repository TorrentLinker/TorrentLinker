"use strict";
/* Shared by the cards of Notifications and Connections that talk to the newer backends (webhooks,
   subtitles, media servers, Usenet clients, IRC announces). Each call goes through the
   "connections-api" message of the host page, which forwards it to the route of the same name. */
const connectionApi = (path, body, method) =>
  request("connections-api", { path, body, method: method || (body === undefined ? "GET" : "POST") });
function infoNode(text, label) {
  const holder = document.createElement("span");
  holder.innerHTML = TLInfo.html(text, label);
  return holder.firstChild;
}
// A card heading followed by its ⓘ.
function headingInfo(card, text, label) {
  const title = card.querySelector("h3");
  title.append(" ", infoNode(text, label));
}
// A labelled field whose label carries its ⓘ.
function labelledInfo(text, input, info) {
  const wrapper = element("label", undefined, "settings-field");
  input.setAttribute("aria-label", text);
  const caption = element("span", text);
  caption.append(" ", infoNode(info));
  wrapper.append(caption, input);
  return wrapper;
}
function plainCard(title, info) {
  const card = element("section", undefined, "settings-card connection-card");
  card.append(element("h3", title));
  if (info) headingInfo(card, info);
  return card;
}
const dayTime = (seconds) => new Date(seconds * 1000).toLocaleString(language, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
function ago(seconds) {
  const gap = Math.max(0, Date.now() / 1000 - seconds);
  if (gap < 90) return say("just now", "à l’instant");
  if (gap < 5400) return say(`${Math.round(gap / 60)} min ago`, `il y a ${Math.round(gap / 60)} min`);
  if (gap < 129600) return say(`${Math.round(gap / 3600)} h ago`, `il y a ${Math.round(gap / 3600)} h`);
  return say(`${Math.round(gap / 86400)} d ago`, `il y a ${Math.round(gap / 86400)} j`);
}
