# A Request keeps what was found for it

Demandes rebuilt every card from the Trackers, the Catalogues, every Indexer (live searches) and the Torrent Client each time it opened, answered Requests included. On a large library that took 2 to 50 seconds (ADR-0030, ADR-0032, ADR-0033).

When a Member presses "Demander", the ask now stores a **snapshot**, with the time it was taken, in the `requests.snapshot` column: for each row the releases found (name, hash, size, seeders, tracker, score, the seasons a pack or Intégrale covers, publication date), the pre-selected release, the catalogue card, and for a season its airing state and episodes out. Demandes reads only the snapshot. It still applies at read time what is cheap and local: the Zen comparison with the Owner's profile and which asks are covered by which pack. Quotes, quotas and what a Member is charged are unchanged; only sizes are stored.

- A snapshot is taken for asks from the Médias film, the title search, a series' seasons and a follow's automatic season asks; on a thread, so the Member never waits. If it fails the ask stands without one.
- A pending ask made before this change, or whose snapshot failed, is built once when Demandes first shows it, then kept. Household Asks and Wishes get none at ask time: the Approver searches, or the first opening builds one.
- An answered Request shows only what it stored: its release name, size, events and card. It computes no release and searches nothing.
- Demandes no longer asks the Torrent Client for its torrents to refresh states; the notification tick does it every 15 seconds. It still reads the clients' downloads for the Owner's margin.
- **Accept** checks the chosen release still exists (the Catalogue row, or a live search of the Indexers) before sending anything. If it is gone the answer is 409 "no longer available, search again" and nothing is sent.
- `POST /api/requests/asks/refresh` takes an ask's snapshot again on demand. The "Rechercher à nouveau" button that will use it has no UI yet.

## Consequences

Demandes opens fast and shows the same thing each time. What it shows can be stale: a pack that arrived after the ask does not appear until the ask is searched again, and one that vanished is caught only when the Approver accepts. The `in_library` flag is the one of the snapshot. This amends ADR-0033's "searched live" for the Approver's picker.
