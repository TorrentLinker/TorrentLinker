# The built-in Torrent Client

TorrentLinker can seed and download by itself (#59), with libtorrent. `torrent_engine.py` is the engine, `builtin_client.py` its adapter, `engine_options.py` its options, `builtin_host.py` its place in the app. It is offered in Settings › Connections › Clients when libtorrent is installed (the `client` extra: the Docker image and every desktop installer have it), once per app. The macOS app needs macOS 15 for it, as libtorrent's package does; on an older one the rest of the app works and the client is not offered.

## A process of its own

libtorrent is C++: a crash in it would take the whole app down, and reading a large list would hold every page. The engine is a process the app starts (`multiprocessing`, which works in the packaged apps too) and starts again when it stops. They talk through a pipe only the two of them hold: no port, no password. When the app goes away, however it does, the pipe ends; the engine saves and leaves.

The adapter is a `ClientApi` like the others and passes the same scenarios. It keeps a copy of the list and asks only for what changed. Measured with 100,000 torrents: about 22 s to load, then 40 ms a list, 1.4 GB.

## Among the other clients

- It starts with the app when it is one of the clients, is looked at every 30 s, and is told at once when a setting, a folder or the way out changes.
- A new one takes the Download Folders of the default client: they are the app's own paths. "Use my download folders" unticked keeps them aside and sends everything to a single folder.
- It is not removed while it holds torrents: nothing else would seed them.
- Its options are kept in its client profile, under `builtin`; only the advanced ones that differ from their default. The other profiles do not carry that name, which earlier versions refuse. A settings file **with** a built-in client cannot be read by an earlier version.
- When a seeding limit sends files to the Trash, the engine stops the torrent and asks the app, which has the Trash. Refused while another client uses the files or does not answer; asked again every ten minutes.

## The files come first

- A torrent loads stopped. It starts only when libtorrent finds its files as it left them; otherwise it shows `missingFiles` and stays stopped. A disk that is not connected must never make it download everything again.
- A check that finds nothing left of a torrent that had data gives the same state. Checking it once more accepts it as empty, still stopped.
- A stopped torrent is checked with `stop_when_ready`, and woken for it only once libtorrent says it has files to read. Set before the check, a torrent checked once already uses the flag up at once and starts when its check ends; woken for a check with nothing to read, it would tell its trackers that it started.
- A rename never covers an existing file, and never leaves the torrent's folder.
- One engine per folder: its database is locked while it runs.

## As the default client

- Médias is filed under the default client. When the default changes, or that client is removed, the library passes to the new one with its progress, playlists, ratings and favourites; a client that has a library of its own keeps it. Not while Médias reads its folders.

## Moving torrents in

- "Transfer…" moves to this client when it is one of the clients and the selection is not in it. The copy to another client stays one button away; without this client nothing changes.
- One torrent at a time: held here stopped, checked, paused in the old client, shared here, and only then forgotten there, never with its files. The two never announce it together. Whatever fails, it goes on in the old client and the page says why.
- Each step is written down before it is taken (`client-moves.sqlite`): a move cut short goes on when the app starts again. A client that does not answer for a minute pauses the move; it does not make torrents fail.
- The quick check, the default, reads names, sizes and a few pieces. libtorrent's `seed_mode` then checks each piece when it is first sent, so nothing false leaves. The mark (`trusted`) is kept across restarts until every piece was sent or checked: without it, a restart would take the rest for proven.
- Such a torrent also runs in `upload_mode`: damage found later stops it, tells the owner and changes nothing on the disk. Only starting it again downloads the damaged pieces. A torrent with files not wanted, or without v1 pieces, is always checked in full. In a quick move, those go last: one of 112 GiB held 1,214 others back for ten minutes (27 December 2026).
- Kept: names given to files, category, tags, trackers, amounts, dates, seeding time. Limits of the old client are not. A torrent already past a seeding limit set here is left alone by it: moving must not end its share, nor send its files to the Trash.
- A partial match (ADR-0018) moves too: with no file wanted its client reports 0 %, so what it holds is compared piece by piece, before and after. It stays when a file it shared is gone.
- Left where they are: torrents not complete, being checked, whose files the app cannot find, already here, followed by a replacement of a Library file, or whose `.torrent` file nobody can give (Deluge and Transmission do not).

## On the network

- It says what it is (`TorrentLinker/<version>`, peer id `-TK…`), never another client.
- Its port is picked once per installation, from 54000 up.
- Through a proxy or VPN, everything goes through it or nowhere: no direct connection, no port opened on the router, no local discovery. Nobody can connect to us through it either: the engine connects to the others. That is libtorrent's doing: with a proxy set it opens no TCP port at all (tried with 2.1.3), and µTP would need a relay of ours. To be reached through a VPN, a server shares the network of its WireGuard container, without any choice in the app: everything then leaves by the tunnel, and the VPN's end sends the torrent port to it.
- Torrents have their own line in "Network and VPN" (`torrents`). A choice made before it existed sends them with the trackers, never directly. An HTTP proxy or Tor carries no UDP, so part of the traffic would go around: they are stopped instead.
- "Test the port" asks no outside service. Only another member who came in proves that the port is open; until then it says so.
- DHT, PeX and local discovery are off unless the owner ticks them (27 December 2026). A torrent of a Tracker the app knows, such as c411, never uses them, even when its file does not say it is private.
- "Réannoncer" asks the tracker at once, without waiting for its shortest delay, as qBittorrent does.
- Anonymous mode hides the name from the other members and public trackers. libtorrent still gives it to private trackers.

## Saving

Only what changed (data exchanged, progress, names, trackers) is written, every minute and on leaving. Seeding times are written together every half hour. `.torrent` files hold private announce addresses, so the folder is readable by its owner only.

## Without the desktop's window

- Closing the window quits, unless the built-in client has active torrents. Then it asks: keep sharing, or quit. The cross leaves the window open. Installs without this client never see any of it.
- Kept sharing, the app only hides its window and unloads its pages; the engine, the server and the daily work go on. Opening TorrentLinker again brings the window back.
- GNOME shows no tray icon without an extension. Where there is none, the question is always asked, "keep sharing" is not offered as a setting, and "do not ask again" is not shown: the question is the only way to quit.
- Where there is one, its icon is there while this client is used. Its menu gives the speeds, opens the window, suspends all, reduces the speed, quits.
- "Suspend all" marks what ran, and "Resume all" starts those only. One started or stopped by hand in between leaves the mark. Both survive a restart.
- The reduced speed chosen in the menu holds until the card's hours next change it.
- "Start with the computer" is kept by the system (autostart folder, launch agent, Run key), not in the settings. It starts the app with `--hidden`; without this client the entry removes itself.
- The end of the session is never held by the question.
