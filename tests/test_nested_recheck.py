"""Tiny native moves whose client recheck finishes before its first state poll."""

from dataclasses import replace

import pytest

from tests.torrents import make_torrent
from torrentlinker.domain import Torrent
from torrentlinker.storage_moves import StorageMoveError, verify_at
from torrentlinker.torrent_meta import read_torrent


@pytest.fixture
def seed(tmp_path, monkeypatch):
    monkeypatch.setattr("torrentlinker.storage_moves.CHECK_STARTS_WITHIN", 0)
    season = tmp_path / "Series" / "S22"
    season.mkdir(parents=True)
    (season / "episode").write_bytes(b"first episode")
    (season / "subtitle").write_bytes(b"text")
    data = make_torrent(tmp_path / "Series")
    meta = read_torrent(data)

    class Client:
        detailed_reads = 0
        exports = 0
        job = Torrent(meta.infohash, meta.name, tmp_path, meta.files, state="stalledUP")

        def torrent(self, hash, with_files=True):
            if with_files:
                self.detailed_reads += 1
            return self.job

        def recheck(self, hash):
            pass

        def export_torrent(self, hash):
            self.exports += 1
            return data

    return Client(), meta.infohash, tmp_path


def test_unobserved_tiny_check_accepts_a_complete_piece_match(seed):
    client, key, save = seed
    verify_at(client, key, save, verify_files=True)
    assert client.detailed_reads == 2 and client.exports == 1


def test_stale_100_percent_cannot_hide_corruption(seed):
    client, key, save = seed
    (save / "Series/S22/episode").write_bytes(b"other episode")
    with pytest.raises(StorageMoveError, match="contents do not match"):
        verify_at(client, key, save, verify_files=True)


@pytest.mark.parametrize(
    "change", ["renamed", "different_hash", "wrong_size", "wrong_location", "busy"]
)
def test_verification_requires_original_layout_and_idle_registration(seed, change):
    client, key, save = seed
    updates = {
        "renamed": {"files": {"Other/S22/episode": 13}},
        "different_hash": {"hash": "a" * 40},
        "wrong_size": {"size": 100},
        "wrong_location": {"save_path": save / "other"},
        "busy": {"state": "allocating"},
    }
    client.job = replace(client.job, **updates[change])
    with pytest.raises(StorageMoveError):
        verify_at(client, key, save, verify_files=True)


def test_client_moving_registration_during_local_check_is_rejected(seed, monkeypatch):
    from torrentlinker import transfer_storage

    client, key, save = seed
    original_verify = transfer_storage.verify

    def move_after_read(root, meta):
        original_verify(root, meta)
        client.job = replace(client.job, save_path=save / "other")

    monkeypatch.setattr(transfer_storage, "verify", move_after_read)
    with pytest.raises(StorageMoveError):
        verify_at(client, key, save, verify_files=True)
    assert client.detailed_reads == 2


def test_observed_but_unfinished_client_check_never_falls_back(seed, monkeypatch):
    client, key, save = seed
    client.job = replace(client.job, state="checkingUP")
    monkeypatch.setattr("torrentlinker.storage_moves.BUSY_FOR", 0)
    with pytest.raises(StorageMoveError, match="did not confirm"):
        verify_at(client, key, save, timeout=0, verify_files=True)
    assert client.exports == 0


def test_missing_transition_still_fails_without_explicit_opt_in(seed):
    client, key, save = seed
    with pytest.raises(StorageMoveError, match="did not confirm"):
        verify_at(client, key, save)
    assert client.exports == 0


def test_vacated_source_zero_percent_precedes_actual_check(seed, monkeypatch):
    client, key, save = seed
    original = client.job
    sequence = iter(
        [
            replace(original, state="stoppedDL", progress=0),
            replace(original, state="stoppedDL", progress=0),
            replace(original, state="checkingDL", progress=0.5),
            original,
        ]
    )
    monkeypatch.setattr("torrentlinker.storage_moves.CHECK_STARTS_WITHIN", 2)
    monkeypatch.setattr(client, "torrent", lambda *args, **kwargs: next(sequence, original))
    verify_at(client, key, save, verify_layout=lambda _: pytest.fail("a fresh check completed"))
