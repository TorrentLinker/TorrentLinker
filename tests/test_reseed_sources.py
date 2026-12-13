"""Reseed's sources: a torrent must announce to the Tracker its Candidate came from."""

from pathlib import Path

import pytest
import torf

from torrentlinker.indexer import Candidate
from torrentlinker.reseed_sources import Sources


class Source:
    def __init__(self, data: bytes):
        self.data = data

    def fetch_torrent(self, candidate, *, retry=True):
        return self.data


def torrent(path: Path, announce: str) -> bytes:
    made = torf.Torrent(path=path, trackers=[announce], private=True)
    made.generate()
    return bytes(made.dump())


def film(tmp_path: Path) -> Path:
    content = tmp_path / "Film.mkv"
    content.write_bytes(b"film" * 100)
    return content


def test_a_c411_candidate_whose_torrent_announces_elsewhere_is_refused(tmp_path, monkeypatch):
    other = torrent(film(tmp_path), "https://tk.c411.tw/announce/x")
    # A torrent announcing to c411 is fine for c411...
    sources = Sources(Source(other), dict)
    assert sources.fetch_torrent(Candidate("Film", 1, "https://c411.org/dl")) == other
    # ...and a torrent that names another Tracker is not c411's.
    monkeypatch.setattr("torrentlinker.reseed_sources.torrent_tracker", lambda data: "elsewhere")
    with pytest.raises(ValueError, match="does not announce to c411"):
        sources.fetch_torrent(Candidate("Film", 1, "https://c411.org/dl"))


def test_an_indexer_download_is_not_subject_to_the_tracker_check(tmp_path):
    data = torrent(film(tmp_path), "https://c411.org/announce/passkey")
    sources = Sources(Source(b""), lambda: {"nebula": Source(data)})
    candidate = Candidate("Film", 1, "https://nebula.example/dl", tracker="nebula")
    assert sources.fetch_torrent(candidate) == data
