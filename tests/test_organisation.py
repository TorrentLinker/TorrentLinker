"""Organisation: Jellyfin names from templates (the board and Ranger are in test_ranger)."""

from __future__ import annotations

import pytest

from torrentlinker.organisation import DEFAULTS, example, fill, template_error


def test_the_default_templates_give_the_jellyfin_layout():
    film = {"titre": "Dune", "année": "2021", "tmdbid": "438631"}
    assert fill(DEFAULTS["film"], film) == ["Dune (2021) [tmdbid-438631]"] * 2
    series = {"titre": "Severance", "année": "2022", "saison": "01", "épisode": "03"}
    assert fill(DEFAULTS["series"], series) == ["Severance (2022)", "Saison 01", "Severance S01E03"]


def test_a_missing_id_or_year_drops_its_group_and_a_colon_becomes_a_dash():
    assert (
        fill(DEFAULTS["film"], {"titre": "Dune: Part Two", "année": "2024"})
        == ["Dune - Part Two (2024)"] * 2
    )
    assert fill("{titre} ({année})", {"titre": "Dune"}) == ["Dune"]


@pytest.mark.parametrize(
    ("template", "fragment"),
    [("{titre}/{nope}", "Unknown token"), ("{année}", "{titre}"), ("../{titre}", "Invalid"),
     ("{titre}/a/b/c", "Three levels")],
)  # fmt: skip
def test_a_bad_template_says_why(template, fragment):
    assert fragment in template_error(template)
    assert example(template, "film") == ""


@pytest.mark.parametrize(
    ("filename", "episode"),
    [
        ("The.Simpsons.S28E12E13.1080p.mkv", "12E13"),
        ("Loki.S01E06v2.FiNAL.mkv", "06"),
    ],
)
def test_spelled_episode_survives_older_library_fact(filename, episode):
    from torrentlinker.organisation import facts_of

    assert facts_of({"series": "Series", "episode": 1}, filename)["épisode"] == episode


def test_numbered_episode_in_single_season_uses_folder_and_ignores_year_in_title():
    from torrentlinker.organisation import facts_of

    facts = facts_of({"series": "Example"}, "Example.S04.1080p/02 - Two thousand years in 2000.mkv")
    assert (facts["saison"], facts["épisode"], facts["année"]) == ("04", "02", "")


RADARR_FILM = "{Movie Title} ({Release Year}) {Quality Full}"
SONARR_EPISODE = "{Series Title}/Season {season}/{Series Title} - S{season:00}E{episode:00} - {Episode Title} {Quality Full}"  # noqa: E501
SAMPLE_EPISODE = {
    "titre": "Severance", "année": "2022", "saison": "01", "épisode": "03",
    "titre_épisode": "Who Is Alive?", "qualité": "WEBDL-1080p",
    "qualité_complète": "WEBDL-1080p Proper", "tvdbid": "371980",
}  # fmt: skip


def test_radarr_default_film_format_renders_its_name():
    film = {"titre": "Dune", "année": "2021", "qualité_complète": "Bluray-1080p"}
    assert template_error(RADARR_FILM) == ""
    assert fill(RADARR_FILM, film) == ["Dune (2021) Bluray-1080p"]
    assert fill("{Movie Title} ({Release Year})", film) == ["Dune (2021)"]


def test_sonarr_default_episode_format_renders_its_name():
    assert template_error(SONARR_EPISODE) == ""
    assert fill(SONARR_EPISODE, SAMPLE_EPISODE) == [
        "Severance",
        "Season 1",
        "Severance - S01E03 - Who Is Alive WEBDL-1080p Proper",
    ]


def test_sonarr_padding_and_clean_titles():
    facts = {**SAMPLE_EPISODE, "titre": "The Dev's Show: Redux", "épisode": "12E13"}
    assert fill("{Series CleanTitle} {season:0}x{episode:000} {Series TitleYear}", facts) == [
        "The Devs Show Redux 1x012E13 The Dev's Show - Redux (2022)"
    ]
    assert fill("{Series CleanTitle}-{tvdb-id}-{TvdbId}", facts) == [
        "The Devs Show Redux-371980-371980"
    ]


def test_an_empty_optional_section_is_dropped_with_sonarr_and_radarr_tokens():
    film = {"titre": "Dune", "année": "2021", "tmdbid": "438631"}
    assert fill("{Movie Title} ({Release Year}) [imdbid-{ImdbId}] [{Edition Tags}]", film) == [
        "Dune (2021)"
    ]
    assert fill("{Movie Title} [{Edition Tags}]", {**film, "édition": "Extended"}) == [
        "Dune [Extended]"
    ]


@pytest.mark.parametrize(
    "token", ["{Movie Certification}", "{MediaInfo VideoCodec}", "{season:000x}"]
)
def test_an_unsupported_sonarr_token_is_reported_by_name(token):
    assert template_error(f"{{Movie Title}} {token}") == f"Unknown token: {token}"


def test_the_jellyfin_defaults_are_unchanged_by_the_other_tokens():
    assert template_error(DEFAULTS["film"]) == template_error(DEFAULTS["series"]) == ""
    assert (
        example(DEFAULTS["film"], "film")
        == "Dune (2021) [tmdbid-438631] / Dune (2021) [tmdbid-438631].mkv"
    )


def test_an_empty_token_leaves_no_dangling_separator():
    untitled = {**SAMPLE_EPISODE, "titre_épisode": "", "qualité_complète": ""}
    assert fill(SONARR_EPISODE, untitled)[2] == "Severance - S01E03"
    no_quality = {**SAMPLE_EPISODE, "qualité_complète": ""}
    assert fill(SONARR_EPISODE, no_quality)[2] == "Severance - S01E03 - Who Is Alive"
    no_title = {**SAMPLE_EPISODE, "titre_épisode": ""}
    assert fill(SONARR_EPISODE, no_title)[2] == "Severance - S01E03 - WEBDL-1080p Proper"


ANIME = (
    "{Series TitleYear} - S{season:00}E{episode:00} - {absolute:000} - "
    "{Episode CleanTitle} {Quality Full}"
)


def test_sonarr_anime_format_with_and_without_an_absolute_number():
    assert template_error(ANIME) == ""
    facts = {**SAMPLE_EPISODE, "absolu": "7"}
    assert fill(ANIME, facts) == [
        "Severance (2022) - S01E03 - 007 - Who Is Alive WEBDL-1080p Proper"
    ]
    assert fill(ANIME, {**facts, "absolu": ""}) == [
        "Severance (2022) - S01E03 - Who Is Alive WEBDL-1080p Proper"
    ]
    assert fill("{absolute:0}-{Series Title}", facts) == ["7-Severance"]
