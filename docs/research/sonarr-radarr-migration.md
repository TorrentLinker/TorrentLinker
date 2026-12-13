# Moving from Sonarr and Radarr to TorrentLinker

Analysis and design for the handoff in [sonarr-radarr-migration-handoff.md](sonarr-radarr-migration-handoff.md). Written 2026-12-10 from public upstream sources and a read-only reading of this repository at `42273c9b` plus the uncommitted working tree. Nothing here was run against a live Sonarr, Radarr, Transmission or media folder.

Items marked **UNVERIFIED** are assumptions that need a test or a live check before anyone builds on them.

## Sources

Upstream references used throughout:

| Key | Source |
|---|---|
| SPEC-S | Sonarr OpenAPI, `develop` branch: <https://raw.githubusercontent.com/Sonarr/Sonarr/develop/src/Sonarr.Api.V3/openapi.json>. Its description says the v3 docs apply to Sonarr v3 and v4. |
| SPEC-R | Radarr OpenAPI, `develop` branch: <https://raw.githubusercontent.com/Radarr/Radarr/develop/src/Radarr.Api.V3/openapi.json> |
| WIKI-S, WIKI-R | Servarr wiki sources: <https://github.com/Servarr/Wiki/tree/master/sonarr>, <https://github.com/Servarr/Wiki/tree/master/radarr> (rendered at <https://wiki.servarr.com>) |
| SRC-S, SRC-R | Upstream code: <https://github.com/Sonarr/Sonarr/tree/develop/src/NzbDrone.Core>, <https://github.com/Radarr/Radarr/tree/develop/src/NzbDrone.Core> |

Version caveat. At the time of writing the latest stable releases are Sonarr 4.0.20 (the `develop` branch is already v5) and Radarr 7.0.3 (7.1 in prerelease). Both still serve `/api/v3`. The specs above come from `develop`, so the importer must read `GET /api/v3/system/status` and check fields against the version it finds.

TorrentLinker paths below are relative to the repository root.

## Verdict

The owner's end goal (2026-12-10): the user clicks **Import**, then deletes Sonarr and Radarr. No period where both organise the same files, no settings copied by hand. TorrentLinker's existing features adapt to behave like Sonarr and Radarr when the user prefers. Each such behaviour is a switch, **ticked by default for a user who migrates** and left as today for everyone else.

TorrentLinker is not a PVR today. It reconciles files with tracker torrents, seeds them, organises the library into a Jellyfin layout and lets Members ask for films and seasons. Deleting Sonarr and Radarr today loses:

- monitored titles and the wanted list (missing episodes, missing movies, films not yet released);
- episode-level acquisition (ADR-0030 forbids episode Requests for Members);
- the cutoff and upgrade loop for series (films have an Owner-triggered "Better versions on the tracker" and Replace);
- automatic retry with a blocklist, a hardlinked library tree, the user's own naming scheme;
- Usenet, Newznab indexers, import lists, tags, custom-format regexes and scores.

Most of these map onto a feature TorrentLinker already has, run with a different rule (section 3). The rest needs a new Owner-side **follow**, the equivalent of `monitored`.

The order that gets to the one click:

1. **Read and guard** (Phase 1, read-only). Connect, prove the paths on real files, show what TorrentLinker understood, and keep TorrentLinker's organiser off the apps' files. Shippable alone; it is what #236 needs now.
2. **Switches for films, then series** (Phase 2). Follow, hardlinked library, imported naming, automatic upgrades, retry, per-title library. Radarr's side comes first because Tracker Films, Requests, Better versions and Replace already exist.
3. **Import** (Phase 3). The one click: records, follows, switches, adoption of pending downloads, then the old apps are stopped before TorrentLinker takes over.
4. **Clean up** (Phase 4). Tell the user exactly what to delete, and keep a snapshot of what was read.

Usenet users cannot evict on this plan (decision 7).

#236 is mostly a Path Mapping misunderstanding (mappings are per mount, not per library folder) plus one real risk: if the user gives Radarr's download folder the Provenance role, Auto trashes Radarr's library name for each film it ranges (4.3). The walkthrough is in [section 6](#6-worked-walkthrough-for-236).

## 1. Feature matrix

Status legend:

- **Parity**: the user keeps the behaviour.
- **Partial**: an equivalent exists with real differences.
- **Gap**: nothing equivalent.
- **Different by design**: TorrentLinker chose another model in an ADR.

An RSS keyword rule is not counted as monitored-title parity, as the handoff asks.

### 1.1 Sonarr

| Capability | Sonarr (source) | TorrentLinker today (evidence) | Status |
|---|---|---|---|
| Monitored series, future episodes | `SeriesResource.monitored`, `monitorNewItems`, `seasons[].monitored`, `EpisodeResource.monitored` (SPEC-S). RSS sync grabs only monitored episodes (`DecisionEngine/Specifications/RssSync/MonitoredEpisodeSpecification.cs`, SRC-S). | No Owner-side follow. Members have "Suivre la série": a new complete season pack becomes a *pending* Season Request, never a download (`src/torrentlinker/series_follows.py`, ADR-0030, `tests/test_series_requests.py`). RSS subscriptions match a query and categories, not a title list (`src/torrentlinker/feeds.py:109`). | Gap (Partial for Members, season packs only) |
| Missing episodes, wanted list | `GET /api/v3/wanted/missing` (SPEC-S) | Médias marks which seasons the Library has; the Tracker Series index computes per-season coverage on the Trackers (`src/torrentlinker/tracker_series.py:162`). No episode-level wanted list. | Gap |
| Specials | Season 0, ordinary episodes with `seasonNumber=0`; "All Episodes" excludes specials (WIKI-S `library.md`) | Organisation names season 0 and files OAVs there (`src/torrentlinker/organisation.py:75`, `:111`); Tracker Series lists specials aside. Nothing follows them. | Partial |
| Season packs | Sonarr grabs packs when every episode of the season is wanted; `seasonPackUpgrade` in media management (SPEC-S) | Season Pack and Intégrale classification and selection under ReleaseScore (ADR-0030, `src/torrentlinker/tracker_series.py`). A season held only as episodes cannot be requested. | Parity for packs, Gap for single episodes |
| Series types (daily, anime) | `seriesType`, scene and absolute numbering fields on `EpisodeResource` (SPEC-S) | Absolute episode detection for local files (`src/torrentlinker/library_items.py:216`). No scene mapping, no date-numbered series. | Partial (anime), Gap (daily, **UNVERIFIED**: no date handling found by grep) |
| Quality profiles | `/api/v3/qualityprofile`: ordered allowed qualities, `cutoff`, `upgradeAllowed`, format score thresholds (SPEC-S) | ReleaseScore profiles built from the viewer's equipment (`docs/guide/en/release-score.md`, `src/torrentlinker/release_score/`); RSS rules have `required`, `excluded`, `preferred`, size and seeders (`src/torrentlinker/feeds.py:41`, `:231`). | Partial, no one-to-one translation |
| Custom formats and scores | `/api/v3/customformat` with typed specifications, scores per profile (SPEC-S) | Fixed metadata keys (`quality`, `codec`, `audio`, `subtitles`, `format`, `bitrate`, `platform`, `license`). Title words never count as proof (`docs/guide/en/rss.md`). No regex, no score sums. | Gap for most formats |
| Cutoff and upgrades | `qualityCutoffNotMet` on files, `/api/v3/wanted/cutoff` (SPEC-S) | "Better versions on the tracker" covers films only; series and season packs are excluded (`docs/guide/en/media.md`, "Films on the tracker"). RSS rules "do not upgrade existing downloads" (`docs/guide/en/rss.md`). | Gap |
| Release rejection, retry, blocklist | `/api/v3/blocklist`; failed downloads trigger another search (SPEC-S) | Reseed Rejections are remembered; "Wrong film" for Tracker Films; failed or uncertain sends wait for review and are never retried automatically (`docs/guide/en/rss.md`, "Rule modes"). | Partial, no automatic retry by design |
| Indexers | `/api/v3/indexer`, protocol torrent or usenet (SPEC-S) | Torznab Indexers, imported from Prowlarr or Jackett (`src/torrentlinker/indexer_hub.py`, ADR-0024). Full support only for c411 and tr4ker (ADR-0025). | Partial |
| Usenet | SABnzbd, NZBGet and others (WIKI-S `supported.md`) | None. No NZB code in `src/`. | Gap |
| Download client categories | Transmission `tvCategory`, `tvImportedCategory`, `tvDirectory` in `fields[]` (`Download/Clients/Transmission/TransmissionSettings.cs`, SRC-S) | A Download Folder per Indexer category or subcategory (`src/torrentlinker/downloads.py`); Transmission labels used as tags (ADR-0010). | Partial |
| Import of completed downloads | Completed Download Handling, matched by `downloadId` (`Download/CompletedDownloadService.cs`, SRC-S) | Auto ranges each release that finishes in an Auto provenance, as a Tâche (`src/torrentlinker/auto_tidy.py`, `tests/test_ranger.py:384`). The torrent itself moves; no copy is left behind. | Different by design |
| Rename | `/api/v3/config/naming` tokens (SPEC-S) | One Jellyfin template per library and kind (`src/torrentlinker/organisation.py`, `tests/test_organisation.py`) | Partial (fewer tokens) |
| Hardlinks | `copyUsingHardlinks`; hardlink when the download folder and library share a filesystem, copy otherwise (WIKI-R `faq.md`, WIKI-S `settings.md`) | ADR-0029 rejects the dual tree and moves the seeded data through the client. Existing hardlinks are not recognised: an item counts as seeded only when its *path* is a torrent file path (`src/torrentlinker/reconcile.py:12`). A Sonarr library file hardlinked to a seeding torrent shows as an Orphan. | Different by design, plus a Gap in recognition |
| History | `/api/v3/history`, event types `grabbed`, `downloadFolderImported`, `episodeFileRenamed`... (SPEC-S) | Tâches journal for file operations (ADR-0029 rule 4), job history, queue origins. No per-title grab and import history. | Partial |
| Root folders | `/api/v3/rootfolder` (SPEC-S) | Library Folders and organised libraries per kind; several storage roots (`TL_STORAGE_ROOTS` split on `:`, `src/torrentlinker/web/server.py:98`). | Parity |
| Tags | `/api/v3/tag`, `/tag/detail` (SPEC-S) | No title tags. | Gap |
| Import lists and exclusions | `/api/v3/importlist`, `/api/v3/importlistexclusion` (SPEC-S) | None. | Gap |
| Delay profiles | `/api/v3/delayprofile` (SPEC-S) | `wait_minutes` per RSS rule collects alternatives before choosing (`src/torrentlinker/feeds.py:139`, `tests/test_feeds.py:223`). | Partial |
| Remote path mappings | `/api/v3/remotepathmapping` `{host, remotePath, localPath}` (SPEC-S) | One list of Path Mappings with detection and a check (ADR-0006, `src/torrentlinker/paths.py:68`, `:376`, `tests/test_paths.py`, `tests/test_transmission_docker_paths.py`). | Parity |
| Identifiers | `tvdbId` first, also `tmdbId`, `imdbId`, `tvMazeId` (SPEC-S) | TMDb TV id, else title and year (ADR-0030). Folder tags `[tvdbid-N]` are read and stripped (`src/torrentlinker/ranger.py:100`) but not used as identity. | Partial, needs translation |

### 1.2 Radarr

Only rows that differ from Sonarr are listed. Indexers, Usenet, categories, rename, hardlinks, history, root folders, tags, delay profiles and remote path mappings behave as in 1.1, with `movieCategory`, `movieDirectory` in place of the TV fields.

| Capability | Radarr (source) | TorrentLinker today (evidence) | Status |
|---|---|---|---|
| Monitored movies, future releases | `MovieResource.monitored`, `minimumAvailability`, `isAvailable` (SPEC-R) | Tracker Films and Requests cover films the Trackers already hold; RSS rules match a query, not a title. Nothing waits for a film to appear. | Gap |
| Missing movies | `hasFile=false` on monitored movies (SPEC-R) | "On the tracker" rows show films not in the Library. Not a wanted list. | Gap |
| Quality profiles, custom formats | Same resources as Sonarr; Radarr adds `language` on the profile (SPEC-R) | Same as Sonarr | Partial |
| Cutoff and upgrades | `qualityCutoffNotMet`, `/api/v3/wanted/cutoff` (SPEC-R) | "Better versions on the tracker": a Catalogue release scoring at least 5 points above the file, worked out daily; the Owner presses Replace; Fin du partage keeps the old release seeding until a time or ratio (`src/torrentlinker/library_replace.py`, `tests/test_library_replace.py:54`, `:77`). | Partial (manual trigger, films only) |
| Editions | `MovieFileResource.edition`. One file per movie: `Movie` has a single `MovieFileId` (`Movies/Movie.cs`, SRC-R); multiple files are "planned" (WIKI-R `faq.md`) | Ranger keeps the better of two versions of a film and asks in automatic runs (`src/torrentlinker/ranger.py:1747`, `:2207`, `tests/test_ranger.py:982`). Two editions in one TorrentLinker library are possible. | Parity for one file per movie |
| Collections | `collection{title, tmdbId}` (SPEC-R) | None | Gap |
| Import lists, exclusions | `/api/v3/importlist`, `/api/v3/exclusions` `{tmdbId, movieTitle, movieYear}` (SPEC-R) | "Wrong film" is per release, not an exclusion list | Gap |

## 2. Discovering and importing an existing library

### 2.1 Access: API or backup

| | Read-only API (recommended) | Offline backup (fallback) |
|---|---|---|
| What it reads | `GET` endpoints of SPEC-S and SPEC-R | `sonarr.db` or `radarr.db` and `config.xml` inside the System > Backup zip (`Backup/BackupService.cs`, SRC-R) |
| Schema stability | Versioned resources; the importer checks `version` and `migrationVersion` from `/api/v3/system/status` | Internal SQLite tables with JSON columns; names differ between versions; Radarr v6+ changed its SQLite library (WIKI-R `faq.md`) |
| Gaps | Needs the app running and reachable from the TorrentLinker container | No backup at all when the app uses PostgreSQL (WIKI-S, WIKI-R `postgres-setup.md`). Backups miss whatever changed since. |
| Secrets | The API key (header `X-Api-Key`) gives full control; there is one key per instance, in `config.xml` (`Configuration/ConfigFileProvider.cs`) | The zip holds `config.xml` with the same key. The importer must not keep it. |
| Live state | `/api/v3/queue` shows pending downloads | None |

The API wins. The backup path is only worth building if users ask for it after the app is already gone, and then only for the tables listed in 2.3, pinned to known migration versions.

The Sonarr and Radarr key has no read-only variant (**UNVERIFIED** for Sonarr 5 and Radarr 7, but `ConfigFileProvider` exposes a single `ApiKey`). The connector must therefore restrict itself in code:

- **Allowed:** `GET` on the endpoints listed in 2.3 and `GET /api/v3/system/status`.
- **Refused by the transport, not by convention:** every `POST`, `PUT` and `DELETE`, and `/api/v3/command`, `/release`, `/release/push`, `/queue/grab`, `*/test`, `*/testall`, `*/action/*`, `/system/backup/restore*`. A command such as `SeriesSearch` or `RefreshMovie` is a `POST /api/v3/command` (SPEC-S, SPEC-R), so the refusal covers every search and rescan.

### 2.2 Version assumptions

- Sonarr v4 or v5 and Radarr v5 to v7, all on `/api/v3` (SPEC-S description; SPEC-R paths).
- `languageProfileId` still appears on `SeriesResource` but is a leftover from Sonarr v3 (**UNVERIFIED**). Ignore it.
- Transmission's `downloadId` is the uppercase BitTorrent infohash (`DownloadId = torrent.HashString.ToUpper()`, `Download/Clients/Transmission/TransmissionBase.cs`, SRC-S). For qBittorrent and Deluge the same is likely (**UNVERIFIED**). Compare case-insensitively.
- Unmonitoring stops RSS grabs and upgrades, but not the import of a download already grabbed: `CompletedDownloadService` has no monitored check (SRC-S, read by grep only, **UNVERIFIED** at runtime).

### 2.3 Source to destination mapping

Class meanings:

- **Prerequisite**: must exist in TorrentLinker before the import can run.
- **Portable**: copied as is.
- **Decision**: the user chooses; Import proposes a default so a clean setup still needs one click.
- **Lossy**: cannot be translated faithfully.

| Source (endpoint, field) | TorrentLinker destination | Class |
|---|---|---|
| `system/status`: `version`, `migrationVersion`, `isDocker`, `instanceName` | Import run record (source instance, version) | Portable |
| `rootfolder.path` | A Library Folder, through the source's path namespace (2.4) | Prerequisite (folder registered and mounted) |
| `remotepathmapping` | Hint only. It maps the client's namespace to the *arr's, a third namespace. TorrentLinker's own Path Mappings stay authoritative | Decision |
| `downloadclient` (Transmission host, `tvCategory`/`movieCategory`, `tvDirectory`/`movieDirectory`, `removeCompletedDownloads`) | Matches a configured Torrent Client; the category folder is guarded until the old app stops, then becomes an Auto provenance (4.3) | Prerequisite (the client is already configured in TorrentLinker) |
| `series`: `tmdbId`, `tvdbId`, `imdbId`, `title`, `year` | Tracker Series identity: TMDb TV id. When `tmdbId` is 0, translate `tvdbId` with TMDb `GET /3/find/{id}?external_source=tvdb_id` (<https://developer.themoviedb.org/reference/find-by-id>, not fetched in this research) | Portable when `tmdbId` set, else Lossy until translated |
| `movie`: `tmdbId`, `imdbId`, `title`, `year` | Tracker Film identity (TMDb id) | Portable |
| `series.path`, `movie.path`, `rootFolderPath` | The title's Library Folder, which also decides Member grants and Age Rating context | Portable after path proof |
| `episodefile.path`, `moviefile.path`, `size` | The Local Item, matched by translated path and size | Portable after path proof |
| `episodefile`/`moviefile`: `sceneName`, `releaseGroup`, `quality`, `languages`, `mediaInfo` | Provenance Evidence (original release name) and Inspection facts | Portable as evidence, not as truth |
| `moviefile.edition` | Kept as a name fact; TorrentLinker has no edition field | Lossy |
| `monitored`, `monitorNewItems`, `seasons[].monitored`, `episode.monitored`, `minimumAvailability` | A Follow per monitored title, with per-season state (S1, S11); `minimumAvailability` becomes the follow's earliest date from TMDb release dates | Portable once S1 exists |
| `seriesType`, scene numbering | Nothing. Anime series land in the Anime tab by TMDb genre | Lossy |
| `qualityProfileId` with `qualityprofile`, `customformat`, `qualitydefinition` | A ReleaseScore profile plus follow rules; `upgradeAllowed` ticks S6 (section 3) | Portable, untranslated custom formats listed |
| `tags` | Nothing. Shown in the review so the user sees what is dropped | Lossy |
| `importlistexclusion`, `exclusions` | "Never propose" marks on Tracker Films and Tracker Series (Phase 3) | Portable once the marks exist |
| `importlist` | Nothing | Lossy |
| `history` filtered on `downloadFolderImported` | Links each file to the torrent it came from: `downloadId` gives the infohash, `data.downloadClient` the client | Portable |
| `queue` | Adopted: a follow for the title and an Auto provenance for its category folder (4.3) | Portable |
| `blocklist` | Nothing; reported as a count | Lossy |
| `config/mediamanagement.copyUsingHardlinks`, `recycleBin` | `copyUsingHardlinks` ticks S4; the Corbeille keeps its own retention | Portable |
| `config/naming` | The library's Organisation template when S5 is ticked, with example renames | Portable, unsupported tokens listed |
| `indexer` (`protocol`, `implementation`) | Torznab torrent indexers can be offered through the Prowlarr import (ADR-0024); Usenet indexers are reported as unsupported | Decision, Lossy for Usenet |

### 2.4 Three path namespaces, not two

Path Mappings in TorrentLinker translate between two views: this app's and the Torrent Client's (ADR-0006). An *arr app adds a third view of the same disks. In #236 the same movie can be `/movies/...` in Radarr, `/extdrivemovies/...` in Transmission and `/data/extdrivemovies/...` in TorrentLinker.

The importer therefore keeps a separate, per-source-instance list of *source* mappings (*arr prefix to TorrentLinker prefix). It never edits the client Path Mappings to make an import work.

## 3. Behaviour switches: existing features that adapt

The owner's rule (2026-12-10): wherever Sonarr or Radarr behave differently, TorrentLinker's existing feature accepts the same behaviour **if the user prefers**, and Import ticks it by default. A user who never migrates sees today's defaults. A migrated user can untick any switch later in Settings.

Each switch gets a short label and an ⓘ that explains it in plain words (memory: explanations in info boxes, not walls of text). They sit on the Import screen in one group, "Work like Sonarr and Radarr", all ticked, and later in the Settings card of the feature they change.

| # | Sonarr/Radarr behaviour | TorrentLinker today | Switch | New user | Migrating user | Feature to adapt | ADR impact |
|---|---|---|---|---|---|---|---|
| S1 | Keep a title complete: grab what is monitored and missing, including future releases (`monitored`, `monitorNewItems`, `minimumAvailability`) | Nothing for the Owner; Members' "Suivre la série" makes pending Requests for season packs | **Follow** on a film or series (a new Owner action; Import creates one per monitored title) | Off, follow by hand | On for every title that was monitored | `series_follows.py` generalised to films and to the Owner; matching against new Catalogue entries and RSS (`feeds.py`) | New ADR: Owner follows |
| S2 | Download what a follow finds without asking | Approval: follows make pending Requests; RSS rules need "Automatic downloads" explicitly authorised (`docs/guide/en/rss.md`) | **Download automatically** | Off (ask me) | On, within the existing daily-byte, daily-torrent and disk-reserve checks (`feed_control.py`) | Follow results go to the download queue through the RSS rule dispatcher instead of the Request list | Amends ADR-0030 for Owner follows only; Members unchanged |
| S3 | Grab single episodes of an airing season, then a pack later if wanted | Season packs and Intégrales only; a season held only as episodes cannot be asked for (ADR-0030) | **Episodes as they air** | Off | On for series that had monitored episodes in an unfinished season | Tracker Series release classes already parse `S01E02` (`tracker_series.py`); the follow accepts them for the Owner | Amends ADR-0030 for Owner follows only |
| S4 | Hardlink from the download folder into the library, copy across filesystems (`copyUsingHardlinks`); the torrent never moves | Auto and Ranger move the torrent's data into the library through the client (ADR-0029). Hardlinked files are not recognised as seeded (`reconcile.py:12`) | **Link into the library** (hardlink, copy when the disks differ) | Off (move) | On when the source had `copyUsingHardlinks` on | Auto (`auto_tidy.py`) and Ranger plan a link step instead of a client move; `reconcile` counts a shared inode as seeded; duplicate detection recognises a twin by inode and never trashes it; Corbeille, Replace and Fin du partage remove both names of a pair | Amends ADR-0029, which rejected the TRaSH dual tree; that rejection stays the default |
| S5 | Name files with the user's own scheme (`config/naming`) | One Jellyfin template per library and kind (`organisation.py`) | **Keep my naming** | Off (Jellyfin layout) | On: Import converts the source format into the library's template | Organisation template grows the common tokens (`{Movie Title}`, `{Release Year}`, `{Series Title}`, `{season:00}`, `{episode:00}`, `{Episode Title}`, `{Quality Full}`, ids); unsupported tokens are listed at Import, not silently dropped | None |
| S6 | Upgrade until the cutoff (`upgradeAllowed`, `cutoff`, `cutoffFormatScore`) | "Better versions" for films, Owner presses Replace; no series upgrades; RSS rules "do not upgrade existing downloads" | **Upgrade automatically** | Off | On where the source profile had `upgradeAllowed` | Better versions (`library_replace.py`) runs Replace by itself when the profile's cutoff is not met; extended to episodes and season packs; Fin du partage keeps the old release seeding as today | None (Replace already exists) |
| S7 | A failed download is blocklisted and the next best release is grabbed | Failed or uncertain sends wait for review, never retried | **Try another release** | Off | On | A cleanly failed download (client error, failed Verification, stalled past a limit) is marked like a Rejection and the follow picks the next release. An *uncertain* send still waits for review: that safety stays | None |
| S8 | Each title lands in its own root folder (`rootFolderPath`), even when several share one download category | Automatique routes by kind and placement rule, or a provenance is pinned to one library | **Each title keeps its library** | Off | On | Ranger routes a followed title to the follow's library first, then by kind (needed by #236, where three TV libraries share `complete/tv-sonarr`) | None |
| S9 | Judge quality from the release name (resolution, source, group, language) | Only structured source facts count; title words are never proof (`docs/guide/en/rss.md`) | **Trust release names** | Off | On | ReleaseScore and RSS preferences may read release-name facts, marked as such in the explanation; identity still needs a verified id | Changes a stated guide rule; needs the owner's yes (decision 4) |
| S10 | Wait before grabbing to collect better releases (`delayprofile.torrentDelay`) | `wait_minutes` per RSS rule | none; Import copies the delay into each follow | Off | Copied | Follow reuses `wait_minutes` | None |
| S11 | Specials are not monitored unless asked | Season 0 handled by Organisation; nothing follows | Per-season follow | n/a | Copied from `seasons[].monitored` | Follow stores seasons | None |

What no switch covers: Usenet, Newznab indexers, import lists, tags, collections, daily series, scene numbering. Import lists and collections can come later as follow sources. The rest stays out (decisions 7 and 9).

Quality profiles and custom formats are translated, not switched: each profile becomes a ReleaseScore profile plus follow rules (`required`, `excluded`, `preferred`, size). Allowed qualities and the cutoff translate; custom formats translate when their specifications are resolution, source, language, release group or size, and are listed as dropped otherwise (regexes on release titles, indexer flags).

## 4. The Import click

### 4.1 One screen

1. **Connect.** Radarr and Sonarr URLs and API keys, then `GET /api/v3/system/status` on each. Show the app, version and `instanceName`; refuse unknown major versions with a message.
2. **Everything is read and checked at once**, without writing anything:
   - source path mappings, proposed per root folder by suffix match against the mounted storage roots, as ADR-0006 does for clients, and **proven on one real file per root** (4.2);
   - inventory, profiles, naming, exclusions, queue, and `history` filtered on `downloadFolderImported` to link each file to its torrent;
   - the Torrent Client's torrents and files, read only.
3. **The screen shows the result.** Counts (4.4), what each root's proof found, the switches group (all ticked), and what the user loses, in plain words: "Usenet: not supported", "14 custom formats not translated". Only conflicts and unproven roots ask for something. A clean setup asks nothing.
4. **Import.** One button.
5. **Stop the old apps.** The screen asks the user to stop Sonarr and Radarr and polls `/system/status` until both stop answering. TorrentLinker then takes ownership. Until then it imports but does not act, so two organisers never run together (decision 5 covers a write that silences them instead).
6. **Done.** The screen lists what the user can now delete (4.5).

### 4.2 Proving a path before applying it

Before a source mapping applies to a whole root, the screen shows one file the source lists under that root:

- its source path, the translated TorrentLinker path, and that it exists there with the same size;
- its torrent, found through `history.downloadId`, with the torrent file's path as Transmission reports it and as TorrentLinker translates it;
- the relationship between the two files.

| Relationship | What it means | How TorrentLinker tells | Consequence |
|---|---|---|---|
| Docker path alias | One file seen under two names, because two containers mount the disk at different paths | A mapping translates one path into the other; one directory entry | Nothing to do |
| Hardlink | Two directory entries for one set of bytes, as Radarr creates from `complete/radarr` when `copyUsingHardlinks` is on and both are on one filesystem (WIKI-R `faq.md`) | Same `st_dev` and `st_ino`, `st_nlink > 1` | With S4 on, nothing changes on disk. With S4 off, the Clean up phase can collapse the pair into one name |
| Independent copy | Two copies, because the hardlink failed, for example separate Docker mounts of one disk (WIKI-R `faq.md`; TRaSH `Hardlinks-and-Instant-Moves`, secondary) | Different inodes, same size, same first and last MiB (`same_media`, `src/torrentlinker/ranger.py:74`) | Shown as space that could be freed; never freed without the user |

A mismatch stops that root only. Its titles are Skipped with the reason, the rest imports.

### 4.3 What happens to files and torrents

- No search, no download, no client add, no move, rename, recheck or delete during Import. Torrent registrations, hashes, save paths and seeding stay as they are.
- Pending downloads in the source's queue are **adopted**: the torrent is already in Transmission, its title gets a follow, and its category folder becomes an Auto provenance. When it completes, TorrentLinker ranges it (with S4, a hardlink into the title's library), as the old app would have.
- Until ownership is taken (4.1 step 5), the guard below applies.

**The guard.** Auto only acts on folders the Owner gave the Provenance role; Organisation never sets a role on a guess (`src/torrentlinker/ranger.py:177`, `:211`). Once a folder has that role, Auto is on by default for a Download Folder (`ranger.py:200`). If the folder is Radarr's `complete/radarr`, each finished film is ranged while Radarr's hardlink already sits in the library. Ranger then finds the twin by title and year (`_twin`, `ranger.py:103`), and the queued move runs the duplicate branch (`file_tasks.py:421`). At equal picture the seeded version wins, and only the torrent's path counts as seeded, so Radarr's library name goes to the Corbeille. The data survives through the torrent's name, but Radarr reports the file missing and, if the film is monitored, searches again. Only backlog entries refuse duplicates (`ranger.py:2207`). Auto completions are not backlog entries (`ranger.py:2172`). For series there is no twin check per episode: `ranger.py:1760` merges into an existing series folder, so an episode under a different Sonarr name lands beside its twin. No test covers either case. Read from the code, not run.

So until the old apps are stopped, Ranger, Auto, Replace and Fichiers' trash and rename refuse files and folders the source owns (its root folders and its download category folders), with a message naming the owner. This guard and an inode-aware twin check (S4) ship in Phase 1, before any Import, because #236's user can hit the trash case today.

### 4.4 Counts

Every source record ends in exactly one bucket, with a reason code, per source instance and per kind (series, episodes, episode files, movies, movie files) plus settings (profiles, custom formats, exclusions, tags):

- **Imported.**
- **Skipped**: unmapped or unproven root, no file, title excluded by the user.
- **Conflicted**: identity ambiguous, two source titles on one TorrentLinker title, two files on one destination, size differs at the translated path, one hash in two clients.
- **Unsupported**: Usenet download, daily series, a field with no destination (counted per field).

The screen shows the first 20 records of each bucket and offers the full list as a download. A clean import shows four numbers and nothing else.

### 4.5 Clean up and "what you can delete"

After ownership is taken, the screen lists:

- the Sonarr and Radarr containers and their config volumes;
- Prowlarr's app sync entries for them, if Prowlarr is used (its Indexers stay useful to TorrentLinker through ADR-0024);
- nothing in Transmission: categories, save paths and torrents stay, and TorrentLinker now ranges what lands there.

TorrentLinker keeps the raw JSON it read from each source in its config volume, so the import can be explained or re-run after the apps are gone.

With S4 unticked, the user can later collapse hardlinked pairs into one name: the torrent's name is renamed onto the library name through the client, and the extra name goes to the Corbeille. ADR-0029 allows it under the storage roots. Collapsing never runs as part of Import.

## 5. Edge cases

| Case | Behaviour |
|---|---|
| Partial adoption | A user can import Radarr alone, or skip roots. Ownership is per title, so a skipped root stays the old app's until a later import. |
| Ambiguous identity | No TMDb id and no translation from TVDB, or a TMDb id held by another title: Conflicted, never guessed from the title (same stance as RSS rules, `docs/guide/en/rss.md`). |
| Duplicate editions | Radarr has one file per movie (`Movies/Movie.cs`, SRC-R). A second edition already in the TorrentLinker library is a Conflict shown in Ranger's existing pair view. |
| Unmapped volume | Root reported as unmapped; its titles Skipped. The rest imports. |
| Source or client unavailable | Reading stops and nothing is written. Missing storage is never treated as empty (existing rule, `docs/guide/en/web-docker.md`). |
| Repeated import | Records are keyed by `(source instance, source record id)`. A re-run updates records TorrentLinker has not changed since and reports the others as Conflicted. Never a duplicate. |
| Interruption | The run is journaled like a Tâche batch; a restart marks it interrupted and offers to resume from the last finished kind. Nothing is replayed silently. |
| User never stops the old apps | TorrentLinker keeps the guard and does not act on those titles. The screen says what is waiting. |
| Rollback | Before ownership: remove every record stamped with the run id; nothing else changed. After ownership: remove records stamped with the run id **and** unchanged since, keep and list the others, untick the switches Import ticked, and leave files where TorrentLinker's Tâches put them (each has its own undo, ADR-0029 rule 4). Restarting the old apps is the user's step; their databases were never written. |

## 6. Worked walkthrough for #236

### 6.1 The setup as described

One Transmission container, Sonarr and Radarr, two disks, everything in Docker. From the issue:

| TorrentLinker path (as the user tried) | Transmission path (as the user tried) |
|---|---|
| `/data/extdrivemovies/Movies` | `/extdrivemovies/transmission/complete/radarr` |
| `/data/extdrive/Kids animes` | `/extdrive/transmission/complete/radarr-kids` |
| `/data/extdrive/Kids TV Show` | `/extdrive/transmission/complete/tv-sonarr` |
| `/data/extdrive/Manga animes` | `/extdrive/transmission/complete/tv-sonarr` |
| `/data/extdrive/TV Shows` | `/extdrive/transmission/complete/tv-sonarr` |

The left column is the libraries; the right column is Transmission's download folders. They are different directories, joined (when it worked) by hardlinks made by Sonarr and Radarr. A Path Mapping cannot express that. It only says "this prefix here is that prefix there". The check counts, for each mapping, the client torrents whose folder exists after translation (`src/torrentlinker/paths.py:376`). With `/data/extdrivemovies/Movies` mapped to `.../complete/radarr`, the torrent folder `.../complete/radarr/Film.2020...` translates to `/data/extdrivemovies/Movies/Film.2020...`, which does not exist. Mapping `/data/extdrivemovies` to `/extdrivemovies` works because that is the mount. (The exact error text the user saw is **UNVERIFIED**.)

The belief that TorrentLinker takes one root folder comes from the Compose example (`TL_STORAGE_ROOTS: /data`). Several roots are accepted, separated by `:` (`src/torrentlinker/web/server.py:98`), and mounting both disks under `/data` also works.

### 6.2 Correct configuration today

Mounts in the TorrentLinker container: host disk 1 at `/data/extdrivemovies`, host disk 2 at `/data/extdrive`, read-write if Fichiers or Organisation will ever act (ADR-0029 consequences).

Two Path Mappings, one per disk:

| This app | Torrent Client |
|---|---|
| `/data/extdrivemovies` | `/extdrivemovies` |
| `/data/extdrive` | `/extdrive` |

Library Folders: the five library directories, each with its Content Kind (Movies and Kids animes as films, the three TV folders as series). Kids folders get the Member grants and Age Rating limits the household needs.

Leave Transmission's save paths alone. Existing seeds keep running.

Until Import exists, give the `complete/*` folders no role in Organisation and create no organised library over the Sonarr and Radarr folders (4.3).

### 6.3 The same user once Import ships (illustrative counts, not measured)

1. Connect Radarr and Sonarr. The Radarr and Sonarr container paths are not in the issue; say Radarr sees `/movies` and `/movies-kids`, Sonarr `/tv`, `/tv-kids` and `/anime`. Suffix matching proposes the five library folders.
2. Proofs: `Movies` → **hardlink** with `complete/radarr`. `Kids animes` → **independent copy** (what happens if Radarr saw the two folders through separate mounts). The user learns that the kids' films take twice the space, without anything being deleted.
3. Counts, for example: 412 movies imported, 9 skipped (no file), 2 conflicted (ambiguous identity). 61 series and 4,880 episode files imported, 3 conflicted (no TMDb id, TVDB translation failed), 1 unsupported (daily). Dropped: tags, 14 custom formats.
4. Switches ticked: Follow, Download automatically, Episodes as they air, Link into the library (the source had hardlinks on), Keep my naming, Upgrade automatically, Try another release, Each title keeps its library, Trust release names.
5. Import, then stop both containers. TorrentLinker takes over.
6. A new episode of a followed kids' series finishes in `complete/tv-sonarr`. S8 routes it to `Kids TV Show` because the series came from Sonarr's `/tv-kids` root; S4 hardlinks it there under the imported naming; the torrent keeps seeding from `complete/tv-sonarr`. That is what Sonarr did, and what TorrentLinker cannot do today with three libraries on one download folder.

### 6.4 Short answer the maintainer could post on #236 (French, for review)

> Bonjour, une seule instance suffit.
>
> 1. Le mapping se fait par point de montage, pas par dossier de bibliothèque. Avec vos volumes, il en faut deux : `/data/extdrivemovies` ↔ `/extdrivemovies` et `/data/extdrive` ↔ `/extdrive`. Les dossiers `transmission/complete/...` et vos bibliothèques sont des dossiers différents, reliés par les hardlinks de Sonarr/Radarr : un mapping ne peut pas les relier, d'où l'erreur.
> 2. Ajoutez vos cinq bibliothèques comme dossiers de bibliothèque. TorrentLinker accepte plusieurs racines (`TL_STORAGE_ROOTS=/data/extdrivemovies:/data/extdrive`) ou un seul `/data` qui contient les deux disques.
> 3. Ne changez rien dans Transmission : les chemins de partage restent ceux du client, vos torrents continuent de seeder.
> 4. Aujourd'hui, un fichier hardlinké par Sonarr/Radarr apparaît comme non partagé dans TorrentLinker, parce qu'il compare les chemins et pas les fichiers. C'est sans risque, mais le compte est faux.
> 5. Tant que Sonarr et Radarr tournent, ne donnez aucun rôle aux dossiers `complete/*` dans Fichiers → Organisation : TorrentLinker rangerait les films que Radarr a déjà rangés et mettrait la copie de Radarr à la corbeille.
>
> Un import depuis Sonarr et Radarr est prévu : il reprendra vos séries, films et dossiers pour que vous puissiez les arrêter ensuite.

Points 4 and 5 should link the Phase 1 issues, and the last line should only be posted once the owner confirms the plan.

## 7. Implementation backlog

The shared fixture **F236**: two temporary "disks" (one filesystem so hardlinks work, plus a mocked `st_dev` for the copy case), a fake Transmission over RPC with torrents in `complete/radarr`, `complete/radarr-kids` and `complete/tv-sonarr`, and fake Sonarr and Radarr HTTP servers serving recorded JSON matching SPEC-S and SPEC-R. Each fake fails the test on any write it was not told to expect. No test reaches a real client (`tests/conftest.py` guard).

### Phase 0: answer and document

- 0.1 Post the #236 reply after the owner reviews it.
- 0.2 Guide section "Coming from Sonarr or Radarr" in `docs/guide/en/web-docker.md` and `docs/guide/fr/`: mappings per mount, hardlinks, keep Organisation off the old apps' folders for now.

### Phase 1: read and guard (smallest useful release)

- 1.1 **Source connector.** `GET`-only client with the allowlist and refusals of 2.1; version gate on `/system/status`.
  Tests: any non-`GET`, `/command`, `/release*`, `*/test*` raises before sending; an unknown major version is refused.
- 1.2 **Inventory reader** for the endpoints in 2.3, with paging and case-insensitive `downloadId` matching.
  Tests: F236 recorded JSON; a series with `tmdbId` 0.
- 1.3 **Source path mappings and proof** (4.2).
  Tests on F236: `Movies` → hardlink, `Kids animes` → independent, an unmounted root → Skipped.
- 1.4 **Inode-aware reconciliation.** A Local Item whose files share `(st_dev, st_ino)` with a client torrent's files is Seeded.
  Tests: `os.link` → Seeded; copy → Orphan; one of two linked → Partially Seeded; existing `reconcile` tests unchanged.
- 1.5 **Twin by inode in Ranger.** `same_media` and `_twin` treat a same-inode pair as one file, never as a duplicate to trash.
  Test: Auto completion in a Provenance whose film has a hardlinked twin in the library trashes nothing (fixes the case in 4.3).
- 1.6 **Guard.** Ranger, Auto, Replace and Fichiers refuse folders a connected source owns, naming the owner; per-action Owner override.
  Test: a torrent completing in `complete/tv-sonarr` with Auto on queues no Tâche while Sonarr is connected and running.
- 1.7 **Dry run.** Counts and reasons of 4.4, persisted, repeatable, nothing written.
  Test: two F236 dry runs give identical output.

### Phase 2: switches (films first, then series)

Each switch is its own issue. Every test runs twice: switch off gives today's behaviour unchanged, switch on gives the Sonarr/Radarr behaviour.

- 2.1 **S1 Follow** for films and series, with per-season state (S11) and delay (S10).
  Test: a followed film appearing in a new Catalogue entry is found; with S2 off it becomes a pending item for review.
- 2.2 **S2 Download automatically** through the RSS dispatcher and its budgets.
  Test: with S2 on, the same film is queued and sent within the daily limits; the disk reserve still blocks.
- 2.3 **S8 Each title keeps its library.**
  Test: F236, a kids' series completing in `complete/tv-sonarr` lands in `Kids TV Show`.
- 2.4 **S4 Link into the library.**
  Tests: same disk → hardlink, torrent untouched and still seeding; different `st_dev` → copy; Replace and Fin du partage remove both names; the Corbeille restores both.
- 2.5 **S5 Keep my naming.**
  Tests: Radarr's default format and Sonarr's default episode format convert to templates and render the same names as the source for F236 files; an unsupported token is reported.
- 2.6 **S6 Upgrade automatically** for films, then episodes and packs.
  Test: a release above the cutoff replaces the file by itself; one at the cutoff does not.
- 2.7 **S7 Try another release.**
  Tests: a failed Verification blocklists the release and the next is queued; an uncertain send still waits for review.
- 2.8 **S3 Episodes as they air.**
  Test: a followed airing series takes `S02E05` when it appears; a later pack of S02 is taken only if S6 allows it.
- 2.9 **S9 Trust release names.**
  Test: with S9 off, a name-only `1080p` does not satisfy `required.quality`; with S9 on it does, and the explanation says the fact came from the name.

### Phase 3: the Import click

- 3.1 Records with identity (TMDb; TVDB translated through TMDb `find`), library from root, provenance evidence from `sceneName`.
  Tests: TVDB-only series translated; ambiguous → Conflicted; re-run idempotent.
- 3.2 Follows from `monitored`, per-season state, delays, exclusions as "never propose" marks.
- 3.3 Profile and custom format translation (end of section 3).
  Test: allowed 1080p and 720p with cutoff 1080p → `required.quality` both, `preferred.quality` 1080p first, upgrade target 1080p.
- 3.4 Switches ticked from the source settings (S4 from `copyUsingHardlinks`, S6 from `upgradeAllowed`, S5 from `config/naming`).
- 3.5 Adoption of the queue: follows plus Auto provenances for the download category folders.
  Test: a pending torrent in F236 completes after ownership and is ranged like the old app would.
- 3.6 Stop detection and ownership flip (4.1 step 5); guard lifted only after both sources stop answering.
- 3.7 Snapshot of the raw source JSON, and rollback by run id (section 5).
  Test: change one imported record, roll back, that record stays and is listed.

### Phase 4: clean up

- 4.1 "What you can delete" list (4.5).
- 4.2 Optional collapse of hardlinked pairs when S4 is off.
  Test: a pair becomes one library name with the torrent still seeding after a recheck, the extra name in the Corbeille.

### Not planned unless asked

Usenet, Newznab, import lists, collections, daily series, scene numbering, offline backup import.

## Decisions the owner must make

Settled on 2026-12-10: the goal is eviction; Sonarr/Radarr behaviours become switches, on by default for migrating users.

1. **Hardlinked library (S4).** Amend ADR-0029 so a hardlinked tree is an allowed option. ADR-0029 rejected it because "a release replacing the film would drop the hardlink silently"; S4 answers that by making Replace remove both names.
2. **Automatic downloads (S2).** Which daily limits does a migrated user get? Sonarr and Radarr have none; TorrentLinker's defaults are 10 GiB and 20 torrents a day.
3. **Owner follows and episodes (S1, S3).** Confirm that ADR-0030's limits (no episodes, nothing downloads on its own) stay for Members and not for the Owner's own follows.
4. **Release names as facts (S9).** The RSS guide says title words are never proof. Is a switch that relaxes it acceptable?
5. **Stopping the old apps.** Wait until the user stops them (recommended, no write), or let Import write once to each (`PUT /api/v3/downloadclient/{id}` with `enable: false`) so they can run but no longer grab or import? Whether a disabled client also stops Completed Download Handling is **UNVERIFIED**.
6. **API key custody.** The source key gives full control. Keep it in `credentials.enc`, or drop it after Import (the snapshot keeps what was read)?
7. **Usenet.** Confirm it stays out of scope, so Usenet users are told at Connect that they cannot evict.
8. **TVDB.** Translate to TMDb only, or keep `tvdbId` as a second identity for series TMDb cannot match?
9. **Other Torznab Indexers.** Follows search the Trackers (c411, tr4ker). May they also download from Indexers imported from Prowlarr, as Sonarr and Radarr do? Whether the download queue accepts them today is **UNVERIFIED**.

## Unverified assumptions

- Sonarr `languageProfileId` is unused in v4 and later.
- `downloadId` is the uppercase infohash for clients other than Transmission.
- Completed Download Handling imports a grabbed download even after unmonitoring (source read by grep, not run), and whether a disabled download client stops it.
- No read-only API key exists in Sonarr 5 or Radarr 7.
- Ranger's twin behaviour in 4.3 is read from the code (`ranger.py:1731`, `:1747`, `file_tasks.py:421`), not run.
- The exact error message in #236 and the container paths of the user's Sonarr and Radarr.
- No date-based (daily) series handling exists in TorrentLinker (grep only).
- TMDb `find` with `external_source=tvdb_id` (documented endpoint, not fetched here).
- Whether the download queue accepts releases from Indexers other than c411 and tr4ker.
