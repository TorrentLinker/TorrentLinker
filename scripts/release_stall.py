"""Run #21's real one-hour stall without holding the suite's process lock.

Export the release sandbox's env and TL_TEST_TREE=beta52, and pass the path of
the checked run-selected-docker wrapper. An interrupted wait can be resumed with
--resume-case followed by the printed case name. No app clock or watch is edited.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import time
from pathlib import Path
from uuid import uuid4

TEST = "tests/test_release_failure_live.py::test_stopped_seeder_exhausts_real_stall_period"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", type=Path, help="the local run-selected-docker executable")
    parser.add_argument("--resume-case", metavar="NAME")
    args = parser.parse_args()
    base = Path(os.environ["TL_REL_DATA"]).resolve()
    name = args.resume_case or f"stall-l4-{uuid4().hex[:12]}"
    if not re.fullmatch(r"[a-zA-Z0-9-]+", name):
        parser.error("invalid stall scenario name")
    case = base / "scenarios" / name
    env = {**os.environ, "TL_REL_STALL_CASE": name}

    def phase(value: str) -> None:
        subprocess.run(
            [str(args.runner.resolve()), "l4-stall-" + value, TEST, "--tb=short"],
            env={**env, "TL_REL_STALL_PHASE": value},
            check=True,
        )

    print(f"L4 stall case {name}", flush=True)
    if not args.resume_case:
        phase("start")
    due = float((case / "stall-since").read_text()) + 3601
    while (delay := due - time.time()) > 0:
        time.sleep(min(delay, 60))
    phase("finish")


if __name__ == "__main__":
    main()
