"use strict";
// Fichiers: one page for what the app does to files under the storage roots (ADR-0029).
// The panel has no network access; it asks this host, which forwards only /api/files/.
const filesFrame = document.createElement("iframe");
filesFrame.id = "files-frame";
filesFrame.title = "Fichiers";
lazyFrame(filesFrame, "static/files/view.html");
filesFrame.style.cssText = "width:100%;border:0;display:block";
$("view-files").append(filesFrame);
function filesEnvironment() {
  filesFrame.contentWindow?.postMessage({ type: "files-environment", value: { active: !$("view-files").hidden } }, location.origin);
}
window.addEventListener("message", async (e) => {
  if (e.source !== filesFrame.contentWindow || e.origin !== location.origin) return;
  const m = e.data;
  if (m?.type === "files-ready") { filesEnvironment(); return; }
  if (m?.type !== "files-request") return;
  const allowed = /^(browse(\?path=.*)?|tasks|tasks\/[0-9a-f]{12}\/(cancel|undo\/\d+)|disks|rebalance|rebalance\/apply|organisation|organisation\/(folders|scan|role|link|link-into-library|unpack-on-completion|auto-results|auto|template|review|summary|ranger|suggest\?q=[^/]*)|disks\/placement|disks\/scrutiny|disks\/scrutiny\/test|orphans|orphans\/trash|trash|trash\/empty|trash\/retention|trash\/[0-9a-f]{12}\/restore|journal|journal\/[0-9a-f]{32}\/undo)$/;
  try {
    if ($("workspace").hidden) throw Error("Sign in first.");
    // Nettoyage lives in Fichiers but its routes are /api/media/cleanup/...; a verb other than
    // GET/POST travels as `_method` in the body of the panel's request. A rule belongs to the
    // default client, which the panel does not know.
    const cleanup = /^cleanup(\/(rules(\/\d+)?|candidates\/\d+\/keep|kept\/\d+|evaluate))?$/.test(m.path);
    if (!allowed.test(m.path) && !cleanup) throw Error("Unknown file action.");
    const { _method, ...rest } = m.body || {};
    if (cleanup && /^cleanup\/rules/.test(m.path) && _method !== "DELETE" && m.body)
      rest.client_id = state.setup?.default_client_id || state.clientId;
    const value = cleanup ? await api(`media/${m.path}`, _method === "DELETE" || m.body === undefined ? undefined : rest, _method) : await api(`files/${m.path}`, m.body);
    filesFrame.contentWindow.postMessage({ type: "files-response", id: m.id, value }, location.origin);
  } catch (error) {
    filesFrame.contentWindow.postMessage({ type: "files-response", id: m.id, error: error.message }, location.origin);
  }
});
new MutationObserver(filesEnvironment).observe($("view-files"), { attributes: true, attributeFilter: ["hidden"] });
