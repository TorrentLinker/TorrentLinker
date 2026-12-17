"""Requests and Wishes, the Member's side: ask for a tracker film, wish for one, follow them.

A Member never downloads: "Demander" makes a Request an Approver answers (#134). The caps
are checked at sending; a reached cap refuses with its reason and the next reset (409).
"""

from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from torrentlinker.accounts import OWNER_ACTOR, PICKING, Actor, Permission
from torrentlinker.member_requests import CapReached, FilmAsk, Release, Requests
from torrentlinker.request_approval import RequestApproval
from torrentlinker.request_catalogue import catalogue_card, compare_release, reservations
from torrentlinker.web.permissions import Audience, needs

NOT_FOUND = "This Request no longer exists."


class TrackerRequest(BaseModel):
    film: str = Field(pattern=r"^[a-z]+-[0-9a-f]{1,16}$")


class SeriesRequest(BaseModel):
    series: str = Field(pattern=r"^(tv|title|release)-[0-9a-f]{1,40}$")
    seasons: list[int] = Field(max_length=100)
    follow: bool = False


class Follow(BaseModel):
    series: str = Field(pattern=r"^(tv|title|release)-[0-9a-f]{1,40}$")
    on: bool
    auto: bool = False  # download on its own once the Approver approves the follow (#280)
    episodes: bool = False


class TitleAsk(BaseModel):
    tmdb_id: str = Field(pattern=r"^[0-9]{1,9}$")
    type: str = Field(pattern=r"^(movie|tv)$")
    seasons: list[int] = Field(default_factory=list, max_length=100)


class Wish(BaseModel):
    title: str = Field(max_length=200)
    year: str = Field(default="", max_length=4)
    note: str = Field(default="", max_length=500)


class Answer(BaseModel):
    covered_request_ids: list[str] | None = Field(default=None, max_length=500)
    client_id: str = Field(default="", max_length=128)
    destination: str = Field(default="", max_length=4096)
    infohash: str = Field(default="", pattern="^([0-9a-fA-F]{40})?$")
    note: str = Field(default="", max_length=500)


class AskSend(BaseModel):
    id: str = Field(max_length=64)
    infohash: str = Field(default="", pattern="^([0-9a-fA-F]{40})?$")
    covered_request_ids: list[str] | None = Field(default=None, max_length=500)


class AskFollow(BaseModel):
    mode: str = Field(pattern="^(seasons|episodes)$")
    seasons: list[int] = Field(
        default_factory=list, max_length=100
    )  # the waiting seasons it covers


class AskAnswer(BaseModel):
    """What the Approver decided for one ask: only the checked rows are sent."""

    ask: list[str] = Field(min_length=1, max_length=100)  # every pending row of the ask
    sends: list[AskSend] = Field(default_factory=list, max_length=100)
    follow: AskFollow | None = None
    leftover: str = Field(default="keep", pattern="^(keep|refuse)$")
    leftover_ids: list[str] = Field(default_factory=list, max_length=100)
    client_id: str = Field(default="", max_length=128)
    destination: str = Field(default="", max_length=4096)
    note: str = Field(default="", max_length=500)


def request_routes(app: FastAPI, requests: Requests, media, household_asks) -> None:
    approval = RequestApproval(media)
    app.state.request_approval = approval
    approval.follows = lambda: app.state.agent_service.feed_control.follows
    from torrentlinker.title_requests import TitleRequests

    titles = app.state.title_requests = TitleRequests(requests, media)

    def actor(request: Request) -> Actor:
        return request.state.actor

    def refused(error: CapReached) -> JSONResponse:
        return JSONResponse(
            {"detail": str(error), "cap": error.cap, "reset": error.reset}, status_code=409
        )

    def mine(account: str) -> dict:
        approval.refresh(requests)
        rows = requests.mine(account)
        for row in rows:  # a Member never sees a release's name, size or source (ADR-0022)
            for hidden in ("infohash", "release", "chosen_size", "quoted"):
                row.pop(hidden, None)
        return {
            "requests": rows,
            "quota": requests.quota(account),
            # Household Asks wait here too: a Viewer's ask the holder has not yet opened is new.
            "household": household_asks.household(account),
            "unread": sum(1 for r in rows if r["unread"]) + household_asks.unseen(account),
            "following": app.state.series_follows.following(account),
        }

    @app.get("/api/requests")
    @needs(Audience.ACCOUNT_HOLDER)
    def listing(request: Request) -> dict:
        return mine(actor(request).account)

    @app.post("/api/requests/seen")
    @needs(Audience.ACCOUNT_HOLDER)
    def seen(request: Request) -> dict:
        requests.seen(actor(request).account)
        household_asks.seen(actor(request).account)
        return mine(actor(request).account)

    @app.post("/api/requests")
    @needs(Permission.REQUEST)
    def ask(body: TrackerRequest, request: Request):
        """A Request for a Tracker Film the Member sees; the Approver chooses the release."""
        try:
            return app.state.member_workspace.ask(actor(request), body.film)
        except KeyError:
            raise HTTPException(404, "This film is not on the tracker.") from None
        except CapReached as error:
            return refused(error)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/api/requests/titles")
    @needs(Permission.REQUEST)
    def title_search(request: Request, q: str = "", type: str = "movie") -> dict:
        """TMDb's films or series for a text, for a Member to ask for (ADR-0033)."""
        try:
            return {"titles": titles.search(actor(request), q, type)}
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except Exception as error:  # noqa: BLE001 - TMDb not answering
            raise HTTPException(502, "TMDb does not answer.") from error

    @app.get("/api/requests/poster")
    @needs(Permission.REQUEST)
    def title_poster(path: str) -> FileResponse:
        try:
            image = app.state.agent_service.feed_control.follows.poster(path)
        except (OSError, ValueError):
            image = None
        if image is None:
            raise HTTPException(404, "Poster unavailable.")
        return FileResponse(image, headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/requests/title")
    @needs(Permission.REQUEST)
    def ask_title(body: TitleAsk, request: Request):
        """A Request for any TMDb film, or chosen seasons of any TMDb series, whatever the
        Catalogues hold. The Approver finds the release on any Indexer."""
        try:
            return {"requests": titles.ask(actor(request), body.tmdb_id, body.type, body.seasons)}
        except PermissionError as error:
            raise HTTPException(403, str(error)) from error
        except KeyError:
            raise HTTPException(404, "TMDb does not know this title.") from None
        except CapReached as error:
            return refused(error)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/requests/series")
    @needs(Permission.REQUEST)
    def ask_series(body: SeriesRequest, request: Request):
        """A Request for chosen seasons of a Tracker Series: one per season, shared with the
        Members asking for the same season and charged as a film is (ADR-0030). The Member
        never names a release, and never asks for an episode."""
        from torrentlinker import tracker_series_view as view

        found, client = actor(request), approval.client_id
        try:
            panel = view.detail(media, client, body.series, found)
        except KeyError:
            raise HTTPException(404, "This series is not on the tracker.") from None
        if not found.holds(
            Permission.ANIME if panel["series_kind"] == "anime" else Permission.SERIES
        ):
            raise HTTPException(403, "This is not allowed for your account.")
        asked = view.quote(media, client, body.series, body.seasons, found)
        if not asked["seasons"]:
            if not body.follow:
                raise HTTPException(409, "None of these seasons can be asked for.")
            app.state.series_follows.follow(found.account, body.series)
            return {"requests": []}
        from collections import Counter

        entry = next(e for e in media.series_index() if e["id"] == body.series)
        packs = view.preselect(
            entry, asked["seasons"], media.series_score(client), media.series_order(client),
            len(panel["seasons"]), quote_only=True,
        )["per_season"]  # fmt: skip
        shares = Counter(pack["infohash"] for pack in packs.values() if pack)
        ask_id = uuid4().hex  # the season rows of this ask are one card for the Approver
        whole = {s["n"] for s in panel["seasons"]} <= set(body.seasons)
        made, failed = [], ""
        for n in asked["seasons"]:
            pack = packs[n]
            if not pack:
                continue
            size = -(-pack["size"] // shares[pack["infohash"]])
            try:
                made.append(
                    requests.ask_film(
                        found.account,
                        FilmAsk(f"{body.series}:{n}", f"{panel['title']} · saison {n}",
                                str(panel["year"]), size, ask_id,
                                "series" if whole else "seasons", body.follow),
                    )
                )  # fmt: skip
            except CapReached as error:
                if not made:
                    return refused(error)
                failed = str(error)
                break
            except ValueError as error:  # already asked for this season
                failed = str(error)
        if not made:
            raise HTTPException(409, failed)
        if body.follow:
            app.state.series_follows.follow(found.account, body.series)
        return {"requests": made}

    @app.post("/api/requests/series/follow")
    @needs(Permission.REQUEST)
    def follow_series(body: Follow, request: Request) -> dict:
        """Suivre la série, or stop following it: nothing downloads, a pending Request waits."""
        account = actor(request).account
        follows = app.state.series_follows
        if body.on:
            from torrentlinker import tracker_series_view as view

            try:
                view.detail(media, approval.client_id, body.series, actor(request))
            except KeyError:
                raise HTTPException(404, "This series is not on the tracker.") from None
            if body.auto:
                # Replaces the pending Request a new season pack would make: the follow itself
                # downloads, once approved. Only a series TMDb identifies can be followed so.
                if not body.series.startswith("tv-") or not actor(request).holds(Permission.SERIES):
                    raise HTTPException(409, "This series cannot be followed automatically.")
                try:
                    app.state.member_follows.follow(
                        account, body.series[3:], episodes=body.episodes
                    )
                except KeyError:
                    raise HTTPException(404, "TMDb does not know this series.") from None
                except ValueError as error:
                    raise HTTPException(409, str(error)) from error
                return {"following": follows.following(account)}
            follows.follow(account, body.series)
        else:
            follows.unfollow(account, body.series)
        return {"following": follows.following(account)}

    # Household Asks (decision 24): a Viewer asks its account holder, who answers.

    def viewer_of(request: Request) -> Actor:
        found = actor(request)
        if not found.viewer or found.viewer == PICKING:
            raise HTTPException(403, "Only a profile on a Shared Screen asks its account holder.")
        return found

    @app.get("/api/household-asks")
    @needs(Audience.SIGNED_IN)
    def viewer_asks(request: Request) -> dict:
        found = viewer_of(request)
        return {**household_asks.mine(found.account, found.viewer), "can_ask": found.asks}

    @app.post("/api/household-asks")
    @needs(Audience.SIGNED_IN)
    def viewer_ask(body: TrackerRequest, request: Request):
        found = viewer_of(request)
        if not found.asks or not media.sees_tracker(found):
            raise HTTPException(403, "The account holder has not allowed this profile to ask.")
        client = approval.client_id
        try:
            film = media.tracker_film_detail(client, media.setup(client), found, body.film)
            return household_asks.ask(
                found.account,
                found.viewer,
                found.screen,
                FilmAsk(body.film, film["title"], film["year"], int(film["quote"])),
            )
        except KeyError:
            raise HTTPException(404, "This film is not on the tracker.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/household-asks/{identifier}/cancel")
    @needs(Audience.SIGNED_IN)
    def viewer_cancel(identifier: str, request: Request) -> dict:
        found = viewer_of(request)
        try:
            return household_asks.cancel(found.account, found.viewer, identifier)
        except KeyError:
            raise HTTPException(404, "This ask no longer exists.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/household-asks/{identifier}/accept")
    @needs(Audience.ACCOUNT_HOLDER)
    def holder_accept(identifier: str, request: Request):
        found = actor(request)
        if not found.holds(Permission.REQUEST):
            raise HTTPException(403, "Your account cannot make Requests.")
        try:
            return household_asks.accept(found.account, identifier)
        except KeyError:
            raise HTTPException(404, "This ask no longer exists.") from None
        except CapReached as error:
            return refused(error)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/household-asks/{identifier}/refuse")
    @needs(Audience.ACCOUNT_HOLDER)
    def holder_refuse(identifier: str, body: Answer, request: Request) -> dict:
        try:
            return household_asks.refuse(actor(request).account, identifier, body.note)
        except KeyError:
            raise HTTPException(404, "This ask no longer exists.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/wishes")
    @needs(Permission.WISH)
    def wish(body: Wish, request: Request):
        try:
            return requests.wish(actor(request).account, body.title, body.year, body.note)
        except CapReached as error:
            return refused(error)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/api/requests/{identifier}/cancel")
    @needs(Permission.REQUEST, Permission.WISH)
    def cancel(identifier: str, request: Request) -> dict:
        try:
            return requests.cancel(actor(request).account, identifier)
        except KeyError:
            raise HTTPException(404, NOT_FOUND) from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    def target(value: str) -> str:
        client = value or approval.client_id
        try:
            media.setup(client)
        except (ValueError, KeyError) as error:
            raise HTTPException(400, "Unknown or disabled Torrent Client.") from error
        return client

    def annotate_asks(rows: list[dict], client: str) -> None:
        """What Demandes needs of a season row: its ask, the ask's scope, and for a season with
        no pack whether it is airing, not aired, impossible or has nothing (`series_airing`)."""
        from collections import defaultdict

        from torrentlinker import series_airing as airing
        from torrentlinker import tracker_series_view as view

        def series_of(row: dict) -> str | None:
            found = view.split_key(row["film"])
            return found[0] if found else None

        keys = airing.ask_keys(rows, series_of)
        index = {e["id"]: e for e in media.series_index()}
        by_series: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            row["ask_id"] = keys.get(row["id"], "")
            row["follow_requested"] = bool(row.pop("follow_asked", False))
            if (series := series_of(row)) is not None:
                by_series[series].append(row)
        for series, group in by_series.items():
            entry = index.get(series)
            if entry is None:
                continue
            known = airing.known_seasons(entry["releases"])
            asked: dict[str, set[int]] = defaultdict(set)
            season_of = {r["id"]: view.split_key(r["film"]) for r in group}
            for row in group:
                asked[row["ask_id"]].add(season_of[row["id"]][1])  # type: ignore[index]
            pending = {
                r["id"]: season_of[r["id"]][1]  # type: ignore[index]
                for r in group
                if r["state"] == "pending"
            }
            states = airing.entry_states(media, client, entry, set(pending.values()))
            for row in group:
                row["scope"] = row["scope"] or airing.infer_scope(asked[row["ask_id"]], known)
                row["tmdb"] = str(entry["tmdb"] or "")
                if row["id"] in pending:
                    state = states[pending[row["id"]]]
                    if state["kind"] != "pack":
                        row["airing"] = state["kind"]
                    if state["episodes"]:
                        row["episodes"] = state["episodes"]

    @app.get("/api/requests/review")
    @needs(Permission.APPROVE)
    def review(client_id: str = "") -> dict:
        approval.refresh(requests)
        rows = requests.review()
        client = target(client_id)
        profile = media.setup(client).settings.zen
        for row in rows:
            row["score"] = None
            row["releases"] = []
            from torrentlinker import tracker_series_view as view

            if view.split_key(row["film"]):
                pending = [
                    p[1]
                    for r in rows
                    if r["state"] == "pending"
                    and (p := view.split_key(r["film"]))
                    and p[0] == view.split_key(row["film"])[0]  # type: ignore[index]
                ]
                found = view.approver_choices(
                    media, client, row["film"], pending, media.series_score(client),
                    media.series_order(client),
                )  # fmt: skip
                if found:
                    found["catalogue"] = catalogue_card(found["catalogue"], client)
                    for release in found["releases"]:
                        release["covered_request_ids"] = [
                            r["id"]
                            for r in rows
                            if r["state"] == "pending"
                            and (key := view.split_key(r["film"]))
                            and key[0] == found["series_id"]
                            and key[1] in release["covers"]
                        ]
                    row.update(
                        found, below_threshold=False, in_library=False, film_id=found["series_id"]
                    )
                elif row["state"] == "pending":
                    # A series no Catalogue holds: the releases come from every Indexer.
                    pending_seasons = [
                        p
                        for r in rows
                        if r["state"] == "pending"
                        and (k := view.split_key(r["film"]))
                        and k[0] == view.split_key(row["film"])[0]  # type: ignore[index]
                        for p in (k[1],)
                    ]
                    live = approval.live_choices(row, client, pending_seasons)
                    if live:
                        series_id = view.split_key(row["film"])[0]  # type: ignore[index]
                        for release in live["releases"]:
                            release["covered_request_ids"] = [
                                r["id"]
                                for r in rows
                                if r["state"] == "pending"
                                and (k := view.split_key(r["film"]))
                                and k[0] == series_id
                                and k[1] in release["covers"]
                            ]
                        row.update(live, below_threshold=False, in_library=False)
            elif row["film"]:
                # The film's grouped releases, the pre-selected first: the Approver chooses.
                try:
                    film = media.tracker_film_detail(
                        client, media.setup(client), OWNER_ACTOR, row["film"]
                    )
                except KeyError:
                    film = None
                if film:
                    row["catalogue"] = catalogue_card(film, client)
                    row["releases"] = film["releases"]
                    row["preselected"] = film["tracker"]["hash"]
                    row["below_threshold"] = film["below_threshold"]
                    row["in_library"] = film["in_library"]
                    row["film_id"] = film["id"]
                if row["state"] == "pending":
                    # Every other Indexer, searched live: one list, the best score pre-selected.
                    have = {r["hash"] for r in row["releases"]}
                    extra = [
                        r for r in approval.live_releases(row, client) if r["hash"] not in have
                    ]
                    if extra:
                        row["releases"] = [*row["releases"], *extra]
                        row["preselected"] = approval.preselect(row["releases"], client)
                    if not film:
                        row.setdefault("below_threshold", False)
                        row.setdefault("in_library", False)
            if row["infohash"]:
                try:
                    entry = media.tracker_entry(client, row["infohash"])
                    row["score"] = media._score(
                        media.agent.setup.settings.release_score,
                        row["release"],
                        row["chosen_size"] or row["size"],
                        entry.get("facts") or {},
                    ).get("score")
                    if not any(r["hash"] == row["infohash"] for r in row["releases"]):
                        row["releases"].append({**entry["release"], "score": row["score"]})
                except ValueError:
                    pass
            row["artwork_url"] = (row.get("catalogue") or {}).get("artwork_url", "")
            row["releases"] = [compare_release(r, profile) for r in row["releases"]]
        annotate_asks(rows, client)
        from torrentlinker.download_queue import entries

        queued = [
            {
                "hash": e.candidate.infohash,
                "key": e.key,
                "size": e.candidate.size,
                "tracker": e.candidate.tracker or "c411",
                "status": e.status,
                "download_factor": e.download_factor,
            }
            for e in entries(media.setup(client).store)
            if e.status == "queued"
        ]
        reserved = reservations(rows)
        margin = approval.margin(sum(r["size"] for r in reserved if r["tracker"] == "c411"), client)
        downloading = {r["hash"] for r in margin.get("transfers", []) if r["client_id"] == client}
        margin["pending"] = sum(
            r["size"] for r in reserved if r["tracker"] == "c411" and r["hash"] not in downloading
        )
        margin["reservations"] = reserved
        return {
            "requests": rows,
            "queue": queued,
            "members": requests.review_members(),
            "margin": margin,
        }

    @app.get("/api/requests/releases")
    @needs(Permission.APPROVE)
    def releases(q: str = "", client_id: str = "") -> dict:
        return {"releases": approval.choices(q[:200], target(client_id))}

    @app.get("/api/requests/releases/{infohash}/description")
    @needs(Permission.APPROVE)
    def description(infohash: str) -> dict:
        """A release's torrent description as plain text, for the Approver to read before
        choosing it. A Member never gets one."""
        import html
        import re

        from torrentlinker.torrent_details import parse_details

        if not re.fullmatch(r"[0-9a-fA-F]{40}", infohash):
            raise HTTPException(404, "Unknown release.")
        try:
            raw = media.setup(approval.client_id).indexer().torrent_json(infohash.lower())
            text = html.unescape(re.sub(r"<[^>]+>", " ", parse_details(raw).description))
        except Exception:
            return {"text": "", "unavailable": True}  # the Indexer not answering
        return {"text": re.sub(r"\s+", " ", text).strip()[:4000], "unavailable": False}

    def answer(identifier: str, body: Answer, request: Request, action: str) -> dict:
        try:
            from torrentlinker import tracker_series_view as view

            old = requests.get(identifier)
            saved_client, saved_dest = requests.send_target(identifier)
            if action == "retry" and (
                body.client_id
                and saved_client
                and body.client_id != saved_client
                or body.destination
                and saved_dest
                and body.destination != saved_dest
                or body.infohash
                and body.infohash.lower() != old["infohash"]
            ):
                raise ValueError("Retry this send with its original release and destination.")
            client = target(saved_client or body.client_id)
            destination = saved_dest or body.destination
            infohash = body.infohash.lower()
            covered = ()
            live = None
            if action == "accept" and (series := view.split_key(old["film"])):
                siblings = {
                    r["id"]: key[1]
                    for r in requests.review()
                    if r["state"] == "pending"
                    and (key := view.split_key(r["film"]))
                    and key[0] == series[0]
                }
                found = view.approver_choices(
                    media,
                    client,
                    old["film"],
                    list(siblings.values()),
                    media.series_score(client),
                    media.series_order(client),
                ) or approval.live_choices(old, client, list(siblings.values()))
                if not found:
                    raise ValueError("This series has no release on any Indexer yet.")
                infohash = infohash or found["preselected"]
                choice = next((r for r in found["releases"] if r["hash"] == infohash), None)
                if not choice:
                    raise ValueError("Choose a pack covering the requested season.")
                live = choice if choice.get("source") == "search" else None
                covered = tuple(
                    key for key, season in siblings.items() if season in choice["covers"]
                )
                if body.covered_request_ids is not None and set(body.covered_request_ids) != set(
                    covered
                ):
                    raise ValueError("The covered seasons changed. Review the release again.")
            elif action == "accept" and old["film"] and (not old["infohash"] or infohash):
                try:
                    film = media.tracker_film_detail(
                        client, media.setup(client), OWNER_ACTOR, old["film"]
                    )
                except KeyError:
                    film = None  # a TMDb title no Catalogue holds
                held = {r["hash"] for r in (film or {}).get("releases", [])}
                if film and not infohash:
                    infohash = film["tracker"]["hash"]
                if infohash not in held:
                    live = approval.live_release(old, infohash, client) if infohash else None
                    if live is None and not infohash:
                        every = approval.live_releases(old, client)
                        live = next(
                            (r for r in every if r["hash"] == approval.preselect(every, client)),
                            None,
                        )
                        infohash = live["hash"] if live else ""
                    if live is None:
                        try:  # a Catalogue release the Approver found by searching (a Wish)
                            approval.release(infohash, client)
                        except ValueError:
                            raise ValueError("Choose a release of the requested film.") from None
            release: Release | None
            if live is not None:
                release = Release(
                    live["hash"],
                    live["name"],
                    int(live["size"]),
                    old["title"].split(" · saison")[0],
                    old["year"],
                )
            else:
                release = (
                    approval.release(infohash, client) if infohash and action == "accept" else None
                )
            received = False
            if action != "refuse":
                destination, received = approval.placement(
                    app.state.request_storage,
                    old,
                    client,
                    infohash or old["infohash"],
                    destination,
                    retry=action == "retry",
                    live=live,
                )
            row = requests.answer(
                identifier,
                actor(request).account,
                release=release,
                covered_ids=covered,
                client_id=client,
                destination=destination,
                note=body.note,
                retry=action == "retry",
                refuse=action == "refuse",
            )
        except KeyError:
            raise HTTPException(404, NOT_FOUND) from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        if action != "refuse":
            try:
                if not received and live is not None:
                    approval.send_live(live, client, destination)
                elif not received:
                    approval.send(row["infohash"], client, destination)
            except Exception:
                # Provider errors can contain URLs, credentials or local paths. Keep those
                # out of the Request seen by a Member, including the shared timeline.
                requests.move_group(
                    identifier, "send_failed", "", "Sending failed. Check the client and retry."
                )
            else:
                requests.move_group(identifier, "sent", "")
        return requests.get(identifier)

    @app.post("/api/requests/{identifier}/accept")
    @needs(Permission.APPROVE)
    def accept(identifier: str, body: Answer, request: Request) -> dict:
        return answer(identifier, body, request, "accept")

    @app.post("/api/requests/asks/answer")
    @needs(Permission.APPROVE)
    def answer_ask(body: AskAnswer, request: Request) -> dict:
        """Send the checked rows of one ask, optionally follow the series, and refuse or keep
        the rows not sent. Rows outside `sends` are never touched except as `leftover_ids` says."""
        from torrentlinker import tracker_series_view as view

        wanted = set(body.ask)
        rows = {}
        for identifier in wanted:
            try:
                rows[identifier] = requests.get(identifier)
            except KeyError:
                raise HTTPException(404, NOT_FOUND) from None
            if rows[identifier]["state"] != "pending":
                raise HTTPException(409, "This ask changed. Refresh the review.")
        outside = [s.id for s in body.sends if s.id not in wanted]
        outside += [i for i in body.leftover_ids if i not in wanted]
        if outside:
            raise HTTPException(409, "These requests are not part of this ask.")
        if not body.sends and not body.follow:
            raise HTTPException(409, "Nothing to send.")
        keys = {i: view.split_key(r["film"]) for i, r in rows.items()}
        series = {k[0] for k in keys.values() if k}
        if len(series) > 1:
            raise HTTPException(409, "An ask names one series.")
        follow_id = ""
        account = next(
            (
                row["account"]
                for row in requests.db.execute(
                    "SELECT account FROM requests WHERE id=?", (body.ask[0],)
                )
            ),
            "",
        )
        if body.follow and not series:
            raise HTTPException(409, "Only a series can be followed.")
        if body.follow and body.follow.mode == "episodes":
            tmdb = next(iter(series))[3:] if next(iter(series)).startswith("tv-") else ""
            if not tmdb:
                raise HTTPException(
                    409, "TMDb does not identify this series: follow its complete seasons."
                )
            try:  # before anything is sent: a refused follow must not leave a half-done ask
                made = app.state.member_follows.follow(
                    account, tmdb, episodes=True, seasons=sorted(set(body.follow.seasons)) or None
                )
            except KeyError:
                raise HTTPException(404, "TMDb does not know this series.") from None
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            follow_id = made["id"]
        sent = []
        for send in body.sends:
            done = answer(
                send.id,
                Answer(
                    covered_request_ids=send.covered_request_ids, client_id=body.client_id,
                    destination=body.destination, infohash=send.infohash, note=body.note,
                ),
                request,
                "accept",
            )  # fmt: skip
            sent.append(done)
            if done["state"] == "send_failed":
                break
        who = actor(request).account
        if body.follow:
            if follow_id:
                try:
                    app.state.member_follows.approve(follow_id, who, body.note)
                except (KeyError, ValueError) as error:
                    raise HTTPException(409, str(error)) from error
            else:
                app.state.series_follows.follow(account, next(iter(series)))
            for identifier, key in keys.items():  # the follow covers these seasons now
                if (
                    key
                    and key[1] in body.follow.seasons
                    and requests.get(identifier)["state"] == "pending"
                ):
                    requests.move(identifier, "cancelled", who, "Covered by the series follow.")
        if body.leftover == "refuse":
            for identifier in body.leftover_ids:
                if requests.get(identifier)["state"] == "pending":
                    answer(identifier, Answer(note=body.note), request, "refuse")
        return {"requests": sent, "follow": follow_id}

    @app.post("/api/requests/{identifier}/resolve")
    @needs(Permission.APPROVE)
    def resolve(identifier: str, body: Answer, request: Request) -> dict:
        return answer(identifier, body, request, "accept")

    @app.post("/api/requests/{identifier}/retry")
    @needs(Permission.APPROVE)
    def retry(identifier: str, body: Answer, request: Request) -> dict:
        return answer(identifier, body, request, "retry")

    @app.post("/api/requests/{identifier}/refuse")
    @needs(Permission.APPROVE)
    def refuse(identifier: str, body: Answer, request: Request) -> dict:
        return answer(identifier, body, request, "refuse")

    @app.get("/api/requests/artwork/{infohash}")
    @needs(Permission.APPROVE)
    def artwork(infohash: str, client_id: str = "") -> FileResponse:
        import re

        client = target(client_id)
        try:
            if re.fullmatch(r"(film-|tseries-)[a-z]+-[a-f0-9]{1,40}", infohash):
                path = media.artwork_variant(client, infohash, "grid")
            elif re.fullmatch(r"[a-f0-9]{40}", infohash):
                path = media.tracker_artwork(client, infohash)
            else:
                path = None
        except (KeyError, ValueError, OSError):
            path = None
        if path is None or not path.is_file():
            raise HTTPException(404, "Artwork unavailable.")
        return FileResponse(path)
