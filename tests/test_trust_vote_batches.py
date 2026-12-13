"""Owner-reviewed trust decisions share the ordinary Community journal and sender."""

import pytest

from tests.test_community import draft, observation, queue, receipt  # noqa: F401


def test_a_vote_batch_skips_known_votes_and_retries_only_permission_refusals(queue):  # noqa: F811
    journal, now = queue
    candidates = [{"hash": c * 40, "title": c.upper()} for c in "abcd"]
    existing = draft(journal, kind="vote")
    rows = journal.trust_candidates("42", candidates)
    assert [row["state"] for row in rows] == ["queued", "new", "new", "new"]
    assert journal.queue_votes("42", rows, "disapprove", "The video freezes.") == {
        "queued": 3,
        "skipped": 1,
    }
    assert journal.queue_votes("42", rows, "disapprove", "The video freezes.") == {
        "queued": 0,
        "skipped": 4,
    }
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
    assert journal.queue_votes("42", [cancelled], "approve", "") == {"queued": 0, "skipped": 1}
    assert journal.queue_votes("42", rows, "requeue", "") == {"queued": 1, "skipped": 3}
    assert journal.queue_votes("42", rows, "requeue", "") == {"queued": 0, "skipped": 4}
    now[0] += 60
    journal.observe("42", observation())
    retry = journal.claim("42")
    assert retry["vote"] == "disapprove" and retry["content"] == "The video freezes."


def test_invalid_or_over_capacity_batch_leaves_the_waitlist_unchanged(queue, monkeypatch):  # noqa: F811
    journal, _ = queue
    rows = [{"hash": c * 40, "title": c.upper()} for c in "ab"]
    with pytest.raises(ValueError):
        journal.queue_votes("42", rows, "disapprove", "")
    monkeypatch.setattr("torrentlinker.community.MAX_ITEMS", 1)
    with pytest.raises(ValueError, match="full"):
        journal.queue_votes("42", rows, "approve", "")
    assert journal.state("42")["items"] == []
