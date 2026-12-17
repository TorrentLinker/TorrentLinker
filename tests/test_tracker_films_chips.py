"""The Animés and OAV chips on the tracker films row."""

from types import SimpleNamespace

from torrentlinker.tracker_films import TrackerFilms


def film(title, genres, language, *names):
    return {
        "title": title,
        "genres": genres,
        "original_language": language,
        "keys": set(),
        "releases": [{"name": name, "hash": name.lower()} for name in names],
    }


FILMS = [
    film("Akira", ["Animation", "Science-fiction"], "ja", "Akira.1988.MULTi.1080p"),
    film("Gunbuster", ["Animation"], "ja", "Gunbuster.OAV.1.1988.MULTi.1080p"),
    film("Shrek", ["Animation", "Comédie"], "en", "Shrek.2001.MULTi.1080p"),
    film("Heat", ["Policier"], "en", "Heat.1995.MULTi.1080p"),
    film("Unknown", ["Animation"], None, "Unknown.OVA.2.1990.1080p"),
]


def row(*chips):
    shown = []

    class Index(SimpleNamespace):
        film_traits = staticmethod(TrackerFilms.film_traits)

    index = Index(
        _downloading_films=lambda client, setup: (set(), set()),
        _films_found=lambda client, **kw: [(f, False) for f in FILMS],
        _seen=lambda client, setup, actor, within, **query: shown.extend(
            f["title"] for f, _ in within
        ),
    )
    TrackerFilms.available_films(index, "c", None, None, **dict(chips))
    return shown


def test_a_film_is_anime_when_animation_and_japanese_and_oav_when_a_release_says_so():
    assert [TrackerFilms.film_traits(f) for f in FILMS] == [
        (True, False),
        (True, True),
        (False, False),  # Western animation stays out of Animés
        (False, False),
        (False, True),  # no TMDb language yet: not anime, but the release is an OVA
    ]


def test_the_chips_narrow_the_tracker_films():
    assert row() == ["Akira", "Gunbuster", "Shrek", "Heat", "Unknown"]
    assert row(("anime", True)) == ["Akira", "Gunbuster"]
    assert row(("oav", True)) == ["Gunbuster", "Unknown"]
    assert row(("anime", True), ("oav", True)) == ["Gunbuster"]
