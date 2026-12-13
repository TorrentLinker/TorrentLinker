# Releases come from every Indexer

Indexers added by hand or imported from Prowlarr or Jackett have been search-only, used for Cross-seed (ADR-0024). Search, RSS subscriptions, Requests and the download queue accepted only the Trackers (ADR-0025). Users who move from Sonarr and Radarr get most of their releases from those other Indexers, so with this limit they could never stop using Sonarr and Radarr (#275).

Search, RSS subscriptions, follows (ADR-0034), Requests (ADR-0033) and the download queue now accept every configured Indexer. A release found on any Indexer can be queued and sent to the Torrent Client. c411 keeps its Catalogue, Zen and Plans; an Indexer without a Catalogue is searched live, within its own pacer and rate limits, which also govern its `.torrent` downloads. A magnet-only result is refused, since the app needs the torrent file to verify and seed.

When the app picks a release itself, ReleaseScore decides first, then the Indexer order the Owner sets, c411 first by default, then seeders.

## Considered Options

- **Follows only**: rejected; Search and RSS would then hide releases a follow can download.
- **Trackers only**: rejected; most users of Sonarr and Radarr could not move.
- **A Catalogue for every Indexer**: rejected; crawling every Indexer would break their rate limits, and live search answers what a follow or a Request needs.

## Consequences

This amends ADR-0024 (Indexers are no longer search-only) and ADR-0025's rule that other Indexers stay search-only. The download queue, RSS subscriptions and Search take an Indexer, not a Tracker. Newznab Indexers join this list when Usenet arrives (#290).
