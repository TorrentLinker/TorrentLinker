"""#291: releases grabbed from IRC announces. The tracker's IRC server is a fake on localhost, the
Indexers answer at the network edge (as in tests/test_follows.py): nothing reaches a real IRC
network, Indexer or client."""

# ruff: noqa: F811
from __future__ import annotations

import time

import pytest

from tests.fake_irc import FakeIrc
from tests.test_follows import (  # noqa: F401 - the fixture and its helpers
    DUNE,
    FIT,
    NAME,
    follow,
    item,
    listed,
    until,
    world,
)
from torrentlinker.irc_announce import IrcSettings, parse_announce, raw_lines


@pytest.fixture
def irc():
    server = FakeIrc()
    yield server
    server.close()


def settings(irc, **kw):
    return {
        "enabled": True, "server": "127.0.0.1", "port": irc.port, "tls": False,
        "nick": "tl_user", "channel": "#announce", **kw,
    }  # fmt: skip


@pytest.fixture
def listening(world, irc):
    """The Indexer "nebula" has IRC on; the listeners are ended with the test."""
    control = world.service.feed_control
    control.irc.backoff = (0.05, 0.2)
    world.irc, world.server = control.irc, irc
    yield world
    control.irc.close()


def announce_for(world, **kw):
    world.irc.save("nebula", settings(world.server, **kw))
    assert world.server.wait_for("JOIN #announce")


def threads():
    import threading

    return [t for t in threading.enumerate() if t.name.startswith("irc-")]


# -- Reading an announce -----------------------------------------------------------------------


def test_the_default_pattern_reads_the_common_announce_shapes():
    one = parse_announce("New Torrent: Dune.Part.Two.2024.1080p.WEB-GRP :: Category: Movies :: "
                         "Size: 4.5 GB :: https://nebula.example/torrents/123")  # fmt: skip
    assert one is not None and one.title == "Dune.Part.Two.2024.1080p.WEB-GRP"
    assert one.category == "Movies" and one.size == int(4.5 * 1024**3)
    assert one.url == "https://nebula.example/torrents/123"
    two = parse_announce("\x02\x0304NEW\x0f Show.S01E02.720p-GRP | TV | 1.2 GiB")
    assert two is not None and two.title.startswith("Show.S01E02")
    assert parse_announce("") is None


def test_a_tracker_pattern_replaces_the_default():
    pattern = r"^\[(?P<category>[^\]]+)\] (?P<title>\S+) - (?P<url>\S+)$"
    found = parse_announce("[Movies] Dune.2021.1080p-GRP - https://x.example/t/9", pattern)
    assert found is not None and found.title == "Dune.2021.1080p-GRP"
    assert found.category == "Movies" and found.url == "https://x.example/t/9"
    assert parse_announce("chat about something else", pattern) is None


def test_a_pattern_without_a_title_group_is_refused():
    with pytest.raises(ValueError, match="title"):
        IrcSettings(pattern=r"(?P<name>\S+)")
    with pytest.raises(ValueError, match="regex"):
        IrcSettings(pattern="(")


def test_an_invite_command_is_raw_irc_or_a_msg_with_the_secrets_filled_in():
    values = {"nick": "me", "key": "K3Y", "password": "pw", "channel": "#c"}
    assert raw_lines(
        "/msg Bot enter {nick} {key}\nPRIVMSG NickServ :IDENTIFY {password}", values
    ) == [
        "PRIVMSG Bot :enter me K3Y",
        "PRIVMSG NickServ :IDENTIFY pw",
    ]
    assert raw_lines("/msg Bot x {key}\nQUIT", {**values, "key": "a\r\nQUIT"})[0] == (
        "PRIVMSG Bot :x aQUIT"
    )


# -- An announce reaches the follows -----------------------------------------------------------


def test_an_announce_matching_a_follow_sends_it_within_seconds(listening):
    world = listening
    world.browser.put("/api/follows/settings", json={"auto": True})
    follow(world, auto=True)
    world.indexers.items["nebula.example"] = [
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    announce_for(world)
    assert world.client.downloads == []  # nothing before the announce
    world.server.announce(f"New Torrent: {FIT} :: Category: Movies :: Size: 5 GB")
    until(lambda: world.client.downloads == [world.hash], timeout=15)
    row = listed(world)
    assert row["state"] == "sent" and row["sent"]["verified"] is True  # verified as at a poll
    until(lambda: world.irc.view("nebula")["status"]["matched"] >= 1)
    assert world.irc.view("nebula")["status"]["announces"] == 1


def test_an_announce_that_is_not_a_follows_film_looks_at_nothing(listening):
    world = listening
    follow(world, auto=True)
    world.indexers.items["nebula.example"] = [
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    announce_for(world)
    before = len(world.indexers.searched("nebula.example"))
    world.server.announce("New Torrent: Some.Other.Film.2020.1080p-GRP :: Size: 5 GB")
    until(lambda: world.irc.view("nebula")["status"]["announces"] == 1)
    assert len(world.indexers.searched("nebula.example")) == before
    assert world.client.downloads == [] and listed(world)["state"] != "sent"


def test_only_the_announcing_indexer_is_searched(listening):
    world = listening
    follow(world, auto=True)
    world.indexers.items["nebula.example"] = [
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    announce_for(world)
    before = len(world.indexers.searched("c411.org"))
    world.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: world.client.downloads == [world.hash] or listed(world)["state"] != "waiting")
    assert len(world.indexers.searched("c411.org")) == before


def test_a_pending_announce_expires_and_disabling_irc_discards_it(listening):
    w = listening
    follow(w)
    announce_for(w)
    control = w.service.feed_control
    w.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: w.irc.view("nebula")["status"]["matched"] == 1)
    original = len(w.indexers.searched("nebula.example"))
    w.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: w.irc.view("nebula")["status"]["announces"] == 2)
    for _ in range(5):
        w.clock.advance(600)
        control.tick()
    assert len(w.indexers.searched("nebula.example")) == original + 3

    w.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: w.irc.view("nebula")["status"]["matched"] == 2)
    w.irc.save("nebula", {"enabled": False})
    w.indexers.items["nebula.example"] = [
        item(FIT, w.hash, w.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    w.clock.advance(600)
    control.tick()
    assert len(w.indexers.searched("nebula.example")) == original + 4
    assert listed(w)["state"] == "waiting"


def test_a_release_the_follow_does_not_fit_still_waits_for_review(listening):
    world = listening
    follow(world)  # download automatically is off
    world.indexers.items["nebula.example"] = [
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    announce_for(world)
    world.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: listed(world)["state"] == "found")
    assert world.client.downloads == []


def test_the_daily_limits_still_hold_an_announced_release(listening):
    world = listening
    world.browser.put("/api/follows/settings", json={"daily_torrents": 0})
    follow(world, auto=True)
    world.indexers.items["nebula.example"] = [
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    announce_for(world)
    world.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: listed(world)["note"] == "blocked")
    assert world.client.downloads == []


# -- Nothing is grabbed without IRC enabled ----------------------------------------------------


def test_an_indexer_without_irc_never_connects(listening):
    world = listening
    follow(world, auto=True)
    world.indexers.items["nebula.example"] = [
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    world.irc.save("nebula", settings(world.server, enabled=False))
    world.irc.sync()
    time.sleep(0.3)
    assert world.server.connections == 0 and threads() == []
    world.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    time.sleep(0.3)
    assert world.client.downloads == [] and world.irc.view("nebula")["status"]["state"] == "off"


def test_turning_irc_off_ends_the_listener_and_ignores_later_announces(listening):
    world = listening
    announce_for(world)
    world.irc.save("nebula", {"enabled": False})
    until(lambda: threads() == [])
    assert world.irc.view("nebula")["status"]["state"] == "off"


def test_an_incomplete_setting_cannot_be_turned_on(listening):
    with pytest.raises(ValueError, match="server"):
        listening.irc.save("nebula", {"enabled": True})


# -- Disconnections reconnect and are reported -------------------------------------------------


def test_a_lost_connection_is_reported_and_the_listener_reconnects(listening):
    world = listening
    announce_for(world)
    assert world.server.connections == 1
    world.server.drop()
    until(lambda: world.irc.view("nebula")["status"]["reconnects"] >= 1)
    reported = world.irc.view("nebula")["status"]
    assert reported["error"] and reported["retry_in"] > 0
    until(lambda: world.server.connections == 2)
    until(lambda: world.irc.view("nebula")["status"]["state"] == "joined")


def test_the_wait_doubles_up_to_the_longest_while_the_server_is_down(listening):
    world = listening
    world.irc.backoff = (0.05, 0.2)
    world.server.close()
    world.irc.save("nebula", settings(world.server))
    waits = set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not {0.1, 0.2} <= waits:
        waits.add(round(world.irc.view("nebula")["status"]["retry_in"], 2))
        time.sleep(0.01)
    assert {0.1, 0.2} <= waits and max(waits) == 0.2
    status = world.irc.view("nebula")["status"]
    assert status["state"] in ("disconnected", "connecting") and status["error"]


# -- The tracker's own rules -------------------------------------------------------------------


def test_the_invite_command_and_its_secrets_are_sent_and_never_shown(listening):
    world = listening
    announce_for(
        world,
        invite_command="/msg Bot enter {nick} {key}\nPRIVMSG NickServ :IDENTIFY {password}",
        key="S3CRETKEY",
        password="pa55word",
    )
    assert world.server.wait_for("PRIVMSG Bot :enter tl_user S3CRETKEY")
    assert world.server.wait_for("PRIVMSG NickServ :IDENTIFY pa55word")
    view = world.irc.view("nebula")
    assert view["settings"]["has_key"] and view["settings"]["has_password"]
    assert "S3CRETKEY" not in str(view) and "pa55word" not in str(view)
    assert world.setup.secrets.get("irc-key-nebula") == "S3CRETKEY"
    assert "S3CRETKEY" not in str(world.setup.settings.indexers)


def test_an_invite_from_the_bot_joins_the_channel(listening):
    world = listening
    announce_for(world)
    before = [r for r in world.server.received if r.startswith("JOIN")]
    world.server.invite()
    until(lambda: len([r for r in world.server.received if r.startswith("JOIN")]) > len(before))


def test_only_the_named_bots_are_read(listening):
    world = listening
    announce_for(world, announcers=["AnnounceBot"])
    world.server.announce(f"New Torrent: {FIT} :: Size: 5 GB", nick="Intruder")
    world.server.announce("New Torrent: Anything.2020.720p-GRP :: Size: 1 GB", nick="AnnounceBot")
    until(lambda: world.irc.view("nebula")["status"]["announces"] == 1)
    assert world.irc.view("nebula")["status"]["last_announce"]["from"] == "AnnounceBot"


# -- RSS rules ---------------------------------------------------------------------------------


def test_an_announce_makes_the_rss_rules_of_that_indexer_read_it_now(listening):
    from torrentlinker.feeds import Subscription

    world = listening
    control = world.service.feed_control
    world.indexers.items["nebula.example"] = []
    folder = str(next(iter(world.service.for_client("default").download_destinations())))
    rules = {
        name: control.feeds.save(
            Subscription(name=name, query=name, tracker="nebula", mode="app_queue", folder=folder)
        )
        for name in ("Dune", "Furiosa")
    }
    for rule in rules.values():
        control.feeds.refresh(rule.id)  # read once: what is there now is not new
    asked = {n: control.feeds.get(r.id) for n, r in rules.items()}
    world.indexers.items["nebula.example"] = [
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    announce_for(world)
    world.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(
        lambda: any(
            r["infohash"] == world.hash for r in control.feeds.inbox(feed_id=rules["Dune"].id)
        )
    )
    until(lambda: world.irc.view("nebula")["status"]["matched"] >= 1)
    # The rule about Dune read the Indexer at once; the rule about Furiosa was not asked.
    rows = {r["name"]: r for r in control.feeds.subscriptions()}
    assert rows["Dune"]["last_attempt"] > asked["Dune"].model_dump().get("last_attempt", 0)
    assert control.feeds.inbox(feed_id=rules["Furiosa"].id) == []


def test_a_delayed_announce_reaches_its_review_only_feed_before_the_next_poll(listening):
    from torrentlinker.feeds import Subscription

    w = listening
    control = w.service.feed_control
    rule = control.feeds.save(Subscription(name="Dune", query="Dune", tracker="nebula"))
    control.feeds.refresh(rule.id)
    announce_for(w)
    w.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: w.irc.view("nebula")["status"]["matched"] == 1)
    assert control.feeds.inbox(feed_id=rule.id) == []

    w.indexers.items["nebula.example"] = [
        item(FIT, w.hash, w.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    w.clock.advance(60)
    control.tick()
    assert [row["infohash"] for row in control.feeds.inbox(feed_id=rule.id)] == [w.hash]
    seen = len(w.indexers.searched("nebula.example"))
    w.clock.advance(600)
    control.tick()
    assert len(w.indexers.searched("nebula.example")) == seen
    assert w.client.downloads == []


# -- The Owner's routes ------------------------------------------------------------------------


def test_the_owner_sets_an_indexers_irc_and_reads_its_state(listening):
    world = listening
    saved = world.browser.post(
        "/api/indexers/nebula/irc",
        json={**settings(world.server), "key": "k", "announcers": ["AnnounceBot"]},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["settings"]["has_key"] is True and "key" not in body["settings"]
    assert world.server.wait_for("JOIN #announce")
    shown = world.browser.get("/api/irc").json()["indexers"]
    assert shown["nebula"]["settings"]["enabled"] and shown["c411"]["status"]["state"] == "off"
    bad = world.browser.post("/api/indexers/nebula/irc", json={"pattern": "("})
    assert bad.status_code in (400, 422)


def test_an_announce_is_retried_when_its_indexer_lists_the_release_later(listening):
    w = listening
    follow(w, auto=True)
    announce_for(w)
    w.server.announce(f"New Torrent: {FIT} :: Size: 5 GB")
    until(lambda: w.irc.view("nebula")["status"]["matched"] == 1)
    assert w.client.downloads == []
    other_searches = len(w.indexers.searched("c411.org"))
    w.indexers.items["nebula.example"] = [
        item(FIT, w.hash, w.indexers.url(), tmdb=DUNE, size=5 * 1024**3)
    ]
    control = w.service.feed_control
    control.tick()
    assert w.client.downloads == []

    w.clock.advance(60)
    control.tick()
    assert listed(w)["sent"]["hash"] == w.hash
    until(lambda: w.client.downloads == [w.hash], timeout=15)
    w.clock.advance(300)
    control.tick()
    assert len(w.indexers.searched("c411.org")) == other_searches
    assert w.client.downloads == [w.hash]
