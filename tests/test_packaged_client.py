"""The desktop installers carry the built-in Torrent Client, with the licences of its libraries."""

import importlib.util
import platform
import sys
import tomllib
from pathlib import Path

import pytest

from torrentlinker import builtin_host

ROOT = Path(__file__).resolve().parents[1]


def test_every_installer_is_built_with_it_and_its_licences() -> None:
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert "client" in extras["optional-dependencies"]["package"][0]
    spec = (ROOT / "packaging/torrentlinker.spec").read_text()
    assert 'metadata.version("libtorrent")' in spec and "libtorrent.txt" in spec
    licences = (ROOT / "docs/licences/libtorrent.txt").read_text()
    for name in ("Arvid Norberg", "Boost Software", "usrsctp", "Cisco", "Podobry"):
        assert name in licences
    assert "Mozilla Public License" in licences and "Apache License" in licences


@pytest.mark.parametrize(("version", "offered"), [("14.7.1", False), ("15.0", True), ("", False)])
def test_a_mac_too_old_for_it_is_not_offered_it(monkeypatch, version, offered) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "mac_ver", lambda: (version, ("", "", ""), "arm64"))
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    assert builtin_host.available() is offered


def test_the_check_of_a_packaged_app_starts_it() -> None:
    pytest.importorskip("libtorrent")
    from torrentlinker.app import _check_packaged_client

    _check_packaged_client()
