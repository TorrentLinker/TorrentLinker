"""Torrents whose trackers are gone (#50): the list, the two clean-ups and the agent's proposals.

The clients are fakes: nothing reaches a real client, a tracker or c411. Removing never deletes a
file, and nothing happens before the owner confirms or approves."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tests.fake_qbit import FakeQbit
from tests.test_agent_access import call
from tests.test_web_jobs import finished, login
from torrentlinker import gone_trackers
from torrentlinker.domain import Torrent
from torrentlinker.store import Store
from torrentlinker.web.app import create_app

DAY = 86400
C411, TR4KER, DEAD = (
    f"https://{h}/announce" for h in ("c411.org", "tr4ker.net", "tracker.example")
)


def h(letter):
    return letter * 40


def torrent(letter, name, url, *, tags=(), files=None, save="/data", answered=None, **kw):
    files = {name + "/" + name + ".mkv": 10**9} if files is None else files
    return Torrent(
        h(letter),
        name,
        Path(save),
        files=files,
        size=sum(files.values()),
        tags=frozenset(tags),
        tracker=url,
        trackers=(url,),
        answered=(url,) if answered is None else answered,
        state=kw.pop("state", "uploading"),
        **kw,
    )


class Client(FakeQbit):
    def check(self):
        return "fake"

    def folder_settings(self):
        return []


def library():
    # The original on c411, its tr4ker cross-seed (same files), a tr4ker download nobody else
    # holds, a torrent of a host nobody knows that went silent, a live one, and a c411 torrent
    # that still carries tr4ker's tag.
    return {
        h("a"): torrent("a", "Dune.2024.LIB", C411, tags={"c411"}),
        h("b"): torrent("b", "Dune.2024.LIB", TR4KER, tags={"cross-seed", "tr4ker"}, answered=()),
        h("c"): torrent("c", "Choses.2023.TK", TR4KER, tags={"tr4ker"}, save="/data/other"),
        h("d"): torrent("d", "Silent.2024.XT", DEAD, answered=(), save="/data/silent"),
        h("e"): replace(
            torrent("e", "Alive.2024.XT", DEAD, save="/data/alive"),
            trackers=(DEAD, C411),
            answered=(C411,),
        ),
        h("f"): torrent("f", "Poor.Things.2023.LIB", C411, tags={"tr4ker", "cross-seed", "keep"}),
    }


@pytest.fixture
def opened(tmp_path):
    fake = Client(by_hash=library())
    app = create_app(tmp_path, password="test-password-long", connector=lambda *args: fake)
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        store = app.state.agent_service.torrents_workspace.setup.store
        # tracker.example has not answered for 23 days.
        for ago in range(23, 0, -4):  # listed every few days since, never answering
            store.note_tracker_hosts({"tracker.example": False}, time.time() - ago * DAY, 10 * DAY)
        yield fake, browser, app
    fake.by_hash.clear()


def post(browser, action, **body):
    return browser.post("/api/torrents/workspace", json={"action": action, "body": body})


def listed(browser, **body):
    return post(browser, "gone-trackers", client_id="default", **body).json()


def names(rows):
    return [r["name"] for r in rows]


def key(letter):
    return "default:" + h(letter)


# The tracker answers ---


def test_an_upgrade_remembers_that_tr4ker_was_removed(tmp_path):
    store = Store(tmp_path / "s.db")
    assert store.gone_trackers() == {"tr4ker.net": "tr4ker"}
    store.forget_tracker("Old.Example.", "old")
    assert Store(tmp_path / "s.db").gone_trackers()["old.example"] == "old"


def test_silence_counts_from_the_first_sight_and_an_answer_restarts_it(tmp_path):
    store = Store(tmp_path / "s.db")
    store.note_tracker_hosts({"a.test": False, "b.test": True}, 1000, gap=10 * DAY)
    store.note_tracker_hosts({"a.test": False, "b.test": False}, 1000 + 5 * DAY, gap=10 * DAY)
    assert store.tracker_host_silence() == {"a.test": 1000, "b.test": 1000}
    store.note_tracker_hosts({"a.test": True}, 1000 + 6 * DAY, gap=10 * DAY)
    assert store.tracker_host_silence()["a.test"] == 1000 + 6 * DAY
    assert store.tracker_host_silence()["b.test"] == 1000


def test_a_long_gap_with_nobody_listing_restarts_the_count(tmp_path):
    store = Store(tmp_path / "s.db")
    store.note_tracker_hosts({"a.test": False}, 1000, gap=10 * DAY)
    store.note_tracker_hosts({"a.test": False}, 1000 + 30 * DAY, gap=10 * DAY)
    assert store.tracker_host_silence()["a.test"] == 1000 + 30 * DAY


def test_a_client_that_does_not_say_what_its_trackers_answered_adds_nothing(tmp_path):
    store = Store(tmp_path / "s.db")
    unsaid = Torrent("1" * 40, "x", Path("/d"), trackers=(DEAD,), tracker=DEAD)
    assert unsaid.answered is None
    gone_trackers.record(store, [unsaid], 5000)
    assert store.tracker_host_silence() == {}
    gone_trackers.record(
        store, [torrent("2", "y", C411), torrent("3", "z", DEAD, answered=())], 5000
    )
    assert store.tracker_host_silence() == {"c411.org": 5000, "tracker.example": 5000}


def test_the_adapters_say_which_tracker_answered():
    from torrentlinker.deluge import DelugeApi
    from torrentlinker.qbit import QbitApi
    from torrentlinker.transmission import TransmissionApi

    info = {"hash": h("1"), "name": "n", "save_path": "/d", "progress": 1, "state": "uploading"}
    qbit = object.__new__(QbitApi)
    working = qbit._torrent({**info, "tracker": C411, "tracker_urls": [C411, DEAD]}, False)
    assert working.answered == (C411,)
    assert qbit._torrent({**info, "tracker": "", "tracker_urls": [DEAD]}, False).answered == ()
    stats = [
        {"announce": C411, "lastAnnounceSucceeded": True},
        {"announce": DEAD, "lastAnnounceSucceeded": False},
    ]
    moved = TransmissionApi._torrent(
        {
            "hashString": h("2"),
            "trackers": [{"announce": C411}, {"announce": DEAD}],
            "trackerStats": stats,
        }
    )
    assert moved.answered == (C411,)
    deluge = {"name": "n", "trackers": [{"url": C411}], "tracker": C411}
    assert DelugeApi._torrent(h("3"), {**deluge, "tracker_status": "Announce OK"}).answered == (
        C411,
    )
    assert (
        DelugeApi._torrent(h("3"), {**deluge, "tracker_status": "Error: timed out"}).answered == ()
    )


# The list ---


def test_a_removed_trackers_torrents_are_listed_apart_from_sole_holders(opened):
    _, browser, _ = opened
    state = listed(browser)
    cross = {r["name"]: r for r in state["crossseed"]}
    sole = {r["name"]: r for r in state["sole"]}
    assert list(cross) == ["Dune.2024.LIB"]
    row = cross["Dune.2024.LIB"]
    assert row["key"] == key("b") and row["why"] == "removed" and row["tracker"] == "tr4ker.net"
    assert row["partner"] == {
        "name": "Dune.2024.LIB",
        "client_name": row["client_name"],
        "tracker": "c411.org",
    }
    assert set(sole) == {"Choses.2023.TK", "Silent.2024.XT"}
    assert sole["Choses.2023.TK"]["folder"] == "/data/other/Choses.2023.TK"
    assert sole["Choses.2023.TK"]["size"] == 10**9
    assert state["count"] == 3 and state["days"] == 14


def test_a_host_silent_for_n_days_is_listed_though_no_one_knew_the_tracker(opened):
    _, browser, _ = opened
    silent = next(r for r in listed(browser)["sole"] if r["name"] == "Silent.2024.XT")
    assert silent["why"] == "silent" and silent["silent_days"] == 23
    assert silent["tracker"] == "tracker.example"
    # The torrent that reaches the same host and c411 stays: one of its trackers answers.
    assert "Alive.2024.XT" not in [r["name"] for r in listed(browser)["sole"]]


def test_the_number_of_days_is_a_saved_setting_from_one_to_365(opened):
    _, browser, _ = opened
    assert len(listed(browser)["sole"]) == 2
    assert [r["name"] for r in listed(browser, days=30)["sole"]] == ["Choses.2023.TK"]
    assert listed(browser)["days"] == 30  # kept for the next reading
    assert not post(browser, "gone-trackers", client_id="default", days=0).is_success
    assert not post(browser, "gone-trackers", client_id="default", days=366).is_success
    assert listed(browser, days=14)["days"] == 14


def test_every_tracker_must_be_gone_and_a_paused_torrent_is_never_silent(opened):
    fake, browser, _ = opened
    fake.by_hash[h("d")] = torrent(
        "d", "Silent.2024.XT", DEAD, answered=(), state="pausedUP", save="/data/silent"
    )
    two = torrent("c", "Choses.2023.TK", TR4KER, tags={"tr4ker"}, save="/data/other")
    fake.by_hash[h("c")] = Torrent(
        **{**two.__dict__, "trackers": (TR4KER, C411), "answered": (C411,)}
    )
    state = listed(browser)
    assert names(state["sole"]) == []  # still seeding on c411; a paused one tells nothing
    assert names(state["crossseed"]) == ["Dune.2024.LIB"]
    fake.by_hash[h("d")] = torrent(
        "d", "Silent.2024.XT", TR4KER, answered=(), state="pausedUP", save="/data/silent"
    )
    assert names(listed(browser)["sole"]) == ["Silent.2024.XT"]  # a removed tracker is enough


def test_a_cross_seed_whose_files_only_the_library_holds_is_still_a_cross_seed(opened):
    fake, browser, app = opened
    del fake.by_hash[h("a")]
    entry = SimpleNamespace(
        torrent_hashes=[h("b")],
        item=SimpleNamespace(path=Path("/library/Films/Dune")),
        display_name="Dune",
        hardlinked=False,
    )
    app.state.agent_service.torrents_workspace.library_entries = lambda client_id: [entry]
    row = listed(browser)["crossseed"][0]
    assert row["partner"] is None and row["library"] == "/library/Films/Dune"
    # Untagged, with no other torrent, the same files only make it a sole holder.
    fake.by_hash[h("b")] = Torrent(**{**fake.by_hash[h("b")].__dict__, "tags": frozenset()})
    assert listed(browser)["crossseed"] == []
    assert "Dune.2024.LIB" in names(listed(browser)["sole"])


def test_the_obsolete_tags_are_listed_on_the_torrents_that_stay(opened):
    _, browser, _ = opened
    tagged = {r["name"]: r["tags"] for r in listed(browser)["tagged"]}
    # The c411 torrent with tr4ker's tag, and the original the cross-seed shares its files with.
    assert tagged == {"Poor.Things.2023.LIB": ["cross-seed", "tr4ker"]}


def test_the_list_follows_the_target_client(opened):
    _, browser, _ = opened
    assert listed(browser)["count"] == 3
    assert post(browser, "gone-trackers", client_id="all").json()["count"] == 3
    assert not post(browser, "gone-trackers", client_id="nowhere").is_success


# Removing ---


def test_nothing_is_removed_until_the_owner_confirms(opened):
    fake, browser, _ = opened
    assert not post(browser, "gone-remove", client_id="default", keys=[key("b")]).is_success
    assert not post(browser, "gone-untag", client_id="default", keys=[key("f")]).is_success
    assert fake.removed == [] and len(fake.by_hash) == 6


def test_a_confirmed_removal_never_deletes_files_and_the_original_keeps_seeding(opened):
    fake, browser, _ = opened
    done = post(
        browser, "gone-remove", client_id="default", keys=[key("b"), key("c")], confirmed=True
    ).json()
    assert done["removed"] == 2 and done["files_deleted"] == 0 and done["skipped"] == 0
    assert sorted(fake.removed) == [(h("b"), False), (h("c"), False)]
    assert h("a") in fake.by_hash  # the original is untouched
    assert names(done["crossseed"]) == [] and names(done["sole"]) == ["Silent.2024.XT"]


def test_only_the_torrents_the_list_still_holds_are_removed(opened):
    fake, browser, _ = opened
    done = post(
        browser,
        "gone-remove",
        client_id="default",
        keys=[key("a"), key("e"), key("f"), "default:" + h("9"), key("b")],
        confirmed=True,
    ).json()
    assert done["removed"] == 1 and done["skipped"] == 4
    assert fake.removed == [(h("b"), False)]
    for bad in ([], ["not a key"], [key("b")] * 0 + ["x:" + "z" * 40]):
        assert not post(
            browser, "gone-remove", client_id="default", keys=bad, confirmed=True
        ).is_success
    assert fake.removed == [(h("b"), False)]


def test_a_refusing_client_is_counted_and_the_rest_continue(opened):
    fake, browser, _ = opened
    real = fake.remove

    def refuse(hash, *, delete_files=False):
        if hash == h("b"):
            raise RuntimeError("client said no")
        real(hash, delete_files=delete_files)

    fake.remove = refuse
    done = post(
        browser, "gone-remove", client_id="default", keys=[key("b"), key("c")], confirmed=True
    ).json()
    assert (done["removed"], done["failed"]) == (1, 1)
    assert fake.removed == [(h("c"), False)]


# The tags ---


def test_the_obsolete_tags_come_off_without_removing_the_torrent(opened):
    fake, browser, _ = opened
    done = post(
        browser, "gone-untag", client_id="default", keys=[key("f"), key("a")], confirmed=True
    ).json()
    assert done["untagged"] == 1 and done["skipped"] == 1
    assert fake.by_hash[h("f")].tags == {"keep"}  # only tr4ker's tag and cross-seed went
    assert fake.by_hash[h("a")].tags == {"c411"}
    assert fake.removed == [] and len(fake.by_hash) == 6
    assert done["tagged"] == []
    # The gone torrents keep their tags: they are removed, not relabelled.
    assert fake.by_hash[h("b")].tags == {"cross-seed", "tr4ker"}


# The trackers of every row, and the dead trackers of torrents that stay ---


def editable(fake):
    """Make the fake client able to read and take off announce URLs, as qBittorrent can."""
    from torrentlinker.tracker_updates import Announce

    fake.untracked = []

    def entries(infohash):
        return [Announce(u, 0) for u in fake.by_hash[infohash].trackers]

    def remove(infohash, urls):
        fake.untracked.append((infohash, list(urls)))
        kept = tuple(u for u in fake.by_hash[infohash].trackers if u not in urls)
        fake._set(infohash, trackers=kept, tracker=kept[0] if kept else "")

    fake.announce_entries = entries
    fake.remove_announces = remove
    fake.apply_announces = lambda *args: None
    fake.reannounce = lambda infohash: None
    return fake


def test_every_row_lists_all_its_trackers_with_their_state(opened):
    fake, browser, _ = opened
    state = listed(browser)
    cross = state["crossseed"][0]
    assert cross["trackers"] == [{"host": "tr4ker.net", "state": "removed", "silent_days": 0}]
    silent = next(r for r in state["sole"] if r["name"] == "Silent.2024.XT")
    assert silent["trackers"] == [{"host": "tracker.example", "state": "silent", "silent_days": 23}]
    assert silent["tracker"] == "tracker.example" and silent["why"] == "silent"  # kept as before


def test_a_torrent_with_a_working_tracker_and_a_dead_one_is_listed_as_dead(opened):
    fake, browser, _ = opened
    dead = listed(browser)["dead"]
    assert names(dead) == ["Alive.2024.XT"]
    row = dead[0]
    assert row["key"] == key("e") and row["can_untrack"] is False  # this client cannot
    assert [x["host"] for x in row["alive"]] == ["c411.org"]
    assert [(x["host"], x["state"], x["silent_days"]) for x in row["dead"]] == [
        ("tracker.example", "silent", 23)
    ]
    assert row["dead"][0]["urls"] == ["https://tracker.example"]
    assert [x["state"] for x in row["trackers"]] == ["ok", "silent"]


def test_a_paused_torrent_only_counts_a_removed_tracker_as_dead(opened):
    fake, browser, _ = opened
    fake._set(h("e"), state="pausedUP")
    assert listed(browser)["dead"] == []  # silent tells nothing while paused
    fake._set(h("e"), trackers=(TR4KER, C411))
    assert names(listed(browser)["dead"]) == ["Alive.2024.XT"]


def test_only_the_dead_tracker_urls_come_off_and_only_after_confirming(opened):
    fake, browser, _ = opened
    editable(fake)
    row = listed(browser)["dead"][0]
    assert row["can_untrack"] is True
    assert not post(browser, "gone-untracker", client_id="default", keys=[key("e")]).is_success
    assert fake.untracked == []
    done = post(
        browser, "gone-untracker", client_id="default", keys=[key("e"), key("a")], confirmed=True
    ).json()
    assert done["removed"] == 1 and done["torrents"] == 1 and done["skipped"] == 1
    assert fake.untracked == [(h("e"), [DEAD])]
    assert fake.by_hash[h("e")].trackers == (C411,)
    assert done["dead"] == [] and fake.removed == [] and len(fake.by_hash) == 6


def test_a_torrent_whose_trackers_changed_since_the_list_is_left_alone(opened):
    fake, browser, _ = opened
    editable(fake)
    from torrentlinker.tracker_updates import Announce

    fake.announce_entries = lambda infohash: [
        Announce(DEAD, 0),
        Announce(C411, 0),
        Announce("https://new.example/announce", 1),
    ]
    done = post(
        browser, "gone-untracker", client_id="default", keys=[key("e")], confirmed=True
    ).json()
    assert done["removed"] == 0 and done["skipped"] == 1 and fake.untracked == []


def test_the_last_working_tracker_is_never_removed(opened):
    fake, browser, _ = opened
    editable(fake)
    from torrentlinker.tracker_updates import Announce

    # The working tracker's URL is gone from the client: only dead ones would remain.
    fake.announce_entries = lambda infohash: [Announce(DEAD, 0), Announce(DEAD + "?b", 1)]
    fake._set(h("e"), trackers=(DEAD, DEAD + "?b", C411))
    done = post(
        browser, "gone-untracker", client_id="default", keys=[key("e")], confirmed=True
    ).json()
    assert done["removed"] == 0 and fake.untracked == []


def test_a_client_that_cannot_remove_a_tracker_is_never_asked_to(opened):
    fake, browser, _ = opened
    done = post(
        browser, "gone-untracker", client_id="default", keys=[key("e")], confirmed=True
    ).json()
    assert done["removed"] == 0 and done["skipped"] == 1
    assert fake.by_hash[h("e")].trackers == (DEAD, C411)


def test_the_adapters_take_off_only_the_given_urls():
    from torrentlinker.deluge import DelugeApi
    from torrentlinker.qbit import QbitApi
    from torrentlinker.tracker_updates import Announce
    from torrentlinker.transmission import TransmissionApi

    asked = []
    qbit = object.__new__(QbitApi)
    qbit._client = SimpleNamespace(torrents_remove_trackers=lambda **kw: asked.append(kw))
    qbit.remove_announces("x" * 40, [DEAD])
    assert asked == [{"torrent_hash": "x" * 40, "urls": [DEAD]}]
    both = [Announce(DEAD, 0), Announce(C411, 1)]
    deluge = object.__new__(DelugeApi)
    sent = []
    deluge.announce_entries = lambda infohash: both
    deluge._call = lambda *args: sent.append(args)
    deluge.remove_announces("x" * 40, [DEAD])
    assert sent == [("core.set_torrent_trackers", "x" * 40, [{"url": C411, "tier": 1}])]
    transmission = object.__new__(TransmissionApi)
    kept = []
    transmission.announce_entries = lambda infohash: both
    transmission.apply_announces = lambda infohash, before, after: kept.append(after)
    transmission.remove_announces("x" * 40, [DEAD])
    assert kept == [[Announce(C411, 1)]]


# The agent ---


def tool(browser, token, name, **arguments):
    return call(browser, token, name, arguments)["structuredContent"]


@pytest.fixture
def agent(opened):
    fake, browser, app = opened
    grant = browser.post(
        "/api/agents",
        json={
            "name": "Helper",
            "clients": ["default"],
            "mode": "execute",
            "permissions": ["controls"],
        },
    ).json()
    browser.put("/api/agents", json={"enabled": True})
    return fake, browser, grant["token"]


def test_an_agent_lists_the_gone_torrents_read_only(agent):
    fake, browser, token = agent
    seen = tool(browser, token, "list_gone_tracker_torrents")
    assert names(seen["crossseed"]) == ["Dune.2024.LIB"] and seen["count"] == 3
    assert [r["name"] for r in seen["tagged"]] == ["Poor.Things.2023.LIB"]
    tools = {
        t["name"]: t
        for t in browser.post(
            "/mcp/",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        ).json()["result"]["tools"]
    }
    assert tools["list_gone_tracker_torrents"]["annotations"]["readOnlyHint"] is True
    assert fake.removed == []


def test_an_agent_only_proposes_the_removal_and_the_owner_decides(agent):
    fake, browser, token = agent
    proposal = tool(
        browser,
        token,
        "propose_gone_tracker_removal",
        request_id="r1",
        client_id="default",
        keys=[key("b"), key("c")],
    )
    assert proposal["requires_owner_approval"] is True
    assert fake.removed == [] and len(fake.by_hash) == 6  # nothing before approval
    for number, keys in enumerate(([key("a")], [key("b"), "default:" + h("9")], [])):
        assert "error" in tool(
            browser,
            token,
            "propose_gone_tracker_removal",
            request_id=f"e{number}",
            client_id="default",
            keys=keys,
        )
    assert "error" in tool(
        browser,
        token,
        "propose_gone_tracker_removal",
        request_id="o",
        client_id="other",
        keys=[key("b")],
    )
    review = browser.get(f"/api/agents/proposals/{proposal['id']}/review").json()
    assert "No file is deleted" in str(review)
    approved = browser.post(f"/api/agents/proposals/{proposal['id']}/approve")
    assert approved.is_success, approved.text
    job = finished(browser, approved.json()["job_id"])
    assert job["status"] == "completed", job
    assert sorted(fake.removed) == [(h("b"), False), (h("c"), False)]


def test_an_agent_only_proposes_removing_the_tags_too(agent):
    fake, browser, token = agent
    proposal = tool(
        browser,
        token,
        "propose_gone_tracker_untag",
        request_id="t1",
        client_id="default",
        keys=[key("f")],
    )
    assert proposal["requires_owner_approval"] is True
    assert fake.by_hash[h("f")].tags == {"tr4ker", "cross-seed", "keep"}
    assert "error" in tool(
        browser,
        token,
        "propose_gone_tracker_untag",
        request_id="t2",
        client_id="default",
        keys=[key("b")],
    )
    approved = browser.post(f"/api/agents/proposals/{proposal['id']}/approve")
    assert finished(browser, approved.json()["job_id"])["status"] == "completed"
    assert fake.by_hash[h("f")].tags == {"keep"} and fake.removed == []


def test_an_agent_lists_the_dead_trackers_and_only_proposes_taking_them_off(agent):
    fake, browser, token = agent
    seen = tool(browser, token, "list_gone_tracker_torrents")
    assert names(seen["dead"]) == ["Alive.2024.XT"] and seen["dead"][0]["can_untrack"] is False
    refused = tool(
        browser,
        token,
        "propose_gone_tracker_untracker",
        request_id="u0",
        client_id="default",
        keys=[key("e")],
    )
    assert "error" in refused  # this client cannot remove a tracker
    editable(fake)
    proposal = tool(
        browser,
        token,
        "propose_gone_tracker_untracker",
        request_id="u1",
        client_id="default",
        keys=[key("e")],
    )
    assert proposal["requires_owner_approval"] is True
    assert fake.untracked == []  # nothing before approval
    assert "error" in tool(
        browser,
        token,
        "propose_gone_tracker_untracker",
        request_id="u2",
        client_id="default",
        keys=[key("b")],
    )
    review = browser.get(f"/api/agents/proposals/{proposal['id']}/review").json()
    assert "tracker.example" in str(review) and "No file is deleted" in str(review)
    approved = browser.post(f"/api/agents/proposals/{proposal['id']}/approve")
    assert approved.is_success, approved.text
    assert finished(browser, approved.json()["job_id"])["status"] == "completed"
    assert fake.untracked == [(h("e"), [DEAD])] and fake.removed == []


def test_an_agent_cannot_act_on_a_client_outside_its_grant(opened):
    fake, browser, _ = opened
    grant = browser.post("/api/agents", json={"name": "Other", "clients": ["default"]}).json()
    browser.put("/api/agents", json={"enabled": True})
    result = tool(
        browser,
        grant["token"],
        "propose_gone_tracker_removal",
        request_id="r1",
        client_id="elsewhere",
        keys=[key("b")],
    )
    assert "error" in result and fake.removed == []


def test_with_members_on_the_gone_tools_need_the_profile_grant(tmp_path):
    fake = Client(by_hash=library())
    app = create_app(
        tmp_path, password="test-password-long", connector=lambda *args: fake, members_enabled=True
    )
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        token = browser.post("/api/agents", json={"name": "H", "clients": ["default"]}).json()[
            "token"
        ]
        browser.put("/api/agents", json={"enabled": True})
        assert "error" in tool(browser, token, "list_gone_tracker_torrents")
        assert "error" in tool(
            browser,
            token,
            "propose_gone_tracker_removal",
            request_id="r",
            client_id="default",
            keys=[key("b")],
        )
    assert fake.removed == []
