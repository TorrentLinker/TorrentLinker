"""The daily log files: one per day, 14 days, 50 MB, oldest deleted first (ADR-0038)."""

import logging
from datetime import date, datetime, timedelta

from torrentlinker import journal_logs
from torrentlinker.journal_logs import DailyFileHandler, log_files, prune, read_records


def day_file(directory, day, size=10):
    path = directory / f"torrentlinker-{day.isoformat()}.log"
    path.write_text("x" * size)
    return path


def record(message, level=logging.INFO, name="torrentlinker.test"):
    return logging.LogRecord(name, level, __file__, 1, message, None, None)


def test_the_handler_writes_one_file_per_local_day(tmp_path):
    now = [datetime(2026, 12, 17, 23, 59, 0).timestamp()]
    handler = DailyFileHandler(tmp_path, clock=lambda: now[0])
    handler.handle(record("late"))
    now[0] = datetime(2026, 12, 18, 0, 0, 30).timestamp()
    handler.handle(record("early"))
    handler.close()
    assert [p.name for _, p in log_files(tmp_path)] == [
        "torrentlinker-2026-12-17.log",
        "torrentlinker-2026-12-18.log",
    ]
    assert "late" in (tmp_path / "torrentlinker-2026-12-17.log").read_text()
    assert "early" in (tmp_path / "torrentlinker-2026-12-18.log").read_text()


def test_files_older_than_14_days_are_deleted_when_a_day_starts(tmp_path):
    today = date(2026, 12, 17)
    for age in range(0, 20):
        day_file(tmp_path, today - timedelta(days=age))
    (tmp_path / "notes.txt").write_text("not a log: never touched")
    now = datetime(2026, 12, 17, 9, 0).timestamp()
    handler = DailyFileHandler(tmp_path, clock=lambda: now)
    handler.handle(record("hello"))
    handler.close()
    days = [d for d, _ in log_files(tmp_path)]
    assert days[0] == today - timedelta(days=13) and days[-1] == today and len(days) == 14
    assert (tmp_path / "notes.txt").exists()


def test_the_oldest_files_go_first_above_the_size_limit_and_today_stays(tmp_path):
    today = date(2026, 12, 17)
    sizes = {today - timedelta(days=i): 20 for i in range(5)}
    for day, size in sizes.items():
        day_file(tmp_path, day, size)
    prune(tmp_path, today, max_bytes=50)  # 5 x 20 = 100 bytes: three of the oldest go
    assert [d for d, _ in log_files(tmp_path)] == [today - timedelta(days=1), today]
    day_file(tmp_path, today, 500)
    prune(tmp_path, today, max_bytes=50)
    assert [d for d, _ in log_files(tmp_path)] == [today]  # today is never deleted


def test_a_single_day_above_the_limit_keeps_its_newest_half(tmp_path, monkeypatch):
    monkeypatch.setattr(journal_logs, "PRUNE_EVERY", 100)
    now = datetime(2026, 12, 17, 9, 0).timestamp()
    handler = DailyFileHandler(tmp_path, max_bytes=2000, clock=lambda: now)
    for number in range(200):
        handler.handle(record(f"line {number:04d} " + "y" * 40))
    handler.close()
    text = (tmp_path / "torrentlinker-2026-12-17.log").read_text()
    assert len(text.encode()) <= 2000 + 200
    assert "line 0199" in text and "line 0000" not in text
    assert text.startswith("2026-")  # cut on a line boundary


def test_records_come_back_oldest_first_with_their_traceback(tmp_path):
    (tmp_path / "torrentlinker-2026-12-17.log").write_text(
        "2026-12-17 10:00:00,123 INFO torrentlinker.a: first\n"
        "2026-12-17 10:00:05,000 ERROR torrentlinker.b: boom\n"
        "Traceback (most recent call last):\n"
        '  File "x.py", line 1, in f\n'
        "ValueError: bad\n"
        "2026-12-17 10:00:06,000 WARNING torrentlinker.c: later\n"
    )
    records = read_records(tmp_path)
    assert [r.level for r in records] == ["INFO", "ERROR", "WARNING"]
    assert (
        records[1].message.startswith("boom\nTraceback") and "ValueError: bad" in records[1].message
    )
    assert records[0].at < records[1].at


def test_erase_removes_the_files_and_the_handler_opens_a_new_one(tmp_path):
    root = logging.getLogger()
    handler = journal_logs.setup_file_logging(tmp_path, stderr=False)
    try:
        logging.getLogger("torrentlinker.test").warning("before")
        assert log_files(tmp_path)
        journal_logs.erase(tmp_path)
        assert not log_files(tmp_path)
        logging.getLogger("torrentlinker.test").warning("after")
        assert "after" in journal_logs.read_text(tmp_path)
        assert "before" not in journal_logs.read_text(tmp_path)
    finally:
        root.removeHandler(handler)
        handler.close()
