# The Journal and issue reports

A bug report used to mean a raw log the user had to read and scrub by hand: the web server logged to stderr only (lost at every container recreate) and the desktop log never rotated. A slow page left a line with its route and duration, nothing about what the app was doing.

## What is kept

- **Daily files.** The web server writes `logs/torrentlinker-YYYY-MM-DD.log` in its configuration folder, the desktop app in its data folder. One file per local day, 14 days kept (today counts), 50 MB in all: the oldest file goes first, and a single day above the limit keeps its newest half. stderr keeps its output.
- **Never a secret.** The request line names the route only, never the query (a Torznab URL carries the API key); `httpx` and `httpcore` stay at WARNING. Everything added to the logs keeps that rule.
- **Detailed Journal, 1 h.** An Owner switch raises the `torrentlinker` loggers to DEBUG (each request then logs method, route, status and duration). Its end time is stored in `journal.json`, so it survives a reload and a restart, and it switches itself off after the hour.
- **Slow page snapshot.** A watchdog follows the requests in flight. A request still running after `SLOW_REQUEST` (2 s) gets one log line listing, for each thread inside the app's code, the thread name and the app's own function names (`co_qualname`), plus whether it waits on a lock. No local value, argument or data. At most one snapshot per 10 s and 12 threads; the final slow line carries the request's id so the Journal pairs them.

## The Journal

Paramètres → Journal, Owner only (the desktop embeds the same panel through its bridge). It lists errors (WARNING and above, identical messages grouped), slow pages with their snapshot, jobs from `jobs.sqlite` and Members' reports, newest first, with filters and a search. Clearing deletes the files and hides what came before. Retention is stated only in an info box.

## What leaves the app, and when

Nothing leaves by itself. The Owner's **Signaler un problème** builds a report in three steps (Décrire, Vérifier, Envoyer) and sends nothing:

1. The server builds the exact text: the description, the allowlisted metadata of `diagnostics.build_report`, and the log lines of 30 minutes around the stated time.
2. The server cleans it (`journal_clean`): API keys, passkeys, passwords, Bearer tokens, cookies and session ids, URL credentials, e-mail and IP addresses (v4 and v6) are replaced by visible markers («clé retirée»); any bare token of 32 or more hex digits goes (a 40-digit info hash stays); the values the app itself holds (`ServerSecrets.known_values`) go wherever they appear; paths keep only their last component. The removed value is never part of what the server returns, so the browser never holds it.
3. Titles (the library's films and series, release names) stay readable and are flagged. The Owner can strike any line or remove every title.
4. The text shown in Vérifier is exactly the text exported. **Exporter le fichier** downloads it. **Ouvrir un ticket GitHub** opens `TorrentLinker/TorrentLinker/issues/new` with a title and a body made of the cleaned description and a line asking to attach the file. A URL never carries logs.

The raw "Télécharger les journaux" file is the Owner's own and may hold titles and paths; its info box says so.

## Members

A Member never reads the Journal or any log. At the bottom of "Mes demandes" a Member can send a report: what happened, what they expected, when, with their own five latest requests. It is stored in `accounts.sqlite` (`member_reports`), created only for the signed-in account (never a field of the body), by account holders other than the Owner. It lands in the Owner's Journal → Signalements. **Ajouter les journaux et transférer** opens the Owner's builder with the Member's words; **Marquer comme traité** emits the `report-handled` notice to that Member, once.

## Not here

Sending a report to torrentlinker.fr (private ticket or forum post) is a later phase and belongs to the site's repository.
