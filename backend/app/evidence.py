"""Evidence clips and retention (spec: event lifecycle "clip assembled asynchronously from the ring buffer 10 s before +
10 s after", `GET /events/{id}/clip`, retention job, "disk full → stop clip recording first, keep snapshots").

Ring buffer = MediaMTX recording, switched on ONLY for the stream analysed by an active session (the camera's tile path:
sub-stream when it has one): 4-second fMP4 segments under `<data>/evidence/ring/<path>/`, deleted by MediaMTX after
RING_KEEP. Toggling recording is a hot config patch (verified: the camera stream is not restarted).
Clip = MediaMTX playback server `GET /get?path&start&duration&format=mp4`, requested once the window [t−pre, t+post]
has passed, saved as `<data>/evidence/clips/<EVT>.mp4` → event clip_status pending → ready (or failed + reason) and an
`event_updated`. The tracked object's boxes during that window are attached as `payload.track_path` ([[t_s, bbox]…],
t relative to the clip start) so the player can replay the box over the video.
Retention (every 15 min): clips older than `clips_days`, events (+ snapshots, clips) older than `events_days` (batched deletes in events.db).
Settings (`settings.json` → "evidence"): clip_s (seconds before and after, default 10), clips_days 7, events_days 183 (6 months),
min_free_gb 2 (below it: recording stops, new clips fail with "disk almost full", snapshots continue).
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("vms.evidence")

PLAYBACK_URL = os.environ.get("MEDIAMTX_PLAYBACK", "http://127.0.0.1:9996")
RING_KEEP = "90s"
SEGMENT = "4s"
FLUSH_MARGIN_S = 3.0            # the last fMP4 part is written ~1 s after its frames: wait a bit past the window
RECONCILE_S = 5.0
RETENTION_EVERY_S = 900.0
TRACK_KEEP_S = 40.0
DEFAULTS = {"clip_s": 10, "clips_days": 7, "events_days": 183, "min_free_gb": 2.0}
LIMITS = {"clip_s": (3, 60), "clips_days": (1, 3650), "events_days": (1, 3650), "min_free_gb": (0.2, 1000)}


def settings_of(raw: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for k, (lo, hi) in LIMITS.items():
        v = (raw or {}).get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi:
            out[k] = v
    return out


def normalise_clip(raw: Path, out: Path) -> tuple[float, float]:
    """(first frame time in the fetched clip, seconds of video) and `out` = the clip remuxed to start at 0
    (stream copy, faststart: plays/seeks in every browser)."""
    import json as _json
    import subprocess
    try:
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=start_time,duration",
                                "-of", "json", str(raw)], capture_output=True, text=True, timeout=30, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        st = _json.loads(probe.stdout)["streams"][0]
        first, dur = float(st.get("start_time") or 0.0), float(st.get("duration") or 0.0)
        tmp = out.with_suffix(".part.mp4")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(raw), "-map", "0:v:0", "-c", "copy", "-movflags", "+faststart",
                        str(tmp)], capture_output=True, timeout=60, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        tmp.replace(out)
        return first, dur
    finally:
        raw.unlink(missing_ok=True)


def parse_iso(ts: str) -> float:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EvidenceService:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.client = httpx.AsyncClient(timeout=30.0)
        self.recording: set[str] = set()                 # MediaMTX paths we switched recording on for
        self.disk_low = False
        self.tracks: dict[str, deque[tuple[float, list[dict[str, Any]]]]] = {}   # camera → (wall ts, objects)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._loop_task: asyncio.Task[Any] | None = None
        self.last_retention: dict[str, Any] = {}

    # ------------------------------------------------------------------ settings / paths
    @property
    def data_dir(self) -> Path:
        from . import settings_store
        return Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR)

    @property
    def clips_dir(self) -> Path:
        return self.data_dir / "evidence" / "clips"

    def settings(self) -> dict[str, Any]:
        return settings_of(self.app.state.metrics.settings.load().get("evidence"))

    def record_conf(self, on: bool) -> dict[str, Any]:
        if not on:
            return {"record": False}
        ring = (self.data_dir / "evidence" / "ring").as_posix()
        return {"record": True, "recordPath": f"{ring}/%path/%Y-%m-%d_%H-%M-%S-%f", "recordFormat": "fmp4",
                "recordPartDuration": "1s", "recordSegmentDuration": SEGMENT, "recordDeleteAfter": RING_KEEP}

    def free_gb(self) -> float:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            return shutil.disk_usage(self.data_dir).free / 1024 ** 3
        except OSError:
            return 0.0

    def status(self) -> dict[str, Any]:
        return {"recording_paths": sorted(self.recording), "disk_low": self.disk_low, "free_gb": round(self.free_gb(), 1),
                "settings": self.settings(), "last_retention": self.last_retention}

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._loop_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
        for t in list(self._tasks):
            t.cancel()
        for path in list(self.recording):           # leave MediaMTX as we found it
            try:
                await self.app.state.mediamtx.patch_path(path, {"record": False})
            except Exception:  # noqa: BLE001
                pass
        await self.client.aclose()

    async def _loop(self) -> None:
        last_retention = 0.0
        while True:
            try:
                await self.reconcile()
                if time.monotonic() - last_retention > RETENTION_EVERY_S:
                    last_retention = time.monotonic()
                    await asyncio.to_thread(self.retention)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("evidence loop")
            await asyncio.sleep(RECONCILE_S)

    def wanted_paths(self) -> set[str]:
        """Tile path of every camera in an active analytics session (what the ingest reads)."""
        sessions, cameras = self.app.state.sessions, self.app.state.cameras
        out = set()
        for s in sessions.sessions.values():
            if not s.active:
                continue
            for cid in s.cameras:
                cam = cameras.cameras.get(cid)
                if cam and cam.enabled:
                    out.add(cam.tile_path)
        return out

    async def reconcile(self) -> None:
        self.disk_low = self.free_gb() < self.settings()["min_free_gb"]
        wanted = set() if self.disk_low else self.wanted_paths()
        mtx = self.app.state.mediamtx
        for path in wanted:
            try:
                conf = await mtx.get_path_conf(path)
            except Exception:  # noqa: BLE001 — path not provisioned yet
                continue
            if not conf.get("record"):
                await mtx.patch_path(path, self.record_conf(True))
            self.recording.add(path)
        for path in self.recording - wanted:
            try:
                await mtx.patch_path(path, {"record": False})
            except Exception:  # noqa: BLE001 — deleted camera / path
                pass
            self.recording.discard(path)

    # ------------------------------------------------------------------ track history (for track_path)
    def note_objects(self, camera_id: str, wall_ts: float, objects: list[dict[str, Any]]) -> None:
        q = self.tracks.setdefault(camera_id, deque())
        q.append((wall_ts, [{"track_id": o.get("track_id"), "bbox": o.get("bbox")} for o in objects if o.get("track_id") is not None]))
        while q and wall_ts - q[0][0] > TRACK_KEEP_S:
            q.popleft()

    def track_path(self, camera_id: str, track_id: Any, start: float, end: float) -> list[list[Any]]:
        if track_id is None:
            return []
        return [[round(ts - start, 3), o["bbox"]] for ts, objs in self.tracks.get(camera_id, ()) if start <= ts <= end
                for o in objs if o["track_id"] == track_id]

    # ------------------------------------------------------------------ clips
    def on_event_created(self, event: dict[str, Any]) -> None:
        """Called by the event store before the event is announced: decides pending vs unavailable."""
        cam = self.app.state.cameras.cameras.get(event["camera_id"])
        if event.get("algorithm_id") == "camera_health":                 # "camera offline": there is no footage to cut
            event["clip_status"], event["clip_reason"] = "unavailable", "camera status event"
            return
        if self.disk_low:
            event["clip_status"], event["clip_reason"] = "failed", "disk almost full: recording stopped"
            return
        if not cam or cam.tile_path not in self.recording:
            event["clip_status"], event["clip_reason"] = "unavailable", "camera was not being recorded"
            return
        event["clip_status"] = "pending"
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:                        # called from the inference thread: hand over to the API loop
            loop = self.app.state.loop
        loop.call_soon_threadsafe(self._spawn, event["id"], cam.tile_path)

    def _spawn(self, eid: str, path: str) -> None:
        t = asyncio.create_task(self._make_clip(eid, path))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _make_clip(self, eid: str, path: str) -> None:
        store = self.app.state.events
        event = store.get(eid)
        if not event:
            return
        s = self.settings()
        t = parse_iso(event["ts"])
        start, end = t - s["clip_s"], t + s["clip_s"]
        await asyncio.sleep(max(0.0, end + FLUSH_MARGIN_S - time.time()))
        try:
            self.clips_dir.mkdir(parents=True, exist_ok=True)
            if self.free_gb() < s["min_free_gb"]:
                raise RuntimeError("disk almost full")
            r = await self.client.get(f"{PLAYBACK_URL}/get", params={"path": path, "start": rfc3339(start), "duration": f"{end - start:.3f}", "format": "mp4"})
            if r.status_code != 200 or len(r.content) < 1000:
                raise RuntimeError(f"recording not available ({r.status_code} {r.text[:120].strip()})")
            raw = self.clips_dir / f"{eid}.raw.mp4"
            raw.write_bytes(r.content)
            # MediaMTX places frames at their true time from `start`: when recording began after t − clip_s (session
            # just started) the first frame is at > 0 s. Read it from the file (exact), then remux so the clip starts
            # at 0 for every player, and express all offsets from the first recorded frame.
            first_pts, frames_s = await asyncio.to_thread(normalise_clip, raw, self.clips_dir / f"{eid}.mp4")
            real_start = start + first_pts
            store.set_clip(eid, "ready", f"/api/v1/events/{eid}/clip", None,
                           clip={"start": rfc3339(real_start), "duration_s": round(frames_s, 3), "event_offset_s": round(t - real_start, 3),
                                 "requested_start": rfc3339(start)},
                           track_path=self.track_path(event["camera_id"], event.get("track_id"), real_start, real_start + frames_s))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("clip for %s failed: %s", eid, exc)
            store.set_clip(eid, "failed", None, str(exc)[:200])

    def clip_path(self, eid: str) -> Path | None:
        p = self.clips_dir / f"{eid}.mp4"
        return p if p.is_file() else None

    # ------------------------------------------------------------------ retention
    def retention(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        s = self.settings()
        store = self.app.state.events
        clips_cut, events_cut = now - s["clips_days"] * 86400, now - s["events_days"] * 86400
        removed_events = store.remove_older_than(events_cut, clip_dir=self.clips_dir)
        expired = 0
        for p in self.clips_dir.glob("*.mp4") if self.clips_dir.is_dir() else []:
            ev = store.get(p.stem)
            ts = parse_iso(ev["ts"]) if ev else p.stat().st_mtime
            if ts < clips_cut or ev is None:
                p.unlink(missing_ok=True)
                expired += 1
                if ev:
                    store.set_clip(p.stem, "expired", None, f"deleted after {s['clips_days']} days (retention)", announce=False)
        self.last_retention = {"at": rfc3339(now), "events_removed": removed_events, "clips_removed": expired}
        if removed_events or expired:
            log.info("retention: %s events, %s clips removed", removed_events, expired)
        return self.last_retention
