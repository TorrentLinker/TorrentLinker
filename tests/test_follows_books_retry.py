"""Try another release after a failed download, for book follows (#269): failed and stalled
releases are judged by `Follows.judge`, as for films, series and music."""
# ruff: noqa: F811

from __future__ import annotations

from tests.test_follows import HOUR, limits, until, world  # noqa: F401
from tests.test_follows_books import LIVRE, follow_book, listed, shelf, targets  # noqa: F401


def sent_by_hand(shelf, **body):
    made = follow_book(shelf, isbn=LIVRE, **body)
    first = shelf.books.add("Auteur.Le.livre.2001.EPUB-AAA", seeders=90)
    second = shelf.books.add("Auteur.Le.livre.2001.EPUB-BBB", seeders=10)
    shelf.follows.tick()
    assert targets(shelf) == [first]
    sent = shelf.browser.post(f"/api/follows/books/{made['id']}/validate", json={"target": "OL1W"})
    assert sent.status_code == 200, sent.text
    until(lambda: shelf.client.downloads == [first])
    return first, second


def fail(shelf):
    shelf.follows.tick()  # the first look starts the watch
    shelf.clock.advance(80 * HOUR)
    shelf.follows.tick()


def test_with_the_switch_off_a_failure_waits_for_review(shelf):
    first, _ = sent_by_hand(shelf)
    fail(shelf)
    row = listed(shelf)
    assert row["note"] == "failed" and [s["hash"] for s in row["sent"]] == [first]
    assert shelf.client.removed == []


def test_a_stalled_release_is_blocked_and_the_next_one_is_proposed(shelf):
    first, second = sent_by_hand(shelf, retry=True)
    fail(shelf)
    assert listed(shelf)["sent"] == [] and targets(shelf) == [second]
    assert shelf.client.removed == [(first, False)]
    for _ in range(3):
        shelf.clock.advance(7 * HOUR)
        shelf.follows.tick()
        assert targets(shelf) == [second]  # the blocked one is never proposed again
