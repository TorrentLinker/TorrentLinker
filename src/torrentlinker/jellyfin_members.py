"""Member sign-in through the Owner's configured Jellyfin server."""

from __future__ import annotations

from uuid import UUID, uuid4

import httpx

from torrentlinker import net
from torrentlinker.accounts import OWNER, Accounts
from torrentlinker.media_server_watch import Jellyfin, MediaServers


def identifier(value: object) -> str:
    try:
        return UUID(str(value)).hex
    except ValueError:
        return ""


class JellyfinMembers:
    def __init__(self, accounts: Accounts, servers: MediaServers) -> None:
        self.accounts, self.servers = accounts, servers
        self.db, self.lock = accounts.db, accounts.lock
        with self.lock, self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS jellyfin_login (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), address TEXT, server TEXT
                );
                CREATE TABLE IF NOT EXISTS jellyfin_members (
                    server TEXT NOT NULL, user TEXT NOT NULL, name TEXT NOT NULL,
                    account TEXT REFERENCES accounts(id) ON DELETE CASCADE,
                    rejected INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(server,user),
                    UNIQUE(server,account)
                );
            """)

    def address(self) -> str:
        return self.servers.state().get("jellyfin", {}).get("url", "")

    def enabled_server(self, address: str | None = None) -> str:
        addr = self.address() if address is None else address
        with self.lock:
            row = self.db.execute(
                "SELECT server FROM jellyfin_login WHERE address=?", (addr,)
            ).fetchone()
            return row[0] if row and addr else ""

    def server_id(self, address: str) -> str:
        try:
            with net.client(torrent_client=True, timeout=10, follow_redirects=False) as http:
                response = http.get(address + "/System/Info/Public")
                response.raise_for_status()
                server = identifier(response.json()["Id"])
                if server:
                    return server
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            pass
        raise ValueError("Could not identify the configured Jellyfin server.")

    def configure(self, enabled: bool) -> None:
        address = self.address()
        if enabled and not address:
            raise ValueError("Connect Jellyfin in Media servers first.")
        server = self.server_id(address) if enabled else ""
        with self.lock, self.db:
            self.db.execute("DELETE FROM jellyfin_login")
            if enabled:
                self.db.execute("INSERT INTO jellyfin_login VALUES (1,?,?)", (address, server))

    @staticmethod
    def authenticate(address: str, login: str, password: str) -> tuple[str, str, str]:
        header = {
            "Authorization": (
                'MediaBrowser Client="TorrentLinker", Device="Web", '
                f'DeviceId="{uuid4().hex}", Version="1"'
            )
        }
        try:
            with net.client(torrent_client=True, timeout=12, follow_redirects=False) as http:
                response = http.post(
                    address + "/Users/AuthenticateByName",
                    headers=header,
                    json={"Username": login, "Pw": password},
                )
                if response.status_code in {400, 401, 403}:
                    raise PermissionError
                response.raise_for_status()
                result = response.json()
                user = result["User"]
                server, uid = (
                    identifier(result.get("ServerId") or user.get("ServerId")),
                    identifier(user["Id"]),
                )
                name = str(user.get("Name") or login)[:100]
                token = result.get("AccessToken")
                if not server or not uid or not token:
                    raise ValueError
                # TorrentLinker issues its own session. End this temporary Jellyfin session.
                http.post(
                    address + "/Sessions/Logout", headers={**header, "X-Emby-Token": token}
                ).raise_for_status()
                return server, uid, name
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise ValueError("Jellyfin sign-in is unavailable.") from None

    def sign_in(self, login: str, password: str) -> str | None:
        address = self.address()
        server = self.enabled_server(address)
        if not server or not address:
            raise LookupError
        identity, user, name = self.authenticate(address, login, password)
        with self.lock, self.db:
            if identity != server or self.enabled_server() != server:
                raise PermissionError
            row = self.db.execute(
                "SELECT account,rejected FROM jellyfin_members WHERE server=? AND user=?",
                (server, user),
            ).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO jellyfin_members(server,user,name) VALUES (?,?,?)",
                    (server, user, name),
                )
                return None
            if row["rejected"] or (row["account"] and self.accounts.actor(row["account"]) is None):
                raise PermissionError
            account = row["account"]
            if account:
                # A Seerr invite is consumed on first authenticated sign-in.
                self.accounts.finish_external_invitation(account)
            return account

    def state(self) -> dict:
        server = self.enabled_server()
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM jellyfin_members WHERE server=? ORDER BY name", (server,)
            ).fetchall()
        return {
            "enabled": bool(server),
            "configured": bool(self.address()),
            "pending": [
                {"id": r["user"], "name": r["name"]}
                for r in rows
                if not r["account"] and not r["rejected"]
            ],
            "linked": {
                r["account"]: {"id": r["user"], "name": r["name"]} for r in rows if r["account"]
            },
        }

    def choices(self) -> list[dict[str, str]]:
        for source, _ in self.servers.sources():
            if isinstance(source, Jellyfin):
                users, _scope = source.users()
                return [
                    {"id": identifier(u["id"]), "name": u["name"]}
                    for u in users
                    if identifier(u["id"])
                ]
        return []

    def review(self, user: str, approve: bool) -> None:
        server = self.enabled_server()
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT * FROM jellyfin_members WHERE server=? AND user=?", (server, user)
            ).fetchone()
            if not row or row["account"] or row["rejected"]:
                raise ValueError("This request is no longer pending.")
            if not approve:
                self.db.execute(
                    "UPDATE jellyfin_members SET rejected=1 WHERE server=? AND user=?",
                    (server, user),
                )
                return
            account = uuid4().hex
            self.accounts.insert_member(account, row["name"], account)
            self.db.execute(
                "UPDATE jellyfin_members SET account=? WHERE server=? AND user=?",
                (account, server, user),
            )

    def link(self, account: str, user: str) -> None:
        server = self.enabled_server()
        choices = {u["id"]: u["name"] for u in self.choices()} if user else {}
        if not server or (user and user not in choices):
            raise ValueError("Choose a user from the connected Jellyfin server.")
        with self.lock, self.db:
            if (
                account == OWNER
                or not self.db.execute("SELECT 1 FROM accounts WHERE id=?", (account,)).fetchone()
            ):
                raise ValueError("Choose a Member.")
            if server != self.enabled_server():
                raise ValueError("The Jellyfin connection changed.")
            row = self.db.execute(
                "SELECT account FROM jellyfin_members WHERE server=? AND user=?", (server, user)
            ).fetchone()
            if row and row[0] and row[0] != account:
                raise ValueError("This Jellyfin user is already linked to a Member.")
            self.db.execute(
                "DELETE FROM jellyfin_members WHERE server=? AND account=?", (server, account)
            )
            if user:
                self.db.execute(
                    "INSERT OR REPLACE INTO jellyfin_members(server,user,name,account) "
                    "VALUES (?,?,?,?)",
                    (server, user, choices[user], account),
                )

    def import_link(self, account: str, server: str, user: str, name: str) -> bool:
        """Attach a Source identity in the transaction recording the Import decision."""
        server, user = identifier(server), identifier(user)
        if account == OWNER or not server or not user:
            return False
        linked = self.db.execute(
            "INSERT INTO jellyfin_members(server,user,name,account) SELECT ?,?,?,? "
            "WHERE EXISTS(SELECT 1 FROM accounts WHERE id=?) AND NOT EXISTS("
            " SELECT 1 FROM jellyfin_members WHERE server=? AND account=? AND user<>?) "
            "ON CONFLICT(server,user) DO UPDATE SET account=excluded.account "
            "WHERE rejected=0 AND (account IS NULL OR account=excluded.account)",
            (server, user, name[:100], account, account, server, account, user),
        )
        return linked.rowcount > 0
