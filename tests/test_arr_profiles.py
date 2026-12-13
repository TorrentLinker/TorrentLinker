"""Radarr's quality profiles and custom formats become ReleaseScore profiles and follow rules
(#257, ADR-0036). The translation is pure, shown in the dry run, written by the import, and
applied by a follow. Nothing here reaches a real Radarr, client or tracker."""

from __future__ import annotations

import pytest

from tests.test_arr_import import FURIOSA, Radarr, radarr, run  # noqa: F401
from tests.test_follows import DUNE, NAME, a_fresher, item, listed, world  # noqa: F401
from torrentlinker.arr_profiles import translate

GB = 1024**3


def quality(identifier, name, resolution, source="webdl", allowed=True):
    return {
        "quality": {"id": identifier, "name": name, "source": source, "resolution": resolution},
        "items": [],
        "allowed": allowed,
    }


def profile(**changes):
    return {
        "id": 1,
        "name": "HD-1080p",
        "upgradeAllowed": True,
        "cutoff": 7,
        "minFormatScore": 0,
        "items": [
            quality(1, "SDTV", 480, "tv", allowed=False),
            quality(4, "HDTV-720p", 720, "tv"),
            quality(5, "WEBDL-720p", 720),
            quality(7, "Bluray-1080p", 1080, "bluray"),
            quality(3, "WEBDL-2160p", 2160, allowed=False),
        ],
        "formatItems": [],
        **changes,
    }


def spec(kind, value=None, **more):
    fields = [{"name": "value", "value": value}] if value is not None else []
    fields += [{"name": k, "value": v} for k, v in more.items()]
    return {
        "name": kind,
        "implementation": kind,
        "negate": False,
        "required": False,
        "fields": fields,
    }


def format_(identifier, name, *specs):
    return {"id": identifier, "name": name, "specifications": list(specs)}


def translated(profiles, formats=()):
    return translate(profiles, list(formats))[0]


def test_allowed_1080p_and_720p_with_cutoff_1080p_are_required_preferring_1080p():
    found = translated([profile()])
    assert found["name"] == "HD-1080p"
    assert found["release_score"]["name"] == "Radarr · HD-1080p"
    assert found["release_score"]["profile"]["res"] == "1080"
    assert found["rules"]["required"] == {"quality": ["1080p", "720p"]}
    assert found["rules"]["preferred"] == {"quality": ["1080p", "720p"]}
    assert found["upgrade_allowed"] is True and found["upgrade_to"] == "1080p"


def test_a_cutoff_below_the_best_allowed_quality_is_preferred_first_and_is_the_target():
    found = translated([profile(cutoff=4)])
    assert found["rules"]["preferred"] == {"quality": ["720p", "1080p"]}
    assert found["upgrade_to"] == "720p"


def test_a_profile_that_does_not_upgrade_has_no_upgrade_target():
    found = translated([profile(upgradeAllowed=False)])
    assert found["upgrade_to"] == ""


def test_a_regex_custom_format_is_listed_as_dropped_with_its_name_and_reason():
    formats = [format_(1, "x265 title", spec("ReleaseTitleSpecification", "x265"))]
    found = translated([profile(formatItems=[{"format": 1, "name": "x265 title", "score": 50}])],
                       formats)  # fmt: skip
    dropped = found["custom_formats"]["dropped"]
    assert [d["name"] for d in dropped] == ["x265 title"] and dropped[0]["reason"]
    assert found["custom_formats"]["translated"] == []


def test_custom_formats_on_resolution_source_language_group_and_size_translate():
    formats = [
        format_(1, "2160p", spec("ResolutionSpecification", 2160)),
        format_(2, "Remux", spec("SourceSpecification", 9)),
        format_(3, "French", spec("LanguageSpecification", 2)),
        format_(4, "Good group", spec("ReleaseGroupSpecification", "^FRATERNiTY$")),
        format_(5, "Huge", spec("SizeSpecification", min=40, max=0)),
        format_(6, "CAM", spec("SourceSpecification", 1)),
    ]
    items = [
        {"format": 1, "name": "2160p", "score": -100},
        {"format": 2, "name": "Remux", "score": 20},
        {"format": 3, "name": "French", "score": 10},
        {"format": 4, "name": "Good group", "score": 5},
        {"format": 5, "name": "Huge", "score": -10},
        {"format": 6, "name": "CAM", "score": -1000},
    ]
    found = translated([profile(formatItems=items)], formats)
    rules = found["rules"]
    assert rules["excluded"] == {"quality": ["2160p", "CAM"]}
    assert rules["preferred"] == {
        "quality": ["1080p", "720p", "BluRay"],
        "audio": ["fr"],
        "group": ["FRATERNiTY"],
    }
    assert rules["max_size"] == 40 * GB
    assert found["custom_formats"]["dropped"] == []
    assert len(found["custom_formats"]["translated"]) == 6


def test_a_format_that_mixes_a_translatable_and_a_regex_spec_is_dropped_whole():
    formats = [
        format_(1, "Mixed", spec("ResolutionSpecification", 2160), spec("TitleSpecification", "x")),
        format_(2, "Negated", {**spec("SourceSpecification", 9), "negate": True}),
        format_(3, "Pattern group", spec("ReleaseGroupSpecification", "^(A|B)-.*$")),
        format_(4, "Flag", spec("IndexerFlagSpecification", 1)),
    ]  # fmt: skip
    items = [{"format": i, "name": f"f{i}", "score": 10} for i in (1, 2, 3, 4)]
    found = translated([profile(formatItems=items)], formats)
    assert [d["name"] for d in found["custom_formats"]["dropped"]] == [
        "Mixed", "Negated", "Pattern group", "Flag",
    ]  # fmt: skip
    assert found["custom_formats"]["translated"] == []


def test_a_minimum_format_score_requires_a_translated_language_format_that_reaches_it():
    formats = [format_(3, "French", spec("LanguageSpecification", 2))]
    items = [{"format": 3, "name": "French", "score": 10}]
    found = translated([profile(minFormatScore=10, formatItems=items)], formats)
    assert found["rules"]["required"]["audio"] == ["fr"]
    plain = translated([profile(minFormatScore=50, formatItems=items)], formats)
    assert "audio" not in plain["rules"]["required"] and plain["notes"]


def test_the_dry_run_shows_the_translation_before_import(radarr):  # noqa: F811
    fake = radarr.radarr
    fake.resources["qualityprofile"] = [
        profile(id=1, name="HD", formatItems=[{"format": 9, "name": "Regex", "score": 5}])
    ]
    fake.resources["customformat"] = [format_(9, "Regex", spec("ReleaseTitleSpecification", "x"))]
    seen = radarr.browser.post("/api/arr/radarr/preview")
    assert seen.status_code == 200, seen.text
    shown = seen.json()["profiles"]
    assert [p["name"] for p in shown] == ["HD"]
    assert shown[0]["rules"]["required"] == {"quality": ["1080p", "720p"]}
    assert shown[0]["custom_formats"]["dropped"][0]["name"] == "Regex"
    assert fake.writes == []
    with radarr.follows.lock:  # nothing was imported yet
        assert radarr.follows.db.execute("SELECT count(*) FROM arr_record").fetchone()[0] == 0
    assert "Radarr · HD" not in radarr.setup.settings.release_score.get("profiles", {})


def test_import_writes_the_profile_and_the_follow_rules_and_rerunning_updates_in_place(radarr):  # noqa: F811
    fake = radarr.radarr
    fake.resources["qualityprofile"] = [profile(id=1, name="HD")]
    fake.resources["customformat"] = []
    run(radarr)
    stored = radarr.setup.settings.release_score["profiles"]
    assert stored["Radarr · HD"]["res"] == "1080"
    made = listed(radarr, FURIOSA)
    assert made["profile"] == "Radarr · HD"
    assert made["rules"]["required"] == {"quality": ["1080p", "720p"]}
    assert made["upgrade"] is True and made["upgrade_to"] == "1080p"
    assert listed(radarr, DUNE)["rules"] == made["rules"]
    # Radarr changes the profile: the same follow and profile are updated, nothing is added.
    fake.resources["qualityprofile"] = [profile(id=1, name="HD", cutoff=4)]
    run(radarr)
    again = radarr.setup.settings.release_score["profiles"]
    assert [n for n in again if n.startswith("Radarr")] == ["Radarr · HD"]
    refreshed = listed(radarr, FURIOSA)
    assert refreshed["id"] == made["id"] and refreshed["upgrade_to"] == "720p"
    assert refreshed["rules"]["preferred"] == {"quality": ["720p", "1080p"]}
    assert len(radarr.browser.get("/api/follows").json()["follows"]) == 2


def test_a_follow_with_required_1080p_and_720p_never_picks_2160p_or_480p(world):  # noqa: F811
    world.setup.settings.release_score = {
        **world.setup.settings.release_score,
        "trust_names": True,
    }
    rules = {
        "required": {"quality": ["1080p", "720p"]},
        "preferred": {"quality": ["1080p", "720p"]},
    }
    made = world.browser.post("/api/follows", json={"tmdb": DUNE, "rules": rules}).json()
    assert made["rules"]["required"] == {"quality": ["1080p", "720p"]}
    big = NAME.replace("1080p", "2160p")
    small = NAME.replace("1080p", "480p")
    a_fresher(
        world,
        item(big, "b" * 40, world.indexers.url(), tmdb=DUNE, size=40 * GB),
        item(small, "c" * 40, world.indexers.url(), tmdb=DUNE, size=1 * GB),
    )
    world.follows.tick()
    assert listed(world)["found"] is None
    a_fresher(
        world,
        item(big, "b" * 40, world.indexers.url(), tmdb=DUNE, size=40 * GB),
        item(NAME.replace("1080p", "720p"), "d" * 40, world.indexers.url(), tmdb=DUNE),
        item(small, "c" * 40, world.indexers.url(), tmdb=DUNE, size=1 * GB),
    )
    world.clock.advance(7 * 3600)
    world.follows.tick()
    assert listed(world)["found"]["hash"] == "d" * 40


def test_follow_rules_are_validated(world):  # noqa: F811
    bad = world.browser.post("/api/follows", json={"tmdb": DUNE, "rules": {"bogus": 1}})
    assert bad.status_code == 400


@pytest.mark.parametrize("cutoff", [999])
def test_an_unknown_cutoff_leaves_no_upgrade_target(cutoff):
    found = translated([profile(cutoff=cutoff)])
    assert found["upgrade_to"] == ""
    assert found["rules"]["required"] == {"quality": ["1080p", "720p"]}


def test_a_dropped_format_has_its_reason_in_french():
    found = translated(
        [
            profile(
                formatItems=[
                    {"format": 1, "score": 10},
                    {"format": 2, "score": 10},
                    {"format": 9, "score": 10},
                ]
            )
        ],
        [
            format_(1, "Dual", spec("ReleaseTitleSpecification", "dual")),
            format_(2, "Freeleech", spec("IndexerFlagSpecification", 1)),
        ],
    )
    reasons = {d["name"]: d["reason_fr"] for d in found["custom_formats"]["dropped"]}
    assert reasons["Dual"] == "Expression régulière sur le titre : non reprise"
    assert reasons["Freeleech"] == "Drapeau d’indexeur : non repris"
    assert "introuvable" in reasons["9"]
