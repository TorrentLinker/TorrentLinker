"""Disques' rebalance proposal: films from a disk under the margin to the disk with room."""

from __future__ import annotations

from pathlib import Path

from torrentlinker.rebalance import destination, proposal


def card(name: str, root: str, *, below: bool, usable: int = 100, writable: bool = True):
    return {
        "id": name, "name": name, "roots": [root], "below_margin": below, "writable": writable,
        "free": 5, "margin": 10, "usable": usable,
    }  # fmt: skip


def test_films_move_from_a_disk_under_the_margin_to_the_one_with_most_room(tmp_path: Path):
    full, roomy = tmp_path / "saves", tmp_path / "library"
    (full / "Films" / "Big (2020)").mkdir(parents=True)
    (full / "Films" / "Big (2020)" / "big.mkv").write_bytes(b"x" * 500)
    (full / "Films" / "Small.mkv").write_bytes(b"x" * 50)
    (roomy / "Films").mkdir(parents=True)
    films = [
        {"id": "1", "path": str(full / "Films" / "Big (2020)" / "big.mkv"), "title": "Big"},
        {"id": "2", "path": str(full / "Films" / "Small.mkv"), "title": "Small"},
    ]
    found = proposal(
        [card("saves", str(full), below=True), card("library", str(roomy), below=False)],
        [full / "Films", roomy / "Films"],
        lambda folder: films if folder == full / "Films" else [],
        [],
    )
    assert found["state"] == "proposal" and found["target"]["folder"] == str(roomy / "Films")
    [source] = found["sources"]
    assert [f["title"] for f in source["films"]] == ["Big", "Small"]  # the biggest first
    assert source["films"][0]["size"] == 500
    folder, chosen = destination(found, [str(full / "Films" / "Small.mkv"), "/etc/passwd"])
    assert folder == str(roomy / "Films") and chosen == [str(full / "Films" / "Small.mkv")]


def test_nothing_is_proposed_when_no_disk_is_under_the_margin_or_none_has_room(tmp_path: Path):
    ok = card("a", "/a", below=False)
    assert proposal([ok], [], lambda _: [], [])["state"] == "balanced"
    assert proposal([card("b", "/b", below=True)], [], lambda _: [], [])["state"] == "no-room"
    assert proposal([card("b", "/b", below=True), ok], [], lambda _: [], [])["state"] == "no-folder"


def test_an_accessible_library_on_a_smaller_disk_is_still_eligible(tmp_path: Path):
    full, unused, roomy = (tmp_path / name for name in ("full", "unused", "roomy"))
    target = roomy / "Library"
    target.mkdir(parents=True)
    source = full / "films"
    source.mkdir(parents=True)
    found = proposal(
        [
            card("full", str(full), below=True),
            card("unused", str(unused), below=False, usable=500),
            card("roomy", str(roomy), below=False, usable=300),
        ],
        [source, unused / "unmounted-library", target],
        lambda _: [],
        [],
    )
    assert found["target"]["folder"] == str(target)


def test_rebalance_remeasures_the_whole_selection_and_deduplicates_it(tmp_path: Path):
    import pytest

    from torrentlinker.file_storage import StorageError

    full, roomy = tmp_path / "full", tmp_path / "roomy"
    full.mkdir()
    roomy.mkdir()
    films = []
    for i in range(2):
        file = full / f"{i}.mkv"
        file.write_bytes(b"x" * 40)
        films.append({"id": str(i), "path": str(file), "title": str(i)})
    found = proposal(
        [card("full", str(full), below=True), card("roomy", str(roomy), below=False, usable=100)],
        [full, roomy],
        lambda _: films,
        [],
    )
    sources = found["sources"][0]["films"]
    assert [f["size"] for f in sources] == [40, 40]
    a, b = [f["path"] for f in sources]
    assert destination(found, [a, a, b]) == (str(roomy), [a, b])
    Path(a).write_bytes(b"a" * 65)
    with pytest.raises(StorageError, match="10% margin"):
        destination(found, [a, b])


def test_worker_rechecks_margin_if_other_work_used_the_space(tmp_path: Path, monkeypatch):
    from torrentlinker import disk_report
    from torrentlinker.file_storage import FileStorage
    from torrentlinker.file_tasks import Tasks

    source = tmp_path / "film.mkv"
    source.write_bytes(b"abc")
    target = tmp_path / "dest"
    target.mkdir()
    (tmp_path / "config").mkdir()
    storage = FileStorage(tmp_path / "config", (tmp_path,))
    tasks = Tasks(storage, threaded=False)
    monkeypatch.setattr(disk_report, "usage", lambda _: disk_report.Usage(100, 88, 12))
    task = tasks.submit(
        "move", [{"from": str(source), "to": str(target), "rebalance": "1"}], "owner"
    )
    assert task["state"] == "failed" and "10% margin" in task["items"][0]["reason"]
    assert source.read_bytes() == b"abc" and not list(target.iterdir())


def test_a_nested_library_is_never_proposed_as_one_film(tmp_path: Path):
    full, roomy = tmp_path / "full", tmp_path / "roomy"
    films = full / "Films"
    films.mkdir(parents=True)
    roomy.mkdir()
    movie = films / "Moon.mkv"
    movie.write_bytes(b"movie")
    entry = {"id": "moon", "path": str(movie), "title": "Moon"}
    found = proposal(
        [card("full", str(full), below=True), card("roomy", str(roomy), below=False)],
        [full, films, roomy],
        lambda _: [entry],
        [],
    )
    assert [f["path"] for f in found["sources"][0]["films"]] == [str(movie)]
