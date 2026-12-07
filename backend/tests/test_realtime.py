"""WebSocket gateway (contract §6) against a minimal app with stubbed hooks."""
import asyncio
import json
import time
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import realtime
from app.realtime import Connection, Gateway, router


def make_app(displayed: dict[str, str] | None = None, monkeypatch=None):
    if monkeypatch:
        monkeypatch.setattr(realtime, "STATS_INTERVAL_S", 0.2)
    gw = Gateway()
    shown = displayed if displayed is not None else {f"CAM-{i}": "ses_1" for i in range(1, 26)}
    gw.is_displayed = lambda cam: shown.get(cam)
    gw.session_summary = lambda sid: {"id": sid, "status": "running"} if sid in ("ses_1", "ses_2") else None
    gw.active_sessions = lambda: ["ses_1", "ses_2"]
    gw.camera_stats = lambda sid: [{"camera_id": "CAM-1", "effective_fps": 4.8, "health": "ok"}] if sid == "ses_1" else []
    gw.system_metrics = lambda: {"cpu_pct": 12.0}

    @asynccontextmanager
    async def lifespan(app):
        gw.start()
        yield
        await gw.stop()
    app = FastAPI(lifespan=lifespan)
    app.state.gateway = gw
    app.include_router(router)
    return app, gw, shown


def sub(*channels):
    return json.dumps({"type": "subscribe", "channels": list(channels)})


def recv_until(ws, kind, limit=50):
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == kind:
            return msg
    raise AssertionError(f"no {kind}")


def test_ping_pong_and_robust_parsing(monkeypatch) -> None:
    app, gw, _ = make_app(monkeypatch=monkeypatch)
    with TestClient(app) as client, client.websocket_connect("/ws/v1") as ws:
        ws.send_text(json.dumps({"type": "ping", "t": 123}))
        pong = ws.receive_json()
        assert pong["type"] == "pong" and pong["t"] == 123 and abs(pong["server_ts_ms"] - time.time() * 1000) < 5000
        ws.send_text("not json")
        assert ws.receive_json()["code"] == "BAD_MESSAGE"
        ws.send_text(json.dumps({"type": "something_new"}))          # ignored, no error
        ws.send_text(json.dumps({"type": "subscribe", "channels": "x"}))
        assert ws.receive_json()["code"] == "BAD_MESSAGE"
        ws.send_text(sub({"channel": "nope"}))
        assert ws.receive_json()["code"] == "UNKNOWN_CHANNEL"
        ws.send_text(json.dumps({"type": "ping", "t": 7}))
        assert ws.receive_json() == {"type": "pong", "t": 7, "server_ts_ms": pytest.approx(time.time() * 1000, abs=5000)}  # still alive
        assert gw.client_count == 1


def test_detection_subscription_limits(monkeypatch) -> None:
    app, gw, _ = make_app(monkeypatch=monkeypatch)
    with TestClient(app) as client, client.websocket_connect("/ws/v1") as ws:
        ws.send_text(sub({"channel": "detections", "camera_id": "CAM-404"}))
        assert ws.receive_json()["code"] == "CAMERA_NOT_DISPLAYED"
        ws.send_text(sub(*[{"channel": "detections", "session_id": "ses_1", "camera_id": f"CAM-{i}"} for i in range(1, 21)]))
        ws.send_text(sub({"channel": "detections", "session_id": "ses_1", "camera_id": "CAM-1"}))   # duplicate: no-op
        ws.send_text(sub({"channel": "detections", "session_id": "ses_1", "camera_id": "CAM-21"}))
        err = ws.receive_json()
        assert err["type"] == "error" and err["code"] == "DISPLAY_LIMIT_EXCEEDED" and err["channel"]["camera_id"] == "CAM-21"
        ws.send_text(json.dumps({"type": "unsubscribe", "channels": [{"channel": "detections", "session_id": "ses_1", "camera_id": "CAM-1"}]}))
        ws.send_text(sub({"channel": "detections", "session_id": "ses_1", "camera_id": "CAM-21"}))   # room again
        ws.send_text(json.dumps({"type": "ping", "t": 1}))
        assert ws.receive_json()["type"] == "pong"                                                 # no error before the pong
        conn = next(iter(gw.connections))
        assert len(conn.detection_cams()) == 20 and "CAM-21" in conn.detection_cams()


def test_detections_rate_capped_newest_wins_and_only_to_subscribers(monkeypatch) -> None:
    app, gw, shown = make_app(monkeypatch=monkeypatch)
    published = []

    span = []

    async def publisher():
        t0 = time.monotonic()
        for seq in range(1, 101):                     # 50 Hz for ~2 s (longer on Windows: 15.6 ms timer ticks)
            for cam in ("CAM-1", "CAM-2"):
                gw.publish_detections({"type": "detections", "camera_id": cam, "seq": seq, "objects": [{"bbox": [0.123456, 0.2, 0.3, 0.4]}]})
            published.append(seq)
            await asyncio.sleep(0.02)
        span.append(time.monotonic() - t0)
    with TestClient(app) as client, client.websocket_connect("/ws/v1") as ws:
        ws.send_text(sub({"channel": "detections", "session_id": "ses_1", "camera_id": "CAM-1"}))
        ws.send_text(json.dumps({"type": "ping", "t": 0}))
        ws.receive_json()                               # subscription processed
        client.portal.call(publisher)
        got = []
        deadline = time.time() + 1.5
        while time.time() < deadline:
            client.portal.call(asyncio.sleep, 0.05)
            conn = next(iter(gw.connections))
            if conn.sent >= len(got) + 1:
                try:
                    got.append(ws.receive_json())
                except Exception:
                    break
            if got and got[-1]["seq"] == 100:
                break
    seqs = [m["seq"] for m in got]
    assert all(m["camera_id"] == "CAM-1" for m in got)            # CAM-2: not subscribed → nothing
    assert seqs == sorted(seqs) and seqs[-1] == 100               # newest frame always delivered
    assert len(seqs) <= span[0] * 10 + 3                          # ≤ 10 Hz over the publishing time (vs 100 published)
    assert got[0]["objects"][0]["bbox"][0] == 0.1235              # compact: 4 decimals


def test_headless_camera_never_streams(monkeypatch) -> None:
    app, gw, shown = make_app(monkeypatch=monkeypatch)
    with TestClient(app) as client, client.websocket_connect("/ws/v1") as ws:
        ws.send_text(sub({"channel": "detections", "session_id": "ses_1", "camera_id": "CAM-1"}))
        ws.send_text(json.dumps({"type": "ping", "t": 0}))
        ws.receive_json()
        shown.pop("CAM-1")                                          # moved to headless after subscribing
        client.portal.call(lambda: gw.publish_detections({"type": "detections", "camera_id": "CAM-1", "seq": 1}))
        client.portal.call(asyncio.sleep, 0.3)
        conn = next(iter(gw.connections))
        assert conn.sent == 1 and not conn.latest_det               # only the pong was sent
        assert gw.wants_detections("CAM-1")                         # (subscription kept; engine still asks the gateway)


def test_periodic_channels_and_session_filtering(monkeypatch) -> None:
    app, gw, _ = make_app(monkeypatch=monkeypatch)
    with TestClient(app) as client, client.websocket_connect("/ws/v1") as ws:
        ws.send_text(sub({"channel": "system_metrics"}, {"channel": "camera_stats", "session_id": "ses_1"},
                         {"channel": "session_status", "session_id": "ses_1"}))
        first = ws.receive_json()
        assert first == {"type": "session_status", "session": {"id": "ses_1", "status": "running"}}  # current state immediately
        kinds = [ws.receive_json() for _ in range(4)]
        assert {m["type"] for m in kinds} == {"system_metrics", "camera_stats"}
        stats = next(m for m in kinds if m["type"] == "camera_stats")
        assert stats["session_id"] == "ses_1" and stats["cameras"][0]["effective_fps"] == 4.8
        client.portal.call(lambda: gw.broadcast("session_status", {"type": "session_status", "session": {"id": "ses_2"}}, session_id="ses_2"))
        client.portal.call(lambda: gw.broadcast("session_status", {"type": "session_status", "session": {"id": "ses_1", "status": "paused"}}, session_id="ses_1"))
        got = recv_until(ws, "session_status")
        assert got["session"]["id"] == "ses_1"                      # ses_2 update filtered out


def test_camera_status_broadcast_only_to_subscribers(monkeypatch) -> None:
    app, gw, _ = make_app(monkeypatch=monkeypatch)
    with TestClient(app) as client, client.websocket_connect("/ws/v1") as a, client.websocket_connect("/ws/v1") as b:
        a.send_text(sub({"channel": "camera_status"}))
        a.send_text(json.dumps({"type": "ping", "t": 0}))
        a.receive_json()
        client.portal.call(lambda: gw.broadcast("camera_status", {"type": "camera_status", "camera_id": "CAM-1", "status": "offline"}))
        assert a.receive_json()["status"] == "offline"
        b.send_text(json.dumps({"type": "ping", "t": 9}))
        assert b.receive_json()["type"] == "pong"                   # b got nothing before its pong
        assert gw.client_count == 2


def test_oversize_message_closes_connection(monkeypatch) -> None:
    app, gw, _ = make_app(monkeypatch=monkeypatch)
    with TestClient(app) as client, client.websocket_connect("/ws/v1") as ws:
        ws.send_text("x" * (realtime.MAX_MESSAGE_BYTES + 1))
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1009


@pytest.mark.parametrize("origin,allowed", [
    (None, True), ("http://localhost:3000", True), ("http://192.168.1.5:3000", True),
    ("http://evil.example:8080", False), ("https://evil.example", False),
])
def test_origin_check(origin, allowed) -> None:
    assert Gateway().origin_allowed(origin) is allowed


def test_disallowed_origin_is_rejected(monkeypatch) -> None:
    app, gw, _ = make_app(monkeypatch=monkeypatch)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/v1", headers={"origin": "http://evil.example"}) as ws:
                ws.receive_json()


def test_slow_client_is_disconnected_not_buffered() -> None:
    async def scenario():
        gw = Gateway()

        class FakeWS:
            closed_with = None
            async def close(self, code=1000, reason=""):
                FakeWS.closed_with = code
        conn = Connection(FakeWS())  # type: ignore[arg-type]
        conn.subs.add(("events", None, None))
        gw.connections.add(conn)
        for i in range(realtime.QUEUE_SIZE + 5):                     # nobody drains the queue
            gw.broadcast("events", {"type": "event_created", "i": i})
        await asyncio.sleep(0.05)
        return conn.closed, conn.queue.qsize(), FakeWS.closed_with
    closed, size, code = asyncio.new_event_loop().run_until_complete(scenario())
    assert closed and size == realtime.QUEUE_SIZE and code == 1013


def test_same_origin_ui_is_allowed() -> None:
    """The desktop app serves the UI from the backend itself: its own origin must be accepted."""
    gw = Gateway()
    assert gw.origin_allowed("http://127.0.0.1:8765", "127.0.0.1:8765")
    assert not gw.origin_allowed("http://evil.example", "127.0.0.1:8765")
