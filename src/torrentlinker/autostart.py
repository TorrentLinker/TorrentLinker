"""Starting the desktop app with the computer, without its window (`--hidden`).

The system keeps the choice, where its own settings show it and can undo it: a file in the
autostart folder on Linux, a launch agent on macOS, a value of the Run key on Windows.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

HIDDEN = "--hidden"
NAME = "TorrentLinker"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def command() -> list[str]:
    """What starts this same installation again."""
    if image := os.environ.get("APPIMAGE"):  # the mounted copy inside it is gone at the next start
        return [image, HIDDEN]
    if getattr(sys, "frozen", False):
        return [sys.executable, HIDDEN]
    return [sys.executable, "-c", "from torrentlinker.cli import main; main()", HIDDEN]


def _file() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents/org.torrentlinker.desktop.plist"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart/torrentlinker.desktop"


def _quoted(argument: str) -> str:
    """The desktop entry's own quoting, then the escaping of its strings."""
    quoted = "".join("\\" + c if c in '\\"$`' else c for c in argument)
    return '"' + quoted.replace("\\", "\\\\").replace("%", "%%") + '"'


def _text() -> bytes:
    if sys.platform == "darwin":
        return plistlib.dumps(
            {
                "Label": "org.torrentlinker.desktop",
                "ProgramArguments": command(),
                "RunAtLoad": True,
            }
        )
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={NAME}",
        "Exec=" + " ".join(_quoted(part) for part in command()),
        "Icon=torrentlinker",
        "Terminal=false",
    ]
    return ("\n".join(lines) + "\n").encode()


def on() -> bool:
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
                winreg.QueryValueEx(key, NAME)
        except OSError:
            return False
        return True
    return _file().is_file()


def choose(wanted: bool) -> None:
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
                if wanted:
                    text = subprocess.list2cmdline(command())
                    winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, text)
                elif on():
                    winreg.DeleteValue(key, NAME)
        elif wanted:
            path = _file()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_text())
        else:
            _file().unlink(missing_ok=True)
    except OSError as error:
        raise ValueError(
            "This system did not let TorrentLinker start with the computer."
        ) from error
