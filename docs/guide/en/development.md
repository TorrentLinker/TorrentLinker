# Develop and test

[Documentation](../../README.md) · [Français](../fr/developpement.md)

[Development](#development) · [Translations](#translations) · [Testing against real services](#testing-against-real-services)

## Development

Run the following commands from the repository root.

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/torrentlinker
.venv/bin/pytest
```

Requires Python 3.11 or newer. Run the local checks with:

```bash
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/mypy
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q
```

For a Linux source installation, register the launcher so Wayland can match the window to its name and dock icon. Run this from the checkout you launch, then fully quit and reopen the app:

```bash
python3 packaging/install_linux_launcher.py
```

## Translations

UI strings are English in the code; French lives in `src/torrentlinker/i18n/`. After changing UI text:

```bash
.venv/bin/pyside6-lupdate $(find src/torrentlinker -name "*.py") -ts src/torrentlinker/i18n/torrentlinker_fr.ts
.venv/bin/pyside6-linguist src/torrentlinker/i18n/torrentlinker_fr.ts
.venv/bin/pyside6-lrelease src/torrentlinker/i18n/torrentlinker_fr.ts -qm src/torrentlinker/i18n/torrentlinker_fr.qm
```

## Publishing a release

Releases ship the Catalogue encrypted inside the app (ADR-0019), so every release starts with a fresh export:

1. Refresh the Catalogue in your desktop app (**Zen → Catalogue**). Then export it and replace the private release's file. The app may stay open; the local copy is deleted after the upload:

   ```bash
   .venv/bin/python scripts/export_catalogue.py
   ```

2. If the release changes what users see or do, update the guides in `docs/guide/en` and `docs/guide/fr`, and the screenshots they show. Check the README and `CONTEXT.md` too.
3. Compare the sing-box version of the `Dockerfile` with its [releases](https://github.com/SagerNet/sing-box/releases) and [security advisories](https://github.com/SagerNet/sing-box/security/advisories). To change it, update its two fingerprints, the version and fingerprints of `packaging/engine.py`, and `docs/third-party.md`, then run `TL_SING_BOX=/path/to/sing-box .venv/bin/pytest tests/test_network_tunnels.py`.
4. Set the version in `pyproject.toml` and `TL_IMAGE_TAG` in `docs/guide/{en,fr}/web-docker.md`, and write `docs/releases/v<version>.md`.
5. Optionally try the Windows and macOS apps first: `gh workflow run release.yml --ref main -f trial=true`. It publishes nothing, and shows whether a macOS machine is free; if none is, add `-f mac=macos-26`.
6. Once CI is green, commit "Release <version>", tag `v<version>` and push the tag.

The release workflow downloads the export with the `CATALOGUE_TOKEN` secret, a fine-grained token with read-only access to the contents of `TorrentLinker/torrentlinker-catalogue`. A tagged build refuses an export older than two days: export again, then re-run the failed jobs. Without the secret, the release ships no Catalogue.

## Testing against real services

The multi-client suite starts two qBittorrent instances, Deluge and Transmission on an internal Docker network. It checks profile credentials, Path Mappings, Reseeds, Upload seeding, queue and Plan destinations, real file transfers through a local tracker, and Web API action isolation. It uses generated data and removes its containers and network afterwards.

On Linux, cache the images once, then run:

```bash
docker pull qbittorrentofficial/qbittorrent-nox:5.2.4-1
docker pull lscr.io/linuxserver/deluge:2.2.0
docker pull lscr.io/linuxserver/transmission:4.1.3
TL_MULTI_DOCKER=1 .venv/bin/pytest -s -q tests/test_multi_client_docker.py
```

The tests require Docker access. They do not use your configured clients or c411 API key. Each container has separate temporary storage and credentials. Web UI ports are not published. This suite does not cover µTorrent.

Reseed against a real qBittorrent, using a throwaway localhost-only instance (never your own client):

```bash
python scripts/qbit_sandbox.py /tmp/qbt-sandbox
qbittorrent-nox --profile=/tmp/qbt-sandbox &
TL_QBIT_SANDBOX=http://127.0.0.1:18080 .venv/bin/pytest tests/test_qbit_integration.py
```

Reseed against a real Deluge in a throwaway Docker container that sees a temporary folder at the same path:

```bash
data=$(mktemp -d)
docker run -d --rm --name tl-deluge -p 127.0.0.1:18112:8112 -e PUID=$(id -u) -e PGID=$(id -g) -v "$data:$data" lscr.io/linuxserver/deluge:2.2.0
python scripts/deluge_sandbox.py http://127.0.0.1:18112
TL_DELUGE_SANDBOX=http://127.0.0.1:18112 TL_DELUGE_DATA="$data" .venv/bin/pytest tests/test_deluge_integration.py
docker stop tl-deluge
```

`tests/test_deluge_docker_paths.py` does the same with Deluge seeing the folder as `/data`, to test Path Mappings; its docstring has the commands.

Transmission works the same way, with `scripts/transmission_sandbox.py`, `tests/test_transmission_integration.py` and `tests/test_transmission_docker_paths.py`: their docstrings have the commands.

The release sandbox runs the release candidate as a TorrentLinker container beside real Transmission clients, opentracker and a local Torznab indexer, on the internal network `tl-release-net` (no Internet, no published port). Test media is generated with ffmpeg, so nothing is downloaded. `tests/test_release_live.py` follows a film through the HTTP API, downloads it from the seeder and checks that it is Seeded; it is opt-in and never runs in CI:

```bash
python scripts/release_sandbox.py up      # builds torrentlinker:sandbox-beta52 when missing
python scripts/release_sandbox.py seed    # media, .torrent files, indexer catalogue, seeder
export $(python scripts/release_sandbox.py env)
.venv/bin/pytest tests/test_release_live.py
python scripts/release_sandbox.py down    # removes the tlrel-* containers; data and evidence stay
```

Data lives under `build/release-beta52/` (`--base` changes it) and each scenario's evidence under `evidence/<scenario>/`. `down` removes only containers named `tlrel-*` that carry the label `tl.throwaway=release-beta52`, and that network.

Metadata (#301): `tlrel-proxy` (Squid) is the only container on the second network `tl-release-egress`, the only one with Internet access. It allows MusicBrainz, Cover Art Archive, Open Library and its covers, Podnapisi and Gestdown, plus the sandbox's own names when they resolve inside the sandbox, and refuses and logs everything else (`docker exec tlrel-proxy cat /var/log/squid/access.log`). TorrentLinker's own proxy setting points at it, set through Settings. `tlrel-catalogue` answers `api.themoviedb.org` and `image.tmdb.org` over HTTPS with invented and public-domain titles (`scripts/release_tmdb.py`); its certificate authority is trusted only by the TorrentLinker container (`SSL_CERT_FILE`), so the shipped image and code are unchanged. Switch its error modes with `PUT $TL_REL_CATALOGUE/__sandbox/mode` (`rate_limit`, `unauthorized`, `not_found`, `slow`); every request is logged and a request to a route it does not serve fails `test_the_catalogue_contract_...`.

Search c411 for a real file (enter the API key in Settings → Connections first):

```bash
TL_LIVE=1 .venv/bin/pytest tests/test_live.py -s
```

## Book and music edition catalogues

Use the `edition-catalogue` command to build a separate SQLite database on SSD. It reads Open Library’s tab-separated editions, works and authors dumps and MusicBrainz’s release JSON Lines file. For a MusicBrainz release archive, extract the release data file first. The importer accepts plain text, gzip and xz. For a small trial, use complete records from an excerpt. [Open Library dumps](https://openlibrary.org/developers/dumps) · [MusicBrainz downloads](https://musicbrainz.org/doc/MusicBrainz_Database/Download)

```bash
torrentlinker edition-catalogue --database editions.sqlite import openlibrary editions.txt.gz
torrentlinker edition-catalogue --database editions.sqlite import openlibrary works.txt.gz
torrentlinker edition-catalogue --database editions.sqlite import openlibrary authors.txt.gz
torrentlinker edition-catalogue --database editions.sqlite import musicbrainz release.jsonl
torrentlinker edition-catalogue --database editions.sqlite lookup openlibrary 9780261102217
torrentlinker edition-catalogue --database editions.sqlite search musicbrainz "the dark side"
```

Search returns up to 50 editions by title prefix. Lookup accepts an ISBN, an Open Library edition ID or a MusicBrainz release ID for the selected provider. Each import updates the supplied records in one transaction. Other records remain available. A malformed record rolls back that import and reports its line number. Cover artwork is stored as a link.

To enable enrichment for a server’s cached catalogue selections, place the completed `editions.sqlite` beside its `settings.json` after closing the importer. An ISBN must identify one imported book edition. Music uses the exact MusicBrainz release ID. A title search lets you compare candidates manually. The importer can run independently of TorrentLinker, and catalogue selections read the installed file offline.

To match music by artist and album, run this against the tracker catalogue and the official MusicBrainz release-group archive. The report lists each tracker entry, any candidate group IDs and its match status. The matcher checks the full artist credit, the album title and available album, EP or single classification. A trailing remaster or deluxe-edition label may be dropped if the full title has no candidate. The database stores a group only when one candidate fits. Multiple pressings can share that group. A pressing still needs its own release ID. Normalized accents, explicit soundtrack labels and the full credit in a release filename can also resolve a group. A MusicBrainz artist ID constrains the artist, while the album title still has to match. The report records explicit vinyl-rip or LP-count labels separately from the pressing ID. Audio resolution alone provides no source-format evidence.

```bash
torrentlinker edition-catalogue --database editions.sqlite match-music catalogue.sqlite release-group.tar.xz --snapshot 2026-12-05 --report matches.jsonl
```

For unresolved albums, `verify-music-tracks evidence.jsonl --report track-matches.jsonl` imports a second pass into the same database. Each evidence line supplies the tracker, hash, listing title (`listing`), structured `music` metadata, actual torrent file paths (`files`) and MusicBrainz release records with artist credits, release group and numbered medium tracks (`references`). Supply known conflicting group IDs in `competing_groups`. A match applies only to that torrent. Every disc and track must agree with one album group. Its pressing stays open.

## Offline Discogs catalogue

Store all four official XML archives for one month in the same SSD directory. Save the matching Discogs checksum file there as `SHA256SUMS`. Install the optional Python dependency with `pip install '.[discogs]'`. The builder verifies the SHA-256 of each archive and indexes every artist, label, master and release, plus valid UPC/EAN barcodes. It retains the compressed XML so a lookup returns the complete original record, including formats and tracklists. [Discogs monthly downloads](https://data.discogs.com/)

```bash
torrentlinker discogs-catalogue --snapshot /path/to/snapshot build
torrentlinker discogs-catalogue --snapshot /path/to/snapshot search release "Stockholm"
torrentlinker discogs-catalogue --snapshot /path/to/snapshot lookup release 1
torrentlinker discogs-catalogue --snapshot /path/to/snapshot match listings.jsonl --report discogs-audit.jsonl --database editions.sqlite
```

Each input line contains the tracker, hash, listing title, music metadata and the actual torrent file paths. Optional `torrent_name`, `barcodes`, `discogs_release_ids` and `discogs_master_ids` supply additional evidence. The report records the master when available and a reference release whose ordered tracks match the files. A reference release can describe a vinyl pressing even when the file source is unknown. The matching pass leaves the pressing field open.

[Documentation](../../README.md) · [Français](../fr/developpement.md)
