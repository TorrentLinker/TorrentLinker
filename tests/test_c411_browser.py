"""The ordinary browser window of the c411 sign-in, with a stand-in browser: nothing is opened."""

import hashlib
import json
import os
import sqlite3
import sys
import time

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from torrentlinker import c411_browser as module
from torrentlinker import net
from torrentlinker.c411_browser import BrowserError, LoginBrowser, read_session

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux only")


def hidden(value, host="c411.org", digest=True):
    data = (hashlib.sha256(host.encode()).digest() if digest else b"") + value.encode()
    pad = 16 - len(data) % 16
    seal = Cipher(algorithms.AES(module._KEY), modes.CBC(b" " * 16)).encryptor()
    return b"v10" + seal.update(data + bytes([pad]) * pad) + seal.finalize()


def profile(folder, rows, place="Default"):
    (folder / place).mkdir(parents=True)
    db = sqlite3.connect(folder / place / "Cookies")
    db.execute("CREATE TABLE cookies (name, host_key, value, encrypted_value, expires_utc)")
    db.executemany("INSERT INTO cookies VALUES (?,?,?,?,?)", rows)
    db.commit()
    db.close()


@pytest.mark.parametrize("place", ["Default", "Default/Network"])
@pytest.mark.parametrize("digest", [True, False])
def test_the_session_is_read_from_the_profile(tmp_path, place, digest):
    ends = int((1800000000 + 11644473600) * 1e6)
    rows = [
        ("__Host-c411_session", "c411.org", "", hidden("session-value", digest=digest), ends),
        ("__csrf", "c411.org", "", hidden("csrf-value", digest=digest), 0),
        ("__Host-c411_session", "evil.example", "", hidden("other", "evil.example"), ends),
    ]
    profile(tmp_path, rows, place)
    found = read_session(tmp_path)
    assert (found.session, found.csrf, found.expires) == ("session-value", "csrf-value", 1800000000)
    assert [p.name for p in tmp_path.iterdir()] == ["Default"]  # no copy stays


def test_an_absent_unreadable_or_foreign_cookie_is_no_session(tmp_path):
    assert read_session(tmp_path) is None
    profile(tmp_path, [("__Host-c411_session", "c411.org", "", b"v11" + b"x" * 32, 0)])
    assert read_session(tmp_path) is None
    (tmp_path / "Default/Cookies").write_bytes(b"half a file")
    assert read_session(tmp_path) is None


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    """A program that notes how it was started, then waits like a window."""
    path = tmp_path / "browser"
    path.write_text(
        f"#!{sys.executable}\nimport json,sys,time\n"
        f"open({str(tmp_path / 'started')!r},'w').write(json.dumps(sys.argv[1:]))\ntime.sleep(30)\n"
    )
    path.chmod(0o755)
    monkeypatch.setenv("TL_BROWSER", str(path))

    def arguments():
        started = tmp_path / "started"
        deadline = time.time() + 10
        while (not started.exists() or not started.read_text()) and time.time() < deadline:
            time.sleep(0.02)
        return json.loads(started.read_text())

    return arguments


def test_the_browser_is_never_driven_and_leaves_nothing(stand_in):
    window = LoginBrowser()
    try:
        arguments = stand_in()
        assert arguments[-1] == "https://c411.org/login"
        words = " ".join(arguments).lower()
        for driven in ("remote-debugging", "automation", "headless", "user-agent", "webdriver"):
            assert driven not in words
        assert window.open and window.session() is None
        assert os.stat(window.profile).st_mode & 0o077 == 0
    finally:
        window.close()
    assert not window.open and not window.profile.exists()


def test_the_proxy_is_used_or_the_window_refuses(stand_in):
    try:
        net.configure("socks5h://127.0.0.1:1080")
        window = LoginBrowser()
        window_arguments = stand_in()
        window.close()
        assert "--proxy-server=socks5://127.0.0.1:1080" in window_arguments
        net.configure("http://me:secret@127.0.0.1:1080")
        with pytest.raises(BrowserError, match="password"):
            LoginBrowser()
    finally:
        net.configure(None)


def test_no_browser_is_said_plainly(monkeypatch):
    monkeypatch.setenv("TL_BROWSER", "/nowhere/chrome")
    with pytest.raises(BrowserError, match="No Chrome or Chromium"):
        LoginBrowser()
