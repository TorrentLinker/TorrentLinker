"""Owner-reviewed trust decisions share the ordinary Community journal and sender."""

import pytest

from tests.test_community import draft, observation, queue, receipt  # noqa: F401


def test_a_vote_batch_skips_known_votes_and_retries_only_permission_refusals(queue):  # noqa: F811
    journal, now = queue
    candidates = [{"hash": c * 40, "title": c.upper()} for c in "abcd"]
    existing = draft(journal, kind="vote")
    rows = journal.trust_candidates("42", candidates)
    assert [row["state"] for row in rows] == ["queued", "new", "new", "new"]
    first = journal.queue_votes("42", rows, "disapprove", "The video freezes.")
    assert first == {
        "queued": 3,
        "skipped": 1,
        "not_queued": [{"hash": "a" * 40, "title": "A", "reason": "already_queued"}],
    }
    again = journal.queue_votes("42", rows, "disapprove", "The video freezes.")
    assert (again["queued"], again["skipped"]) == (0, 4)
    first = journal.claim("42")
    assert first["id"] == existing
    receipt(journal, first)
    assert journal.claim("42") is None
    for note in ("permission", "duplicate", "schema"):
        now[0] += 60
        journal.observe("42", observation())
        command = journal.claim("42")
        assert command["vote"] == "disapprove" and command["content"] == "The video freezes."
        receipt(journal, command, "refused", reason=note)
    rows = journal.trust_candidates("42", candidates)
    assert [row["state"] for row in rows] == ["posted", "refused", "refused", "refused"]
    assert [row["note"] for row in rows[1:]] == ["permission", "duplicate", "schema"]
    assert [row["already_voted"] for row in rows] == [True, False, True, False]
    duplicate = rows[2]
    journal.control("42", duplicate["action_id"], "cancel", duplicate["revision"])
    [cancelled] = journal.trust_candidates("42", [duplicate])
    assert cancelled["state"] == "cancelled" and cancelled["already_voted"]
    left = journal.queue_votes("42", [cancelled], "approve", "")
    assert (left["queued"], reasons(left)) == (0, {"C": "already_voted"})
    retried = journal.queue_votes("42", rows, "requeue", "")
    assert retried["queued"] == 1 and set(reasons(retried).values()) == {"not_refused"}
    assert journal.queue_votes("42", rows, "requeue", "")["queued"] == 0
    now[0] += 60
    journal.observe("42", observation())
    retry = journal.claim("42")
    assert retry["vote"] == "disapprove" and retry["content"] == "The video freezes."


def reasons(result):
    return {row["title"]: row["reason"] for row in result["not_queued"]}


def test_a_batch_larger_than_the_room_left_queues_what_fits(queue, monkeypatch):  # noqa: F811
    journal, _ = queue
    monkeypatch.setattr("torrentlinker.community.MAX_ITEMS", 3)
    draft(journal, kind="vote")  # one place is taken, by torrent A
    rows = [{"hash": c * 40, "title": c.upper(), "seeding_time": None} for c in "abcde"]
    result = journal.queue_votes("42", rows, "approve", "")
    assert result["queued"] == 2 and result["skipped"] == 3
    assert reasons(result) == {"A": "already_queued", "D": "waitlist_full", "E": "waitlist_full"}


def test_newest_torrents_past_the_delay_are_sent_before_the_backlog(queue):  # noqa: F811
    journal, now = queue
    now[0], day = 1_800_000_000.0, 86400

    def row(letter, days):
        seeded = None if days is None else days * day
        return {"hash": letter * 40, "title": letter.upper(), "seeding_time": seeded}

    young = journal.trust_candidates("42", [row("b", 1), row("c", 30), row("d", None)])
    assert [r["wait"] for r in young] == [2 * day, 0, 0]
    first = journal.queue_votes("42", [row("b", 1), row("c", 30), row("d", None)], "approve", "")
    assert first["queued"] == 2 and reasons(first) == {"B": "too_recent"}

    def order():
        items = journal.state("42")["items"]
        return [i["title"] for i in items if i["state"] == "queued"]

    assert order() == ["C", "D"]
    # Two days later B has seeded long enough: it goes before the older ones, E does not.
    now[0] += 2 * day
    journal.queue_votes("42", [row("e", 90), row("b", 3)], "approve", "")
    assert order() == ["B", "C", "E", "D"]
    last = next(i for i in journal.state("42")["items"] if i["title"] == "D")
    journal.control("42", last["id"], "first", last["revision"])
    now[0] += day
    journal.queue_votes("42", [row("f", 3)], "approve", "")
    assert order()[:2] == ["D", "F"]  # what the owner put first stays first
    journal.observe("42", observation())
    assert journal.claim("42")["subject"] == "d" * 40


def test_the_delay_is_a_setting(queue):  # noqa: F811
    journal, _ = queue
    values = journal.state("42")["settings"]
    assert values["vote_delay_days"] == 3
    fresh = {"hash": "b" * 40, "title": "B", "seeding_time": 60}
    journal.settings("42", {**values, "vote_delay_days": 0})
    assert journal.queue_votes("42", [fresh], "approve", "")["queued"] == 1
    values.pop("vote_delay_days")  # a page opened before the update keeps the saved one
    journal.settings("42", values)
    assert journal.state("42")["settings"]["vote_delay_days"] == 0
    with pytest.raises(ValueError):
        journal.settings("42", {**values, "vote_delay_days": -1})


def test_an_invalid_batch_leaves_the_waitlist_unchanged(queue):  # noqa: F811
    journal, _ = queue
    rows = [{"hash": c * 40, "title": c.upper()} for c in "ab"]
    with pytest.raises(ValueError):
        journal.queue_votes("42", rows, "disapprove", "")
    assert journal.state("42")["items"] == []
