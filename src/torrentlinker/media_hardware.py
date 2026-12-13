"""Video devices accessible to the playback host. Discovery never starts an encoder."""

from __future__ import annotations

import functools
import os
import platform
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class VideoDevice:
    id: str
    name: str
    backend: str
    device: str = ""

    def acceleration(self, width: int, height: int) -> tuple[list[str], str, list[str]]:
        size = f"w={width}:h={height}"
        if self.backend == "cuda":
            return (
                [
                    "-hwaccel",
                    "cuda",
                    "-hwaccel_device",
                    self.device,
                    "-hwaccel_output_format",
                    "cuda",
                ],
                f"scale_cuda={size}:format=nv12",
                ["-c:v", "h264_nvenc", "-gpu", self.device],
            )
        if self.backend == "vaapi":
            return (
                [
                    "-hwaccel",
                    "vaapi",
                    "-hwaccel_device",
                    self.device,
                    "-hwaccel_output_format",
                    "vaapi",
                ],
                f"scale_vaapi={size}:format=nv12",
                ["-c:v", "h264_vaapi"],
            )
        if self.backend == "amf":
            return (
                [
                    "-init_hw_device",
                    "d3d11va=amd:,vendor_id=0x1002",
                    "-hwaccel",
                    "d3d11va",
                    "-hwaccel_device",
                    "amd",
                ],
                f"scale={size},format=nv12",
                ["-c:v", "h264_amf"],
            )
        return (
            ["-hwaccel", "videotoolbox"],
            f"scale={size},format=nv12",
            ["-c:v", "h264_videotoolbox", "-allow_sw", "0"],
        )


def _output(args: list[str]) -> str:
    try:
        return subprocess.check_output(
            args,
            text=True,
            errors="replace",
            stderr=subprocess.DEVNULL,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def video_devices() -> tuple[VideoDevice, ...]:
    return _discover(int(time.monotonic() // 60))


@functools.lru_cache(maxsize=1)
def _discover(_minute: int) -> tuple[VideoDevice, ...]:
    system = platform.system()
    if system == "Darwin":
        return (VideoDevice("videotoolbox", "Apple VideoToolbox", "videotoolbox"),)
    devices: list[VideoDevice] = []
    smi = shutil.which("nvidia-smi")
    if smi:
        rows = _output(
            [smi, "--query-gpu=pci.bus_id,index,uuid,name", "--format=csv,noheader,nounits"]
        )
        names = {}
        for line in rows.splitlines():
            fields = line.split(",", 3)
            if len(fields) == 4:
                names[fields[2].strip()] = fields[3].strip()
        mask = os.environ.get("CUDA_VISIBLE_DEVICES")
        if mask is None:
            devices.extend(VideoDevice(uuid, name, "cuda", "0") for uuid, name in names.items())
        elif names:
            # CUDA ordinals can differ from nvidia-smi indices. Keep an existing
            # mask intact and address the visible CUDA slots in the order it sets.
            for slot, token in enumerate(mask.split(",")):
                token = token.strip()
                uuid = next(
                    (key for key in names if token.startswith("GPU-") and key.startswith(token)),
                    None,
                )
                if uuid is None and not token.isdecimal():
                    break
                label = names[uuid] if uuid else f"NVIDIA GPU ({token})"
                devices.append(VideoDevice(f"cuda-mask:{token}", label, "cuda", str(slot)))
    if system == "Linux":
        for node in sorted(Path("/dev/dri").glob("renderD*")):
            hardware = Path("/sys/class/drm") / node.name / "device"
            try:
                if (hardware / "vendor").read_text().strip() != "0x1002" or not os.access(
                    node, os.R_OK | os.W_OK
                ):
                    continue
                pci = hardware.resolve().name
                product = hardware / "product_name"
                name = product.read_text().strip() if product.exists() else f"AMD Radeon ({pci})"
                devices.append(VideoDevice(f"vaapi:{pci}", name, "vaapi", str(node)))
            except OSError:
                continue
    elif system == "Windows" and shutil.which("powershell"):
        radeon_names = _output(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-CimInstance Win32_VideoController | "
                "Where-Object PNPDeviceID -like '*VEN_1002*').Name",
            ]
        )
        if radeon_names:
            devices.append(VideoDevice("amf", radeon_names.splitlines()[0], "amf"))
    return tuple(devices)
