"""A small Catalogue for « Sur le tracker »: films c411 lists, series and albums. Nothing is asked
to a tracker, TMDb or an image host."""

import json

from torrentlinker.store import CatalogueRow

GB = 10**9


def film(media, tkey, title, original, year, genres, credits, releases, poster=""):
    """`releases`: (hash letter, name, size, seeders); `credits`: (cast, director, score)."""
    position = media.db.execute("SELECT count(*) FROM film_release").fetchone()[0]
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO film_c411 (tkey, title, original_title, year, overview, genres, runtime,"
            " poster) VALUES (?,?,?,?,?,?,100,?)",
            (tkey, title, original, year, "Synopsis.", json.dumps(genres), poster),
        )
        media.db.execute(
            "INSERT INTO catalogue_credits VALUES ('movie',?,'',?)",
            (
                tkey,
                json.dumps(
                    {"actors": credits[0], "director": credits[1], "audience_score": credits[2]}
                ),
            ),
        )
        for n, (letter, name, size, seeders) in enumerate(releases):
            media.db.execute(
                "INSERT INTO film_release (tracker, infohash, name, size, seeders, category,"
                " published, position, tkey, title, year) VALUES ('c411',?,?,?,?,2030,?,?,?,?,?)",
                (
                    letter * 40,
                    name,
                    size,
                    seeders,
                    1e9 + position + n,
                    position + n,
                    tkey,
                    title,
                    year,
                ),
            )
    media._films_stamp("films-sync:default")
    media._films_changed()


def show(media, tkey, title, year, genres, credits, letter, name, seeders):
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO series_c411 (tkey, title, original_title, year, overview, genres, poster)"
            " VALUES (?,?,'',?,'Synopsis.',?,'')",
            (tkey, title, year, json.dumps(genres)),
        )
        media.db.execute(
            "INSERT INTO catalogue_credits VALUES ('tv',?,'',?)",
            (tkey, json.dumps({"actors": credits[0], "audience_score": credits[1]})),
        )
        media.db.execute(
            "INSERT INTO series_release (tracker, infohash, name, size, seeders, category, kind,"
            " position, tkey, title, year, pack, seasons, season) VALUES"
            " ('c411',?,?,?,?,5030,'series',1,?,?,?,'season','[1]',1)",
            (letter * 40, name, 5 * GB, seeders, tkey, title, year),
        )
    media._series_stamp("series-sync:default")
    media._series_changed()


def album(store, letter, artist, title, year, kind, genres, quality, seeders, cover="", at=0):
    infohash = letter * 40
    name = f"{artist}.{title}.{year}.{quality}-TEAM".replace(" ", ".")
    row = CatalogueRow(infohash, name, GB // 4, seeders, 3010, "", "", 0, published_at=1e9 + at)
    store.save_catalogue(
        [row],
        metadata={
            infohash: {
                "music": {
                    "artist": artist, "title": title, "year": year, "type": kind, "genres": genres,
                },
                "quality": quality,
                "posterUrl": f"https://cdn-images.dzcdn.net/images/cover/{cover}/500x500.jpg"
                if cover else "",
            }
        },
    )  # fmt: skip


def own_track(media, item, artist, title, client="default"):
    body = {"kind": "music", "title": "Piste", "artist": artist, "album": title}
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_items (id, client, path, body) VALUES (?,?,?,?)",
            (item, client, f"/music/{item}.flac", json.dumps(body)),
        )


def seed(app):
    media, store = app.state.agent_service.media, app.state.agent_service.setup.store
    poster = "https://image.tmdb.org/t/p/w500/dune.jpg"
    film(
        media, "dune", "Dune", "Dune: Part One", "2021", ["Science-Fiction", "Drama"],
        ("Timothée Chalamet, Zendaya", "Denis Villeneuve", 7.8),
        [("a", "Dune.2021.MULTi.VFF.1080p.WEB-TEAM", 4 * GB, 30),
         ("b", "Dune.2021.VOSTFR.2160p.WEB-TEAM", 20 * GB, 5)],
        poster,
    )  # fmt: skip
    film(
        media, "dune part one", "Dune", "Dune: Part One", "2021", ["Science-Fiction"],
        ("Timothée Chalamet", "Denis Villeneuve", 7.8),
        [("c", "Dune.Part.One.2021.MULTi.VFQ.720p.WEB-TEAM", 2 * GB, 3)],
        poster,
    )  # fmt: skip
    film(
        media, "alien", "Alien", "Alien", "1979", ["Horreur"],
        ("Sigourney Weaver", "Ridley Scott", 8.2),
        [("d", "Alien.1979.VO.1080p.BluRay-TEAM", 8 * GB, 50)],
    )  # fmt: skip
    show(
        media, "prophecy", "Dune : Prophecy", "2024", ["Drame"], ("Emily Watson", 7.1),
        "e", "Dune.Prophecy.S01.MULTi.1080p.WEB-TEAM", 12,
    )  # fmt: skip
    cover = "c" * 32
    album(store, "1", "Groundation", "Hebron Gate", 2003, "album", ["Reggae"], "FLAC", 9, cover, 1)
    album(store, "2", "Groundation", "Hebron Gate", 2003, "album", ["Reggae"], "MP3 320", 20, at=2)
    album(store, "3", "Groundation", "Young Tree", 1999, "album", ["Reggae"], "MP3 320", 4, at=3)
    album(store, "4", "Daft Punk", "Alive 2007", 2007, "live", ["Electronic"], "FLAC", 40, at=4)
    own_track(media, "track1", "Groundation", "Young Tree")
    media.browse.refresh_albums()
    return media
