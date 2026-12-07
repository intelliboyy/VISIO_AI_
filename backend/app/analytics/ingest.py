"""Analytics ingest: RTSP (from MediaMTX) → raw BGR frames → one latest-frame slot per camera.

* One ffmpeg process per camera (decode happens outside Python/GIL), reading the camera's
  tile path (sub-stream when available) from MediaMTX — never the camera itself.
* Low-delay input flags, fps filter at the camera's target, scale to the analysis width.
* Output is fixed-size raw frames on a pipe; the reader keeps ONLY the newest frame
  (latest-frame-wins). No Python queues: the slot holds 1 frame (+ seq + timestamp).
* `keyframe_only=True` decodes only I-frames (cheapest mode for low-priority headless cameras).
* The process is restarted with backoff (1 → 30 s) if the stream ends or fails.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

import numpy as np

from .scheduler import FrameMeta

ANALYSIS_WIDTH = 640
VAAPI_DEVICE = os.environ.get("VMS_VAAPI_DEVICE", "/dev/dri/renderD128")
_hw_decode: bool | None = None


def hw_decode_available() -> bool:
    """VAAPI H.264 decode, probed ONCE with a real decode (VMS_HW_DECODE=off disables).
    Measured: frames are bit-identical to software decoding (framemd5 over 150 frames), ~24 % less CPU."""
    global _hw_decode
    if _hw_decode is None:
        _hw_decode = False
        if os.environ.get("VMS_HW_DECODE", "auto") != "off" and os.path.exists(VAAPI_DEVICE):
            with tempfile.TemporaryDirectory() as tmp:
                clip = os.path.join(tmp, "probe.mp4")
                try:
                    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10", "-t", "1",
                                    "-c:v", "libx264", "-pix_fmt", "yuv420p", clip], check=True, timeout=20, capture_output=True)
                    out = subprocess.run(["ffmpeg", "-v", "error", "-hwaccel", "vaapi", "-hwaccel_device", VAAPI_DEVICE,
                                          "-hwaccel_output_format", "vaapi", "-i", clip, "-vf", "hwdownload,format=nv12",
                                          "-f", "null", "-"], timeout=20, capture_output=True)
                    _hw_decode = out.returncode == 0 and not out.stderr.strip()
                except (subprocess.SubprocessError, OSError):
                    _hw_decode = False
    return _hw_decode


@dataclass
class FrameSlot:
    frame: np.ndarray | None = None
    seq: int = 0
    ts: float = 0.0              # time.monotonic() when the frame was fully received
    width: int = 0
    height: int = 0

    def meta(self) -> FrameMeta | None:
        return FrameMeta(self.seq, self.ts) if self.frame is not None else None


def output_size(src_w: int, src_h: int, width: int = ANALYSIS_WIDTH) -> tuple[int, int]:
    """Analysis size keeping the source aspect ratio (even dims); never upscale."""
    w = min(width, src_w) // 2 * 2
    h = max(2, round(src_h * w / src_w / 2) * 2)
    return w, h


def ffmpeg_argv(rtsp_url: str, fps: float, w: int, h: int, keyframe_only: bool = False, hw: bool = False) -> list[str]:
    argv = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-rtsp_transport", "tcp", "-fflags", "nobuffer+discardcorrupt", "-flags", "low_delay",
            "-analyzeduration", "500000", "-probesize", "500000", "-threads", "1"]
    hw = hw and not keyframe_only                      # keyframe-only skipping is a software-decoder feature
    if hw:
        argv += ["-hwaccel", "vaapi", "-hwaccel_device", VAAPI_DEVICE, "-hwaccel_output_format", "vaapi"]
    if keyframe_only:
        argv += ["-skip_frame", "nokey"]
    vf = f"scale={w}:{h}:flags=fast_bilinear" if keyframe_only else f"fps={fps:g},scale={w}:{h}:flags=fast_bilinear"
    if hw:
        # GPU decode → identical frames. Drop unwanted frames ON the GPU first (fps filter is timestamp-only and works
        # on hardware frames): downloading every frame before the fps filter cost MORE CPU than software decoding.
        vf = f"fps={fps:g},hwdownload,format=nv12,scale={w}:{h}:flags=fast_bilinear"
    # Passthrough frame timing: never duplicate frames to keep a constant rate (keyframe-only would
    # otherwise re-emit each I-frame ~GOP times).
    return argv + ["-i", rtsp_url, "-an", "-vf", vf, "-fps_mode", "passthrough", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]


@dataclass
class IngestPipeline:
    camera_id: str
    rtsp_url: str
    src_size: tuple[int, int]
    fps: float = 5.0
    keyframe_only: bool = False
    slot: FrameSlot = field(default_factory=FrameSlot)
    received: int = 0            # frames read from ffmpeg
    consumed: int = 0            # frames handed to analysis
    restarts: int = 0
    error: str | None = None
    hw: bool = False                 # VAAPI decode in use (falls back to software permanently on failure)
    started_at: float = field(default_factory=time.monotonic)
    _task: asyncio.Task[None] | None = None
    _proc: asyncio.subprocess.Process | None = None
    _recent: list[float] = field(default_factory=list)

    @property
    def size(self) -> tuple[int, int]:
        return output_size(*self.src_size)

    def start(self) -> None:
        self.hw = hw_decode_available()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        await self._kill()

    async def _kill(self) -> None:
        if self._proc and self._proc.returncode is None:
            self._proc.kill()
            await self._proc.wait()

    async def _run(self) -> None:
        backoff = 1.0
        while True:
            w, h = self.size
            frame_bytes = w * h * 3
            self._proc = await asyncio.create_subprocess_exec(
                *ffmpeg_argv(self.rtsp_url, self.fps, w, h, self.keyframe_only, self.hw),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL,
                limit=frame_bytes * 2)
            assert self._proc.stdout is not None
            try:
                while True:
                    data = await self._proc.stdout.readexactly(frame_bytes)
                    # Overwrite the slot: latest frame wins (older unconsumed frame is simply dropped).
                    self.slot = FrameSlot(np.frombuffer(data, np.uint8).reshape(h, w, 3), self.slot.seq + 1, time.monotonic(), w, h)
                    self.received += 1
                    self._recent.append(self.slot.ts)
                    if len(self._recent) > 64:
                        del self._recent[:32]
                    backoff = 1.0
                    self.error = None
            except asyncio.IncompleteReadError:
                pass
            stderr = (await self._proc.stderr.read()).decode(errors="replace") if self._proc.stderr else ""
            await self._proc.wait()
            if self.hw and self.slot.frame is None and any(k in stderr.lower() for k in ("vaapi", "hwaccel", "hwdownload", "hardware")):
                self.hw = False                         # this stream cannot be hardware-decoded: software from now on
                self.error = "hardware decode failed; using software decode"
                continue
            self.error = stderr.strip().splitlines()[-1][:200] if stderr.strip() else "stream ended"
            self.restarts += 1
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    def take(self) -> np.ndarray | None:
        """Frame for analysis (counts as consumed)."""
        self.consumed += 1
        return self.slot.frame

    def decode_fps(self, now: float | None = None) -> float:
        now = now or time.monotonic()
        recent = [t for t in self._recent if now - t <= 5.0]
        if len(recent) < 2:
            return 0.0
        return round((len(recent) - 1) / max(1e-6, recent[-1] - recent[0]), 2)

    def dropped_pct(self) -> float:
        """Frames decoded but superseded before analysis (expected when analysis fps < ingest fps)."""
        return round(100.0 * max(0, self.received - self.consumed) / self.received, 1) if self.received else 0.0


class IngestManager:
    def __init__(self) -> None:
        self.pipelines: dict[str, IngestPipeline] = {}

    async def ensure(self, camera_id: str, rtsp_url: str, src_size: tuple[int, int], fps: float, keyframe_only: bool = False) -> IngestPipeline:
        pipe = self.pipelines.get(camera_id)
        if pipe and (pipe.rtsp_url, pipe.src_size, pipe.fps, pipe.keyframe_only) == (rtsp_url, src_size, fps, keyframe_only):
            return pipe
        if pipe:
            await pipe.stop()
        pipe = IngestPipeline(camera_id, rtsp_url, src_size, fps, keyframe_only)
        pipe.start()
        self.pipelines[camera_id] = pipe
        return pipe

    async def release(self, camera_id: str) -> None:
        pipe = self.pipelines.pop(camera_id, None)
        if pipe:
            await pipe.stop()

    async def close(self) -> None:
        for camera_id in list(self.pipelines):
            await self.release(camera_id)

    def frames(self) -> dict[str, FrameMeta | None]:
        return {cid: p.slot.meta() for cid, p in self.pipelines.items()}

    def stats(self) -> dict[str, float]:
        pipes = list(self.pipelines.values())
        received = sum(p.received for p in pipes)
        consumed = sum(p.consumed for p in pipes)
        return {
            "cameras_decoding": sum(1 for p in pipes if p.decode_fps() > 0),
            "decode_fps_total": round(sum(p.decode_fps() for p in pipes), 1),
            "dropped_pct": round(100.0 * max(0, received - consumed) / received, 1) if received else 0.0,
        }
