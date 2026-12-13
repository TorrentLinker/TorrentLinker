"""Install the applications-menu entry for this checkout's editable installation."""

import os
import subprocess
import tempfile
from pathlib import Path


def main() -> None:
    packaging = Path(__file__).resolve().parent
    root = packaging.parent
    executable = root / ".venv/bin/torrentlinker"
    if not os.access(executable, os.X_OK):
        raise SystemExit(f"Install TorrentLinker in {root / '.venv'} first.")

    # Exec has its own quoting rules, followed by desktop-entry string escaping.
    quoted = "".join("\\" + c if c in '\\"$`' else c for c in str(executable))
    quoted = quoted.replace("\\", "\\\\").replace("%", "%%")
    entry = (packaging / "torrentlinker.desktop").read_text()
    entry = entry.replace("Exec=torrentlinker", f'Exec="{quoted}"')
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    with tempfile.TemporaryDirectory() as temp:
        staged = Path(temp) / "torrentlinker.desktop"
        staged.write_text(entry)
        subprocess.run(
            [
                "desktop-file-install",
                f"--dir={data_home / 'applications'}",
                f"--set-icon={root / 'src/torrentlinker/assets/icon.png'}",
                "--set-key=Path",
                f"--set-value={root}",
                str(staged),
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
