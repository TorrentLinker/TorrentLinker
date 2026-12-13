"""Ranger ranges music with the library's music template (#266): Artist/Album (Year)/[Disc N/]
01 - Title.ext from the tags, with the same moves, torrents and undo as films and series. The
tags are read by a fake: the files hold no real audio. Fake Torrent Clients only."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_ranger import World
from torrentlinker.audio_tags import AudioTags
from torrentlinker.auto_tidy import AutoTidy
from torrentlinker.domain import ContentKind, LibraryFolder, Torrent

RELEASE = "Daft.Punk-Discovery-2001-FLAC-GRP"


def tag(**kw: object) -> AudioTags:
    base: dict[str, object] = dict(
        artist="Daft Punk", album="Discovery", title="One More Time", year="2001", track=1,
        duration=320.0, codec="FLAC", bitrate=900, constant=True, sample_rate=44100, bits=16,
        channels=2,
    )  # fmt: skip
    return AudioTags(**{**base, **kw})  # type: ignore[arg-type]


class MusicWorld(World):
    def __init__(self, tmp_path: Path, torrent: Torrent | None = None, discs: int = 1) -> None:
        super().__init__(tmp_path, torrent)
        self.music = self.root / "Musique"
        self.music.mkdir()
        self.libraries.append(LibraryFolder(self.music, kind=ContentKind.MUSIC))
        self.tags: dict[str, AudioTags] = {}
        folder = self.old / RELEASE
        for disc in range(1, discs + 1):
            where = folder / (f"CD{disc}" if discs > 1 else "")
            where.mkdir(parents=True, exist_ok=True)
            for n, title in enumerate(("One More Time", "Aerodynamic"), 1):
                file = where / f"{n:02} {title}.flac"
                file.write_bytes(b"a" * (10 + n))
                self.tags[file.name + str(disc)] = tag(title=title, track=n, disc=disc, discs=discs)
        (folder / "cover.jpg").write_bytes(b"j")
        self.board.tag_reader = self.read

    def read(self, path: Path):
        disc = path.parent.name[-1] if path.parent.name.startswith("CD") else "1"
        return self.tags.get(path.name + disc)

    def organise_music(self) -> None:
        self.organise()
        self.board.set_role(str(self.music), "lib", "music")
        self.board.scan()

    def rows(self):
        return [
            {"top": i.path, "prov": str(self.old), "kind": i.kind}
            for i in self.board.items(str(self.old))
            if i.kind == "music"
        ]


@pytest.fixture
def world(tmp_path: Path) -> MusicWorld:
    return MusicWorld(tmp_path)


def test_a_music_release_is_an_item_of_its_own_and_the_others_do_not_change(world):
    world.organise_music()
    [item] = [i for i in world.board.items(str(world.old)) if i.kind == "music"]
    assert item.recognised and item.title == "Daft Punk - Discovery" and item.name == RELEASE
    assert {i.kind for i in world.board.items(str(world.old))} == {"film", "series", "music"}


def test_ranger_names_the_tracks_from_their_tags_into_the_music_library(world):
    world.organise_music()
    world.queue.enqueue("Ranger", "owner", world.rows())
    album = world.music / "Daft Punk" / "Discovery (2001)"
    assert (album / "01 - One More Time.flac").read_bytes() == b"a" * 11
    assert (album / "02 - Aerodynamic.flac").exists()
    assert (album / "cover.jpg").exists()  # what is not a track follows the album
    assert not (world.old / RELEASE).exists()
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "done", task["items"][0]


def test_a_multi_disc_album_gets_a_disc_level(tmp_path):
    world = MusicWorld(tmp_path, discs=2)
    world.organise_music()
    world.queue.enqueue("Ranger", "owner", world.rows())
    album = world.music / "Daft Punk" / "Discovery (2001)"
    assert (album / "Disc 1" / "01 - One More Time.flac").exists()
    assert (album / "Disc 2" / "02 - Aerodynamic.flac").exists()


def test_a_second_album_of_the_artist_joins_its_folder(world):
    world.organise_music()
    world.queue.enqueue("Ranger", "owner", world.rows())
    other = world.old / "Daft.Punk-Homework-1997-FLAC"
    other.mkdir()
    (other / "01 Revolution 909.flac").write_bytes(b"h")
    world.tags["01 Revolution 909.flac1"] = tag(
        album="Homework", year="1997", title="Revolution 909"
    )
    world.board.scan([str(world.old)])
    world.queue.enqueue("Ranger", "owner", world.rows())
    artist = world.music / "Daft Punk"
    assert (artist / "Homework (1997)" / "01 - Revolution 909.flac").exists()
    assert (artist / "Discovery (2001)").is_dir()


def test_a_seeded_release_moves_through_its_client_and_the_move_is_undone(tmp_path):
    names = {
        f"{RELEASE}/01 One More Time.flac": 11,
        f"{RELEASE}/02 Aerodynamic.flac": 12,
        f"{RELEASE}/cover.jpg": 1,
    }
    torrent = Torrent("a" * 40, RELEASE, tmp_path / "disk" / "Old", files=names,
                      state="uploading", progress=1.0)  # fmt: skip
    world = MusicWorld(tmp_path, torrent)
    world.organise_music()
    world.queue.enqueue("Ranger", "owner", world.rows())
    after = world.client.torrents["a" * 40]
    assert after.save_path == world.music
    assert set(after.files) == {
        "Daft Punk/Discovery (2001)/01 - One More Time.flac",
        "Daft Punk/Discovery (2001)/02 - Aerodynamic.flac",
        "Daft Punk/Discovery (2001)/cover.jpg",
    }
    assert all((world.music / n).exists() for n in after.files)  # it keeps seeding from there
    [task] = world.tasks.snapshot()
    world.tasks.undo_operation(task["items"][0]["operation"], "owner")
    assert world.client.torrents["a" * 40].files == names
    assert (world.old / RELEASE / "01 One More Time.flac").exists()


def test_with_link_into_library_a_seeded_release_is_hardlinked_and_its_torrent_stays(tmp_path):
    names = {f"{RELEASE}/01 One More Time.flac": 11, f"{RELEASE}/02 Aerodynamic.flac": 12,
             f"{RELEASE}/cover.jpg": 1}  # fmt: skip
    torrent = Torrent("a" * 40, RELEASE, tmp_path / "disk" / "Old", files=names,
                      state="uploading", progress=1.0)  # fmt: skip
    world = MusicWorld(tmp_path, torrent)
    world.storage.set_link_into_library(True)
    world.organise_music()
    world.queue.enqueue("Ranger", "owner", world.rows())
    linked = world.music / "Daft Punk" / "Discovery (2001)" / "01 - One More Time.flac"
    original = world.old / RELEASE / "01 One More Time.flac"
    assert linked.samefile(original)  # one file, two names; the torrent is untouched
    assert world.client.torrents["a" * 40].save_path == world.old


def test_auto_ranges_a_music_torrent_that_finishes_in_a_download_folder(world):
    downloads = world.root / "Downloads"
    downloads.mkdir()
    release = downloads / RELEASE
    release.mkdir()
    (release / "01 One More Time.flac").write_bytes(b"a" * 11)
    world.tags["01 One More Time.flac1"] = tag()
    world.board.download_folders = lambda: [downloads]
    world.organise_music()
    world.board.set_role(str(downloads), "prov")
    queued: list = []
    tidy = AutoTidy(world.data, lambda label, actor, rows: queued.append(rows))
    torrent = Torrent("b" * 40, RELEASE, downloads, state="uploading", progress=0.4,
                      files={f"{RELEASE}/01 One More Time.flac": 11})  # fmt: skip
    roots = world.board.auto_roots()
    tidy.tick("c", [torrent], roots)
    assert tidy.tick("c", [replace(torrent, progress=1.0)], roots) == ["queued"]
    assert queued[0][0]["kind"] == "music"
    world.queue.enqueue("Ranger", "Rangement automatique", queued[0])
    assert (world.music / "Daft Punk" / "Discovery (2001)" / "01 - One More Time.flac").exists()
