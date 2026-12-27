"""Run one program behind a wall the Linux kernel keeps (Landlock), then get out of the way.

    python -I confine.py --write DIR --read PATH --port 443 -- program arguments…

The program and everything it starts can write only under --write, read only the system's own files
and --read, open TCP connections only to --port, and cannot signal or inspect anything outside.
No right is needed and none can be taken back. Stands alone: it imports nothing of TorrentLinker.
Exits with 78 when the kernel cannot keep the whole wall: a partial one is never used.
"""

from __future__ import annotations

import argparse
import ctypes
import functools
import os
import struct
import sys

CREATE, ADD, RESTRICT = 444, 445, 446  # the same numbers on every architecture
NEEDED = 6  # files, truncation, devices, TCP ports, signals and abstract sockets
READ = 1 << 0 | 1 << 2 | 1 << 3  # execute, read a file, list a folder
FILES = (1 << 16) - 1  # every right on files and folders of version 5
ON_FILE = 1 << 0 | 1 << 1 | 1 << 2 | 1 << 14 | 1 << 15  # those that a lone file can have
BIND, CONNECT = 1 << 0, 1 << 1
SYSTEM = ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/opt", "/proc", "/sys")
NAMES = ("/run/systemd/resolve", "/run/resolvconf")  # where /etc/resolv.conf may point
DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/shm")


@functools.cache
def libc() -> ctypes.CDLL:
    """Opened at the first use: the app imports this module on every system."""
    return ctypes.CDLL(None, use_errno=True)


def call(number: int, *values: object) -> int:
    result = int(libc().syscall(number, *values))
    if result < 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    return result


def version() -> int:
    """The kernel's Landlock version, 0 without it."""
    if sys.platform != "linux":
        return 0
    try:
        return call(CREATE, None, ctypes.c_size_t(0), ctypes.c_uint(1))
    except OSError:
        return 0


def confine(write: list[str], read: list[str], ports: list[int]) -> None:
    rules = struct.pack("=QQQ", FILES, BIND | CONNECT, 0b11)
    wall = call(CREATE, rules, ctypes.c_size_t(len(rules)), ctypes.c_uint(0))

    def allow(path: str, rights: int) -> None:
        try:
            place = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except FileNotFoundError:
            return
        if not os.path.isdir(path):
            rights &= ON_FILE
        call(ADD, wall, 1, struct.pack("=Qi", rights, place), ctypes.c_uint(0))
        os.close(place)

    for path in (*SYSTEM, *NAMES, *read):
        allow(path, READ)
    for path in (*DEVICES, *write):
        allow(path, FILES)
    for port in ports:
        call(ADD, wall, 2, struct.pack("=QQ", CONNECT, port), ctypes.c_uint(0))
    if libc().prctl(38, 1, 0, 0, 0):  # no new rights, which Landlock asks for
        raise OSError("no_new_privs")
    call(RESTRICT, wall, ctypes.c_uint(0))
    os.close(wall)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="append", default=[])
    parser.add_argument("--read", action="append", default=[])
    parser.add_argument("--port", action="append", default=[], type=int)
    parser.add_argument("program", nargs="+")
    asked = parser.parse_args()
    if version() < NEEDED:
        sys.exit(78)
    try:
        confine(asked.write, asked.read, asked.port)
    except OSError:
        sys.exit(78)
    os.execv(asked.program[0], asked.program)


if __name__ == "__main__":
    main()
