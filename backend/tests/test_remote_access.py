"""Remote access: the restricted gateway, tunnel settings and process, and push notifications to the phone app."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
import time
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.remote import pairing, rendezvous
from app.remote.gateway import UNKNOWN_CLIENT, RemoteGateway, allowed, remote_address
from app.remote.push import PushDevices, PushNotifier
from app.remote.tunnel import RemoteAccess, RemoteSettingsError, _free_port, cloudflared_command, diagnose, validate_settings
from tests.test_security import ADMIN, fast_hashes, secured, setup_admin  # noqa: F401  (fixtures)

TOKEN = "eyJhIjoiYWNjb3VudCIsInQiOiJ0dW5uZWwiLCJzIjoic2VjcmV0In0" + "A" * 20
PHONE_TOKEN = "ExponentPushToken[abcdefghijklmnop]"
GOOD = {"enabled": True, "token": TOKEN, "public_url": "https://client1.example.com"}


def mobile_login(client, **headers) -> dict[str, str]:
    r = client.post("/api/v1/auth/mobile-login", json={"username": ADMIN["username"], "password": ADMIN["password"]},
                    headers=headers)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ------------------------------------------------------------------ gateway
@pytest.mark.parametrize("method, path", [
    ("GET", "/api/v1/auth/status"), ("POST", "/api/v1/auth/mobile-login"), ("GET", "/api/v1/cameras"),
    ("GET", "/api/v1/events"), ("GET", "/api/v1/events/stats"), ("GET", "/api/v1/events/EVT-000001/snapshot"),
    ("PATCH", "/api/v1/events/EVT-000001"), ("POST", "/api/v1/events"), ("POST", "/api/v1/push/devices/remove")])
def test_the_phone_app_routes_are_open(method: str, path: str) -> None:
    assert allowed(method, path)


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/v1/auth/setup"), ("POST", "/api/v1/auth/login"), ("GET", "/api/v1/users"), ("POST", "/api/v1/cameras"),
    ("GET", "/api/v1/cameras/CAM-001/snapshot"), ("DELETE", "/api/v1/events/EVT-000001"),
    ("GET", "/api/v1/events/export.csv"), ("POST", "/api/v1/internal/mediamtx-auth"),
    ("GET", "/api/v1/settings/remote-access"), ("PUT", "/api/v1/settings/remote-access"), ("GET", "/"),
    ("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/api/v1/events/EVT-000001/snapshot/../../users"),
    ("GET", "/api/v1/events\n"), ("POST", "/hooks/whatsapp")])
def test_everything_else_is_closed(method: str, path: str) -> None:
    assert not allowed(method, path)


def test_remote_callers_are_never_this_computer() -> None:
    assert remote_address("203.0.113.9") == "203.0.113.9" and remote_address("2001:db8::1") == "2001:db8::1"
    for spoof in ("127.0.0.1", "::1", "0.0.0.0", "localhost", "testclient", ""):
        assert remote_address(spoof) == UNKNOWN_CLIENT


def test_through_the_gateway(secured) -> None:
    app, local = secured
    spoof = {"X-Forwarded-For": "127.0.0.1", "CF-Connecting-IP": "127.0.0.1"}
    outside = TestClient(RemoteGateway(app))
    assert outside.get("/api/v1/auth/status", headers=spoof).json()["setup_allowed_here"] is False
    assert outside.post("/api/v1/auth/setup", json=ADMIN, headers=spoof).status_code == 404
    assert outside.get("/api/v1/cameras").json()["error"]["code"] == "SETUP_REQUIRED"
    setup_admin(local)
    assert outside.get("/api/v1/cameras").status_code == 401
    assert outside.get("/api/v1/cameras", headers={"x-visio-internal": "x"}).status_code == 401
    cookie = f"vms_access={local.cookies.get('vms_access')}"
    assert outside.get("/api/v1/cameras", headers={"Cookie": cookie}).status_code == 401          # Bearer only
    bearer = mobile_login(outside, **{"CF-Connecting-IP": "203.0.113.9"})
    assert outside.get("/api/v1/cameras", headers=bearer).status_code == 200
    assert outside.get("/api/v1/events", headers=bearer).status_code == 200
    assert outside.get("/api/v1/users", headers=bearer).status_code == 404
    assert any(row.get("ip") == "203.0.113.9" for row in local.get("/api/v1/audit").json()["items"])
    big = outside.post("/api/v1/events", headers={**bearer, "Content-Type": "application/octet-stream"},
                       content=b"x" * (13 * 1024 * 1024 + 1))
    assert big.status_code == 413
    app.state.auth_enabled = False
    try:
        assert outside.get("/api/v1/cameras").status_code == 503
    finally:
        app.state.auth_enabled = True


def test_gateway_rate_limits_each_address(secured) -> None:
    app, _ = secured
    outside = TestClient(RemoteGateway(app, per_minute=3))
    codes = [outside.get("/api/v1/auth/status", headers={"CF-Connecting-IP": "203.0.113.1"}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert outside.get("/api/v1/auth/status", headers={"CF-Connecting-IP": "203.0.113.2"}).status_code == 200


# ------------------------------------------------------------------ settings, tunnel
def test_settings_validation_keeps_and_encrypts_the_token(secured) -> None:
    new = validate_settings({**GOOD, "token": f"cloudflared.exe service install {TOKEN}", "public_url": "client1.example.com"}, None)
    assert new["token_enc"].startswith("enc:v1:") and TOKEN not in json.dumps(new)
    assert new["public_url"] == "https://client1.example.com"
    assert validate_settings({"enabled": False}, new)["token_enc"] == new["token_enc"]
    assert validate_settings({"enabled": False, "token": ""}, new)["token_enc"] == ""
    assert new["mode"] == "token" and validate_settings({"token": ""}, new)["mode"] == "auto"
    assert validate_settings({"enabled": True}, None) == {"enabled": True, "mode": "auto", "token_enc": "",
                                                          "public_url": "", "key_enc": ""}
    for body, field in (({"enabled": True, "mode": "token"}, "token"), ({"mode": "magic"}, "mode"), ({**GOOD, "token": "short"}, "token"),
                        ({**GOOD, "public_url": "http://client1.example.com"}, "public_url"),
                        ({**GOOD, "public_url": "https://client1.example.com/path"}, "public_url"),
                        ({**GOOD, "public_url": ""}, "public_url"), ({"enabled": "yes"}, "enabled")):
        with pytest.raises(RemoteSettingsError) as exc:
            validate_settings(body, None)
        assert field in exc.value.fields, body


def test_api_is_for_administrators_and_never_returns_the_token(secured) -> None:
    app, client = secured
    setup_admin(client)
    app.state.remote.executable = lambda: None                       # no cloudflared on this machine
    r = client.put("/api/v1/settings/remote-access", json=GOOD)
    assert r.status_code == 200 and r.json()["token_set"] and TOKEN not in r.text
    assert r.json()["state"] == "error" and "not installed" in r.json()["problem"]
    assert client.get("/api/v1/settings/remote-access").json()["local_service"].startswith("http://localhost:")
    assert client.post("/api/v1/users", json={"username": "viewer1", "name": "v", "role": "viewer",
                                              "password": "long enough 1"}).status_code == 201
    client.post("/api/v1/auth/login", json={"username": "viewer1", "password": "long enough 1"})
    assert client.get("/api/v1/settings/remote-access").status_code == 403
    assert client.post("/api/v1/push/devices", json={"token": PHONE_TOKEN, "device_name": "Pixel"}).status_code == 201
    assert client.post("/api/v1/push/devices", json={"token": "nope"}).status_code == 422
    assert client.post("/api/v1/push/devices/remove", json={"token": PHONE_TOKEN}).json() == {"removed": True}


def test_switching_on_serves_the_gateway_and_runs_cloudflared_with_the_token_in_its_environment(secured, tmp_path) -> None:
    app, client = secured
    setup_admin(client)
    seen, port = tmp_path / "token.txt", _free_port()
    fake = (f"import os, time, pathlib; pathlib.Path({str(seen)!r}).write_text(os.environ['TUNNEL_TOKEN']); "
            "time.sleep(600)")
    settings = {"remote_access": validate_settings(GOOD, None)}
    remote = RemoteAccess(app, lambda: settings, tmp_path / "cf.log", port=port, executable=lambda: sys.executable,
                          command=lambda exe, metrics, quick: [exe, "-c", fake])

    async def scenario() -> None:
        import asyncio
        await remote.apply()
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as outside:
                deadline = time.monotonic() + 10
                while not (seen.exists() and seen.read_text()) and time.monotonic() < deadline:
                    await asyncio.sleep(0.05)
                assert (await outside.get("/api/v1/auth/status")).status_code == 200
                assert (await outside.get("/api/v1/users")).status_code == 404
                assert (await remote.status())["state"] == "connecting"
            settings["remote_access"] = {**settings["remote_access"], "enabled": False}
            await remote.apply()
            assert (await remote.status())["state"] == "off"
            async with httpx.AsyncClient() as outside:
                with pytest.raises(httpx.ConnectError):
                    await outside.get(f"http://127.0.0.1:{port}/api/v1/auth/status")
        finally:
            await remote.stop()

    client.portal.call(scenario)
    assert seen.read_text() == TOKEN
    assert TOKEN not in " ".join(cloudflared_command("cloudflared", 1))


def test_a_busy_port_is_reported_not_fatal(secured, tmp_path) -> None:
    import socket
    app, client = secured
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        remote = RemoteAccess(app, lambda: {"remote_access": validate_settings(GOOD, None)}, tmp_path / "cf.log",
                              port=taken.getsockname()[1], executable=lambda: sys.executable)
        client.portal.call(remote.apply)
        status = client.portal.call(remote.status)
    assert status["state"] == "error" and "used by another program" in status["problem"]


@pytest.mark.parametrize("line, words", [
    ('failed to request quick Tunnel: Post "https://api.trycloudflare.com/tunnel": read: connection reset by peer', "blocking"),
    ("ERR Provided Tunnel token is not valid.", "refused the tunnel token"),
    ("ERR Unable to establish connection with Cloudflare edge error=\"dial udp: i/o timeout\"", "port 7844"),
])
def test_cloudflared_failures_are_explained(line: str, words: str) -> None:
    assert words in (diagnose(f"INF Starting tunnel\n{line}\n") or "")


def test_the_newest_cloudflared_failure_wins_and_unknown_logs_say_nothing() -> None:
    log = "ERR Provided Tunnel token is not valid.\nfailed to request quick Tunnel: reset\n"
    assert "blocking" in (diagnose(log) or "")
    assert diagnose("INF Registered tunnel connection\n") is None


def test_a_blocked_quick_tunnel_is_reported(secured, tmp_path) -> None:
    """cloudflared exits at once when it cannot reach Cloudflare: the status says why instead of "connecting"."""
    app, client = secured
    log = tmp_path / "cf.log"
    script = tmp_path / "fake_cloudflared.py"
    script.write_text("import sys; print('failed to request quick Tunnel: read: connection reset by peer'); sys.exit(1)")
    remote = RemoteAccess(app, lambda: {"remote_access": validate_settings({"enabled": True}, None)}, log, port=_free_port(),
                          executable=lambda: sys.executable, command=lambda exe, metrics, port: [exe, str(script)])

    async def scenario() -> dict:
        try:
            await remote.apply()
            for _ in range(300):                       # up to 30 s: the restart back-off is 1–2 s, slower under load
                status = await remote.status()
                if status["state"] == "error":
                    return status
                await asyncio.sleep(0.1)
            return status
        finally:
            await remote.stop()

    status = client.portal.call(scenario)
    assert status["state"] == "error" and "api.trycloudflare.com" in status["problem"]


# ------------------------------------------------------------------ push
class Expo:
    def __init__(self) -> None:
        self.sent: list[list[dict]] = []
        self.replies: list[object] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)
        reply = self.replies.pop(0) if self.replies else None
        if isinstance(reply, Exception):
            raise reply
        self.sent.append(messages)
        return reply or httpx.Response(200, json={"data": [{"status": "ok"} for _ in messages]})


def notifier(tmp_path, clock):
    users = {"owner": SimpleNamespace(username="owner", role="admin", enabled=True, token_version=1, department=None),
             "guard": SimpleNamespace(username="guard", role="viewer", enabled=True, token_version=1, department="d1")}
    depts = {"d1": {"event_types": ["fire_detected"], "severity_floor": None}}
    expo = Expo()
    push = PushNotifier(PushDevices(tmp_path / "push.json"), users=lambda: users, departments=lambda: depts,
                        camera_name=lambda cid: "Main Gate", transport=httpx.MockTransport(expo.handler), clock=lambda: clock[0])
    push.devices.add(PHONE_TOKEN, "owner", 1, "Pixel", 1.0)
    push.devices.add("ExponentPushToken[guardguardguard]", "guard", 1, "Redmi", 2.0)
    return push, expo, users


def event(kind="camera_offline", severity="high", cid="CAM-001"):
    return {"id": "EVT-000001", "type": kind, "severity": severity, "camera_id": cid, "local_date": "2026-11-25",
            "local_time": "23:42:00", "snapshot_url": "/api/v1/events/EVT-000001/snapshot"}


def test_push_goes_to_the_users_who_may_see_the_event(tmp_path) -> None:
    clock = [1000.0]
    push, expo, users = notifier(tmp_path, clock)
    push.process(event())
    (message,) = expo.sent[0]
    assert message["to"] == PHONE_TOKEN and message["title"] == "Camera offline: Main Gate"
    assert message["body"] == "2026-11-25 23:42:00" and "snapshot" not in json.dumps(message)
    push.process(event())                                                     # cooldown per camera and type
    assert len(expo.sent) == 1
    push.process(event("fire_detected", "critical"))
    assert len(expo.sent[1]) == 2
    users["owner"].token_version = 2                                          # signed out everywhere
    clock[0] += 301
    push.process(event("fire_detected", "critical"))
    assert [m["to"] for m in expo.sent[2]] == ["ExponentPushToken[guardguardguard]"]


def test_push_filters_retries_and_forgets_removed_apps(tmp_path) -> None:
    clock = [1000.0]
    push, expo, _ = notifier(tmp_path, clock)
    assert PushNotifier.wanted(event()) and PushNotifier.wanted(event("camera_online", "info"))
    assert not PushNotifier.wanted(event("count_increment", "critical")) and not PushNotifier.wanted(event("talking", "low"))
    expo.replies = [httpx.ConnectError("offline"), httpx.Response(503)]
    push.process(event())
    push.run_due()
    assert expo.sent == []
    clock[0] += 11
    push.run_due()                                                            # 503: kept again
    clock[0] += 31
    expo.replies = [httpx.Response(200, json={"data": [{"status": "error", "details": {"error": "DeviceNotRegistered"}}]})]
    push.run_due()
    assert [t for t, _ in push.devices.all()] == ["ExponentPushToken[guardguardguard]"]
    assert [t for t, _ in PushDevices(tmp_path / "push.json").all()] == ["ExponentPushToken[guardguardguard]"]


def test_a_user_keeps_at_most_ten_phones(tmp_path) -> None:
    devices = PushDevices(tmp_path / "push.json")
    for i in range(13):
        devices.add(f"ExponentPushToken[device{i:010d}]", "owner", 1, "phone", float(i))
    assert len(devices.all()) == 10 and not devices.remove("ExponentPushToken[device0000000012]", "someone-else")


# ------------------------------------------------------------------ automatic setup: quick tunnel, pairing, new address
FAKE_QUICK = """
import http.server, json, os, sys
assert "TUNNEL_TOKEN" not in os.environ
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"hostname": "quiet-river-test.trycloudflare.com"}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


def test_pairing_switches_everything_on_by_itself(secured, tmp_path, monkeypatch) -> None:
    app, client = secured
    setup_admin(client)
    published: list[tuple[bytes, str]] = []

    async def publish(key: bytes, url: str, now: float) -> bool:
        published.append((key, url))
        return True

    remote = app.state.remote
    remote.port, remote.publish, remote.watch_fast_s = _free_port(), publish, 0.05
    remote.executable = lambda: sys.executable
    remote.command = lambda exe, metrics, quick: [exe, "-c", FAKE_QUICK, str(metrics)]
    monkeypatch.delenv("TUNNEL_TOKEN", raising=False)
    assert client.get("/api/v1/remote/pairing").json()["state"] == "off"          # nothing exposed until asked for
    deadline = time.monotonic() + 15
    code = client.post("/api/v1/remote/pairing").json()
    while not code["ready"] and time.monotonic() < deadline:
        time.sleep(0.1)
        code = client.post("/api/v1/remote/pairing").json()
    assert code["ready"] and code["url"] == "https://quiet-river-test.trycloudflare.com"
    data = json.loads(base64.urlsafe_b64decode(code["code"].removeprefix(pairing.PREFIX)))
    key = base64.urlsafe_b64decode(data["k"])
    assert data["u"] == code["url"] and len(key) == 32 and "password" not in json.dumps(data)
    image = cv2.imdecode(np.frombuffer(base64.b64decode(code["qr"].split(",", 1)[1]), np.uint8), cv2.IMREAD_GRAYSCALE)
    assert cv2.QRCodeDetector().detectAndDecode(image)[0] == code["code"]
    while not published and time.monotonic() < deadline:
        time.sleep(0.05)
    assert published[0] == (key, code["url"])
    saved = client.get("/api/v1/settings/remote-access")
    assert saved.json()["enabled"] and saved.json()["mode"] == "auto" and saved.json()["current_url"] == code["url"]
    assert data["k"] not in saved.text
    stored = app.state.metrics.settings.load()["remote_access"]
    assert stored["key_enc"].startswith("enc:v1:") and data["k"] not in json.dumps(stored)
    again = client.post("/api/v1/remote/pairing").json()
    assert again["code"] == code["code"]                                          # phones already paired keep working
    off = client.put("/api/v1/settings/remote-access", json={"enabled": False}).json()
    assert off["state"] == "off" and off["current_url"] == ""


def test_a_quick_tunnel_command_needs_no_token() -> None:
    assert cloudflared_command("cf", 1, 8766)[-2:] == ["--url", "http://127.0.0.1:8766"]
    assert cloudflared_command("cf", 1)[-1] == "run"


def test_published_address_is_secret_and_cannot_be_forged() -> None:
    key = bytes(range(32))
    message = rendezvous.seal(key, "https://a-b.trycloudflare.com", 1_800_000_000)
    assert "trycloudflare" not in message and "trycloudflare" not in rendezvous.topic(key)
    assert rendezvous.open_message(key, message) == {"url": "https://a-b.trycloudflare.com", "ts": 1_800_000_000}
    for wrong_key, forged in ((bytes(32), message), (key, message[:-4] + ("AAA=" if not message.endswith("AAA=") else "BBB="))):
        with pytest.raises(Exception):
            rendezvous.open_message(wrong_key, forged)
    assert rendezvous.topic(key) == "vms" + hashlib.sha256(b"topic" + key).hexdigest()[:32]


def test_publishing_posts_to_the_topic_and_reports_failure(monkeypatch) -> None:
    monkeypatch.delenv("VMS_NTFY_URL", raising=False)
    key, seen = bytes(32), []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.content.decode()))
        return httpx.Response(200 if len(seen) == 1 else 429)

    async def scenario() -> tuple[bool, bool]:
        transport = httpx.MockTransport(handler)
        return (await rendezvous.publish(key, "https://x.trycloudflare.com", 5, transport),
                await rendezvous.publish(key, "https://x.trycloudflare.com", 6, transport))

    import asyncio
    assert asyncio.run(scenario()) == (True, False)
    assert seen[0][0] == f"https://ntfy.sh/{rendezvous.topic(key)}"
    assert rendezvous.open_message(key, seen[0][1])["url"] == "https://x.trycloudflare.com"


def test_cameras_seen_from_outside_carry_no_network_details(secured) -> None:
    app, local = secured
    setup_admin(local)
    assert local.post("/api/v1/cameras", json={"name": "Gate", "source_type": "rtsp",
                                              "source_uri": "rtsp://admin:pw@192.168.1.64:554/s1"}).status_code == 201
    app.state.cameras.cameras["CAM-001"].status_reason = "no answer from rtsp://192.168.1.64:554/s1 (192.168.1.64)"
    assert "192.168.1.64" in local.get("/api/v1/cameras").text
    outside = TestClient(RemoteGateway(app))
    r = outside.get("/api/v1/cameras", headers=mobile_login(outside))
    assert r.status_code == 200 and r.json()["items"][0]["name"] == "Gate" and r.json()["items"][0]["status"]
    for secret in ("192.168", "rtsp://", "source_uri", "554"):
        assert secret not in r.text
