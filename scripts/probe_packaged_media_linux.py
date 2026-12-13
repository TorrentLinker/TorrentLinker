"""Measure Qt playback using an extracted official Linux AppImage and disposable media."""

import argparse
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path


def overlay(executable, internal, target):
    """Expose the release's frozen Python packages to a matching external CPython driver."""
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz")
    with executable.open("rb") as stream:
        stream.seek(archive._start_offset)
        assert stream.read(4) == b"PYZ\0"
        magic = stream.read(4)
    for name, (kind, _, _) in archive.toc.items():
        path = target.joinpath(*name.split("."))
        if kind == 3:
            path.mkdir(exist_ok=True, parents=True)
            continue
        if kind not in {0, 1}:
            continue
        path = path / "__init__.pyc" if kind == 1 else path.with_suffix(".pyc")
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(magic + bytes(12) + archive.extract(name, raw=True))

    def link_data(source, destination):
        for item in source.iterdir():
            out = destination / item.name
            if not out.exists():
                out.symlink_to(item)
            elif out.is_dir() and item.is_dir():
                link_data(item, out)

    link_data(internal, target)


def fixtures(directory):
    sys.path.append(str(Path.cwd() / "scripts"))
    from probe_media_webengine import FORMATS

    results = []
    for name, encoder, mime in FORMATS:
        video = mime.startswith("video/")
        source = (
            "testsrc2=size=160x120:rate=25" if video else "sine=frequency=440:sample_rate=48000"
        )
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            source,
            "-t",
            "4",
            "-threads",
            "1",
            "-c:v" if video else "-c:a",
            encoder,
        ]
        if encoder == "libx265":
            cmd += ["-x265-params", "pools=1:frame-threads=1"]
        if name.endswith((".mp4", ".m4v", ".mov", ".m4a")):
            cmd += ["-movflags", "+faststart"]
        run = subprocess.run([*cmd, str(directory / name)], capture_output=True, timeout=30)
        row = dict(
            name=name, encoder=encoder, mime=mime, video=video, generated=run.returncode == 0
        )
        if run.returncode:
            row["generation_error"] = run.stderr.decode(errors="replace")[-500:]
        results.append(row)
    wav = directory / "pcm.wav"
    if wav.exists():
        # A browser's fixed verified prefix does not grow after a handle is opened.
        (directory / "fixed.wav").write_bytes(wav.read_bytes()[: 44 + 48000 * 2])
        results.append(dict(name="fixed.wav", mime="audio/wav", video=False, generated=True))
    (directory / "fixtures.json").write_text(json.dumps(results), encoding="utf-8")


WEB = """
<!doctype html><meta charset="utf-8"><video muted></video><script>
async function measure(f) {
 const p = document.createElement('video'); p.muted=true;
 document.querySelector('video').replaceWith(p);
 const out = {name:f.name, can_play_type:p.canPlayType(f.mime)};
 const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
 async function until(fn, ms=3200) {
   const deadline=performance.now()+ms;
   while(!fn() && performance.now()<deadline && !p.error) await delay(25);
   return Boolean(fn());
 }
 p.src=f.name;
 p.play().catch(e=>{out.rejected=e.name;});
 out.progress = await until(()=>p.currentTime>=0.2);
 out.before = p.currentTime;
 out.video_width = p.videoWidth;
 out.frames = p.getVideoPlaybackQuality()?.totalVideoFrames || 0;
 if(out.progress && f.name==='fixed.wav') {
   await until(()=>p.ended || p.currentTime>=1.5, 2300);
   out.end_position = p.currentTime; out.ended = p.ended;
 } else if(out.progress) {
   let seeked=false; p.addEventListener('seeked', ()=>{seeked=true;},{once:true});
   p.currentTime=2;
   out.seek_progress=await until(()=>seeked && p.currentTime>=2.15);
   out.after_seek=p.currentTime;
 }
 if(p.error) out.error={code:p.error.code,message:p.error.message};
 p.pause(); return out;
}
</script>
"""


def native_case(app, fixtures_dir, row, growing=False):
    from PySide6.QtCore import QEvent, QUrl
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink

    player = QMediaPlayer()
    sink, audio = QVideoSink(), QAudioOutput()
    audio.setMuted(True)
    player.setVideoSink(sink)
    player.setAudioOutput(audio)
    frames = []
    sink.videoFrameChanged.connect(lambda frame: frames.append(frame.isValid()))
    path = fixtures_dir / row["name"]
    device = reveal = None
    result = {"name": row["name"]}

    def until(check, timeout=3.2):
        end = time.monotonic() + timeout
        while (
            not check() and time.monotonic() < end and player.error() == QMediaPlayer.Error.NoError
        ):
            app.processEvents()
            time.sleep(0.01)
        return bool(check())

    try:
        if growing:
            from torrentlinker.gui.media import DownloadingFileDevice

            size, piece = path.stat().st_size, 4096
            count = (size + piece - 1) // piece
            first = max(1, count // 4)
            device = DownloadingFileDevice(
                path, size, piece, [True] * first + [False] * (count - first)
            )
            result.update(initial_verified_bytes=device.downloaded(), total_bytes=size)
            started = time.monotonic()

            def publish_rest():
                result["revealed_after_s"] = round(time.monotonic() - started, 3)
                device.update([True] * count)

            reveal = threading.Timer(1.2, publish_rest)
            reveal.start()
            player.setSourceDevice(device, QUrl.fromLocalFile(str(path)))
        else:
            player.setSource(QUrl.fromLocalFile(str(path)))
        player.play()
        result["progress"] = until(lambda: player.position() >= 200)
        result["before_ms"] = player.position()
        if growing:
            result["progress_before_reveal"] = (
                result["progress"] and "revealed_after_s" not in result
            )
        result["video_frames"] = sum(frames)
        if growing:
            result["past_original_prefix"] = until(lambda: player.position() >= 1750, 5)
            result["final_verified_bytes"] = device.downloaded()
            result["final_ms"] = player.position()
        elif result["progress"]:
            result["seekable"] = player.isSeekable()
            player.setPosition(2000)
            result["seek_progress"] = result["seekable"] and until(
                lambda: player.position() >= 2150, timeout=1.0
            )
            result["after_seek_ms"] = player.position()
        result["error"] = player.errorString()
        return result
    finally:
        if device:
            device.abort()
            reveal.join(3)
        player.stop()
        player.setSource(QUrl())
        player.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def measured(args):
    # No project source or site-packages precedes the measured package.
    internal, work = args.appdir / "usr/bin/_internal", args.work
    packaged = work / "packages"
    sys.path.insert(0, str(packaged))
    sys._MEIPASS = str(internal)
    import PySide6
    from PySide6 import QtCore, QtMultimedia, QtWebEngineCore, QtWebEngineWidgets
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    formats = json.loads((work / "media/fixtures.json").read_text())
    qt = internal / "PySide6/Qt"
    extensions = {}
    for module in (QtCore, QtMultimedia, QtWebEngineCore, QtWebEngineWidgets):
        binary = Path(module.__file__).resolve()
        extensions[module.__name__] = str(binary.relative_to(internal))
    report = {
        "artifact_sha256": args.digest,
        "app_image_build": importlib.metadata.version("torrentlinker"),
        "measurement": "External CPython driver using AppImage Python packages and Qt libraries",
        "platform": platform.platform(),
        "distribution": platform.freedesktop_os_release().get("PRETTY_NAME"),
        "architecture": platform.machine(),
        "driver_python": sys.version,
        "qt_platform": app.platformName(),
        "pyside": PySide6.__version__,
        "qt": QtCore.qVersion(),
        "chromium": QtWebEngineCore.qWebEngineChromiumVersion(),
        "qt_bindings": extensions,
        "webengine_flags": os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", ""),
        "ffmpeg_fixture_generator": (work / "generator.txt").read_text().strip(),
        "fixtures": formats,
        "native": [],
        "webengine": [],
    }

    def save():
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")

    save()
    for f in formats:
        if f["generated"] and f["name"] != "fixed.wav":
            report["native"].append(native_case(app, work / "media", f))
            save()
    if any(f["name"] == "fixed.wav" for f in formats):
        try:
            report["native_growing"] = native_case(
                app, work / "media", {"name": "pcm.wav"}, growing=True
            )
        except ImportError as exc:
            report["native_growing"] = {"unverified": str(exc)}
    save()
    view = QtWebEngineWidgets.QWebEngineView()
    view.settings().setAttribute(
        QtWebEngineCore.QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False
    )
    view.show()
    loaded = []
    view.loadFinished.connect(loaded.append)
    html = work / "media/index.html"
    html.write_text(WEB)
    view.setUrl(QtCore.QUrl.fromLocalFile(str(html)))

    def pump(until, timeout):
        end = time.monotonic() + timeout
        while not until() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        return bool(until())

    if not pump(lambda: bool(loaded), 12) or not loaded[0]:
        raise RuntimeError("The packaged WebEngine did not load the disposable local page")
    for f in formats:
        if not f["generated"]:
            continue
        view.page().runJavaScript(
            "window.row=null;measure(" + json.dumps(f) + ").then(r=>window.row=JSON.stringify(r))"
        )
        end = time.monotonic() + 9
        seen = []
        while not seen and time.monotonic() < end:
            done = []
            view.page().runJavaScript("window.row || ''", done.append)
            pump(lambda values=done: bool(values), 1)
            if done and done[0]:
                seen.append(json.loads(done[0]))
            time.sleep(0.025)
        report["webengine"].append(seen[0] if seen else {"name": f["name"], "timeout": True})
        save()
    files = {
        Path(x.split(maxsplit=5)[5]).resolve()
        for x in Path("/proc/self/maps").read_text().splitlines()
        if len(x.split(maxsplit=5)) == 6 and x.split(maxsplit=5)[5].startswith("/")
    }
    measured_files = sorted(
        path
        for path in files
        if path.name.startswith(
            ("libQt6", "libpyside", "libshiboken", "libavcodec", "libffmpegmediaplugin")
        )
    )
    report["loaded_runtime_files"] = [str(path.relative_to(internal)) for path in measured_files]
    names = {path.name for path in measured_files}
    if (
        not any(n.startswith("libQt6WebEngineCore") for n in names)
        or "libffmpegmediaplugin.so" not in names
    ):
        raise RuntimeError("Qt WebEngine or native FFmpeg plugin provenance is missing")
    helper = (qt / "libexec/QtWebEngineProcess").resolve()
    # Chromium may fork the helper on a worker thread or through its zygote.
    pending = [os.getpid()]
    seen = set()
    helper_seen = False
    while pending:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        for listing in Path(f"/proc/{parent}/task").glob("*/children"):
            try:
                children = listing.read_text().split()
            except FileNotFoundError:
                continue
            for child in children:
                if Path(f"/proc/{child}/exe").resolve() == helper:
                    helper_seen = True
                pending.append(int(child))
    report["webengine_helper_executed"] = helper_seen
    save()
    if not helper_seen:
        raise RuntimeError("Could not verify the packaged WebEngine child process")
    if report["qt_platform"] != os.environ["QT_QPA_PLATFORM"]:
        raise RuntimeError("Unexpected Qt platform")
    save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["prepare", "measure"])
    parser.add_argument("--appdir", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--digest", default="")
    args = parser.parse_args()
    args.appdir = args.appdir.resolve()
    args.work = args.work.resolve()
    if args.stage == "prepare":
        args.work.mkdir(exist_ok=True, parents=True)
        media = args.work / "media"
        media.mkdir()
        overlay(
            args.appdir / "usr/bin/torrentlinker",
            args.appdir / "usr/bin/_internal",
            args.work / "packages",
        )
        fixtures(media)
        (args.work / "generator.txt").write_text(
            subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0]
        )
    else:
        if args.output is None:
            parser.error("measure requires --output")
        measured(args)


if __name__ == "__main__":
    main()
