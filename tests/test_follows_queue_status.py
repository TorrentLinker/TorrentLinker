"""A refusal must never turn an unconfirmed client add into an automatic retry."""

# ruff: noqa: F811

import pytest

from tests.test_follows import (
    DUNE,
    FIT,
    HOUR,
    NAME,
    a_fresher,
    follow,
    item,
    listed,
    settle,
    until,
    world,  # noqa: F401
)
from tests.test_follows_retry import OTHER, two_releases
from tests.test_web_jobs import finished
from torrentlinker.send import UncertainSend


@pytest.mark.parametrize("other_client", ["default", "second"])
def test_refusal_for_the_same_infohash_keeps_an_uncertain_send_pending(world, other_client):
    attempts = []

    def lose_confirmation(*args, **kwargs):
        attempts.append(1)
        raise UncertainSend("Lost confirmation of add")

    world.client.download = lose_confirmation
    follow(world, auto=True, retry=True)
    two_releases(world)
    world.follows.tick()
    until(lambda: (listed(world)["sent"] or {}).get("queue_status") == "uncertain")

    store = world.setup.store
    [(key, payload, status, _)] = store.queued_downloads()
    assert status == "uncertain"
    # Another indexer on the same client, or the same title on another client.
    other = {**payload, "client_id": other_client, "indexer_url": "https://second.example/api"}
    store.enqueue_download("other-indexer", other)
    store.download_outcome("other-indexer", "refused", "Unexpected descriptor")
    for _ in range(2):
        world.clock.advance(80 * HOUR)
        world.follows.tick()

    row = listed(world)
    assert row["sent"] and row["sent"]["hash"] == world.hash
    assert row["sent"]["queue_status"] == "uncertain"
    assert any(k == key and s == "uncertain" for k, _, s, _ in store.queued_downloads())
    assert len(attempts) == 1 and world.client.removed == []


def test_other_clients_uncertainty_does_not_hide_a_clean_refusal(world):
    row = follow(world, retry=True)
    a_fresher(
        world,
        item(FIT, OTHER, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3),
        item(NAME, world.hash, world.indexers.url(), tmdb=DUNE),
    )
    world.follows.tick()
    route = f"/api/follows/{row['id']}/validate"
    job = finished(world.browser, world.browser.post(route).json()["job"])
    assert job["status"] == "failed"
    store = world.setup.store
    [(_, payload, status, reason)] = store.queued_downloads()
    assert status in {"failed", "refused"} and "does not match" in reason
    store.enqueue_download("second-client", {**payload, "client_id": "second"})
    store.download_outcome("second-client", "uncertain", "Lost confirmation")
    world.follows.tick()
    assert listed(world)["found"]["hash"] == world.hash
    settle(world, world.browser.post(route).json()["job"])
    assert world.client.downloads == [world.hash]
    [(key, _, status, _)] = store.queued_downloads()
    assert (key, status) == ("second-client", "uncertain")


def test_refused_duplicate_does_not_remove_the_preexisting_torrent(world):
    from dataclasses import replace

    from torrentlinker.download_queue import SEARCH_TAG

    row = follow(world, retry=True)
    two_releases(world)
    world.follows.tick()
    # Another search added this release before the follow could submit it.
    existing = replace(
        next(iter(world.client.by_hash.values())), hash=world.hash, tags=frozenset({SEARCH_TAG})
    )
    world.client.by_hash[world.hash] = existing
    response = world.browser.post(f"/api/follows/{row['id']}/validate")
    finished(world.browser, response.json()["job"])
    [(_, _, status, reason)] = world.setup.store.queued_downloads()
    assert status == "refused" and "already" in reason.lower()
    world.follows.tick()
    assert listed(world)["found"]["hash"] == OTHER
    assert world.client.by_hash.get(world.hash) == existing
    assert world.client.removed == []
