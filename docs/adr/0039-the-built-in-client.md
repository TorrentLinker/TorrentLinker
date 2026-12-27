# The built-in Torrent Client

TorrentLinker can seed and download by itself (#59), with libtorrent. Not offered in the settings yet: `builtin_client.py` and `torrent_engine.py` are the engine and its adapter, nothing starts them.

## A process of its own

libtorrent is C++: a crash in it would take the whole app down, and reading a large list would hold every page. The engine is a process the app starts (`multiprocessing`, which works in the packaged apps too) and starts again when it stops. They talk through a pipe only the two of them hold: no port, no password. When the app goes away, however it does, the pipe ends; the engine saves and leaves.

The adapter is a `ClientApi` like the others and passes the same scenarios. It keeps a copy of the list and asks only for what changed. Measured with 100,000 torrents: about 22 s to load, then 40 ms a list, 1.4 GB.

## The files come first

- A torrent loads stopped. It starts only when libtorrent finds its files as it left them; otherwise it shows `missingFiles` and stays stopped. A disk that is not connected must never make it download everything again.
- A check that finds nothing left of a torrent that had data gives the same state. Checking it once more accepts it as empty, still stopped.
- A stopped torrent is checked with `stop_when_ready`, set **after** `force_recheck`: set before, a torrent checked once already uses the flag up at once and starts when its check ends.
- A rename never covers an existing file, and never leaves the torrent's folder.
- One engine per folder: its database is locked while it runs.

## On the network

- It says what it is (`TorrentLinker/<version>`, peer id `-TK…`), never another client.
- Its port is picked once per installation, from 54000 up.
- Through a proxy or VPN, everything goes through it or nowhere: no direct connection, no port opened on the router, no local discovery.

## Saving

Only what changed (data exchanged, progress, names, trackers) is written, every minute and on leaving. Seeding times are written together every half hour. `.torrent` files hold private announce addresses, so the folder is readable by its owner only.
