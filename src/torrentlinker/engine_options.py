"""The built-in client's options, as its settings card names them, and libtorrent's names for them.

Plain values only: they travel as JSON to the engine's process, which imports nothing of the app.
Sizes and speeds are in KiB, times in the unit the card shows; 0 means unlimited.
"""

from __future__ import annotations

import ipaddress
import re
import struct
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    # Files
    "start_stopped": False,
    "incomplete": False,
    "incomplete_path": "",
    "preallocate": False,
    "recheck_done": False,
    "merge_trackers": True,
    "excluded_names": "",
    "copy_torrents": "",
    "watched": "",
    # Connections
    "protocol": "both",  # both | tcp | utp
    "open_port": True,
    "connections": 500,
    "connections_torrent": 100,
    "slots": 20,
    "slots_torrent": 4,
    "ip_filter": "",
    "banned": "",
    # Speed
    "down": 0,
    "up": 0,
    "slow": False,
    "slow_down": 10240,
    "slow_up": 2048,
    "slow_from": "08:00",
    "slow_to": "20:00",
    "slow_days": "all",  # all | week | weekend | 0 (Monday) to 6
    "limit_utp": True,
    "limit_overhead": False,
    "limit_lan": False,
    # Queue
    "queue": False,
    "active_down": 3,
    "active_up": 10,
    "active_all": 15,
    "ignore_slow": True,
    "checks": 1,
    # Seeding limits
    "ratio_on": False,
    "ratio": 2.0,
    "time_on": False,
    "time": 14,
    "idle_on": False,
    "idle": 7,
    "reached": "any",  # any | all
    "then": "stop",  # stop | remove | trash | super
    # Privacy. The tracker alone says who has a torrent, unless the owner wants more.
    "dht": False,
    "pex": False,
    "lsd": False,
    "encryption": "allow",  # allow | require | off
    "anonymous": False,
    "extra_trackers": "",
}

ADVANCED: dict[str, Any] = {
    "aio_threads": 10,
    "hashing_threads": 1,
    "file_pool_size": 40,
    "checking_mem_usage": 256,
    "max_queued_disk_bytes": 100,  # MiB
    "disk_io_read_mode": "cache",
    "disk_io_write_mode": "cache",
    "save_interval": 1,  # minutes; this module's own
    "connection_speed": 30,
    "listen_queue_size": 5,
    "outgoing_port": 0,
    "num_outgoing_ports": 0,
    "send_socket_buffer_size": 0,  # KiB
    "recv_socket_buffer_size": 0,  # KiB
    "peer_dscp": 1,
    "upnp_lease_duration": 3600,
    "mixed_mode_algorithm": "peer",
    "seeding_outgoing_connections": True,
    "allow_multiple_connections_per_ip": False,
    "no_connect_privileged_ports": False,
    "send_buffer_watermark": 500,  # KiB
    "send_buffer_low_watermark": 10,  # KiB
    "send_buffer_watermark_factor": 50,
    "choking_algorithm": "fixed",
    "seed_choking_algorithm": "robin",
    "suggest_mode": False,
    "max_out_request_queue": 1500,
    "max_allowed_in_request_queue": 2000,
    "announce_ip": "",
    "announce_port": 0,
    "max_concurrent_http_announces": 50,
    "stop_tracker_timeout": 3,
    "announce_to_all_trackers": False,
    "announce_to_all_tiers": False,
    "validate_https_trackers": True,
    "ssrf_mitigation": True,
    "peer_turnover": 4,
    "peer_turnover_cutoff": 90,
    "peer_turnover_interval": 300,
    "dht_bootstrap_nodes": "dht.libtorrent.org:25401",
}
KIB = {
    "send_socket_buffer_size",
    "recv_socket_buffer_size",
    "send_buffer_watermark",
    "send_buffer_low_watermark",
}
WORDS: dict[str, dict[str, int]] = {
    "disk_io_read_mode": {"cache": 0, "direct": 2},
    "disk_io_write_mode": {"cache": 0, "direct": 2, "through": 3},
    "mixed_mode_algorithm": {"tcp": 0, "peer": 1},
    "choking_algorithm": {"fixed": 0, "rate": 2},
    "seed_choking_algorithm": {"robin": 0, "fast": 1, "leech": 2},
    "encryption": {"require": 0, "allow": 1, "off": 2},
}


def complete(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Every option, those never touched at their default value."""
    advanced = {**ADVANCED, **(settings.get("advanced") or {})}
    return {**DEFAULTS, **settings, "advanced": advanced}


def lines(text: str) -> list[str]:
    return [line.strip() for line in str(text).splitlines() if line.strip()]


def libtorrent_settings(o: Mapping[str, Any]) -> dict[str, Any]:
    """What libtorrent itself applies, from `complete` options."""
    unlimited = -1  # libtorrent's word for it, except for speeds
    queue = o["queue"]
    crypt = WORDS["encryption"][o["encryption"]]
    tcp, utp = o["protocol"] != "utp", o["protocol"] != "tcp"
    found: dict[str, Any] = {
        "enable_dht": o["dht"],
        "enable_lsd": o["lsd"],
        "enable_incoming_tcp": tcp,
        "enable_outgoing_tcp": tcp,
        "enable_incoming_utp": utp,
        "enable_outgoing_utp": utp,
        "in_enc_policy": crypt,
        "out_enc_policy": crypt,
        "anonymous_mode": o["anonymous"],
        "connections_limit": o["connections"] or 2**31 - 1,
        "unchoke_slots_limit": o["slots"] or unlimited,
        "rate_limit_ip_overhead": o["limit_overhead"],
        # The filter is for members: it must not cut the owner off from a tracker in silence.
        "apply_ip_filter_to_trackers": False,
        "active_downloads": (o["active_down"] or unlimited) if queue else unlimited,
        "active_seeds": (o["active_up"] or unlimited) if queue else unlimited,
        "active_limit": (o["active_all"] or unlimited) if queue else unlimited,
        "active_checking": unlimited,  # the engine counts its checks itself
        "active_tracker_limit": unlimited,
        "active_dht_limit": unlimited if not queue else 88,
        "active_lsd_limit": unlimited if not queue else 60,
        "dont_count_slow_torrents": o["ignore_slow"],
        "auto_manage_interval": 5,
        "auto_manage_startup": 60,
    }
    for name, value in o["advanced"].items():
        if name == "save_interval" or name not in ADVANCED:
            continue
        if name in WORDS:
            value = WORDS[name][value]
        elif name in KIB:
            value = int(value) * 1024
        elif name == "max_queued_disk_bytes":
            value = int(value) * 1024 * 1024
        elif name == "suggest_mode":
            value = int(bool(value))
        found[name] = value
    return found


def slow_hours(o: Mapping[str, Any], now: datetime) -> bool:
    """Whether the card's hours ask for the reduced speed now."""
    return bool(o["slow"] and in_hours(o["slow_from"], o["slow_to"], o["slow_days"], now))


def speeds(o: Mapping[str, Any], now: datetime, chosen: bool | None = None) -> tuple[int, int]:
    """Bytes per second allowed now, down and up; 0 for no limit. `chosen`: the reduced speed
    asked for, or refused, by hand."""
    slow = slow_hours(o, now) if chosen is None else chosen
    down, up = (o["slow_down"], o["slow_up"]) if slow else (o["down"], o["up"])
    return int(down) * 1024, int(up) * 1024


def in_hours(start: str, end: str, days: str, now: datetime) -> bool:
    """Whether `now` is between two hours of the chosen days. A night belongs to its evening."""
    at, first, last = now.strftime("%H:%M"), start[:5], end[:5]
    if first == last:
        day = now  # the whole day
    elif first < last:
        if not first <= at < last:
            return False
        day = now
    elif at >= first:
        day = now
    elif at < last:
        day = now - timedelta(days=1)
    else:
        return False
    return {"all": True, "week": day.weekday() < 5, "weekend": day.weekday() >= 5}.get(
        days, str(day.weekday()) == days
    )


def limit_reached(o: Mapping[str, Any], ratio: float, seeded: float, idle: float) -> bool:
    """Whether a torrent has shared enough. `seeded` and `idle` are in seconds."""
    asked = [
        reached
        for on, reached in (
            (o["ratio_on"], ratio >= o["ratio"]),
            (o["time_on"], seeded >= o["time"] * 86400),
            (o["idle_on"], idle >= o["idle"] * 86400),
        )
        if on
    ]
    return bool(asked) and (all(asked) if o["reached"] == "all" else any(asked))


# Blocked addresses ---------------------------------------------------------------------------

Range = tuple[str, str]


def address_range(text: str) -> Range:
    """One address, a network (10.0.0.0/8) or two addresses (10.0.0.1-10.0.0.9)."""
    text = text.strip()
    if "/" in text:
        network = ipaddress.ip_network(text, strict=False)
        return str(network[0]), str(network[-1])
    first, _, last = text.partition("-")
    # eMule lists pad their numbers (001.009.096.105), which ip_address refuses.
    ends = [
        ipaddress.ip_address(re.sub(r"(?<![\d:a-fA-F])0+(?=\d)", "", part.strip()))
        for part in (first, last or first)
    ]
    if ends[0].version != ends[1].version or int(ends[0]) > int(ends[1]):
        raise ValueError(text)
    return str(ends[0]), str(ends[1])


def filter_ranges(path: Path) -> Iterator[Range]:
    """The addresses a .dat (eMule), .p2p (PeerGuardian text) or .p2b (its binary) list blocks."""
    data = path.read_bytes()
    if data[:7] == b"\xff\xff\xff\xffP2B":
        yield from _p2b(data)
        return
    for line in data.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "//")):
            continue
        if path.suffix.lower() == ".dat":
            text, _, rest = line.partition(",")
            level = rest.partition(",")[0].strip()
            if level.isdigit() and int(level) > 127:
                continue  # eMule: above 127, the address is allowed
        else:
            text = line.rpartition(":")[2]
        try:
            yield address_range(text)
        except ValueError:
            continue  # one bad line must not lose the others


def _p2b(data: bytes) -> Iterator[Range]:
    version, at = data[7], 8
    if version == 3:
        (names,) = struct.unpack_from(">I", data, at)
        at += 4
        for _ in range(names):
            at = data.index(b"\0", at) + 1
        at += 4
        step, skipped = 12, 4
    elif version in (1, 2):
        step, skipped = 8, 0
    else:
        raise ValueError("unknown .p2b version")
    while at < len(data):
        if version != 3:
            at = data.index(b"\0", at) + 1
        if at + step > len(data):
            return
        first, last = struct.unpack_from(">II", data, at + skipped)
        at += step
        if first <= last:
            yield str(ipaddress.IPv4Address(first)), str(ipaddress.IPv4Address(last))
