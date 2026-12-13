"""Adopt pending downloads and roll back an import (#258, ADR-0036), at the web API seam.

The fake Radarr of test_arr_import answers GETs only; the torrents are the fake client's. The
completion watcher (Auto) is fed by hand and its queue is captured: nothing is ranged for
real and nothing reaches a real client, Radarr or tracker."""

# ruff: noqa: F811
from __future__ import annotations

from pathlib import Path

from tests.test_arr_import import (  # noqa: F401
    DUNE,
    FURIOSA,
    HASH,
    MICKEY,
    SIZE,
    owner,
    radarr,
    records,
    run,
)
from tests.test_follows import world  # noqa: F401
from torrentlinker.domain import Torrent

PENDING = "d" * 40
FILE = "Furiosa.2024.1080p.WEB-GRP.mkv"


def queue(w, *, movie=2, hash_=PENDING, progress=0.5):
    """Furiosa is downloading in Radarr's category folder, as the client sees it."""
    w.client.by_hash[hash_] = Torrent(
        hash_, "Furiosa.2024.1080p.WEB-GRP", Path("/downloads/radarr"), files={FILE: SIZE},
        progress=progress, state="downloading", category="radarr",
    )  # fmt: skip
    w.radarr.resources["queue"].append(
        {"id": 7, "movieId": movie, "title": "Furiosa", "protocol": "torrent",
         "downloadId": hash_.upper(), "downloadClient": "qBittorrent"}
    )  # fmt: skip


def take_over(w):
    w.radarr.allow_write = True
    done = run(w, confirm_disable_clients=True)
    assert done["status"] == "taken_over"
    return done


def rollback(w, run_id):
    answer = w.browser.post(f"/api/arr/radarr/import/{run_id}/rollback")
    assert answer.status_code == 200, answer.text
    return answer.json()


def follows(w):
    return {f["tmdb"]: f for f in w.browser.get("/api/follows").json()["follows"]}


# -- Adoption --------------------------------------------------------------------------------


def test_the_preview_lists_the_downloads_import_would_adopt(radarr):
    queue(radarr)
    radarr.radarr.resources["queue"].append(
        {"id": 8, "title": "Old usenet", "protocol": "usenet", "downloadId": "NZB1"}
    )
    shown = radarr.browser.post("/api/arr/radarr/preview").json()
    pending = {a["title"]: a for a in shown["adoption"]}
    assert pending["Furiosa"]["follow"] is True and pending["Furiosa"]["range"] is True
    assert pending["Furiosa"]["folder"] == str(radarr.films / "radarr")
    assert pending["Old usenet"]["follow"] is False and pending["Old usenet"]["range"] is False
    assert pending["Old usenet"]["reason"] == "usenet_missing"  # no Usenet client holds it


def other_torrent(w):
    """The Owner's own finished download, in the very same folder."""
    w.client.by_hash["e" * 40] = Torrent(
        "e" * 40, "Some.Other.2020.1080p-GRP", Path("/downloads/radarr"),
        files={"Some.Other.2020.1080p-GRP.mkv": SIZE}, progress=1.0, state="uploading",
    )  # fmt: skip


def test_a_pending_torrent_completes_after_the_takeover_and_lands_in_its_library(radarr):
    queue(radarr)
    other_torrent(radarr)
    waiting = run(radarr)
    [adopted] = waiting["adopted"]
    assert adopted["title"] == "Furiosa" and adopted["follow"] is True and adopted["range"] is True
    assert adopted["folder"] == str(radarr.films / "radarr") and adopted["reason"] == "adopted"
    assert radarr.storage.board()["roles"] == {}  # no folder got a role
    assert follows(radarr)[FURIOSA]["state"] == "sent"  # already downloading: not searched again
    ranged: list[list[dict]] = []
    radarr.app.state.auto_tidy.enqueue = lambda label, actor, rows: ranged.append(rows)
    clock = radarr.clock_now
    radarr.client.by_hash[PENDING] = local_done(radarr)  # it completes before the takeover
    clock[0] += 120
    radarr.importer.watch()
    assert ranged == []  # Radarr still owns it
    take_over(radarr)
    assert owner(radarr) is None
    clock[0] += 120
    radarr.importer.watch()
    [[row]] = ranged  # that torrent only, not the other one in the same folder
    assert row["top"] == str(radarr.films / "radarr" / FILE)
    assert row["keep"] == str(radarr.films)  # the title's library, as Radarr would have chosen
    clock[0] += 120
    radarr.importer.watch()
    assert len(ranged) == 1  # once per torrent


def local_done(w):
    return Torrent(
        PENDING, "Furiosa.2024.1080p.WEB-GRP", Path("/downloads/radarr"), files={FILE: SIZE},
        progress=1.0, state="uploading", category="radarr",
    )  # fmt: skip


def test_an_adopted_title_without_a_monitored_follow_is_not_ranged(radarr):
    queue(radarr, movie=3)  # Mickey 17 is not monitored: no follow
    [adopted] = run(radarr)["adopted"]
    assert adopted["follow"] is False and adopted["range"] is False
    assert adopted["reason"] == "no_follow" and MICKEY not in follows(radarr)


def test_adoption_is_not_repeated_by_a_second_run(radarr):
    queue(radarr)
    first = run(radarr)
    again = run(radarr)
    assert again["run_id"] != first["run_id"] and again["adopted"] == first["adopted"]
    assert len(radarr.follows.db.execute("SELECT * FROM arr_adoption").fetchall()) == 1


# -- Rollback --------------------------------------------------------------------------------


def test_rollback_before_the_takeover_removes_everything_the_run_stamped(radarr):
    queue(radarr)
    result = run(radarr)
    gone = rollback(radarr, result["run_id"])
    assert gone["taken_over"] is False and gone["kept"] == []
    assert {u["switch"] for u in gone["unticked"]} >= {"follows.auto", "link_into_library"}
    assert radarr.storage.link_into_library() is False  # ticked during the run: unticked
    assert {(r["kind"], r["title"]) for r in gone["removed"]} >= {
        ("movie", "Dune"),
        ("movie", "Furiosa"),
        ("never_propose", "Anatomie d'une chute"),
        ("adoption", "Furiosa"),
    }
    assert records(radarr) == [] and follows(radarr) == {}
    assert not radarr.importer.never_proposed("915935")


def test_rollback_after_the_takeover_removes_unchanged_records_and_lists_the_changed(radarr):
    before = radarr.follows.settings()
    queue(radarr)
    result = run(radarr)
    take_over(radarr)
    radarr.follows.update(follows(radarr)[FURIOSA]["id"], {"delay": 90})  # the Owner edits one
    gone = rollback(radarr, result["run_id"])
    assert gone["taken_over"] is True
    removed = {(r["kind"], r["title"]) for r in gone["removed"]}
    assert ("movie", "Dune") in removed and ("movie", "Furiosa") not in removed
    assert [(k["kind"], k["title"], k["reason"]) for k in gone["kept"]] == [
        ("movie", "Furiosa", "changed_since"),
        ("profile", "Radarr · HD", "used_by_kept_follow"),  # its follow still names it
    ]
    assert set(follows(radarr)) == {FURIOSA} and follows(radarr)[FURIOSA]["delay"] == 90
    assert [r["source_id"] for r in records(radarr)] == ["2"]
    # The switches Import ticked are unticked; the files and the Owner's other settings stay.
    after = radarr.follows.settings()
    assert after["auto"] == before["auto"] and after["daily_gb"] == before["daily_gb"]
    assert {u["switch"] for u in gone["unticked"]} >= {"follows.auto", "link_into_library"}
    assert radarr.storage.link_into_library() is False
    assert radarr.setup.settings.release_score.get("trust_names") in (None, False)
    assert radarr.setup.settings.cross_seed.on_completion is False
    assert radarr.storage.unpack_on_completion() is False
    assert Path(radarr.films / "Dune (2024)" / "Dune.mkv").exists()  # files stay


def test_a_switch_the_owner_changed_since_is_kept_and_listed(radarr):
    result = run(radarr)
    take_over(radarr)
    radarr.follows.set_settings({"daily_gb": 5})
    gone = rollback(radarr, result["run_id"])
    assert radarr.follows.settings()["daily_gb"] == 5
    assert {"kind": "switch", "title": "follows.daily_gb", "reason": "changed_since"} in [
        {k: v for k, v in item.items() if k in ("kind", "title", "reason")} for item in gone["kept"]
    ]


def test_rollback_writes_nothing_to_the_source(radarr):
    queue(radarr)
    result = run(radarr)
    take_over(radarr)
    writes, seen = list(radarr.radarr.writes), len(radarr.radarr.requests)
    rollback(radarr, result["run_id"])
    assert radarr.radarr.writes == writes and len(radarr.radarr.requests) == seen
    radarr.radarr.up = False  # the old app is gone: the rollback needs no answer from it
    rollback(radarr, result["run_id"])
    assert radarr.radarr.unexpected == []


def test_rolling_back_twice_is_harmless(radarr):
    queue(radarr)
    result = run(radarr)
    take_over(radarr)
    first = rollback(radarr, result["run_id"])
    state = (records(radarr), follows(radarr), radarr.follows.settings())
    second = rollback(radarr, result["run_id"])
    assert second["removed"] == first["removed"] and second["kept"] == first["kept"]
    assert second["unticked"] == first["unticked"]
    assert (records(radarr), follows(radarr), radarr.follows.settings()) == state
    status = radarr.browser.get(f"/api/arr/radarr/import/{result['run_id']}").json()
    assert status["status"] == "rolled_back" and status["rollback"]["removed"] == first["removed"]


def test_a_follow_the_owner_made_before_the_import_survives_the_rollback(radarr):
    mine = radarr.browser.post("/api/follows", json={"tmdb": FURIOSA}).json()
    result = run(radarr)
    rollback(radarr, result["run_id"])
    assert set(follows(radarr)) == {FURIOSA} and follows(radarr)[FURIOSA]["id"] == mine["id"]
    assert records(radarr) == []


def test_an_unknown_run_cannot_be_rolled_back(radarr):
    assert radarr.browser.post("/api/arr/radarr/import/nope/rollback").status_code == 400
    assert HASH and DUNE  # silence unused imports of shared constants


def test_the_run_status_carries_the_translated_profiles(radarr):
    result = run(radarr)
    assert [p["name"] for p in result["profiles"]] == ["HD"]
    assert result["profiles"][0]["release_score"]["name"] == "Radarr · HD"
    status = radarr.browser.get(f"/api/arr/radarr/import/{result['run_id']}").json()
    assert status["profiles"] == result["profiles"]


def test_adopted_entries_carry_the_film_the_release_and_the_progress(radarr):
    queue(radarr)
    radarr.radarr.resources["queue"][0]["title"] = "Furiosa.2024.1080p.WEB-GRP"
    radarr.radarr.resources["queue"].append(
        {"id": 9, "movieId": 1, "title": "Dune.2024.NZB", "protocol": "usenet",
         "downloadId": "NZB9", "size": 200, "sizeleft": 50}
    )  # fmt: skip
    shown = {
        a["release"]: a for a in radarr.browser.post("/api/arr/radarr/preview").json()["adoption"]
    }
    assert shown["Furiosa.2024.1080p.WEB-GRP"]["film"] == "Furiosa"
    assert shown["Furiosa.2024.1080p.WEB-GRP"]["progress"] == 50
    assert shown["Dune.2024.NZB"]["film"] == "Dune" and shown["Dune.2024.NZB"]["progress"] == 75
    [entry] = [a for a in run(radarr)["adopted"] if a["film"] == "Furiosa"]
    assert entry["release"] == "Furiosa.2024.1080p.WEB-GRP" and entry["progress"] == 50


def test_a_kept_follow_names_the_facts_that_changed(radarr):
    result = run(radarr)
    take_over(radarr)
    radarr.follows.update(follows(radarr)[FURIOSA]["id"], {"delay": 90})
    gone = rollback(radarr, result["run_id"])
    [kept] = [k for k in gone["kept"] if k["kind"] == "movie"]
    assert kept["fields"] == ["delay"]


def test_a_follow_deleted_then_made_again_is_kept_as_recreated(radarr):
    result = run(radarr)
    take_over(radarr)
    radarr.follows.remove(follows(radarr)[FURIOSA]["id"])
    radarr.browser.post("/api/follows", json={"tmdb": FURIOSA})
    gone = rollback(radarr, result["run_id"])
    [kept] = [k for k in gone["kept"] if k["kind"] == "movie"]
    assert kept["title"] == "Furiosa" and kept["fields"] == ["recreated"]
