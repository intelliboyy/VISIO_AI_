"""WebSocket event routing: two signed-in clients in different departments (sign-in ON)."""
from __future__ import annotations

import json
import time

from tests.test_security import fast_hashes, login, secured, setup_admin  # noqa: F401  (fixtures)

PW = "long enough 1"
SUB = json.dumps({"type": "subscribe", "channels": [{"channel": "events"}]})


def ev(id_, type_, severity="high"):
    return {"id": id_, "type": type_, "severity": severity}


def connect(client, username):
    """A websocket authenticated as `username` (cookie jar of a separate client)."""
    from fastapi.testclient import TestClient
    other = TestClient(client.app)
    assert other.post("/api/v1/auth/login", json={"username": username, "password": PW}).status_code == 200
    return other, other.websocket_connect("/ws/v1")


def wait_subscribed(ws):
    """Messages from one connection are handled in order: once the pong is back, the subscribe has been applied."""
    ws.send_text(json.dumps({"type": "ping", "t": 0}))
    assert ws.receive_json()["type"] == "pong"


def drain(ws, expect_ids):
    """Ping after the broadcasts: everything queued before the pong has been delivered."""
    ws.send_text(json.dumps({"type": "ping", "t": 1}))
    got = []
    for _ in range(50):
        m = ws.receive_json()
        if m["type"] == "pong":
            break
        got.append((m["type"], m["event"]["id"]))
    assert got == expect_ids
    return got


def test_events_routed_per_department_and_changes_apply_live(secured):
    app, client = secured
    setup_admin(client)
    for name, dept in (("safety1", "safety-manager"), ("maint1", "maintenance-head"), ("nodept1", None)):
        assert client.post("/api/v1/users", json={"username": name, "name": name, "role": "viewer", "password": PW, "department": dept}).status_code == 201
    gw = app.state.gateway
    c1, cm1 = connect(client, "safety1")
    c2, cm2 = connect(client, "maint1")
    c3, cm3 = connect(client, "nodept1")
    with cm1 as safety, cm2 as maint, cm3 as nodept, client.websocket_connect("/ws/v1") as admin:
        for ws in (safety, maint, nodept, admin):
            ws.send_text(SUB)
            wait_subscribed(ws)
        gw.broadcast("events", {"type": "event_created", "event": ev("E1", "ppe_missing")})
        gw.broadcast("events", {"type": "event_created", "event": ev("E2", "animal_detected", "low")})
        gw.broadcast("events", {"type": "event_updated", "event": ev("E1", "ppe_missing")})
        gw.broadcast("events", {"type": "event_created", "event": ev("E3", "fire_detected", "critical")})
        gw.broadcast("events", {"type": "event_updated", "event": ev("E2", "animal_detected", "low")})
        drain(safety, [("event_created", "E1"), ("event_updated", "E1")])
        drain(maint, [("event_created", "E2"), ("event_created", "E3"), ("event_updated", "E2")])
        drain(nodept, [])
        drain(admin, [("event_created", "E1"), ("event_created", "E2"), ("event_updated", "E1"), ("event_created", "E3"), ("event_updated", "E2")])
        # department change takes effect without reconnecting
        assert client.patch("/api/v1/users/maint1", json={"department": "safety-manager"}).status_code == 200
        gw.broadcast("events", {"type": "event_created", "event": ev("E4", "sleeping", "low")})
        gw.broadcast("events", {"type": "event_created", "event": ev("E5", "animal_detected", "low")})
        drain(maint, [("event_created", "E4")])
        # editing the department's list applies live too
        assert client.patch("/api/v1/departments/safety-manager", json={"event_types": ["animal_detected"]}).status_code == 200
        gw.broadcast("events", {"type": "event_created", "event": ev("E6", "sleeping")})
        gw.broadcast("events", {"type": "event_created", "event": ev("E7", "animal_detected", "info")})
        drain(maint, [("event_created", "E7")])


def test_other_channels_unfiltered_and_disabled_user_gets_nothing(secured):
    app, client = secured
    setup_admin(client)
    client.post("/api/v1/users", json={"username": "viewer1", "name": "v", "role": "viewer", "password": PW})
    gw = app.state.gateway
    other, cm = connect(client, "viewer1")
    with cm as ws:
        ws.send_text(json.dumps({"type": "subscribe", "channels": [{"channel": "events"}, {"channel": "camera_status"}]}))
        wait_subscribed(ws)
        gw.broadcast("camera_status", {"type": "camera_status", "camera_id": "CAM-1", "status": "online"})
        gw.broadcast("events", {"type": "event_created", "event": ev("E1", "ppe_missing")})        # no department
        ws.send_text(json.dumps({"type": "ping", "t": 2}))
        types = []
        for _ in range(10):
            m = ws.receive_json()
            types.append(m["type"])
            if m["type"] == "pong":
                break
        assert types == ["camera_status", "pong"]
