# Claude handoff — moving from Sonarr and Radarr to TorrentLinker

## What the owner wants

Work out what a Sonarr or Radarr user would lose by switching to TorrentLinker and design the complete import and cutover path. The user should be able to try TorrentLinker with an existing library, see exactly what it understood, and retire either application independently when ready.

The concrete case is TorrentLinker #236. A Docker user has one Transmission instance, two disks, adult and kids’ libraries, and files already hardlinked by Sonarr or Radarr. Several libraries draw from the same completed-download folder. Use this topology as an acceptance fixture. Supply a short answer the maintainer could review for that user.

## Investigation

1. Compare Sonarr and Radarr separately against TorrentLinker’s current behavior. Cover monitored titles and future releases, missing episodes and specials, season packs, quality profiles, custom formats, cutoffs and upgrades, release rejection and retry, indexers, download-client categories, imports, renames, hardlinks and history. Include tracker-only and Usenet workflows. For each capability, identify working parity, partial support, or a gap. Cite the official upstream API/docs and the relevant TorrentLinker code or test. An RSS keyword rule alone is insufficient evidence of monitored-title parity.
2. Specify how to discover and import existing series, episodes, movies, external IDs, ownership and monitoring state, files and editions, profiles, roots, tags, exclusions, relevant history, and pending downloads. Compare supported read-only API access with any offline backup alternative. List version assumptions and fields that cannot be translated faithfully. Identify which settings are prerequisites, which are portable, and which require a user decision.
3. Design the first-run experience from connection through dry run, review, import, and cutover. Show the difference between a Docker path alias, a hardlink and an independent file. Prove a mapping with a real example before applying it broadly. Preserve torrent registrations, hashes, save paths and existing seeding. Importing inventory must not start a search, download, move, rename, delete, or change either source application. Define when TorrentLinker may begin managing **future** work and how to keep two organizers from acting on the same files.
4. Cover partial adoption, ambiguous identity, duplicate editions, unmapped volumes, unavailable clients, repeated imports, interruption and rollback. Give counts for imported, skipped, conflicted and unsupported records. Specify a rollback that preserves changes made independently since the import.

## Deliverable

Return an evidence-backed feature matrix, a source-to-destination mapping, one worked walkthrough for #236, and a phased implementation backlog with acceptance tests. Identify the smallest useful first release and any decisions the owner must make before implementation. Clearly mark unverified assumptions. This is analysis and design. Use public documentation and read-only source inspection. Implementation, live credentials or media, GitHub replies, and publication are outside this handoff.
