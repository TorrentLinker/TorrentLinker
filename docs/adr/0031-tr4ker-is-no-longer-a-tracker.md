# tr4ker is no longer a Tracker

ADR-0025 made tr4ker a second Tracker beside c411, with an account, a Catalogue crawl, a passkey RSS feed, Upload publishing (ADR-0026) and a Credits estimate (ADR-0027). On 2026-12-10 the Owner said tr4ker is dead and that new features replace it (#275).

c411 is now the only Tracker. tr4ker is dead (Owner, 2026-12-10, confirmed on the preview): its account, Catalogue crawl, passkey RSS feed, Credits estimate, Upload target, multi-target Drafts and its Indexer are all removed. Torrents already in the Torrent Client, Cross-seeds included, stay there; the app no longer searches or contacts tr4ker.

On upgrade, nothing breaks: the tr4ker account, Indexer and key are removed from settings and the keyring, tr4ker Catalogue rows and payout logs are dropped, and a Local Draft that targets both Trackers keeps its c411 target and revision. The Tracker namespace in the store stays; it simply holds c411 alone.

## Considered Options

- **Hide tr4ker in the interface and keep the code**: rejected; dead code paths still cost tests, migrations and agent tools.
- **Keep its Torznab endpoint as an ordinary Indexer**: rejected; the tracker is dead.

## Consequences

This supersedes ADR-0025, ADR-0026 and ADR-0027. Discovery screens, Profile, Upload, Plans, the companion and the agent tools lose their Tracker picker where c411 is the only choice. Members' access is unchanged. The glossary loses Credits and tr4ker's Draft note.
