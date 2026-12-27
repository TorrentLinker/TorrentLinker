# Programs shipped beside TorrentLinker

The Docker image contains these programs, and the desktop installers contain sing-box. TorrentLinker starts them as separate programs; each keeps its own licence. The Debian packages of the image (Chromium, FFmpeg, TigerVNC, Tor and others) keep theirs in `/usr/share/doc`.

## sing-box 1.14.11

Opens the VPNs and proxies of **Settings → Connections → Network and VPN**. Unmodified, from its [official release](https://github.com/SagerNet/sing-box/releases/tag/v1.14.11); in the macOS app, only its signature is replaced by the app's.

- Copyright (C) 2022 by nekohasekai and contributors.
- Licence: GNU General Public License, version 3 or later, with an additional term about the use of its name. Its text is in the image at `/usr/share/doc/sing-box/LICENSE`, in the `licenses` folder of the desktop app's files, and in its [source](https://github.com/SagerNet/sing-box/blob/v1.14.11/LICENSE).
- Source code of this exact version: <https://github.com/SagerNet/sing-box/archive/refs/tags/v1.14.11.tar.gz>.

TorrentLinker is not affiliated with sing-box or endorsed by its authors.

## libtorrent 2.1

The library of the Torrent Client built into TorrentLinker (ADR-0039), in the Docker image and the desktop installers. Unmodified, from its [official package](https://pypi.org/project/libtorrent/).

- Copyright (C) Arvid Norberg and contributors.
- Licence: BSD, 3 clauses.
- The package also contains Boost (Boost licence), OpenSSL (Apache 2.0), libdatachannel and libjuice (Mozilla Public License 2.0), usrsctp and libSRTP (BSD), and plog (MIT).
- All these texts are in [licences/libtorrent.txt](licences/libtorrent.txt): in the image at `/app/docs/licences/libtorrent.txt`, and in the `licenses` folder of the desktop app's files.
- Source code: [libtorrent 2.1.3](https://github.com/arvidn/libtorrent/releases/tag/v2.1.3), which names the exact versions of [libdatachannel](https://github.com/paullouisageneau/libdatachannel) and [libjuice](https://github.com/paullouisageneau/libjuice) it is built with.

TorrentLinker is not affiliated with libtorrent or endorsed by its authors.
