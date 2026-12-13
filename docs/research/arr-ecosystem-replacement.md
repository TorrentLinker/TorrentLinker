# Which other *arr apps TorrentLinker could replace

Companion to [sonarr-radarr-migration.md](sonarr-radarr-migration.md), which covers Sonarr and Radarr. Written 2026-12-10 from public sources (release pages, READMEs, wikis, OpenAPI files) and a read-only reading of this repository. Nothing was run against a live instance. **UNVERIFIED** marks facts the sources did not confirm.

The goal is the same as for Sonarr and Radarr: the user clicks Import, then deletes the old app. Where an app behaves differently, the TorrentLinker feature that adapts gets a switch, ticked for migrating users.

## Summary

| App | Verdict | What blocks a full replacement | Import path |
|---|---|---|---|
| cross-seed | **Replace now** | Nothing for its core job; RSS-triggered instant matching is slower in TorrentLinker | Nothing to import: its config is Torznab URLs and clients TorrentLinker already has |
| Recyclarr, Configarr | **Obsolete** once Sonarr and Radarr are gone | Nothing | None; profiles come from the Sonarr/Radarr import |
| Huntarr, Newtarr | **Obsolete** once follows exist (#245) | Follows | None |
| Seerr (Overseerr, Jellyseerr), Ombi | **Replace** for households that watch in Médias | Households on Plex or Jellyfin keep their media server, so they keep a request app tied to it | Users and pending requests through the Seerr API |
| Readarr (retired), Chaptarr, Bookshelf, LazyLibrarian | **Replace after follows**; strong case because Readarr is dead | Author and book follows, audiobooks | Scan the library folders (Chaptarr's own advice); Readarr's API for monitored books if it still starts |
| Lidarr | **Replace after follows and music naming** | Artist and album follows, music quality profiles, music Organisation template | Lidarr `/api/v1` |
| Whisparr | **Replace after follows**, low priority | StashDB/TPDB identity | Whisparr API (Servarr style, **UNVERIFIED** version) |
| Mylar3, Kapowarr | **Partial**, low priority | ComicVine identity, issue follows | Scan the library folders |
| Unpackerr | **Replace with one switch** | Unpack on completion; FLAC/APE cue splitting | None |
| Decluttarr, Cleanuparr | **Mostly obsolete** after #251 (Try another release) | Stalled-download detection, malware blocking | None |
| qbit_manage | **Partial** | Share limits, unregistered-torrent tagging, automatic rules | None |
| Prowlarr, Jackett | **Replace only for Torznab-native indexers** | TorrentLinker needs a Torznab endpoint; scraping definitions stay in Prowlarr/Jackett | Already exists: Indexer import (ADR-0024) |
| Maintainerr | **Partial** | Rules that clean watched media | None |
| autobrr | **Gap** (IRC) | IRC announce listening | None |
| Notifiarr | **Partial** | Discord, Telegram and other channels | None |
| Bazarr | **Gap** | Subtitle providers | None |
| Tdarr, FileFlows | **Out of scope by design** | ADR-0029 rule 5: a seeded file is never changed in place | None, and a warning (see below) |
| FlareSolverr | **Not a goal** | It exists to get past bot protection; TorrentLinker will not do that | None |

A cross-cutting finding: **Bazarr, Maintainerr, Seerr, Notifiarr, Decluttarr and Cleanuparr all read Sonarr's and Radarr's APIs.** Evicting Sonarr and Radarr breaks them. Either TorrentLinker replaces each of them, or it offers a small Sonarr/Radarr-compatible read API so they keep working (decision 1).

## Per app

### cross-seed

- **Upstream.** Daemon, v6.13.9 (2026-10-22). Searches Torznab indexers from Prowlarr or Jackett, adds matches to qBittorrent, Deluge, Transmission or rTorrent, optionally through hardlinks, symlinks or reflinks (`linkDirs`), RSS scans every 30 minutes and a daily bulk search. <https://www.cross-seed.org/docs/basics/getting-started>, <https://github.com/cross-seed/cross-seed/releases>
- **TorrentLinker today.** Cross-seed is built in (ADR-0024): every complete torrent and every Library Item is searched once per Indexer, paced per Indexer and by c411's hourly budget; Full Matches and Partial Matches above a threshold go in after Verification, the rest waits for review; tags `cross-seed` and the Indexer's name (`src/torrentlinker/crossseed.py`, `docs/guide/en/library.md`). Link Folders keep persistent symlink layouts when names differ (ADR-0020, ADR-0021). Indexers come from Prowlarr or Jackett (`src/torrentlinker/indexer_hub.py`).
- **Difference.** cross-seed also reacts to new RSS items and to webhooks from Sonarr and Radarr at completion. TorrentLinker searches its backlog on a pace. Once TorrentLinker owns downloads, a completion hook inside TorrentLinker replaces the webhook.
- **Interfacing.** Nothing to import: cross-seed's config holds Torznab URLs and client credentials TorrentLinker already has. Its webhook API (`/api/webhook`) is **UNVERIFIED** and not needed. Two cross-seeders on one client would race to add the same torrents, so the user stops cross-seed when they enable TorrentLinker's.
- **Work.** A switch "Cross-seed when a download completes" (on for migrating users); optional reflink support where the filesystem has it.

### Recyclarr and Configarr

- **Upstream.** CLIs that push TRaSH Guides quality profiles and custom formats into Sonarr and Radarr through their APIs. Recyclarr v9.0.0 (2026-11-27), Configarr v1.41.1 (2026-11-29). No inventory of their own. <https://github.com/recyclarr/recyclarr>, <https://github.com/raydak-labs/configarr>
- **TorrentLinker today.** ReleaseScore profiles built from the viewer's equipment, and ReleaseScore profiles shared as Community Items on the Community Site, which is the same idea as a shared profile catalogue.
- **Interfacing.** Nothing to import from them. The Sonarr/Radarr import translates the profiles they produced (#257).
- **Work.** None beyond #257. Optionally, publish a few TRaSH-like ReleaseScore profiles as Community Items.

### Huntarr and Newtarr

- **Upstream.** Huntarr periodically asked the *arrs to search missing and cutoff-unmet items. Its developer deleted the repository in February 2026 after reported security flaws that exposed connected apps' API keys; Newtarr is the fork. <https://piunikaweb.com/2026/02/24/huntarr-security-vulnerability-arr-api-keys-exposed/>, <https://github.com/elfhosted/newtarr>
- **TorrentLinker.** A follow (#245, #253) keeps looking for what is missing and for upgrades (#250, #255) on its own. Nothing to replace beyond that.

### Seerr (Overseerr, Jellyseerr) and Ombi

- **Upstream.** Overseerr was archived on 2026-02-15 and merged with Jellyseerr into Seerr v3.5.2 (2026-11-12). Seerr supports Jellyfin, Plex and Emby, and sends requests to Sonarr and Radarr. API: `{server}/api/v1`, `X-Api-Key` header or session cookie, spec at <https://raw.githubusercontent.com/seerr-team/seerr/develop/seerr-api.yml>. The `/request`, `/user` and `/media` paths are **UNVERIFIED** (the spec was truncated when read). Ombi v4.53.10 (2026-05-30) does the same and also feeds Lidarr; its API is **UNVERIFIED**. <https://github.com/sct/overseerr>, <https://docs.seerr.dev/>, <https://github.com/Ombi-app/Ombi>
- **TorrentLinker today.** Members, Permissions, Requests for Tracker Films and Season Requests for Tracker Series, Wishes for titles the Trackers lack, Household Asks from Viewers, shared quotas, Approvers, Age Ratings, "Suivre la série", and notices in the app, by mail and Web Push (ADR-0022, ADR-0028, ADR-0030, `src/torrentlinker/member_requests.py`, `src/torrentlinker/member_notifications.py`).
- **Difference.** Seerr serves households that watch in Plex, Jellyfin or Emby and signs them in with those accounts. TorrentLinker serves households that watch in Médias, with its own accounts. Seerr can request anything TMDb knows; TorrentLinker's Requests name a Tracker Film or Series, and Wishes cover the rest.
- **Interfacing.** Import from Seerr: users (to propose Members, never with their media-server passwords), pending and approved requests (to Requests or Wishes by TMDb id), quotas. A user who keeps Jellyfin or Plex keeps Seerr, and Seerr needs Sonarr and Radarr, which is where the compatible API (decision 1) matters.
- **Work.** Seerr import; optionally sign-in with a Jellyfin account for Members.

### Readarr, Chaptarr, Bookshelf, LazyLibrarian

- **Upstream.** Readarr is retired: the repository was archived on 2025-06-27 and its metadata servers are gone, so it can no longer search or match. <https://api.github.com/repos/Readarr/Readarr>, <https://wiki.servarr.com/readarr>, <https://store.elfhosted.com/blog/2026/08/10/chaptarr-has-arrived-grimmory-steps-up-and-readarr-sails-away/>. Chaptarr is a fork in beta for ebooks and audiobooks with no database migration: it re-imports library folders. Bookshelf (Goodreads metadata, Readarr database support) is **UNVERIFIED**. LazyLibrarian is an older independent tool with direct download.
- **TorrentLinker today.** Ebook Content Kind, read-only local books and a hidden reading room (`src/torrentlinker/ebooks.py`), comics in CBZ and CBR, offline book editions from Open Library (`src/torrentlinker/edition_catalogue.py`), Reseed and Upload of ebooks.
- **Gaps.** No author or book follow, no audiobook handling found (grep for `m4b` and `audiobook` returned nothing), no book naming template.
- **Interfacing.** The library folders are the source of truth, as Chaptarr itself assumes: register them as Library Folders and let the scan find the books. If Readarr still starts, its local `/api/v1` (`author`, `book`, `bookfile`, **UNVERIFIED**) gives monitored books and Goodreads ids for follows.
- **Work.** Follow by book (ISBN or Open Library work id) and by author; audiobook Content Kind or a flag on ebooks; book naming template. Users left without a working Readarr make this the best-placed replacement after Sonarr and Radarr.

### Lidarr

- **Upstream.** Maintained, v3.1.6 (2026-10-26). API `/api/v1`, OpenAPI at <https://raw.githubusercontent.com/Lidarr/Lidarr/develop/src/Lidarr.Api.V1/openapi.json>. Confirmed paths include `/artist`, `/album`, `/album/monitor`, `/history`, `/wanted/cutoff`, `/system/backup`; `trackfile`, `queue`, `qualityprofile`, `metadataprofile`, `rootfolder` and `wanted/missing` are **UNVERIFIED** in the part read. Identity is MusicBrainz artist and release group ids (**UNVERIFIED** in the fetched material).
- **TorrentLinker today.** Music Content Kind; matching a tracker artist and album to a MusicBrainz release group across pressings (`src/torrentlinker/music_matching.py`); tracklist verification against a torrent's audio files (`src/torrentlinker/music_tracklists.py`); Discogs identity without guessing the pressing (`src/torrentlinker/discogs_matching.py`); Médias music with albums, artists, tracks, queue and playlists; Upload of music.
- **Gaps.** Artist and album follows, music quality profiles (FLAC vs MP3 bitrates), a music Organisation template, retagging.
- **Interfacing.** Read `/api/v1/artist`, `/album`, the track files, root folders, profiles, history and queue, as the Sonarr importer does (#240 generalised). MusicBrainz ids map directly onto `music_matching`.
- **Work.** The Sonarr/Radarr switches applied to music: follow (artist, album), music template, quality translation. A smaller job than Sonarr because the identity layer already exists.

### Whisparr

- **Upstream.** Maintained, v2.3.0 (2026-11-18); v3 in development. Metadata from StashDB and TPDB. v2 is Sonarr-based and v3 Radarr-based, so its API is probably Servarr `/api/v3` (**UNVERIFIED**). <https://wiki.servarr.com/whisparr>
- **TorrentLinker today.** Adult Content Kind, offered only when adult content is enabled, with its own XXX view in Médias that never mixes with other tabs (`src/torrentlinker/domain.py`, `docs/guide/en/media.md`), and the adult Permission for Members.
- **Gaps.** StashDB or TPDB identity, follows.
- **Interfacing.** Same importer as Sonarr or Radarr depending on the Whisparr line.
- **Work.** Low priority. Needs an identity source decision first.

### Mylar3 and Kapowarr

- **Upstream.** Mylar3 (last tag v0.8.3, 2025-08-17) and Kapowarr (V1.3.2, 2026-09-14) manage comics, with ComicVine ids (**UNVERIFIED**). Mylar3 uses Usenet, torrents and direct download. <https://github.com/mylar3/mylar3>, <https://casvt.github.io/Kapowarr/>
- **TorrentLinker today.** CBZ and CBR are read as ebooks (`src/torrentlinker/ebooks.py`).
- **Gaps.** ComicVine identity, series and issue follows.
- **Work.** Low priority; scan the folders first.

### Unpackerr

- **Upstream.** v1.1.0 (2026-11-30). Extracts rar, zip, 7z, ISO and more in the download folder so the *arrs can import, or watches folders alone; splits FLAC and APE with cue sheets. <https://github.com/Unpackerr/unpackerr>
- **TorrentLinker today.** Unpacking a Library archive into a new folder next to it so its contents can be Reseeded, on the user's decision, keeping the archive (ADR-0007, `src/torrentlinker/archives.py`).
- **Gap.** Unpacking on completion so Auto can range the result.
- **Work.** Switch "Unpack on completion", ticked for migrating users: the archive stays and seeds, the unpacked copy goes to the library. Cue splitting stays out unless asked.

### Decluttarr and Cleanuparr

- **Upstream.** Both poll the *arr queues and remove stalled, failed, slow or unmonitored downloads, then trigger a new search. Cleanuparr v2.11.3 (2026-11-29) adds a strike system, a malware blocker, seeding rules and hardlink-aware orphan removal. <https://github.com/ManiMatter/decluttarr>, <https://github.com/Cleanuparr/Cleanuparr>
- **TorrentLinker after #251.** "Try another release" blocks a failed release and queues the next one; uncertain sends still wait for review.
- **Gaps.** Stalled detection (no progress for N hours), blocking releases with dangerous file types (`.exe`, `.lnk` in a video release).
- **Interfacing.** They act through Sonarr's and Radarr's queues, so they stop working at eviction anyway.
- **Work.** Add stalled detection and a dangerous-file check to #251.

### qbit_manage

- **Upstream.** v5.0.0 (2026-11-29), qBittorrent only. Tags by tracker, sets categories from save paths, removes orphaned files and unregistered torrents, applies share limits, tags torrents without hardlinks, has a recycle bin. Does not talk to the *arrs. <https://github.com/StuffAnThings/qbit_manage>
- **TorrentLinker today.** Torrents grouped by tracker from announce hosts, categories and personal tags, bulk selection and actions, reviewed announce changes per Tracker (`src/torrentlinker/torrent_management.py`, `src/torrentlinker/tracker_updates.py`, `docs/guide/en/torrents.md`); Fichiers knows which files no torrent uses (`src/torrentlinker/file_tasks.py`); the Corbeille plays the recycle bin's role (ADR-0029). Works with all six clients, not only qBittorrent.
- **Gaps.** Share limits by rule, tagging unregistered torrents, automatic rules on a schedule.
- **Interfacing.** None. Two tools tagging the same client is harmless; two tools removing torrents is not, so the user turns off qbit_manage's removals first.
- **Work.** An "Orphaned files" view in Fichiers (files in Download Folders that no torrent uses), and an "Unregistered" filter in Torrents. Share limits deserve care: on c411 and tr4ker, removing seeds costs Zen and Credits.

### Prowlarr and Jackett

- **Upstream.** Prowlarr v3.1.0 (2026-11-23) manages indexers, syncs them to the *arrs and serves Torznab and Newznab at `/{indexerId}/api`. Jackett v0.25.126 (2026-12-10) serves Torznab at `/api/v2.0/indexers/<id>/results/torznab/api`. Both scrape sites without an API through indexer definitions, optionally through FlareSolverr. <https://wiki.servarr.com/prowlarr/faq>, <https://github.com/Jackett/Jackett>
- **TorrentLinker today.** Indexers are Torznab endpoints, added by hand or imported from Prowlarr or Jackett, with their own pacing and rate limits; c411 and tr4ker are full Trackers (ADR-0024, ADR-0025).
- **Difference.** TorrentLinker does not scrape sites, and that is the right line: scraping definitions are a large, fast-moving body of work, and some need bot-protection bypass.
- **Interfacing.** Already built. After eviction, Prowlarr's app sync to Sonarr and Radarr becomes useless; Prowlarr itself stays for any indexer that is not Torznab-native.
- **Work.** None. A user with only c411 and tr4ker can delete Prowlarr today.

### Maintainerr

- **Upstream.** v3.34.0 (2026-12-09). Rules over Plex, Jellyfin or Emby libraries: after a grace period it deletes files, unmonitors or deletes in the *arrs, changes profiles or clears requests. Integrates with Sonarr, Radarr, Seerr, Ombi, Tautulli. Swagger at `/api/swagger`. <https://github.com/Maintainerr/Maintainerr>
- **TorrentLinker today.** Watch state per account and Viewer in Médias, the Corbeille with retention, Fin du partage (a time and/or ratio before removing a replaced release), Disques proposing moves off a full disk (`src/torrentlinker/rebalance.py`).
- **Gap.** Rules such as "watched by everyone and older than 60 days".
- **Interfacing.** Maintainerr reads the media server and acts through the *arrs, so it breaks at eviction unless the compatible API exists.
- **Work.** Cleanup rules on Médias watch state that end in the Corbeille and wait for Fin du partage, so a rule never cuts a seed short.

### autobrr

- **Upstream.** v1.92.0 (2026-12-03). Listens to tracker IRC announce channels and RSS, filters, and sends torrents to clients or *arrs within seconds of upload; torrent only. Docs page unavailable when read, details **UNVERIFIED**. <https://github.com/autobrr/autobrr>
- **TorrentLinker today.** RSS subscriptions polled every 15 minutes or more, tr4ker's passkey feed, rule modes up to automatic downloads (`src/torrentlinker/feeds.py`, `docs/guide/en/rss.md`).
- **Gap.** IRC. autobrr's value is racing: grabbing in the first minutes for ratio.
- **Work.** Only if c411 or tr4ker announce on IRC and the owner wants racing (decision 3).

### Notifiarr

- **Upstream.** Hosted notification service with a local client; supports the *arrs, Plex, Jellyfin, Seerr; TRaSH custom-format sync is a paid feature. No public API. <https://notifiarr.wiki/>
- **TorrentLinker today.** Durable in-app notices, opt-in mail and Web Push (`src/torrentlinker/member_notifications.py`).
- **Gap.** Discord, Telegram, ntfy, Gotify and the like.
- **Work.** One outgoing webhook channel (JSON POST to a user URL) covers most of them through their own webhook endpoints.

### Bazarr

- **Upstream.** v1.6.2 (2026-09-26). Reads Sonarr's and Radarr's inventories, fetches subtitles from providers, writes `.srt` files beside the media (**UNVERIFIED**). <https://wiki.bazarr.media/>
- **TorrentLinker today.** Médias lists the subtitle tracks a file carries and lets the viewer pick one (`src/torrentlinker/media_tracks.py`; whether sidecar `.srt` files are picked up is **UNVERIFIED**). No provider fetching.
- **Interfacing.** Bazarr breaks at eviction because its only inventory sources are Sonarr and Radarr. Writing `.srt` next to a seeded file is safe for seeding only when the `.srt` is not part of the torrent.
- **Work.** Either the compatible API (decision 1) so Bazarr keeps running, or a subtitles feature with providers. The first is cheaper and keeps a mature tool.

### Tdarr and FileFlows

- **Upstream.** Tdarr 3.12.00 (2026-12-09) and FileFlows transcode or remux library files in place, reading the disk directly. <https://docs.tdarr.io/docs/api/>, <https://fileflows.com/docs>
- **TorrentLinker's position.** ADR-0029 rule 5: the app never edits a seeded file's content; conversions write a new file. For playback, Médias converts on the fly without changing files (`src/torrentlinker/media_conversion.py`).
- **Interfacing.** A warning rather than an integration: Tdarr rewriting a file that a torrent seeds makes the torrent fail its check. The migration guide (#244) should say so, and Torrents could flag a seeded file whose size or date changed.
- **Work.** None to replace; the warning only.

### FlareSolverr

Exists to get past Cloudflare's bot protection for Prowlarr and Jackett. TorrentLinker will not do this. Users keep it next to Prowlarr if they need it.

## Interfacing: what an importer reads

| App | API | Auth | Read for import |
|---|---|---|---|
| Lidarr | `/api/v1` | `X-Api-Key` (**UNVERIFIED** for Lidarr) | `system/status`, `artist`, `album`, track files, `rootfolder`, `qualityprofile`, `metadataprofile`, `history`, `queue` |
| Readarr (if it starts) | `/api/v1` (**UNVERIFIED**) | `X-Api-Key` | `author`, `book`, `bookfile`, `rootfolder` |
| Whisparr | `/api/v3` (**UNVERIFIED**) | `X-Api-Key` | As Sonarr (v2) or Radarr (v3) |
| Seerr | `/api/v1` | `X-Api-Key` or session cookie | users, requests, quotas (**UNVERIFIED** paths) |
| Ombi | **UNVERIFIED** | `ApiKey` header (**UNVERIFIED**) | users, requests |
| Prowlarr, Jackett | Torznab per indexer | API key | Already imported (ADR-0024) |

Every importer reuses the rules of the Sonarr/Radarr connector (#240): GET only, refusals enforced by the transport, a version gate, and the path proof on one real file per root (#242).

## Decisions the owner must make

1. **A Sonarr/Radarr-compatible read API.** Bazarr, Maintainerr, Seerr, Notifiarr, Decluttarr and Cleanuparr read Sonarr and Radarr. TorrentLinker could serve a small read-only subset (`system/status`, `series`, `episode`, `episodefile`, `movie`, `moviefile`, `rootfolder`, `tag`) from its own records so they keep working after eviction. It is cheaper than replacing Bazarr, but it is a public contract to maintain.
2. **Order after Sonarr and Radarr.** Suggested: cross-seed and Unpackerr switches (small), then Readarr (its users have nothing that works), then Lidarr, then the rest.
3. **IRC racing (autobrr).** In or out of scope?
4. **Seerr households.** Support Members who sign in with a Jellyfin account, or keep TorrentLinker accounts only?
5. **Audiobooks.** A Content Kind of their own, or a flag on ebooks?
