"""The connection tests of the ComicVine, StashDB and TPDB keys, with stand-ins for the sites."""

import httpx
import pytest

from torrentlinker import comicvine, net
from torrentlinker.config import Settings
from torrentlinker.settings_workspace import SettingsWorkspace


class Secrets(dict):
    def get(self, name):
        return super().get(name, "")


class Setup:
    def __init__(self, adult=True):
        self.settings = Settings(adult_content=adult)
        self.secrets = Secrets({f"{group}-api-key": "saved-key" for group in GOOD})


@pytest.fixture
def site(monkeypatch):
    asked = []

    def start(reply):
        def handle(request):
            asked.append(request)
            return reply(request) if callable(reply) else reply

        monkeypatch.setattr(
            net, "client", lambda **_: httpx.Client(transport=httpx.MockTransport(handle))
        )
        return asked

    monkeypatch.setattr(comicvine, "BUDGET", comicvine.Budget())
    return start


GOOD = {
    "comicvine": {"status_code": 1, "results": []},
    "stashdb": {"data": {"me": {"id": "1"}}},
    "tpdb": {"data": []},
}
REFUSED = {
    "comicvine": httpx.Response(200, json={"status_code": 100, "error": "Invalid API Key"}),
    "stashdb": httpx.Response(200, json={"errors": [{"message": "not authorized"}], "data": None}),
    "tpdb": httpx.Response(401, json={"message": "Unauthenticated."}),
}
NAMES = {"comicvine": "ComicVine", "stashdb": "StashDB", "tpdb": "TPDB"}


@pytest.mark.parametrize("group", GOOD)
def test_a_key_is_accepted_refused_or_unanswered_and_never_repeated(site, group):
    test = SettingsWorkspace(Setup()).test_connection
    asked = site(httpx.Response(200, json=GOOD[group]))
    assert test(group, {"api_key": "typed-key"}) == {"ok": True}
    assert test(group, {}) == {"ok": True}  # the saved one when nothing is typed
    sent = [f"{r.url} {r.headers.multi_items()}" for r in asked]
    assert "typed-key" in sent[0] and "saved-key" in sent[1]
    site(REFUSED[group])
    with pytest.raises(ValueError, match=f"{NAMES[group]} refused the API key"):
        test(group, {"api_key": "typed-key"})
    for broken in (httpx.Response(500), httpx.Response(200, text="<html>typed-key")):
        site(broken)
        with pytest.raises(ValueError, match=f"{NAMES[group]} did not answer") as error:
            test(group, {"api_key": "typed-key"})
        assert "typed-key" not in str(error.value)


def test_the_adult_sites_are_only_asked_with_adult_content_on(site):
    asked = site(httpx.Response(200, json={}))
    for group in ("stashdb", "tpdb"):
        with pytest.raises(ValueError, match="Unknown connection test"):
            SettingsWorkspace(Setup(adult=False)).test_connection(group, {})
    assert asked == []


def test_a_test_counts_in_comicvines_hourly_limit(site, monkeypatch):
    site(httpx.Response(200, json=GOOD["comicvine"]))
    budget = comicvine.Budget(limit=1)
    assert comicvine.check("k", budget) is True
    with pytest.raises(ValueError, match="hourly limit"):
        comicvine.check("k", budget)
