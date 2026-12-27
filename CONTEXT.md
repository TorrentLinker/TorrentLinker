# TorrentLinker

Reconciles files a user already has on disk with torrents on a private tracker, so the data can be seeded again from the Torrent Client without re-downloading or touching the files, and plans which new torrents to seed to earn the tracker's Zen reward.

## Language

### Library side

**Library Folder**:
A folder the user registers for scanning, with a Content Kind and a scan grouping: Automatic (Local Items are detected, ADR-0015) or a fixed scan depth.
_Avoid_: Source folder, watch folder

**Local Item**:
One entry found in a Library Folder — at its scan depth, or detected in Automatic mode — a single file or a folder, treated as the unit that a torrent may correspond to. In Automatic mode an episode is a Local Item of its own and also part of its season or show pack.
_Avoid_: File, release, media

**Content Kind**:
The nature of a Library Folder's contents (movie, series, music, ebook, audiobook, game, 3D model…), which decides how Local Items are searched. An Audiobook has its own Content Kind. The Owner plays an M4B file or a book in chapter files from the Reading room, which remembers the chapter and playback position. The Reading room also holds books and comics and is available regardless of seeding activity.
_Avoid_: Type, category (category is a tracker/Torrent Client term)

**Path Mapping**:
A correspondence between a path prefix as this app sees it and the same location as the Torrent Client sees it, for a client in Docker, on a NAS or on another computer. One list of them applies to every path exchanged with the Torrent Client: Library Folders, Download Folders and Reseeds.
_Avoid_: Remote path, docker path

**Ignored File**:
A file (.nfo, thumbnails, samples, partial downloads…) excluded from every comparison between a Local Item and a torrent.
_Avoid_: Junk, extra

### Reconciliation

**Seeded Item**:
A Local Item whose files are already content of an Indexer torrent in the Torrent Client, at the torrent's own path or through a hard link (the same file under another name, as Sonarr and Radarr leave in a library, ADR-0035). A torrent of another tracker does not count: its files can still be cross-seeded.

**Partially Seeded Item**:
A Local Item of which some files, but not all, are content of Indexer torrents in the Torrent Client; not searched unless the user forces it.

**Orphan**:
A Local Item that no Indexer torrent in the Torrent Client covers, even if a torrent of another tracker does; the kind searched automatically. Explicit compatible discovery also accepts Seeded and Partially Seeded Items.
_Avoid_: Missing, unseeded

**Tracker**:
A site TorrentLinker fully supports, with an account, a native API, Upload rules and an economy: c411 only, since tr4ker was removed (ADR-0031). It owns one Indexer.
_Avoid_: Site, provider, Indexer (when the whole site is meant)

**Indexer**:
A Torznab endpoint (URL + API key) where Candidates and releases are searched, added by hand or imported from Prowlarr or Jackett; the Tracker owns one. Search, RSS, follows, Requests and the download queue use every Indexer (ADR-0032).
_Avoid_: Tracker (when meaning the search API), site

**Candidate**:
A torrent returned by an Indexer search for a Local Item, not yet verified against local data.
_Avoid_: Result, hit

**Match**:
A Candidate whose file tree has been compared to the Orphan's files and found to correspond by size; either Full (every torrent file has a local counterpart) or Partial (some torrent files are absent locally and will be skipped).
A Match inside an archive pairs the torrent's files with what a .zip, .rar or .7z Local Item holds; Reseeding it means unpacking the archive first, which only the user decides.
_Avoid_: Link

**Rejection**:
A user decision that a given Candidate is not the Orphan, remembered so it is never proposed again.

### Seeding

**Torrent Client**:
The program that seeds, qBittorrent, Deluge, Transmission, rTorrent, µTorrent Classic, BitTorrent Classic or TorrentLinker's own built-in client (ADR-0039), as the user chooses; Reseeds and Plans are added to it, and its torrents decide which Local Items are Seeded.
_Avoid_: Client (alone, when the Indexer's API client could be meant), qBit (outside code)

**Add stopped**:
The Torrent Client's own "do not start automatically" preference (qBittorrent, Transmission, Deluge and the built-in client say it; rTorrent and µTorrent Classic do not). A download added by Search, the download queue, follows, Requests, RSS, an agent or a Plan goes in stopped when the client says so, and starts otherwise or when the preference cannot be read. TorrentLinker keeps no copy of it: the download queue shows the client's value in an **Ajouter à l'arrêt** box that the Owner can change for one send. Members follow the client's value. Reseeds and cross-seeds always add stopped.
_Avoid_: Paused (a torrent added stopped is stopped, not paused)

**Reseed**:
Adding a Match to the Torrent Client pointed at existing data, then verifying by hash check before seeding. The board and Local Items share a per-client layout choice: rename paths inside the torrent where supported, or preserve torrent paths with a persistent Link Folder. Clients that would rename original files on disk require links. Existing prepared layouts retain their choice (ADR-0021).
The board requires every torrent file and verifies locally before the client's own check. Original files remain at their existing names and paths.
_Avoid_: Inject, relink

**Cross-seed**:
A Reseed of a torrent's data, or a Library Item's, onto another Indexer, found and added automatically: Full Matches and Partial Matches above a coverage threshold go in after Verification, the rest waits for review. Tagged `cross-seed` and the Indexer's name; independent of the original torrent.
_Avoid_: Inject, hardlink seeding

**Link Folder**:
A dedicated folder outside Library Folders holding persistent symlink layouts for Reseeds. Each link points to an original file using the Torrent Client's path namespace. Keep these layouts for as long as their torrents remain in use; they are not temporary verification files.

**Verification**:
The Torrent Client's hash check a Reseed must pass at 100% before the torrent is started; a failed Verification removes the torrent (never the data) and becomes a Rejection.

**Provenance Evidence**:
An original release name and file association recovered from an imported torrent. Size is a suggestion; verified target pieces establish byte correspondence. Evidence becomes stale when a local file changes.

**Repair Copy**:
An independent copy created for an explicitly confirmed download of missing target pieces. The existing Local Item remains unchanged. A Repair Copy is separate from an ordinary Reseed.

### Uploading

**Upload**:
A new torrent the app creates from an Orphan that no Candidate matches, named and described by the Indexer's rules, with its NFO, to be published on the Indexer and seeded from the existing data.
_Avoid_: Reupload (c411's term for one kind of Upload), release, post

**Upload Category**:
The Tracker category an Upload is made for (Films & Vidéos, Ebook, Imprimante 3D…); it decides the Upload's rules, name, NFO and description. The Library Folder's Content Kind only proposes one; the user can pick another.
_Avoid_: Kind (a Content Kind is the Library's notion, not c411's)

**Category Options**:
The choices c411 asks for beyond the category (language, genre, format…), listed per subcategory; some are required, some allow several values. An Upload's Draft carries the chosen ones.
_Avoid_: Tags, metadata

**Local Draft**:
An editable Upload snapshot saved in TorrentLinker for review, scoped to one named Torrent Client, for c411. It contains the file snapshot and the form and category checks. Saving it does not create a torrent or contact the Tracker. Each edit creates a new revision; one approval covers the revision.

**Local Draft Queue**:
The persistent collection of Local Drafts. Users review them here before explicitly sending a saved revision to c411. Automated Upload tasks stop here; an agent's send request always needs owner approval. Editing invalidates older send approvals. An uncertain send requires checking c411 before allowing another attempt.

**Draft**:
An Upload saved on c411 but not yet published; the user reviews and publishes it there.

**Refusal**:
A c411 rule a program can check (archives, formats, no file…): while an Orphan breaks one, its Draft cannot be sent to c411. A Local Draft can still be saved for correction.

**Warning**:
A c411 rule only the uploader can judge (no independent creators' paid files, one theme per pack): shown in the Upload tab beside the Refusals, but the Draft can still be saved.

**Inspection**:
A profile's reading of what an Upload's files say about themselves (audio tags and bitrate, MediaInfo and TMDb for video), done off the GUI thread when an item is selected; Refusals and names that need those facts say nothing until it ends.
_Avoid_: Scan (that is the Library's reading of file names and sizes)

**Existing Release**:
A release c411 already has for the item being uploaded, found by its title words or, for a category that has them, by ids, and shown before the Draft is saved. Information only: Team Pending refuses duplicates, the app never decides one.
_Avoid_: Duplicate (that is Team Pending's verdict)

**c411 Session**:
The Owner's signed-in access to c411, for what the API key cannot do. TorrentLinker holds it itself, after the Owner signs in on c411's own page from Settings; where that window cannot run, the browser extension (the Companion) lends it. Never both at once: the extension rests while TorrentLinker is signed in.
_Avoid_: Browser session

**Connection** (network):
A VPN or proxy of the Owner that the app's own traffic can take, chosen for the whole app or for each service (trackers, details, notifications, Assistant, updates). While one that is chosen is down, its services are blocked unless the Owner allows direct traffic. Servers of the home network are always reached directly.
_Avoid_: tunnel, gateway

**c411 Request**:
A c411 member's ask for a release, open until someone fills it, sometimes with a Zen bounty and criteria (resolution, language, source, season). TorrentLinker reads the open ones with the c411 Session, read-only, and matches them with Local Items by TMDb id (a title and year alone only suggest). An Upload tagged with the c411 Request is a Local Draft like any other; once published on c411, the Owner's confirmation sends one proposal, which the request's author accepts or refuses within three days. Nothing is proposed automatically, and an agent cannot propose.
_Avoid_: Request (alone: a Member's Request is the ask for a film in the Médias tab), claim, bounty (that is its Zen amount)

**c411 Replacement**:
A torrent c411 told its member it removed (`torrent_deleted`) or replaced by a validated new version (`slot_seeder_superseded`), still held by a Torrent Client, often with the replacement torrent and a free-download deadline. TorrentLinker reads those two notification types with the c411 Session incrementally and never marks anything read; each info hash is matched with the torrents of every client and with the Library Items they cover (hard links included), and a notification that matches nothing is kept but not shown as work. **Remplacements c411** is its own tab in Torrents, ordered by the deadline, soonest first. A notified deletion also counts as confirmed in the c411 audit. Reading changes nothing; removing the torrent or replacing it is a separate choice of the Owner, never automatic. **Remove from the client** (only a removal with no replacement) takes the torrent out of its client after the Owner confirms, never deleting data, and the row moves to Done; an agent can only read the list or propose the removal for the Owner to approve. **Replace** (a torrent with a new version) fetches the replacement `.torrent` by info hash with the API key, sends it to the same client and save location, and once it is complete swaps the files through the Replace flow (Library storage 3) and removes the old torrent, which follows Fin du partage if it still seeds; a failure at any step leaves the old torrent and the Library files untouched, nothing is retried by itself, and an uncertain send is never re-sent. An agent can only propose it.
_Avoid_: Notification (alone: TorrentLinker's own Notifications are another thing), update, trump

**Presentation Image**:
The picture of an Upload that its description needs and c411's image upload refuses an API key for; the app renders the model itself and keeps private PNG assets for local review. A Pack's selected models appear on labelled contact-sheet pages of up to nine models each, with explicit coverage and saved camera settings. Public image hosting is required before sending the Draft; the app does not upload artwork publicly on its own.
_Avoid_: Screenshot, thumbnail, cover

**Announce URL**:
The user's private tracker address, holding their passkey, that every Upload's torrent carries.
_Avoid_: Passkey (alone), tracker URL

### Zen

**Zen**:
The c411 reward earned by seeding, spent as download credit (1 Zen covers 1 Go downloaded).
_Avoid_: Token, points, bonus

**Zen Estimate**:
The Zen per day a torrent is expected to earn for this user, from its size, seeders and seed age.
_Avoid_: Yield, reward (alone)

**Zen Profile**:
The user's own parameters that change Zen: Class, progression tree already unlocked, seed hours per day and torrent cap; read from the user's c411 profile where the API allows, entered by hand otherwise.

**Zen Balance**:
The Zen the user currently holds on c411, as reported by their profile; distinct from any Zen Estimate.

**Class**:
The c411 role a user picks, which decides how Zen is paid; Tanker and Swarm Keeper are paid on seeding, Reuploader on uploads.

**Catalogue**:
The locally stored list of torrents available on a Tracker, kept apart per Tracker, with size, seeders and category, that a Plan chooses from.
The Catalogue bundled with the app (or, in a build without one, the public Zen Lab snapshot) supplies older entries, and direct c411 metadata takes precedence. A snapshot or paging limit does not establish complete tracker coverage. Other Indexers have no Catalogue: they are searched live.
_Avoid_: Database, index

**Plan**:
A recommended set of Catalogue torrents to download and seed, chosen for estimated Zen or highest torrent notes within the user's free space, maximum download size, torrent limits and per-torrent size range.
_Avoid_: Portfolio, selection

**Download Folder**:
Where a Plan's torrents are downloaded, set per Indexer category or subcategory (falling back to the category's, then a default); it may lie inside a Library Folder.
_Avoid_: Save path (qBittorrent's term), download location (Deluge's), destination

### Sharing

**Owner**:
The person whose Tracker accounts, passkeys and Torrent Clients TorrentLinker works for; they hold every Permission and cannot be restricted.
_Avoid_: Admin, main user, user (when this person is meant)

**Member**:
A person the Owner gives access to, with an account of their own and only the Permissions granted to them. When the Owner enables Jellyfin sign-in, a linked Jellyfin identity can open a Member session. An unlinked identity waits for the Owner to approve it.
_Avoid_: User, guest, friend, family account

**Permission**:
One thing a Member may see or do, granted per Member: a feature, a Library Folder, a Content Kind, adult content, making or accepting Requests, managing Members.
_Avoid_: Role, right, access level

**Viewer**:
A person who watches under the Owner's or a Member's account without signing in, chosen on a Shared Screen; they have their own watch progress and playlists, only Media Permissions, never broader than the account's, and never make Requests (they may make a Household Ask).
_Avoid_: Profile (Zen Profile and ReleaseScore profiles), home user, sub-account

**Shared Screen**:
A browser an account holder marked as shared when signing in, named ("Télé du salon") and remembered for 90 days of disuse; it asks who watches, and opening a less restricted Viewer there takes that Viewer's PIN. When the browser restarts within ten minutes of a playback report, it can resume the same Viewer and title after the server checks the current permissions. The account holder can control a live player from another signed-in browser.
_Avoid_: Device (a browser is all the server can tell apart), TV

**Request**:
A Member's ask for a TMDb film, or a TMDb series and its seasons, waiting for an Approver who picks the release from c411's Catalogue and a live search of every Indexer, both read when the Member asked and kept with the Request (ADR-0037; Accept checks the release still exists); once accepted it is sent to the Torrent Client at once. A title no Indexer holds yet is still a Request (ADR-0033). Members asking for the same film while it is pending share one Request, charged an equal share of the smaller of the quoted and the chosen size. An Owner's own Request names its release.
_Avoid_: Proposal (an agent's), order, download request, Wish (merged into Request)

**Journal**:
What the app logged in daily files (14 days, 50 MB), with its slow pages (and a snapshot of what each thread did while they ran), jobs and Members' Signalements, read in Paramètres → Journal by the Owner alone (ADR-0038). "Journal détaillé · 1 h" raises the detail for one hour.
_Avoid_: Log (the files; the Journal is how the Owner reads them), history

**Signalement**:
A report of a problem. The Owner builds one (Décrire, Vérifier, Envoyer) from cleaned log lines and exports it or opens a GitHub issue, and nothing leaves by itself. A Member's Signalement holds their words and latest requests, never a log, and lands in the Journal; marking it handled notifies the Member.
_Avoid_: Crash report (the desktop's own dialog), ticket

**Tracker Film**:
A Film with at least one seeded release on a Tracker, identified by its TMDb id when known and otherwise by its title and year; it carries a poster, synopsis, genres and Age Rating, and its releases, which Members never see. A Member never sees one already in the Library.
_Avoid_: Tracker release (one torrent of a Tracker Film), suggestion

**Tracker Series**:
A series with at least one seeded release on a Tracker, identified by its TMDb TV id when known and otherwise by its title and year; it carries a poster, synopsis, genres, Age Rating, and its seasons and episodes as TMDb lists them. Without a TMDb key c411 identifies it (poster, French synopsis and genres from its listing, which names no TMDb id; the seasons its releases name), and the index identifies series while its first sync still runs. Its releases, which Members never see, are season packs, Intégrales and episodes. Médias lists it in the Séries tab (anime series behind its Animés chip: anime by the Library's rule, c411's category only as a fallback; the Anime Permission hides them from Members who lack it) with the seasons the Library already has marked; a series fully in the Library is hidden from Members, and a season the Trackers hold only as episodes cannot be asked for.
_Avoid_: Show, tracker release (one torrent)

**Season Request**:
A Member's Request for one season of a Tracker Series, never for an episode and never for a season the Trackers hold only as episodes. Asking for several seasons makes one per season; Members asking for the same season share it, and it is charged as a Tracker Film is. The Approver chooses among the season's packs and Intégrales; the Intégrale is pre-selected only when it covers the asked seasons, scores better than their packs and those seasons make up at least half of it.

**Suivre la série**:
A Member's Follow of a series still airing, offered when asking for it (ADR-0034). Approved once by an Approver; each new season pack, or each episode if the Member chose episodes, then downloads on its own, charged its real size and split between the Members following it. Over quota, it waits for the Approver; the Member can stop following.

**Season Pack**:
A release of one whole season of a Tracker Series, such as `S01`.

**Intégrale**:
A release of every season of a Tracker Series, or of several seasons (`INTEGRALE`, `COMPLETE`, `S01-S03`); it covers each season it contains.
_Avoid_: Box set, collection

**Household Ask**:
A Viewer's ask to its account holder for a film, allowed per Viewer by the holder; the holder accepts it into a Request of their own, or refuses it. A Viewer still never makes a Request.
_Avoid_: Viewer Request

**Approver**:
The Owner, or a Member holding the Permission to accept or refuse Requests.
_Avoid_: Admin, moderator

**Age Rating**:
The minimum viewing age of a film or series on the French scale (Tous publics, −10, −12, −16, −18), from its metadata or set by the Owner or a Member allowed to edit it; a rating from another country is mapped to this scale. A Member's or Viewer's limit hides what is rated above it, and what has no rating yet.
_Avoid_: Certification, PEGI, parental rating

### Library storage

**Corbeille**:
The trash: one folder per disk under the storage roots, where Fichiers puts what it deletes (an instant rename). Each item remembers its original path, who trashed it and when, and can be restored; it is purged after the retention (7 days by default). Emptying it is the only way, with the torrent manager's delete, to remove data for good, and is Owner-only.
_Avoid_: Recycle bin, deleted files

**Tâche**:
One file operation Fichiers runs or ran (move, rename, trash, restore, purge), journaled before it starts with who asked for it and, when it can, its undo. An interrupted one is reconciled at startup; each item ends verified, failed with a reason, or cancelled.
_Avoid_: Job (the app's background jobs), transfer (between Torrent Clients)

**Fichiers**:
The sidebar page for files under the storage roots, with the tabs Explorateur, Disques, Organisation, Corbeille and Tâches. The download queue is no longer a page of its own but a tab of Recherche. A file a torrent seeds moves, is renamed and is trashed through its Torrent Client: the torrent keeps seeding at its new place (a copy across disks is verified first), and trashing it removes the torrent without its data.
_Avoid_: File manager, Files page

**Organisation**:
The Fichiers tab where the Owner sets **folder roles** and links, drawn as a board: provenances on the left, organised libraries on the right. A folder is an **Organised library**, a **Provenance** or ignored ("Choisir les dossiers"). Moving and renaming to the Jellyfin layout (`Titre (Année) [tmdbid-N]/Titre (Année) [tmdbid-N].ext` for a film, `Série (Année)/Saison 01/Série S01E01.ext` for a series, from a template per library and kind behind ⚙) happen in one pass, as Tâches.

**Organised library**:
A Library Folder the app names and places everything in (for example /library/Films and /library/Séries). It is of a kind (films, series or both).

**Provenance**:
A folder whose content goes to an organised library: an old Library Folder or a Download Folder. Its destination is **Automatique** (each item by kind, then the placement rule) or pinned to one library, by drag, tap or select. **Ranger** shows a summary first (destinations per kind, items, size, time, torrents re-pointed, links via the Link Folder, example renames), then queues a batch kept on disk that resumes after a restart. A seeded file moves through its client and a file several torrents share follows ADR-0029. Items with no recognisable title are **À vérifier**: never moved before the Owner gives a title or keeps them as they are. When an old Library Folder provenance is emptied, its organised libraries replace it in Paramètres and Member grants follow.

**Auto**:
A switch of each provenance (on for a Download Folder, off for an old library; the old per-Download-Folder "Ranger automatiquement" switches are kept): each release that finishes in it after Auto was on is ranged like Ranger does.

**Gérer les fichiers**:
The Member Permission to move, rename and trash files inside the Member's granted Library Folders. Emptying the Corbeille, Disques, settings and replacing a film stay with the Owner.

**Remplacer l'ancienne version**:
The Owner's option on a film of "Meilleures versions sur le tracker": the better release downloads beside the old one (or in the Download Folder when that disk lacks room above the 10 % margin) and, once complete, becomes the film's file in Médias with its watch state, progress and playlists. The old torrent then leaves the client without its data and its files go to the Corbeille.

**Fin du partage**:
The rule that lets a replaced release that still seeds finish its share first: a time and/or a ratio, either one or both. Meanwhile the old release is hidden from Médias and Torrents marks it "en fin de partage"; when the rule is met it is removed and its files are trashed.

A replacement is ready when its completed download and its entry in the assigned Library Folder are verified as the same file. For a season pack this check applies to each episode supplied by the old torrent before its sharing rule can retire it.

### Import and follows

**Follow**:
A standing wish for a title (film, series and its seasons, artist or album, book or author, adult title, comic series) that keeps looking for releases on every Indexer, and upgrades them until a cutoff when its Switch says so (ADR-0034). The Owner's follows may download on their own; a Member's follow is Suivre la série.
_Avoid_: Monitor, watchlist, subscription (an RSS rule)

**Missing Album**:
An album of a followed artist, of the types its Follow takes, that the Library does not have, from MusicBrainz's list read weekly. The Owner may ask the Follow for it; until then an old one is only shown.
_Avoid_: Wanted album, discography gap

**Automatic Playlist**:
A playlist of rules (genre, artist, year, favourites) instead of chosen tracks, worked out from the Library each time it is opened.
_Avoid_: Smart playlist, dynamic playlist

**Switch**:
An option on an existing feature that makes it behave like Sonarr, Radarr or the apps around them: Download automatically, Episodes as they air, Upgrade automatically, Try another release, Each title keeps its library, Trust release names, Link into the library, Keep my naming, Unpack on completion, Cross-seed on completion. Off by default; an Import ticks them for a migrating user.
_Avoid_: Mode, compatibility setting

**Source**:
An app the Owner connects to import from (Sonarr, Radarr, Whisparr, Lidarr, Readarr, Seerr, Ombi, Mylar3, Kapowarr), read only, with its own path mappings proven on one real file per root (ADR-0036).
_Avoid_: Arr, legacy app, Indexer (a search endpoint)

**Import**:
One run that reads a Source and writes TorrentLinker records, follows and Switches, counted as imported, skipped, conflicted or unsupported; repeatable, resumable and rolled back by its run id.
_Avoid_: Migration (the whole move), sync

**Ownership**:
Which of a Source or TorrentLinker acts on a title and its folders. Until takeover (the Source stops answering, or the Owner lets the app disable its download clients), Ranger, Auto, Replace and Fichiers refuse what a Source owns.
_Avoid_: Lock, claim

### Community Site

**Community Site**:
The project's own site on `torrentlinker.fr`, run by the project's maintainer: a public showcase that never names the tracker, and, for Site Accounts, Community Items and a forum.
_Avoid_: Community (the tracker's community page in the app), website, portal

**Site Account**:
A person's account on the Community Site, created only from a Linked App that is signed in to a Tracker; it may link one identity per Tracker.
_Avoid_: Member (a person on one TorrentLinker server), user

**Linked App**:
A TorrentLinker installation its Owner linked to their Site Account with a device code; it shares and imports Community Items and vouches for tracker membership.
_Avoid_: Paired app (the companion extension pairs), client

**Community Item**:
Something a Site Account shares for others to import: a Pre-roll, an RSS preset, a ReleaseScore profile or an Assistant prompt; reviewed before publishing, versioned, rated and commented.
_Avoid_: Upload (a tracker Upload), plugin, asset

**Pre-roll**:
A short video Médias plays before a film or episode, chosen from local and community clips by sequences, schedules and rules.
_Avoid_: Intro (a film's own opening), trailer (one kind of Pre-roll)

**Trust release names**:
A switch, off by default, that lets ReleaseScore and RSS rule preferences count resolution, source, codec and language read from a release name, as Sonarr and Radarr do; each such fact is marked as coming from the name. A name never gives work identity.
_Avoid_: Name matching
