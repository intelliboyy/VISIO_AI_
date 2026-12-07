"""Security baseline: passwords, tokens, encryption at rest, network allow-list, roles, sign-in flow, CSRF, audit,
rate limits, MediaMTX playback check, WebSocket handshake."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.security import crypto, keys, passwords, tokens
from app.security.access import required_role
from app.security.netpolicy import host_problem
from app.security.ratelimit import RateLimiter

ADMIN = {"username": "admin", "password": "correct horse 42", "name": "Alex Morgan", "organization": "Acme Steel Works"}


@pytest.fixture(autouse=True)
def fast_hashes(monkeypatch):
    monkeypatch.setattr(passwords, "ITERATIONS", 1000)          # same algorithm, quicker tests


@pytest.fixture()
def secured(tmp_path, monkeypatch):
    """The app with sign-in ON and a fresh data folder."""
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


def setup_admin(client):
    r = client.post("/api/v1/auth/setup", json=ADMIN)
    assert r.status_code == 200, r.text
    return r


def login(client, username, password):
    client.cookies.clear()
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


# ------------------------------------------------------------------ building blocks
def test_password_hash_and_policy():
    h = passwords.hash_password("correct horse 42")
    assert h.startswith("pbkdf2_sha256$1000$") and passwords.verify_password("correct horse 42", h)
    assert not passwords.verify_password("wrong", h) and not passwords.verify_password("x", "garbage")
    assert passwords.password_problem("short") and passwords.password_problem("admin123")
    assert passwords.password_problem("alexmorgan", "AlexMorgan") and passwords.password_problem("correct horse 42") is None


def test_tokens_kind_expiry_and_tampering(tmp_path, monkeypatch):
    monkeypatch.setenv("VMS_DATA_DIR", str(tmp_path))
    keys.reset_cache()
    t = tokens.issue("access", "alex", "admin", 3)
    claims = tokens.verify(t, "access")
    assert claims["sub"] == "alex" and claims["ver"] == 3 and claims["role"] == "admin"
    assert tokens.verify(t, "refresh") is None                     # a token of one kind never works as another
    assert tokens.verify(t[:-2] + ("aa" if t[-2:] != "aa" else "bb"), "access") is None
    assert tokens.verify(tokens.issue("access", "alex", "admin", 3, ttl_s=-5), "access") is None
    assert (tmp_path / "secret.key").is_file() and oct((tmp_path / "secret.key").stat().st_mode & 0o777) in ("0o600", "0o666")


def test_camera_credentials_encrypted_at_rest_and_migrated(tmp_path, monkeypatch):
    monkeypatch.setenv("VMS_DATA_DIR", str(tmp_path))
    keys.reset_cache()
    enc = crypto.encrypt("rtsp://admin:s3cret@192.168.1.41:554/stream1")
    assert enc.startswith("enc:v1:") and "s3cret" not in enc and crypto.decrypt(enc).endswith("@192.168.1.41:554/stream1")
    # a plain-text file from an older version is read, then rewritten encrypted
    from app.cameras import CameraRegistry
    store = tmp_path / "cameras.json"
    store.write_text(json.dumps([{"id": "CAM-1", "name": "Gate", "source_type": "rtsp",
                                  "source_uri": "rtsp://admin:s3cret@192.168.1.41/main", "sub_uri": "rtsp://admin:s3cret@192.168.1.41/sub"}]))
    reg = CameraRegistry(None, store_path=store)  # type: ignore[arg-type]
    reg.load()
    assert reg.cameras["CAM-1"].source_uri == "rtsp://admin:s3cret@192.168.1.41/main"      # usable in memory
    on_disk = store.read_text()
    assert "s3cret" not in on_disk and on_disk.count("enc:v1:") == 2
    reg2 = CameraRegistry(None, store_path=store)  # type: ignore[arg-type]
    reg2.load()
    assert reg2.cameras["CAM-1"].sub_uri == "rtsp://admin:s3cret@192.168.1.41/sub"


@pytest.mark.parametrize("host", ["192.168.1.41", "10.0.0.5", "172.16.4.2", "127.0.0.1", "169.254.10.20",     # private, loopback, link-local
                                  "100.64.1.1", "100.127.255.254",                                                  # CGNAT
                                  "8.8.8.8", "93.184.216.34", "2001:4860:4860::8888", "[2606:4700::1111]"])       # public IPv4 / IPv6
def test_every_network_is_allowed_by_default(host, monkeypatch):
    monkeypatch.delenv("VMS_CAMERA_ALLOWED_NETS", raising=False)
    assert host_problem(host) is None


def test_ddns_and_public_host_names_are_allowed_by_default(monkeypatch):
    monkeypatch.delenv("VMS_CAMERA_ALLOWED_NETS", raising=False)
    fake = lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 0)), (2, 1, 6, "", ("192.168.1.9", 0))]  # noqa: E731
    assert host_problem("mycam.dyndns.org", resolve=fake) is None and host_problem("cam.example.com", resolve=fake) is None
    from app.cameras import validate_source
    for url in ("rtsp://8.8.8.8:8554/live", "rtsps://mycam.dyndns.org:7447/x", "rtsp://100.64.2.3/x", "rtsp://169.254.1.5/x", "rtsp://[2001:4860::1]/x"):
        assert validate_source("rtsp", url, None, None, None)["source_uri"]


def test_optional_admin_restriction_still_works(monkeypatch):
    fake = lambda host, port: [(2, 1, 6, "", ("192.168.1.9", 0)), (2, 1, 6, "", ("93.184.216.34", 0))]  # noqa: E731
    monkeypatch.setenv("VMS_CAMERA_ALLOWED_NETS", "203.0.113.0/24")
    assert host_problem("203.0.113.7") is None
    assert "outside the allowed camera networks" in host_problem("192.168.1.41") and "restricted" in host_problem("8.8.8.8")
    monkeypatch.setenv("VMS_CAMERA_ALLOWED_NETS", "192.168.0.0/16,93.184.216.0/24")
    assert host_problem("cam.example", resolve=fake) is None                                              # both addresses inside → allowed
    monkeypatch.setenv("VMS_CAMERA_ALLOWED_NETS", "192.168.0.0/16")
    assert "93.184.216.34" in host_problem("cam.example", resolve=fake)                                  # every address must be allowed
    from app.cameras import CameraError, validate_source
    with pytest.raises(CameraError) as e:
        validate_source("rtsp", "rtsp://8.8.8.8/live", None, None, None)
    assert e.value.code == "HOST_NOT_ALLOWED"
    monkeypatch.setenv("VMS_CAMERA_ALLOWED_NETS", "")
    assert host_problem("8.8.8.8") is None                                                                # empty = unset


def test_camera_urls_keep_scheme_and_shell_protections(monkeypatch):
    monkeypatch.delenv("VMS_CAMERA_ALLOWED_NETS", raising=False)
    from app.cameras import CameraError, validate_source
    for bad in ("http://8.8.8.8/x", "ftp://cam.example/x", "file:///etc/passwd", "javascript:alert(1)"):
        with pytest.raises(CameraError):
            validate_source("rtsp", bad, None, None, None)
    with pytest.raises(CameraError):
        validate_source("rtsp", "rtsp://192.168.1.4/a;reboot", None, None, None)
    assert validate_source("rtsp", "rtsp://192.168.1.4/cam/realmonitor?channel=1&subtype=0", None, None, None)["source_uri"]


def test_rate_limiter_window():
    now = [0.0]
    rl = RateLimiter(2, 10.0, clock=lambda: now[0])
    assert rl.check("k") == 0 and rl.check("k") == 0 and rl.check("k") == pytest.approx(10.0)
    now[0] = 10.5
    assert rl.check("k") == 0


@pytest.mark.parametrize("method,path,role", [
    ("GET", "/api/v1/cameras", "viewer"), ("GET", "/api/v1/events/EVT-1/snapshot", "viewer"),
    ("POST", "/api/v1/cameras", "admin"), ("DELETE", "/api/v1/cameras/CAM-1", "admin"),
    ("POST", "/api/v1/analytics/sessions", "operator"), ("POST", "/api/v1/analytics/sessions/ses_1/stop", "operator"),
    ("PUT", "/api/v1/analytics/sessions/ses_1/cameras/CAM-1/config", "operator"), ("PATCH", "/api/v1/events/EVT-1", "operator"),
    ("GET", "/api/v1/users", "admin"), ("GET", "/api/v1/audit", "admin"), ("GET", "/api/v1/usb-devices", "admin"), ("GET", "/api/v1/cameras/recent-sources", "admin"), ("DELETE", "/api/v1/cameras/recent-sources/abc", "admin"),
    ("GET", "/api/v1/departments", "admin"), ("POST", "/api/v1/departments", "admin"),
    ("PATCH", "/api/v1/departments/plant-head", "admin"), ("DELETE", "/api/v1/departments/plant-head", "admin"),
    ("GET", "/api/v1/events/export.zip", "operator"), ("GET", "/api/v1/events/export.csv", "operator"),
    ("GET", "/api/v1/events/export/preview", "operator"), ("GET", "/api/v1/events", "viewer"),
    ("PUT", "/api/v1/profile", "admin"), ("POST", "/api/v1/system/runtime/benchmark", "admin"),
    ("POST", "/api/v1/something-new", "admin"),                      # unknown changes default to admin
])
def test_role_table(method, path, role):
    assert required_role(method, path) == role


# ------------------------------------------------------------------ sign-in flow (sign-in ON)
def test_first_run_setup_then_session(secured):
    app, client = secured
    st = client.get("/api/v1/auth/status").json()
    assert st["setup_required"] and st["auth_enabled"] and st["user"] is None
    assert client.get("/api/v1/cameras").json()["error"]["code"] == "SETUP_REQUIRED"
    far = client.post("/api/v1/auth/setup", json=ADMIN, headers={"X-Forwarded-For": "192.168.1.77"})
    assert far.status_code == 403 and far.json()["error"]["code"] == "SETUP_LOCAL_ONLY"          # only on this computer
    me = setup_admin(client).json()
    assert me["role"] == "admin" and me["name"] == "Alex Morgan"
    assert client.get("/api/v1/profile").json()["organization"] == "Acme Steel Works"
    assert client.post("/api/v1/auth/setup", json=ADMIN).status_code == 409
    assert client.get("/api/v1/cameras").status_code == 200
    stored = json.loads((Path(app.state.users.path)).read_text())[0]
    assert "correct horse" not in json.dumps(stored) and stored["password_hash"].startswith("pbkdf2_sha256$")
    client.post("/api/v1/auth/logout", json={})
    assert client.get("/api/v1/cameras").json()["error"]["code"] == "UNAUTHENTICATED"


def test_login_failures_are_generic_then_locked(secured):
    _, client = secured
    setup_admin(client)
    r = login(client, "nobody", "whatever-123")
    assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_CREDENTIALS"
    for _ in range(5):
        assert login(client, "admin", "wrong password!").status_code == 401
    locked = login(client, "admin", ADMIN["password"])                  # right password, but locked for now
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) > 0


def test_roles_are_enforced(secured):
    app, client = secured
    setup_admin(client)
    for u, role in (("vera", "viewer"), ("otto", "operator")):
        assert client.post("/api/v1/users", json={"username": u, "name": u.title(), "role": role, "password": "long enough 1"}).status_code == 201
    assert login(client, "vera", "long enough 1").status_code == 200
    assert client.get("/api/v1/cameras").status_code == 200
    r = client.post("/api/v1/cameras", json={"name": "Gate", "source_type": "file", "file": {"path": "x.mp4"}})
    assert r.status_code == 403 and r.json()["error"]["details"]["required_role"] == "admin"
    assert client.post("/api/v1/analytics/sessions", json={}).status_code == 403
    assert client.get("/api/v1/users").status_code == 403
    assert login(client, "otto", "long enough 1").status_code == 200
    assert client.post("/api/v1/analytics/sessions", json={"algorithm_id": "nope", "cameras": []}).status_code != 403
    assert client.patch("/api/v1/events/EVT-999999", json={"status": "acknowledged"}).status_code == 404       # allowed, not found
    assert client.delete("/api/v1/cameras/CAM-001").status_code == 403


def test_csrf_origin_and_bearer_clients(secured):
    _, client = secured
    setup_admin(client)
    evil = client.post("/api/v1/users", json={"username": "x1", "role": "viewer", "password": "long enough 1"},
                       headers={"Origin": "http://evil.example"})
    assert evil.status_code == 403 and evil.json()["error"]["code"] == "CSRF_ORIGIN"
    token = tokens.issue("access", "admin", "admin", 1)
    client.cookies.clear()
    assert client.get("/api/v1/cameras", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_refresh_rotation_and_revocation(secured):
    app, client = secured
    setup_admin(client)
    assert client.post("/api/v1/users", json={"username": "otto", "role": "operator", "password": "long enough 1"}).status_code == 201
    assert login(client, "otto", "long enough 1").status_code == 200
    client.cookies.delete("vms_access")
    assert client.post("/api/v1/auth/refresh").status_code == 200 and client.get("/api/v1/cameras").status_code == 200
    app.state.users.update("otto", enabled=False)                       # disabled → every session of otto ends
    assert client.get("/api/v1/cameras").status_code == 401
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_last_admin_cannot_be_removed(secured):
    app, client = secured
    setup_admin(client)
    assert client.patch("/api/v1/users/admin", json={"role": "viewer"}).json()["error"]["code"] == "LAST_ADMIN"
    assert client.delete("/api/v1/users/admin").json()["error"]["code"] == "LAST_ADMIN"
    weak = client.post("/api/v1/users", json={"username": "w", "role": "viewer", "password": "short"})
    assert weak.status_code == 422


def test_audit_trail_records_changes_without_secrets(secured):
    app, client = secured
    setup_admin(client)
    login(client, "admin", "wrong password!")
    login(client, "admin", ADMIN["password"])
    client.post("/api/v1/users", json={"username": "vera", "role": "viewer", "password": "long enough 1"})
    client.put("/api/v1/profile", json={"admin_name": "Alex", "organization": "Acme"})
    rows = client.get("/api/v1/audit").json()["items"]
    actions = [(r["action"], r["actor"], r["outcome"]) for r in rows]
    assert ("auth.setup", "admin", "ok") in actions and ("auth.login", "admin", "failed") in actions
    assert ("user.create", "admin", "ok") in actions and ("profile.update", "admin", "ok") in actions
    assert next(r for r in rows if r["action"] == "user.create")["target"] == "vera"
    log_text = Path(app.state.audit.path).read_text()
    assert "long enough" not in log_text and "correct horse" not in log_text
    assert client.get("/api/v1/audit/export.csv").text.startswith("time (UTC),actor,role,action")


def test_url_preview_is_not_audited(secured):
    """The editor previews the link on every (debounced) keystroke; a read-only normaliser must not flood the audit log."""
    app, client = secured
    setup_admin(client)
    before = len(client.get("/api/v1/audit").json()["items"])
    for typed in ("192.168.1.5", "192.168.1.5/live", "192.168.1.5/live?ch=1"):
        assert client.post("/api/v1/cameras/normalize-url", json={"uri": typed, "username": "admin", "password": "s3cret"}).status_code == 200
    assert len(client.get("/api/v1/audit").json()["items"]) == before
    assert "s3cret" not in Path(app.state.audit.path).read_text()


def test_mediamtx_playback_check(secured):
    app, client = secured
    setup_admin(client)
    stream = client.post("/api/v1/auth/stream-token").json()["token"]
    ask = lambda body: client.post("/api/v1/internal/mediamtx-auth", json=body).status_code  # noqa: E731
    assert ask({"ip": "127.0.0.1", "action": "publish", "path": "cam-001"}) == 200         # our own ffmpeg publishers
    assert ask({"ip": "192.168.1.50", "action": "read", "path": "cam-001"}) == 401          # another PC, no token
    assert ask({"ip": "192.168.1.50", "action": "read", "path": "cam-001", "token": stream}) == 200
    assert ask({"ip": "192.168.1.50", "action": "read", "path": "cam-001", "query": f"token={stream}"}) == 200
    assert ask({"ip": "192.168.1.50", "action": "publish", "path": "cam-001", "token": stream}) == 401   # never publish
    assert ask({"ip": "192.168.1.50", "action": "read", "token": "forged.jwt.value"}) == 401


def test_websocket_requires_sign_in(secured):
    app, client = secured
    setup_admin(client)
    with client.websocket_connect("/ws/v1") as ws:                     # session cookie → accepted
        ws.send_text(json.dumps({"type": "ping", "t": 1}))
        assert ws.receive_json()["type"] == "pong"
    client.cookies.clear()
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/v1") as ws:
            ws.receive_json()


def test_snapshot_rate_limit(secured):
    from app.security import access
    app, client = secured
    setup_admin(client)
    access.snapshot_limit._hits.clear()
    codes = [client.get("/api/v1/cameras/CAM-NONE/snapshot").status_code for _ in range(62)]
    assert codes.count(429) == 2 and 429 not in codes[:60]
    access.snapshot_limit._hits.clear()


def test_internal_credential_for_first_run_setup(secured):
    app, client = secured
    app.state.internal_token = "per-process-secret"
    try:
        assert client.get("/api/v1/cameras", headers={"x-visio-internal": "guess"}).status_code == 403
        r = client.get("/api/v1/cameras", headers={"x-visio-internal": "per-process-secret"})   # before any admin exists
        assert r.status_code == 200
        far = client.get("/api/v1/cameras", headers={"x-visio-internal": "per-process-secret", "X-Forwarded-For": "192.168.1.9"})
        assert far.status_code in (401, 403)                         # only from this computer
    finally:
        app.state.internal_token = None
