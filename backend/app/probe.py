"""Source probing (ffprobe), RTSP credential masking, USB/file source discovery.

All external commands are argv lists (never a shell string), every call has a hard timeout.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from . import usb_dshow

PROBE_TIMEOUT_S = 8.0
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".ts", ".webm", ".m4v"}
BROWSER_CODECS = {"h264"}  # WebRTC playback in all major browsers
# Typical RTSP paths per vendor, shown next to a "wrong path" error (main stream first, then sub-stream).
VENDOR_PATHS: list[dict[str, str]] = [
    {"vendor": "Hikvision", "main": "/Streaming/Channels/101", "sub": "/Streaming/Channels/102"},
    {"vendor": "Dahua / CP Plus", "main": "/cam/realmonitor?channel=1&subtype=0", "sub": "/cam/realmonitor?channel=1&subtype=1"},
    {"vendor": "Uniview", "main": "/unicast/c1/s0/live", "sub": "/unicast/c1/s1/live"},
    {"vendor": "TP-Link Tapo", "main": "/stream1", "sub": "/stream2"},
    {"vendor": "Axis", "main": "/axis-media/media.amp", "sub": "/axis-media/media.amp?resolution=640x480"},
    {"vendor": "IP Webcam (Android)", "main": "/h264_ulaw.sdp", "sub": ""},
]


# ---------------------------------------------------------------- masking / parsing
_CRED_RE = re.compile(r"^(?P<scheme>rtsps?://)(?P<user>[^:@/]*)(?::(?P<pw>[^@/]*))?@", re.I)


def mask_uri(uri: str | None) -> str | None:
    """rtsp://user:secret@host/x → rtsp://user:****@host/x (contract: credentials always masked)."""
    if not uri:
        return uri
    m = _CRED_RE.match(uri)
    if not m:
        return uri
    user = m.group("user")
    return f"{m.group('scheme')}{user}:****@{uri[m.end():]}" if m.group("pw") is not None else f"{m.group('scheme')}{user}@{uri[m.end():]}"


_URL_IN_TEXT = re.compile(r"(rtsps?://)[^\s/@]*@", re.I)


def scrub(text: str | None) -> str | None:
    """Remove credentials from any text that may quote a camera URL (error messages, logs): rtsp://user:pw@h → rtsp://h."""
    return _URL_IN_TEXT.sub(r"\1***@", text) if text else text


def is_masked(uri: str | None) -> bool:
    return bool(uri) and ":****@" in uri


def with_credentials(uri: str, username: str | None, password: str | None) -> str:
    """Insert username/password into an rtsp URL that has none (editor sends them separately)."""
    if not username or _CRED_RE.match(uri):
        return uri
    from urllib.parse import quote
    m = re.match(r"^(rtsps?://)", uri, re.I)
    if not m:
        return uri
    cred = quote(username, safe="") + (f":{quote(password, safe='')}" if password else "")
    return f"{m.group(1)}{cred}@{uri[m.end():]}"


def rtsp_host_port(uri: str) -> tuple[str, int] | None:
    try:
        parts = urlsplit(uri)
        if parts.scheme.lower() not in ("rtsp", "rtsps") or not parts.hostname:
            return None
        return parts.hostname, parts.port or (322 if parts.scheme.lower() == "rtsps" else 554)
    except ValueError:
        return None


# ---------------------------------------------------------------- reachability (status reasons)
async def tcp_reachability(host: str, port: int, timeout_s: float = 5.0) -> tuple[bool, str, str]:
    """Cheap TCP connect to the camera → (ok, code, human reason). Used to explain why a stream is down."""
    import errno
    import socket
    try:   # resolve separately so a slow/failed DNS lookup is not reported as a connect timeout
        infos = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), 3.0)
        address = infos[0][4][0]
    except (socket.gaierror, asyncio.TimeoutError, IndexError):
        return False, "DNS_FAILED", f"cannot resolve host name {host}"
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(address, port), timeout_s)
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
        return True, "REACHABLE", f"{host}:{port} accepts connections"
    except asyncio.TimeoutError:
        return False, "TIMEOUT", f"no answer from {host}:{port} within {timeout_s:.0f} s (device off, firewalled or wrong IP)"
    except socket.gaierror:
        return False, "DNS_FAILED", f"cannot resolve host name {host}"
    except OSError as exc:
        if exc.errno == errno.EHOSTUNREACH:
            return False, "HOST_UNREACHABLE", f"no device answers at {host} (IP address changed? device asleep? Wi-Fi client isolation?)"
        if exc.errno == errno.ECONNREFUSED:
            return False, "CONNECTION_REFUSED", f"{host} is up but nothing listens on port {port} (stream app stopped or wrong port)"
        if exc.errno == errno.ENETUNREACH:
            return False, "NETWORK_UNREACHABLE", f"no network route to {host} from the server"
        return False, "CONNECT_FAILED", f"cannot connect to {host}:{port}: {exc.strerror or exc}"


# ---------------------------------------------------------------- ffprobe
@dataclass
class ProbeResult:
    ok: bool
    resolution: dict[str, int] | None = None
    fps: float | None = None
    codec: str | None = None
    profile: str | None = None
    latency_ms: int | None = None
    error: str | None = None
    error_code: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_ffprobe_rtsp_timeout_flag: str | None = None


async def _rtsp_timeout_flag() -> str:
    """ffmpeg ≤4.4 calls the RTSP socket timeout `-stimeout`; ffmpeg ≥5 renamed it `-timeout`."""
    global _ffprobe_rtsp_timeout_flag
    if _ffprobe_rtsp_timeout_flag is None:
        out, _ = await _exec(["ffprobe", "-hide_banner", "-h", "demuxer=rtsp"], timeout=5)
        _ffprobe_rtsp_timeout_flag = "-stimeout" if "-stimeout" in out else "-timeout"
    return _ffprobe_rtsp_timeout_flag


async def _exec(argv: list[str], timeout: float) -> tuple[str, str]:
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                stdin=asyncio.subprocess.DEVNULL)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    finally:                                  # timed out or the caller was cancelled: never leave the process behind
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    return out.decode(errors="replace"), err.decode(errors="replace")


def classify_error(stderr: str) -> tuple[str, str]:
    s = stderr.lower()
    table = [
        (("401", "unauthorized"), "AUTH_FAILED", "Wrong username or password (401)."),
        (("403", "forbidden"), "FORBIDDEN", "The camera refused access to this stream (403)."),
        (("404", "not found", "stream not found"), "STREAM_NOT_FOUND", "Wrong stream path: the camera is reachable but has no stream at that path (404)."),
        (("400 bad request",), "STREAM_NOT_FOUND", "The server rejected the stream request (400): the stream path is probably wrong."),
        (("inappropriate ioctl",), "NOT_CAPTURE_DEVICE", "This /dev/video node is not a video capture device (often a webcam's metadata node)."),
        (("connection refused",), "UNREACHABLE", "Connection refused: nothing is listening on that host/port."),
        (("no route to host", "network is unreachable", "host is unreachable"), "UNREACHABLE", "Host unreachable: check the IP address and network."),
        (("name or service not known", "temporary failure in name resolution", "failed to resolve"), "DNS_FAILED", "Could not resolve the camera host name."),
        (("timed out", "timeout", "operation not permitted"), "TIMEOUT", "Timed out waiting for the camera."),
        (("no such file", "does not exist"), "NOT_FOUND", "Source not found."),
        (("device or resource busy",), "DEVICE_BUSY", "The USB device is in use by another application."),
        (("invalid data", "could not find codec"), "INVALID_STREAM", "The source did not return a decodable video stream."),
    ]
    for needles, code, message in table:
        if any(n in s for n in needles):
            return code, message
    last = next((line.strip() for line in reversed(stderr.splitlines()) if line.strip()), "")
    return "PROBE_FAILED", last[:200] or "Probe failed."


def _parse_rate(rate: str | None) -> float | None:
    if not rate or rate in ("0/0", "0/1"):
        return None
    try:
        num, _, den = rate.partition("/")
        value = float(num) / float(den or 1)
        return round(value, 2) if 0 < value < 1000 else None
    except (ValueError, ZeroDivisionError):
        return None


def _result_from_ffprobe(stdout: str, started: float) -> ProbeResult:
    data = json.loads(stdout or "{}")
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if not video:
        return ProbeResult(ok=False, error_code="NO_VIDEO", error="The source has no video stream.")
    codec = video.get("codec_name")
    result = ProbeResult(
        ok=True,
        resolution={"w": int(video["width"]), "h": int(video["height"])} if video.get("width") else None,
        fps=_parse_rate(video.get("avg_frame_rate")) or _parse_rate(video.get("r_frame_rate")),
        codec=codec,
        profile=video.get("profile"),
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    if codec not in BROWSER_CODECS:
        result.warnings.append(f"{(codec or 'unknown').upper()} cannot be played in browsers over WebRTC; configure an H.264 sub-stream.")
    if video.get("has_b_frames"):
        result.warnings.append("Stream uses B-frames; WebRTC playback may stutter. Prefer baseline/main profile without B-frames.")
    return result


_SHOW = ["-show_entries", "stream=codec_type,codec_name,profile,width,height,avg_frame_rate,r_frame_rate,has_b_frames", "-of", "json"]


async def probe_rtsp(uri: str, timeout_s: float = PROBE_TIMEOUT_S, transport: str = "tcp") -> ProbeResult:
    """3 s analysis window: many cameras/phone apps send SPS (resolution) only with keyframes every 2 s;
    a 1 s window missed it in 2 of 3 runs on such a stream."""
    flag = await _rtsp_timeout_flag()
    argv = ["ffprobe", "-v", "error", "-rtsp_transport", transport, flag, str(int(timeout_s * 1_000_000)),
            "-analyzeduration", "3000000", "-probesize", "5000000", *_SHOW, uri]
    result = await _probe(argv, timeout_s + 4)
    if result.ok and result.fps is None:
        result.fps = await measure_fps(uri, flag, timeout_s, transport=transport)
        if result.fps is None:
            result.warnings.append("Frame rate not advertised by the stream and could not be measured.")
    if result.ok and result.resolution is None:
        result.warnings.append("Connected, but the resolution could not be read within 3 s (very long keyframe interval?).")
    return result


async def measure_fps(uri: str, flag: str, timeout_s: float, seconds: float = 2.0, transport: str = "tcp") -> float | None:
    """Fallback when the stream header has no usable frame rate (e.g. r_frame_rate=90000/1, avg 0/0):
    count video packets over `seconds` of timestamps."""
    argv = ["ffprobe", "-v", "error", "-rtsp_transport", transport, flag, str(int(timeout_s * 1_000_000)),
            "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-read_intervals", f"%+{seconds:g}",
            "-of", "csv=p=0", uri]
    try:
        out, _ = await _exec(argv, timeout_s + seconds + 4)
    except (asyncio.TimeoutError, FileNotFoundError):
        return None
    times = sorted(float(t) for t in out.split() if t.replace(".", "", 1).isdigit())
    if len(times) < 3 or times[-1] <= times[0]:
        return None
    fps = (len(times) - 1) / (times[-1] - times[0])
    return round(fps, 1) if 0 < fps < 240 else None


async def probe_usb(device: str, width: int | None = None, height: int | None = None, fps: int | None = None) -> ProbeResult:
    if usb_dshow.is_windows():
        argv = ["ffprobe", "-v", "error", "-f", "dshow", "-rtbufsize", "64M"]
        if width and height:
            modes = await asyncio.to_thread(usb_dshow.formats, usb_dshow.device_name(device))
            if modes and not any((m["w"], m["h"]) == (width, height) for m in modes):
                sizes = ", ".join(f"{m['w']}x{m['h']}" for m in modes)
                return ProbeResult(ok=False, error_code="UNSUPPORTED_MODE", error=f"{usb_dshow.device_name(device)} does not support {width}x{height}. Supported: {sizes}")
            argv += [*usb_dshow.input_args(device, width, height), "-video_size", f"{width}x{height}"]
        if fps:
            argv += ["-framerate", str(fps)]
        return _encoded_by_us(await _probe([*argv, *_SHOW, device], PROBE_TIMEOUT_S))
    argv = ["ffprobe", "-v", "error", "-f", "v4l2"]
    if width and height and (input_format := usb_input_format(device, width, height)):
        argv += ["-input_format", input_format]
    elif width and height and _v4l2_formats(device):
        sizes = ", ".join(f"{f['w']}x{f['h']}" for f in _v4l2_formats(device))
        return ProbeResult(ok=False, error_code="UNSUPPORTED_MODE", error=f"{device} does not support {width}x{height}. Supported: {sizes}")
    if width and height:
        argv += ["-video_size", f"{width}x{height}"]
    if fps:
        argv += ["-framerate", str(fps)]
    argv += [*_SHOW, device]
    return _encoded_by_us(await _probe(argv, PROBE_TIMEOUT_S))


async def probe_file(path: str) -> ProbeResult:
    return _encoded_by_us(await _probe(["ffprobe", "-v", "error", *_SHOW, path], PROBE_TIMEOUT_S))


def _encoded_by_us(result: ProbeResult) -> ProbeResult:
    """USB and file sources are re-encoded to H.264 baseline by our publisher: browser warnings don't apply."""
    result.warnings = [w for w in result.warnings if "WebRTC" not in w]
    return result


async def _probe(argv: list[str], timeout: float) -> ProbeResult:
    started = time.monotonic()
    try:
        out, err = await _exec(argv, timeout)
    except asyncio.TimeoutError:
        return ProbeResult(ok=False, error_code="TIMEOUT", error="Timed out waiting for the source.", latency_ms=int(timeout * 1000))
    except FileNotFoundError:
        return ProbeResult(ok=False, error_code="FFPROBE_MISSING", error="ffprobe is not installed on the server.")
    try:
        result = _result_from_ffprobe(out, started)
    except (ValueError, KeyError):
        result = ProbeResult(ok=False)
    # ffprobe prints "{}" on failure, so a missing stream + any stderr means a real error to classify.
    if not result.ok and err.strip():
        code, message = classify_error(err)
        result = ProbeResult(ok=False, error_code=code, error=message, latency_ms=int((time.monotonic() - started) * 1000))
    elif not result.ok and result.error is None:
        result = ProbeResult(ok=False, error_code="NO_VIDEO", error="The source has no video stream.")
    return result


# ---------------------------------------------------------------- USB devices
USB_DEVICE_RE = re.compile(r"^/dev/video\d+$")


def valid_usb_device(device: str) -> bool:
    """Linux: /dev/videoN (v4l2). Windows: video=<DirectShow name>."""
    return usb_dshow.valid_device(device) if usb_dshow.is_windows() else bool(USB_DEVICE_RE.match(device))


def usb_device_exists(device: str) -> bool:
    return usb_dshow.exists(device) if usb_dshow.is_windows() else Path(device).exists()


def _v4l2_formats(device: str) -> list[dict[str, Any]]:
    """[{w,h,fps:[..], pixel_format}] from `v4l2-ctl --list-formats-ext`. Empty if not a capture node."""
    import subprocess
    if not shutil.which("v4l2-ctl"):
        return []
    try:
        out = subprocess.run(["v4l2-ctl", "-d", device, "--list-formats-ext"], capture_output=True, text=True, timeout=3).stdout
    except (subprocess.SubprocessError, OSError):
        return []
    formats: dict[tuple[int, int], dict[str, Any]] = {}
    pixfmt = None
    size: tuple[int, int] | None = None
    for line in out.splitlines():
        if m := re.search(r"\[\d+\]: '(\w+)'", line):
            pixfmt = m.group(1).lower()
        elif m := re.search(r"Size: Discrete (\d+)x(\d+)", line):
            size = (int(m.group(1)), int(m.group(2)))
            entry = formats.setdefault(size, {"w": size[0], "h": size[1], "fps": set(), "pixel_formats": set()})
            entry["pixel_formats"].add(pixfmt)
        elif (m := re.search(r"\(([\d.]+) fps\)", line)) and size:
            formats[size]["fps"].add(int(float(m.group(1))))
    return [{"w": f["w"], "h": f["h"], "fps": sorted(f["fps"], reverse=True) or [30],
             "pixel_formats": sorted(p for p in f["pixel_formats"] if p)}
            for f in sorted(formats.values(), key=lambda f: f["w"] * f["h"], reverse=True)]


def list_usb_devices() -> list[dict[str, Any]]:
    if usb_dshow.is_windows():
        return usb_dshow.list_devices()
    devices = []
    for node in sorted(Path("/dev").glob("video*"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0)):
        device = str(node)
        if not USB_DEVICE_RE.match(device):
            continue
        formats = _v4l2_formats(device)
        if not formats:
            continue  # metadata/output nodes (e.g. the second /dev/videoN of a UVC webcam)
        name_file = Path("/sys/class/video4linux") / node.name / "name"
        try:
            name = name_file.read_text().strip()
        except OSError:
            name = node.name
        devices.append({"device": device, "name": name, "formats": formats})
    return devices


def usb_input_format(device: str, width: int, height: int) -> str | None:
    """Prefer MJPEG (webcams deliver HD frame rates only as MJPEG), else the first raw format."""
    v4l2_to_ffmpeg = {"mjpg": "mjpeg", "yuyv": "yuyv422", "nv12": "nv12", "h264": "h264"}
    for fmt in _v4l2_formats(device):
        if (fmt["w"], fmt["h"]) == (width, height):
            if "mjpg" in fmt["pixel_formats"]:
                return "mjpeg"
            return next((v4l2_to_ffmpeg[p] for p in fmt["pixel_formats"] if p in v4l2_to_ffmpeg), None)
    return None
