"""L19: measure the player and job list during a full catalogue read and native import."""

import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest

from tests.release_load_case import load_case  # noqa: F401
from tests.test_release_live import LIVE

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


def latency_samples(case, run, session_id, report, catalogue_id):
    session_path = f"/api/media/sessions/{session_id}"
    start = time.monotonic()
    samples = []
    sequence = 0
    with httpx.Client(
        base_url=case.url,
        cookies=case.owner.http.cookies,
        headers={"X-TorrentLinker": "1"},
        trust_env=False,
        timeout=5,
    ) as api:
        while time.monotonic() - start < 180 and not run.done():
            rows_before = case.importing.progress()
            pages = case.catalogue.progress()
            if pages and rows_before:
                sequence += 1
                report["report"]["report_sequence"] = sequence
                at = time.monotonic_ns()
                player = api.post(session_path, json=report)
                lap = time.monotonic_ns()
                jobs = api.get("/api/jobs")
                end = time.monotonic_ns()
                player.raise_for_status()
                jobs.raise_for_status()
                assert player.json()["state"]["report_sequence"] == sequence
                active = any(
                    row["id"] == catalogue_id and row["status"] == "running" for row in jobs.json()
                )
                if active and not run.done():
                    samples.append(
                        {
                            "start_ns": at,
                            "end_ns": end,
                            "player_ms": (lap - at) / 1e6,
                            "jobs_ms": (end - lap) / 1e6,
                            "imported": rows_before,
                            "catalogue_pages": pages,
                        }
                    )
            time.sleep(0.10)
    return samples


@pytest.mark.parametrize(
    "width,cpu,mode", [(w, c, m) for w in (1280, 390) for c in (1, 4) for m in ("direct", "mse")]
)
def test_player_and_jobs_respond_while_import_and_catalogue_advance(load_case, width, cpu, mode):  # noqa: F811
    from tests.release_input_timing import playing_input

    case = load_case
    with (
        playing_input(case, width=width, cpu=cpu, mode=mode) as measure,
        ThreadPoolExecutor(max_workers=2) as workers,
    ):
        catalogue_id = case.catalogue.start()
        # The sampler uses the genuine browser report on its own web session. Replaying a
        # stale playhead into the browser's session would interfere with its controls.
        probe = case.owner.post("/api/media/sessions", {"client_id": "default", "platform": "web"})
        assert probe["id"] != measure.session_id
        body = {"token": probe["token"], "report": dict(measure.report_body["report"])}
        stop = Event()
        native = workers.submit(case.importing.run, stop)
        timing = workers.submit(latency_samples, case, native, probe["id"], body, catalogue_id)
        try:
            deadline = time.monotonic() + 60
            while not case.importing.progress():
                if native.done():
                    native.result()
                    pytest.fail("No observable native import")
                assert time.monotonic() < deadline, "Radarr import did not start"
                time.sleep(0.025)
            browser = measure()
        finally:
            stop.set()
            completed = native.result(timeout=240)
            measurements = timing.result(timeout=180)
            proof = {"import": completed, "samples": measurements}
            path = case.proof / "latency.json"
            path.write_text(json.dumps(proof, indent=2) + "\n")
        proof["catalogue"] = case.catalogue.finish()
    proof["browser"] = browser
    windows = completed["windows"]
    overlapping = [
        sample
        for sample in measurements
        if any(
            window["start_ns"] <= sample["start_ns"] < sample["end_ns"] <= window["finish_ns"]
            for window in windows
        )
    ]
    coverage = {}
    for batch in browser["batches"]:
        during = [s for s in overlapping if batch["start_ns"] <= s["start_ns"] < batch["end_ns"]]
        coverage[batch["label"]] = {
            "samples": len(during),
            "catalogue_pages": sorted({s["catalogue_pages"] for s in during}),
        }
    proof["batch_coverage"] = coverage
    proof["overlapping_samples"] = len(overlapping)
    for metric in ("player_ms", "jobs_ms"):
        values = sorted(sample[metric] for sample in measurements)
        if values:
            proof[metric] = {"max": values[-1], "p95": values[math.ceil(0.95 * len(values)) - 1]}
    path.write_text(json.dumps(proof, indent=2) + "\n")
    assert len({sample["catalogue_pages"] for sample in overlapping}) >= 2
    assert all(v["samples"] for v in coverage.values()), coverage
    assert len(windows) >= 2
    for metric in ("player_ms", "jobs_ms"):
        assert max(sample[metric] for sample in measurements) < 500, metric
