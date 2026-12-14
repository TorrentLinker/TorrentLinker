"""Move or rename a seeded torrent's data through its Torrent Client (ADR-0029).

qBittorrent, Deluge and Transmission move and rename the files themselves. rTorrent and
µTorrent cannot, so the app stops the torrent, moves the files on disk, points the client
at the new place, rechecks and starts it again. An unverified rollback leaves the torrent stopped.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from torrentlinker.domain import Torrent
from torrentlinker.file_storage import rename_new
from torrentlinker.qbit import Qbit


class StorageMoveError(RuntimeError):
    """The move or rename did not happen; the message says why and where the torrent is."""


def refusal(torrent: Torrent) -> str | None:
    """Why this torrent's files must not move now, or None."""
    if any(
        t == "torrentlinker:verifying" or t.startswith("torrentlinker:link") for t in torrent.tags
    ):
        return "This torrent is under Reseed Verification or keeps its names through a Link Folder."
    if "checking" in torrent.state.lower():
        return "This torrent is being checked."
    return None


def _found(client: Qbit, hash: str, timeout: float = 60) -> Torrent:
    torrent = client.torrent(hash)
    if torrent is not None and "checking" in torrent.state.lower() and refusal(torrent):
        # A client checks a torrent it has just moved, a moment after saying it is done:
        # the next step waits for that check instead of failing.
        _wait(client, hash, lambda t: "checking" not in t.state.lower(), timeout)
        torrent = client.torrent(hash)
    if torrent is None:
        raise StorageMoveError("The torrent is no longer in the Torrent Client.")
    if (why := refusal(torrent)) is not None:
        raise StorageMoveError(why)
    return torrent


BUSY_FOR = 6 * 3600.0


def _busy(torrent: Torrent) -> bool:
    state = torrent.state.lower()
    return "moving" in state or "checking" in state


def _wait(client: Qbit, hash: str, done: Callable[[Torrent], bool], timeout: float) -> bool:
    """Wait for `done`; the time only runs out while the client is idle: a copy across disks
    or the check of a large pack can take an hour, and the client says it is at work."""
    deadline = time.monotonic() + timeout
    cap = time.monotonic() + max(timeout, BUSY_FOR)  # a client frozen at work is given up on
    while True:
        current = client.torrent(hash, with_files=False)
        if current is not None and done(current):
            return True
        if current is not None and _busy(current):
            deadline = min(time.monotonic() + timeout, cap)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


CHECK_STARTS_WITHIN = 20.0  # seconds a client takes to start a requested check
# A torrent this small can start and finish its check between two looks at the client.
FAST_CHECK_BYTES = 256 * 1024 * 1024


def _check_result(
    client: Qbit, hash: str, timeout: float, *, require_transition: bool = False
) -> str:
    client.recheck(hash)
    started = _wait(
        client,
        hash,
        lambda t: "checking" in t.state.lower() or (not require_transition and t.progress < 1),
        CHECK_STARTS_WITHIN,
    )
    if not started:
        return "unobserved"
    if not _wait(client, hash, lambda t: "checking" not in t.state.lower(), timeout):
        return "timed_out"
    return "finished"


def check(client: Qbit, hash: str, timeout: float = 600) -> bool:
    """Request a recheck and wait to observe it start and finish."""
    return _check_result(client, hash, timeout) == "finished"


def verify_at(
    client: Qbit,
    hash: str,
    save: Path,
    timeout: float = 600,
    *,
    content: Path | None = None,
    verify_files: bool = False,
    verify_layout: Callable[[Torrent], None] | None = None,
) -> None:
    """Confirm the client registration and verify a fresh check at the expected path."""
    # An empty-source relocation may initially report 0% before the requested
    # recheck starts. That stale reading cannot establish a completed check.
    result = (
        _check_result(client, hash, timeout, require_transition=True)
        if verify_layout is not None
        else _check_result(client, hash, timeout)
    )
    local_check = result == "unobserved" and (verify_files or verify_layout is not None)
    if result != "finished" and not local_check:
        raise StorageMoveError("The Torrent Client did not confirm a finished recheck.")

    def registration() -> Torrent:
        after = client.torrent(hash, with_files=local_check)
        if (
            after is None
            or after.hash.lower() != hash.lower()
            or after.save_path != save
            or after.progress != 1
            or _busy(after)
            or after.state.lower() in {"error", "missingfiles"}
            or (content is not None and after.content_path != content)
        ):
            detail = (
                f"{after.state}, {after.progress:.1%}, {after.save_path}"
                if after
                else "torrent missing"
            )
            raise StorageMoveError(
                f"The Torrent Client does not find all the pieces at {save} ({detail})."
            )
        return after

    registered = registration()
    if local_check and verify_layout is not None:
        verify_layout(registered)
        if registration().files != registered.files:
            raise StorageMoveError("The registered files changed during piece verification.")
        return
    if local_check:
        from torrentlinker.torrent_meta import read_torrent
        from torrentlinker.transfer_storage import verify

        data = metadata(client, hash)
        if not data and 0 < registered.total_size <= FAST_CHECK_BYTES:
            # No .torrent to match pieces against (Transmission cannot export one), and a check
            # too quick to be seen. The client has just checked: its idle, complete, error-free
            # registration at this place stands, with every file there at its exact size.
            _confirm_files_on_disk(registered, save)
            if registration().files != registered.files:
                raise StorageMoveError("The registered files changed during the file check.")
            return
        if not data:
            raise StorageMoveError("Original .torrent metadata is required to verify the files.")
        meta = read_torrent(data)

        def confirm_layout(torrent: Torrent) -> None:
            if (
                torrent.state.lower()
                not in {"uploading", "stalledup", "pausedup", "stoppedup", "queuedup", "forcedup"}
                or meta.infohash.lower() != hash.lower()
                or meta.files != torrent.files
                or (torrent.size and torrent.size != sum(meta.files.values()))
            ):
                raise StorageMoveError("Cannot match the registered seed to the original .torrent.")

        confirm_layout(registered)
        try:
            verify(save, meta)
        except (ValueError, OSError) as error:
            raise StorageMoveError(f"Could not verify the files at {save}: {error}") from error
        confirm_layout(registration())


def _confirm_files_on_disk(torrent: Torrent, save: Path) -> None:
    if not torrent.files:
        raise StorageMoveError("The Torrent Client did not list the files to check.")
    for name, size in torrent.files.items():
        file = save / name
        try:
            found = file.stat()
        except OSError as error:
            raise StorageMoveError(f"{file} is not where the Torrent Client says.") from error
        if not file.is_file() or found.st_size != size:
            raise StorageMoveError(f"{file} does not have the size the Torrent Client expects.")


def metadata(client: Qbit, hash: str) -> bytes | None:
    if getattr(client, "needs_repoint_metadata", False):
        from torrentlinker.torrent_meta import read_torrent

        if len(hash) != 40 or any(c not in "0123456789abcdef" for c in hash.lower()):
            raise StorageMoveError("Invalid torrent infohash.")
        cached = getattr(client, "cached_metadata", None)
        data = cached(hash.lower()) if cached else None
        if data is None or read_torrent(data).infohash.lower() != hash.lower():
            raise StorageMoveError("The matching original .torrent is required to move this seed.")
        return data
    export = getattr(client, "export_torrent", None)
    if export:
        return export(hash)
    # A client that cannot export it (Transmission): this app's own copy, when it added it.
    cached = getattr(client, "cached_metadata", None)
    data = cached(hash.lower()) if cached else None
    if data is not None:
        from torrentlinker.torrent_meta import read_torrent

        if read_torrent(data).infohash.lower() != hash.lower():
            return None
    return data


def _roots(torrent: Torrent) -> list[str]:
    """The top-level names the torrent owns inside its save path."""
    return sorted({PurePosixPath(name).parts[0] for name in torrent.files})


def _relocate_on_disk(torrent: Torrent, destination: Path) -> list[tuple[Path, Path]]:
    done: list[tuple[Path, Path]] = []
    destination.mkdir(parents=True, exist_ok=True)
    try:
        if destination.stat().st_dev != torrent.save_path.stat().st_dev:
            raise StorageMoveError(
                "Moving across disks is a copy: it goes through the transfer engine, not a rename."
            )
        for name in _roots(torrent):
            source, target = torrent.save_path / name, destination / name
            if os.path.lexists(target):
                raise StorageMoveError(f"{target} already exists.")
            rename_new(source, target)
            done.append((source, target))
    except Exception:
        for source, target in reversed(done):
            rename_new(target, source)
        raise
    return done


def move_torrent(
    client: Qbit,
    hash: str,
    destination: Path,
    *,
    torrent_file: Callable[[], bytes] | None = None,
    timeout: float = 60,
) -> None:
    """Move the torrent's data to `destination` (a folder, in this app's view of the paths)."""
    torrent = _found(client, hash)
    if torrent.save_path == destination:
        return
    relocate = getattr(client, "set_location", None)
    if relocate is not None:
        relocate(hash, str(destination))
        # The client reports the new place once its copy is done, then may check the data
        # there: the move is over when it is at the new place and no longer at work.
        if not _wait(client, hash, lambda t: t.save_path == destination and not _busy(t), timeout):
            raise StorageMoveError(f"The Torrent Client did not confirm the move to {destination}.")
        return
    repoint = getattr(client, "repoint", None)
    if repoint is None:
        raise StorageMoveError("This Torrent Client cannot move a torrent that is already added.")
    data = torrent_file() if torrent_file else metadata(client, hash)
    client.pause(hash)
    moved = _relocate_on_disk(torrent, destination)
    try:
        repoint(hash, str(destination), data)
        verify_at(client, hash, destination, timeout)
    except Exception as error:
        try:
            for source, target in reversed(moved):
                if os.path.lexists(source):
                    raise StorageMoveError(f"Cannot restore {source}: the path already exists.")
                rename_new(target, source)
            repoint(hash, str(torrent.save_path), data)
            verify_at(client, hash, torrent.save_path, timeout)
        except Exception as rollback:
            raise StorageMoveError(f"{error}. Could not verify rollback: {rollback}.") from error
        client.start(hash)
        raise StorageMoveError(str(error)) from error
    client.start(hash)


def rename_in_torrent(
    client: Qbit,
    hash: str,
    old: str,
    new: str,
    *,
    torrent_file: Callable[[], bytes] | None = None,
    timeout: float = 60,
) -> None:
    """Rename a path inside the torrent (relative to its save path) in its Torrent Client.

    rTorrent follows a rename of its own folder through a disk rename and verified repoint."""
    torrent = _found(client, hash)
    if getattr(client, "repoint", None) is None:
        client.rename_file(hash, old, new)
        # The client applies it a moment later: the next rename in this torrent waits for it.
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            now = client.torrent(hash, with_files=True)
            if now is not None and any(n == new or n.startswith(new + "/") for n in now.files):
                return
            time.sleep(0.2)
        raise StorageMoveError(f"The Torrent Client did not take the new name {new}.")
    old_parts, new_parts = PurePosixPath(old).parts, PurePosixPath(new).parts
    if len(old_parts) != len(new_parts) or old_parts[1:] != new_parts[1:]:
        raise StorageMoveError(
            "This Torrent Client cannot rename files inside a torrent: only its folder. "
            "Keep the names through a Link Folder instead."
        )
    if any(
        len(PurePosixPath(n).parts) < 2 or PurePosixPath(n).parts[0] != old_parts[0]
        for n in torrent.files
    ):
        raise StorageMoveError("Only a torrent's own folder can be renamed in this Torrent Client.")
    source, target = torrent.save_path / old_parts[0], torrent.save_path / new_parts[0]
    if os.path.lexists(target):
        raise StorageMoveError(f"{target} already exists.")
    if not getattr(client, "can_rename_torrent_folder", True):
        raise StorageMoveError("µTorrent cannot follow a renamed torrent folder.")
    data = torrent_file() if torrent_file else metadata(client, hash)
    client.pause(hash)
    rename_new(source, target)
    try:
        client.repoint(hash, str(torrent.save_path), data, new_parts[0])  # type: ignore[attr-defined]
        verify_at(client, hash, torrent.save_path, timeout, content=target)
    except Exception as error:
        try:
            if os.path.lexists(source):
                raise StorageMoveError(f"Cannot restore {source}: the path already exists.")
            rename_new(target, source)
            client.repoint(hash, str(torrent.save_path), data, old_parts[0])  # type: ignore[attr-defined]
            verify_at(client, hash, torrent.save_path, timeout, content=source)
        except Exception as rollback:
            raise StorageMoveError(f"{error}. Could not verify rollback: {rollback}.") from error
        client.start(hash)
        raise StorageMoveError(str(error)) from error
    client.start(hash)
