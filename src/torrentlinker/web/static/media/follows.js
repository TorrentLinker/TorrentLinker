"use strict";
/* Suivre in Médias (#245): « Sur TMDb » under a search, for the films no Indexer holds, and the panel of
   such a film. The Suivre switch itself is panel/follows.js (TLFollow.actions), drawn on the film panels. */
async function followsAfterLoad(version) {
  document.querySelector(".follows-tmdb")?.remove();
  media.tmdbRows = [];
  const q = $("media-search").value.trim();
  if (media.kind !== "video" || q.length < 2 || media.gridMode || state.setup?.owner === false) return;
  let result;
  try { result = await api(`follows/tmdb-search?${new URLSearchParams({q})}`); } catch { return; }
  if (version !== media.request || $("media-search").value.trim() !== q || !result.rows.length) return;
  media.tmdbRows = result.rows;
  for (const row of result.rows) mediaItems.set(row.id, row);
  await TLFollow.load().catch(() => {});
  if (version !== media.request) return;
  followsTmdbRow();
  if (!media.rows.length) mediaRenderFeature(); // a search only TMDb answers still has a panel to follow from
}
// The panel of a film TMDb knows and no Indexer has: when it is out, and the Suivre switch.
function followsTmdbFeature(row, content, description, actions) {
  const when = row.release_date ? `${row.released ? say("Released", "Sorti") : say("Releases", "Sortie")} · ${new Date(row.release_date + "T12:00:00").toLocaleDateString(say("en-GB", "fr-FR"), {day: "numeric", month: "long", year: "numeric"})} — ` : "";
  description.append(element("p", when + say("no Indexer has it yet.", "aucun Indexer ne l’a pour l’instant."), "follows-note"));
  TLFollow.actions(row, actions);
}
function followsTmdbRow() {
  document.querySelector(".follows-tmdb")?.remove();
  const rows = media.tmdbRows || [];
  if (media.kind !== "video" || !rows.length) return;
  const section = element("section", undefined, "media-home-row follows-tmdb"), header = element("div", undefined, "media-home-row-header");
  const tip = document.createElement("span");
  tip.innerHTML = TLInfo.html(say("Films TMDb knows that no Indexer has yet. Follow one: the search goes on across every Indexer.", "Films que TMDb connaît et qu’aucun Indexer n’a pour l’instant. Suivez-en un : la recherche continue sur tous les Indexers."), say("More info", "Plus d’infos"));
  header.append(element("h2", say("On TMDb", "Sur TMDb")), tip.firstChild, element("span", say(`${rows.length} films`, `${rows.length} films`), "media-home-row-count"));
  const track = element("div", undefined, "media-row-track");
  for (const item of rows) {
    const card = mediaRowCard(item, {rows}, track), art = card.querySelector(".media-art");
    const followed = TLFollow.byTmdb(item.tmdb);
    art?.append(element("span", followed ? say("Followed", "Suivi") : item.released ? say("No release", "Aucune release") : say("Not out yet", "Pas encore sorti"), "media-poster-badge" + (followed ? " followed" : " wait")));
    track.append(card);
  }
  section.append(header, track);
  document.querySelector(".media-library-layout").after(section);
}
document.addEventListener("follows-changed", () => { if (media.tmdbRows?.length) followsTmdbRow(); });
