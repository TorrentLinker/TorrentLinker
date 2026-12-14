"""Generated test media and real `.torrent` files for the release sandbox (#300, plan beta.52 s.3).

Everything is made locally with ffmpeg, zip and 7z: nothing is downloaded and nothing is
copyrighted (the titles are public-domain films or invented). `build_media(root)` lays one folder
per release under `root` and returns the `Release` rows the local Torznab server lists;
`make_torrent(folder, announce)` writes the real metainfo of a release folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

TRACKER = "http://tlrel-tracker:6969/announce"
GROUP = "TLREL"

MOVIES, SERIES, AUDIO, AUDIOBOOK, BOOKS, COMICS = 2040, 5040, 3040, 3030, 7020, 7030


@dataclass(frozen=True)
class Release:
    """One release folder: what the Torznab server lists and the seeder holds."""

    name: str
    category: int
    kind: str  # film, episode, season, special, music, ebook, comic, audiobook, archive, bad
    tmdb: str = ""
    imdb: str = ""
    files: tuple[str, ...] = ()  # paths inside the folder


FILM = {"title": "Nosferatu", "year": 1922, "tmdb": "653", "imdb": "tt0013442"}
BAD_FILM = {"title": "Metropolis", "year": 1927, "tmdb": "19", "imdb": "tt0017136"}
ARCHIVE_FILM = {"title": "The General", "year": 1926, "tmdb": "961", "imdb": "tt0017925"}
SERIES_NAME = "The.Lighthouse.Keepers"  # invented


def ffmpeg(*args: str) -> None:
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"ffmpeg {' '.join(args)}\n{done.stderr}")


SRT = (
    "1\n00:00:00,000 --> 00:00:01,500\nDie Symphonie des Grauens\n\n"
    "2\n00:00:01,500 --> 00:00:03,000\nUne symphonie de l'horreur\n"
)
ASS = (
    "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, Bold\n"
    "Style: Default,Arial,20,&H00FFFFFF,0\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Text\n"
    "Dialogue: 0,0:00:00.00,0:00:03.00,Default,A symphony of horror\n"
)


def video(
    path: Path,
    *,
    hue: int = 0,
    seconds: float = 3,
    subtitles: tuple[str, ...] = (),
    size: str = "320x180",
    bitexact: bool = False,
) -> Path:
    """A short MKV (H.264 + AAC), with embedded SRT and/or ASS text tracks when asked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    inputs = [
        "-f", "lavfi", "-i", f"testsrc=size={size}:rate=12:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency={330 + hue * 20}:duration={seconds}",
    ]  # fmt: skip
    maps = ["-map", "0:v", "-map", "1:a"]
    codecs = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    texts = []
    for number, kind in enumerate(subtitles):
        text = path.parent / f".{path.stem}.{number}.{kind}"
        text.write_text(ASS if kind == "ass" else SRT, encoding="utf-8")
        texts.append(text)
        inputs += ["-i", str(text)]
        maps += ["-map", str(number + 2)]
        codecs += [f"-c:s:{number}", "ass" if kind == "ass" else "srt"]
        codecs += [f"-metadata:s:s:{number}", f"language={'eng' if kind == 'ass' else 'fre'}"]
    try:
        if bitexact:
            codecs += [
                "-fflags",
                "+bitexact",
                "-flags:v",
                "+bitexact",
                "-flags:a",
                "+bitexact",
                "-threads:v",
                "1",
            ]
        ffmpeg(*inputs, *maps, *codecs, "-shortest", str(path))
    finally:
        for text in texts:
            text.unlink(missing_ok=True)
    return path


def flac(path: Path, number: int, album: str, artist: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg(
        "-f", "lavfi", "-i", f"sine=frequency={220 + number * 55}:duration=2",
        "-metadata", f"title=Track {number}", "-metadata", f"artist={artist}",
        "-metadata", f"album={album}", "-metadata", f"track={number}/3", "-metadata", "date=2020",
        "-metadata", "MUSICBRAINZ_ALBUMID=11111111-2222-4333-8444-555555555555",
        "-metadata", f"MUSICBRAINZ_TRACKID=aaaaaaaa-bbbb-4ccc-8ddd-{number:012d}",
        str(path),
    )  # fmt: skip
    return path


def m4b(path: Path) -> Path:
    """An audiobook: AAC in an MP4 container with three chapters."""
    path.parent.mkdir(parents=True, exist_ok=True)
    chapters = path.parent / ".chapters.txt"
    chapters.write_text(
        ";FFMETADATA1\ntitle=A Public Domain Tale\nartist=Sandbox Reader\n"
        + "".join(
            f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={i * 1000}\nEND={(i + 1) * 1000}\n"
            f"title=Chapter {i + 1}\n"
            for i in range(3)
        ),
        encoding="utf-8",
    )
    try:
        ffmpeg(
            "-f", "lavfi", "-i", "sine=frequency=300:duration=3", "-i", str(chapters),
            "-map_metadata", "1", "-map_chapters", "1", "-c:a", "aac", "-f", "ipod", str(path),
        )  # fmt: skip
    finally:
        chapters.unlink(missing_ok=True)
    return path


def epub(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    deflated = zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(path, "w") as book:
        book.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")  # stored, first
        book.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
            '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
            deflated,
        )
        book.writestr(
            "content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
            'unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="id">urn:uuid:11111111-2222-4333-8444-555555555555</dc:identifier>'
            "<dc:title>A Public Domain Tale</dc:title><dc:creator>Sandbox Author</dc:creator>"
            "<dc:language>en</dc:language></metadata><manifest>"
            '<item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
            deflated,
        )
        book.writestr(
            "chapter1.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>One</h1>'
            "<p>Once upon a time.</p></body></html>",
            deflated,
        )
    return path


def cbz(path: Path, pages: int = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    work = path.parent / ".pages"
    work.mkdir(exist_ok=True)
    try:
        for page in range(1, pages + 1):
            ffmpeg(
                "-f", "lavfi", "-i", f"testsrc=size=240x360:rate=1:duration=1,hue=h={page * 40}",
                "-frames:v", "1", str(work / f"{page:03d}.jpg"),
            )  # fmt: skip
        with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as book:
            for page_file in sorted(work.glob("*.jpg")):
                book.write(page_file, page_file.name)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return path


def archive(inner: Path, kind: str) -> Path:
    """`inner` packed next to itself as .zip or .7z (RAR needs the non-free `rar`: not made)."""
    target = inner.with_suffix(f".{kind}")
    if kind == "zip":
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as pack:
            pack.write(inner, inner.name)
    else:
        done = subprocess.run(
            ["7z", "a", "-bd", "-y", str(target), str(inner)], capture_output=True, check=False
        )
        if done.returncode:
            raise RuntimeError(done.stdout.decode(errors="replace"))
    return target


def _listing(folder: Path) -> tuple[str, ...]:
    return tuple(sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()))


def build_media(root: Path) -> list[Release]:
    """Lay every release's folder under `root` (kept when already there) and list them."""
    root.mkdir(parents=True, exist_ok=True)
    made: list[Release] = []

    def release(
        name: str, category: int, kind: str, build: Callable[[Path], object], **ids: str
    ) -> None:
        folder = root / name
        if not folder.is_dir() or not any(folder.iterdir()):
            work = root / f".{name}.part"
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir()
            build(work)
            work.rename(folder)
        made.append(Release(name, category, kind, files=_listing(folder), **ids))

    film = f"{FILM['title']}.{FILM['year']}"
    ids = {"tmdb": str(FILM["tmdb"]), "imdb": str(FILM["imdb"])}
    # One film under several release names: pick, upgrade and language cases.
    variants: list[tuple[str, tuple[str, ...]]] = [
        ("720p.BluRay.x264", ()),
        ("1080p.BluRay.x264", ()),
        ("2160p.UHD.BluRay.x265", ()),
        ("MULTi.1080p.BluRay.x264", ("srt", "ass")),  # embedded text subtitle tracks
        ("VOSTFR.1080p.WEB.x264", ("srt",)),
    ]
    for hue, (tag, subs) in enumerate(variants):
        name = f"{film}.{tag}-{GROUP}"

        def movie(
            folder: Path, n: str = name, h: int = hue, tracks: tuple[str, ...] = subs
        ) -> None:
            video(folder / f"{n}.mkv", hue=h, subtitles=tracks)

        release(name, MOVIES, "film", movie, **ids)
    bad = f"{BAD_FILM['title']}.{BAD_FILM['year']}.1080p.BluRay.x264-BADREL"

    def with_exe(folder: Path) -> None:
        video(folder / f"{bad}.mkv", hue=7)
        (folder / "Install.exe").write_bytes(b"MZ" + b"\0" * 62)  # a marker, not a program
        (folder / "Watch Me.lnk").write_bytes(b"L\0\0\0")

    release(bad, MOVIES, "bad", with_exe, tmdb=str(BAD_FILM["tmdb"]), imdb=str(BAD_FILM["imdb"]))
    packed = f"{str(ARCHIVE_FILM['title']).replace(' ', '.')}.{ARCHIVE_FILM['year']}.1080p"
    for kind in ("zip", "7z"):
        name = f"{packed}.{kind.upper()}-{GROUP}"

        def pack(folder: Path, n: str = name, k: str = kind) -> None:
            inner = video(folder / f"{n}.mkv", hue=9)
            archive(inner, k)
            inner.unlink()

        release(
            name, MOVIES, "archive", pack,
            tmdb=str(ARCHIVE_FILM["tmdb"]), imdb=str(ARCHIVE_FILM["imdb"]),
        )  # fmt: skip
    # The series: three episodes, a special and the season pack.
    for number in (1, 2, 3):
        name = f"{SERIES_NAME}.S01E{number:02d}.1080p.WEB.x264-{GROUP}"

        def single(folder: Path, n: str = name, h: int = number) -> None:
            video(folder / f"{n}.mkv", hue=h + 10, subtitles=("srt",))

        release(name, SERIES, "episode", single)
    special = f"{SERIES_NAME}.S00E01.Behind.the.Light.1080p.WEB.x264-{GROUP}"
    release(special, SERIES, "special", lambda f: video(f / f"{special}.mkv", hue=14))

    def season(folder: Path) -> None:
        for number in (1, 2, 3):
            episode = f"{SERIES_NAME}.S01E{number:02d}.1080p.WEB.x264-{GROUP}"
            video(folder / f"{episode}.mkv", hue=20 + number)

    release(f"{SERIES_NAME}.S01.1080p.WEB.x264-{GROUP}", SERIES, "season", season)
    # Other kinds.
    album = f"The.Sandbox.Quartet-First.Light-2020-FLAC-{GROUP}"

    def tracks(folder: Path) -> None:
        for n in (1, 2, 3):
            flac(folder / f"{n:02d}-track.flac", n, "First Light", "The Sandbox Quartet")

    release(album, AUDIO, "music", tracks)
    release(
        f"A.Public.Domain.Tale.EPUB-{GROUP}", BOOKS, "ebook",
        lambda f: epub(f / "A Public Domain Tale.epub"),
    )  # fmt: skip
    release(
        f"Golden.Age.Comic.001.CBZ-{GROUP}", COMICS, "comic",
        lambda f: cbz(f / "Golden Age Comic 001.cbz"),
    )  # fmt: skip
    release(
        f"A.Public.Domain.Tale.2020.M4B-{GROUP}", AUDIOBOOK, "audiobook",
        lambda f: m4b(f / "A Public Domain Tale.m4b"),
    )  # fmt: skip
    return made


def make_torrent(
    folder: Path, announce: str = TRACKER, *, source: str | None = None, private: bool = False
) -> tuple[bytes, str]:
    """The metainfo of a release folder, announcing to the sandbox tracker, and its infohash."""
    import torf

    torrent = torf.Torrent(path=folder, trackers=[announce], created_by="release-sandbox")
    torrent.source = source
    torrent.private = private
    torrent.generate()
    torrent.validate()
    return torrent.dump(), str(torrent.infohash)


def write_catalogue(
    root: Path, torrents: Path, catalogue: Path, announce: str = TRACKER
) -> list[dict[str, object]]:
    """Generate the media and one `.torrent` per release; write the Torznab server's catalogue."""
    torrents.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []
    for number, release in enumerate(build_media(root)):
        data, infohash = make_torrent(root / release.name, announce)
        (torrents / f"{infohash}.torrent").write_bytes(data)
        size = sum((root / release.name / f).stat().st_size for f in release.files)
        rows.append(
            {
                **asdict(release),
                "infohash": infohash,
                "size": size,
                "seeders": 5,
                "pubdate": f"Mon, 07 Dec 2026 10:{number:02d}:00 +0000",
            }
        )
    catalogue.parent.mkdir(parents=True, exist_ok=True)
    catalogue.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return rows


def write_indexer_sources(case: Path) -> dict[str, list[dict]]:
    """Six independent movie editions for the Torznab/Newznab import rehearsal."""
    import xml.etree.ElementTree as ET
    from email.utils import formatdate

    sources = {}
    for number, source in enumerate(("harbour", "tr4ker", "usenet")):
        backend = case / "indexer" / source
        descriptors = backend / ("nzbs" if source == "usenet" else "torrents")
        descriptors.mkdir(parents=True, exist_ok=True)
        rows = []
        for hue, film in enumerate((FILM, BAD_FILM)):
            name = f"{film['title']}.{film['year']}.MULTi.1080p.WEB-DL.H264-{source.upper()}"
            payload = case / "seeder/complete" / name / (name + ".mkv")
            video(payload, hue=number * 10 + hue, size="1920x1080")
            size = payload.stat().st_size
            row = {
                "name": name,
                "files": [payload.name],
                "size": size,
                "category": MOVIES,
                "pubdate": formatdate(usegmt=True),
                "tmdb": film["tmdb"],
                "imdb": film["imdb"],
            }
            if source == "usenet":
                digest = hashlib.sha256(payload.read_bytes()).hexdigest()
                guid = digest[:32]
                # One local article for the tiny generated film. No external newsgroup is used.
                nzb = ET.Element("nzb", xmlns="http://www.newzbin.com/DTD/2003/nzb")
                file = ET.SubElement(
                    nzb,
                    "file",
                    poster="fixture@release.invalid",
                    date=str(int(payload.stat().st_mtime)),
                    subject=f'"{payload.name}" yEnc (1/1)',
                )
                ET.SubElement(ET.SubElement(file, "groups"), "group").text = "local.test.movies"
                segment = ET.SubElement(
                    ET.SubElement(file, "segments"), "segment", bytes=str(size), number="1"
                )
                segment.text = digest + "@release.invalid"
                ET.ElementTree(nzb).write(
                    descriptors / (guid + ".nzb"), encoding="utf-8", xml_declaration=True
                )
                row["guid"] = guid
            else:
                data, infohash = make_torrent(payload.parent)
                (descriptors / (infohash + ".torrent")).write_bytes(data)
                row.update(infohash=infohash, seeders=5)
            rows.append(row)
        (backend / "releases.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
        sources[source] = rows
    return sources


def write_completion_sources(case: Path) -> dict[str, dict]:
    """A cross-seed pair and three archive downloads for a fresh L11 sandbox."""
    root = case / "seeder/complete"
    indexer = case / "indexer"
    harbour, tr4ker = "harbour", "tr4ker"
    name = "Nosferatu.1922.MULTi.720p.WEB.x264-L11"
    movie = video(root / name / (name + ".mkv"), size="1280x720", bitexact=True)
    # Separate fresh test runs at the internal tracker even when their bytes are identical.
    swarm = hashlib.sha256(str(case.resolve()).encode()).hexdigest()[:16]
    result = {}

    def register(
        key: str, source: str, payload: Path, film: dict, members: dict | None = None
    ) -> None:
        folder = payload.parent
        data, infohash = make_torrent(folder, source=f"L11-{swarm}-{source}", private=True)
        descriptors = indexer / source / "torrents"
        descriptors.mkdir(parents=True, exist_ok=True)
        (descriptors / (infohash + ".torrent")).write_bytes(data)
        result[key] = {
            "name": folder.name,
            "files": [payload.name],
            "size": payload.stat().st_size,
            "source": source,
            "infohash": infohash,
            "category": MOVIES,
            "seeders": 1 if key != "twin" else 0,
            "pubdate": "Mon, 07 Dec 2026 10:00:00 +0000",
            "tmdb": film["tmdb"],
            "imdb": film["imdb"],
            "payload_sha256": {payload.name: hashlib.sha256(payload.read_bytes()).hexdigest()},
        }
        if members:
            result[key]["members_sha256"] = members

    register("original", harbour, movie, FILM)
    register("twin", tr4ker, movie, FILM)
    for key, kind, tag, hue, size, seconds in (
        ("zip", "zip", "720p.ZIP", 9, "1280x720", 3),
        ("7z", "7z", "720p.7Z", 10, "1280x720", 3),
        ("fast_zip", "zip", "Fast.ZIP", 11, "160x90", 0.4),
    ):
        title = f"The.General.1926.{tag}-L11"
        member = root / title / (title + ".mkv")
        member.parent.mkdir(parents=True, exist_ok=True)
        # Pack an actual generated MKV, hashing it before deleting the loose source.
        video(member, size=size, seconds=seconds, hue=hue, bitexact=True)
        checksum = hashlib.sha256(member.read_bytes()).hexdigest()
        os.utime(member, (946684800, 946684800))
        packed = archive(member, kind)
        member.unlink()
        register(key, harbour, packed, ARCHIVE_FILM, {member.name: checksum})
    for source in (harbour, tr4ker):
        rows = [r for r in result.values() if r["source"] == source]
        (indexer / source / "releases.json").write_text(
            json.dumps(rows, indent=1), encoding="utf-8"
        )
    return result
