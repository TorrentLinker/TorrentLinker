"""L10 disposable native Ergo server and synthetic IRC announcer."""

from __future__ import annotations

import json
import os
import queue
import re
import socket
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path

import release_sandbox as sandbox
from release_completion_client import checked

CHANNEL = "#tl-announce"
PORT = 6667


class Peer:
    """One registered client. Answer PING even while the test waits on torrent activity."""

    def __init__(self, host: str, nick: str) -> None:
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,20}", nick):
            raise ValueError("Invalid fixture nickname")
        self.nick = nick
        self.sock = socket.create_connection((host, PORT), timeout=5)
        self.sock.settimeout(None)
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.writer = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.write(f"NICK {nick}")
            self.write(f"USER {nick} 0 * :Release fixture")
            self._until("001")
            self.write(f"JOIN {CHANNEL}")
            self._until("366")
        except BaseException:
            self.close()
            raise

    def write(self, line: str) -> None:
        with self.writer:
            self.sock.sendall((line + "\r\n").encode())

    def _read(self) -> None:
        try:
            with self.sock.makefile("rb") as stream:
                for raw in stream:
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("PING "):
                        self.write("PONG " + line[5:])
                    else:
                        self.lines.put(line)
        except OSError:
            pass
        finally:
            self.lines.put(None)

    def close(self) -> None:
        with suppress(OSError):
            self.write("QUIT :fixture disconnect")
        with suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()
        self.reader.join(timeout=3)

    def _next(self, deadline: float) -> tuple[str, str, str]:
        try:
            line = self.lines.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            raise TimeoutError("IRC fixture timed out awaiting a server reply") from None
        if line is None:
            raise ConnectionError("The IRC fixture connection closed")
        prefix, _, body = line.partition(" ") if line.startswith(":") else ("", "", line)
        command, _, params = body.partition(" ")
        # 422 means the stock server has no MOTD; registration already succeeded.
        if command == "ERROR" or (
            command.isdecimal() and 400 <= int(command) < 600 and command != "422"
        ):
            raise ConnectionError(f"Native IRC server rejected a fixture command ({command})")
        return prefix.lstrip(":").split("!", 1)[0], command, params

    def _until(self, command: str) -> None:
        end = time.monotonic() + 15
        while self._next(end)[1] != command:
            pass

    def wait_member(self, nick: str, timeout: float) -> None:
        end = time.monotonic() + timeout
        self.write(f"NAMES {CHANNEL}")
        # A JOIN before 366 is covered by the fresh names reply or its following events.
        found = False
        while True:
            sender, command, params = self._next(end)
            if command == "353":
                names = params.partition(" :")[2].split()
                found |= nick.casefold() in {v.lstrip("~&@%+").casefold() for v in names}
            elif command == "366":
                if found:
                    return
                break
        while True:
            sender, command, params = self._next(end)
            if (
                command == "JOIN"
                and sender.casefold() == nick.casefold()
                and params.lstrip(":").split()[0] == CHANNEL
            ):
                return

    def receive(self, timeout: float = 15) -> tuple[str, str]:
        end = time.monotonic() + timeout
        while True:
            sender, command, params = self._next(end)
            target, _, text = params.partition(" :")
            if command == "PRIVMSG" and target == CHANNEL:
                return sender, text


class Announcer:
    channel = CHANNEL
    port = PORT
    nick = "tl-announcer"

    def __init__(self, case: Path, instance: str, cid: str) -> None:
        self.case, self.instance, self.cid = case, instance, cid
        self.host = ""
        self.generation = 1
        self.bot: Peer | None = None

    def spec(self) -> dict:
        mounts = {"/ircd": self.case / "irc", **sandbox.runtime_mounts(self.case, "irc")}
        spec = checked(self.cid, self.instance, mounts)
        if (
            spec["Config"]["Image"] != sandbox.ERGO
            or spec["Image"] != sandbox.ERGO_DIGEST
            or spec["Config"]["Labels"].get("tl.scenario") != self.case.name
            or {m["Destination"] for m in spec["Mounts"]} != set(mounts)
        ):
            raise ValueError("Unexpected IRC image, case or storage")
        return spec

    def connect(self) -> None:
        if self.bot is None:
            self.host = self.spec()["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
            self.bot = Peer(self.host, self.nick)

    def disconnect(self) -> None:
        if self.bot:
            self.bot.close()
            self.bot = None

    def restart(self) -> None:
        self.disconnect()
        self.spec()
        sandbox.run("docker", "restart", self.cid)
        sandbox.wait(["irc"], seconds=30, instances={"irc": self.instance})
        self.connect()
        self.generation += 1

    def send(self, line: str) -> float:
        return self.burst([line])[0]

    def burst(self, lines: Sequence[str]) -> list[float]:
        if not self.bot:
            raise ConnectionError("The synthetic announcer is disconnected")
        if isinstance(lines, str) or not 1 <= len(lines) <= 12:
            raise ValueError("Send one to twelve IRC announcements")
        commands = [f"PRIVMSG {CHANNEL} :{line}" for line in lines]
        if any(not line or any(c in line for c in "\r\n\x00") for line in lines) or any(
            len(cmd.encode()) > 510 for cmd in commands
        ):
            raise ValueError("Invalid IRC announcement")
        receipts = []
        for cmd in commands:
            receipts.append(time.monotonic())
            self.bot.write(cmd)
        return receipts

    def wait_member(self, nick: str, timeout: float = 30) -> None:
        if not self.bot:
            raise ConnectionError("The synthetic announcer is disconnected")
        self.bot.wait_member(nick, timeout)

    @contextmanager
    def listener(self, nick: str) -> Iterator[Peer]:
        self.spec()
        peer = Peer(self.host, nick)
        try:
            yield peer
        finally:
            peer.close()


@contextmanager
def fixture(case: Path, instance: str = "l10-irc") -> Iterator[Announcer]:
    cases = Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
    if (
        case != case.resolve()
        or case.parent != cases
        or not case.is_dir()
        or not re.fullmatch(r"l10-irc(?:-[a-z0-9-]+)?", instance)
    ):
        raise ValueError("Use a fresh direct child of the release scenarios directory")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("Ergo requires the labelled internal release network")
    data = case / "irc"
    runtime = sandbox.runtime_mounts(case, "irc")
    if any(p != p.resolve() for p in (data, *runtime.values())):
        raise ValueError("Use only this case's own IRC mounts")
    data.mkdir(mode=0o700)
    for path in runtime.values():
        path.mkdir(parents=True, exist_ok=False)
        path.chmod(0o1777)
    cid = sandbox.run(*sandbox.command("irc", case, instance=instance))
    irc = Announcer(case, instance, cid)
    try:
        irc.spec()
        sandbox.wait(["irc"], seconds=30, instances={"irc": instance})
        irc.connect()
        yield irc
    finally:
        irc.disconnect()
        irc.spec()
        sandbox.run("docker", "rm", "-f", cid)
