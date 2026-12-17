# Data, updates and troubleshooting

[Documentation](../../README.md) · [Français](../fr/donnees.md)

[Updates](#updates) · [Reporting a problem](#reporting-a-problem) · [Where TorrentLinker keeps its data](#where-torrentlinker-keeps-its-data)

## Updates

TorrentLinker checks GitHub for a newer stable release at startup and every 30 minutes while running, reusing successful checks for 30 minutes. A small, dismissible notice links to the release page when an update is available. Downloads and installation remain manual. The comparison uses the version the running window started with, even if a newer version is installed on disk. The check uses your configured internet proxy, sends no account or torrent information, and stays silent when GitHub is unreachable.

## Reporting a problem

Check your Indexer and client connections in Settings. For NAS or Docker setups, also check [Path Mappings](getting-started.md). Include the app version, operating system, torrent client and reproduction steps in a [GitHub issue](https://github.com/TorrentLinker/TorrentLinker/issues). Remove API keys, passwords and private announce URLs from logs or screenshots before sharing them.

Use **Settings → General → Export diagnostics…**. The JSON report includes app and system versions, client types, path-mapping formats, configuration counts, queue-state counts and the 20 most recent job kinds and outcomes. Client names and IDs become report-local aliases. It excludes credentials, server addresses, folder paths, torrent names, conversations and raw logs. Exporting does not contact your clients, restart jobs or send the file anywhere. Choose whether to attach it to your report.

### The Journal and "Report a problem"

TorrentLinker keeps its own log: one file per day in a `logs/` folder next to its data (the configuration folder for the server, the data folder for the desktop app), 14 days and 50 MB at most, the oldest replaced first. Open **Settings → Journal** (owner only) to read it: errors, slow pages, tasks and reports from Members, newest first, with filters and a search. A slow page opens to a snapshot of what each background task was doing at that moment, function names only. **Detailed journal · 1 h** records more for one hour, then switches itself off. **Download the logs** gives the complete file as recorded; it may contain titles and paths, so read it before sharing it.

**Report a problem** builds a report in three steps and sends nothing by itself. *Describe* what happened, what you expected and when. *Check* shows the exact text that would leave: the diagnostics metadata above plus the log lines around that time, cleaned. API keys, passkeys, passwords, tokens, IP addresses and e-mails are replaced by visible markers such as «key removed», and paths are shortened. Titles of films, series and torrents stay readable, highlighted, so the problem can be understood: remove them all with one button, or strike any line with ✕. *Send* lets you export the file or open a GitHub issue already filled with your description; a link cannot carry the logs, so attach the exported file yourself.

On a server with Members, a Member can press **Report a problem** at the bottom of **My Requests** to tell you what happened. Their report appears in **Settings → Journal → Reports** with their latest requests. **Add the logs and forward** opens the builder with their words; **Mark as handled** tells the Member. A Member never sees the Journal.

This report describes the current application state. It does not check available disk space or prove a Path Mapping works. Desktop job history is included when the local agent service is running; otherwise `recent_jobs` is `null`. Reproduction steps and the visible error still help locate the problem.

## Back up before upgrading

1. Finish or cancel active work, then quit TorrentLinker. For Docker, stop the TorrentLinker service and wait for it to stop. A copy made while the app is writing its databases is not the procedure tested here.
2. Copy the **entire application data folder**, including subfolders, to a dated backup outside that folder. Use the desktop location below, the server's configured `--config` directory, or the Docker volume mounted at `/config`. Preserve permissions and include every file, including any SQLite journal files. Copy the whole folder rather than selecting individual databases.
3. Keep your deployment configuration and externally supplied secret/password files separately. Desktop credentials are in your operating system's keyring, outside this folder. On a new OS account or computer, enter those credentials again. The web server's `credentials.key` and `credentials.enc` belong together in the backup; externally supplied secret files still need their original mounts.
4. Install the new version and reopen the same data folder. Check client selection, Download Folders, Local Drafts, conversations and queues before starting new work. A download interrupted during submission should require checking the client, not be sent again automatically.

This backup contains private conversations, client configuration and, for the web server, decryptable credentials. Keep it private. The support-report export above is a separate, limited file intended for sharing. Neither backup includes your media files or the Torrent Client's own configuration; back those up separately if needed.

## Restore a backup

Stop TorrentLinker first. Keep a separate copy of the current data folder, then restore the complete backup into the original location with its original ownership and permissions. Do not merge selected database files from different backups. Reopen with the same app version that made the backup or a version whose upgrade path you have verified. Running older code against a database already migrated by newer code is not a tested downgrade procedure.

Keep the same Library and Download Folder mounts so saved paths still refer to the same files. Verify credentials and connections, then inspect pending and uncertain actions against the Torrent Client or c411 before retrying. Restoring app data does not undo downloads or Draft submissions accepted since that backup. Review any enabled schedules before resuming unattended operation.

## Where TorrentLinker keeps its data

| System | Folder |
| --- | --- |
| Linux | `~/.local/share/TorrentLinker/TorrentLinker/` |
| Windows | `%APPDATA%\TorrentLinker\TorrentLinker\` (`C:\Users\<you>\AppData\Roaming\TorrentLinker\TorrentLinker\`) |

It holds:

- `torrents/`: every `.torrent` downloaded from c411, so none is requested twice, even after a restart or when a saved Plan is sent again. Files are named after a fingerprint of their download address, without your key. Deleting the folder is harmless: the files are fetched again when needed.
- `uploads/`: the `.torrent` and `.nfo` of each Upload, as sent in its Draft, and a folder per Upload with the images captured for its description.
- `state.db`: the Catalogue, remembered searches, Rejections, Verifications in progress, the saved Plan, the Uploads made and c411's Category Options.
- `settings.json`: your settings. API keys and passwords are not in it: they stay in the system keyring.
- `assistant.sqlite`, `agents.sqlite`, `jobs.sqlite` and other state databases: conversations, permissions, job history and feature-specific state. The web server uses `catalogue.sqlite` for the state held in desktop `state.db`. Keep the whole folder to preserve these together.
- `logs/`: the log, one file per day (`torrentlinker-YYYY-MM-DD.log`), kept 14 days and 50 MB at most. Read it in **Settings → Journal**, or use **Report a problem** to share it cleaned.

Your torrent client keeps its own copy of every torrent added to it, in its own profile folder.

[Documentation](../../README.md) · [Français](../fr/donnees.md)
