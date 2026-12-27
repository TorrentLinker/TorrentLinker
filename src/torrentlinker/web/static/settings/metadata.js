"use strict";
// The Métadonnées tab (#285, #287): the ComicVine key, and the StashDB and TPDB keys only with adult content on.
// One key's test: what is typed, or else what is saved.
function keyTest(fields, input, group, name) {
  fields.append(button(say("Test the " + name + " key", "Tester la clé " + name), async () => {
    await request("test-connection", { group, value: { api_key: secretValue(input) || undefined } });
    return say(name + " answers · key accepted", name + " répond · clé acceptée");
  }));
}
function metadataKeys(form, data, saved) {
  const comic = box(form, "ComicVine");
  const comicKey = secret(comic, say("ComicVine API key", "Clé API ComicVine"), data, "comicvine_api_key", saved.comicvine_api_key, { reference: "comicvine-api-key", name: "comicvine-api-key" });
  keyTest(comic, comicKey, "comicvine", "ComicVine");
  headingInfo(comic.parentElement, say("This key is yours; TorrentLinker only uses it to read the issue list of a followed series. ComicVine limits to about 200 requests an hour.",
    "Cette clé est la vôtre ; TorrentLinker ne s’en sert que pour lire la liste des numéros d’une série suivie. ComicVine limite à environ 200 requêtes par heure."));
  // Only with adult content on (Général): the keys of the XXX follows.
  if (snapshot.general.adult_content) {
    const adult = box(form, "StashDB · TPDB");
    const stashKey = secret(adult, say("StashDB API key", "Clé API StashDB"), data, "stashdb_api_key", saved.stashdb_api_key, { reference: "stashdb-api-key", name: "stashdb-api-key" });
    keyTest(adult, stashKey, "stashdb", "StashDB");
    const tpdbKey = secret(adult, say("TPDB API key", "Clé API TPDB"), data, "tpdb_api_key", saved.tpdb_api_key, { reference: "tpdb-api-key", name: "tpdb-api-key" });
    keyTest(adult, tpdbKey, "tpdb", "TPDB");
    headingInfo(adult.parentElement, say("These keys are yours; TorrentLinker only uses them to read the title of a followed scene.",
      "Ces clés sont les vôtres ; TorrentLinker ne s’en sert que pour lire le titre d’une scène suivie."));
  }
}
