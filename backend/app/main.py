from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import AsyncIterator, Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .analytics.engine import AnalyticsEngine
from .analytics.sessions import SessionError, SessionManager
from .api import build_health, router
from .realtime import Gateway, router as ws_router
from .api_analytics import router as analytics_router
from .api_events import router as events_router
from .api_auth import router as auth_router
from .api_license import router as license_router
from .licensing import get_guard
from .api_notify import router as notify_router
from .api_remote import router as remote_router
from .api_whatsapp import router as whatsapp_router
from .whatsapp import WebhookResult, build_webhook_router
from .security.access import AccessMiddleware
from .security.audit import AuditLog
from .security.users import UserStore
from .security.departments import DepartmentStore
from .security.routing import departments_for, visible_predicate
from .counts import CountStore
from .inference.autoselect import RuntimeSelector
from pathlib import Path
from . import settings_store
from .settings_store import DATA_DIR
from .events import EventStore
from .cameras import CameraRegistry
from .mediamtx import MediaMTX
from .metrics import MetricsSampler
from .snapshots import SnapshotService
from .desktop import static_cache_control


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Demo edition: no camera, analytics or notification service runs without an active licence. With no key yet they are
    started by the activation request (api_license.py); after the trial they are never started."""
    lic = app.state.license
    guard_lock = asyncio.Lock()
    stop: Callable[[], Awaitable[None]] | None = None

    async def ensure_services() -> None:
        nonlocal stop
        async with guard_lock:
            if stop is None and (not lic.enabled or lic.check() == "active"):
                stop = await start_services(app, lic)
                app.state.services_ready = True

    app.state.services_ready = False
    app.state.start_services = ensure_services
    await ensure_services()
    lic.start()
    yield
    lic.stop()
    if stop:
        await stop()
    app.state.services_ready = app.state.start_services = None


async def start_services(app: FastAPI, lic) -> Callable[[], Awaitable[None]]:
    """Start every background service; returns the (idempotent) function that stops them."""
    metrics = MetricsSampler()
    metrics.start()
    app.state.users, app.state.audit = UserStore(), AuditLog()      # current data dir (tests may switch it)
    app.state.departments = DepartmentStore()
    app.state.event_visibility = visible_predicate
    app.state.event_departments = lambda e: departments_for(e, app.state.departments.by_id())
    # Startup step: find GPUs/NPUs and pick the largest detector that meets the target rate (background thread;
    # inference waits for it, the API answers meanwhile — GET /system/runtime shows the progress).
    from .analytics.selftest import run_self_test
    selector = RuntimeSelector(DATA_DIR, metrics.settings, after_select=run_self_test)
    app.state.runtime = selector
    if os.environ.get("VMS_AUTOSELECT", "on") == "off":
        selector.disable()
    else:
        selector.start()
    mediamtx = MediaMTX()
    cameras = CameraRegistry(mediamtx)
    from .recent_sources import RecentSources
    cameras.recent = app.state.recent_sources = RecentSources(Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR) / "recent_sources.json")
    snapshots = SnapshotService()
    await cameras.start()
    snapshots.start()
    engine = AnalyticsEngine()
    sessions = SessionManager(cameras, engine)
    cameras.session_of_camera = lambda cid: (s.id if (s := sessions.session_of(cid)) else None)
    cameras.analytics_of_camera = sessions.camera_analytics
    gateway = Gateway()
    events = EventStore()
    events.zone_name = lambda: metrics.settings.load().get("site_timezone")   # site time zone (cached 5 s in the store)
    events.load()
    app.state.events = events
    from .notify import Notifier
    notifier = Notifier(Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR) / "notify.db",
                        get_settings=lambda: app.state.metrics.settings.load().get("notifications"),
                        get_departments=lambda: app.state.departments.list(),
                        camera_name=lambda cid: getattr(app.state.cameras.cameras.get(cid), "name", "") or "",
                        snapshot_path=events.snapshot_path)
    app.state.notifier = notifier
    from .whatsapp.vms import WhatsAppNotifier, load_credentials
    data_dir = Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR)
    whatsapp = WhatsAppNotifier(data_dir / "whatsapp_alerts.db",
                                get_settings=lambda: app.state.metrics.settings.load(),
                                camera_name=lambda cid: getattr(app.state.cameras.cameras.get(cid), "name", "") or "",
                                snapshot_path=events.snapshot_path, credentials=lambda: load_credentials(data_dir))
    app.state.whatsapp = whatsapp
    from .remote.push import PushDevices, PushNotifier
    push = PushNotifier(PushDevices(Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR) / "push_devices.json"),
                        users=lambda: app.state.users, departments=lambda: app.state.departments.by_id(),
                        camera_name=lambda cid: getattr(cameras.cameras.get(cid), "name", "") or "")
    app.state.push = push
    app.state.loop = asyncio.get_running_loop()
    from .evidence import EvidenceService
    evidence = EvidenceService(app)
    app.state.evidence = evidence
    events.before_announce = evidence.on_event_created
    counts = CountStore()
    counts.load()
    app.state.counts = counts
    from .analytics.algorithms_counting import LineCountingAlgorithm
    LineCountingAlgorithm.restore = staticmethod(counts.totals)   # live counters survive a backend restart
    app.state.metrics, app.state.mediamtx, app.state.cameras, app.state.snapshots = metrics, mediamtx, cameras, snapshots
    app.state.engine, app.state.sessions, app.state.gateway = engine, sessions, gateway
    wire_realtime(app)
    engine.start()
    gateway.start()
    evidence.start()
    notifier.start()
    whatsapp.start()
    push.start()
    await sessions.startup()
    from .camera_alerts import CameraHealthAlerts, offline_after_from_env
    camera_alerts = CameraHealthAlerts(events, Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR) / "camera_alerts.json",
                                       lambda: cameras.cameras.values(), offline_after_s=offline_after_from_env())
    camera_alerts.start()
    from .remote.tunnel import RemoteAccess
    data_root = Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR)
    remote = RemoteAccess(app, lambda: app.state.metrics.settings.load(), data_root / "logs" / "cloudflared.log")
    app.state.remote = remote
    await remote.apply()                 # off unless an administrator switched it on

    stopped = False

    async def stop_services() -> None:
        nonlocal stopped
        if stopped:
            return
        stopped = True
        await remote.stop()
        await camera_alerts.stop()
        await asyncio.to_thread(push.stop)
        await asyncio.to_thread(whatsapp.stop)
        await asyncio.to_thread(notifier.stop)
        await evidence.stop()
        await gateway.stop()
        await sessions.shutdown()
        await engine.stop()
        counts.save(force=True)
        await snapshots.close()
        await cameras.stop()
        await mediamtx.close()
        await metrics.stop()

    # Demo edition: when the trial ends mid-session every service is stopped (the gate in security/access.py already
    # refuses all requests); desktop.py adds MediaMTX to the same hook.
    loop = asyncio.get_running_loop()
    lic.add_lock_hook(lambda: asyncio.run_coroutine_threadsafe(stop_services(), loop))
    return stop_services


app = FastAPI(title="Visio-IT VMS backend", version="0.1.0", lifespan=lifespan)
# The UI normally goes through the Next.js rewrite (same origin); CORS is only for direct dev access.
# Sign-in, roles, CSRF origin check, rate limits, audit (app/security/access.py). Added before CORS → runs inside it.
app.state.users, app.state.audit = UserStore(), AuditLog()
app.state.departments = DepartmentStore()
app.state.event_visibility = visible_predicate
app.state.event_departments = lambda e: departments_for(e, app.state.departments.by_id())
app.state.license = get_guard()            # Demo edition: trial licence (app/licensing); disabled in the standard edition
app.add_middleware(AccessMiddleware)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def ui_cache_control(request: Request, call_next):
    response = await call_next(request)
    if cache_control := static_cache_control(request.url.path, response.status_code):
        response.headers["Cache-Control"] = cache_control
    return response


app.include_router(auth_router)
app.include_router(license_router)
app.include_router(router)
app.include_router(analytics_router)
app.include_router(ws_router)
app.include_router(events_router)
app.include_router(notify_router)
app.include_router(remote_router)
app.include_router(whatsapp_router)


def _whatsapp_webhook(raw_body: bytes, signature_header: str | None) -> WebhookResult:
    lic = app.state.license
    if lic.enabled and lic.check() != "active":
        return WebhookResult(403, "license_locked")
    wa = getattr(app.state, "whatsapp", None)          # created at startup, after the routes
    return wa.handle_inbound_webhook(raw_body, signature_header) if wa else WebhookResult(503, "not_configured")


# POST /hooks/whatsapp: outside /api, so no VMS sign-in; the HMAC over the raw body is its authentication.
app.include_router(build_webhook_router(SimpleNamespace(handle_inbound_webhook=_whatsapp_webhook)))

# Desktop build: the exported UI (next build with VMS_STATIC_EXPORT=1) is served by this backend — one origin, no
# Node.js. Mounted last, so /api/v1/* and /ws/v1 always win.
from fastapi.staticfiles import StaticFiles  # noqa: E402

# Licence, notices and security policy (Settings → About). Desktop: <install>/legal; source checkout: repo legal/.
_legal_dir = os.environ.get("VMS_LEGAL_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "legal")
if os.path.isdir(_legal_dir):
    app.mount("/legal", StaticFiles(directory=_legal_dir), name="legal")

_ui_dir = os.environ.get("VMS_UI_DIR")
if _ui_dir and os.path.isdir(_ui_dir):
    app.mount("/", StaticFiles(directory=_ui_dir, html=True), name="ui")


def wire_realtime(app: FastAPI) -> None:
    """Connect engine / sessions / cameras to the WebSocket gateway (contract §6)."""
    gw, sessions, engine, cameras = app.state.gateway, app.state.sessions, app.state.engine, app.state.cameras
    gw.is_displayed = sessions.displayed_in
    gw.session_summary = sessions.summary
    gw.active_sessions = lambda: [s.id for s in sessions.sessions.values() if s.active]
    gw.camera_stats = sessions.stats_for
    gw.system_metrics = lambda: build_health(app)
    def on_session_status(s) -> None:
        gw.broadcast("session_status", {"type": "session_status", "session": sessions.summary(s.id)}, session_id=s.id)
        evidence = getattr(app.state, "evidence", None)
        if evidence is not None:                    # start/stop recording now, not at the next reconcile tick
            try:
                asyncio.get_running_loop().create_task(evidence.reconcile())
            except RuntimeError:
                pass
    sessions.on_status = on_session_status
    cameras.on_status_change = lambda cam: gw.broadcast("camera_status", {
        "type": "camera_status", "camera_id": cam.id, "status": cam.status, "reason": cam.status_reason,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})

    store = app.state.events
    notifier = getattr(app.state, "notifier", None)
    whatsapp = getattr(app.state, "whatsapp", None)

    push = getattr(app.state, "push", None)

    def on_created(e) -> None:
        gw.broadcast("events", {"type": "event_created", "event": e})
        if notifier is not None:
            notifier.on_event_created(e)         # only queues outbox rows; never raises
        if whatsapp is not None:
            whatsapp.on_event_created(e)         # only queues; never blocks or raises
        if push is not None:
            push.on_event_created(e)             # only queues; never blocks or raises
    store.on_created = on_created
    store.on_updated = lambda e: gw.broadcast("events", {"type": "event_updated", "event": e})

    def on_output(task, output, info) -> None:
        if output.tracked_objects and task.camera_id in app.state.cameras.cameras:   # box history for clip replays
            app.state.evidence.note_objects(task.camera_id, info["frame_wall_ts"], output.tracked_objects)
        if output.metrics.get("crossings"):           # counting aggregates (per minute, persisted)
            app.state.counts.add(task.session_id, task.camera_id, output.metrics["crossings"])
        for cand in output.candidate_events:        # events first: they must never depend on someone watching
            try:
                store.process(cand, task.session_id, task.algorithm.id, info.get("frame"))
            except Exception:
                import logging
                logging.getLogger("events").exception("event processing failed")   # never drop silently: logged
        if not gw.wants_detections(task.camera_id):
            return                                  # nobody watching: build nothing
        sched = engine.scheduler.camera_stats(time.monotonic()).get(task.camera_id, {})
        gw.publish_detections({
            "type": "detections", "session_id": task.session_id, "camera_id": task.camera_id, "seq": info["seq"],
            "frame_ts_ms": int(info["frame_wall_ts"] * 1000), "server_ts_ms": int(time.time() * 1000),
            "frame_size": info["frame_size"], "objects": output.tracked_objects, "overlay": output.overlay,
            "metrics": {"infer_ms": round(info["cost_s"] * 1000, 1), "analysis_fps": sched.get("effective_fps", 0.0)},
        })
    engine.on_output = on_output


@app.exception_handler(HTTPException)
async def contract_errors(_: Request, exc: HTTPException) -> JSONResponse:
    """Return the contract envelope {"error": {...}} instead of FastAPI's {"detail": ...}."""
    if isinstance(exc.detail, dict) and "error" in exc.detail:
        return JSONResponse(exc.detail, status_code=exc.status_code)
    return JSONResponse({"error": {"code": "HTTP_ERROR", "message": str(exc.detail), "details": {}}}, status_code=exc.status_code)
