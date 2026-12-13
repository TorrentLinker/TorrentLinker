"""Reattaching torrents whose data Ranger copied into the library (#223). Fake client only."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from torrentlinker.domain import Torrent
from torrentlinker.seed_repair import apply, library_index, missing, plan


class Client:
    """qBittorrent as far as a repair needs: names inside the torrent, a check that finds
    the data where the names say."""

    def __init__(self, torrent: Torrent) -> None:
        self.t = torrent
        self.calls: list[tuple] = []
        self.checks = 0

    def pause(self, hash):
        self.calls.append(("pause",))
        self.t = replace(self.t, state="pausedUP")

    def set_location(self, hash, path):
        self.calls.append(("set_location", path))
        self.t = replace(self.t, save_path=Path(path))

    def rename_file(self, hash, old, new):
        self.calls.append(("rename", old, new))
        files = dict(self.t.files)
        files[new] = files.pop(old)
        self.t = replace(self.t, files=files)

    def recheck(self, hash):
        self.calls.append(("recheck",))
        self.checks = 2  # two looks while it checks

    def torrent(self, hash, with_files=True):
        if self.checks:
            self.checks -= 1
            return replace(self.t, state="checkingUP")
        there = sum(s for n, s in self.t.files.items() if (self.t.save_path / n).exists())
        return replace(self.t, progress=there / sum(self.t.files.values()))

    def start(self, hash):
        self.calls.append(("start",))


def library(tmp_path: Path) -> tuple[Path, Path]:
    films, series = tmp_path / "library" / "Films", tmp_path / "library" / "Séries"
    (films / "Gourou (2026)").mkdir(parents=True)
    (films / "Gourou (2026)" / "Gourou (2026).mkv").write_bytes(b"g" * 300)
    (series / "Black Mirror" / "Saison 03").mkdir(parents=True)
    for n in (1, 2):
        (series / "Black Mirror" / "Saison 03" / f"Black Mirror S03E0{n}.mkv").write_bytes(
            bytes([n]) * (200 + n)
        )
    return films, series


def test_a_lone_film_is_reattached_to_its_library_copy_and_seeds_again(tmp_path: Path):
    films, series = library(tmp_path)
    torrent = Torrent(
        "a" * 40, "Gourou.2026.mkv", tmp_path / "storage" / "Film",
        files={"Gourou.2026.mkv": 300}, progress=1.0,
    )  # fmt: skip
    assert missing(torrent)
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None and repair.save_path == films
    assert repair.renames == [("Gourou.2026.mkv", "Gourou (2026)/Gourou (2026).mkv")]
    client = Client(torrent)
    assert apply(client, repair, wait=lambda s: None) == "seeding"
    assert client.calls[0] == ("pause",) and client.calls[-1] == ("start",)
    assert (films / "Gourou (2026)" / "Gourou (2026).mkv").read_bytes() == b"g" * 300


def test_a_season_pack_is_reattached_file_by_file(tmp_path: Path):
    films, series = library(tmp_path)
    torrent = Torrent(
        "b" * 40, "Black.Mirror.S03", tmp_path / "storage" / "Séries",
        files={"Black.Mirror.S03/E01.mkv": 201, "Black.Mirror.S03/E02.mkv": 202,
               "Black.Mirror.S03/info.nfo": 2},
        progress=1.0,
    )  # fmt: skip
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None and repair.save_path == series
    assert dict(repair.renames)["Black.Mirror.S03/E02.mkv"] == (
        "Black Mirror/Saison 03/Black Mirror S03E02.mkv"
    )
    assert repair.unmatched == ["Black.Mirror.S03/info.nfo"]  # fetched again, nothing more
    client = Client(torrent)
    assert apply(client, repair, wait=lambda s: None) == "partial"  # 403 of 405 bytes there


def test_nothing_is_guessed_when_the_copy_is_not_found_or_found_twice(tmp_path: Path):
    films, series = library(tmp_path)
    (films / "Other (2020)").mkdir()
    (films / "Other (2020)" / "Other (2020).mkv").write_bytes(b"o" * 300)  # same size twice
    torrent = Torrent(
        "c" * 40, "Gourou.2026.mkv", tmp_path / "storage", files={"Gourou.2026.mkv": 300}
    )
    assert plan(torrent, library_index([films, series]), [films, series]) is None
    present = Torrent("d" * 40, "x.mkv", films / "Gourou (2026)", files={"Gourou (2026).mkv": 300})
    assert not missing(present)  # a torrent whose data is there is left alone


def test_a_torrent_fetching_again_what_the_library_holds_is_reattached(tmp_path: Path):
    """The client found the files gone and started over: its partial copy is left aside and
    the torrent points at the library's whole one."""
    films, series = library(tmp_path)
    old = tmp_path / "storage" / "Film"
    old.mkdir(parents=True)
    (old / "Gourou.2026.mkv").write_bytes(b"g" * 120)  # 40 % fetched again
    torrent = Torrent(
        "e" * 40, "Gourou.2026.mkv", old, files={"Gourou.2026.mkv": 300}, progress=0.4,
        state="error",
    )  # fmt: skip
    assert missing(torrent)
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None and repair.left == [old / "Gourou.2026.mkv"]
    assert apply(Client(torrent), repair, wait=lambda s: None).startswith("failed")
    gone: list[Path] = []
    client = Client(torrent)
    assert apply(client, repair, wait=lambda s: None, discard=gone.append) == "seeding"
    assert gone == [old / "Gourou.2026.mkv"] and client.calls[1][0] == "set_location"


def test_a_partial_copy_the_client_moved_into_the_library_is_left_over(tmp_path: Path):
    """A new place made the client carry its partial copy along, under the old names."""
    films, series = library(tmp_path)
    moved = series / "Black.Mirror.S03"
    moved.mkdir()
    (moved / "E01.mkv").write_bytes(b"x" * 50)
    torrent = Torrent(
        "5" * 40, "Black.Mirror.S03", series,
        files={"Black.Mirror.S03/E01.mkv": 201, "Black.Mirror.S03/E02.mkv": 202},
    )  # fmt: skip
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None and repair.left == [moved]


def test_names_the_client_refused_fail_the_repair(tmp_path: Path):
    films, series = library(tmp_path)
    torrent = Torrent("6" * 40, "Gourou.2026.mkv", tmp_path / "w", files={"Gourou.2026.mkv": 300})
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None
    client = Client(torrent)
    client.rename_file = lambda hash, old, new: None
    assert "names" in apply(client, repair, wait=lambda s: None)


def test_a_pack_of_every_season_and_a_bonus_filed_apart_are_found(tmp_path: Path):
    """An Intégrale's seasons sit in their own folders of the series, and a bonus Ranger
    filed as a film of its own is found where it is, by its size found once."""
    films, series = library(tmp_path)
    (series / "Black Mirror" / "Saison 04").mkdir()
    (series / "Black Mirror" / "Saison 04" / "Black Mirror S04E01.mkv").write_bytes(b"4" * 250)
    (films / "A propos de Gourou").mkdir()
    (films / "A propos de Gourou" / "A propos de Gourou.mkv").write_bytes(b"b" * 90)
    pack = Torrent(
        "f" * 40, "Black.Mirror.INTEGRALE", tmp_path / "storage",
        files={"Black.Mirror.INTEGRALE/S03/E01.mkv": 201,
               "Black.Mirror.INTEGRALE/S04/E01.mkv": 250},
        progress=1.0,
    )  # fmt: skip
    index = library_index([films, series])
    repair = plan(pack, index, [films, series])
    assert repair is not None and repair.unmatched == []
    assert dict(repair.renames)["Black.Mirror.INTEGRALE/S03/E01.mkv"] == (
        "Black Mirror/Saison 03/Black Mirror S03E01.mkv"
    )
    film = Torrent(
        "9" * 40, "Gourou.DVDRip", tmp_path / "storage",
        files={"Gourou.DVDRip/Gourou.mkv": 300, "Gourou.DVDRip/A propos.mkv": 90},
        progress=1.0,
    )  # fmt: skip
    repair = plan(film, index, [films, series])
    assert repair is not None and repair.unmatched == []
    assert (
        dict(repair.renames)["Gourou.DVDRip/A propos.mkv"]
        == "A propos de Gourou/A propos de Gourou.mkv"
    )


def test_a_torrent_the_client_is_still_loading_is_left_alone(tmp_path: Path):
    films, series = library(tmp_path)
    torrent = Torrent(
        "1" * 40, "Gourou.2026.mkv", tmp_path / "storage", files={"Gourou.2026.mkv": 300},
        state="checkingResumeData",
    )  # fmt: skip
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None
    client = Client(torrent)
    assert apply(client, repair, wait=lambda s: None).startswith("failed")
    assert client.calls == []


def test_a_torrent_whose_videos_the_library_lacks_is_not_reattached(tmp_path: Path):
    """Another release of some episodes: reattaching it would fetch them all again."""
    films, series = library(tmp_path)
    torrent = Torrent(
        "2" * 40, "Black.Mirror.S03", tmp_path / "saves",
        files={"Black.Mirror.S03/E01.mkv": 201, "Black.Mirror.S03/E02.PROPER.mkv": 180},
    )  # fmt: skip
    assert plan(torrent, library_index([films, series]), [films, series]) is None


def test_what_was_left_is_never_a_library_folder(tmp_path: Path):
    films, series = library(tmp_path)
    torrent = Torrent(
        "3" * 40, "x", series, files={"Black Mirror/Saison 03/Black Mirror S03E01.mkv": 201,
                                     "Black Mirror/Saison 03/x.nfo": 1},
    )  # fmt: skip
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None and repair.left == []


def test_a_check_frozen_in_the_client_is_given_up_on(tmp_path: Path):
    films, series = library(tmp_path)
    torrent = Torrent(
        "4" * 40, "Gourou.2026.mkv", tmp_path / "storage", files={"Gourou.2026.mkv": 300}
    )
    repair = plan(torrent, library_index([films, series]), [films, series])
    assert repair is not None
    client = Client(torrent)
    client.recheck = lambda hash: setattr(
        client, "t", replace(client.t, state="checkingResumeData")
    )
    assert "froze" in apply(client, repair, wait=lambda s: None)
