"""Configure release-sandbox Prowlarr with two real Torznab providers and one Newznab."""

from __future__ import annotations

import copy
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

import arr_sandbox
import httpx
import release_indexer
import release_prowlarr_pacing as pacing
import release_sandbox as sandbox

SOURCES = (
    ("Harbour Torznab", "Torznab", "harbour"),
    ("tr4ker", "Torznab", "tr4ker"),
    ("Harbour Newznab", "Newznab", "usenet"),
)


def register(api: httpx.Client, upstream: str) -> None:
    schemas = api.get("indexer/schema").raise_for_status().json()
    profiles = api.get("appprofile").raise_for_status().json()
    profile = next(
        p["id"]
        for p in profiles
        if all(p.get(k) for k in ("enableRss", "enableAutomaticSearch", "enableInteractiveSearch"))
    )
    for name, impl, slug in SOURCES:
        model = copy.deepcopy(
            next(
                s for s in schemas if s["implementation"] == impl and s["name"] == f"Generic {impl}"
            )
        )
        fields = {f["name"]: f for f in model["fields"]}
        fields["baseUrl"]["value"] = f"{upstream}/{slug}"
        fields["apiPath"]["value"] = "/api"
        fields["apiKey"]["value"] = release_indexer.API_KEY
        model.update(name=name, enable=True, appProfileId=profile)
        response = api.post("indexer", json=model)
        if response.status_code != 201:
            raise RuntimeError(f"Prowlarr refused {name} (HTTP {response.status_code})")


@dataclass(frozen=True)
class Hub:
    url: str
    api_key: str = field(repr=False)
    indexers: tuple[dict, ...]
    receipts: Path

    def pace_receipts(self) -> list[dict]:
        return (
            [json.loads(line) for line in self.receipts.read_text().splitlines()]
            if self.receipts.exists()
            else []
        )


def spec_for(cid: str, role: str, mounts: dict[str, Path]) -> dict:
    spec = json.loads(sandbox.run("docker", "inspect", cid))[0]
    actual = {m["Destination"]: (m["Type"], Path(m["Source"])) for m in spec["Mounts"]}
    if (
        spec["Name"] != "/" + sandbox.name(role)
        or spec["Config"]["Labels"].get("tl.throwaway") != "release-beta52"
        or spec["HostConfig"]["PortBindings"]
        or set(spec["NetworkSettings"]["Networks"]) != {sandbox.NETWORK}
        or any(actual.get(dest) != ("bind", path) for dest, path in mounts.items())
    ):
        raise ValueError(f"{role} does not belong to this isolated L5 scenario")
    return spec


@contextmanager
def native(case: Path, role: str, indexer: str) -> Iterator[tuple[httpx.Client, str, str]]:
    case = case.resolve()
    cases = Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
    if (
        case.parent != cases
        or not case.is_dir()
        or not re.fullmatch(r"l5-(?:[a-z0-9]+-)*prowlarr", role)
        or not re.fullmatch(r"l5-(?:[a-z0-9]+-)*indexer", indexer)
    ):
        raise ValueError("Prowlarr requires fresh isolated L5 roles and a release scenario")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("Prowlarr requires the internal release network")
    upstream = spec_for(sandbox.name(indexer), indexer, {"/data": case / "indexer"})
    if not upstream["State"]["Running"]:
        raise ValueError("Start this scenario's indexer before Prowlarr")
    config = case / "config/prowlarr"
    mounts = {"/config": config, **sandbox.runtime_mounts(case, role)}
    if any(path.resolve() != path for path in mounts.values()):
        raise ValueError("Prowlarr storage must stay in the scenario")
    config.mkdir(parents=True, exist_ok=False)
    cmd = [
        "docker",
        "run",
        "--pull=never",
        "-d",
        "--name",
        sandbox.name(role),
        "--label",
        sandbox.LABEL,
        "--network",
        sandbox.NETWORK,
        "-e",
        f"PUID={os.getuid()}",
        "-e",
        f"PGID={os.getgid()}",
    ]
    for target, path in mounts.items():
        if target != "/config":
            path.mkdir(parents=True, exist_ok=False)
            path.chmod(0o1777)
        cmd.extend(["-v", f"{path}:{target}"])
    image, port, prefix = arr_sandbox.APPS["prowlarr"]
    cid = sandbox.run(*cmd, image)
    try:
        spec = spec_for(cid, role, mounts)
        host = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        with httpx.Client(
            base_url=f"http://{host}:{port}{prefix}/", trust_env=False, timeout=30
        ) as api:
            deadline = time.monotonic() + 90
            key = ""
            while time.monotonic() < deadline:
                key = arr_sandbox.api_key(case, "prowlarr")
                if key:
                    api.headers["X-Api-Key"] = key
                    try:
                        if api.get("system/status").status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                time.sleep(0.5)
            else:
                raise RuntimeError("The isolated Prowlarr API did not become ready")
            yield api, host, key
    finally:
        if spec_for(cid, role, mounts)["Id"] == cid:
            sandbox.run("docker", "rm", "-f", cid)


@contextmanager
def pace_endpoint(case: Path, role: str, evidence: list[dict]) -> Iterator[Path]:
    native_id = spec_for(sandbox.name(role), role, {"/config": case / "config/prowlarr"})["Id"]
    receipts = case / "prowlarr-rate-receipts"
    receipts.mkdir()
    gate = role + "-pace"
    args = [
        "docker",
        "run",
        "-d",
        "--pull=never",
        "--name",
        sandbox.name(gate),
        "--label",
        sandbox.LABEL,
        "--network",
        "container:" + native_id,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{Path(pacing.__file__).resolve()}:/pacing.py:ro",
        "-v",
        f"{receipts}:/receipts",
        "-e",
        "L5_NATIVE_HOST=" + sandbox.name(role),
    ]
    slugs = {name: slug for name, _, slug in SOURCES}
    args.extend(
        ["-e", "L5_SOURCES=" + json.dumps({str(r["id"]): slugs[r["name"]] for r in evidence})]
    )
    for target, path in sandbox.runtime_mounts(case, gate).items():
        path.mkdir(parents=True)
        path.chmod(0o1777)
        args.extend(["-v", f"{path}:{target}"])
    cid = sandbox.run(*args, sandbox.PYTHON, "python", "-B", "/pacing.py")
    try:
        until = time.monotonic() + 10
        while not (receipts / "ready").is_file():
            if time.monotonic() >= until:
                raise RuntimeError("The Prowlarr pacing fixture did not start")
            time.sleep(0.05)
        yield receipts / "pace.jsonl"
    finally:
        spec = json.loads(sandbox.run("docker", "inspect", cid))[0]
        if (
            spec["Id"] != cid
            or spec["Name"] != "/" + sandbox.name(gate)
            or spec["Config"]["Labels"].get("tl.throwaway") != "release-beta52"
            or spec["HostConfig"]["NetworkMode"] != "container:" + native_id
        ):
            raise ValueError("Unexpected L5 pacing container")
        sandbox.run("docker", "rm", "-f", cid)


@contextmanager
def prowlarr(
    case: Path, *, role: str = "l5-prowlarr", indexer: str = "l5-indexer"
) -> Iterator[Hub]:
    with native(case, role, indexer) as (api, host, key):
        _, port, _ = arr_sandbox.APPS["prowlarr"]
        register(api, f"http://{sandbox.name(indexer)}:9117")
        evidence = []
        for item in api.get("indexer").raise_for_status().json():
            caps = api.get(
                f"http://{host}:{port}/{item['id']}/api", params={"t": "caps", "apikey": key}
            )
            if caps.status_code != 200:
                raise RuntimeError(f"Prowlarr caps failed for {item['name']} ({caps.status_code})")
            xml = ElementTree.fromstring(caps.content)
            categories = [int(n.attrib["id"]) for n in xml.findall("./categories/category")]
            if not item["enable"] or not categories:
                raise RuntimeError(f"Prowlarr indexer {item['name']} is not ready")
            evidence.append(
                {
                    **{k: item[k] for k in ("id", "name", "protocol", "implementation")},
                    "categories": categories,
                }
            )
        if len(evidence) != len(SOURCES):
            raise ValueError("Prowlarr did not register three sources")
        with pace_endpoint(case.resolve(), role, evidence) as receipts:
            yield Hub(f"http://{sandbox.name(role)}:{pacing.PORT}", key, tuple(evidence), receipts)
