"""Link a release into its library instead of moving it (ADR-0035, #248).

The torrent stays where it is, untouched and still seeding; the library gets a second name for
each file, a hard link under the same renaming Ranger applies today. Each link is verified
(same device, same inode, same size) before the item is reported done; on any failure only the
links and folders made here are removed.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from torrentlinker.file_storage import StorageError


def link_release(tasks, item: dict[str, Any], plan: dict[str, Any], cancelled, allowed) -> None:
    from torrentlinker.ranger import junk

    top, dest = Path(item["from"]), Path(plan["dest"])
    base, landed = top.parent, dest / Path(plan["new_top"]).name
    steps = {Path(r["from"]): dest / Path(r["to"]).relative_to(base) for r in plan["renames"]}
    if top.is_dir():
        for file in sorted(top.rglob("*")):
            if file.is_symlink():
                raise StorageError(f"Cannot organise a release containing a link: {file}")
            if file.is_file() and not junk(file.name):
                steps.setdefault(file, landed / file.relative_to(top))
    else:
        steps.setdefault(top, landed)
    if len(set(steps.values())) != len(steps):
        raise StorageError("Two source files map to the same destination.")
    for source, final in steps.items():
        tasks._guard(source, allowed)
        tasks._guard(final, allowed)
        if os.path.lexists(final):
            raise StorageError(f"« {final.name} » existe déjà dans {dest.name}.")
    links: list[Path] = []
    folders: list[Path] = []
    try:
        for source, final in steps.items():
            if cancelled():
                raise InterruptedError("cancelled")
            missing, parent = [], final.parent
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            for folder in reversed(missing):
                folder.mkdir()
                folders.append(folder)
            try:
                os.link(source, final)
            except OSError as error:
                raise StorageError(
                    f"Could not link {source.name}: {error.strerror or error}"
                ) from error
            links.append(final)
            a, b = source.lstat(), final.lstat()
            if (a.st_dev, a.st_ino, a.st_size) != (b.st_dev, b.st_ino, b.st_size):
                raise StorageError(f"The link to {source.name} could not be verified.")
    except BaseException:
        for link in reversed(links):
            link.unlink(missing_ok=True)
        for folder in reversed(folders):
            try:
                folder.rmdir()
            except OSError:
                pass
        raise
    for source, final in steps.items():  # a file trashed alone takes its twin with it
        tasks.storage.pair_names(source, final)
    tasks.storage.pair_names(top, landed)
    item.update(
        verified=True,
        final=str(landed),
        progress=1.0,
        note="Lié dans la bibliothèque",
        undo={
            "ranger_hardlinks": {
                "links": [[str(s), str(f), *_identity(f)] for s, f in steps.items()],
                "created": [str(f) for f in reversed(folders)],
                "top": str(top),
                "landed": str(landed),
            }
        },
    )


def _identity(path: Path) -> list[int]:
    st = path.lstat()
    return [st.st_dev, st.st_ino, st.st_size]


def reverse(tasks, receipt: dict[str, Any], allowed) -> None:
    """Remove the library names this link made, and nothing else: each must still be the
    same file as the torrent's own (device, inode, size) or nothing is touched."""
    rows = receipt["links"]
    for source, final, dev, ino, size in rows:
        tasks._guard(Path(final), allowed)
        if os.path.lexists(final):
            now = Path(final).lstat()
            if [now.st_dev, now.st_ino, now.st_size] != [dev, ino, size] or not os.path.samefile(
                source, final
            ):
                raise StorageError(
                    f"« {Path(final).name} » a changé depuis le rangement : rien n'est annulé."
                )
        elif not os.path.lexists(source):
            raise StorageError(f"« {Path(source).name} » n'existe plus : rien n'est annulé.")
    for source, final, *_ in rows:
        if os.path.lexists(final):
            os.unlink(final)
        tasks.storage.unpair_names(Path(source), Path(final))
    for folder in receipt["created"]:
        try:
            Path(folder).rmdir()
        except OSError:
            pass
    tasks.storage.unpair_names(Path(receipt["top"]), Path(receipt["landed"]))
