"""The network guard lets a test reach the isolated networks it made, and nothing else."""

import errno
import ipaddress
import json
import socket

from tests import docker_networks


def inspected(subnet, internal):
    return json.dumps([{"Internal": internal, "IPAM": {"Config": [{"Subnet": subnet}]}}])


def test_only_an_internal_network_is_allowed(monkeypatch):
    monkeypatch.setattr(docker_networks, "CREATED", [])
    docker_networks.remember(inspected("10.213.7.0/24", True))
    docker_networks.remember(inspected("10.214.7.0/24", False))
    assert docker_networks.holds(ipaddress.ip_address("10.213.7.2"))
    assert not docker_networks.holds(ipaddress.ip_address("10.214.7.2"))
    assert not docker_networks.holds(ipaddress.ip_address("192.0.2.1"))


def test_other_addresses_stay_refused():
    with socket.socket() as sock:
        assert sock.connect_ex(("192.0.2.1", 80)) == errno.ECONNREFUSED
