"""Camera registry: storage (JSON file, no DB), MediaMTX path provisioning, status monitor.

Stream efficiency model (instructions: STREAM PROCESSING §1-3):
* Every camera source is pulled ONCE, by MediaMTX. Browsers (WebRTC), snapshots and future
  analytics read from MediaMTX — never from the camera.
* RTSP camera WITH sub-stream:  `cam-x-sub` always-on (cheap; gives authoritative status and
  instant tiles), `cam-x` main on-demand (pulled only while someone watches the focus view).
* RTSP camera WITHOUT sub-stream: `cam-x` always-on (it is the only stream).
* USB / file: an ffmpeg publisher started on demand by MediaMTX (`runOnDemand`) and stopped
  15 s after the last reader leaves — the webcam/encoder is idle when nobody is watching.
* No transcoding for RTSP. USB/file are encoded once to H.264 baseline (browser-safe).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import shlex
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from .mediamtx import RTSP_URL, WEBRTC_PORT, MediaMTX, MediaMTXError
from . import usb_dshow
from .probe import (VIDEO_EXTENSIONS, mask_uri, scrub, probe_file, probe_rtsp, rtsp_host_port, tcp_reachability, usb_device_exists,
                    usb_input_format, valid_usb_device)
from .rtsp_url import normalize_rtsp_url, over_public_internet
from .settings_store import DATA_DIR

log = logging.getLogger("vms.cameras")

MEDIA_DIR = Path(os.environ.get("VMS_MEDIA_DIR", Path(__file__).resolve().parent.parent / "media"))
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
MONITOR_INTERVAL_S = 2.0          # spec: camera drop → UI offline in < 8 s
CONNECT_GRACE_S = 20.0          # 'connecting' until a fresh path had this long to become ready
STALL_TICKS = 2                 # ready but no new bytes for 2 ticks (~4 s) → degraded (MediaMTX drops it at 10 s → offline)
STALL_RESET_TICKS = 8           # a path that is "ready" but delivers nothing for ~16 s is hung (not merely slow): reset it
RESET_MIN_INTERVAL_S = 30.0     # never reset the same path more often than this (no reset storms on a dead camera)
DRIFT_DISCARDED_PER_TICK = 50   # a transcoder whose reader session drops this many packets per tick is falling behind
DRIFT_TICKS = 3                 # ... for this many ticks in a row → its output lags more and more: restart it
WEB_READER_QUERY = "src=web"    # the H.264 transcoder reads the raw path with this query, so only ITS session is drift-watched
                                # (analytics, snapshots and probes read the same raw path and must never restart it)
RECHECK_BASE_S, RECHECK_MAX_S = 5.0, 300.0   # offline: re-run the source check at 5, 10, 20 ... 300 s (± jitter)
CONNECT_WINDOW_LAN_S, CONNECT_WINDOW_INTERNET_S = 8.0, 15.0   # MediaMTX must deliver bytes within this, else the transport/pull is judged failed
FAST_WATCH_S, FAST_WATCH_STEP_S = 30.0, 0.25  # after saving a camera, poll for the first picture this fast
CODEC_NAMES = {"H264": "h264", "H265": "hevc", "M-JPEG": "mjpeg"}
SourceType = Literal["rtsp", "usb", "file"]
Status = Literal["online", "connecting", "offline", "degraded"]


def mediamtx_log_line(path_name: str) -> str | None:
    """Last MediaMTX log line about `path_name` (why its source cannot be pulled), credentials removed."""
    log_file = os.environ.get("VMS_MEDIAMTX_LOG")
    if not log_file:
        return None
    try:
        with open(log_file, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65536))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    tag = f"[path {path_name}]"
    line = next((ln for ln in reversed(lines) if tag in ln), None)
    return scrub(re.sub(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\s*", "", line.replace(tag, "").strip()))[:200] if line else None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class CameraError(Exception):
    def __init__(self, status: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


@dataclass
class CameraRecord:
    id: str
    name: str
    source_type: SourceType
    source_uri: str = ""                       # SECRET: never returned unmasked
    sub_uri: str | None = None                 # SECRET
    usb: dict[str, Any] | None = None          # {device, width, height, fps}
    file: dict[str, Any] | None = None         # {path, loop}
    group: str = ""
    area: str = ""
    tags: list[str] = field(default_factory=list)
    enabled: bool = True
    created_at: str = field(default_factory=now_iso)
    # observed state
    status: Status = "connecting"
    last_seen: str | None = None
    resolution: dict[str, int] | None = None
    fps: float | None = None
    source_codec: str | None = None           # what the CAMERA sends (from MediaMTX's tracks of the raw path)
    status_reason: str | None = None
    provisioned_at: float = 0.0
    ready_since_provision: bool = False       # grace period only until the stream has been up once
    sub_fallback: bool = False                # sub-stream broken but main works → tiles/analytics use main
    sub_problem: str | None = None
    announced_status: str | None = None
    last_probe_at: float = 0.0
    transport: str = "tcp"                    # RTSP transport that worked (tcp first, udp when tcp fails); stored
    transcode_main: bool = False              # browsers cannot play the main codec (H.265, MJPEG...): wall gets an H.264 copy
    transcode_sub: bool = False
    accept_self_signed: bool = False          # rtsps: trust this camera's own certificate (pinned by fingerprint)
    tls_fingerprint: str | None = None        # SHA-256 of the pinned certificate (MediaMTX `sourceFingerprint`)
    next_recheck_at: float = 0.0              # monotonic: when the offline backoff schedule re-checks the source
    recheck_failures: int = 0
    path_resets: int = 0                      # automatic pipeline resets (stalled / drifted); shown in diagnostics
    source_error: str | None = None           # why the background check failed (wrong password, wrong path...); runtime only
    source_error_code: str | None = None
    main_confirmed: bool = False              # transcode_main comes from MediaMTX's tracks (only confirmed flags are persisted)
    sub_confirmed: bool = False
    gen: int = 0                              # bumped by create/update/enable/disable/delete: stale background results are dropped
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)    # serialises every background writer of this camera
    task: Any = field(default=None, repr=False)                              # the camera's single in-flight post-save reconcile
    recent_recorded: bool = False             # runtime: already written to the recent-sources store in this run

    # ---------- MediaMTX naming ----------
    @property
    def path(self) -> str:
        return self.id.lower().replace("_", "-")

    @property
    def sub_path(self) -> str | None:
        return f"{self.path}-sub" if self.source_type == "rtsp" and self.sub_uri else None

    @property
    def tile_path(self) -> str:
        """Path used for wall tiles, snapshots-mode, analytics and status: the sub-stream when there is a
        working one, otherwise the main stream (also when the sub-stream is broken → sub_fallback)."""
        return self.path if self.sub_fallback else (self.sub_path or self.path)

    @property
    def has_substream(self) -> bool:
        return self.sub_path is not None

    @property
    def codec(self) -> str | None:
        """API `codec` is the SOURCE codec; the wall may receive an H.264 copy (stream_codec)."""
        return self.source_codec

    @property
    def stream_codec(self) -> str | None:
        """What browsers receive: the H.264 web copy when the camera's codec is not browser-safe, else the source codec."""
        return "h264" if self.web_tile_path != self.tile_path else self.source_codec

    def web_path(self, path: str) -> str:
        """The path browsers play: the H.264 copy (`<path>-web`) when the camera's codec is not browser-safe."""
        transcoded = self.transcode_sub if path == self.sub_path else self.transcode_main
        return f"{path}-web" if self.source_type == "rtsp" and transcoded else path

    @property
    def web_main_path(self) -> str:
        return self.web_path(self.path)

    @property
    def web_tile_path(self) -> str:
        return self.web_path(self.tile_path)

    @property
    def transcoding(self) -> bool:
        return self.source_type == "rtsp" and (self.transcode_main or (self.transcode_sub and self.has_substream))

    def all_paths(self) -> list[str]:
        return [self.path, f"{self.path}-sub", f"{self.path}-web", f"{self.path}-sub-web"]


# ------------------------------------------------------------------ path configs
X264 = "-c:v libx264 -preset ultrafast -tune zerolatency -profile:v baseline -bf 0 -pix_fmt yuv420p"
VAAPI_DEVICE = os.environ.get("VMS_VAAPI_DEVICE", "/dev/dri/renderD128")
_hw_encode: bool | None = None


def hw_encode_available() -> bool:
    """VAAPI H.264 encoder for USB/file publishers, probed once with a real encode (VMS_HW_ENCODE=off disables).
    Measured on vtest.avi at 2 Mb/s vs libx264 ultrafast: PSNR 45.6 vs 43.5 dB, detection recall 0.9940 vs 0.9925,
    box IoU 0.979 vs 0.973, half the CPU. MediaMTX cannot fall back inside one command, hence the probe."""
    global _hw_encode
    if _hw_encode is None:
        _hw_encode = False
        if os.environ.get("VMS_HW_ENCODE", "auto") != "off" and os.path.exists(VAAPI_DEVICE):
            import subprocess
            try:
                out = subprocess.run(["ffmpeg", "-v", "error", "-vaapi_device", VAAPI_DEVICE, "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10",
                                      "-t", "1", "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-profile:v", "constrained_baseline",
                                      "-bf", "0", "-f", "null", "-"], capture_output=True, timeout=20)
                _hw_encode = out.returncode == 0 and not out.stderr.strip()
            except (subprocess.SubprocessError, OSError):
                _hw_encode = False
    return _hw_encode


def encoder_args(gop: int, kbps: int = 2000) -> tuple[str, str]:
    """(input-side args, output-side args) for a browser-safe H.264 baseline publisher, GPU when available."""
    if hw_encode_available():
        return (f"-vaapi_device {VAAPI_DEVICE} ",
                f"-vf format=nv12,hwupload -c:v h264_vaapi -profile:v constrained_baseline -bf 0 -g {gop} -b:v {kbps}k -maxrate {kbps}k")
    return ("", f"{X264} -g {gop} -b:v {kbps}k -maxrate {kbps}k -bufsize {kbps // 2}k")


def path_configs(cam: CameraRecord) -> dict[str, dict[str, Any]]:
    """MediaMTX path configuration(s) for one camera."""
    if cam.source_type == "rtsp":
        def pull(uri: str, on_demand: bool) -> dict[str, Any]:
            conf: dict[str, Any] = {"source": uri, "rtspTransport": cam.transport if cam.transport in ("tcp", "udp") else "tcp",
                                    "sourceOnDemand": on_demand}
            if cam.accept_self_signed and cam.tls_fingerprint and uri.lower().startswith("rtsps://"):
                conf["sourceFingerprint"] = cam.tls_fingerprint        # pinned: MediaMTX trusts exactly this certificate
            if on_demand:
                conf |= {"sourceOnDemandStartTimeout": "10s", "sourceOnDemandCloseAfter": "15s"}
            return conf
        if cam.sub_uri:
            # Normally main is on demand. In sub-stream fallback main becomes the always-on stream; the sub path
            # stays provisioned so its recovery is noticed.
            confs = {cam.path: pull(cam.source_uri, not cam.sub_fallback), cam.sub_path: pull(cam.sub_uri, False)}  # type: ignore[dict-item]
        else:
            confs = {cam.path: pull(cam.source_uri, False)}
        # Analytics keeps reading the original paths; the wall reads an on-demand H.264 copy of each non-H.264 one.
        for src, flag in ((cam.path, cam.transcode_main), (cam.sub_path, cam.transcode_sub)):
            if src and flag:
                confs[f"{src}-web"] = transcode_publisher(src, wide=src == cam.path and bool(cam.resolution and cam.resolution["w"] > 1280))
        return confs

    if cam.source_type == "usb":
        usb = cam.usb or {}
        device, w, h, fps = usb["device"], int(usb["width"]), int(usb["height"]), int(usb["fps"])
        pre, enc = encoder_args(gop=fps)
        if usb_dshow.is_windows():                      # DirectShow: device = "video=<name>"
            src = f"-f dshow -rtbufsize 100M {' '.join(usb_dshow.input_args(device, w, h))} "
        else:
            input_format = usb_input_format(device, w, h)
            src = "-f v4l2 " + (f"-input_format {input_format} " if input_format else "")
        cmd = (f"ffmpeg -nostdin -hide_banner -loglevel error {pre}{src}-video_size {w}x{h} -framerate {fps} "
               f"-i {shlex.quote(device)} -an {enc} -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:$RTSP_PORT/$MTX_PATH")
        return {cam.path: on_demand_publisher(cmd)}

    file = cam.file or {}
    loop = "-stream_loop -1 " if file.get("loop", True) else ""
    pre, enc = encoder_args(gop=25)
    cmd = (f"ffmpeg -nostdin -hide_banner -loglevel error {pre}-re {loop}-i {shlex.quote(str(file['path']))} "
           f"-an {enc} -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:$RTSP_PORT/$MTX_PATH")
    return {cam.path: on_demand_publisher(cmd)}


def transcode_publisher(src_path: str, wide: bool = False) -> dict[str, Any]:
    """H.264 copy of an existing MediaMTX path (the camera is still pulled once). Runs only while someone watches.
    Same encoder choice as USB/file (VAAPI when probed, else x264 ultrafast/zerolatency); main streams wider than
    1280 px are scaled down in software so a 4K camera does not swamp the CPU."""
    pre, enc = encoder_args(gop=25)
    scale = "-vf scale=1280:-2 " if wide and not hw_encode_available() else ""
    cmd = (f"ffmpeg -nostdin -hide_banner -loglevel error {pre}-fflags nobuffer -flags low_delay -max_delay 0 -reorder_queue_size 0 -probesize 100000 -analyzeduration 200000 -rtsp_transport tcp -i rtsp://127.0.0.1:$RTSP_PORT/{src_path}?{WEB_READER_QUERY} "
           f"-an {scale}{enc} -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:$RTSP_PORT/$MTX_PATH")
    return on_demand_publisher(cmd)


def on_demand_publisher(cmd: str) -> dict[str, Any]:
    return {"source": "publisher", "runOnDemand": cmd, "runOnDemandRestart": True,
            "runOnDemandStartTimeout": "15s", "runOnDemandCloseAfter": "15s"}


# ------------------------------------------------------------------ validation
def resolve_media_file(path: str) -> Path:
    """Only files inside MEDIA_DIR with a video extension (no path traversal)."""
    candidate = (MEDIA_DIR / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    media = MEDIA_DIR.resolve()
    if media not in candidate.parents or candidate.suffix.lower() not in VIDEO_EXTENSIONS or not candidate.is_file():
        raise CameraError(422, "VALIDATION_ERROR", f"File must be a video inside {media}", field="file.path")
    return candidate


def list_media_files() -> list[dict[str, Any]]:
    if not MEDIA_DIR.is_dir():
        return []
    return [{"path": p.name, "size_mb": round(p.stat().st_size / 1e6, 1)}
            for p in sorted(MEDIA_DIR.iterdir()) if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS]


def _valid_port(uri: str) -> bool:
    """False for a port outside 1-65535 (urlsplit raises for > 65535; 0 is never a camera port)."""
    from urllib.parse import urlsplit
    try:
        port = urlsplit(uri).port
    except ValueError:
        return False
    return port is None or 1 <= port <= 65535


def validate_source(source_type: str, source_uri: str | None, sub_uri: str | None,
                    usb: dict[str, Any] | None, file: dict[str, Any] | None) -> dict[str, Any]:
    if source_type == "rtsp":
        source_uri = normalize_rtsp_url(source_uri or "") or None
        sub_uri = normalize_rtsp_url(sub_uri or "") or None
        if not source_uri or not re.match(r"^rtsps?://[^\s/]+", source_uri, re.I):
            raise CameraError(422, "VALIDATION_ERROR", "RTSP URL must start with rtsp://host", field="source_uri")
        if sub_uri and not re.match(r"^rtsps?://[^\s/]+", sub_uri, re.I):
            raise CameraError(422, "VALIDATION_ERROR", "Sub-stream URL must start with rtsp://host", field="sub_uri")
        main, sub = source_uri.strip(), (sub_uri or "").strip() or None
        from .security.netpolicy import host_problem
        for uri, name in ((main, "source_uri"), (sub, "sub_uri")):
            if not uri:
                continue
            if re.search(r"[\s`$;|<>\"'\\]", uri):          # never shell-interpreted, but refuse anything shell-like
                raise CameraError(422, "VALIDATION_ERROR", "URL contains characters that are not allowed", field=name)
            if not _valid_port(uri):
                raise CameraError(422, "VALIDATION_ERROR", "URL port must be between 1 and 65535", field=name)
            hp = rtsp_host_port(uri)
            if hp and (problem := host_problem(hp[0])):
                raise CameraError(422, "HOST_NOT_ALLOWED", problem, field=name)
        # Same URL twice = no real sub-stream; pulling it twice would only double the load on the camera.
        if sub is not None and sub.rstrip("/") == main.rstrip("/"):
            sub = None
        return {"source_uri": main, "sub_uri": sub, "usb": None, "file": None}
    if source_type == "usb":
        if not usb or not valid_usb_device(str(usb.get("device", ""))):
            want = "video=<camera name>" if usb_dshow.is_windows() else "/dev/videoN"
            raise CameraError(422, "VALIDATION_ERROR", f"USB device must look like {want}", field="usb.device")
        try:
            clean = {"device": usb["device"], "width": int(usb.get("width") or 1280), "height": int(usb.get("height") or 720), "fps": int(usb.get("fps") or 30)}
        except (TypeError, ValueError):
            raise CameraError(422, "VALIDATION_ERROR", "USB width/height/fps must be integers", field="usb")
        if not (16 <= clean["width"] <= 7680 and 16 <= clean["height"] <= 4320 and 1 <= clean["fps"] <= 120):
            raise CameraError(422, "VALIDATION_ERROR", "USB resolution/fps out of range", field="usb")
        return {"source_uri": clean["device"], "sub_uri": None, "usb": clean, "file": None}
    if source_type == "file":
        if not file or not file.get("path"):
            raise CameraError(422, "VALIDATION_ERROR", "file.path is required", field="file.path")
        resolved = resolve_media_file(str(file["path"]))
        return {"source_uri": f"file://{resolved.name}", "sub_uri": None, "usb": None,
                "file": {"path": str(resolved), "loop": bool(file.get("loop", True))}}
    raise CameraError(422, "VALIDATION_ERROR", "source_type must be rtsp, usb or file", field="source_type")


# ------------------------------------------------------------------ registry
class CameraRegistry:
    def __init__(self, mediamtx: MediaMTX, store_path: Path | None = None) -> None:
        self.mtx = mediamtx
        self.store_path = store_path or DATA_DIR / "cameras.json"
        self.cameras: dict[str, CameraRecord] = {}
        self._lock = asyncio.Lock()
        self._monitor: asyncio.Task[None] | None = None
        self._last_bytes: dict[str, tuple[int, int, int]] = {}   # path → (bytes, frames_in_error, stall_ticks)
        self._reach_cache: dict[tuple[str, int], tuple[float, tuple[bool, str, str]]] = {}
        self._reach_sem = asyncio.Semaphore(16)
        self.public_base: str | None = None
        self.recent: Any = None                  # RecentSources (set by main; optional so the registry works alone)
        self._bg: set[asyncio.Task[Any]] = set()
        self._stall: dict[str, tuple[int, int]] = {}             # path → (last inbound bytes, consecutive unchanged ticks)
        self._last_reset: dict[str, float] = {}                  # path → monotonic time of the last automatic reset
        self._drift: dict[str, tuple[int, int]] = {}             # reader-session id → (discarded packets, ticks falling behind)
        # Hooks set by the analytics session manager (kept optional so the registry works alone).
        self.session_of_camera: Callable[[str], str | None] = lambda camera_id: None
        self.on_status_change: Callable[[CameraRecord], None] = lambda cam: None
        self.analytics_of_camera: Callable[[str], dict[str, Any]] = lambda camera_id: {"session_id": None, "algorithm_id": None, "mode": "none"}

    # ---------- persistence ----------
    def load(self) -> None:
        try:
            rows = json.loads(self.store_path.read_text())
        except (OSError, ValueError):
            rows = []
        fields = set(CameraRecord.__dataclass_fields__)
        from .security import crypto
        migrate = False
        for row in rows:
            row = {**row, "source_codec": row.get("source_codec", row.get("codec"))}           # files written before the split
            cam = CameraRecord(**{k: v for k, v in row.items() if k in fields})
            if cam.source_type == "rtsp":
                migrate |= not crypto.is_encrypted(cam.source_uri) or bool(cam.sub_uri and not crypto.is_encrypted(cam.sub_uri))
                try:
                    cam.source_uri, cam.sub_uri = crypto.decrypt(cam.source_uri) or "", crypto.decrypt(cam.sub_uri)
                except ValueError:
                    log.warning("camera %s: stored credentials cannot be decrypted; re-enter its URL", cam.id)
                    cam.source_uri, cam.sub_uri, cam.enabled = "", None, False
            cam.status, cam.provisioned_at = "connecting", 0.0
            cam.main_confirmed, cam.sub_confirmed = cam.transcode_main, cam.transcode_sub
            if cam.sub_uri and cam.sub_uri.rstrip("/") == cam.source_uri.rstrip("/"):
                cam.sub_uri = None          # same rule as validate_source: identical URL is not a sub-stream
            self.cameras[cam.id] = cam
        if migrate:
            self.save()                     # files from older versions: camera passwords encrypted from now on

    def save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".tmp")
        keep = ("id", "name", "source_type", "source_uri", "sub_uri", "usb", "file", "group", "area", "tags",
                "enabled", "created_at", "last_seen", "resolution", "fps", "source_codec", "transport", "transcode_main", "transcode_sub",
                "accept_self_signed", "tls_fingerprint")
        from .security import crypto
        rows = []
        for c in self.cameras.values():
            row = {k: getattr(c, k) for k in keep}
            row["codec"] = c.source_codec                     # older readers
            row["transcode_main"], row["transcode_sub"] = c.transcode_main and c.main_confirmed, c.transcode_sub and c.sub_confirmed
            if c.source_type == "rtsp":                       # URLs carry camera passwords: encrypted at rest
                row["source_uri"], row["sub_uri"] = crypto.encrypt(c.source_uri), crypto.encrypt(c.sub_uri)
            rows.append(row)
        tmp.write_text(json.dumps(rows, indent=2))
        os.chmod(tmp, 0o600)  # owner-only as well
        tmp.replace(self.store_path)

    # ---------- lifecycle ----------
    async def start(self) -> None:
        self.load()
        self._monitor = asyncio.create_task(self._monitor_loop())

    async def stop(self) -> None:
        if self._monitor:
            self._monitor.cancel()
        for task in list(self._bg):                    # no background check outlives the registry
            task.cancel()

    def get(self, camera_id: str) -> CameraRecord:
        cam = self.cameras.get(camera_id) or next((c for c in self.cameras.values() if c.id.lower() == camera_id.lower()), None)
        if not cam:
            raise CameraError(404, "NOT_FOUND", f"Camera {camera_id} not found", camera_id=camera_id)
        return cam

    def next_id(self) -> str:
        used = {c.id.upper() for c in self.cameras.values()}
        n = 1
        while f"CAM-{n:03d}" in used:
            n += 1
        return f"CAM-{n:03d}"

    def _check_id(self, camera_id: str, current: str | None = None) -> None:
        if not ID_RE.match(camera_id):
            raise CameraError(422, "VALIDATION_ERROR", "ID: letters, digits, '-' or '_' (max 32), must start with a letter or digit", field="id")
        clash = next((c for c in self.cameras.values() if c.id.lower() == camera_id.lower() and c.id != current), None)
        if clash:
            raise CameraError(409, "CAMERA_ID_CONFLICT", f"Camera ID {camera_id} already exists", camera_id=camera_id)

    # ---------- provisioning ----------
    async def provision(self, cam: CameraRecord) -> None:
        if not cam.enabled:
            await self.unprovision(cam)
            cam.status, cam.status_reason = "offline", "disabled"
            return
        try:
            wanted = path_configs(cam)
            for name in cam.all_paths():
                if name not in wanted:
                    await self.mtx.delete_path(name)
            for name, conf in wanted.items():
                await self.mtx.put_path(name, conf)
            cam.provisioned_at = time.monotonic()
            cam.ready_since_provision = False
            cam.status, cam.status_reason = "connecting", None
        except MediaMTXError as exc:
            cam.status, cam.status_reason = "offline", f"media server: {scrub(str(exc))}"

    async def _provision_current(self, cam: CameraRecord, gen: int, **changes: Any) -> bool:
        """Background re-provision (pin, UDP fallback): under the registry lock so it never interleaves with an edit's
        own MediaMTX writes, and dropped when the camera was edited/deleted meanwhile. `changes` are applied only then."""
        async with self._lock:
            if self._stale(cam, gen):
                return False
            for key, value in changes.items():
                setattr(cam, key, value)
            await self.provision(cam)
            return True

    async def unprovision(self, cam: CameraRecord) -> None:
        for name in cam.all_paths():
            try:
                await self.mtx.delete_path(name)
            except MediaMTXError:
                pass

    # ---------- CRUD ----------
    async def create(self, data: dict[str, Any]) -> CameraRecord:
        async with self._lock:
            camera_id = (data.get("id") or "").strip() or self.next_id()
            self._check_id(camera_id)
            source = validate_source(data["source_type"], data.get("source_uri"), data.get("sub_uri"), data.get("usb"), data.get("file"))
            cam = CameraRecord(id=camera_id, name=data["name"].strip(), source_type=data["source_type"], group=(data.get("group") or "").strip(),
                               area=(data.get("area") or "").strip(), tags=list(dict.fromkeys(t.strip() for t in data.get("tags") or [] if t.strip())),
                               enabled=data.get("enabled", True), transport="udp" if data.get("transport") == "udp" else "tcp",
                               accept_self_signed=bool(data.get("accept_self_signed")), **source)
            cam.gen = 1
            self.cameras[cam.id] = cam
            await self.provision(cam)
            self.save()
        self._after_save(cam)
        return cam

    async def update(self, camera_id: str, data: dict[str, Any]) -> CameraRecord:
        async with self._lock:
            cam = self.get(camera_id)
            cam.gen += 1                                   # in-flight background work for the old settings must not write
            old_path = cam.path
            new_id = (data.get("new_id") or data.get("id") or cam.id).strip()
            if new_id != cam.id:
                self._check_id(new_id, current=cam.id)
                if (sid := self.session_of_camera(cam.id)):
                    raise CameraError(409, "CAMERA_IN_SESSION", f"Stop analytics session {sid} before renaming {cam.id}", session_id=sid)
            source_changed = False
            if any(k in data for k in ("source_type", "source_uri", "sub_uri", "usb", "file")):
                stype = data.get("source_type", cam.source_type)
                uri = data.get("source_uri", cam.source_uri)
                if uri and ":****@" in uri:      # masked value sent back unchanged → keep the stored secret
                    uri = cam.source_uri
                sub = data.get("sub_uri", cam.sub_uri)
                if sub and ":****@" in sub:
                    sub = cam.sub_uri
                source = validate_source(stype, uri, sub, data.get("usb", cam.usb), data.get("file", cam.file))
                source_changed = stype != cam.source_type or any(getattr(cam, k) != v for k, v in source.items())
                if source_changed:
                    cam.sub_fallback, cam.sub_problem = False, None
                    cam.transport, cam.transcode_main, cam.transcode_sub = data.get("transport") or "tcp", False, False
                    cam.source_error = cam.source_error_code = None
                    cam.recent_recorded = False
                cam.source_type = stype
                for k, v in source.items():
                    setattr(cam, k, v)
            for key in ("name", "group", "area"):
                if key in data and data[key] is not None:
                    setattr(cam, key, str(data[key]).strip())
            if "tags" in data and data["tags"] is not None:
                cam.tags = list(dict.fromkeys(t.strip() for t in data["tags"] if t.strip()))
            if data.get("accept_self_signed") is not None and bool(data["accept_self_signed"]) != cam.accept_self_signed:
                cam.accept_self_signed, cam.tls_fingerprint, source_changed = bool(data["accept_self_signed"]), None, True
            enabled_changed = "enabled" in data and data["enabled"] is not None and bool(data["enabled"]) != cam.enabled
            if enabled_changed:
                cam.enabled = bool(data["enabled"])
            if new_id != cam.id:
                del self.cameras[cam.id]
                cam.id = new_id
                self.cameras[cam.id] = cam
            if cam.path != old_path:
                for name in (old_path, f"{old_path}-sub", f"{old_path}-web", f"{old_path}-sub-web"):
                    try:
                        await self.mtx.delete_path(name)
                    except MediaMTXError:
                        pass
            if source_changed or enabled_changed or cam.path != old_path:
                cam.resolution = cam.fps = cam.source_codec = None
                await self.provision(cam)
            self.save()
        if source_changed:
            self._after_save(cam)
        return cam

    async def delete(self, camera_id: str) -> None:
        async with self._lock:
            cam = self.get(camera_id)
            if (sid := self.session_of_camera(cam.id)):
                raise CameraError(409, "CAMERA_IN_SESSION", f"Stop analytics session {sid} before deleting {cam.id}", session_id=sid)
            cam.gen += 1
            if cam.task and not cam.task.done():
                cam.task.cancel()
            await self.unprovision(cam)
            del self.cameras[cam.id]
            self.save()

    # ---------- background source check (replaces the old manual "Test connection" step) ----------
    def _after_save(self, cam: CameraRecord) -> None:
        """Right after create/update ONE ordered task per camera runs: check -> provision -> wait for MediaMTX -> read tracks ->
        transcode decision -> refresh stream info. A newer save cancels the previous task (and bumped cam.gen already)."""
        if os.environ.get("VMS_SOURCE_CHECK", "on") != "off":
            self._start_reconcile(cam, cancel_previous=True)
            gen = cam.gen
            self._spawn(self._fast_watch(cam, gen))
        else:
            self._spawn(self.refresh_probe(cam))

    def _start_reconcile(self, cam: CameraRecord, cancel_previous: bool) -> None:
        if cam.task and not cam.task.done():
            if not cancel_previous:
                return
            cam.task.cancel()
        task = asyncio.create_task(self._reconcile(cam, cam.gen))
        cam.task = task
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def _stale(self, cam: CameraRecord, gen: int) -> bool:
        """True when this camera was edited, disabled, renamed or deleted since the background work started."""
        return self.cameras.get(cam.id) is not cam or cam.gen != gen

    async def _reconcile(self, cam: CameraRecord, gen: int) -> None:
        try:
            async with cam.lock:
                if self._stale(cam, gen) or not cam.enabled:
                    return
                await self._check_locked(cam, gen)
                if not self._stale(cam, gen):
                    await self._refresh_info(cam, gen, delay=0.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:   # a failing check must never take the registry down
            log.warning("camera %s: background check failed unexpectedly: %s", cam.id, exc)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _fast_watch(self, cam: CameraRecord, gen: int | None = None) -> None:
        """Flip a new camera to online the moment its path is ready (the 2 s monitor tick would add up to 2 s)."""
        gen = cam.gen if gen is None else gen
        deadline = time.monotonic() + FAST_WATCH_S
        while time.monotonic() < deadline and not self._stale(cam, gen) and cam.enabled and cam.status == "connecting" and not cam.source_error:
            try:
                runtime = await self.mtx.refresh_runtime()
            except (MediaMTXError, RuntimeError):
                return
            if not self._stale(cam, gen) and (runtime.get(cam.tile_path) or {}).get("ready"):
                cam.ready_since_provision, cam.status, cam.status_reason, cam.last_seen = True, "online", None, now_iso()
                cam.announced_status = "online"
                self.on_status_change(cam)
                return
            await asyncio.sleep(FAST_WATCH_STEP_S)

    async def check_source(self, cam: CameraRecord) -> None:
        """Re-run the camera's check (serialised with every other background writer of this camera)."""
        gen = cam.gen
        async with cam.lock:
            if not self._stale(cam, gen):
                await self._check_locked(cam, gen)

    async def _check_locked(self, cam: CameraRecord, gen: int) -> None:
        """RTSP: MediaMTX pull (transport, codec, web copy) + advisory check. USB/file: open it once. Failure -> reason on the camera."""
        if not cam.enabled or cam.id not in self.cameras:
            return
        try:
            if cam.source_type == "rtsp":
                await self._reconcile_rtsp(cam, gen)
            elif cam.source_type == "file" and cam.file:
                result = await probe_file(cam.file["path"])
                cam.source_error, cam.source_error_code = (None, None) if result.ok else (result.error, result.error_code)
            elif cam.source_type == "usb" and cam.usb and not (self.mtx.runtime.get(cam.path) or {}).get("ready"):
                from .probe import probe_usb
                result = await probe_usb(cam.usb["device"], cam.usb["width"], cam.usb["height"], cam.usb["fps"])
                cam.source_error, cam.source_error_code = (None, None) if result.ok else (result.error, result.error_code)
        except Exception as exc:   # a failing check must never take the registry down
            log.warning("camera %s: source check failed unexpectedly: %s", cam.id, exc)

    # ---------- MediaMTX is the source of truth for transport and codec ----------
    def _connect_window(self, cam: CameraRecord) -> float:
        return CONNECT_WINDOW_INTERNET_S if over_public_internet(cam.source_uri) else CONNECT_WINDOW_LAN_S

    async def _flowing(self, cam: CameraRecord, window: float, gen: int, abort: Callable[[], bool] = lambda: False) -> bool:
        """True once MediaMTX reports the camera's tile path ready AND its inbound byte counter rises (>= 2 samples).
        A probe that succeeds proves nothing about MediaMTX's own RTSP client; this does."""
        deadline = time.monotonic() + window
        first: int | None = None
        while time.monotonic() < deadline and not self._stale(cam, gen) and cam.enabled:
            try:
                runtime = await self.mtx.refresh_runtime()
            except MediaMTXError:
                return False
            path = runtime.get(cam.tile_path) or {}
            if path.get("ready"):
                inbound = int(path.get("inboundBytes", path.get("bytesReceived", 0)) or 0)
                if first is None:
                    first = inbound
                elif inbound > first:
                    return True
            elif abort():
                return False
            await asyncio.sleep(FAST_WATCH_STEP_S)
        return False

    async def _reconcile_rtsp(self, cam: CameraRecord, gen: int) -> None:
        """The advisory check gives human reasons and a hint; MediaMTX decides. Order: (rtsps self-signed: pin first) →
        wait for bytes over TCP → if none and the check did not fail outright, try UDP → persist the transport that
        really flowed → read the codec from MediaMTX's tracks of the RAW path → decide the H.264 web copy."""
        from .source_check import check_rtsp
        checking = asyncio.ensure_future(check_rtsp(cam.source_uri, cam.sub_uri, cam.transport, cam.accept_self_signed, cam.tls_fingerprint))
        try:
            if cam.accept_self_signed and cam.source_uri.lower().startswith("rtsps://") and not cam.tls_fingerprint:
                first = await checking                          # the fingerprint to pin comes from the check
                if self._stale(cam, gen):
                    return
                if first.ok and first.fingerprint:              # trust on first use, then pinned: a swapped certificate is refused
                    if not await self._provision_current(cam, gen, tls_fingerprint=first.fingerprint):
                        return
            window = self._connect_window(cam)
            failed_early = lambda: checking.done() and not checking.cancelled() and checking.exception() is None and not checking.result().ok  # noqa: E731
            flowing = await self._flowing(cam, window, gen, abort=failed_early)
            res = await checking
            if self._stale(cam, gen):
                return                                          # edited/deleted while we waited: this result belongs to old settings
            if not flowing and res.ok and cam.transport == "tcp":
                # TCP gave nothing although the camera answers: try UDP
                if not await self._provision_current(cam, gen, transport="udp"):
                    return
                flowing = await self._flowing(cam, window, gen)
                if self._stale(cam, gen):
                    return
                if not flowing and not await self._provision_current(cam, gen, transport="tcp"):
                    return
            if self._stale(cam, gen):
                return
            if not flowing:
                self._pull_failed(cam, res)
                return
            cam.source_error = cam.source_error_code = None
            self._apply_tracks(cam, self.mtx.runtime, hint=res if res.ok else None)
            self.save()                                         # transport persisted only now: MediaMTX really received bytes
        finally:
            if not checking.done():
                checking.cancel()

    def _pull_failed(self, cam: CameraRecord, res: Any) -> None:
        if not res.ok:                                          # the camera itself is the problem: the check says what
            cam.source_error, cam.source_error_code = scrub(res.error), res.error_code
            return
        line = mediamtx_log_line(cam.tile_path)
        cam.source_error_code = "PULL_FAILED"
        cam.source_error = "camera answers, but the media server cannot pull the stream" + (f" ({line})" if line else "")

    def _apply_tracks(self, cam: CameraRecord, runtime: dict[str, dict[str, Any]], hint: Any = None) -> None:
        """Codec and H.264-web-copy decision from MediaMTX's tracks of each RAW path (never from a probe or the copy)."""
        if cam.source_type != "rtsp":
            return
        changed = False
        for raw, is_sub in ((cam.path, False), (cam.sub_path, True)):
            if not raw or (is_sub and not cam.sub_path):
                continue
            track = next(iter((runtime.get(raw) or {}).get("tracks2") or []), None)
            flag = "transcode_sub" if is_sub else "transcode_main"
            if track and track.get("codec"):
                needs = track["codec"] != "H264"
                if getattr(cam, flag) != needs or not getattr(cam, "sub_confirmed" if is_sub else "main_confirmed"):
                    changed = changed or getattr(cam, flag) != needs
                    setattr(cam, flag, needs)
                    setattr(cam, "sub_confirmed" if is_sub else "main_confirmed", True)
                if is_sub == (cam.tile_path == cam.sub_path):
                    cam.source_codec = CODEC_NAMES.get(track["codec"], track["codec"].lower())
            elif hint is not None and not is_sub and not cam.main_confirmed and hint.main and hint.main.codec:
                needs = hint.main.codec.lower() not in ("h264",)    # provisional (path not pulled yet): corrected by the tracks, never persisted
                changed = changed or getattr(cam, flag) != needs
                setattr(cam, flag, needs)
                cam.source_codec = cam.source_codec or hint.main.codec
        if changed:
            cam.provisioned_at = 0.0                            # next tick re-provisions with/without the H.264 copy

    def _record_recent(self, cam: CameraRecord) -> None:
        """First time a camera is online in this run → remember its source for the Recent drop-down."""
        if self.recent is None or cam.recent_recorded or cam.status != "online":
            return
        cam.recent_recorded = True
        try:
            if cam.source_type == "rtsp":
                self.recent.record_rtsp(cam.source_uri, cam.sub_uri, cam.transport, cam.source_codec, cam.resolution, cam.name, now_iso())
            elif cam.source_type == "usb" and cam.usb:
                self.recent.record_usb(cam.usb["device"], {k: cam.usb[k] for k in ("width", "height", "fps")}, cam.name, now_iso())
        except (OSError, ValueError) as exc:
            log.warning("recent sources not saved: %s", exc)

    # ---------- probing registered cameras (through MediaMTX, so the camera is pulled once) ----------
    async def refresh_probe(self, cam: CameraRecord, delay: float = 1.0) -> None:
        """Resolution / fps of a registered camera (never its RTSP codec: that comes from MediaMTX's tracks of the raw path)."""
        gen = cam.gen
        cam.last_probe_at = time.monotonic()
        await asyncio.sleep(delay)
        async with cam.lock:
            await self._refresh_info(cam, gen, delay=0.0)

    async def _refresh_info(self, cam: CameraRecord, gen: int, delay: float) -> None:
        """Caller holds cam.lock. Results of an older generation are dropped."""
        await asyncio.sleep(delay)
        for _ in range(3):
            if self._stale(cam, gen) or not cam.enabled:
                return
            result = await (probe_file(cam.file["path"]) if cam.source_type == "file" and cam.file else probe_rtsp(f"{RTSP_URL}/{cam.path}", 10))
            if self._stale(cam, gen):
                return
            if result.ok:
                cam.resolution, cam.fps = result.resolution, result.fps
                if cam.source_type == "file":
                    cam.source_codec = result.codec                   # RTSP codec comes from MediaMTX's tracks only
                self.save()
                return
            await asyncio.sleep(5)

    # ---------- status monitor ----------
    async def _monitor_loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # keep monitoring whatever happens
                pass
            await asyncio.sleep(MONITOR_INTERVAL_S)

    async def tick(self) -> None:
        try:
            configured = await self.mtx.configured_paths()
            runtime = await self.mtx.refresh_runtime()
        except MediaMTXError as exc:
            for cam in self.cameras.values():
                before = cam.status
                cam.status, cam.status_reason = "offline", f"media server unreachable ({scrub(str(exc))})"
                cam.provisioned_at = 0.0
                if before != "offline":
                    self.on_status_change(cam)
            return
        # Re-provision anything MediaMTX lost (e.g. it restarted) or never got.
        for cam in list(self.cameras.values()):
            if cam.enabled and (cam.provisioned_at == 0.0 or any(name not in configured for name in path_configs(cam))):
                await self.provision(cam)
        for cam in list(self.cameras.values()):
            if cam.enabled and cam.source_type == "rtsp" and cam.sub_uri:
                await self._check_substream(cam, runtime)
        for cam in self.cameras.values():
            self._update_status(cam, runtime)
        await self._explain_failures(runtime)
        await self._supervise(runtime)
        now = time.monotonic()
        for cam in self.cameras.values():
            if cam.status in ("online", "degraded") and (cam.resolution is None or cam.fps is None) and now - cam.last_probe_at > 60:
                cam.last_probe_at = now
                asyncio.create_task(self.refresh_probe(cam, delay=0))
        for cam in self.cameras.values():
            self._record_recent(cam)
        for cam in self.cameras.values():
            if cam.status != cam.announced_status:      # push camera_status only on real changes
                cam.announced_status = cam.status
                self.on_status_change(cam)

    # ---------- supervision: hung paths, drifting transcoders, offline re-checks (24/7 operation) ----------
    async def reset_path(self, name: str, reason: str) -> None:
        """Delete + re-create one MediaMTX path: this restarts its source pull or its transcoder process."""
        cam = next((c for c in self.cameras.values() if name in c.all_paths()), None)
        conf = path_configs(cam).get(name) if cam else None
        if cam is None or conf is None or time.monotonic() - self._last_reset.get(name, -1e9) < RESET_MIN_INTERVAL_S:
            return
        self._last_reset[name] = time.monotonic()
        cam.path_resets += 1
        log.warning("camera %s: resetting path %s (%s)", cam.id, name, reason)
        try:
            await self.mtx.delete_path(name)
            await self.mtx.put_path(name, conf)
        except MediaMTXError as exc:
            log.warning("camera %s: reset of %s failed: %s", cam.id, name, scrub(str(exc)))
        self._stall.pop(name, None)

    async def _supervise(self, runtime: dict[str, dict[str, Any]]) -> None:
        live = {n for c in self.cameras.values() for n in c.all_paths()}
        for gone in [n for n in self._stall if n not in live]:      # deleted cameras leave nothing behind
            self._stall.pop(gone, None)
            self._last_reset.pop(gone, None)
        for cam in list(self.cameras.values()):
            if not cam.enabled:
                continue
            for name in cam.all_paths():
                path = runtime.get(name)
                if not path or not path.get("ready"):
                    self._stall.pop(name, None)
                    continue
                inbound = int(path.get("inboundBytes", path.get("bytesReceived", 0)) or 0)
                prev = self._stall.get(name)
                ticks = (prev[1] + 1) if prev and inbound == prev[0] else 0
                self._stall[name] = (inbound, ticks)
                if ticks >= STALL_RESET_TICKS:
                    await self.reset_path(name, f"no data for {ticks * MONITOR_INTERVAL_S:.0f} s")
            await self._recheck_if_offline(cam)
        await self._watch_drift()

    async def _watch_drift(self) -> None:
        """Latency must not grow: a transcoder that cannot keep up makes MediaMTX discard packets for its reader session;
        sustained discards → restart that transcoder (it re-reads the live edge instead of an ever-older backlog)."""
        web = {c.path: f"{c.path}-web" for c in self.cameras.values() if c.transcode_main} | \
              {c.sub_path: f"{c.sub_path}-web" for c in self.cameras.values() if c.sub_path and c.transcode_sub}
        if not web:
            self._drift.clear()
            return
        try:
            sessions = await self.mtx.rtsp_sessions()
        except (MediaMTXError, AttributeError):
            return
        seen = set()
        for sess in sessions:
            if sess.get("state") != "read" or sess.get("path") not in web or sess.get("query") != WEB_READER_QUERY:
                continue
            sid, dropped = sess["id"], int(sess.get("outboundRTPPacketsDiscarded", 0) or 0)
            seen.add(sid)
            prev = self._drift.get(sid, (dropped, 0))
            behind = prev[1] + 1 if dropped - prev[0] >= DRIFT_DISCARDED_PER_TICK else 0
            self._drift[sid] = (dropped, behind)
            if behind >= DRIFT_TICKS:
                self._drift[sid] = (dropped, 0)
                await self.reset_path(web[sess["path"]], "transcoder falling behind")
        for sid in [k for k in self._drift if k not in seen]:
            del self._drift[sid]

    async def _recheck_if_offline(self, cam: CameraRecord) -> None:
        """An offline RTSP camera is re-checked on an exponential schedule with jitter (5 s … 5 min): the reason shown stays
        true (password fixed, path changed, camera now H.265) and a rebooting camera never gets hammered."""
        if cam.source_type != "rtsp" or cam.status == "online" or (cam.task and not cam.task.done()):
            cam.recheck_failures, cam.next_recheck_at = (0, 0.0) if cam.status == "online" else (cam.recheck_failures, cam.next_recheck_at)
            return
        now = time.monotonic()
        if cam.next_recheck_at == 0.0:
            cam.next_recheck_at = now + RECHECK_BASE_S
        if now < cam.next_recheck_at or (cam.status == "connecting" and not cam.source_error):
            return
        cam.recheck_failures += 1
        delay = min(RECHECK_MAX_S, RECHECK_BASE_S * 2 ** cam.recheck_failures) * (0.8 + 0.4 * random.random())
        cam.next_recheck_at = now + delay
        self._start_reconcile(cam, cancel_previous=False)           # no-op while a reconcile is still running

    # ---------- diagnosis ----------
    async def _reach(self, uri: str) -> tuple[bool, str, str] | None:
        target = rtsp_host_port(uri)
        if target is None:
            return None
        cached = self._reach_cache.get(target)
        if cached and time.monotonic() - cached[0] < 10.0:
            return cached[1]
        async with self._reach_sem:
            result = await tcp_reachability(*target)
        self._reach_cache[target] = (time.monotonic(), result)
        return result

    async def _check_substream(self, cam: CameraRecord, runtime: dict[str, dict[str, Any]]) -> None:
        """A broken sub-stream must not take the whole camera down: fall back to the main stream."""
        sub_ready = bool((runtime.get(cam.sub_path or "") or {}).get("ready"))
        if cam.sub_fallback:
            if sub_ready:                                     # sub recovered → back to the cheap sub-stream
                cam.sub_fallback, cam.sub_problem = False, None
                await self.provision(cam)
            return
        if sub_ready or not cam.provisioned_at or time.monotonic() - cam.provisioned_at < CONNECT_GRACE_S:
            return
        sub_reach = await self._reach(cam.sub_uri or "")
        main_reach = await self._reach(cam.source_uri)
        if main_reach and main_reach[0] and (sub_reach is None or not sub_reach[0] or not sub_ready):
            cam.sub_fallback = True
            cam.sub_problem = sub_reach[2] if sub_reach and not sub_reach[0] else "sub-stream connects but delivers no video (check its path)"
            await self.provision(cam)

    async def _explain_failures(self, runtime: dict[str, dict[str, Any]]) -> None:
        """Replace the generic reason with what is actually wrong (MediaMTX does not expose source errors)."""
        down = [c for c in self.cameras.values() if c.enabled and c.source_type == "rtsp" and c.status in ("offline", "connecting")
                and not (runtime.get(c.tile_path) or {}).get("ready")]
        results = await asyncio.gather(*(self._reach(c.source_uri if c.tile_path == c.path else (c.sub_uri or "")) for c in down))
        for cam, reach in zip(down, results):
            if cam.source_error:                       # the background check knows the exact cause (password, path, ...)
                cam.status_reason = cam.source_error
                continue
            if reach is None:
                continue
            if not reach[0]:
                cam.status_reason = reach[2]
            elif cam.status == "offline":
                cam.status_reason = "camera is reachable but its RTSP stream does not start (check the stream path and credentials)"
        for cam in self.cameras.values():
            if cam.sub_fallback and cam.status == "online":
                cam.status, cam.status_reason = "degraded", f"sub-stream unavailable ({cam.sub_problem}); showing the main stream"

    def _update_status(self, cam: CameraRecord, runtime: dict[str, dict[str, Any]]) -> None:
        if not cam.enabled:
            cam.status, cam.status_reason = "offline", "disabled"
            return
        path = runtime.get(cam.tile_path) or {}
        ready = bool(path.get("ready"))
        if cam.source_type in ("usb", "file") and not ready:
            # On-demand publishers are idle when nobody watches; judge by the source itself.
            exists = usb_device_exists(cam.usb["device"]) if cam.source_type == "usb" and cam.usb else bool(cam.file and Path(cam.file["path"]).is_file())
            cam.status = "online" if exists else "offline"
            cam.status_reason = "idle (starts on demand)" if exists else "source missing"
            if exists:
                cam.last_seen = now_iso()
            return
        if ready:
            cam.ready_since_provision = True
            inbound = int(path.get("inboundBytes", path.get("bytesReceived", 0)) or 0)
            errors = int(path.get("inboundFramesInError", 0) or 0)
            prev = self._last_bytes.get(cam.tile_path)
            # Only an unchanged counter is a stall; a lower one means MediaMTX reconnected the source (counter reset).
            stall = (prev[2] + 1) if prev and inbound == prev[0] else 0
            new_errors = prev is not None and inbound >= prev[0] and errors > prev[1]
            self._last_bytes[cam.tile_path] = (inbound, errors, stall)
            if stall >= STALL_TICKS:
                cam.status, cam.status_reason = "degraded", "stream stalled: no data in the last ~4 s"
            elif new_errors:
                cam.status, cam.status_reason = "degraded", "frames arriving with errors"
            else:
                cam.status, cam.status_reason = "online", None
                cam.source_error = cam.source_error_code = None
                cam.last_seen = now_iso()
            track = next(iter(path.get("tracks2") or []), {})
            props = track.get("codecProps") or {}
            if props.get("width") and not cam.has_substream and cam.resolution != {"w": props["width"], "h": props["height"]}:
                cam.resolution = {"w": props["width"], "h": props["height"]}      # also follows a camera that changed its resolution
            if not cam.lock.locked():                                  # a running reconcile applies the tracks itself
                self._apply_tracks(cam, runtime)
            return
        self._last_bytes.pop(cam.tile_path, None)
        # A stream that was up and dropped is offline at once; the grace period is only for first connection.
        within_grace = (not cam.ready_since_provision and cam.provisioned_at
                        and time.monotonic() - cam.provisioned_at < CONNECT_GRACE_S)
        if cam.source_error:                                   # the check already found out why: no point waiting
            cam.status, cam.status_reason = "offline", cam.source_error
            return
        cam.status = "connecting" if within_grace else "offline"
        cam.status_reason = "connecting to the camera…" if within_grace else "camera not reachable from the media server"

    # ---------- API representation ----------
    def to_api(self, cam: CameraRecord, public_base: str) -> dict[str, Any]:
        base = f"/api/v1/cameras/{cam.id}"
        return {
            "id": cam.id, "name": cam.name, "source_type": cam.source_type,
            "source_uri": mask_uri(cam.source_uri) if cam.source_type == "rtsp" else cam.source_uri,
            "sub_uri": mask_uri(cam.sub_uri),
            "usb": cam.usb, "file": {"path": Path(cam.file["path"]).name, "loop": cam.file.get("loop", True)} if cam.file else None,
            "group_id": cam.group or None, "group": cam.group, "area": cam.area, "tags": cam.tags, "enabled": cam.enabled,
            "status": cam.status, "status_reason": cam.status_reason,
            "resolution": cam.resolution, "fps": cam.fps, "codec": cam.source_codec, "stream_codec": cam.stream_codec, "has_substream": cam.has_substream,
            "transport": cam.transport if cam.source_type == "rtsp" else None, "transcoding": cam.transcoding,
            "transcoding_note": f"transcoding ({(cam.source_codec or 'non-H.264').upper().replace('HEVC', 'H.265')} camera)" if cam.transcoding else None,
            "source_error_code": cam.source_error_code, "accept_self_signed": cam.accept_self_signed, "path_resets": cam.path_resets,
            "stream": {
                "whep_url_main": f"{public_base}/{cam.web_main_path}/whep",
                "whep_url_sub": f"{public_base}/{cam.web_tile_path}/whep",
                "snapshot_url": f"{base}/snapshot",
                "tile_snapshot_url": f"{base}/tile",
            },
            "analytics": self.analytics_of_camera(cam.id),
            "last_seen": cam.last_seen, "created_at": cam.created_at,
        }

    def stats(self) -> dict[str, Any]:
        cams = list(self.cameras.values())
        counts: dict[str, Any] = {s: sum(1 for c in cams if c.status == s) for s in ("online", "connecting", "degraded", "offline")}
        counts["total"] = len(cams)
        counts["disabled"] = sum(1 for c in cams if not c.enabled)
        counts["problems"] = [{"id": c.id, "name": c.name, "status": c.status, "reason": c.status_reason}
                              for c in sorted(cams, key=lambda c: c.id) if c.status != "online" and c.enabled]
        return counts


def webrtc_base(host_header: str | None) -> str:
    """Browser-reachable WHEP base URL: $MEDIAMTX_PUBLIC_URL or same host as the UI, port 8889."""
    explicit = os.environ.get("MEDIAMTX_PUBLIC_URL")
    if explicit:
        return explicit.rstrip("/")
    host = (host_header or "localhost").split(",")[0].strip()
    hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    return f"http://{hostname}:{WEBRTC_PORT}"
