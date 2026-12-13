"""The desktop's Usenet and IRC cards of Connections: the same operations as the HTTP routes, run
on the Setup and the feed control. Fakes on 127.0.0.1 only; nothing reaches a real client or
network."""

# ruff: noqa: F811
from __future__ import annotations

import pytest

from tests.fake_irc import FakeIrc
from tests.fake_usenet import FakeSabnzbd, reach_local_fakes
from tests.test_follows import world  # noqa: F401 - the fixture
from torrentlinker.connections_panel import ConnectionsPanel


def test_the_desktop_adds_tests_and_removes_a_usenet_client_and_saves_an_indexers_irc(
    world, monkeypatch
):
    reach_local_fakes(monkeypatch, world.indexers.handler)
    sab, irc = FakeSabnzbd(), FakeIrc()
    control = world.service.feed_control
    control.irc.backoff = (0.05, 0.2)
    panel = ConnectionsPanel(world.setup, control)
    try:
        added = panel.request(
            "usenet-clients",
            {"name": "Sab", "kind": "sabnzbd", "host": sab.url, "api_key": sab.KEY},
            "POST",
        )
        row = panel.request("usenet-clients")["clients"][0]
        assert row["id"] == added["id"] and row["has_api_key"] and sab.KEY not in str(row)
        assert panel.request(f"usenet-clients/{row['id']}/test", {}, "POST")["version"]
        panel.request(f"usenet-clients/{row['id']}", {"enabled": False}, "POST")
        assert panel.request("usenet-clients")["clients"][0]["enabled"] is False
        panel.request(f"usenet-clients/{row['id']}/remove", {}, "POST")
        assert panel.request("usenet-clients")["clients"] == []

        saved = panel.request(
            "indexers/nebula/irc",
            {
                "enabled": True,
                "server": "127.0.0.1",
                "port": irc.port,
                "tls": False,
                "nick": "tl_user",
                "channel": "#announce",
            },
            "POST",
        )
        assert saved["settings"]["enabled"] and irc.wait_for("JOIN #announce")
        assert panel.request("irc")["indexers"]["nebula"]["settings"]["server"] == "127.0.0.1"
        with pytest.raises(ValueError, match="Web UI only"):
            panel.request("webhooks")
    finally:
        control.irc.close()
        sab.close()
        irc.close()
