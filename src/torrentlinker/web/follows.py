"""Owner-authenticated endpoints of the Owner's film follows (#245). A route without a
declaration is the Owner's alone (web/permissions.py)."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse


def follow_routes(app: FastAPI, service):
    follows = service.feed_control.follows

    def query(request: Request) -> dict[str, str]:
        return dict(request.query_params)

    @app.get("/api/follows")
    def listing():
        return follows.listing()

    @app.post("/api/follows")
    def create(body: dict):
        return follows.create(body)

    @app.get("/api/follows/settings")
    def settings():
        return follows.settings()

    @app.put("/api/follows/settings")
    def set_settings(body: dict):
        return follows.set_settings(body)

    @app.get("/api/follows/tmdb-search")
    def tmdb_search(request: Request):
        return follows.request(["tmdb-search"], {}, "GET", query(request))

    @app.get("/api/follows/music-search")
    def music_names(request: Request):
        return follows.request(["music-search"], {}, "GET", query(request))

    @app.get("/api/follows/book-search")
    def book_names(request: Request):
        return follows.request(["book-search"], {}, "GET", query(request))

    @app.get("/api/follows/poster")
    def poster(path: str):
        try:
            found = follows.poster(path)
        except (OSError, ValueError) as error:
            raise HTTPException(404, "Poster unavailable.") from error
        if found is None:
            raise HTTPException(404, "Poster unavailable.")
        return FileResponse(found, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/follows/series")
    def series_listing():
        return follows.series.listing()

    @app.post("/api/follows/series")
    def series_create(body: dict):
        return follows.series.create(body)

    @app.patch("/api/follows/series/{identifier}")
    def series_update(identifier: str, body: dict):
        return follows.series.update(identifier, body)

    @app.delete("/api/follows/series/{identifier}")
    def series_delete(identifier: str):
        follows.series.remove(identifier)
        return {"deleted": identifier}

    @app.post("/api/follows/series/{identifier}/validate")
    def series_validate(identifier: str, body: dict):
        return follows.series.validate(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/series/{identifier}/ignore")
    def series_ignore(identifier: str, body: dict):
        return follows.series.ignore(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/series/{identifier}/search")
    def series_search(identifier: str):
        return follows.series.search_now(identifier)

    @app.get("/api/follows/music")
    def music_listing():
        return follows.music.listing()

    @app.post("/api/follows/music")
    def music_create(body: dict):
        return follows.music.create(body)

    @app.patch("/api/follows/music/{identifier}")
    def music_update(identifier: str, body: dict):
        return follows.music.update(identifier, body)

    @app.delete("/api/follows/music/{identifier}")
    def music_delete(identifier: str):
        follows.music.remove(identifier)
        return {"deleted": identifier}

    @app.post("/api/follows/music/{identifier}/validate")
    def music_validate(identifier: str, body: dict):
        return follows.music.validate(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/music/{identifier}/ignore")
    def music_ignore(identifier: str, body: dict):
        return follows.music.ignore(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/music/{identifier}/search")
    def music_search(identifier: str):
        return follows.music.search_now(identifier)

    @app.get("/api/follows/music/{identifier}/missing")
    def music_missing(identifier: str):
        return follows.music.missing(identifier)

    @app.post("/api/follows/music/{identifier}/want")
    def music_want(identifier: str, body: dict):
        groups = body.get("groups")
        if not isinstance(groups, list) or len(groups) > 1000:
            raise HTTPException(422, "Give the albums to follow.")
        return follows.music.want(identifier, groups, bool(body.get("on")))

    @app.get("/api/follows/books")
    def books_listing():
        return follows.books.listing()

    @app.post("/api/follows/books")
    def books_create(body: dict):
        return follows.books.create(body)

    @app.patch("/api/follows/books/{identifier}")
    def books_update(identifier: str, body: dict):
        return follows.books.update(identifier, body)

    @app.delete("/api/follows/books/{identifier}")
    def books_delete(identifier: str):
        follows.books.remove(identifier)
        return {"deleted": identifier}

    @app.post("/api/follows/books/{identifier}/validate")
    def books_validate(identifier: str, body: dict):
        return follows.books.validate(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/books/{identifier}/ignore")
    def books_ignore(identifier: str, body: dict):
        return follows.books.ignore(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/books/{identifier}/search")
    def books_search(identifier: str):
        return follows.books.search_now(identifier)

    @app.get("/api/follows/adult/enabled")
    def adult_enabled():
        return follows.adult.request(["enabled"], {}, "GET")

    @app.get("/api/follows/adult")
    def adult_listing():
        return follows.adult.listing()

    @app.post("/api/follows/adult")
    def adult_create(body: dict):
        return follows.adult.create(body)

    @app.patch("/api/follows/adult/{identifier}")
    def adult_update(identifier: str, body: dict):
        return follows.adult.update(identifier, body)

    @app.delete("/api/follows/adult/{identifier}")
    def adult_delete(identifier: str):
        follows.adult.remove(identifier)
        return {"deleted": identifier}

    @app.post("/api/follows/adult/{identifier}/validate")
    def adult_validate(identifier: str, body: dict):
        return follows.adult.validate(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/adult/{identifier}/ignore")
    def adult_ignore(identifier: str, body: dict):
        return follows.adult.ignore(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/adult/{identifier}/search")
    def adult_search(identifier: str):
        return follows.adult.search_now(identifier)

    @app.get("/api/follows/comics")
    def comics_listing():
        return follows.comics.listing()

    @app.post("/api/follows/comics")
    def comics_create(body: dict):
        return follows.comics.create(body)

    @app.patch("/api/follows/comics/{identifier}")
    def comics_update(identifier: str, body: dict):
        return follows.comics.update(identifier, body)

    @app.delete("/api/follows/comics/{identifier}")
    def comics_delete(identifier: str):
        follows.comics.remove(identifier)
        return {"deleted": identifier}

    @app.post("/api/follows/comics/{identifier}/validate")
    def comics_validate(identifier: str, body: dict):
        return follows.comics.validate(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/comics/{identifier}/ignore")
    def comics_ignore(identifier: str, body: dict):
        return follows.comics.ignore(identifier, str(body.get("target") or ""))

    @app.post("/api/follows/comics/{identifier}/search")
    def comics_search(identifier: str):
        return follows.comics.search_now(identifier)

    @app.patch("/api/follows/{identifier}")
    def update(identifier: str, body: dict):
        return follows.update(identifier, body)

    @app.delete("/api/follows/{identifier}")
    def delete(identifier: str):
        follows.remove(identifier)
        return {"deleted": identifier}

    @app.post("/api/follows/{identifier}/validate")
    def validate(identifier: str):
        return follows.validate(identifier)

    @app.post("/api/follows/{identifier}/ignore")
    def ignore(identifier: str):
        return follows.ignore(identifier)

    @app.post("/api/follows/{identifier}/search")
    def search(identifier: str):
        return follows.search_now(identifier)
