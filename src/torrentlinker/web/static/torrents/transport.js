"use strict";
let environment = {},
  generation = 0,
  busy = false,
  pendingReload = false,
  lastError = "",
  widths = {},
  commandId = 0;
const connection = TLPanel.connect("torrents", { asynchronous: true });
async function request(action, body = {}) {
  const current = generation,
    send = await connection;
  const result = await send(action, { ...body, _client: environment.client });
  if (current !== generation)
    throw Error(
      TLPanel.t("Le client cible a changé.", "The target client changed."),
    );
  return result;
}
// An action started by a button keeps that button busy until it ends.
async function guard(fn, node) {
  node ??= TLToast.trigger();
  if (node) return TLToast.press(node, fn);
  try {
    return await fn();
  } catch (e) {
    lastError = e.message;
    notify(e.message);
  }
}
function formatBytes(n) {
  let i = 0;
  while (n >= 1024 && i < 4) {
    n /= 1024;
    i++;
  }
  return `${Number(n.toFixed(1))} ${["B", "KiB", "MiB", "GiB", "TiB"][i]}`;
}
function peerText(connected, total) {
  return `${connected >= 0 ? connected : "?"} (${total >= 0 ? total : "?"})`;
}
async function savePreferences() {
  await guard(() => request("preferences", { columns: cols, widths }));
}
function applyWidths() {
  document.querySelectorAll("[data-sort]").forEach((b) => {
    const th = b.closest("th"),
      key = b.dataset.sort;
    if (Number.isFinite(widths[key]))
      th.style.minWidth = Math.max(80, Math.min(600, widths[key])) + "px";
    const grip = document.createElement("span");
    grip.className = "resize-grip";
    grip.tabIndex = 0;
    grip.setAttribute("role", "separator");
    grip.setAttribute(
      "aria-label",
      TLPanel.t("Largeur de colonne", "Column width") + " " + b.textContent,
    );
    grip.onpointerdown = (e) => {
      e.preventDefault();
      const start = e.clientX,
        width = th.getBoundingClientRect().width;
      grip.setPointerCapture(e.pointerId);
      grip.onpointermove = (ev) => {
        widths[key] = Math.max(80, Math.min(600, width + ev.clientX - start));
        th.style.minWidth = widths[key] + "px";
      };
      grip.onpointerup = () => {
        grip.onpointermove = null;
        savePreferences();
      };
    };
    grip.onkeydown = (e) => {
      if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      widths[key] = Math.max(
        80,
        Math.min(
          600,
          (widths[key] || th.getBoundingClientRect().width) +
            (e.key === "ArrowRight" ? 20 : -20),
        ),
      );
      th.style.minWidth = widths[key] + "px";
      savePreferences();
    };
    th.append(grip);
  });
}
// What the filters and the order ask the client for.
function listBody() {
  const keys = { client: "client_name", down: "download", up: "upload" };
  const body = {
    client_id: client,
    q: query,
    ...(hashes.length ? { hashes } : {}),
    sort: keys[sortKey] || sortKey,
    descending: sortDir < 0,
    ...filters,
  };
  for (const [local, remote] of Object.entries({
    scope: "scope",
    sizeMin: "size_min",
    sizeMax: "size_max",
    noteMin: "note_min",
    zenMin: "zen_min",
    weightMin: "weight_min",
    seedMax: "seed_max",
    daysMin: "days_min",
  })) {
    if (metrics[local] !== "")
      body[remote] =
        local === "scope"
          ? metrics[local]
          : Number(metrics[local]) *
            (local.startsWith("size")
              ? 1024 ** (sizeUnits[local] === "MiB" ? 2 : 3)
              : 1);
  }
  return body;
}
const toRow = (raw) => ({
  raw,
  id: raw.key,
  name: raw.name,
  client: raw.client_name,
  category: raw.categories.map((c) => c.join(" / ")).join(", "),
  tracker: raw.trackers.join(", "),
  tag: raw.tags.join(", "),
  state: raw.status,
  progress: Math.round(raw.progress * 100),
  size: raw.size / 1024 ** 3,
  ratio: raw.ratio,
  c411: raw.c411,
  note: raw.note,
  zen: raw.zen,
  weight: raw.weight,
  seeds: raw.total_seeds,
  peers: raw.total_peers,
  seedtime: raw.seedtime,
});
// The rows kept around the visible ones: what is on screen, and as much before and after.
const LEAST_ROWS = 100;
function visibleRows() {
  const scroller = document.querySelector(".table-scroll");
  if (!scroller) return { first: 0, visible: 0, size: LEAST_ROWS };
  const height = rowHeight(), visible = Math.ceil(scroller.clientHeight / height);
  return {
    first: Math.min(Math.floor(scroller.scrollTop / height), Math.max(0, snapshot.total - visible)),
    visible,
    size: Math.max(LEAST_ROWS, visible * 3),
  };
}
// Filters and order start the list again from its first row.
function toTop() {
  windowStart = 0;
  const scroller = document.querySelector(".table-scroll");
  if (scroller) scroller.scrollTop = 0;
}
const listRequest = (offset, fresh) =>
  request("list", { ...listBody(), offset, limit: visibleRows().size, fresh, focus: listUi.detail ? focus : "" });
function keepRows(result) {
  windowStart = result.offset;
  data = result.rows.map(toRow);
  const open = result.focused && toRow(result.focused), before = rowCache.get(focus);
  rowCache = new Map(data.map((r) => [r.id, r]));
  if (open) rowCache.set(open.id, open);
  else if (before && !rowCache.has(focus)) rowCache.set(focus, before);
}
// `fresh` reads the client again. A filter, an order or a scroll asks about what was last read:
// the answer comes at once however slow the client is.
async function load(fresh = true) {
  if (fresh && busy) {
    pendingReload = true;
    return;
  }
  if (fresh) busy = true;
  const current = generation, signature = JSON.stringify(listBody()), asked = windowStart;
  // A newer filter asked again: that answer is the one to show.
  const stale = () => current !== generation || signature !== JSON.stringify(listBody());
  try {
    const result = await listRequest(asked, fresh);
    if (stale()) return;
    // A category or tag whose last torrent is gone shows as "all" in its list: filter as it
    // says, or the list stays empty on a value nothing carries any more.
    const gone = [["category", result.categories], ["tag", result.tags]].filter(
      ([key, values]) => filters[key] && !values.includes(filters[key]),
    );
    if (gone.length) {
      for (const [key] of gone) filters[key] = "";
      toTop();
      return await load(false);
    }
    const { rows, offset, ...rest } = result;
    snapshot = rest;
    const moved = asked !== windowStart;
    // Scrolled on meanwhile: those rows are shown already, and are read again below.
    if (!moved || !data.length) keepRows(result);
    // A ticked head box means every match: when the filters change, so does the selection.
    if (allMatching && allSignature !== signature) {
      // Loading all matches must not hold up a later change to the visible filters.
      guard(async () => { await selectAll(); render(); });
    }
    if (listUi.detail && !rowCache.has(focus)) {
      if (data.length) focus = data[0].id;
      else listUi.detail = false;
    }
    scenario = "normal";
    lastError = "";
    refreshPage();
    guard(() => loadWindow(moved), null);
    if (result.client_errors.length)
      notify(
        result.client_errors.map((e) => e.name + ": " + e.message).join(" · "),
      );
  } catch (e) {
    if (stale()) return;
    const repeated = lastError === e.message;
    lastError = e.message;
    if (!data.length) scenario = "error";
    render();
    // The 5 s refresh must not bring a dismissed error back every time.
    if (!repeated) notify(lastError);
  } finally {
    if (fresh) {
      busy = false;
      if (pendingReload) {
        pendingReload = false;
        guard(() => load());
      }
    }
  }
}
// The rows around what is on screen, when the list was scrolled out of the loaded ones.
let windowBusy = false;
async function loadWindow(again = false) {
  if (windowBusy || scenario !== "normal" || !data.length) return;
  const { first, visible, size } = visibleRows(), end = windowStart + data.length, edge = Math.min(20, visible);
  const covered = (windowStart === 0 || first >= windowStart + edge) && (end >= snapshot.total || first + visible + edge <= end);
  if (!visible || (covered && !again)) return;
  windowBusy = true;
  const current = generation, signature = JSON.stringify(listBody());
  let moved = false;
  try {
    const wanted = covered ? windowStart : Math.max(0, first - Math.floor((size - visible) / 2));
    const result = await listRequest(wanted, false);
    if (current !== generation || signature !== JSON.stringify(listBody())) return;
    moved = !covered;
    snapshot.total = result.total;
    keepRows(result);
    drawRows();
  } finally {
    windowBusy = false;
    // The list may have been scrolled further while the rows were on their way.
    if (moved) guard(loadWindow, null);
  }
}
// A newer checkbox choice or client switch supersedes any outstanding full-list response.
let selectionVersion = 0, pendingSelection = null;
function manualSelection() {
  selectionVersion++;
  pendingSelection = null;
  allMatching = false;
  allSignature = "";
}

function selectAll() {
  const body = listBody(), signature = JSON.stringify(body);
  if (pendingSelection?.signature === signature) return pendingSelection.ready;
  const version = ++selectionVersion;
  allMatching = true;
  allSignature = "";
  // Only their names: the rows of a huge library would take seconds to travel and to read.
  const ready = request("select", body).then((result) => {
    if (version !== selectionVersion || signature !== JSON.stringify(listBody())) return;
    selected = new Set(result.items.flatMap((c) => c.hashes.map((h) => c.client_id + ":" + h)));
    allSignature = signature;
  }).catch((error) => {
    if (version !== selectionVersion || signature !== JSON.stringify(listBody())) return;
    selected.clear();
    manualSelection();
    render();
    throw error;
  }).finally(() => {
    if (version === selectionVersion) pendingSelection = null;
  });
  pendingSelection = { signature, ready };
  return ready;
}

// A click while the full list is loading applies to that choice only.
async function withSelection(action) {
  const signature = JSON.stringify(listBody());
  const ready = allMatching && allSignature !== signature ? selectAll() : null;
  const version = selectionVersion;
  if (ready) await ready;
  if (version === selectionVersion && signature === JSON.stringify(listBody()) && selected.size)
    return action();
}
window.addEventListener("DOMContentLoaded", () => {
  render();
  window.addEventListener("torrents-environment", (e) =>
    guard(async () => {
      const next = e.detail,
        changed = environment.client !== next.client,
        languageChanged = lang !== next.language,
        newCommand = next.command && commandId !== next.command.id;
      environment = next;
      lang = next.language || "en";
      mode = next.mode || "web";
      theme = next.theme || "dark";
      TLPanel.setLanguage(lang);
      document.documentElement.dataset.theme = theme;
      if (changed) {
        generation++;
        client = next.client || "all";
        selected.clear();
        rowCache.clear();
        data = [];
        focus = "";
        toTop();
        listUi.detail = false;
        manualSelection();
        $("dialog").close();
        const preferences = await request("preferences");
        if (preferences.columns)
          for (const k of Object.keys(cols))
            if (typeof preferences.columns[k] === "boolean")
              cols[k] = preferences.columns[k];
        widths = preferences.widths || {};
      }
      if (newCommand) {
        commandId = next.command.id;
        if (next.command.replacements) repl.on = true;
        query = next.command.hash || "";
        hashes = next.command.hashes || [];
        if (typeof next.command.tracker === "string") filters.tracker = next.command.tracker;
        focus = "";
        // Opened on one torrent (from a Library file, a media): its details are what is wanted.
        listUi.detail = !!next.command.hash;
        toTop();
        manualSelection();
      }
      if (
        next.active &&
        (changed || languageChanged || !data.length || newCommand)
      )
        await load();
      else if (languageChanged) render();
    }),
  );
  connection.then(() => window.torrentsReady());
  // A refresh may redraw the page, which closes an open list: it waits while a list has focus.
  // The 5 s count from the end of the last answer, so a slow client never chains them.
  const refresh = () =>
    setTimeout(async () => {
      if (
        environment.active &&
        !document.hidden &&
        !busy &&
        !$("dialog").open &&
        document.activeElement?.tagName !== "SELECT"
      )
        await guard(() => load());
      refresh();
    }, 5000);
  refresh();
});
