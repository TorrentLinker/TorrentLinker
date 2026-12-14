"""Two desktop services can open Requests concurrently on the same profile."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event

from torrentlinker.accounts import Accounts, Permission
from torrentlinker.member_requests import Requests


def test_two_hosts_can_initialize_the_same_requests_database(tmp_path: Path) -> None:
    first_at_change, second_at_change, release_first = Event(), Event(), Event()
    alter = "ALTER TABLE requests ADD COLUMN origin_kind"

    def pause_before_change(sql: str) -> None:
        if sql.startswith(alter):
            first_at_change.set()
            release_first.wait(10)

    def observe_second(sql: str) -> None:
        # The second host will try to acquire the migration lock or perform the same ALTER.
        if sql.startswith(("BEGIN IMMEDIATE", alter)):
            second_at_change.set()

    with closing(Accounts(tmp_path)) as first, closing(Accounts(tmp_path)) as second:
        first.db.set_trace_callback(pause_before_change)
        second.db.set_trace_callback(observe_second)
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(Requests, first)
            try:
                assert first_at_change.wait(10), "First host did not reach the schema migration"
                two = pool.submit(Requests, second)
                assert second_at_change.wait(10), "Second host did not start its migration"
            finally:
                release_first.set()
            writer, reader = one.result(timeout=10), two.result(timeout=10)
        member = first.create("Léa", "lea", {Permission.WISH})
        wish = writer.wish(member, "Voyage")
        assert reader.get(wish["id"])["title"] == "Voyage"
