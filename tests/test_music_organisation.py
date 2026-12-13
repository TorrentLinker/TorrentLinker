"""Organisation templates for music (#266): Artist/Album (Year)/01 - Title.flac from tags."""

from __future__ import annotations

from pathlib import Path

from torrentlinker.audio_tags import AudioTags
from torrentlinker.music_organisation import music_facts, plan_music
from torrentlinker.organisation import DEFAULTS, example, fill, template_error


def tags(**kw: object) -> AudioTags:
    base: dict[str, object] = dict(
        artist="Daft Punk", album="Discovery", title="One More Time", year="2001", track=1,
        duration=320.0, codec="FLAC", bitrate=900, constant=True, sample_rate=44100, bits=16,
        channels=2,
    )  # fmt: skip
    return AudioTags(**{**base, **kw})  # type: ignore[arg-type]


def test_the_default_music_template_renders_artist_album_year_track_title():
    assert template_error(DEFAULTS["music"]) == ""
    facts = music_facts(tags(), "FLAC")
    assert fill(DEFAULTS["music"], facts) == ["Daft Punk", "Discovery (2001)", "01 - One More Time"]
    assert example(DEFAULTS["music"], "music") == (
        "Daft Punk / Discovery (2001) / 01 - One More Time.flac"
    )


def test_an_untagged_year_drops_its_brackets_and_lidarr_tokens_are_accepted():
    lidarr = "{Artist Name}/{Album Title} ({Release Year})/{track:00} - {Track Title}"
    assert template_error(lidarr) == ""
    assert fill(lidarr, music_facts(tags(year=""), "FLAC")) == [
        "Daft Punk", "Discovery", "01 - One More Time",
    ]  # fmt: skip
    assert (
        template_error("{Artist Name}/{medium:00}-{Album Title}")
        == "The template must contain {titre}."
    )


def test_a_multi_disc_album_gets_a_disc_level_and_a_single_disc_does_not(tmp_path: Path):
    def album(discs: int) -> list[tuple[Path, AudioTags]]:
        return [
            (
                tmp_path / "src" / f"{d}-{n}.flac",
                tags(title=f"T{d}{n}", track=n, disc=d, discs=discs),
            )
            for d in range(1, discs + 1)
            for n in (1, 2)
        ]

    two = plan_music(album(2), DEFAULTS["music"])
    assert [m["segments"] for m in two[0]["moves"]][:3] == [
        ["Daft Punk", "Discovery (2001)", "Disc 1", "01 - T11.flac"],
        ["Daft Punk", "Discovery (2001)", "Disc 1", "02 - T12.flac"],
        ["Daft Punk", "Discovery (2001)", "Disc 2", "01 - T21.flac"],
    ]
    one = plan_music(album(1), DEFAULTS["music"])
    assert one[0]["moves"][0]["segments"] == ["Daft Punk", "Discovery (2001)", "01 - T11.flac"]


def test_a_template_naming_the_disc_keeps_it_and_adds_no_level(tmp_path: Path):
    files = [(tmp_path / "a.flac", tags(disc=2, discs=2, track=3))]
    plan = plan_music(files, "{artiste}/{album}/{disque}-{piste} {titre}")
    assert plan[0]["moves"][0]["segments"] == ["Daft Punk", "Discovery", "2-03 One More Time.flac"]


def test_albums_in_different_folders_stay_separate_editions(tmp_path: Path):
    plain = [(tmp_path / "CD" / "01.flac", tags())]
    deluxe = [(tmp_path / "Deluxe" / "01.flac", tags(track=1))]
    plan = plan_music(plain + deluxe, DEFAULTS["music"])
    assert len(plan) == 2
    assert plan[0]["album_id"] != plan[1]["album_id"]
    folders = {tuple(e["moves"][0]["segments"][:-1]) for e in plan}
    assert len(folders) == 2  # two editions never share a destination folder
    assert plan[0]["moves"][0]["segments"][:2] == ["Daft Punk", "Discovery (2001)"]


def test_a_filename_with_a_slash_in_the_title_stays_one_segment(tmp_path: Path):
    plan = plan_music([(tmp_path / "a.flac", tags(title="AC/DC: Live"))], DEFAULTS["music"])
    assert plan[0]["moves"][0]["segments"][-1] == "01 - AC-DC - Live.flac"
