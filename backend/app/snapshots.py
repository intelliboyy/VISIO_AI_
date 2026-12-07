"""JPEG snapshots from MediaMTX paths, cheap enough for 100 snapshot-mode wall tiles.

Tiles (`/cameras/{id}/tile`): one long-lived ffmpeg per *requested* camera that decodes
**keyframes only** (`-skip_frame nokey`, ~1 decode per GOP) and emits a small JPEG for each.
Requests just return the latest JPEG from memory. A grabber stops after IDLE_STOP_S without
requests, and at most MAX_GRABBERS run at once (least-recently-used is evicted).

Full frames (`/cameras/{id}/snapshot`, for ROI editors): one-shot ffmpeg, cached CACHE_S,
concurrent requests for the same camera share one capture, global limit FULL_CONCURRENCY.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import time
from pathlib import Path
from dataclasses import dataclass, field

TILE_WIDTH = 320          # contract: tile JPEG ≤ 320 px wide
IDLE_STOP_S = 20.0
MAX_GRABBERS = int(os.environ.get("VMS_MAX_TILE_GRABBERS", "32"))
CACHE_S = 2.0
FULL_CONCURRENCY = 2
FIRST_FRAME_WAIT_S = 6.0
SOI, EOI = b"\xff\xd8", b"\xff\xd9"


@dataclass
class Grabber:
    rtsp_url: str
    latest: bytes | None = None
    latest_at: float = 0.0
    last_request: float = field(default_factory=time.monotonic)
    proc: asyncio.subprocess.Process | None = None
    task: asyncio.Task[None] | None = None
    new_frame: asyncio.Event = field(default_factory=asyncio.Event)
    error: str | None = None
    on_frame: "object | None" = None

    async def run(self) -> None:
        backoff = 1.0
        while True:
            argv = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-rtsp_transport", "tcp", "-analyzeduration", "500000", "-probesize", "500000",
                    "-fflags", "nobuffer", "-skip_frame", "nokey", "-i", self.rtsp_url,
                    "-an", "-fps_mode", "passthrough", "-vf", f"scale={TILE_WIDTH}:-2", "-q:v", "6",
                    "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]
            self.proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                             stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL)
            buffer = b""
            assert self.proc.stdout is not None
            while chunk := await self.proc.stdout.read(65536):
                buffer += chunk
                # Each image2pipe MJPEG frame is one complete JPEG (SOI … EOI). 0xFF is byte-stuffed
                # inside entropy-coded data, so EOI only appears at the end of a frame.
                while (end := buffer.find(EOI)) != -1:
                    start = buffer.find(SOI)
                    frame, buffer = buffer[start:end + 2] if start != -1 and start < end else b"", buffer[end + 2:]
                    if frame:
                        self.latest, self.latest_at, self.error = frame, time.monotonic(), None
                        if self.on_frame:
                            self.on_frame(frame)
                        self.new_frame.set()
                        self.new_frame = asyncio.Event()
                        backoff = 1.0
            stderr = await self.proc.stderr.read() if self.proc.stderr else b""
            await self.proc.wait()
            self.error = stderr.decode(errors="replace").strip().splitlines()[-1][:200] if stderr.strip() else "stream ended"
            await asyncio.sleep(backoff)  # source not ready yet / camera offline → retry with backoff
            backoff = min(backoff * 2, 10.0)

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()


THUMB_FRESH_S = 60.0


class SnapshotService:
    """Also keeps a THUMBNAIL per camera (latest ≤320 px JPEG seen from any grabber/capture), in memory and on
    disk, so pickers can show every camera without decoding streams or waking on-demand encoders."""

    def __init__(self, thumb_dir: Path | None = None) -> None:
        from .settings_store import DATA_DIR
        self.thumb_dir = thumb_dir or DATA_DIR / "thumbs"
        self.thumbs: dict[str, tuple[float, bytes]] = {}       # camera → (time.time(), jpeg)
        self._thumb_saved: dict[str, float] = {}
        self._thumb_inflight: dict[str, asyncio.Task[bytes | None]] = {}
        self.grabbers: dict[str, Grabber] = {}
        self._full_cache: dict[str, tuple[float, bytes]] = {}
        self._full_inflight: dict[str, asyncio.Task[bytes | None]] = {}
        self._full_sem = asyncio.Semaphore(FULL_CONCURRENCY)
        self._reaper: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._reaper = asyncio.create_task(self._reap_loop())

    async def close(self) -> None:
        if self._reaper:
            self._reaper.cancel()
        for grabber in list(self.grabbers.values()):
            await grabber.stop()
        self.grabbers.clear()

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            now = time.monotonic()
            for key, grabber in list(self.grabbers.items()):
                if now - grabber.last_request > IDLE_STOP_S:
                    await self.drop(key)

    async def drop(self, key: str) -> None:
        grabber = self.grabbers.pop(key, None)
        if grabber:
            await grabber.stop()
        self._full_cache.pop(key, None)

    # ---------- tiles ----------
    async def tile(self, key: str, rtsp_url: str) -> bytes | None:
        grabber = self.grabbers.get(key)
        if grabber and grabber.rtsp_url != rtsp_url:
            await self.drop(key)
            grabber = None
        if grabber is None:
            if len(self.grabbers) >= MAX_GRABBERS:
                lru = min(self.grabbers, key=lambda k: self.grabbers[k].last_request)
                await self.drop(lru)
            grabber = Grabber(rtsp_url=rtsp_url, on_frame=lambda jpeg, k=key: self.remember_thumb(k, jpeg))
            grabber.task = asyncio.create_task(grabber.run())
            self.grabbers[key] = grabber
        grabber.last_request = time.monotonic()
        if grabber.latest is None:
            try:
                await asyncio.wait_for(grabber.new_frame.wait(), FIRST_FRAME_WAIT_S)
            except asyncio.TimeoutError:
                return None
        return grabber.latest

    def tile_age_s(self, key: str) -> float | None:
        grabber = self.grabbers.get(key)
        return round(time.monotonic() - grabber.latest_at, 1) if grabber and grabber.latest else None

    # ---------- thumbnails (never wake anything) ----------
    def remember_thumb(self, key: str, jpeg: bytes) -> None:
        now = time.time()
        self.thumbs[key] = (now, jpeg)
        if now - self._thumb_saved.get(key, 0) > 30:            # persist at most every 30 s per camera
            self._thumb_saved[key] = now
            try:
                self.thumb_dir.mkdir(parents=True, exist_ok=True)
                (self.thumb_dir / f"{key}.jpg").write_bytes(jpeg)
            except OSError:
                pass

    def cached_thumb(self, key: str) -> tuple[float, bytes] | None:
        if key in self.thumbs:
            return self.thumbs[key]
        path = self.thumb_dir / f"{key}.jpg"
        try:
            item = (path.stat().st_mtime, path.read_bytes())
        except OSError:
            return None
        self.thumbs[key] = item
        return item

    async def thumb(self, key: str, rtsp_url: str | None) -> tuple[float, bytes] | None:
        """Fresh enough cached thumbnail, else (only if `rtsp_url` is given — an ALREADY-RUNNING stream) one cheap
        keyframe capture, else whatever is cached. Callers pass rtsp_url=None for on-demand sources."""
        cached = self.cached_thumb(key)
        if cached and (time.time() - cached[0] < THUMB_FRESH_S or rtsp_url is None):
            return cached
        if rtsp_url is None:
            return cached
        task = self._thumb_inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._capture_full(key, rtsp_url, width=320, cache=False))
            self._thumb_inflight[key] = task
            task.add_done_callback(lambda _: self._thumb_inflight.pop(key, None))
        jpeg = await task
        if jpeg:
            self.remember_thumb(key, jpeg)
            return self.thumbs[key]
        return cached

    # ---------- full frames ----------
    async def full(self, key: str, rtsp_url: str) -> bytes | None:
        cached = self._full_cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_S:
            return cached[1]
        task = self._full_inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._capture_full(key, rtsp_url))
            self._full_inflight[key] = task
            task.add_done_callback(lambda _: self._full_inflight.pop(key, None))
        return await task

    async def _capture_full(self, key: str, rtsp_url: str, width: int | None = None, cache: bool = True) -> bytes | None:
        async with self._full_sem:
            scale = ["-vf", f"scale={width}:-2"] if width else []
            argv = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
                    "-analyzeduration", "500000", "-probesize", "1000000", "-skip_frame", "nokey",
                    "-i", rtsp_url, "-an", *scale, "-frames:v", "1", "-q:v", "3" if not width else "6",
                    "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]
            proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=12)
            except asyncio.TimeoutError:
                return None
            finally:                          # timed out or the caller was cancelled: never leave ffmpeg behind
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
        if out.startswith(SOI):
            if cache:
                self._full_cache[key] = (time.monotonic(), out)
            return out
        return None
