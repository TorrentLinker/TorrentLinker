"""The built-in client's options, without libtorrent."""

import struct
from datetime import datetime
from pathlib import Path

import pytest

from torrentlinker import engine_options as eo

MONDAY = datetime(2026, 12, 28)


@pytest.mark.parametrize(
    ("start", "end", "days", "day", "hour", "inside"),
    [
        ("08:00", "20:00", "all", 28, 12, True),
        ("08:00", "20:00", "all", 28, 20, False),
        ("22:00", "06:00", "all", 28, 23, True),
        ("22:00", "06:00", "all", 28, 7, False),
        ("22:00", "06:00", "week", 28, 3, False),  # Sunday's night
        ("22:00", "06:00", "6", 28, 3, True),
        ("22:00", "06:00", "0", 28, 23, True),
        ("08:00", "20:00", "weekend", 27, 12, True),
        ("08:00", "20:00", "weekend", 28, 12, False),
        ("00:00", "00:00", "all", 28, 12, True),
    ],
)
def test_reduced_hours(start, end, days, day, hour, inside):
    assert eo.in_hours(start, end, days, MONDAY.replace(day=day, hour=hour)) is inside


def test_speeds_are_bytes():
    o = eo.complete({"down": 5, "slow": True, "slow_down": 2, "slow_up": 1})
    assert eo.speeds(o, MONDAY.replace(hour=9)) == (2048, 1024)
    assert eo.speeds(o, MONDAY.replace(hour=21)) == (5120, 0)


def test_limits():
    o = eo.complete({"ratio_on": True, "ratio": 1.5, "time_on": True, "time": 2})
    assert eo.limit_reached(o, 1.6, 0, 0) and eo.limit_reached(o, 0, 2 * 86400, 0)
    assert not eo.limit_reached({**o, "reached": "all"}, 1.6, 0, 0)
    assert not eo.limit_reached(eo.complete({}), 99, 1e9, 1e9)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("001.009.096.105 - 001.009.096.110", ("1.9.96.105", "1.9.96.110")),
        ("10.0.0.7", ("10.0.0.7", "10.0.0.7")),
        ("192.168.1.9/24", ("192.168.1.0", "192.168.1.255")),
        ("2001:db8::1", ("2001:db8::1", "2001:db8::1")),
        ("100.0.0.200-100.0.0.201", ("100.0.0.200", "100.0.0.201")),
    ],
)
def test_address_ranges(text, found):
    assert eo.address_range(text) == found


@pytest.mark.parametrize("text", ["", "hello", "10.0.0.9-10.0.0.1", "10.0.0.1-::1"])
def test_no_address_range(text):
    with pytest.raises(ValueError):
        eo.address_range(text)


def test_filter_files(tmp_path: Path):
    dat = tmp_path / "ipfilter.dat"
    dat.write_text(
        "# x\n001.002.004.000 - 001.002.004.255 , 000 , Bad\n5.0.0.1 - 5.0.0.2 , 200 , ok\n"
    )
    assert list(eo.filter_ranges(dat)) == [("1.2.4.0", "1.2.4.255")]
    ends = struct.pack(">II", 0x01020304, 0x01020308)
    for version, body in (
        (2, b"name\0" + ends),
        (3, struct.pack(">I", 1) + b"name\0" + struct.pack(">I", 1) + b"\0\0\0\0" + ends),
    ):
        binary = tmp_path / f"{version}.p2b"
        binary.write_bytes(b"\xff\xff\xff\xffP2B" + bytes([version]) + body)
        assert list(eo.filter_ranges(binary)) == [("1.2.3.4", "1.2.3.8")]
