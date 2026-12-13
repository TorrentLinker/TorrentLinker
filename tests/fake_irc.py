"""A local fake IRC server on 127.0.0.1 and a free port: nothing here reaches a real network.

It welcomes a client that sends NICK and USER, confirms JOIN, records every line it receives, and
sends channel lines (announces) and drops connections on demand."""

from __future__ import annotations

import socket
import threading
import time


class FakeIrc:
    def __init__(self, channel: str = "#announce"):
        self.channel = channel
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.clients: list[socket.socket] = []
        self.received: list[str] = []
        self.connections = 0
        self.closed = threading.Event()
        self.threads = [threading.Thread(target=self._accept, daemon=True)]
        self.threads[0].start()

    def _accept(self) -> None:
        while not self.closed.is_set():
            try:
                client, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            self.connections += 1
            self.clients.append(client)
            thread = threading.Thread(target=self._serve, args=(client,), daemon=True)
            self.threads.append(thread)
            thread.start()

    def _serve(self, client: socket.socket) -> None:
        client.settimeout(0.2)
        buffer, nick = b"", "nick"
        while not self.closed.is_set():
            try:
                data = client.recv(4096)
            except TimeoutError:
                continue
            except OSError:
                return
            if not data:
                return
            buffer += data
            *lines, buffer = buffer.split(b"\n")
            for raw in lines:
                line = raw.decode().strip()
                self.received.append(line)
                verb, _, rest = line.partition(" ")
                if verb == "NICK":
                    nick = rest
                elif verb == "USER":
                    self.say(client, f":irc.test 001 {nick} :Welcome")
                elif verb == "JOIN":
                    self.say(client, f":{nick}!u@h JOIN {rest.split(' ')[0]}")
                elif verb == "PING":
                    self.say(client, f":irc.test PONG irc.test {rest}")

    @staticmethod
    def say(client: socket.socket, line: str) -> None:
        try:
            client.sendall(line.encode() + b"\r\n")
        except OSError:
            pass

    def announce(self, text: str, nick: str = "AnnounceBot") -> None:
        for client in list(self.clients):
            self.say(client, f":{nick}!bot@tracker PRIVMSG {self.channel} :{text}")

    def invite(self) -> None:
        for client in list(self.clients):
            self.say(client, f":Bot!bot@tracker INVITE nick {self.channel}")

    def drop(self) -> None:
        for client in self.clients:
            try:
                client.close()
            except OSError:
                pass
        self.clients.clear()

    def wait_for(self, text: str, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(text in line for line in self.received):
                return True
            time.sleep(0.02)
        return False

    def close(self) -> None:
        self.closed.set()
        self.drop()
        self.sock.close()
        for thread in self.threads:
            thread.join(timeout=2)
