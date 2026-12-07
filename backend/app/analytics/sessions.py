"""Analytics session manager (contract §3, handoff §6 'Session' lifecycle). No DB: JSON file.

Rules enforced here
* A camera is in at most ONE active session (starting/running/degraded/paused) → 409 CAMERA_CONFLICT.
* At most MAX_DISPLAYED displayed cameras across ALL active sessions → 409 DISPLAY_LIMIT_EXCEEDED.
* Config is validated by the algorithm plugin; disabled/unknown cameras are errors; offline is a warning.
* status: starting → running | degraded (Σ effective < 80 % Σ target after warm-up) ; paused ; stopped.
* Config changes are hot-applied (no ingest restart); stop tears down ingest and plugin state.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from ..cameras import CameraRecord, CameraRegistry, now_iso
from ..mediamtx import RTSP_URL
from ..inference.yolox import loaded_detectors
from ..settings_store import DATA_DIR
from .algorithms import REGISTRY, get_algorithm
from .engine import AnalyticsEngine, CameraTask
from .scheduler import water_fill, CameraSched

MAX_DISPLAYED = 20
WARMUP_S = 10.0
DEGRADED_RATIO = 0.8
ACTIVE = ("starting", "running", "degraded", "paused")
Mode = Literal["displayed", "headless"]


class SessionError(Exception):
    def __init__(self, status: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


@dataclass
class SessionCamera:
    camera_id: str
    config: dict[str, Any]
    mode: Mode = "headless"
    priority: int = 3
    target_fps: float = 5.0
    final: dict[str, Any] | None = None    # last stats when the session stopped ("did it run?" stays answerable)


@dataclass
class Session:
    id: str
    algorithm_id: str
    name: str
    cameras: dict[str, SessionCamera]
    status: str = "starting"
    scheduler_policy: str = "even"
    created_at: str = field(default_factory=now_iso)
    stopped_at: str | None = None
    started_mono: float = field(default_factory=time.monotonic)

    @property
    def active(self) -> bool:
        return self.status in ACTIVE


class SessionManager:
    def __init__(self, registry: CameraRegistry, engine: AnalyticsEngine, store_path: Path | None = None) -> None:
        self.registry = registry
        self.engine = engine
        self.store_path = store_path or DATA_DIR / "sessions.json"
        self.sessions: dict[str, Session] = {}
        self._lock = asyncio.Lock()
        self._monitor: asyncio.Task[None] | None = None
        self.on_status: Callable[[Session], None] = lambda session: None   # set by the WS gateway wiring
        self._last_status: dict[str, str] = {}

    # ------------------------------------------------------------------ persistence
    def save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for s in self.sessions.values():
            row = asdict(s)
            row.pop("started_mono", None)
            rows.append(row)
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.store_path)

    def load(self) -> list[Session]:
        try:
            rows = json.loads(self.store_path.read_text())
        except (OSError, ValueError):
            return []
        sessions = []
        for row in rows:
            cams = {cid: SessionCamera(**c) for cid, c in row.pop("cameras").items()}
            sessions.append(Session(cameras=cams, **row))
        return sessions

    async def startup(self) -> None:
        """Restore sessions after an API restart: active ones are re-attached (paused stay paused)."""
        for session in self.load():
            self.sessions[session.id] = session
            if session.active:
                was_paused = session.status == "paused"
                session.status, session.started_mono = "starting", time.monotonic()
                await self._attach_all(session)
                if was_paused:
                    self._set_paused(session, True)
                    session.status = "paused"
        self._monitor = asyncio.create_task(self._monitor_loop())

    async def shutdown(self) -> None:
        if self._monitor:
            self._monitor.cancel()

    def notify(self, session: Session, force: bool = False) -> None:
        """Emit session_status when the status (or, with force, anything visible) changed."""
        if force or self._last_status.get(session.id) != session.status:
            self._last_status[session.id] = session.status
            self.on_status(session)

    def summary(self, session_id: str) -> dict[str, Any] | None:
        s = self.sessions.get(session_id)
        if not s:
            return None
        full = self.to_api(s)
        return {k: full[k] for k in ("id", "name", "algorithm_id", "status", "created_at", "stopped_at", "totals")} | {
            "display_set": [c["camera_id"] for c in full["cameras"] if c["mode"] == "displayed"]}

    def displayed_in(self, camera_id: str) -> str | None:
        s = self.session_of(camera_id)
        return s.id if s and s.status != "paused" and s.cameras[camera_id].mode == "displayed" else None

    def stats_for(self, session_id: str) -> list[dict[str, Any]]:
        s = self.sessions.get(session_id)
        if not s:
            return []
        keep = ("camera_id", "effective_fps", "health", "events_count", "lag_ms", "last_analysed_at", "mode", "budget_fps")
        return [{k: c[k] for k in keep} for c in self.to_api(s)["cameras"]]

    # ------------------------------------------------------------------ queries
    def get(self, session_id: str) -> Session:
        session = self.sessions.get(session_id)
        if not session:
            raise SessionError(404, "NOT_FOUND", f"Session {session_id} not found", session_id=session_id)
        return session

    def session_of(self, camera_id: str) -> Session | None:
        return next((s for s in self.sessions.values() if s.active and camera_id in s.cameras), None)

    def displayed_count(self, exclude: str | None = None) -> int:
        return sum(1 for s in self.sessions.values() if s.active and s.id != exclude
                   for c in s.cameras.values() if c.mode == "displayed")

    def camera_analytics(self, camera_id: str) -> dict[str, Any]:
        """Used by the camera API (`camera.analytics`)."""
        s = self.session_of(camera_id)
        if not s:
            return {"session_id": None, "algorithm_id": None, "mode": "none"}
        return {"session_id": s.id, "algorithm_id": s.algorithm_id, "mode": s.cameras[camera_id].mode}

    # ------------------------------------------------------------------ validation + capacity
    def _normalise(self, dto: dict[str, Any]) -> tuple[str, list[SessionCamera]]:
        algorithm_id = dto.get("algorithm_id", "")
        cams = []
        for raw in dto.get("cameras") or []:
            cams.append(SessionCamera(camera_id=str(raw.get("camera_id", "")), config=raw.get("config") or {},
                                      mode="displayed" if raw.get("mode") == "displayed" else "headless",
                                      priority=int(raw.get("priority", 3)), target_fps=float(raw.get("target_fps", 0) or 0)))
        return algorithm_id, cams

    def validate(self, dto: dict[str, Any], exclude_session: str | None = None) -> dict[str, Any]:
        algorithm_id, cams = self._normalise(dto)
        errors: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        algorithm = get_algorithm(algorithm_id)
        if algorithm is None:
            errors.append({"camera_id": None, "path": "algorithm_id", "message": f"unknown algorithm '{algorithm_id}'", "code": "UNKNOWN_ALGORITHM"})
        elif not algorithm.available:
            errors.append({"camera_id": None, "path": "algorithm_id", "code": "NOT_AVAILABLE",
                           "message": f"{algorithm.name}: {algorithm.unavailable_reason or 'not implemented yet'}"})
        if not cams:
            errors.append({"camera_id": None, "path": "cameras", "message": "select at least one camera", "code": "NO_CAMERAS"})
        seen: set[str] = set()
        for cam in cams:
            if cam.camera_id in seen:
                errors.append({"camera_id": cam.camera_id, "path": "cameras", "message": "listed twice", "code": "DUPLICATE"})
            seen.add(cam.camera_id)
            record = self.registry.cameras.get(cam.camera_id)
            if record is None:
                errors.append({"camera_id": cam.camera_id, "path": "camera_id", "message": "camera not found", "code": "NOT_FOUND"})
                continue
            if not record.enabled:
                errors.append({"camera_id": cam.camera_id, "path": "camera_id", "message": "camera is disabled", "code": "CAMERA_DISABLED"})
            elif record.status == "offline":
                warnings.append({"code": "CAMERA_OFFLINE", "camera_id": cam.camera_id, "message": f"{cam.camera_id} is offline; it will be analysed when it reconnects"})
            other = self.session_of(cam.camera_id)
            if other and other.id != exclude_session:
                errors.append({"camera_id": cam.camera_id, "path": "camera_id", "message": f"already used by session {other.id}", "code": "CAMERA_CONFLICT", "session_id": other.id})
            if not 1 <= cam.priority <= 5:
                errors.append({"camera_id": cam.camera_id, "path": "priority", "message": "priority must be 1..5", "code": "VALIDATION_ERROR"})
            if algorithm is not None:
                if cam.target_fps <= 0:
                    cam.target_fps = float(algorithm.typical_fps)
                if cam.target_fps > 30:
                    errors.append({"camera_id": cam.camera_id, "path": "target_fps", "message": "target_fps must be ≤ 30", "code": "VALIDATION_ERROR"})
                if algorithm.available:
                    cfg = {**algorithm.defaults(), **cam.config}
                    for issue in algorithm.validate_config(cfg):
                        errors.append({"camera_id": cam.camera_id, "path": issue.path, "message": issue.message, "code": "INVALID_CONFIG"})
        displayed = sum(1 for c in cams if c.mode == "displayed")
        if displayed + self.displayed_count(exclude=exclude_session) > MAX_DISPLAYED:
            errors.append({"camera_id": None, "path": "cameras[].mode", "code": "DISPLAY_LIMIT_EXCEEDED",
                           "message": f"{displayed} displayed requested, {self.displayed_count(exclude=exclude_session)} already displayed by other sessions; limit is {MAX_DISPLAYED}"})
        capacity = self.capacity_prediction(algorithm_id, cams, exclude_session)
        if capacity["requested_fps"] > capacity["available_fps"] * 1.0001 and cams:
            warnings.append({"code": "OVER_CAPACITY", "message":
                             f"{capacity['requested_fps']:.1f} fps requested exceeds capacity {capacity['available_fps']:.1f} fps; "
                             f"the scheduler will run each camera at ~{capacity['predicted_effective_fps_per_camera']:.2f} fps"})
        return {"valid": not errors, "errors": errors, "warnings": warnings, "capacity": capacity}

    def capacity_prediction(self, algorithm_id: str, cams: list[SessionCamera], exclude_session: str | None = None) -> dict[str, Any]:
        """Predict per-camera fps if these cameras join the cameras already being analysed."""
        sched = self.engine.scheduler
        algorithm = get_algorithm(algorithm_id)
        if sched.measured:
            available = sched.throughput
        elif algorithm is not None and cams:
            available = 1.0 / algorithm.estimated_cost_s({**algorithm.defaults(), **cams[0].config})
        else:
            available = sched.throughput
        existing = [c for cid, c in sched.cams.items()
                    if not c.paused and c.online and (s := self.session_of(cid)) is not None and s.id != exclude_session]
        # Invalid inputs are reported by validate(); the prediction just clamps them so it never crashes.
        new = [CameraSched(f"new:{c.camera_id}", min(5, max(1, c.priority)), min(30.0, max(0.1, c.target_fps or (algorithm.typical_fps if algorithm else 5))),
                           c.mode == "displayed") for c in cams]
        budgets = water_fill(available, existing + new)
        new_budgets = [budgets[c.camera_id] for c in new]
        requested = sum(c.target_fps for c in existing + new)
        return {
            "available_fps": round(available, 2),
            "requested_fps": round(requested, 2),
            "predicted_effective_fps_per_camera": round(sum(new_budgets) / len(new_budgets), 2) if new_budgets else 0.0,
            "predicted": {c.camera_id[4:]: round(budgets[c.camera_id], 2) for c in new},
            "max_displayed": MAX_DISPLAYED,
            "measured": sched.measured,
            "model_loaded": bool(loaded_detectors()),
        }

    # ------------------------------------------------------------------ lifecycle
    async def create(self, dto: dict[str, Any]) -> Session:
        async with self._lock:
            result = self.validate(dto)
            if not result["valid"]:
                first = result["errors"][0]
                status = 409 if first["code"] in ("CAMERA_CONFLICT", "DISPLAY_LIMIT_EXCEEDED") else 422
                raise SessionError(status, first["code"], first["message"], errors=result["errors"])
            algorithm_id, cams = self._normalise(dto)
            algorithm = get_algorithm(algorithm_id)
            assert algorithm is not None
            for cam in cams:
                cam.config = {**algorithm.defaults(), **cam.config}
                cam.target_fps = cam.target_fps or float(algorithm.typical_fps)
            session = Session(id=f"ses_{uuid.uuid4().hex[:10]}", algorithm_id=algorithm_id,
                              name=str(dto.get("name") or f"{algorithm.name} · {len(cams)} camera{'s' if len(cams) != 1 else ''}")[:120],
                              cameras={c.camera_id: c for c in cams}, scheduler_policy=dto.get("scheduler_policy") or "even")
            self.sessions[session.id] = session
            await self._attach_all(session)
            self.save()
            self.notify(session)
            return session

    async def _attach_all(self, session: Session, only: list[str] | None = None) -> None:
        algorithm = get_algorithm(session.algorithm_id)
        assert algorithm is not None
        for cam in session.cameras.values():
            if only is not None and cam.camera_id not in only:
                continue
            record = self.registry.cameras.get(cam.camera_id)
            if record is None:
                continue
            task = CameraTask(cam.camera_id, session.id, algorithm, cam.config, algorithm.create_state(cam.camera_id, cam.config))
            self.engine.attach(task, cam.priority, cam.target_fps, cam.mode == "displayed")
            await self._ensure_ingest(record, cam.target_fps)
            self.engine.scheduler.update(cam.camera_id, online=record.enabled and record.status != "offline")

    def _source_size(self, record: CameraRecord) -> tuple[int, int]:
        props = next((t.get("codecProps") or {} for t in (self.registry.mtx.runtime.get(record.tile_path, {}).get("tracks2") or [])
                      if t.get("codec") in ("H264", "H265")), {})
        if props.get("width") and props.get("height"):
            return int(props["width"]), int(props["height"])
        if record.resolution:
            return record.resolution["w"], record.resolution["h"]
        return 1280, 720

    async def _ensure_ingest(self, record: CameraRecord, fps: float) -> None:
        await self.engine.ingest.ensure(record.id, f"{RTSP_URL}/{record.tile_path}", self._source_size(record), fps)

    def _set_paused(self, session: Session, paused: bool) -> None:
        for cid in session.cameras:
            if cid in self.engine.scheduler.cams:
                self.engine.scheduler.update(cid, paused=paused)

    async def pause(self, session_id: str) -> Session:
        session = self.get(session_id)
        if session.status in ("stopped", "stopping"):
            raise SessionError(409, "SESSION_STOPPED", "Session is stopped")
        if session.status != "paused":
            self._set_paused(session, True)
            session.status = "paused"
            self.save()
            self.notify(session)
        return session

    async def resume(self, session_id: str) -> Session:
        session = self.get(session_id)
        if session.status in ("stopped", "stopping"):
            raise SessionError(409, "SESSION_STOPPED", "Session is stopped")
        if session.status == "paused":
            self._set_paused(session, False)
            session.status, session.started_mono = "starting", time.monotonic()
            self.engine.wake()
            self.save()
            self.notify(session)
        return session

    async def stop(self, session_id: str) -> Session:
        async with self._lock:
            session = self.get(session_id)
            if session.status == "stopped":
                return session                     # idempotent (double-click safe)
            snapshot = {c["camera_id"]: c for c in self.to_api(session)["cameras"]}   # while still active
            session.status = "stopping"
            for cid, cam in session.cameras.items():
                last = snapshot.get(cid, {})
                cam.final = {k: last.get(k) for k in ("frames_analysed", "events_count", "summary", "last_analysed_at", "last_error")}
            for cid in list(session.cameras):
                await self.engine.detach(cid)
            session.status, session.stopped_at = "stopped", now_iso()
            self.save()
            self.notify(session)
            return session

    async def set_display_set(self, session_id: str, camera_ids: list[str]) -> Session:
        async with self._lock:
            session = self.get(session_id)
            unknown = [c for c in camera_ids if c not in session.cameras]
            if unknown:
                raise SessionError(422, "VALIDATION_ERROR", f"cameras not in session: {', '.join(unknown)}", camera_ids=unknown)
            wanted = set(camera_ids)
            if len(wanted) + self.displayed_count(exclude=session.id) > MAX_DISPLAYED:
                raise SessionError(409, "DISPLAY_LIMIT_EXCEEDED", f"at most {MAX_DISPLAYED} displayed cameras across all sessions "
                                   f"({self.displayed_count(exclude=session.id)} used by other sessions)")
            for cid, cam in session.cameras.items():
                cam.mode = "displayed" if cid in wanted else "headless"
                if cid in self.engine.scheduler.cams:
                    self.engine.scheduler.update(cid, displayed=cam.mode == "displayed")
            self.save()
            self.notify(session, force=True)
            return session

    async def set_priority(self, session_id: str, camera_id: str, priority: int) -> Session:
        session = self.get(session_id)
        if camera_id not in session.cameras:
            raise SessionError(404, "NOT_FOUND", f"{camera_id} is not in session {session_id}")
        if not 1 <= priority <= 5:
            raise SessionError(422, "VALIDATION_ERROR", "priority must be 1..5")
        session.cameras[camera_id].priority = priority
        if camera_id in self.engine.scheduler.cams:
            self.engine.scheduler.update(camera_id, priority=priority)
        self.save()
        return session

    async def update_camera_config(self, session_id: str, camera_id: str, config: dict[str, Any]) -> dict[str, str]:
        session = self.get(session_id)
        if camera_id not in session.cameras:
            raise SessionError(404, "NOT_FOUND", f"{camera_id} is not in session {session_id}")
        algorithm = get_algorithm(session.algorithm_id)
        assert algorithm is not None
        cfg = {**algorithm.defaults(), **config}
        issues = algorithm.validate_config(cfg)
        if issues:
            raise SessionError(422, "INVALID_CONFIG", issues[0].message, errors=[{"path": i.path, "message": i.message} for i in issues])
        session.cameras[camera_id].config = cfg
        task = self.engine.tasks.get(camera_id)
        if task:                                # hot-apply: no ingest restart
            task.config = cfg
            algorithm.update_config(task.state, cfg)
        self.save()
        return {"status": "applied"}

    async def patch_cameras(self, session_id: str, add: list[dict[str, Any]], remove: list[str]) -> Session:
        async with self._lock:
            session = self.get(session_id)
            if not session.active:
                raise SessionError(409, "SESSION_STOPPED", "Session is stopped")
            if add:
                result = self.validate({"algorithm_id": session.algorithm_id, "cameras": add}, exclude_session=None)
                errors = [e for e in result["errors"] if not (e["code"] == "CAMERA_CONFLICT" and e.get("session_id") == session.id)]
                if errors:
                    status = 409 if errors[0]["code"] in ("CAMERA_CONFLICT", "DISPLAY_LIMIT_EXCEEDED") else 422
                    raise SessionError(status, errors[0]["code"], errors[0]["message"], errors=errors)
            for cid in remove:
                if session.cameras.pop(cid, None) is not None:
                    await self.engine.detach(cid)
            algorithm = get_algorithm(session.algorithm_id)
            assert algorithm is not None
            _, cams = self._normalise({"cameras": add})
            for cam in cams:
                if cam.camera_id in session.cameras:
                    continue
                cam.config = {**algorithm.defaults(), **cam.config}
                cam.target_fps = cam.target_fps or float(algorithm.typical_fps)
                session.cameras[cam.camera_id] = cam
            await self._attach_all(session, only=[c.camera_id for c in cams])
            if not session.cameras:
                session.status, session.stopped_at = "stopped", now_iso()
            self.save()
            return session

    # ------------------------------------------------------------------ monitor + representation
    async def _monitor_loop(self) -> None:
        while True:
            await asyncio.sleep(2.0)
            try:
                await self.tick()
            except Exception:
                pass

    async def tick(self) -> None:
        stats = self.engine.scheduler.camera_stats(time.monotonic())
        for session in self.sessions.values():
            if not session.active:
                continue
            for cid, cam in session.cameras.items():
                record = self.registry.cameras.get(cid)
                online = bool(record and record.enabled and record.status != "offline")
                if cid in self.engine.scheduler.cams and self.engine.scheduler.cams[cid].online != online:
                    self.engine.scheduler.update(cid, online=online)
                if record and online:
                    await self._ensure_ingest(record, cam.target_fps)   # picks up real source size / fps changes
            if session.status == "paused":
                continue
            if time.monotonic() - session.started_mono < WARMUP_S:
                session.status = "starting"
                continue
            target = sum(c.target_fps for cid, c in session.cameras.items() if stats.get(cid, {}).get("health") != "offline")
            effective = sum(float(stats.get(cid, {}).get("effective_fps", 0)) for cid in session.cameras)
            session.status = "degraded" if target > 0 and effective < DEGRADED_RATIO * target else "running"
            self.notify(session)

    def to_api(self, session: Session) -> dict[str, Any]:
        now_mono, now_wall = time.monotonic(), time.time()
        stats = self.engine.scheduler.camera_stats(now_mono)
        cameras, effective = [], []
        for cid, cam in session.cameras.items():
            st = stats.get(cid, {})
            task = self.engine.tasks.get(cid) if session.active else None
            pipe = self.engine.ingest.pipelines.get(cid)
            last = st.get("last_analysed_at")
            cameras.append({
                "camera_id": cid, "mode": cam.mode, "priority": cam.priority, "target_fps": cam.target_fps,
                "effective_fps": st.get("effective_fps", 0.0) if session.active else 0.0,
                "budget_fps": st.get("budget_fps", 0.0) if session.active else 0.0,
                "health": st.get("health", "offline") if session.active else "offline",
                "last_analysed_at": (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_wall - (now_mono - last))) if last
                                     else (cam.final or {}).get("last_analysed_at")),
                "events_count": task.events if task else (cam.final or {}).get("events_count") or 0,
                "lag_ms": st.get("lag_ms"),
                "ingest_fps": pipe.decode_fps() if pipe else 0.0,
                "frames_analysed": task.frames_analysed if task else (cam.final or {}).get("frames_analysed") or 0,
                "last_error": task.last_error if task else (cam.final or {}).get("last_error"),
                "summary": task.algorithm.summary(task.state) if task else (cam.final or {}).get("summary"),
                "config": cam.config,
            })
            if session.active and st:
                effective.append(float(st.get("effective_fps", 0)))
        pipes = [self.engine.ingest.pipelines[c] for c in session.cameras if c in self.engine.ingest.pipelines]
        received = sum(p.received for p in pipes)
        consumed = sum(p.consumed for p in pipes)
        return {
            "id": session.id, "name": session.name, "algorithm_id": session.algorithm_id, "status": session.status,
            "scheduler_policy": session.scheduler_policy, "created_at": session.created_at, "stopped_at": session.stopped_at,
            "cameras": cameras,
            "totals": {
                "cameras": len(session.cameras),
                "displayed": sum(1 for c in session.cameras.values() if c.mode == "displayed"),
                "headless": sum(1 for c in session.cameras.values() if c.mode == "headless"),
                "events": sum(c["events_count"] for c in cameras),
                "avg_effective_fps": round(sum(effective) / len(effective), 2) if effective else 0.0,
                "dropped_frames_pct": round(100.0 * max(0, received - consumed) / received, 1) if received else 0.0,
            },
        }

    def capacity(self) -> dict[str, Any]:
        sched = self.engine.scheduler
        requested, allocated = sched.requested_fps(), sched.allocated_fps()
        return {
            "max_sustainable_analysis_fps": round(sched.throughput, 2),
            "measured": sched.measured,
            "requested_fps": round(requested, 2),
            "allocated_fps": round(allocated, 2),
            "used_pct": round(min(100.0, 100.0 * allocated / sched.throughput), 1) if sched.throughput > 0 and sched.cams else 0.0,
            "worker_busy_pct": self.engine.utilisation_pct(),
            "active_sessions": sum(1 for s in self.sessions.values() if s.active),
            "analysed_cameras": len(sched.cams),
            "displayed_cameras": self.displayed_count(),
            "max_displayed": MAX_DISPLAYED,
            "algorithms": sorted(REGISTRY),
        }
