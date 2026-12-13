# Release plan: TorrentLinker 1.0.0-beta.52

Drafted 13 December 2026. Base: `origin/main` at `00107714`, 181 commits after `v1.0.0-beta.51` (2 December).

## 1. What ships

| Area | Tickets |
|---|---|
| Evicting the *arr stack | #238–#273, #276–#292 (spec #275). #274 is dropped. |
| Requests and members | #225 (Demandes design), #229 (trust votes), #234 (agent profile tool), #166 (daily Plan) |
| c411 | #187 (requests tab), #72 (Zen rounding) |
| Player and Media Center | #295, #296, #297, #298, plus the member playback buffer fix `2ab364f5` |
| c411 notifications (#299, section 7) | Removed and superseded torrents found from c411 notifications, with a proposed replacement |
| Downloads | #328: downloads follow the client's "add stopped" preference, with a per-batch choice in the queue (forum request, 13 December) |
| Platform | #227 (feature switches), #232 (atomic migrations), #125, #235, #285, the request-latency fix `449f4bca`, the Demandes acceptance fix `6ed9a261` |

The release also unblocks #186, #226 and #231: their reporters need a build with the crash-trace fix `5f4d0bbd`.

**Not in this release:** #47–#50 (the owner's 1.0 revisions), tr4ker as a Tracker, and Windows and macOS evidence for #122 and #126.

## 2. Exit criteria

The release is tagged only when all of these hold:

1. Every scenario in section 4 passes on real applications, or its gap is written in the release notes and on #275 with the evidence still needed.
2. Every failure found has a code fix and a test (never a hand repair of the data), merged before the tag.
3. The full suite has no failures. The 13 Qt tests that only fail in one long run are fixed, or isolated by a documented change to how they run.
4. Ruff, ruff format and mypy are clean. The browser tests (`TL_WEB_BROWSER=1`) pass.
5. One CI run is green on the release commit. Every commit since beta.51 was pushed with `[skip ci]`, so this run is the first.
6. The release notes, the English and French guides, their screenshots, the README and `CONTEXT.md` describe what users now see.
7. A Catalogue export less than 48 h old is uploaded.

## 3. The release sandbox

The sandbox extends `scripts/arr_sandbox.py` (#292) into one disposable environment.

- **Network:** an internal Docker network, `tl-release-net`, with no internet access. Containers are named `tlrel-*` and carry the label `tl.throwaway=release-beta52`. No ports are published.
- **Storage:** everything lives under `/storage/claude/torrentlinker/tmp/release-beta52/`, on the SATA SSD. No tmpfs, `/tmp`, `/dev/shm` or `/saves`.
- **Your live setup is untouched:** your containers, volumes, clients (8080, 8112, 9091) and library. Teardown removes only `tlrel-*` containers and the network, and keeps logs and evidence.

| Role | Real application | Notes |
|---|---|---|
| TorrentLinker under test | Image built from the release candidate, run as `tlrel-tl` | The real Docker deployment. Driven through its HTTP API and Playwright (Chromium) for screens. |
| Old apps | Radarr 7 and 4.7.5, Sonarr 4, Lidarr 3, Readarr 0.4, Whisparr 2.3, Prowlarr, Jellyseerr, Ombi, Mylar3, Kapowarr | Already proven by #292; reused. |
| Torrent clients | Transmission 4.1.3, qBittorrent 5.3.0, Deluge 2.2.0 | Downloads happen for real, peer to peer, inside the network. |
| Seeder | A second Transmission holding the source releases | Stopping it is how a download stalls (#251, #262). |
| Tracker | opentracker | Plus a small tracker that answers "Unregistered torrent" for #264. |
| Indexers | A local Torznab and Newznab server serving real `.torrent` and `.nzb` files built from the sandbox media, also added to Prowlarr as Generic Torznab and Newznab | Covers the Prowlarr indexer import (#278), the last gap in #275. Release lists can change during a run: new episode, better quality, cross-seed twin. |
| Usenet | INN (`greenbender/inn`) as the news server, SABnzbd, NZBGet | Articles are posted to INN, so SAB and NZBGet download real NZBs. |
| IRC | Ergo, plus an announcer bot posting in a tracker's announce format | #291 |
| Media servers | Jellyfin, Plex (`pms-docker`, unclaimed, sandbox network allowed without sign-in) | Watch state for cleanup rules (#284) |
| Notifications | ntfy, Gotify, an HTTP sink for generic JSON | Discord needs the internet: its format stays an offline test. |
| Metadata | Allowlist proxy for keyless services; local catalogues for services that need a key | See section 3.1. |

**Test media** is generated with ffmpeg, so nothing is copyrighted or downloaded:

- **Films:** short videos under several release names (720p, 1080p, 2160p, MULTI, VOSTFR) for picking and upgrades.
- **Series:** one series with S01E01–E03, a specials episode and a season pack.
- **MKV:** files with embedded SRT and ASS tracks, for #281 and #293.
- **Other kinds:** a FLAC album with MusicBrainz tags, an EPUB, a CBZ and an M4B audiobook.
- **Bad releases:** a release that hides a `.exe` and a `.lnk` (#262).
- **Archives:** zip and 7z releases (#261). RAR is checked only for extraction, because creating a RAR needs the non-free `rar` tool.
- **Cross-seed:** the same content under two different torrents (#260).

### 3.1 Metadata: real where possible, local catalogues otherwise

Decided 13 December: use a real service when it needs no key or we hold one, and a local catalogue otherwise. On 13 December the desktop keyring held none of the TMDb, StashDB, TPDB, ComicVine or OpenSubtitles keys.

I can't obtain keys myself. Each one needs an account with your email, a password, sometimes a CAPTCHA, and your acceptance of the service's terms, and all of that stays with you. If you create one later, that service moves from its catalogue to the proxy, and its scenarios run again against the real API.

| Service | What TorrentLinker calls | Key | In the sandbox |
|---|---|---|---|
| MusicBrainz, Cover Art Archive | `musicbrainz.org/ws/2` | None (User-Agent, 1 request/s) | **Proxy** |
| Open Library and its covers | `openlibrary.org`, `covers.openlibrary.org` | None | **Proxy** |
| Podnapisi | `www.podnapisi.net` | None | **Proxy**: read-only searches and one download |
| Gestdown | `api.gestdown.info` | None | **Proxy**: read-only searches and one download |
| c411 website session (notifications, profile, `t=get`) | `c411.org/api/notifications`, `/api/user/profile`, Torznab `t=get` | The owner's session | **Catalogue** for scenario L20; the real account is read only after the deploy |
| TMDb and its images | `api.themoviedb.org/3`: configuration, search movie/tv, movie/tv details, videos, release_dates, content_ratings, season, find by TVDB id, genres; `image.tmdb.org` | Free account | **Catalogue** (can move to proxy) |
| ComicVine | `comicvine.gamespot.com/api/volume/4050-{id}/` | Free account | **Catalogue** (can move to proxy) |
| ThePornDB | `api.theporndb.net/scenes/{id}` | Account token | **Catalogue** (can move to proxy) |
| OpenSubtitles.com | `api.opensubtitles.com/api/v1`: login, subtitles search, download | Account key | **Catalogue** (can move to proxy) |
| Subdl | `api.subdl.com/api/v1/subtitles`, `dl.subdl.com` | Account key | **Catalogue** (can move to proxy) |
| StashDB | `stashdb.org/graphql` | Invitation only | **Catalogue** |
| TVDB | Not called: TorrentLinker only stores TVDB ids and asks TMDb with them | — | Nothing needed |

**How it is wired, without changing the app:**
- **Proxy:** one Squid container sits on the sandbox network and on a second network with internet access. TorrentLinker's existing proxy setting points to it.
- **Allowlist:** Squid allows only the keyless hosts above. Everything else is refused and logged. That log is part of the evidence: no other host may appear in it.
- **Catalogues:** one catalogue server answers on the real host names (`api.themoviedb.org`, `stashdb.org`…) through network aliases inside the sandbox. A sandbox certificate authority, trusted only by the TorrentLinker test image, lets those calls use HTTPS as in production. TorrentLinker's code and URLs stay exactly as shipped.

**Building each catalogue:** a small dataset plus the routes TorrentLinker calls, nothing more.
- **Shapes:** taken from each service's public API documentation, field names and types only. Nothing is copied from a real record: no overviews, posters or descriptions.
- **Content:**
  - **TMDb:** about 30 films and 6 series with seasons and episodes. Public-domain titles (Nosferatu, Metropolis, The General, Night of the Living Dead…) and invented ones, matching the generated test media and the old apps' seeds. Ratings, genres, release dates, trailers, and TVDB id lookups for the Sonarr identity cases, including one series TMDb can't match.
  - **ComicVine:** a few public-domain golden-age volumes with issue numbers, matching the CBZ fixtures and the Mylar3 and Kapowarr seeds.
  - **StashDB and TPDB:** invented scenes, studios and performers with safe placeholder text, and UUIDs and ids matching the Whisparr seed and the adult follow fixtures.
  - **OpenSubtitles and Subdl:** search results and `.srt` files written for the generated videos. The download step returns a link to the catalogue's own file host, as the real services do.
  - **Images:** generated placeholder posters served for `image.tmdb.org`.
- **Error behaviour:** each catalogue also produces what the real service does when things go wrong: rate limits (429 with `Retry-After`), a wrong key (401), unknown ids (404) and slow answers. Scenarios then also check that TorrentLinker backs off and never retries a send.
- **Contract test:** for each catalogue, a test compares the requests TorrentLinker made during the scenarios with the routes the catalogue serves. Any call the catalogue doesn't know fails the run, so a catalogue can't silently drift from what the app needs.
- **Re-check later:** each catalogue keeps a short note listing the documented fields it relies on. When a key arrives, the same scenarios run through the proxy and the differences are compared.

## 4. Live scenarios

Each scenario lists its tickets, what it does and what must be observed. Results go to `release-beta52/evidence/<scenario>/`: an HTTP log, client state, file listings with inode numbers, and screenshots.

**L1 · Upgrade and deployment.** #232, #227, migrations.
- **Run:** start beta.51 on a sandbox config, then the candidate image on the same config. If decision D3 allows it, repeat on a copy of your real config inside the sandbox, which has no internet, so nothing reaches c411 or your clients.
- **Pass:** it starts healthy; every migration runs once; acting features keep their earlier state; data survives; the jobs page is clean.

**L2 · Radarr to TorrentLinker, end to end.** #256–#258, #245–#252, #238, #241, #248.
1. Import, and check that follows stay held.
2. Confirm the takeover write.
3. A follow finds a release on the local indexer and sends it to Transmission, which downloads it from the seeder.
4. "Link into the library" makes a hardlink and the torrent keeps seeding. The item shows Seeded.
5. A better release appears and the automatic upgrade replaces the file, and the old release waits for its Fin du partage before the Corbeille.
6. Radarr is stopped.
- **Pass:** at every step, the inode numbers, client state and screens match.

**L3 · Sonarr and series.** #259, #253–#255, #247.
- **Run:** import; follow by season with specials off; a new episode appears on the indexer ("Épisodes à la diffusion"); a season pack upgrades single episodes; the kids and adult libraries share one download folder.
- **Pass:** each title lands in its own library, with no duplicate grab.

**L4 · Failed and dangerous downloads.** #251, #262.
- **Run:** the seeder stops (stall), a torrent errors cleanly, a release carries an `.exe`. Separately, Transmission is killed during a send.
- **Pass:** a stall or failure blocks that release and the next one is queued; the `.exe` release is never sent; an uncertain send is never retried.

**L5 · Every Indexer.** #277, #278.
- **Run:** import Prowlarr's indexers; run Search, an RSS subscription, the download queue and follows across Torznab sources; tr4ker appears as an ordinary Indexer.
- **Pass:** each indexer is searched at its own pace (request log timing).

**L6 · Requests and Member follows.** #279, #280, #225.
- **Run:** a Member requests a film and an airing series. The Approver's release picker merges the Catalogue and live results. A Member follow takes episodes; two Members share one series.
- **Pass:** quota is charged at each episode's real size, split between the two; being over quota waits for the Approver; disk capacity and tracker margin follow the #225 design.
- Needs TMDb, so it depends on decision D1.

**L7 · The other old apps.** #267–#270, #285–#288, #31–#33 of the spec.
- **Run:** Lidarr, Readarr, Whisparr, Mylar3 and Kapowarr import, then takeover. Follows for an artist, a book, an adult title and a comic run against the local indexer.
- **Pass:** this closes the Lidarr and Whisparr takeover gap. Whisparr's scene-id gap stays open unless D5 supplies a real export.

**L8 · Seerr and Ombi a second time.** #272.
- **Run:** re-run the import after changes on both sides.
- **Pass:** no duplicate Members or Requests; changed records are kept.

**L9 · Usenet.** #289, #290.
- **Run:** a follow picks a Newznab release; SABnzbd downloads it from INN; then NZBGet does the same; a Sonarr import with Usenet history.
- **Pass:** ReleaseScore scores Usenet like torrents; Usenet history is mapped, not "Unsupported".

**L10 · IRC announces.** #291.
- **Run:** Ergo plus the announcer bot; the bot disconnects and reconnects; announces flood.
- **Pass:** a matching announce is grabbed within seconds; the indexer's pacing is respected.

**L11 · On completion.** #260, #261.
- **Run:** cross-seed adds the twin torrent and it checks against the existing data, on all three clients. Unpack extracts zip and 7z next to the archive.
- **Pass:** nothing is downloaded twice; the archive keeps seeding.

**L12 · Files and guard.** #239, #241, #263, #264, #248.
- **Run:**
  - Ranger with a hardlinked twin.
  - The guard's refusals and the per-action override in Ranger, Auto, Replace and Fichiers.
  - The orphaned-files list, with hardlinks excluded.
  - The "Non enregistrés" filter, fed by the unregistered tracker.
  - A move to another disk through the client, never a copy (needs D4).
- **Pass:** Ranger never trashes the hardlinked twin; refusals name the owning app, and an override applies to one action only; the moved file is never copied.

**L13 · Cleanup on watch state.** #273, #284.
- **Run:** mark items watched in Jellyfin by two users and in Plex. A rule "watched by everyone, older than N days" runs, with the grace period shortened.
- **Pass:** a still-seeding release waits for Fin du partage; only the matching items reach the Corbeille.

**L14 · Webhooks.** #265.
- **Run:** ntfy, Gotify and generic JSON receive the chosen categories. A receiver goes down and comes back.
- **Pass:** the retries happen; nothing is sent twice.

**L15 · Subtitles.** #281, #293, #282, #283.
- **Run:** embedded text tracks become `.srt` files beside the video, and the torrent's own files stay untouched (piece check in the client). The player offers the embedded tracks.
- **Providers:** OpenSubtitles.com, Podnapisi and Subdl/Gestdown are checked only if D2 allows it, from a separate container with internet access and your key, using read-only searches and one download.

**L16 · Playback and Media Center.** #295–#298, the buffer fix, #271.
- **Run:** in Chromium on the sandbox TorrentLinker:
  - The next episode starts from File details.
  - Active-player controls work.
  - A Shared Screen resumes.
  - D-pad navigation works.
  - A long video plays past the old buffer limit.
  - An audiobook resumes.

**L17 · Desktop (Linux).** Native app and packaged build.
- **Run:** smoke checks of the Upload, Follows and Import screens with the sandbox apps.
- **Pass:** a packaged Linux build starts and its crash trace works (`5f4d0bbd`).

**L18 · c411 requests.** #187.
- **Run:** after the local deploy, on your real app: open the tab, read through the companion, watch the time and request count.
- **Pass:** this is read-only. Nothing is proposed unless you choose to answer a request yourself.

**L20 · c411 notifications.** Section 7.
- **Run:** the c411 catalogue serves `torrent_deleted` (with and without a replacement) and `slot_seeder_superseded`. The real companion, loaded in Chromium, reads them. The full replacement runs on each client.
- **Pass:** nothing is marked read on c411; the old torrent is removed only after the replacement completes; Library files are never lost.

**L19 · Responsiveness.** #72 and the latency fix.
- **Run:** the input-lag measurements again on the sandbox TorrentLinker, while an import and a full Catalogue read run.
- **Pass:** a session report and a job list stay under 0.5 s.

## 5. Order of work

All work happens on `main` through one agent at a time, in worktrees under `/storage/claude/torrentlinker/worktrees/`. Tests always run through the locked wrapper, one suite at a time, with RAM checked first.

1. **Sandbox (1 day).** Media generator, local indexer and tracker images, INN, Ergo, ntfy, Gotify, Jellyfin and Plex setup, TorrentLinker as a container, and `release_sandbox.py up|seed|env|down`. Each part gets a smoke check.
2. **Proxy and catalogues (1 day).** The Squid allowlist and the sandbox certificate authority. The TMDb, ComicVine, ThePornDB, StashDB, OpenSubtitles and Subdl catalogues with their error cases and contract tests. A smoke check: TorrentLinker identifies a film, a series, a comic and an adult scene, and finds subtitles, through each catalogue, and reaches MusicBrainz and Open Library through the proxy.
3. **Scenarios L1–L5 (2 days).** The core migration path first, because the rest builds on it.
4. **Scenarios L6–L15 (2–3 days).** Satellite features and the other apps.
5. **Fix loop, alongside steps 3 and 4.** Each failure gets a failing test first, then the fix, then the scenario again. Fixes are integrated in order, never two writers on one file.
6. **Quality gates (1 day).** Investigate the 13 Qt tests that fail in one long run; then the full suite, browser tests, ruff and mypy.
7. **Documentation (1 day).**
   - `docs/releases/v1.0.0-beta.52.md` in the beta.51 style, plus a short French summary for the forum.
   - Rewrite `imports.md` (en/fr) as the full "Coming from Sonarr and Radarr" path: connect, dry run, import, takeover, delete the old apps.
   - New guide sections for Follows, Usenet, IRC, subtitles, cleanup, webhooks, the completion switches and c411 requests.
   - French screenshots taken from the sandbox TorrentLinker, with adult tabs hidden.
   - README, `CONTEXT.md`, and `TL_IMAGE_TAG` in both `web-docker` guides.
8. **Release (half a day).**
   1. You refresh the Catalogue, then I run `export_catalogue.py`.
   2. Set the version in `pyproject.toml`.
   3. One CI push of the release commit; tag `v1.0.0-beta.52` once it is green.
   4. Local deploy with the playback-safe script; check health, served assets and the public endpoint.
   5. Run L18.
9. **After the tag.**
   - The c411 forum update, following the procedure (only the "Mise à jour du …" block of post 37), posted after you approve the text.
   - Comments asking the reporters of #186, #226 and #231 to retest.
   - Close #275 if every story is verified; otherwise a comment listing what remains.
   - Tear down the sandbox.

## 7. New feature: removed and superseded torrents from c411 notifications

Added 13 December at the owner's request. The goal: catch c411 torrents that were removed, and propose the replacement of superseded ones.

### What c411 sends

Read-only on 13 December from the owner's account (1,237 notifications since 19 November). Reading didn't mark anything read: the unread count stayed at 3. The routes come from c411's own page scripts.

- **Reading:** `GET /api/notifications?offset=&perPage=&types=a,b` (`perPage` at most 50) returns `{data, meta: {offset, perPage, hasMore, unreadCount}}`. Marking read is a separate `PATCH /api/notifications/{id}`, which TorrentLinker never sends. Notifications are tied to the website session, so the browser companion reads them, as it does for requests (#187).
- **`torrent_deleted`** (46 in the history): `data = {torrentId, infoHash, torrentName, deletedAt, reasonCode?, publicNote?, replacement?: {infoHash, name}, freeDownloadUntil?}`.
  - `reasonCode` seen: `uploader_request`.
  - 8 of the 46 name a replacement. `freeDownloadUntil` is the date until which downloading the replacement doesn't count against the owner's download.
  - The message text says the old version had been counted.
- **`slot_seeder_superseded`** (2): `data = {type: "seeder_superseded", audience: "seeder"|"downloader", cause?, reason?, slotId?, reasonCode?, deletedAt?, supersededTorrent: {name, infoHash}, alternativeTorrent: {name, infoHash}, freeDownloadUntil}`.
  - Sent when a validated new version replaces a torrent the owner seeds or downloaded.
  - `reason` says why, e.g. "Remplacement : meilleure langue, meilleur codec audio".
- **Preferences:** `GET /api/profile/notification-preferences` lists the switches, including `slotSeeder` and `torrentRevived`. The owner must keep `slotSeeder` on for supersessions to arrive.

### What to build (#299)

1. **Read.** The companion reads only those two types, newest first, and stops at the last id it already gave TorrentLinker. It runs on its usual schedule and on "Actualiser", never marks anything read, and checks the account as for requests.
2. **Match.** Each infohash is compared with the torrents in every client and with Library items, Seeded through a hardlink included.
   - A notification about a torrent the owner no longer has is kept but not shown as work.
   - A deletion seen this way counts as confirmed in the #121 audit, without waiting for its second 404.
3. **Propose, with owner approval and nothing automatic:**
   - **Removed, no replacement:** remove the torrent from its client. The Library files stay. The reason and the uploader's note sit behind ⓘ.
   - **Removed or superseded, with a replacement:** "Remplacer". It fetches the replacement `.torrent` by infohash with the API key (the existing `t=get` call), sends it to the same client and library, and swaps the files through the existing Replace flow (Library storage 3) once the new download completes. The old torrent is removed only then. When the old torrent is still seeding, the existing Fin du partage rules apply.
   - The `freeDownloadUntil` deadline shows on each card ("gratuit jusqu'au 20 déc.") and sorts the list. Past the deadline, the proposal remains, marked as now counting against the download.
4. **Where:** a "Remplacements c411" view in Torrents, with a count badge, next to the existing "Non enregistrés" chip. An entry in TorrentLinker's Notifications. A webhook category (#265).
   - Agents get a read tool and can only propose a replacement.
   - The exact screen goes through a preview and your pick first.
5. **Not in scope:** automatic replacement without approval. A later switch can be discussed once the manual flow is proven.

### How it is tested

- **Offline:** fixtures built from the shapes above, with all optional fields present and absent. Matching across clients and hardlinks. Proposals never sent without confirmation. A deadline that passes. A replacement that fails to download leaves the old torrent untouched.
- **Sandbox (scenario L20):**
  - A **c411 catalogue** answers on `c411.org` inside the sandbox: the notification routes, `t=get` downloads of the replacement `.torrent`, and the profile.
  - Chromium runs with the companion loaded, so the real extension code reads it.
  - The full path runs on Transmission, qBittorrent and Deluge: notification, proposal, replacement download from the seeder, file swap, old torrent removed.
- **Live, read-only, after the deploy:** the owner's real notifications are read and matched. Nothing is replaced unless the owner chooses to.

**Effort:** preview 0.5 day, implementation and tests 2 days, sandbox scenario 0.5 day. In section 5 it runs after step 2 and before the documentation.

## 6. Decisions needed from you

| # | Question | Without an answer |
|---|---|---|
| D1 | ~~Metadata access~~ | Decided: proxy for keyless services, local catalogues for the rest (section 3.1). |
| D2 | Will you create free accounts for TMDb, ComicVine, ThePornDB, OpenSubtitles or Subdl? Each key you add moves that service from its catalogue to the real API. | Those services stay on their catalogues; the release notes say they were checked against catalogues. |
| D3 | May L1 run the upgrade on a copy of your real config inside the sandbox, which has no internet? | Synthetic config only. |
| D4 | Will you run one `sudo` command to loop-mount a second filesystem image on `/storage`? It is needed for the move to another disk. | That story stays checked offline only. |
| D5 | Can you get a Whisparr export or one redacted database row from a real instance? | The Whisparr gap ships as a documented limitation. |
