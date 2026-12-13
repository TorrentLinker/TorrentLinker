# Follows keep a title complete

Sonarr, Radarr, Lidarr and Readarr monitor titles: they keep looking until each is complete and upgrade it until a cutoff. TorrentLinker had no such thing for the Owner, and Members' "Suivre la série" only turned a new season pack into a pending Request; ADR-0030 rejected automatic downloads of followed seasons and Requests for single episodes. To replace those apps (#275), the Owner decided on 2026-12-10 that follows exist and may act on their own.

A **Follow** is a standing wish for a title: a film, a series (per season, specials only when chosen), an artist or album (MusicBrainz), a book or author (ISBN or Open Library), an adult title (StashDB or TPDB) or a comic series (ComicVine). It carries its library, its release rules (from a ReleaseScore profile), a delay before choosing, and the switches below. It finds releases from new c411 Catalogue entries, RSS, and paced live searches of every Indexer (ADR-0032).

Switches on the Owner's follows, each off by default and ticked by an Import for a migrating user (ADR-0036):

- **Download automatically**: a found release is sent through the existing dispatcher and its daily-byte, daily-torrent and disk-reserve checks; otherwise it waits for review.
- **Episodes as they air**: single episodes are taken; otherwise season packs and Intégrales only.
- **Upgrade automatically**: Replace runs by itself while the cutoff is not met; Fin du partage still keeps the old release seeding.
- **Try another release**: a cleanly failed, stalled or dangerous release (executables beside the media) is blocked and the next one queued. An uncertain send still waits for review and is never retried.
- **Each title keeps its library**: Auto ranges a followed title into its own library before routing by kind.
- **Trust release names**: resolution, source and language read from a release name count, marked as such in the explanation. Identity never comes from a name.

A Member asking for a series still on air is offered a **Member follow** with automatic download, and may choose episodes as they air. The Approver approves it once. Each download is then charged its real size when sent, split equally between the Members following the same series; a Member over quota sees the download wait for the Approver. Stopping the follow stops further downloads.

## Considered Options

- **Keep follows as pending Requests only**: rejected; Sonarr's users would lose automatic acquisition.
- **Reserve a season's estimated size up front for Member follows**: rejected; the real size is known when each download is sent.
- **An Approver for every new season**: rejected; the Approver accepted the series once.

## Consequences

This amends ADR-0030: its rejected options "Automatic download of followed seasons" and "Requests per episode" now apply only to Requests, not to follows. "Suivre la série" becomes a Member follow. Imported monitored titles become follows.

The Owner's series follows (#253, #254, #255) follow the same rules, for the Owner's own follows only: a follow holds the seasons followed, a "follow new seasons" flag (seasons above the highest known when it was made) and a "specials" flag (season 0, off unless chosen). Complete season packs and Intégrales are found as Members' follows find them, from TMDb or TVDB identity only. "Episodes as they air" is off by default and takes single episodes; a season already holding an episode never takes a pack later except as an upgrade. A Member's "Suivre la série" is unchanged, and ADR-0030's ban on episode Requests stays for Members. A season pack has no ReleaseScore of its own (a pack's duration is never guessed), so a follow scores it by one episode: its size over TMDb's episode count and TMDb's runtime; an Intégrale is unscored and is never sent or upgraded automatically.
