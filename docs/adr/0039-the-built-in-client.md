# The built-in Torrent Client

TorrentLinker can seed and download by itself (#59), with libtorrent. `torrent_engine.py` is the engine, `builtin_client.py` its adapter, `engine_options.py` its options, `builtin_host.py` its place in the app. It is offered in Settings › Connections › Clients when libtorrent is installed (the `client` extra), once per app.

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
- A stopped torrent is checked with `stop_when_ready`, set **after** `force_recheck`: set before, a torrent checked once already uses the flag up at once and starts when its check ends.
- A rename never covers an existing file, and never leaves the torrent's folder.
- One engine per folder: its database is locked while it runs.

## On the network

- It says what it is (`TorrentLinker/<version>`, peer id `-TK…`), never another client.
- Its port is picked once per installation, from 54000 up.
- Through a proxy or VPN, everything goes through it or nowhere: no direct connection, no port opened on the router, no local discovery. Nobody can connect to us through it either: the engine connects to the others.
- Torrents have their own line in "Network and VPN" (`torrents`). A choice made before it existed sends them with the trackers, never directly. An HTTP proxy or Tor carries no UDP, so part of the traffic would go around: they are stopped instead.
- "Test the port" asks no outside service. Only another member who came in proves that the port is open; until then it says so.
- Anonymous mode hides the name from the other members and public trackers. libtorrent still gives it to private trackers.

## Saving

Only what changed (data exchanged, progress, names, trackers) is written, every minute and on leaving. Seeding times are written together every half hour. `.torrent` files hold private announce addresses, so the folder is readable by its owner only.
