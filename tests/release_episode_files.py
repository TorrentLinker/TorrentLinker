"""Verify each watched episode has exactly one library link in its imported root."""

from pathlib import Path


def episode_links(data: Path, releases, expected, roots) -> dict[str, list[Path]]:
    files = [p for root in roots for p in root.rglob("*.mkv") if not p.is_symlink()]
    result = {}
    for key, root in expected.items():
        release = releases[key]
        episodes = []
        for name in release["files"]:
            if Path(name).suffix != ".mkv":
                continue
            original = data / "complete" / release["name"] / name
            try:
                matching = [p for p in files if original.samefile(p)]
            except FileNotFoundError:
                return {}
            if len(matching) != 1 or not matching[0].is_relative_to(root):
                return {}
            episodes.extend(matching)
        if not episodes:
            return {}
        result[key] = episodes
    return result
