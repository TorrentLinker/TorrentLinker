"use strict";
const searchFrame = document.createElement("iframe");
searchFrame.id = "search-frame";
searchFrame.title = "Search and download queue";
lazyFrame(searchFrame, "static/search/view.html");
searchFrame.style.cssText =
  "width:100%;border:0;display:block";
$("view-search").append(searchFrame);
function searchEnvironment() {
  const active =
    ["search", "queue"].includes(state.view) && !$("workspace").hidden;
  if (active) {
    if ($("view-search").hidden) $("view-search").hidden = false;
    if (!$("view-queue").hidden) $("view-queue").hidden = true;
  }
  searchFrame.contentWindow?.postMessage(
    {
      type: "search-environment",
      value: {
        mode: "web",
        indexer: state.setup?.indexer_url,
        language,
        client: state.clientId,
        adult: !!state.setup?.adult_content,
        active,
        page: state.view === "queue" ? "queue" : "search",
        theme: document.documentElement.dataset.theme || "dark",
      },
    },
    location.origin,
  );
}
// A hand-off to the search page (a Feeds torrent's details) waits for a frame that has not loaded yet.
let searchQueueRevision = "";
let searchLoaded = false, searchPendingDetail = null;
function searchOpenDetail(row) {
  if (searchLoaded) searchFrame.contentWindow.postMessage({ type: "search-open-detail", row }, location.origin);
  else searchPendingDetail = row;
}
function loadSearchPage() {
  searchEnvironment();
}
function loadQueue() {
  searchEnvironment();
}
function searchRetranslate() {
  searchEnvironment();
}
window.addEventListener("message", async (e) => {
  if (e.source !== searchFrame.contentWindow || e.origin !== location.origin)
    return;
  const m = e.data;
  if (m?.type === "search-ready") {
    searchLoaded = true;
    searchEnvironment();
    if (searchPendingDetail) searchOpenDetail(searchPendingDetail);
    searchPendingDetail = null;
    return;
  }
  if (m?.type !== "search-request") return;
  try {
    if ($("workspace").hidden) throw Error("Sign in first.");
    if (m.path === "state" && !["search", "queue"].includes(state.view))
      throw Error(say("Search is inactive.", "La recherche est inactive."));
    const body = { ...m.body };
    if (body._client !== state.clientId)
      throw Error("The target client changed.");
    delete body._client;
    let value = { ok: true };
    if (m.path === "forecast" && document.documentElement.dataset.members === "true") {
      const query = "?client_id=" + encodeURIComponent(state.clientId);
      const [storage, review] = await Promise.all([
        api("requests/storage-options" + query), api("requests/review" + query)
      ]);
      const reservations = review.margin.reservations || [];
      const covered = new Set(reservations.flatMap(r => r.request_ids));
      value = {storage, margin:review.margin, reservations,
        missing:review.requests.filter(r => r.state === "pending" && !covered.has(r.id)).length};
    } else if (m.path === "preferences") {
      value = {};
      for (const key of ["tl-search-density", "tl-search-posters"]) {
        if (typeof body[key] === "string") localStorage.setItem(key, body[key]);
        value[key] = localStorage.getItem(key);
      }
    } else if (m.path === "navigate") {
      if (!["search", "queue"].includes(body.page))
        throw Error("Invalid page.");
      await navigate(body.page);
    } else if (m.path === "feed-queue") {
      await feedEnqueue(body.hashes);
    } else if (m.path === "subscribe") await editFeed(null, body.query);
    else if (m.path === "torrents") await navigate("torrents");
    else if (m.path === "browse" && window.tlDesktop)
      value = { selected: await tlDesktop.choose(body.path || "") };
    else
      value = await api(
        "search/workspace/" +
          encodeURIComponent(m.path) +
          "?client_id=" +
          encodeURIComponent(state.clientId),
        body,
      );
    if (m.path === "state" && state.view === "queue") {
      const queued = JSON.stringify([state.clientId, value.rows.filter(r => r.status === "queued").map(r => r.key)]);
      if (queued !== searchQueueRevision) {
        searchQueueRevision = queued;
        guard(loadZenPlan);
      }
    }
    if (m.path === "job" && value.job) locallyTrackedJobs.add(value.job);
    searchFrame.contentWindow?.postMessage(
      { type: "search-response", id: m.id, value },
      location.origin,
    );
  } catch (error) {
    searchFrame.contentWindow?.postMessage(
      { type: "search-response", id: m.id, error: error.message },
      location.origin,
    );
  }
});
window.addEventListener("resize", searchEnvironment);
document.addEventListener("tl-language-changed", searchEnvironment);
new MutationObserver(searchEnvironment).observe(document.documentElement, {
  attributes: true,
  attributeFilter: ["data-theme"],
});
new MutationObserver(() => {
  if (!["search", "queue"].includes(state.view)) searchEnvironment();
}).observe($("workspace"), { attributes: true, attributeFilter: ["hidden"] });

new MutationObserver(searchEnvironment).observe($("view-search"), {
  attributes: true,
  attributeFilter: ["hidden"],
});
