# Import from Sonarr, Radarr and the apps around them

The Owner's goal (#275): a user clicks Import, then deletes Sonarr, Radarr and the apps around them. Those apps own files, folders and the same Torrent Client, so the import must be safe while they still run, and two organisers must never act on the same files.

A **Source** is an app the Owner connects for import: Sonarr, Radarr, Whisparr, Lidarr, Readarr, Seerr, Ombi, Mylar3 or Kapowarr. Its connector only reads: the transport allows GET on an allowlist and refuses every POST, PUT and DELETE and the command, release, queue-grab, test and backup-restore endpoints before anything is sent. One write is allowed, after the Owner confirms it: disabling the Source's download clients at takeover. API keys are kept encrypted with the other credentials.

Each Source has its own path mappings, from its view of the disks to this app's. They never change the Path Mappings to the Torrent Client (ADR-0006). Each root is proven on one real file before it applies: the file exists with the same size, its torrent is found through the Source's history, and the relationship is shown as a Docker path alias, a hardlink or an independent copy. An unproven root skips its own titles only.

An **Import** reads everything, shows counts per bucket (imported, skipped, conflicted, unsupported) with reasons, and writes TorrentLinker records only, keyed by Source and Source record so a re-run never duplicates. It keeps a snapshot of what it read, journals itself like a Tâche batch, resumes after an interruption and rolls back by run id, keeping records changed since. Monitored titles become follows (ADR-0034), root folders decide each title's library, quality profiles become ReleaseScore profiles and rules, the naming becomes the library's Organisation template, exclusions become "never propose" marks, and queued downloads are adopted. TMDb stays the primary identity; a TVDB id is kept as a second identity, and a title neither matches is Conflicted, never guessed from its name.

**Ownership**: until takeover, each imported title and each Source root and download category folder belongs to its Source, and Ranger, Auto, Replace, Fin du partage and Fichiers refuse them, naming the owner, with a per-action Owner override. Takeover happens when the Source stops answering, or after the confirmed client-disable write. The Owner chooses which.

Import ticks the switches that reproduce the Source's behaviour (ADR-0034, ADR-0035, and Unpack on completion, Cross-seed on completion) and lifts the daily download limits for the migrating user, keeping the disk reserve. A user who never imports sees today's defaults.

## Considered Options

- **Read the Source's backup instead of its API**: rejected as the main path; table names change between versions and some installs use PostgreSQL. The API is versioned.
- **Serve a Sonarr- and Radarr-compatible API so Bazarr, Maintainerr, Seerr and Notifiarr keep working**: rejected (#274); TorrentLinker replaces those tools instead.
- **Forget API keys after Import**: rejected; a re-import should not ask again.
- **Translate TVDB ids to TMDb only**: rejected; some series have no TMDb match.

## Consequences

The glossary gains Source, Import, Ownership, Follow and Switch. Tests drive the web API with fakes at the network edge that fail on any unexpected write, plus opt-in live Docker tests of the #236 topology.
