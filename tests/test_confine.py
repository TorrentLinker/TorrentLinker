"""The kernel's wall around the sign-in browser, tried for real where the kernel has it."""

import os
import socket
import subprocess
import sys

import pytest

from torrentlinker import confine

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux only")

TRY = """
import os, signal, socket, sys
own, secret, pid, near, open_ = sys.argv[1:]
def reach(what):
    try:
        what(); return "yes"
    except PermissionError:
        return "no"
    except ConnectionRefusedError:
        return "closed"
print(
    reach(lambda: open(own + "/x", "w").write("a")),
    reach(lambda: open(secret).read()),
    reach(lambda: open(secret + ".new", "w")),
    reach(lambda: open(f"/proc/{pid}/environ").read()),
    reach(lambda: os.kill(int(pid), 0)),
    reach(lambda: socket.create_connection(("127.0.0.1", int(near)), 5)),
    reach(lambda: socket.create_connection(("127.0.0.1", int(open_)), 5)),
)
"""


@pytest.mark.skipif(confine.version() < confine.NEEDED, reason="this kernel has no such wall")
def test_nothing_outside_is_read_written_signalled_or_reached(tmp_path):
    own, secret = tmp_path / "own", tmp_path / "secret"
    own.mkdir()
    secret.write_text("a key")
    script = own / "try.py"
    script.write_text(TRY)
    with (
        socket.create_server(("127.0.0.1", 0)) as near,
        socket.create_server(("127.0.0.1", 0)) as allowed,
    ):
        ports = [str(s.getsockname()[1]) for s in (near, allowed)]
        python = os.path.realpath(sys.executable)
        home = os.path.dirname(os.path.dirname(python))
        done = subprocess.run(
            [
                *(sys.executable, "-I", confine.__file__, f"--write={own}", f"--read={home}"),
                *(f"--port={ports[1]}", "--", python, "-I", str(script)),
                *(str(own), str(secret), str(os.getpid()), *ports),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    assert done.stdout.split() == ["yes", "no", "no", "no", "no", "no", "yes"], done.stderr


def test_a_kernel_without_the_whole_wall_starts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(confine, "version", lambda: confine.NEEDED - 1)
    monkeypatch.setattr(confine.os, "execv", lambda *a: pytest.fail("started"))
    monkeypatch.setattr(sys, "argv", ["confine.py", "--", "/bin/true"])
    with pytest.raises(SystemExit) as stopped:
        confine.main()
    assert stopped.value.code == 78


@pytest.mark.parametrize("system", ["win32", "darwin"])
def test_the_app_loads_where_there_is_no_such_wall(system: str) -> None:
    """The c411 pages import this module on every system. Windows has no C library to open under
    no name, and on a Mac the same numbers are other calls."""
    program = f"""
import ctypes, sys
real = ctypes.CDLL
def only_named(name, *rest, **more):
    if name is None:
        raise TypeError("argument of type 'NoneType' is not iterable")
    return real(name, *rest, **more)
ctypes.CDLL = only_named
from torrentlinker import confine
import torrentlinker.web.c411_session
sys.platform = {system!r}
assert confine.version() == 0
"""
    done = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
