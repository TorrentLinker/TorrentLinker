# Manage torrents

Compare [supported clients and available features](clients.md#client-compatibility) before choosing a connection.

![Torrent management, trackers and categories](../images/en/torrents.png)

*Web interface, example data.*

The **Torrents** workspace lists all torrents from the Torrent Client selected in Settings. It supports qBittorrent, Deluge and Transmission, including hosted clients and seedboxes. Listing and controlling torrents does not require access to their files on this computer.

The list fills the page. Above it, a single row holds the search, **Filters** and the **⋯** menu, which gathers **Columns…**, **Refresh**, **Group by tracker…**, **Transfers…**, **c411 trackers…** and **c411 audit…**. Below it, one line gives the number of torrents and the total speeds. While a task runs, the status at the top right says so; click it to open the task.

Tracker names come from announce URL hostnames, never personal tags. Private announce paths and passkeys are hidden. When the client only supplies its current tracker, that is the tracker shown.

TorrentLinker category tags supply the category hierarchy. Other torrents use their client's category. Personal tags remain separate filters.

Search names, or open **Filters** to choose a state, category, tracker, tag, size, note, seed time or number of seeders. The button tells how many filters are active. Click column headers to sort and drag their borders to resize columns. On a phone each torrent is a card, and the order is chosen in **Filters**. A blank note or Zen value means unknown. A large library can be browsed directly: the scroll bar stands for the whole list, and searching, sorting and selecting answer without waiting for the client.

**Seeders / peers** displays connected counts followed by the swarm total in parentheses. For example, `0 (42)` means no connected seeders and 42 reported in the swarm. `?` means the client has no count available, while `0` means a known zero. The column sorts by the total when known, otherwise by the connected count. This also applies to the view of all clients.

Tick one or more torrents: their commands take the place of the search row. **All** selects every torrent the filters match, and ✕ clears the selection. You can **Resume**, **Pause**, **Transfer…** or **Remove…** the ticked torrents; **More…** rechecks their files, reannounces them, limits their speed, or changes their category, tags or folder. Every command lists the torrents concerned and asks for confirmation. Removing keeps the downloaded files. Torrents undergoing TorrentLinker's Reseed verification are skipped so their verification can finish.

To delete the downloaded files too, choose **Remove…**, then tick **Also delete files**. A second confirmation gives the torrent names and folders. The client deletes files on its own machine, including a remote server or seedbox. Shared files may also be used by other torrents, and TorrentLinker cannot undo the deletion. Cancel is selected by default.

Click a torrent to open its information beside the list, or full screen on a phone; ✕ or Escape closes it. The **Files** tab loads on demand and lets you choose files to download or skip. It does not rename or move files. The list refreshes every five seconds while the page is visible. Hidden pages do not poll.

Use **Open in Torrents** from the Search queue or Library to follow downloads and reseeds. In Search, selecting one queue entry opens that torrent when its hash is known.

## Check a tracker’s unregistered torrents

On the **Torrents** page, open **Filters**, then **Unregistered** for the selected client or all clients. Read **Tracker message** beside each torrent to see why it was listed. The panel names clients that failed to respond and those that cannot report tracker messages, including rTorrent and µTorrent. An empty list from those clients cannot confirm that their torrents are registered. Reviewing this panel leaves the torrents seeding. Use the usual removal action only after checking the tracker’s message and any seeding obligations.

## c411 removed and replaced torrents

c411 tells its members, in their notifications, when it removes a torrent or replaces it with a validated new version. On the **Torrents** page, the **Remplacements c411** tab lists the ones your clients still share, with the number waiting beside its name. It follows the client selected at the top, or all clients.

From beta.53, tick rows in the tab (or use **Select all**, **Select replaceable**, **Select removed, no replacement**) and a bar at the bottom offers **Replace (n)** and **Remove from the client (m)**. Each group action asks first, lists the titles (replacements split between still free and past the deadline), and runs the rows one after the other. A row that fails shows its own error and the others go on. No file is deleted, and an old torrent is removed only once its replacement finishes.

Each row gives the title, quality and client, **Removed** or **New version**, and the replacement c411 names when there is one. A free-download deadline (“Free until 20 Dec”) shows when c411 gave one; the list is ordered by it, soonest first, then passed deadlines (marked as now counting against your download), then torrents without one. **Also in your Library** appears when a Library item is that torrent's content, hard links included. Click ⓘ to read why c411 acted and the uploader's note.

**Refresh** reads your notifications again; the tab also reads them the first time it opens. This needs your [c411 session](companion.md). TorrentLinker only reads the two notification types and never marks one read, so your unread count on c411 does not change. A notification about a torrent none of your clients shares is kept but not listed. A deletion c411 announced also counts as confirmed in the c411 audit, without waiting for a second lookup. Agents can read the same list with `list_c411_replacements`.

A torrent c411 removed with no replacement has a **Remove from the client** button. It asks first, and only then takes the torrent out of that client: its files are never deleted, so your Library files stay where they are. The row then moves under **Done** as “Removed from the client”. If the client refuses, the reason shows on the row and the button stays; if the client does not answer, the row says the result is uncertain, and nothing is sent again by itself. An agent can only propose the removal (`propose_c411_removal`); it happens after you approve it in TorrentLinker.

A torrent with a new version has a **Replace** button. It asks first, showing what is downloaded, where (the same client and the same save location as the old torrent), and whether the free-download deadline has passed: past it, the dialog says the download now counts against yours. Once you confirm, TorrentLinker fetches the new `.torrent` by its info hash with your c411 API key and sends it to that client; the row shows “Downloading the replacement” with its progress. The old torrent keeps seeding until the new one is complete. Then the files are swapped through the usual Replace flow (a Library item follows the new release, with its watch state, and the old files go to the Corbeille) and the old torrent is removed from the client without its data; if it is still seeding, the **Fin du partage** rule applies first. The row moves under **Done** as “Files swapped”. If anything fails (the fetch, the send, the download or the swap), the old torrent and your Library files stay untouched and the reason shows on the row; nothing is tried again by itself, and a send the client did not confirm is marked uncertain and never sent twice. Replacing swaps files, so it needs **Files** switched on in Settings, and it works the same in the web service and in the desktop app (which follows the download while it is open, and resumes after a restart). An agent can only propose it (`propose_c411_replacement`); nothing is downloaded or removed until you approve it in TorrentLinker.

### Receive replacement notices

When a read finds newly removed or replaced releases, the Owner’s **Notifications** card shows the counts. **View proposals** opens the replacement list. To forward these counts to a receiver, select **c411 replacements** in that webhook’s settings. Existing webhooks start with the category unchecked. Review each proposal in TorrentLinker before removing or replacing a release.

## Clean up the torrents of a tracker that is gone

When a tracker disappears (tr4ker was the first), its torrents stay in the client with nothing to show for it: they still carry the tags `cross-seed` and `tr4ker`, announce to a host that no longer answers, and, being private, find no peers. On the **Torrents** page, the **Trackers disparus** tab lists them, with their number beside its name. It follows the client selected at the top, “all” included. It only reads: nothing is sent to a client before you confirm.

A torrent is listed when every one of its trackers either was removed from TorrentLinker, or has not answered for **No answer for N days** (14 by default, from 1 to 365, kept for next time). TorrentLinker learns this from the torrent lists it already reads from your clients and never contacts a tracker. A host it never saw answering counts from the day it first saw it, and a long pause with no reading (the client may have been off) restarts the count. A paused torrent is never listed for silence alone, and a client that does not report its trackers' answers (µTorrent, rTorrent) adds nothing to it.

The torrents come in two ticked groups, each explained behind ⓘ. **Cross-seeds** have files that another torrent or a Library item also uses: removing them loses nothing, and the original keeps seeding. **Sole holders of their files** have no other torrent using their files (for example a download or an upload made on that tracker): the torrent can go and the files stay where they are. Each row lists all of the torrent’s trackers with their state (answers, removed from TorrentLinker, or no answer for N days) and one plain line on what removing it does: the other torrent, named, keeps sharing the same files on its tracker (or the Library keeps them), or the files stay in their folder. No file is deleted (from beta.53; before, a row named only the first tracker).

Tick what to remove; a bar pinned under the list gives the count and the total size. **Remove the torrents (n)** first asks, in one short window titled “Remove n torrents from <client>?”: the counts per group, the client and the total size, “No file is deleted.”, and each torrent listed with its trackers (this wording is from beta.53; before, the button read **Remove from the client**). Only the torrents the list still holds are removed, and never with their files, whatever the client.

**Obsolete tags** lists the torrents that stay (they seed on a live tracker, for example the same files on c411) but still carry a gone tracker's tag, or `cross-seed` while sharing files with a listed torrent. **Remove these tags** has its own confirmation and takes only those tags off; the torrents stay in their client, and Transmission's labels work the same way.

**Dead trackers on active torrents** (from beta.53) lists torrents that still have a tracker that answers but also carry a removed or silent one (same N days; a paused torrent only counts a removed tracker). They keep seeding. Tick the rows to clean and press **Remove these trackers (n)**, or **Remove the tracker** on one row; after a confirmation, only the dead tracker addresses leave the torrent, never its last working tracker, and a torrent whose trackers changed since the list is skipped. qBittorrent, Deluge and Transmission 4 can do it; for another client the row says so and has no button.

**Find a replacement** (on a row, or for the ticked rows in the bar) searches the Indexers you pick, with the ones of your last search ticked, for the same release on another tracker. Only a torrent with exactly the same files and sizes is proposed, and nothing is downloaded. A row then says **N replacement found** with **Add**, or why none was found. **Add** asks first (the torrent, the client and the save folder), then adds the proposal stopped and checks its files, like any Cross-seed. If an Indexer is rate limited or refuses its key, the search stops, says so above the list, and the rows already answered keep their result. It works with automatic Cross-seed off.

An agent can list them (`list_gone_tracker_torrents`, read-only) and only propose the three actions (`propose_gone_tracker_removal`, `propose_gone_tracker_untag`, and, from beta.53, `propose_gone_tracker_untracker`); nothing happens until you approve in TorrentLinker.

## Reuse the client's folders

In **Settings → Download Folders**, choose **Import folders from Torrent Client…**. The app reads the client selected in Connections, including connection details you have just entered.

- **qBittorrent:** the default download folder and category folders, including nested categories.
- **Deluge:** the download folder, the completed-download folder when enabled, and completed-download folders configured by the standard Label plugin when enabled. Label is optional for this import.
- **Transmission:** the default download folder. Its incomplete-download folder is shown for reference when enabled; Transmission has no category-folder settings to import.

The preview shows both client paths and TorrentLinker paths after your current Path Mappings. Choose a default or category destination for each folder you want to use. Existing values are kept unless you select their replacements. Enabled temporary folders are informational and cannot be selected as final destinations. For a seedbox, paths may remain remote; importing does not require a local mount and does not create one. Local file scanning still requires access to those files.

Choose **Use selected folders**, then **Save** Settings. Importing copies paths only. It does not move files, assign client categories or labels, or change the client's settings or move-completed rules.

## µTorrent Classic: experimental support

Choose **µTorrent Classic** in Settings → Connections. This targets Classic's WebUI, not the separate µTorrent Web product. Enable the WebUI under Preferences → Advanced → Web UI, set a username and password, and enter its address in TorrentLinker. The `/gui/` suffix is accepted or added automatically. Passwords are stored in the system keyring.

The adapter was tested locally with Classic 3.6.0 build 47390 under Wine 10.0. It supports listing torrents, tracker grouping, file priorities, start/stop, recheck, removal without deleting files, and importing default/completed-download folders. The client's single personal label is preserved; TorrentLinker does not synchronize category tags to it.

New downloads require **Don't start the download automatically** in µTorrent and an explicit default folder under Preferences → Directories. TorrentLinker can send downloads to that folder or its subfolders, checks the returned path while the torrent is stopped, then starts it. Path Mappings apply normally. A destination outside that tree is refused. The app does not change µTorrent's global preferences.

Full Reseeds and Upload seeding add the torrent stopped, request a hash check and start it only after every file is verified. They use the same default-folder restriction. Disable µTorrent's incomplete-file suffix, completed-download moves, label-based folder suffix and Run Program commands first. TorrentLinker refuses those settings rather than changing them.

**Configured Reseeds use a persistent Link Folder.** Choose it in the client's connection settings and keep it outside Library Folders. The linked layout preserves the original file names and paths. Keep the Link Folder while its torrents seed. Existing recovery journals for older disk-rename workflows remain recoverable; they are not the current setup procedure. See [client compatibility](clients.md#client-compatibility).

Partial Matches, including matches missing ignored files, remain unsupported because this WebUI does not expose verified pieces. Zen seeding-age estimates cannot use a client-reported seeding duration from this adapter yet.

For development, `tests/test_utorrent_integration.py` runs only when `TL_UTORRENT_CONNECTION` names a JSON file with `url`, `username` and `password`, and `TL_UTORRENT_DATA` names the local view of the default download folder. Use an empty, dedicated test instance. Tests create unique disposable files, exercise the API, remove their own torrent jobs, and verify the files keep their bytes.

## rTorrent

Choose **rTorrent** in Settings → Connections. Enter the XML-RPC address your seedbox or ruTorrent gives, often ending in `/RPC2` (`/RPC2` is added to an address without a path), with the username and password of the web server in front of it. If you reach rTorrent's own SCGI port instead, enter it as `scgi://host:port`; the desktop also accepts a local socket as `scgi:///path/to/socket`. rTorrent 0.15.2 is tested.

TorrentLinker keeps its own tags in a separate rTorrent field, so your ruTorrent label stays as it is. Downloads, Plans, the Seeding view, start/stop, recheck, file priorities and removal work as with the other clients. Before a download starts, rTorrent is asked to create its folder on its own machine, because a started torrent whose folder is missing stays inactive without saying why.

rTorrent has these limits; the current Link Folder behavior is described in [client compatibility](clients.md#client-compatibility):

- **It cannot rename files inside a torrent.** Configure a persistent Link Folder so the torrent sees its expected paths while the original files stay in place.
- **Partial Matches are refused**, because rTorrent's check creates every missing file of the torrent in your folder.
- **No sequential download**: films and series download in rTorrent's normal order.
- **Removing a torrent never deletes its files**; remove them yourself if you want them gone.

For development, `tests/test_rtorrent_integration.py` runs against a throwaway rTorrent in Docker: see `scripts/rtorrent_sandbox.py`.

## Transfer to or from a seedbox

To move torrents to TorrentLinker's own client without copying their files, see [Move your torrents to it](built-in-client.md#move-your-torrents-to-it).

Select torrents, then open **Transfer to another client**. Choose the destination client. Its category folders fill the destinations automatically; you can change a folder for this transfer without changing saved category settings.

For files which are not mounted locally, choose **Configure file access** for the source or destination. Enter the SFTP host, port, username and password or unencrypted SSH private key. Map the folder seen by the torrent client to the folder seen by SFTP. Check access, compare the displayed server fingerprint with your provider's value, then confirm it and check again. Credentials use the existing secret store and stay separate from the torrent client's login.

TorrentLinker copies the data from the desktop computer or Web server. Transfers between two seedboxes pass through that machine. The browser does not carry the files. The server must report free space, and folders containing symbolic links are not supported. The entire plan must pass its checks before Start is enabled.

Each torrent shows copied bytes, speed and remaining time. After an interruption, reopen its transfer history and resume after review. TorrentLinker checks existing partial data before continuing. Source cleanup remains a separate confirmation, available only after the destination's content and seeding are verified.

![French owner notification showing two removals and one new version](../images/c411-owner-notification-fr.png)

## When a download finishes

In **Settings → Connections → Indexers → Cross-seed**, turn on **Enable Cross-seed**, then **Cross-seed when the download ends**. A completed torrent gets priority when checking other Indexers for a matching release. Each Indexer keeps its own rate limit. Check the match in the client before counting on it to seed.

In **Files → Organisation**, choose **Unpack when finished** to extract completed ZIP and 7z downloads beside the archive. Keep the original in place for seeding. A torrent added solely to check data you already have does not trigger extraction.
