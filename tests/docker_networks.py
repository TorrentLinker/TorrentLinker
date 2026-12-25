"""The internal Docker networks a test made itself: the only other addresses it may reach."""

import ipaddress
import json

CREATED: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []


def remember(inspected: str) -> None:
    """Allow a network just made, from `docker network inspect`; one with a way out never is."""
    for network in json.loads(inspected):
        if network["Internal"]:
            CREATED.extend(ipaddress.ip_network(c["Subnet"]) for c in network["IPAM"]["Config"])


def holds(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(address in network for network in CREATED)
