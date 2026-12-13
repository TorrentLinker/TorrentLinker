"""Choose desktop or server before importing optional UI dependencies."""

from __future__ import annotations

import os
import sys


def main() -> int:
    if sys.argv[1:2] == ["discogs-catalogue"]:
        from torrentlinker.discogs_catalogue import main as discogs

        return discogs(sys.argv[2:])
    if sys.argv[1:2] == ["edition-catalogue"]:
        from torrentlinker.edition_catalogue import main as editions

        return editions(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "diagnose-storage":
        from torrentlinker.storage_probe import main as probe

        return probe(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        del sys.argv[1]
        from torrentlinker.web.server import main as serve

        return serve()
    if len(sys.argv) > 1 and sys.argv[1] == "mcp":
        del sys.argv[1]
        from torrentlinker.agent.stdio import main as bridge

        return bridge()
    if "--software-rendering" in sys.argv[1:]:
        sys.argv.remove("--software-rendering")
        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        if "--disable-gpu" not in flags.split():
            os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{flags} --disable-gpu".strip()

    from torrentlinker.app import main as desktop

    return desktop()
