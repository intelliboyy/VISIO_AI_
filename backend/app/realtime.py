"""WebSocket gateway — contract §6 (`GET /ws/v1`). One multiplexed connection per browser tab.

Client → server: subscribe / unsubscribe {channels:[{channel, session_id?, camera_id?}]}, ping {t}.
Server → client: detections, camera_stats, camera_status, session_status, system_metrics,
event_created / event_updated, error, pong.

Rules enforced
* ≤ 20 `detections` subscriptions per connection (21st → error DISPLAY_LIMIT_EXCEEDED).
* Detections are produced/sent ONLY for cameras someone subscribed to AND that are in the
  session's display set — headless cameras never stream per-frame data.
* Per client and camera at most DETECTIONS_HZ messages/s; only the NEWEST frame is sent
  (older ones are dropped for slow clients). No compression; compact JSON; bbox 4 decimals.
* Other messages go through a bounded queue; a client that cannot keep up is disconnected
  (it reconnects, re-subscribes and refetches) instead of growing server memory.
* Max message size, max connections, unknown message types ignored, malformed → error.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

log = logging.getLogger("realtime")

MAX_DETECTION_SUBS = 20
DETECTIONS_HZ = 10.0
MAX_MESSAGE_BYTES = 64 * 1024
MAX_CONNECTIONS = int(os.environ.get("VMS_WS_MAX_CONNECTIONS", "64"))
MAX_CONNECTIONS_PER_USER = int(os.environ.get("VMS_WS_MAX_CONNECTIONS_PER_USER", "8"))
QUEUE_SIZE = 256
STATS_INTERVAL_S = 2.0
SIMPLE_CHANNELS = {"events", "camera_status", "system_metrics"}
SESSION_CHANNELS = {"session_status", "camera_stats"}

router = APIRouter()


def channel_key(ch: dict[str, Any]) -> tuple[str, str | None, str | None]:
    return (str(ch.get("channel")), ch.get("session_id"), ch.get("camera_id"))


def _round(obj: Any) -> Any:
    if isinstance(obj, float):
        return round(obj, 4)
    if isinstance(obj, list):
        return [_round(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _round(v) for k, v in obj.items()}
    return obj


def dumps(msg: dict[str, Any]) -> str:
    return json.dumps(msg, separators=(",", ":"), default=str)


@dataclass(eq=False)   # identity semantics: connections live in a set
class Connection:
    ws: WebSocket
    subs: set[tuple[str, str | None, str | None]] = field(default_factory=set)
    queue: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(QUEUE_SIZE))
    latest_det: dict[str, dict[str, Any]] = field(default_factory=dict)     # camera → newest detections msg
    last_det_sent: dict[str, float] = field(default_factory=dict)
    det_wakeup: asyncio.Event = field(default_factory=asyncio.Event)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)      # two writer tasks share one socket
    closed: bool = False
    user: str | None = None                       # signed-in username (None when sign-in is disabled)
    sent: int = 0
    det_dropped: int = 0

    def detection_cams(self) -> set[str]:
        return {cam for (ch, _, cam) in self.subs if ch == "detections" and cam}

    def wants(self, channel: str, session_id: str | None = None, camera_id: str | None = None) -> bool:
        for ch, sid, cam in self.subs:
            if ch != channel:
                continue
            if channel in SESSION_CHANNELS and sid not in (None, session_id):
                continue
            if channel == "detections" and cam != camera_id:
                continue
            return True
        return False

    def enqueue(self, msg: dict[str, Any]) -> bool:
        try:
            self.queue.put_nowait(dumps(msg))
            return True
        except asyncio.QueueFull:
            return False


class Gateway:
    def __init__(self) -> None:
        self.connections: set[Connection] = set()
        self.is_displayed: Callable[[str], str | None] = lambda camera_id: None   # → session_id if displayed
        self.session_summary: Callable[[str], dict[str, Any] | None] = lambda sid: None
        self.active_sessions: Callable[[], list[str]] = lambda: []
        self.camera_stats: Callable[[str], list[dict[str, Any]]] = lambda sid: []
        self.system_metrics: Callable[[], dict[str, Any]] = lambda: {}
        self.allowed_origins = {o.strip() for o in os.environ.get("VMS_WS_ALLOWED_ORIGINS", "").split(",") if o.strip()}
        self._ticker: asyncio.Task[None] | None = None
        self.messages_out = 0

    # ---------------- lifecycle ----------------
    def start(self) -> None:
        self._ticker = asyncio.create_task(self._tick_loop())

    async def stop(self) -> None:
        if self._ticker:
            self._ticker.cancel()
        for conn in list(self.connections):
            conn.closed = True
            try:
                await conn.ws.close(code=1001)
            except Exception:
                pass

    @property
    def client_count(self) -> int:
        return len(self.connections)

    def origin_allowed(self, origin: str | None, host: str | None = None) -> bool:
        """Browsers always send Origin. Allow the same origin (UI served by this backend: the desktop app), the
        Next.js dev UI (any host on port 3000) or listed origins."""
        if not origin:
            return True                      # non-browser clients (tests, tools)
        if host and urlsplit(origin).netloc.lower() == host.lower():
            return True
        if origin in self.allowed_origins or "*" in self.allowed_origins:
            return True
        try:
            return urlsplit(origin).port == 3000
        except ValueError:
            return False

    # ---------------- publishing (called by the rest of the app) ----------------
    def wants_detections(self, camera_id: str) -> bool:
        return any(camera_id in c.detection_cams() for c in self.connections)

    def publish_detections(self, msg: dict[str, Any]) -> None:
        """Latest-wins per (client, camera); the per-client sender applies the 10 Hz cap."""
        camera_id = msg["camera_id"]
        if self.is_displayed(camera_id) is None:
            return                            # headless: never stream per-frame data
        msg = _round(msg)
        for conn in self.connections:
            if camera_id in conn.detection_cams():
                if camera_id in conn.latest_det:
                    conn.det_dropped += 1     # superseded before it was sent
                conn.latest_det[camera_id] = msg
                conn.det_wakeup.set()

    def broadcast(self, channel: str, msg: dict[str, Any], session_id: str | None = None) -> None:
        routed = channel == "events" and msg.get("type") in ("event_created", "event_updated") and isinstance(msg.get("event"), dict)
        for conn in list(self.connections):
            if conn.wants(channel, session_id=session_id) and (not routed or self._may_see(conn, msg["event"])):
                self._send(conn, msg)

    @staticmethod
    def _may_see(conn: Connection, event: dict[str, Any]) -> bool:
        """Department routing, resolved at send time from the live user record (changes apply without reconnect)."""
        if conn.user is None:
            return True                       # sign-in disabled
        from .security.routing import event_visible
        state = conn.ws.app.state
        user = state.users.get(conn.user)
        if user is None or not user.enabled:
            return False
        return event_visible(user, event, state.departments.by_id())

    def _send(self, conn: Connection, msg: dict[str, Any]) -> None:
        if conn.closed:
            return
        if not conn.enqueue(msg):
            # Slow consumer: disconnect rather than buffer unboundedly. The client reconnects and refetches.
            log.warning("ws client too slow (queue full) — closing")
            conn.closed = True
            asyncio.create_task(self._close(conn, 1013, "client too slow"))

    async def _close(self, conn: Connection, code: int, reason: str) -> None:
        try:
            await conn.ws.close(code=code, reason=reason)
        except Exception:
            pass

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(STATS_INTERVAL_S)
            try:
                if any(c.wants("system_metrics") for c in self.connections):
                    self.broadcast("system_metrics", {"type": "system_metrics", **self.system_metrics()})
                for sid in self.active_sessions():
                    if any(c.wants("camera_stats", session_id=sid) for c in self.connections):
                        self.broadcast("camera_stats", {"type": "camera_stats", "session_id": sid,
                                                        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                        "cameras": self.camera_stats(sid)}, session_id=sid)
            except Exception:
                log.exception("ws tick failed")

    # ---------------- connection handling ----------------
    async def serve(self, ws: WebSocket) -> None:
        if not self.origin_allowed(ws.headers.get("origin"), ws.headers.get("host")):
            await ws.close(code=1008)
            return
        from .security.access import websocket_user
        user, refused = websocket_user(ws)
        if refused:
            await ws.close(code=1008, reason=refused)        # before accept → the handshake is rejected (HTTP 403)
            return
        if len(self.connections) >= MAX_CONNECTIONS or (
                user and sum(1 for c in self.connections if c.user == user.username) >= MAX_CONNECTIONS_PER_USER):
            await ws.close(code=1013)
            return
        await ws.accept()
        conn = Connection(ws, user=user.username if user else None)
        self.connections.add(conn)
        writer = asyncio.create_task(self._writer(conn))
        det_writer = asyncio.create_task(self._detections_writer(conn))
        try:
            while not conn.closed:
                raw = await ws.receive_text()
                if len(raw.encode()) > MAX_MESSAGE_BYTES:
                    await ws.close(code=1009)
                    break
                self._handle(conn, raw)
        except WebSocketDisconnect:
            pass
        except RuntimeError:          # receive after close
            pass
        finally:
            conn.closed = True
            self.connections.discard(conn)
            writer.cancel()
            det_writer.cancel()

    async def _writer(self, conn: Connection) -> None:
        while True:
            text = await conn.queue.get()
            async with conn.send_lock:
                await conn.ws.send_text(text)
            conn.sent += 1
            self.messages_out += 1

    async def _detections_writer(self, conn: Connection) -> None:
        period = 1.0 / DETECTIONS_HZ
        while True:
            await conn.det_wakeup.wait()
            conn.det_wakeup.clear()
            now = time.monotonic()
            wait = 0.0
            for camera_id in list(conn.latest_det):
                due = conn.last_det_sent.get(camera_id, 0.0) + period
                if now < due:
                    wait = max(wait, due - now)
                    continue
                msg = conn.latest_det.pop(camera_id)
                conn.last_det_sent[camera_id] = now
                async with conn.send_lock:
                    await conn.ws.send_text(dumps(msg))
                conn.sent += 1
                self.messages_out += 1
            if conn.latest_det:                   # something is rate-limited: come back when due
                await asyncio.sleep(max(0.005, wait))
                conn.det_wakeup.set()

    def _handle(self, conn: Connection, raw: str) -> None:
        try:
            msg = json.loads(raw)
            if not isinstance(msg, dict):
                raise ValueError
        except ValueError:
            self._send(conn, {"type": "error", "code": "BAD_MESSAGE", "message": "message must be a JSON object"})
            return
        kind = msg.get("type")
        if kind == "ping":
            self._send(conn, {"type": "pong", "t": msg.get("t"), "server_ts_ms": int(time.time() * 1000)})
        elif kind in ("subscribe", "unsubscribe"):
            channels = msg.get("channels")
            if not isinstance(channels, list):
                self._send(conn, {"type": "error", "code": "BAD_MESSAGE", "message": "channels must be a list"})
                return
            for ch in channels[:100]:
                if isinstance(ch, dict):
                    (self._subscribe if kind == "subscribe" else self._unsubscribe)(conn, ch)
        # unknown types are ignored (forward compatibility)

    def _subscribe(self, conn: Connection, ch: dict[str, Any]) -> None:
        name = ch.get("channel")
        key = channel_key(ch)
        error = lambda code, message: self._send(conn, {"type": "error", "code": code, "message": message, "channel": ch})  # noqa: E731
        if name in SIMPLE_CHANNELS:
            conn.subs.add((name, None, None))
        elif name in SESSION_CHANNELS:
            conn.subs.add(key)
            if name == "session_status" and ch.get("session_id"):
                summary = self.session_summary(ch["session_id"])
                if summary:
                    self._send(conn, {"type": "session_status", "session": summary})   # current state right away
        elif name == "detections":
            camera_id = ch.get("camera_id")
            if not camera_id:
                error("BAD_MESSAGE", "detections requires camera_id")
                return
            if key in conn.subs:
                return
            if len(conn.detection_cams()) >= MAX_DETECTION_SUBS:
                error("DISPLAY_LIMIT_EXCEEDED", f"at most {MAX_DETECTION_SUBS} detections subscriptions per connection")
                return
            if self.is_displayed(camera_id) is None:
                error("CAMERA_NOT_DISPLAYED", f"{camera_id} is not in an active session's display set")
                return
            conn.subs.add(key)
        else:
            error("UNKNOWN_CHANNEL", f"unknown channel {name!r}")

    def _unsubscribe(self, conn: Connection, ch: dict[str, Any]) -> None:
        conn.subs.discard(channel_key(ch))
        if ch.get("channel") == "detections" and ch.get("camera_id"):
            conn.latest_det.pop(ch["camera_id"], None)
        if ch.get("channel") in SIMPLE_CHANNELS:
            conn.subs.discard((ch["channel"], None, None))


@router.websocket("/ws/v1")
async def ws_endpoint(websocket: WebSocket) -> None:
    await websocket.app.state.gateway.serve(websocket)
