"""Stand-ins for the virtual screen and the browser of the c411 sign-in window."""

# ruff: noqa: E501 - the two programs below are kept short

import sys

import pytest

from torrentlinker import c411_browser

SCREEN = """
import os, socket, struct, sys
size = sys.argv[sys.argv.index("-geometry") + 1]; w, h = map(int, size.split("x"))
log = open({log!r}, "a", buffering=1)
print("screen", size, *[a for a in sys.argv if a in ("-nolisten", "tcp", "local", "None", "0600")], file=log)
server = socket.socket(socket.AF_UNIX); server.bind(sys.argv[sys.argv.index("-rfbunixpath") + 1]); server.listen()
wire = server.accept()[0]
def read(n):
    data = b""
    while len(data) < n:
        part = wire.recv(n - len(data))
        if not part: sys.exit()
        data += part
    return data
wire.sendall(b"RFB 003.008\\n"); read(12); wire.sendall(b"\\1\\1"); read(1); wire.sendall(bytes(4)); read(1)
wire.sendall(struct.pack(">HH16xI", w, h, 1) + b"s"); first = True
while True:
    kind = read(1)[0]
    if kind == 0: read(19)
    elif kind == 2: read(struct.unpack(">xH", read(3))[0] * 4)
    elif kind == 3:
        read(9)
        if first: wire.sendall(struct.pack(">BxHHHHHi", 0, 1, 0, 0, w, h, 0) + bytes((30, 60, 200, 0)) * (w * h)); first = False
    elif kind == 4: down, key = struct.unpack(">BxxI", read(7)); down and print("key", hex(key), file=log)
    elif kind == 5: print("pointer", *struct.unpack(">BHH", read(5)), file=log)
"""
BROWSER = """
import os, sqlite3, sys, time
folder = next(a for a in sys.argv if a.startswith("--user-data-dir=")).partition("=")[2]
print("browser", os.environ.get("TL_SECRET_VALUE"), "DISPLAY" in os.environ, sys.argv[-1], file=open({log!r}, "a"))
db = sqlite3.connect(folder + "/Default/Cookies")
db.execute("CREATE TABLE cookies (name, host_key, value, encrypted_value, expires_utc)")
db.execute("INSERT INTO cookies VALUES ('__Host-c411_session', 'c411.org', 'sess-0123456789', x'', 0)")
db.commit()
logins, asked = folder + "/Default/Login Data", {log!r} + ".answer"
filled = os.path.exists(logins)
if filled:
    db = sqlite3.connect(logins); name = db.execute("SELECT username_value FROM logins").fetchone()[0]
    print("filled", name, file=open({log!r}, "a"))
while not os.path.exists(asked): time.sleep(0.05)
never = open(asked).read() == "never"
db = sqlite3.connect(logins)
if filled: db.execute("UPDATE logins SET date_last_used=date_last_used+1")
else:
    db.execute("CREATE TABLE logins (signon_realm, username_value, password_value, blacklisted_by_user, date_last_used, date_password_modified)")
    db.execute("INSERT INTO logins VALUES ('https://c411.org/', 'Demo', 'made-up', ?, 1, 1)", (never,))
db.commit(); time.sleep(60)
"""


@pytest.fixture
def stand_ins(tmp_path, monkeypatch):
    """Programs that write what they are told to a file, whose lines this returns."""
    folder = tmp_path / "programs"
    folder.mkdir()
    log = folder / "log"
    log.touch()
    for name, code in (("Xvnc", SCREEN), ("browser", BROWSER), ("xauth", "")):
        path = folder / name
        path.write_text(f"#!{sys.executable}\n" + code.format(log=str(log)))
        path.chmod(0o755)
    monkeypatch.setenv("TL_XVNC", str(folder / "Xvnc"))
    monkeypatch.setenv("TL_BROWSER", str(folder / "browser"))
    monkeypatch.setenv("PATH", str(folder), prepend=":")
    monkeypatch.setenv("TL_SECRET_VALUE", "never passed on")
    monkeypatch.setattr(c411_browser, "isolates_itself", lambda: True)
    lines = lambda: log.read_text().splitlines()  # noqa: E731
    # The person's answer to the browser's offer to save the login: "save" or "never".
    lines.answer = lambda text: (folder / "log.answer").write_text(text)
    return lines
