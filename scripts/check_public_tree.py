"""Git pre-push hook. Read private search terms from the local scrub.termsFile setting."""

import io
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def main() -> int:
    terms_path = Path(os.fsdecode(git("config", "--path", "--get", "scrub.termsFile")).strip())
    terms = [term.casefold() for term in terms_path.read_text().splitlines() if term.strip()]
    if not terms:
        raise ValueError("No private search terms configured.")
    encoded = [term.encode() for term in terms]

    def check(data: bytes, kind: str) -> None:
        if any(term in data.lower() for term in encoded):
            raise ValueError(f"Private term in {kind}.")

    revisions = [line.split()[1] for line in sys.stdin if line.strip()]
    checked = set()
    for revision in set(revisions):
        if not revision.strip("0"):
            continue
        for row in git("rev-list", "--objects", revision).splitlines():
            oid, _, path = row.partition(b" ")
            check(path, "path")
            if oid in checked:
                continue
            checked.add(oid)
            obj = oid.decode("ascii")
            data = git("cat-file", "-p", obj)
            check(data, "Git object " + obj)
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                with Image.open(io.BytesIO(data)) as png:
                    check(str(png.text).casefold().encode(), "PNG metadata " + obj)
    print(f"Checked {len(checked)} Git objects.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
