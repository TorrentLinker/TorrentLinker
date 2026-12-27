# Programs shipped beside TorrentLinker

The Docker image contains these programs, and the desktop installers contain sing-box. TorrentLinker starts them as separate programs; each keeps its own licence. The Debian packages of the image (Chromium, FFmpeg, TigerVNC, Tor and others) keep theirs in `/usr/share/doc`.

## sing-box 1.14.11

Opens the VPNs and proxies of **Settings → Connections → Network and VPN**. Unmodified, from its [official release](https://github.com/SagerNet/sing-box/releases/tag/v1.14.11); in the macOS app, only its signature is replaced by the app's.

- Copyright (C) 2022 by nekohasekai and contributors.
- Licence: GNU General Public License, version 3 or later, with an additional term about the use of its name. Its text is in the image at `/usr/share/doc/sing-box/LICENSE`, in the `licenses` folder of the desktop app's files, and in its [source](https://github.com/SagerNet/sing-box/blob/v1.14.11/LICENSE).
- Source code of this exact version: <https://github.com/SagerNet/sing-box/archive/refs/tags/v1.14.11.tar.gz>.

TorrentLinker is not affiliated with sing-box or endorsed by its authors.

## libtorrent 2.1

The library of the Torrent Client built into TorrentLinker (ADR-0039), in the Docker image. Unmodified, from its [official package](https://pypi.org/project/libtorrent/).

- Copyright (C) Arvid Norberg and contributors.
- Licence: BSD, 3 clauses. Its text is in its [source](https://github.com/arvidn/libtorrent/blob/RC_2_1/LICENSE).

TorrentLinker is not affiliated with libtorrent or endorsed by its authors.
