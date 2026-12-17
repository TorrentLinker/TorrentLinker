"""The Tracker Series catalogue Médias shows: tabs, owned seasons, Age Rating, releases."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from torrentlinker import tracker_series_view as view
from torrentlinker.accounts import OWNER_ACTOR, Actor, Permission


def release(name, pack, seasons=(), season=0, episode=0, seeders=5, tracker="c411"):
    return {
        "infohash": name.lower(), "name": name, "size": 10**9, "seeders": seeders,
        "tracker": tracker, "pack": pack, "seasons": tuple(seasons), "season": season,
        "episode": episode, "kind": "series",
    }  # fmt: skip


def entry(identifier, title, releases, kind="series", rating="12", tmdb="1"):
    return {
        "id": identifier, "tmdb": tmdb, "c411": "", "coverage": {}, "title": title, "kind": kind,
        "releases": releases,
        "meta": {"year": "2020", "rating": rating, "genres": json.dumps(["Drame"]),
                 "overview": "Synopsis", "poster": "", "status": "Ended"},
    }  # fmt: skip


@pytest.fixture
def media():
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE media_items (id TEXT, client TEXT, path TEXT, body TEXT);
        CREATE TABLE series_season (tmdb TEXT, season INTEGER, name TEXT, episodes INTEGER);
        CREATE TABLE series_episode (tmdb TEXT, season INTEGER, episode INTEGER, title TEXT,
            overview TEXT);
        INSERT INTO series_season VALUES ('1', 1, 'S1', 2), ('1', 2, 'S2', 2), ('1', 3, 'S3', 2);
        INSERT INTO series_episode VALUES ('1', 3, 1, 'Un', 'o1'), ('1', 3, 2, 'Deux', 'o2'),
            ('1', 1, 1, 'A', 'a'), ('1', 1, 2, 'B', 'b'), ('1', 2, 1, 'C', 'c'),
            ('1', 2, 2, 'D', 'd');
        INSERT INTO media_items VALUES ('m1', 'c', '/lib/s1e1.mkv',
            '{"kind": "video", "series": "Show", "season": 1, "tmdb_id": "1"}');
        """
    )
    series = [
        entry(
            "a",
            "Show",
            [
                release("Show.S01.MULTi", "season", (1,)),
                release("Show.S03E01", "episode", (3,), 3, 1),
                release("Show.S03E02", "episode", (3,), 3, 2),
            ],
        ),
        entry("b", "Anime One", [release("Anime.S01", "season", (1,))], kind="anime", tmdb="2"),
        entry("c", "Unrated", [release("Unrated.S01", "season", (1,))], rating=None, tmdb="3"),
        entry("d", "Unknown", [release("Unknown.S01", "season", (1,))], tmdb=""),
    ]
    # Japanese animation, as TMDb describes it: Animation, original language Japanese.
    series[1]["meta"].update(genres=json.dumps(["Animation"]), original_language="ja")
    return SimpleNamespace(
        db=db, lock=threading.RLock(), reading=lambda: nullcontext(db), series_index=lambda: series
    )


def member(limit=None):
    return Actor("anna", frozenset({Permission.SERIES}), age_limit=limit)


def titles(cards):
    return [c["title"] for c in cards]


def test_the_series_list_holds_every_series_and_the_animes_chip_narrows_it(media):
    assert titles(view.catalogue(media, "c", OWNER_ACTOR)) == [
        "Show",
        "Anime One",
        "Unrated",
        "Unknown",
    ]
    assert titles(view.catalogue(media, "c", OWNER_ACTOR, anime=True)) == ["Anime One"]
    assert titles(view.catalogue(media, "c", OWNER_ACTOR, anime=False)) == [
        "Show",
        "Unrated",
        "Unknown",
    ]


def test_a_member_sees_identified_series_under_their_age_limit_and_not_the_fully_owned(media):
    assert titles(view.catalogue(media, "c", member())) == ["Show", "Unrated"]
    assert titles(view.catalogue(media, "c", member(1))) == []  # 12 and none: hidden
    assert titles(view.catalogue(media, "c", member(2))) == ["Show"]  # unrated: hidden
    for identifier, season in (("m2", 2), ("m3", 3)):
        body = json.dumps({"kind": "video", "series": "Show", "season": season})
        media.db.execute("INSERT INTO media_items VALUES (?, 'c', '/x', ?)", (identifier, body))
    assert "Show" not in titles(view.catalogue(media, "c", member()))  # all three owned
    owner = {c["title"]: c for c in view.catalogue(media, "c", OWNER_ACTOR)}
    assert owner["Show"]["in_library"] and owner["Show"]["owned_seasons"] == [1, 2, 3]


def test_the_panel_marks_owned_seasons_and_greys_a_season_with_episodes_only(media):
    panel = view.detail(media, "c", "a", member())
    one, two, three = panel["seasons"]
    assert one["owned"] and not one["askable"]  # in the Library
    assert two["state"] == "none" and not two["askable"]
    assert three["state"] == "episodes" and not three["askable"]  # a Member cannot ask for it
    assert [e["on_tracker"] for e in three["episodes"]] == [True, True]
    assert all("releases" not in s for s in panel["seasons"])  # never a release for a Member


def test_a_pack_can_be_asked_for_and_the_owner_sees_every_release(media):
    media.db.execute("DELETE FROM media_items")
    panel = view.detail(media, "c", "a", member())
    assert panel["seasons"][0]["state"] == "pack" and panel["seasons"][0]["askable"]
    owner = view.detail(media, "c", "a", OWNER_ACTOR)
    assert [r["name"] for r in owner["seasons"][2]["releases"]] == ["Show.S03E01", "Show.S03E02"]
    assert owner["seasons"][0]["releases"][0]["kind"] == "season"
    assert owner["tmdb"] == "1" and "tmdb" not in panel  # the Owner follows a series by it


def test_a_hidden_series_is_as_missing_as_an_unknown_one(media):
    with pytest.raises(KeyError):
        view.detail(media, "c", "d", member())  # unidentified
    with pytest.raises(KeyError):
        view.detail(media, "c", "nope", OWNER_ACTOR)


def test_the_landing_has_the_tracker_row_then_a_row_per_genre(media):
    landing = view.landing(view.catalogue(media, "c", member()))
    assert [r["key"] for r in landing["rows"]] == ["tracker", "genre"]
    assert landing["rows"][1]["title"] == "Drame"
    page = view.grid(view.catalogue(media, "c", member()), ["Drame"], "title", "unr", 0, 10)
    assert titles(page["rows"]) == ["Unrated"] and page["total"] == 1


def scored(points):
    return lambda r: {"score": points.get(r["infohash"], 0)}


def show(releases):
    return entry("a", "Show", releases)


def test_the_integrale_is_preselected_only_when_it_covers_scores_better_and_is_half_asked():
    packs = [release(f"p{n}", "season", (n,)) for n in (1, 2, 3, 4)]
    integ = release("big", "complete", (1, 2, 3, 4), seeders=1)
    entry_ = show([*packs, integ])
    scores = scored({"p1": 70, "p2": 70, "p3": 70, "p4": 70, "big": 90})
    # Two of four asked: half of it, covers, better: the Intégrale.
    found = view.preselect(entry_, [1, 2], scores, [])
    assert found["integrale"] and found["hashes"] == ["big"]
    # One of four is under half: the season pack, though the Intégrale scores better.
    one = view.preselect(entry_, [1], scores, [])
    assert not one["integrale"] and one["hashes"] == ["p1"]
    # It must also score better than the packs.
    worse = view.preselect(entry_, [1, 2], scored({"p1": 95, "p2": 95, "big": 90}), [])
    assert not worse["integrale"] and worse["hashes"] == ["p1", "p2"]


def test_ties_go_to_the_tracker_order_then_to_the_seeders():
    a = release("a", "season", (1,), seeders=5, tracker="other")
    b = release("b", "season", (1,), seeders=9, tracker="other")
    c = release("c", "season", (1,), seeders=1, tracker="c411")
    scores = scored({"a": 80, "b": 80, "c": 80})
    assert view.preselect(show([a, b, c]), [1], scores, ["c411", "other"])["hashes"] == ["c"]
    assert view.preselect(show([a, b]), [1], scores, ["c411", "other"])["hashes"] == ["b"]


def test_a_season_request_key_names_its_series_and_season():
    assert view.split_key("tv-95396:2") == ("tv-95396", 2)
    assert view.split_key("film-ab12") is None and view.split_key(None) is None


def test_partial_season_recommends_only_seeded_missing_episodes_and_keeps_the_pack(media):
    media.db.execute("UPDATE media_items SET body=json_set(body, '$.episode', 1)")
    show = media.series_index()[0]
    show["releases"].extend(
        [
            release("Show.S01E01", "episode", (1,), 1, 1),
            release("Show.S01E02", "episode", (1,), 1, 2),
            release("Show.S01E02.alt", "episode", (1,), 1, 2),
            release("Show.S01E03.dead", "episode", (1,), 1, 3, seeders=0),
        ]
    )
    owner = view.detail(media, "c", "a", OWNER_ACTOR)
    season = owner["seasons"][0]
    assert season["missing_episodes"] == [2] and owner["missing_episode_count"] == 1
    assert any(r["kind"] == "season" for r in season["releases"])
    cards = view.catalogue(media, "c", OWNER_ACTOR)
    assert view.landing(cards)["rows"][0]["rows"][0]["missing_episode_count"] == 1
    assert "missing_episodes" not in view.detail(media, "c", "a", member())["seasons"][0]
    media.db.execute(
        "UPDATE media_items SET body=json_set(body, '$.episode_numbers', json('[1,2]'))"
    )
    assert "missing_episodes" not in view.detail(media, "c", "a", OWNER_ACTOR)["seasons"][0]
    media.db.execute("UPDATE media_items SET body=json_remove(body, '$.episode_numbers')")
    media.db.execute("UPDATE media_items SET body=json_set(body, '$.episode', NULL)")
    assert "missing_episodes" not in view.detail(media, "c", "a", OWNER_ACTOR)["seasons"][0]


def test_unidentified_library_episode_needs_an_unambiguous_title_or_a_matching_year(media):
    show = media.series_index()[0]
    show["releases"].append(release("Show.S01E02", "episode", (1,), 1, 2))
    media.db.execute("UPDATE media_items SET body=json_set(body,'$.episode',1,'$.tmdb_id','')")
    assert view.detail(media, "c", "a", OWNER_ACTOR)["missing_episode_count"] == 1
    media.series_index().append(entry("remake", "Show", [], tmdb="99"))
    assert "missing_episode_count" not in view.detail(media, "c", "a", OWNER_ACTOR)
    media.db.execute("UPDATE media_items SET body=json_set(body,'$.tmdb_id','99','$.year','2020')")
    assert "missing_episode_count" not in view.detail(media, "c", "a", OWNER_ACTOR)


def test_pack_only_remains_available_for_a_known_incomplete_season(media):
    media.db.execute("UPDATE media_items SET body=json_set(body,'$.episode',1)")
    season = view.detail(media, "c", "a", OWNER_ACTOR)["seasons"][0]
    assert season["missing_episodes"] == [2]
    assert [r["kind"] for r in season["releases"]] == ["season"]


def simpsons_media(library_title="The Simpsons"):
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE media_items (id TEXT, client TEXT, path TEXT, body TEXT)")
    for season in (1, 2, 3):
        for episode in (1, 2):
            body = json.dumps(
                {"kind": "video", "series": library_title, "season": season, "episode": episode}
            )
            db.execute(
                "INSERT INTO media_items VALUES (?, 'c', '/x', ?)", (f"m{season}{episode}", body)
            )
    return SimpleNamespace(db=db, lock=threading.RLock(), reading=lambda: nullcontext(db))


def french_entry(title, original, year, releases=()):
    found = entry(title.lower(), title, list(releases), tmdb="")
    found["meta"].update(original_title=original, year=year)
    return found


def test_a_french_titled_entry_is_found_in_the_library_by_its_original_title():
    media = simpsons_media()
    library, _, _ = view._library_series(media, "c", False)
    simpsons = french_entry("Les Simpson", "The Simpsons", "1989")
    assert view._owned(simpsons, library) == {1, 2, 3}
    assert view._owned(french_entry("Les Dalton", "Lucky Luke", "1983"), library) == set()


def test_two_series_sharing_a_french_title_do_not_cross_match():
    media = simpsons_media("Springfield Stories")
    library, _, _ = view._library_series(media, "c", False)
    assert view._owned(french_entry("Les Simpson", "The Simpsons", "1989"), library) == set()


def test_missing_episodes_sees_the_episodes_owned_under_the_original_title():
    media = simpsons_media()
    _, episodes, _ = view._library_series(media, "c", True)
    simpsons = french_entry(
        "Les Simpson",
        "The Simpsons",
        "1989",
        [release("Simpsons.S01.MULTi", "season", (1,)), release("S", "season", (2,))],
    )
    seasons = {1: {"count": 3, "episodes": [1, 2, 3]}, 2: {"count": 2, "episodes": [1, 2]}}
    assert view.missing_episodes(simpsons, episodes, True, seasons) == {1: [3]}


def test_a_tracker_series_is_anime_by_the_librarys_rule_not_by_c411s_category():
    # c411 files The Simpsons in category 5070 (kind anime); the Library knows it is American.
    media = simpsons_media()
    media.db.execute("UPDATE media_items SET body=json_set(body, '$.anime', json('false'))")
    simpsons = french_entry("Les Simpson", "The Simpsons", "1989")
    simpsons["kind"] = "anime"
    simpsons["meta"]["genres"] = json.dumps(["Animation", "Comédie"])  # c411 has no country
    _, _, held = view._library_series(media, "c", False)
    assert view.entry_anime(simpsons, held) is False
    assert view.series_kind(simpsons, False) == "series"
    # The same Library item, called anime by c411's details, makes the tracker entry anime.
    media.db.execute("UPDATE media_items SET body=json_set(body, '$.anime', json('true'))")
    _, _, held = view._library_series(media, "c", False)
    assert view.entry_anime(simpsons, held) is True
    # A Library series with no c411 verdict (and not in an Anime folder) decides nothing.
    media.db.execute("UPDATE media_items SET body=json_remove(body, '$.anime')")
    _, _, held = view._library_series(media, "c", False)
    assert held == {} and view.entry_anime(simpsons, held) is True  # the category, as a fallback


def test_a_tracker_series_without_a_library_copy_uses_tmdb_then_c411_genres_then_the_category():
    def tracker(genres, language=None, tmdb="9", kind="anime"):
        found = entry("x", "X", [], kind=kind, tmdb=tmdb)
        found["meta"].update(genres=json.dumps(genres), original_language=language)
        return found

    assert view.entry_anime(tracker(["Animation"], "ja"), {}) is True
    assert view.entry_anime(tracker(["Animation"], "en"), {}) is False  # Western animation
    assert view.entry_anime(tracker(["Drame"], "ja"), {}) is False
    # c411 alone (no TMDb id, so no language): no Animation genre, no anime.
    assert view.entry_anime(tracker(["Drame"], tmdb=""), {}) is False
    # Nothing known but the category.
    assert view.entry_anime(tracker([], tmdb=""), {}) is True
    assert view.entry_anime(tracker([], tmdb="", kind="series"), {}) is False


def test_oav_chip_keeps_the_series_with_an_oav_release_and_the_permission_filters_anime(media):
    index = media.series_index()
    index[1]["releases"].append(release("Anime.OAV.2.MULTi", "episode", (0,), 0, 2))
    assert titles(view.catalogue(media, "c", OWNER_ACTOR, oav=True)) == ["Anime One"]
    assert titles(view.catalogue(media, "c", OWNER_ACTOR, oav=False)) == [
        "Show",
        "Unrated",
        "Unknown",
    ]
    anime_only = Actor("ani", frozenset({Permission.ANIME}))
    assert titles(view.catalogue(media, "c", anime_only)) == ["Anime One"]  # content filter
    assert "Anime One" not in titles(view.catalogue(media, "c", member()))
