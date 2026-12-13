"""#290: series follows pick Newznab releases (season packs, episodes) and send them to the first
enabled Usenet client under the follows' rules. Newznab Indexer and SABnzbd are fakes."""

# ruff: noqa: F811
from __future__ import annotations

from dataclasses import replace

import pytest

from tests.test_follows import KEY, limits, until, world  # noqa: F401
from tests.test_follows_series import SHOW, TVDB, follow_series, listed, shows, targets  # noqa: F401
from tests.test_irc_announce import announce_for, irc, listening  # noqa: F401
from tests.test_usenet_releases import (  # noqa: F401 - the fixtures
    NZB,
    nzb_item,
    sab,
    usenet_world,
)

PACK = "Severance.S03.MULTi.1080p.WEB-DL.H265-GRP"


def pack_item(name=PACK, size=6 * 1024**3, tmdb=SHOW, **kw):
    return nzb_item(
        name,
        url=f"https://nebula.example/file?h=nzb&amp;apikey={KEY}",
        tmdb=tmdb,
        size=size,
        category=5040,
        **kw,
    )


def offer(world, *items):
    """The Indexer lists these; TMDb counts four episodes in season 3, so a pack has a score."""
    world.indexers.items["nebula.example"] = list(items)
    media = world.service.media
    with media.lock, media.db:
        media.db.execute("INSERT OR IGNORE INTO series_season VALUES (?, 3, 'S3', 4)", (SHOW,))


def test_a_series_follow_proposes_a_newznab_pack_and_valider_sends_it_to_sabnzbd(
    usenet_world, shows
):
    world = shows
    offer(world, pack_item())
    follow_series(world)
    world.follows.tick()
    found = targets(world)["s3"]
    assert found["release"]["protocol"] == "usenet" and found["release"]["verified"] is True
    assert KEY not in str(found) and world.sab.added == []
    sent = world.browser.post(
        f"/api/follows/series/{listed(world)['id']}/validate", json={"target": "s3"}
    )
    assert sent.status_code == 200, sent.text
    ((name, upload, _),) = world.sab.added
    assert NZB in upload and name.startswith("Severance.S03")
    assert world.client.downloads == [] and world.browser.get("/api/queue").json() == []
    assert [s["name"] for s in listed(world)["sent"]] == [PACK]


def test_an_automatic_series_follow_sends_an_episode_nzb_by_itself(usenet_world, shows):
    world = shows
    limits(world, auto=True)
    offer(world, pack_item("Severance.S03E01.MULTi.1080p.WEB-DL.H265-GRP", size=int(1.5 * 1024**3)))
    follow_series(world, episodes=True)
    world.follows.tick()
    row = listed(world)
    assert [s["kind"] for s in row["sent"]] == ["episode"] and len(world.sab.added) == 1
    world.follows.tick()
    world.clock.advance(7 * 3600)
    world.follows.tick()
    assert len(world.sab.added) == 1  # never twice


def test_a_release_by_title_alone_is_never_a_series_release(usenet_world, shows):
    world = shows
    offer(world, pack_item(tmdb=None))
    follow_series(world)
    world.follows.tick()
    assert targets(world) == {}


def test_without_a_usenet_client_no_newznab_pack_is_proposed(usenet_world, shows):
    world = shows
    world.setup.settings.usenet_clients.clear()
    offer(world, pack_item())
    follow_series(world)
    world.follows.tick()
    assert targets(world) == {}


def test_a_series_nzb_obeys_the_daily_limits(usenet_world, shows):
    world = shows
    limits(world, auto=True, daily_torrents=0)
    offer(world, pack_item())
    follow_series(world)
    world.follows.tick()
    held = listed(world)
    assert held["note"] == "blocked" and "daily download budget" in held["detail"]
    assert world.sab.added == []
    limits(world, daily_torrents=5)
    world.follows.tick()
    assert len(world.sab.added) == 1


def test_with_retry_on_a_failed_series_nzb_is_replaced_by_the_next_release(usenet_world, shows):
    world = shows
    limits(world, auto=True)
    other = "Severance.S03.MULTi.1080p.WEB-DL.H265-OTHER"
    offer(world, pack_item(), pack_item(other))
    follow_series(world, retry=True)
    world.follows.tick()
    assert len(world.sab.added) == 1
    first = world.sab.added[0][0]
    world.sab.history = [
        {"nzo_id": "SABnzbd_nzo_abc", "name": first, "status": "Failed", "fail_message": "Aborted"}
    ]
    world.follows.tick()
    assert world.sab.deleted  # the failed job was taken out of the client
    world.clock.advance(7 * 3600)
    world.follows.tick()
    assert len(world.sab.added) == 2 and world.sab.added[1][0] != first


def test_with_retry_off_a_failed_series_nzb_waits_for_review(usenet_world, shows):
    world = shows
    limits(world, auto=True)
    offer(world, pack_item())
    follow_series(world, retry=False)
    world.follows.tick()
    world.sab.history = [
        {"nzo_id": "SABnzbd_nzo_abc", "name": PACK, "status": "Failed", "fail_message": "Aborted"}
    ]
    world.follows.tick()
    row = listed(world)
    assert row["note"] == "failed" and "Aborted" in row["detail"]
    assert len(world.sab.added) == 1 and world.sab.deleted == []


def test_a_delayed_series_nzb_retries_only_the_announcing_indexer(usenet_world, shows, listening):
    w = shows
    w.setup.settings.indexers.append(
        replace(
            w.setup.settings.indexers[-1], id="orion", name="Orion", url="https://orion.example/api"
        )
    )
    w.setup.secrets.update({"indexer-key-orion": KEY})
    w.indexers.items["orion.example"] = []
    w.indexers.movie_ids["orion.example"] = False
    offer(w)
    follow_series(w, episodes=True)
    w.follows.tick()
    assert targets(w) == {}
    other = len(w.indexers.searched("orion.example"))
    assert other > 0
    announce_for(w)
    name = "Severance.S03E01.MULTi.1080p.WEB-DL.H265-GRP"
    w.server.announce(f"New Torrent: {name} :: Size: 1.5 GB")
    until(lambda: w.irc.view("nebula")["status"]["matched"] == 1)
    offer(w, pack_item(name, size=int(1.5 * 1024**3)))
    w.clock.advance(31)
    w.service.feed_control.tick()
    assert [t["release"]["name"] for t in targets(w).values()] == [name]
    assert len(w.indexers.searched("orion.example")) == other


@pytest.mark.parametrize(("first", "accept_second"), [("S03E01", True), ("S03", False)])
def test_a_lost_reply_holds_the_episodes_the_first_nzb_would_cover(
    usenet_world, shows, first, accept_second
):
    w = shows
    limits(w, daily_torrents=10, reserve_gb=0)
    offer(w, pack_item(PACK.replace("S03", first)))
    made = follow_series(w, episodes=True)
    url = f"/api/follows/series/{made['id']}"
    w.follows.tick()
    w.sab.drop_add_reply = True
    failed = w.browser.post(
        url + "/validate", json={"target": "s3e1" if first == "S03E01" else "s3"}
    )
    assert failed.status_code == 400
    assert len(w.sab.added) == 1

    w.sab.drop_add_reply = False
    offer(w, pack_item(PACK.replace("S03", "S03E02")))
    w.clock.advance(7 * 3600)
    w.follows.tick()
    assert "s3e2" in targets(w)
    result = w.browser.post(url + "/validate", json={"target": "s3e2"})
    if accept_second:
        assert result.status_code == 200 and len(w.sab.added) == 2
    else:
        assert result.status_code == 400 and "uncertain" in result.text
        assert len(w.sab.added) == 1
