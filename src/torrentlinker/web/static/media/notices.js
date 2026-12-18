"use strict";
/* Médias' bell: the shared component (panel/bell.js) in Médias' own top bar, where the Requests bell was. The host
   counts the unread lines (environment.unread_notices) and opens the pages a line leads to; "Mes demandes" opens
   the requests drawer of requests.js, here. Web only: the desktop app has no notifications. */
function noticesApply() {
  const on = environment.mode === "web" && !!environment.notices, unread = on ? environment.unread_notices || 0 : 0;
  $("media-notice-bell").hidden = !on;
  TLBell.paint({unread, groups: []});
  // On a phone the bell is in the ☰ menu: ☰ carries a dot while anything is unread.
  $("media-navigation").classList.toggle("has-activity", unread > 0);
}
// "Mes demandes" is for those who ask: a Member with a Request or Wish Permission, and an account with household asks.
const noticesRequests = () => typeof requestsShown === "function" && requestsShown() && (requestPermission("request") || requestPermission("wish") || !!state.setup.asks);
TLBell.mount($("media-notice-bell"), {
  call: api, lang: () => language, requests: noticesRequests,
  go: target => {
    if (target.drawer && noticesRequests()) { if ($("media-requests").hidden) guard(requestsOpen); return; }
    return guard(() => host("notice-go", {target}));
  },
  openRequests: () => { if ($("media-requests").hidden) guard(requestsOpen); },
  changed: () => host("notices"),
  fail: error => toast(error.message, "bad"),
});
