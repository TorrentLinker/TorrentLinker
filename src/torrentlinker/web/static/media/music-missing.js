"use strict";
// Missing tracks (#46): a chip above the albums, the count on a card, and in an album's details
// the full track list with what is missing in its place.
const musicFormats = () => ({ Vinyl: say("Vinyl", "Vinyle"), File: say("Digital", "Numérique"), "Digital Media": say("Digital", "Numérique") });
// Discogs asks for this wording and a link, next to its data.
function musicCredit(record) {
  const credit = element("p", undefined, "music-credit"), link = element("a", "Data provided by Discogs.");
  link.href = `https://www.discogs.com/release/${encodeURIComponent(record)}`; link.target = "_blank"; link.rel = "noopener";
  credit.append(link);
  return credit;
}
function musicChips(bar) {
  bar.hidden = media.view !== "albums" || !(media.incompleteTotal || media.incomplete);
  bar.replaceChildren();
  if (bar.hidden) return;
  bar.setAttribute("role", "group"); bar.setAttribute("aria-label", say("Filters", "Filtres"));
  const chip = button(`${say("Incomplete", "Incomplets")} ${media.incompleteTotal}`, async () => { media.incomplete = !media.incomplete; await loadMedia(); }, "media-chip");
  chip.setAttribute("aria-pressed", String(!!media.incomplete));
  bar.append(chip, mediaTip("Albums with missing tracks, compared with the edition found on MusicBrainz or Discogs. Only recognised albums are compared.",
    "Albums avec des pistes manquantes, par rapport à l’édition trouvée sur MusicBrainz ou Discogs. Seuls les albums reconnus sont comparés."));
}
function musicTrackCount(row) {
  return row.track_total
    ? element("p", say(`${row.track_matched} of ${row.track_total} tracks`, `${row.track_matched} pistes sur ${row.track_total}`), "media-card-meta music-partial")
    : element("p", say(`${row.track_count} track${row.track_count === 1 ? "" : "s"}`, `${row.track_count} piste${row.track_count === 1 ? "" : "s"}`), "media-card-meta");
}
// How many tracks are missing, from which edition, and the Owner's two ways out.
function musicMissingLine(found, row, close = () => {}) {
  const line = element("p", undefined, "music-summary"), missing = found.missing;
  const edition = [found.source, musicFormats()[found.format] || found.format, found.year, found.catno].filter(Boolean).join(" · ");
  line.append(element("b", say(`${missing} missing track${missing > 1 ? "s" : ""}`, `${missing} piste${missing > 1 ? "s" : ""} manquante${missing > 1 ? "s" : ""}`)),
    ` · ${edition} `, mediaTip("If your edition is a different one, choose it: the missing tracks follow. Your files are not changed.",
      "Si votre édition est une autre, choisissez-la : les pistes manquantes suivront. Vos fichiers ne sont pas modifiés."));
  if (!state.setup.owner) return [line];
  const actions = element("div", undefined, "music-actions");
  actions.append(
    button(say("Search for the album", "Chercher l’album"), () => { close(); return host("search", { query: [row.artist, row.album].filter(Boolean).join(" ") }); }),
    button(say("Other edition…", "Autre édition…"), async () => {
      await api("music/lookup/reopen", { id: row.id });
      close(); media.view = "check"; $("media-view").value = "check"; await loadMedia();
    }));
  return [line, actions];
}
// Replaces the plain list of an album's details once the server has the full one.
async function musicTracklist(root, plain, row, ids) {
  if (!state.setup?.web) return;
  const found = await api(`music/albums/${encodeURIComponent(row.id)}`).catch(() => ({}));
  if (!found.tracks?.length || media.selected?.id !== row.id || !plain.isConnected) return;
  const box = element("div", undefined, "music-tracklist"), missing = found.missing;
  if (missing) box.append(...musicMissingLine(found, row, () => root.close()));
  const discs = new Set(found.tracks.map((track) => track.disc)).size > 1;
  const list = element("ol", undefined, "music-tracks");
  for (const track of found.tracks) {
    const entry = element("li", undefined, track.media_id ? "" : "missing"), title = track.title || say("Untitled", "Sans titre");
    entry.append(element("span", discs ? `${track.disc}-${track.number}` : track.number, "music-number"));
    if (track.media_id) entry.append(button(title, () => { root.close(); return ids.includes(track.media_id) ? mediaStart(ids, ids.indexOf(track.media_id)) : mediaStart([track.media_id]); }));
    else entry.append(element("span", title, "music-title"), element("span", say("Missing", "Manquante"), "music-none"));
    entry.append(element("span", track.duration ? mediaTime(track.duration) : "", "muted"));
    list.append(entry);
  }
  box.append(list);
  if (found.source === "Discogs") box.append(musicCredit(found.record));
  plain.replaceWith(box);
}
