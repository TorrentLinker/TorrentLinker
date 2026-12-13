# Media playback in a desktop WebView

Investigation for #89, 19 November 2026. Source audit at `8e92231`.

## Decision

Keep the native Qt Multimedia player on desktop. Port the approved library browsing and details into the shared WebView, with playback dispatched to the host. Keep the existing browser player and its documented codec limitations on Web. This preserves existing desktop behavior; it does not claim that every native codec works on every platform.

A single HTML player is not yet a demonstrated replacement for the supported desktop paths. In particular, it must not replace the growing verified-piece preview with a fixed-prefix download or assume that a successful browser test proves the packaged Qt WebEngine has the same codecs. A shared browsing page does not require a shared decoder.

## What the app ships

The release workflow builds Linux AppImage, Windows executable and Apple Silicon macOS app from `pip install '.[package]'`. The desktop dependency is `PySide6>=6.6`, with no pinned wheel version and no Qt WebEngine rebuild or proprietary-codec configuration. PyInstaller collects the installed Qt libraries. The spec explicitly includes Qt Multimedia and its widgets, while Qt's hooks collect WebEngine for the bundled HTML panels. [Release workflow](../../.github/workflows/release.yml), [dependencies](../../pyproject.toml), [packaging spec](../../packaging/torrentlinker.spec).

Qt's Python installation guide says the wheels contain Qt binaries, independently of an installed system Qt. Consequently, installing a system codec package or passing a runtime flag cannot be treated as evidence that a shipped wheel was built with proprietary WebEngine codec support. The latter is an inference from the wheel distribution and build-time codec option. [Qt for Python installation](https://doc.qt.io/qtforpython-6/gettingstarted.html#requirements), [Qt WebEngine codecs](https://doc.qt.io/qtforpython-6/overviews/qtwebengine-features.html#audio-and-video-codecs).

The existing packaged smoke check generates PCM WAV, starts a native `QMediaPlayer`, verifies that its position advances and exercises repeated cleanup. It does not decode HTML video or certify H.264, HEVC, HDR, multichannel audio or every library extension. [Packaged media smoke check](../../src/torrentlinker/app.py).

## Codec and rendering evidence

Qt documents proprietary WebEngine codecs as a build option, `-webengine-proprietary-codecs`. It specifically makes common MP4/H.264 support conditional on that option. These docs do not provide a guarantee for the PySide wheel chosen by each release job. [Qt WebEngine codecs](https://doc.qt.io/qt-6.10/qtwebengine-features.html#audio-and-video-codecs).

Chromium documents AV1/VP8/VP9 and several audio codecs, including FLAC, MP3, Opus, PCM and Vorbis, while H.264/AAC/HEVC depend on proprietary capabilities; HEVC also depends on hardware. Its build flags affect reported support. This is background evidence, not a capability table for TorrentLinker's exact embedded Chromium build. Container support alone also does not imply support for every codec combination inside it. [Chromium audio/video](https://www.chromium.org/audio-video/).

Qt Multimedia uses its own media backend, currently FFmpeg by default on these desktop platforms. It is separate from Chromium's decoder path. Native success therefore cannot be used as an HTML-media pass, or vice versa. [Qt Multimedia backend notes](https://doc.qt.io/qt-6/qtmultimedia-index.html#target-platform-and-backend-notes).

TorrentLinker's shared panel host sets `--disable-gpu` on Wayland to avoid black panels caused by texture imports. Qt documents that flag as disabling GPU hardware acceleration. Keep it in any desktop WebEngine playback probe: turning it off would test a different path from the shipped panel. Software rendering says nothing by itself about codec availability or acceptable high-resolution playback performance. [Panel host](../../src/torrentlinker/gui/community_view.py), [Qt debugging flags](https://doc.qt.io/qt-6/qtwebengine-debugging.html#using-command-line-arguments).

`canPlayType()` is a capability hint, not proof that a particular file decodes. A playback check must also observe a real frame/audio progress, seeking, end-of-file behavior and decoder errors. [HTML media type support](https://html.spec.whatwg.org/multipage/media.html#dom-navigator-canplaytype-dev).

## Formats to cover

The library recognizes these suffixes; recognition is not a promise that every encoded file plays. [Media discovery](../../src/torrentlinker/media.py).

| Kind | Recognized suffixes | Representative decoder cases |
| --- | --- | --- |
| Video | mp4, m4v, mkv, webm, avi, mov, mpeg, mpg, ts, wmv | H.264/AAC MP4; HEVC/AAC or AC3 MKV; VP8/Vorbis and VP9/Opus WebM; AV1; MPEG-4 Part 2 AVI; MPEG-2 PS/TS; WMV/ASF |
| Audio | mp3, flac, m4a, aac, ogg, opus, wav, aiff, wma, wv | MP3; FLAC; AAC in M4A and ADTS; Vorbis/Opus; PCM WAV/AIFF; WMA; WavPack |

Profiles, bit depths, track selection and HDR require additional cases beyond one synthetic file per codec. No broad compatibility claim follows from a filename extension.

## Partial downloads are different today

Desktop's `DownloadingFileDevice` is a seekable `QIODevice`: it exposes the declared total length, reads only verified pieces, waits for newly verified adjacent pieces, and aborts waiting on cancellation or timeout. The player consumes it with `setSourceDevice`. Qt requires an open readable device and additionally notes seekability for macOS. [Desktop preview implementation](../../src/torrentlinker/gui/media.py), [QMediaPlayer source devices](https://doc.qt.io/qtforpython-6/PySide6/QtMultimedia/QMediaPlayer.html#PySide6.QtMultimedia.QMediaPlayer.setSourceDevice).

Web creates a preview handle with a fixed verified prefix, serves bounded HTTP ranges within that prefix, and asks the user to refresh the preview as downloading advances. It already explains that formats needing the missing end of the file may not play. This preserves verified-byte access but is not the same growing-file behavior as the native device. [Media preview service](../../src/torrentlinker/media.py), [range endpoint](../../src/torrentlinker/web/media.py), [Web preview UI](../../src/torrentlinker/web/static/media.js).

Chromium buffers media using range requests. An HTML player can use an appropriately designed endpoint, but the current Web endpoint's existence does not prove native-preview parity. Porting preview requires explicit validation of unavailable ranges, later piece arrival, seek-ahead, cancellation and containers whose indexes are near EOF. [Chromium buffering](https://www.chromium.org/audio-video/).

## Measurement status

| Environment | Evidence gathered here | What remains unverified |
| --- | --- | --- |
| Canonical Linux checkout `.venv` | PySide6 6.12.0, Qt 6.12.0, Chromium 140.0.7339.225; synthetic fixtures played in a visible Wayland WebEngine with `--disable-gpu` | Packaged artifacts, high-resolution performance, HDR and track combinations |
| Packaged Linux x86-64, 1.0.0-beta.51 | Official AppRun smoke passed. The release’s Qt libraries decoded the fixtures below with software rendering. | High-resolution/HDR, multichannel audio, track switching and other release builds |
| Packaged Windows | Release recipe and native PCM WAV smoke implementation audited | HTML decoding, track selection and partial downloads on the packaged artifact |
| Packaged macOS Apple Silicon | Release recipe and native PCM WAV smoke implementation audited | HTML decoding, native-source-device preview, track selection on the packaged artifact |

No Windows or macOS execution was performed during this source research. Record actual release versions and artifact hashes with later platform results; the unbounded PySide6 dependency means today's local version cannot identify a previous release's binaries.

## Linux source checkout, 19 November 2026

The reproducible [probe](../../scripts/probe_media_webengine.py) generates two-second,
160×120 video or 48 kHz audio fixtures in a temporary directory. It records the runtime,
`canPlayType`, playback time, decoded frame count and errors. `canPlayType` receives representative MIME/codec hints, not ffprobe-derived metadata;
actual playback uses each generated file URL independently of those hints. Each fixture gets a fresh
muted media element to avoid events from the previous source. Audio results prove timeline
progress, not audible device output. These are source-checkout results, not artifact certification.

Run with:

```sh
QT_QPA_PLATFORM=wayland .venv/bin/python scripts/probe_media_webengine.py --output /tmp/media.json
```

[Raw results](../testing/media-webview-linux-wayland-2026-11-19.json):

| Synthetic fixture | Result |
| --- | --- |
| H.264 MP4/M4V/MOV/TS | Rejected; MP4 reports no supported streams |
| HEVC MKV | Rejected, no supported streams |
| VP9 WebM | Playback advanced; 11 decoded frames |
| MPEG-4 AVI, MPEG-2 MPEG/MPG, WMV | Rejected |
| MP3, FLAC, Vorbis OGG, Opus, PCM WAV | Playback advanced beyond 0.25 seconds |
| AAC M4A/ADTS, PCM AIFF, WMA, WavPack | Rejected |

The known failure of common desktop formats is enough to rule out replacing the native
player with this WebEngine runtime. `canPlayType` alone is misleading: M4V returned
`maybe` but playback failed. This small corpus does not establish universal support or
lack of support for every profile in each container.

The existing public native partial-playback and Web preview/range tests also passed on
Wayland: **5 passed, 12 deselected**. They use generated media and simulated client piece
maps, and verify that unavailable bytes are not served. The native H.264 test verifies
actual decoding through the growing verified-piece device. The command was:

```sh
QT_QPA_PLATFORM=wayland .venv/bin/pytest -q \
  tests/test_media_desktop.py::test_native_explicit_preview_decodes_h264_without_reading_missing_pieces \
  tests/test_media_api.py -k 'preview or stream'
```

## Packaged Linux AppImage, 11 December 2026

The official x86-64 TorrentLinker 1.0.0-beta.51 AppImage has SHA-256
`052203d6415b7dedeabf0d73416d2d98e3158921bd54b31c381e0e1b72dd9256`.
Its extracted, unmodified `AppRun --smoke-test` passed the shared WebView, native PCM playback
and native Library rescan checks on Xvfb. The codec measurements below used a separate CPython
3.12.9 driver to load the frozen Python packages, Qt libraries and WebEngine helper from that
same AppImage. The raw report lists the loaded decoder libraries and confirms the helper ran.
The host was Debian GNU/Linux forky/sid, x86-64, Linux 7.3.6+deb14-amd64, glibc 2.43.
The release used PySide6 and Qt 6.12.1, Chromium 140.0.7339.264 and the Qt FFmpeg media
backend (FFmpeg 9.0.2). Fixture generation used the host FFmpeg 9.0.2-6+b1.

The probe generated four-second files with a single video or audio stream. It muted output,
checked the playback clock, counted decoded video frames, and sought to two seconds. A seek
passed once playback reached 2.15 seconds. The embedded browser also had to signal `seeked`.
These runs used software rendering with `LIBGL_ALWAYS_SOFTWARE=1` and WebEngine flags
`--disable-gpu --disable-dev-shm-usage`.

| Fixture | Native Qt Multimedia | Qt WebEngine |
| --- | --- | --- |
| VP9 WebM | Played and sought | Played and sought |
| MP3, FLAC, Vorbis OGG, Opus Ogg, PCM WAV | Played and sought | Played and sought |
| H.264 MP4/M4V/MOV/TS, HEVC MKV, MPEG-4 AVI, MPEG-2 MPEG/MPG, WMV | Played and sought | Playback rejected |
| AAC M4A/ADTS, PCM AIFF, WMA, WavPack | Played and sought | Playback rejected |

On Xvfb (`xcb`) and headless Mutter 51.0 (`wayland`), all 20 full fixtures advanced and sought
in the native player, and all ten
video fixtures produced decoded frames. WebEngine played and sought six fixtures. For H.264 M4V,
`canPlayType` returned `maybe`, but the first play failed with `DEMUXER_ERROR_NO_SUPPORTED_STREAMS`.
The native growing WAV used the release’s `DownloadingFileDevice`, with 94,208 of 384,078
bytes initially verified. Its clock first advanced after the rest of the pieces arrived at
1.2 seconds, then reached 1.792 seconds without a decoder error. In WebEngine, a one-second
local WAV prefix ended at 0.999646 seconds. This measured decoding at the fixed boundary.
HTTP range authorization is covered separately by the Web preview service tests.
[Raw Xvfb results](../testing/media-appimage-beta51-xcb-2026-12-11.json),
[raw Wayland results](../testing/media-appimage-beta51-wayland-2026-12-11.json).

Packaged Windows and Apple Silicon macOS still need runs. High-resolution playback, HDR,
multichannel output and track switching also remain unverified.

### Reproduce the packaged Linux run

Use an unprivileged account, an SSD with space for the extracted AppImage and temporary
fixtures, and the release’s matching CPython major/minor (3.12 for beta.51). From the repository
root, set `IMAGE` to the absolute AppImage path, `SCRATCH` to a new directory on the SSD,
and `DRIVER` to an absolute CPython 3.12 executable. The checkout environment needs PyInstaller
and the host needs FFmpeg with the encoders listed by the fixture probe, Bubblewrap, Xvfb,
`xvfb-run` and `xauth`. The private network namespace needs only loopback.

```bash
export IMAGE SCRATCH DRIVER
export REPO="$PWD"
export DIGEST=052203d6415b7dedeabf0d73416d2d98e3158921bd54b31c381e0e1b72dd9256
printf '%s  %s\n' "$DIGEST" "$IMAGE" | sha256sum --check || exit 1
mkdir -p "$SCRATCH"/{tmp,shm,home}
chmod 700 "$SCRATCH"/{tmp,shm,home}
bwrap --unshare-net --die-with-parent --ro-bind / / --dev-bind /dev /dev \
  --bind "$SCRATCH" "$SCRATCH" --bind "$SCRATCH/tmp" /tmp --bind "$SCRATCH/shm" /dev/shm \
  --unsetenv DBUS_SESSION_BUS_ADDRESS --unsetenv PULSE_SERVER --unsetenv DISPLAY \
  --unsetenv WAYLAND_DISPLAY --unsetenv XAUTHORITY --unsetenv PYTHONPATH \
  --setenv HOME "$SCRATCH/home" --setenv TMPDIR /tmp --setenv XDG_RUNTIME_DIR /tmp/run \
  --setenv XDG_CONFIG_HOME "$SCRATCH/home/config" --setenv XDG_CACHE_HOME "$SCRATCH/home/cache" \
  --setenv XDG_DATA_HOME "$SCRATCH/home/data" --setenv XDG_STATE_HOME "$SCRATCH/home/state" \
  --setenv PYTHONDONTWRITEBYTECODE 1 bash
```

Inside that shell, extract the read-only input into scratch and run both checks. The `prepare`
stage generates synthetic media and exposes the release's frozen Python modules to the driver.
The `measure` stage checks the mapped library paths and the spawned Qt WebEngine helper.

```bash
set -eu
mkdir -m 700 "$XDG_RUNTIME_DIR"
cd "$SCRATCH"
"$IMAGE" --appimage-extract >/dev/null
export APPDIR="$SCRATCH/squashfs-root"
export LIBGL_ALWAYS_SOFTWARE=1
export QTWEBENGINE_CHROMIUM_FLAGS="--disable-dev-shm-usage --disable-gpu"
export QT_QPA_PLATFORM=xcb
xvfb-run -a -s '-screen 0 1280x900x24 -extension MIT-SHM -nolisten tcp' \
  "$APPDIR/AppRun" --smoke-test
cd "$REPO"
export PROBE="$REPO/scripts/probe_packaged_media_linux.py"
"$REPO/.venv/bin/python" "$PROBE" prepare --appdir "$APPDIR" --work "$SCRATCH/probe"
export INTERNAL="$APPDIR/usr/bin/_internal" QT="$APPDIR/usr/bin/_internal/PySide6/Qt"
measure() {
  timeout 230 env LD_LIBRARY_PATH="$INTERNAL:$QT/lib" QT_PLUGIN_PATH="$QT/plugins" \
    QTWEBENGINEPROCESS_PATH="$QT/libexec/QtWebEngineProcess" QTWEBENGINE_RESOURCES_PATH="$QT/resources" \
    QTWEBENGINE_LOCALES_PATH="$QT/translations/qtwebengine_locales" \
    "$DRIVER" -I "$PROBE" measure --appdir "$APPDIR" --work "$SCRATCH/probe" \
    --digest "$DIGEST" --output "$SCRATCH/packaged-$QT_QPA_PLATFORM.json"
}
export -f measure
xvfb-run -a -s '-screen 0 1280x900x24 -extension MIT-SHM -nolisten tcp' bash -c measure
```

For the headless Wayland pass, run the following in the same private shell with GNOME Shell
and `dbus-run-session` installed. It creates a separate compositor and uses the same media.

```bash
export QT_QPA_PLATFORM=wayland WAYLAND_DISPLAY=tl-wayland
export GSETTINGS_BACKEND=memory GIO_USE_VFS=local NO_AT_BRIDGE=1 XDG_CURRENT_DESKTOP=GNOME
dbus-run-session -- bash -ec '
  export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
  gnome-shell --headless --wayland --no-x11 --virtual-monitor 1280x900 \
    --wayland-display "$WAYLAND_DISPLAY" >"$SCRATCH/compositor.log" 2>&1 &
  compositor=$!
  trap "kill $compositor 2>/dev/null || true" EXIT
  for ((i=0; i<120; i++)); do
    test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" && break
    kill -0 "$compositor" || exit 1
    sleep 0.1
  done
  test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
  measure
'
```

## Consequence for the interface backlog

On 19 November 2026 the owner confirmed: "Keep native playback; move the remaining measurements to a follow-up." The packaged measurements are tracked in #122. #89 is closed on this decision, and #110 may proceed while retaining native decoding. The unmeasured results remain explicitly unverified.

Proceed with shared browsing/details only if the host playback boundary preserves existing native behavior. Treat native decoding and the current Web codec/fixed-prefix limits as explicit platform differences. Do not remove the native player as part of #108. #110 must retain that decision unless an actual packaged-platform matrix demonstrates equivalent playback and acceptable Wayland performance.
