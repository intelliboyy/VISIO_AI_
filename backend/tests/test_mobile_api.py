"""Mobile companion API: Bearer login/refresh and the multipart manual-event upload (photo + camera status)."""
from __future__ import annotations

import json
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

ADMIN = {"username": "admin", "password": "correct horse 42", "name": "Alex Morgan", "organization": "Acme Steel Works"}


def jpeg(w: int = 320, h: int = 240) -> bytes:
    ok, buf = cv2.imencode(".jpg", np.full((h, w, 3), 90, np.uint8))
    assert ok
    return buf.tobytes()


def upload(client: TestClient, headers: dict[str, str] | None = None, **fields: str):
    data = {"camera_id": "MOBILE", "type": "manual_event", "severity": "high", "note": "Gate forced open",
            "captured_at": str(time.time()), "device": "Pixel 8",
            "camera_status": json.dumps([{"camera_id": "CAM-1", "name": "Gate", "status": "online"},
                                         {"camera_id": "CAM-2", "name": "Yard", "status": "offline"}]),
            "latitude": "12.9716", "longitude": "77.5946", **fields}
    return client.post("/api/v1/events", data=data, files={"photo": ("field.jpg", jpeg(), "image/jpeg")}, headers=headers or {})


def test_upload_creates_manual_event_with_stamped_snapshot():
    from app.main import app
    with TestClient(app) as client:
        app.state.auth_enabled = False
        try:
            r = upload(client)
            assert r.status_code == 201, r.text
            e = r.json()
            assert e["camera_id"] == "MOBILE" and e["type"] == "manual_event" and e["severity"] == "high"
            assert e["algorithm_id"] == "manual_upload" and e["note"] == "Gate forced open"
            assert e["local_date"] and e["local_time"] and e["ts"].endswith("Z")
            assert e["payload"]["source"] == "mobile" and e["payload"]["ongoing"] is False
            assert e["payload"]["device"] == "Pixel 8"
            assert e["payload"]["location"] == {"lat": 12.9716, "lon": 77.5946}
            assert e["payload"]["camera_status_summary"]["online"] == 1
            assert e["payload"]["camera_status_summary"]["offline"] == 1
            snap = client.get(e["snapshot_url"])
            assert snap.status_code == 200 and snap.headers["content-type"] == "image/jpeg" and len(snap.content) > 500
            assert client.get(f"/api/v1/events/{e['id']}").json()["id"] == e["id"]
        finally:
            app.state.auth_enabled = None


def test_upload_validation():
    from app.main import app
    with TestClient(app) as client:
        app.state.auth_enabled = False
        try:
            assert upload(client, severity="bogus").status_code == 422
            assert upload(client, camera_id="NO SUCH CAMERA!").status_code == 422
            bad = client.post("/api/v1/events", data={"camera_id": "MOBILE"},
                              files={"photo": ("x.jpg", b"not an image", "image/jpeg")})
            assert bad.status_code == 422
            wrong_type = client.post("/api/v1/events", data={"camera_id": "MOBILE"},
                                     files={"photo": ("x.txt", b"hello", "text/plain")})
            assert wrong_type.status_code == 422
        finally:
            app.state.auth_enabled = None


@pytest.fixture()
def secured(tmp_path, monkeypatch):
    """Sign-in ON, fresh data folder, fast password hashes (same fixture as test_security)."""
    from app.security import keys, passwords
    monkeypatch.setattr(passwords, "ITERATIONS", 1000)
    monkeypatch.setenv("VMS_DATA_DIR", str(tmp_path))
    keys.reset_cache()
    from app import settings_store
    monkeypatch.setattr(settings_store, "DATA_DIR", tmp_path)
    from app.api_auth import login_fail_limit, login_ip_limit
    for lim in (login_fail_limit, login_ip_limit):
        lim._hits.clear()
    from app.main import app
    from app.settings_store import SettingsStore
    with TestClient(app) as client:
        app.state.auth_enabled = True
        app.state.metrics.settings = SettingsStore(tmp_path / "settings.json")
        yield app, client
        app.state.auth_enabled = None
    keys.reset_cache()


def test_mobile_login_refresh_and_bearer_upload(secured):
    app, client = secured
    assert client.post("/api/v1/auth/setup", json=ADMIN).status_code == 200
    client.cookies.clear()                                   # the phone keeps tokens, not cookies

    login = client.post("/api/v1/auth/mobile-login",
                        json={"username": "admin", "password": ADMIN["password"], "device_name": "Pixel 8"})
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] > 0 and body["user"]["role"] == "admin"
    token, refresh = body["access_token"], body["refresh_token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["username"] == "admin"

    r = upload(client, headers=headers)
    assert r.status_code == 201, r.text
    assert r.json()["payload"]["source"] == "mobile"

    refreshed = client.post("/api/v1/auth/mobile-refresh", json={"refresh_token": refresh})
    assert refreshed.status_code == 200 and refreshed.json()["access_token"] != token
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {refreshed.json()['access_token']}"}).status_code == 200
    assert client.post("/api/v1/auth/mobile-refresh", json={"refresh_token": "nope"}).status_code == 401
    assert client.post("/api/v1/auth/mobile-login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.post("/api/v1/events", data={"camera_id": "MOBILE"}, files={"photo": ("x.jpg", jpeg(), "image/jpeg")}).status_code == 401
