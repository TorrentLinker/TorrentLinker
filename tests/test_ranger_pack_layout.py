from pathlib import Path

from torrentlinker.library_items import pack_episode_numbers
from torrentlinker.organisation import facts_of


def test_episode_markers_win_over_numbers_in_title_and_cached_guess():
    assert (
        facts_of({"series": "Example", "episode": 1}, "Example - 03x12 - Vision 20 sur 20.mkv")[
            "épisode"
        ]
        == "12"
    )
    assert facts_of({"series": "Example"}, "S1E00_pilote.mkv")["épisode"] == "00"


def test_number_before_title_in_complete_pack():
    paths = [
        Path("Example - Complete Series") / f"[Group] Example {n:02} - {title}.mkv"
        for n, title in enumerate(("Pilot", "Arrival", "02 January"), 1)
    ]
    assert [pack_episode_numbers(paths).get(p) for p in paths] == [(1, (n,)) for n in (1, 2, 3)]
    assert not pack_episode_numbers([paths[0], paths[1], paths[1]])


def test_pack_size_includes_notes_but_requires_complete_video_inventory(tmp_path):
    from torrentlinker.media import MediaLibrary

    season = tmp_path / "Saison 01"
    season.mkdir()
    video = season / "Example S01E01.mkv"
    video.write_bytes(b"video")
    (season / "Release.nfo").write_bytes(b"note")
    rows = [{"path": str(video), "size": 5}]
    assert MediaLibrary._series_pack_size(tmp_path, rows) == 9
    (season / "Extra.mkv").write_bytes(b"another")
    assert MediaLibrary._series_pack_size(tmp_path, rows) == 0
