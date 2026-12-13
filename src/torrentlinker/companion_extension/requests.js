// Runs in the c411 tab's ISOLATED world. Session credentials and the CSRF token never leave it.
// The one write TorrentLinker makes to a c411 request: propose a torrent already published on
// c411 (POST /api/requests/{id}/fill). The Owner confirmed it in TorrentLinker. Fixed routes
// only; never turn arbitrary URLs into browser requests, never retry a fill.
// executeScript serializes only this function, so it must not use outer names.
export async function fillRequest(command) {
  let sending = false;
  const result = (outcome, reason, extra = {}) => ({
    id: command.id, accountId: command.accountId, status: extra.status || 0, outcome, reason, ...extra,
  });
  const retryAfter = (response) => {
    const raw = response.headers.get("retry-after") || "";
    const seconds = /^\d+$/.test(raw) ? Number(raw) : Math.ceil((Date.parse(raw) - Date.now()) / 1000);
    return Number.isFinite(seconds) ? Math.max(60, seconds) : 60;
  };
  const get = async (path) => {
    const response = await fetch(path, { credentials: "same-origin", redirect: "error",
      cache: "no-store", signal: AbortSignal.timeout(15000) });
    if (!response.ok) {
      const error = new Error("read"); error.status = response.status; error.response = response;
      throw error;
    }
    const body = await response.json();
    if (!body || typeof body !== "object" || body.error || body.success === false) throw new Error("schema");
    return body;
  };
  try {
    const id = command.fill?.requestId, hash = command.fill?.infohash;
    if (location.origin !== "https://c411.org") return result("refused", "origin");
    if (!Number.isSafeInteger(id) || id < 1 || id > 999999999 || !/^[a-f0-9]{40}$/.test(hash || ""))
      return result("refused", "schema");
    if (String((await get("/api/user/profile")).id) !== command.accountId) return result("refused", "account");
    const read = await get(`/api/requests/${id}`);
    const request = read.request;
    if (!request || String(request.id) !== String(id)) return result("refused", "schema");
    // Only an open request without a proposal can be filled; the page offers nothing else.
    if (request.status !== "open" || (read.proposal && ["pending", "accepted"].includes(read.proposal.status)))
      return result("refused", "closed");
    if (request.isAuthor === true) return result("refused", "own");
    // The torrent must already be published on c411.
    let torrent;
    try { torrent = await get(`/api/torrents/${hash}`); }
    catch (error) { if (error.status === 404) return result("refused", "unpublished"); throw error; }
    if (String(torrent.infoHash || torrent.infohash || "").toLowerCase() !== hash) return result("refused", "unpublished");
    // Last identity check immediately before the write.
    if (String((await get("/api/user/profile")).id) !== command.accountId) return result("refused", "account");
    const token = document.querySelector('meta[name="csrf-token"]')?.content;
    if (!token) return result("refused", "token");
    sending = true;
    const response = await fetch(`/api/requests/${id}/fill`, { method: "POST", credentials: "same-origin",
      redirect: "error", headers: { "Content-Type": "application/json", "csrf-token": token },
      body: JSON.stringify({ torrentHash: hash }), signal: AbortSignal.timeout(30000) });
    if (response.status === 429) return result("deferred", "rate", { status: 429, retryAfter: retryAfter(response) });
    if (!response.ok) {
      let message = "";
      try {
        const body = await response.json();
        message = String(body?.message || body?.error?.message || body?.error || "").slice(0, 200);
      } catch { /* The status alone is enough. */ }
      if ([400, 401, 403, 404, 409, 422].includes(response.status))
        return result("refused", [401, 403].includes(response.status) ? "permission" : "closed", { status: response.status, message });
      return result("uncertain", "network", { status: response.status });
    }
    sending = false;
    // The receipt is c411's own record: read the request again for the proposal it kept.
    let deadline = 0;
    try {
      const after = await get(`/api/requests/${id}`);
      const proposal = after.proposal;
      if (!proposal || String(proposal.torrentHash || "").toLowerCase() !== hash) return result("uncertain", "receipt", { status: 200 });
      deadline = Date.parse(proposal.validationDeadline) / 1000;
    } catch { return result("uncertain", "receipt", { status: 200 }); }
    return result("proposed", "", { status: 200, ...(Number.isFinite(deadline) ? { deadline } : {}) });
  } catch (error) {
    if (sending) return result("uncertain", "network");
    if (error.status === 429 && error.response) return result("deferred", "rate", { status: 429, retryAfter: retryAfter(error.response) });
    return result("refused", [401, 403].includes(error.status) ? "auth" : error.message === "schema" ? "schema" : "network",
      { status: Number.isSafeInteger(error.status) ? error.status : 0 });
  }
}
