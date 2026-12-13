"""Simultaneous torrent and Usenet submissions must share one durable grant."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.test_follows import DUNE, FIT, follow, limits, listed, world  # noqa: F401
from tests.test_usenet_releases import nzb_item, sab, usenet_world  # noqa: F401


@pytest.mark.parametrize("first_kind", ["torrent", "usenet"])
def test_a_second_connection_cannot_spend_the_quota_while_a_torrent_checks_its_disk(
    request, monkeypatch, first_kind
):
    from torrentlinker import usenet_budget
    from torrentlinker.agent import budgets
    from torrentlinker.agent.access import Access
    from torrentlinker.download_queue import enqueue
    from torrentlinker.indexer import Candidate
    from torrentlinker.usenet_clients import UsenetClients
    from torrentlinker.web.operations import JobRequest

    w = request.getfixturevalue("usenet_world")
    limits(w, daily_torrents=1, reserve_gb=0)
    actor = w.follows._grant("default")
    first = w.service.access
    late = Access(w.setup.path.parent)
    grant = first.grant(actor)
    target = w.service.for_client("default")
    folder = target.setup.download_folder()
    for key in ("1" * 40, "2" * 40):
        enqueue(
            target.setup.store,
            target.setup.indexer(),
            Candidate(key, 1024, "https://c411.org/download/" + key, 1, key),
            folder,
        )
    arrived = threading.Event()
    proceed = threading.Event()
    check = budgets.check_space

    def disk_check(*args):
        if threading.current_thread().name.startswith("late-torrent"):
            arrived.set()
            assert proceed.wait(10)
        check(*args)

    monkeypatch.setattr(budgets, "check_space", disk_check)
    request = JobRequest(kind="send-queue", hashes=["1" * 40])
    try:
        with ThreadPoolExecutor(1, thread_name_prefix="late-torrent") as worker:
            pending = worker.submit(budgets.reserve, late, "late", actor, grant, target, request)
            assert arrived.wait(10)
            try:
                if first_kind == "torrent":
                    budgets.reserve(
                        first,
                        "early",
                        actor,
                        grant,
                        target,
                        JobRequest(kind="send-queue", hashes=["2" * 40]),
                    )
                else:
                    usenet_budget.reserve(first, actor, grant, UsenetClients(w.setup), "sab1", 1024)
            finally:
                proceed.set()
            with pytest.raises(ValueError, match="daily download budget"):
                pending.result()
    finally:
        late.db.close()


def test_a_follow_never_reposts_after_sab_accepts_an_nzb_and_loses_the_reply(request):
    w = request.getfixturevalue("usenet_world")
    limits(w, daily_torrents=10, reserve_gb=0)
    made = follow(w, auto=True)
    w.sab.drop_add_reply = True
    w.indexers.items["nebula.example"] = [
        nzb_item(FIT, url="https://nebula.example/file?h=nzb", tmdb=DUNE, size=5 * 1024**3)
    ]
    w.follows.tick()
    assert len(w.sab.added) == 1
    assert listed(w)["note"] == "blocked"
    w.sab.drop_add_reply = False
    w.follows.refresh(made["id"])
    w.follows.tick()
    assert len(w.sab.added) == 1
    assert "check" in listed(w)["detail"].lower()


@pytest.mark.parametrize("replacement", ["usenet", "torrent"])
def test_a_lost_reply_blocks_a_different_release_for_the_same_film(request, replacement):
    from tests.test_follows import item
    from tests.test_usenet_releases import NZB

    w = request.getfixturevalue("usenet_world")
    limits(w, daily_torrents=10, reserve_gb=0)
    made = follow(w, auto=True)
    w.sab.drop_add_reply = True
    w.indexers.items["nebula.example"] = [
        nzb_item(FIT, url="https://nebula.example/file?h=nzb", tmdb=DUNE, size=5 * 1024**3)
    ]
    w.follows.tick()
    assert len(w.sab.added) == 1
    assert listed(w)["note"] == "blocked"
    w.sab.drop_add_reply = False

    name = FIT.replace("GRP", "NEW")
    w.indexers.items["nebula.example"] = []
    if replacement == "torrent":
        w.indexers.items["c411.org"] = [
            item(name, w.hash, w.indexers.url("c411.org"), tmdb=DUNE, size=5 * 1024**3)
        ]
    else:
        w.indexers.files["second"] = NZB
        w.indexers.items["nebula.example"] = [
            nzb_item(name, url="https://nebula.example/file?h=second", tmdb=DUNE, size=5 * 1024**3)
        ]
    w.clock.advance(90)
    w.follows.search_now(made["id"])
    row = listed(w)
    assert not row["sent"]
    assert row["found"]["name"] == name
    assert row["note"] == "blocked" and "check" in row["detail"].lower()
    assert len(w.sab.added) == 1 and not w.client.downloads
