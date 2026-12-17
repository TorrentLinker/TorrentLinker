"""Offline parity with the pinned MIT upstream engine, not a second Python formula."""

import json
from pathlib import Path

import pytest

from torrentlinker.release_score import PROFILES, judge

REFERENCE = json.loads((Path(__file__).parent / "fixtures/release_score/rapide.json").read_text())


@pytest.mark.parametrize("case", REFERENCE["cases"])
def test_rapide_matches_upstream(case):
    result = judge(case["facts"], PROFILES[case["profile"]], case["equipment"])
    assert result is not None
    for key, value in case["expected"].items():
        actual = result["video"]["note"] if key == "video" else result[key]
        assert actual == pytest.approx(value, abs=1e-10), key


def test_estimates_unknown_runtime_and_pack_counts():
    from torrentlinker.release_score.estimate import estimate
    from torrentlinker.release_score.service import score

    title = "Film.MULTI.VFF.1080p.x265.EAC3.5.1"
    listing = {"runtime": 120, "kind": "movie"}
    facts = estimate(title, 4_000_000_000, listing)
    assert facts and facts["estime"]
    assert facts["video"] == pytest.approx(4e9 * 8 / 7200 / 1e6 - 1.28)
    assert len(facts["pistes"]) == 2
    assert score(facts, {})["estimated"]
    assert estimate(title, 4_000_000_000, {}) is None
    assert estimate("Series.S01.10episodes.1080p", 4_000_000_000, {**listing, "kind": "tv"}) is None
    assert score(None, {})["score"] is None


NFO = """General
Format : Matroska
Duration : 2 h 0 min
File size : 4.0 GB
Video
Format : HEVC
Width : 1 920 pixels
Height : 1 080 pixels
Bit rate : 4 000 kb/s
Bit depth : 10 bits
Audio
Format : E-AC-3
Channel(s) : 6 channels
Bit rate : 640 kb/s
Language : French
"""


def test_measured_details_and_profile_fit_are_separate_from_score():
    from torrentlinker.release_score.mediainfo import parse
    from torrentlinker.release_score.preferences import Preferences
    from torrentlinker.release_score.service import details_score, mark_best, score

    measured = parse(NFO)
    assert measured and measured["video"] == 4 and measured["w"] == 1920
    assert measured["duree"] == 120 and not measured["estime"]
    result = details_score({"nfo": NFO}, {})
    assert result["score"] is not None and result["estimated"] is False
    assert result["color"] == "green"
    prefs = Preferences().model_dump(by_alias=True)
    prefs["profiles"][prefs["active"]]["plafond"] = 1
    prefs["profiles"][prefs["active"]]["cible"] = 1
    assert score(measured, prefs)["color"] == "red"
    rows = [{"release_score": result}, {"release_score": score(None, {})}]
    mark_best(rows)
    assert rows[0]["release_score"]["best"] and not rows[1]["release_score"]["best"]
    assert details_score(
        {"nfo": "unreadable"},
        {},
        title="Film.1080p.x265",
        size=4e9,
        listing={"runtime": 120, "kind": "movie"},
    )["estimated"]


def test_french_mediainfo_and_incomplete_facts():
    from torrentlinker.release_score.mediainfo import parse

    french = (
        NFO.replace("General", "Général")
        .replace("Video", "Vidéo")
        .replace("Duration", "Durée")
        .replace("Width", "Largeur")
        .replace("Height", "Hauteur")
        .replace("Bit rate", "Débit")
        .replace("Language : French", "Langue : Français")
    )
    assert parse(french)["pistes"][0]["langue"] == "vff"
    assert parse("Video\nFormat : HEVC") is None
    assert parse(NFO.replace("Bit rate : 4 000 kb/s", "Stream size : 3.6 GB"))["video"] == 4


def test_equipment_recommendation_and_validation():
    from pydantic import ValidationError

    from torrentlinker.release_score.preferences import Equipment, Preferences

    e = Equipment.model_validate({"def": "4k", "hdr": "oui", "son": "atmos", "priorite": "qualite"})
    assert e.recommendation()["res"] == "2160"
    assert e.recommendation()["audio"] == "sansperte"
    with pytest.raises(ValidationError):
        Equipment(taille=float("nan"))
    with pytest.raises(ValidationError):
        Preferences(profiles={})


def test_identical_nfo_does_not_share_document_size_or_duration():
    from torrentlinker.release_score.service import details_score

    first = details_score({"nfo": NFO}, {}, size=20_000_000_000)
    second = details_score({"nfo": NFO}, {})
    assert first["color"] == "red"
    assert second["gb_per_hour"] == 2
    assert second["color"] == "green"


def test_single_episodes_and_lossless_secondary_tracks():
    from torrentlinker.release_score import note_track
    from torrentlinker.release_score.estimate import estimate

    listing = {"runtime": 45, "kind": "tv"}
    assert estimate("Show.S01E01.1080p.x265", 2_000_000_000, listing) is not None
    assert estimate("Show.S01.1080p.x265", 2_000_000_000, listing) is None
    assert estimate("Show.S01E01-E02.1080p.x265", 2_000_000_000, listing) is None
    assert estimate("Show.S01E01E02.1080p.x265", 2_000_000_000, listing) is None
    facts = estimate(
        "Film.MULTI.VF2.1080p.x265.TrueHD.Atmos.7.1",
        10_000_000_000,
        {"runtime": 120, "kind": "movie"},
    )
    assert facts is not None
    first, second, third = facts["pistes"]
    assert first["format"] == "TrueHD Atmos"
    assert second["format"] == third["format"] == "E-AC-3"
    assert second["debit"] == third["debit"] == 768
    assert note_track(first) > note_track({**first, "format": "TrueHD"})


def test_facts_that_came_only_from_the_name_are_marked():
    from torrentlinker.release_score.estimate import estimate
    from torrentlinker.release_score.service import score

    listing = {"kind": "movie", "runtime": 100}
    named = score(estimate("Film.1080p.x265.MULTi", 4_000_000_000, listing), {})
    assert named["from_name"] == ["resolution", "codec", "hdr", "audio"]
    assert "release name" in named["name_note"] and "nom de la release" in named["name_note_fr"]
    tagged = {**listing, "tags": [("resolution", "1080p"), ("codec", "x265")]}
    partial = score(estimate("Film.1080p.x265", 4_000_000_000, tagged), {})
    assert partial["from_name"] == ["hdr", "audio"]


def test_switch_is_a_stored_preference_and_off_by_default():
    from torrentlinker.release_score.preferences import Preferences

    assert Preferences().trust_names is False
    assert Preferences(trust_names=True).model_dump()["trust_names"] is True


def _multi_keys(facts, setting="pref"):
    profile = {**PROFILES["HDLight 1080p"], "multi": setting}
    result = judge(facts, profile)
    assert result is not None
    return {c["key"]: c for c in result["criteria"]}.get("multi"), result


def _facts(*languages):
    return {
        "w": 1920,
        "h": 1080,
        "video": 4,
        "codec": "H.265",
        "duree": 120,
        "taille": 4_000_000_000,
        "pistes": [dict(format="E-AC-3", canaux=6, debit=640, langue=x) for x in languages],
    }


def test_multi_criterion_reads_mediainfo_tracks():
    assert _multi_keys(_facts("vff", "vo"))[0]["ok"]
    assert _multi_keys(_facts("vfq", "vo"))[0]["ok"]
    pref, result_pref = _multi_keys(_facts("vff"))
    requis, result_requis = _multi_keys(_facts("vff"), "requis")
    assert not pref["ok"] and pref["factor"] == 0.9 and not pref["unknown"]
    assert requis["factor"] == 0.7 and result_requis["value"] < result_pref["value"]
    assert not _multi_keys(_facts("vo", "vo"))[0]["ok"]
    unknown, _ = _multi_keys(_facts("?"))
    assert unknown["ok"] and unknown["unknown"]
    assert _multi_keys(_facts("vff", "?"))[0]["unknown"]
    assert _multi_keys(_facts("vff"), "indiff")[0] is None
    commentary = _facts("vff", "vo")
    commentary["pistes"][1]["role"] = "commentaire"
    assert not _multi_keys(commentary)[0]["ok"]


def test_multi_criterion_from_the_release_name():
    from torrentlinker.release_score.estimate import estimate

    listing = {"kind": "movie", "runtime": 100}

    def crit(name):
        facts = estimate(name, 4_000_000_000, listing)
        return _multi_keys(facts)[0]

    assert crit("Film.2020.MULTI.1080p.x265")["ok"]
    assert crit("Film.2020.MULTI.VF2.1080p.x265")["ok"]
    assert crit("Film.2020.VF2.1080p.x265")["ok"]
    assert not crit("Film.2020.FRENCH.1080p.x265")["ok"]
    assert crit("Film.2020.1080p.x265")["unknown"]


def test_a_french_film_in_its_own_language_is_not_asked_for_multi():
    from torrentlinker.release_score.estimate import estimate

    vof = estimate("Film.2024.VOF.1080p.WEB.x264", 4_000_000_000, {"kind": "movie", "runtime": 100})
    assert vof["vo"] == "fr"
    assert _multi_keys(vof)[0] is None and judge(vof, PROFILES["HDLight 1080p"]) is not None
    known = estimate(
        "Film.2024.TRUEFRENCH.1080p.WEB.x264",
        4_000_000_000,
        {"kind": "movie", "runtime": 100, "vo": "fr"},
    )
    profile = {**PROFILES["HDLight 1080p"], "multi": "requis"}
    assert "multi" not in {c["key"] for c in judge(known, profile, vo="fr")["criteria"]}


def test_profiles_without_multi_and_new_presets_load():
    from torrentlinker.release_score.preferences import Preferences, Profile

    old = {k: v for k, v in PROFILES["HDLight 1080p"].items() if k != "multi"}
    assert Profile(**old).multi == "indiff"
    saved = {
        "active": "HDLight 1080p",
        "profiles": {n: old for n in PROFILES if "MULTI" not in n},
    }
    prefs = Preferences.model_validate(saved)
    assert prefs.profiles["4K HDR cinéma MULTI"].multi == "requis"
    assert prefs.profiles["HDLight 1080p MULTI"].multi == "pref"
    assert prefs.profiles["1080p Haute qualité MULTI"].multi == "pref"
    assert {n: p["multi"] for n, p in PROFILES.items() if "MULTI" not in n} == {
        n: "indiff" for n in PROFILES if "MULTI" not in n
    }
    base = PROFILES["HDLight 1080p"]
    assert {k: v for k, v in PROFILES["HDLight 1080p MULTI"].items() if k != "multi"} == {
        k: v for k, v in base.items() if k != "multi"
    }
