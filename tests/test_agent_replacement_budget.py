"""An approved c411 replacement downloads a .torrent, so it counts in the daily budget."""

import pytest

from torrentlinker.agent import budgets
from torrentlinker.agent.access import Access, Grant
from torrentlinker.web.operations import JobRequest


def test_an_approved_replacement_counts_against_the_daily_torrents(tmp_path):
    access = Access(tmp_path)
    grant = Grant(name="Test", clients=["default"], daily_torrents=2)
    request = JobRequest(kind="c411-replace", client_id="default", replacement_key="1:default")
    try:
        for proposal in ("one", "two"):
            budgets.reserve(access, proposal, "actor", grant, None, request)  # type: ignore[arg-type]
        used = access.db.execute("SELECT SUM(torrents) FROM reservations").fetchone()[0]
        assert used == 2
        with pytest.raises(ValueError, match="daily download budget"):
            budgets.reserve(access, "three", "actor", grant, None, request)  # type: ignore[arg-type]
    finally:
        access.db.close()
