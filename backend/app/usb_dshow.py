"""USB / built-in webcams on Windows (DirectShow via ffmpeg). Linux uses v4l2 (probe.py).

A camera is stored as device "video=<DirectShow name>" — exactly the ffmpeg input name. MediaMTX splits publisher
commands with POSIX shell rules on every OS (go-shellquote) and execs ffmpeg directly, so the name is passed quoted with
shlex.quote like any other argument.
* devices: `ffmpeg -hide_banner -list_devices true -f dshow -i dummy` (stderr). ffmpeg ≥ 4.4 prints
  `"Integrated Camera" (video)`; older builds print a "DirectShow video devices" header followed by `"name"` lines.
* modes: `ffmpeg -hide_banner -f dshow -list_options true -i video=<name>`: lines
  `vcodec=mjpeg  min s=1280x720 fps=30 max s=1280x720 fps=30` / `pixel_format=yuyv422  min s=… fps=… max s=… fps=…`.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from typing import Any

PREFIX = "video="
_NAME_NEW = re.compile(r'\]\s+"(?P<name>[^"]+)"\s+\((?P<kind>[^)]*)\)')
_NAME_OLD = re.compile(r'\]\s+"(?P<name>[^"]+)"\s*$')
_OPTION = re.compile(r"(?:vcodec=(?P<codec>\w+)|pixel_format=(?P<pix>\w+))\s+min s=(?P<w0>\d+)x(?P<h0>\d+) fps=(?P<f0>[\d.]+)\s+"
                     r"max s=(?P<w1>\d+)x(?P<h1>\d+) fps=(?P<f1>[\d.]+)")
_cache: dict[str, tuple[float, Any]] = {}
CACHE_S = 10.0


def is_windows() -> bool:
    return sys.platform == "win32"


def parse_devices(stderr: str) -> list[str]:
    """Video device names, in ffmpeg's order, without duplicates."""
    names: list[str] = []
    section = None
    for line in stderr.splitlines():
        if "Alternative name" in line:
            continue
        if "DirectShow video devices" in line:
            section = "video"
            continue
        if "DirectShow audio devices" in line:
            section = "audio"
            continue
        if m := _NAME_NEW.search(line):
            if "video" in m.group("kind") and m.group("name") not in names:
                names.append(m.group("name"))
        elif (m := _NAME_OLD.search(line)) and section == "video" and m.group("name") not in names:
            names.append(m.group("name"))
    return names


def parse_options(stderr: str) -> list[dict[str, Any]]:
    """[{w, h, fps: [..], pixel_formats: [..]}] largest first; MJPEG is reported as pixel format "mjpeg"."""
    modes: dict[tuple[int, int], dict[str, Any]] = {}
    for line in stderr.splitlines():
        m = _OPTION.search(line)
        if not m:
            continue
        fmt = (m.group("codec") or m.group("pix") or "").lower()
        for w, h, f in ((m.group("w0"), m.group("h0"), m.group("f0")), (m.group("w1"), m.group("h1"), m.group("f1"))):
            entry = modes.setdefault((int(w), int(h)), {"w": int(w), "h": int(h), "fps": set(), "pixel_formats": set()})
            entry["fps"].add(int(round(float(f))))
            entry["pixel_formats"].add(fmt)
    return [{"w": e["w"], "h": e["h"], "fps": sorted(e["fps"], reverse=True), "pixel_formats": sorted(e["pixel_formats"])}
            for e in sorted(modes.values(), key=lambda e: e["w"] * e["h"], reverse=True)]


def _ffmpeg_stderr(args: list[str]) -> str:
    try:
        return subprocess.run(["ffmpeg", "-hide_banner", *args], capture_output=True, text=True, timeout=8,
                              errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stderr
    except (subprocess.SubprocessError, OSError):
        return ""


def _cached(key: str, fn: Any) -> Any:
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    value = fn()
    _cache[key] = (time.monotonic(), value)
    return value


def devices() -> list[str]:
    return _cached("devices", lambda: parse_devices(_ffmpeg_stderr(["-list_devices", "true", "-f", "dshow", "-i", "dummy"])))


def formats(name: str) -> list[dict[str, Any]]:
    return _cached(f"opt:{name}", lambda: parse_options(_ffmpeg_stderr(["-f", "dshow", "-list_options", "true", "-i", PREFIX + name])))


def device_name(device: str) -> str:
    return device[len(PREFIX):] if device.startswith(PREFIX) else device


def valid_device(device: str) -> bool:
    return device.startswith(PREFIX) and len(device) > len(PREFIX) and '"' not in device


def exists(device: str) -> bool:
    return device_name(device) in devices()


def input_args(device: str, width: int, height: int) -> list[str]:
    """ffmpeg input options for this mode: MJPEG when the camera offers it at that size (HD frame rates), else raw."""
    for mode in formats(device_name(device)):
        if (mode["w"], mode["h"]) == (width, height):
            if "mjpeg" in mode["pixel_formats"]:
                return ["-vcodec", "mjpeg"]
            raw = [p for p in mode["pixel_formats"] if p != "mjpeg"]
            return ["-pixel_format", raw[0]] if raw else []
    return []


def list_devices() -> list[dict[str, Any]]:
    return [{"device": PREFIX + n, "name": n, "formats": formats(n)} for n in devices()]
