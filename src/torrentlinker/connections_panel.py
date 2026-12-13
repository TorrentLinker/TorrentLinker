"""The Usenet and IRC cards of Connections on the desktop: the same operations as
`/api/usenet-clients*`, `/api/irc` and `/api/indexers/{id}/irc`, called on the Setup and the
feed control instead of over HTTP. Webhooks, Subtitles and Media servers belong to the Web UI and
Docker server (their workers and Médias run there), so the desktop does not offer them."""

from __future__ import annotations

from typing import Any

from torrentlinker.irc_announce import IrcEntry
from torrentlinker.usenet_clients import UsenetClientEntry, UsenetClients


class ConnectionsPanel:
    def __init__(self, setup: Any, feed_control: Any) -> None:
        self.setup = setup
        self.feed_control = feed_control

    def request(self, path: str, body: dict[str, Any] | None = None, method: str = "GET") -> Any:
        body = body or {}
        parts = path.strip("/").split("/")
        if parts == ["irc"]:
            # Standalone settings can still list and edit Indexers without an IRC listener.
            return {"indexers": self.feed_control.irc.views() if self.feed_control else {}}
        if len(parts) == 3 and parts[0] == "indexers" and parts[2] == "irc":
            if self.feed_control is None:
                raise ValueError("IRC settings require the feed service.")
            if method == "GET":
                return self.feed_control.irc.view(parts[1])
            entry = IrcEntry(**body)
            return self.feed_control.irc.save(parts[1], entry.model_dump(exclude_none=True))
        if parts[0] == "usenet-clients":
            return self._usenet(parts[1:], body, method)
        raise ValueError("This setting is available in the Web UI only.")

    def _usenet(self, parts: list[str], body: dict[str, Any], method: str) -> Any:
        clients = UsenetClients(self.setup)
        if not parts:
            if method == "GET":
                return {"clients": clients.rows()}
            return clients.add(UsenetClientEntry(**body))
        if parts == ["probe"]:
            return clients.probe(UsenetClientEntry(**body))
        identifier = parts[0]
        action = parts[1] if len(parts) > 1 else ""
        if action == "":
            return clients.update(identifier, UsenetClientEntry(**body))
        if action == "probe":
            return clients.probe(UsenetClientEntry(**body), identifier)
        if action == "test":
            return clients.test(identifier)
        if action == "remove":
            clients.remove(identifier)
            return {"ok": True}
        raise ValueError("Unknown Usenet operation.")
