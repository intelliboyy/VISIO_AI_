"""Live check of the phone app's path: a real Cloudflare quick tunnel and the real ntfy.sh (used by CI on the packaged
Windows build; runnable anywhere with cloudflared on PATH).

usage: python tools/smoke_remote.py -- <launcher command…>
Starts a throwaway installation (fresh data folder, random password), presses "Connect a phone", then does through the
public address what the phone app does: reads the pairing code, finds the address on ntfy.sh, signs in, lists cameras,
opens a camera-offline event with its picture and acknowledges it; checks that nothing else is reachable and that
switching remote access off closes the door. The pairing code and password are never printed.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.remote import pairing, rendezvous  # noqa: E402


def fail(msg: str) -> None:
    print(f"REMOTE SMOKE FAIL: {msg}", flush=True)
    raise SystemExit(1)


def wait(cond, timeout: float, what: str, every: float = 2.0):
    end = time.time() + timeout
    last = ""
    while time.time() < end:
        try:
            value = cond()
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            value, last = None, type(exc).__name__
        if value:
            return value
        time.sleep(every)
    fail(f"timed out after {timeout:.0f} s waiting for {what} {last}")


def announced(key: bytes) -> str | None:
    response = httpx.get(f"{rendezvous.NTFY_URL}/{rendezvous.topic(key)}/json?poll=1&since=all", timeout=20)
    found = []
    for line in response.text.splitlines():
        row = json.loads(line)
        if row.get("event") == "message":
            found.append(rendezvous.open_message(key, row["message"]))
    return max(found, key=lambda m: m["ts"])["url"] if found else None


def main() -> None:
    cmd = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else fail("usage: smoke_remote.py -- <command>")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        gateway_port = s.getsockname()[1]
    data = tempfile.mkdtemp(prefix="visio-remote-")
    env = {**os.environ, "VMS_DATA_DIR": data, "VMS_REMOTE_PORT": str(gateway_port), "VMS_CAMERA_OFFLINE_ALERT_S": "5",
           "VMS_AUTOSELECT": "off", "VMS_WHATSAPP_ENV": "off"}
    env.pop("VMS_NTFY_URL", None)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, bufsize=1)
    ready: list[str] = []

    def read() -> None:
        for line in proc.stdout:                          # type: ignore[union-attr]
            if line.startswith("VISIO_READY "):
                ready.append(line.split(None, 1)[1].strip())
    threading.Thread(target=read, daemon=True).start()
    try:
        base = wait(lambda: ready[0] if ready else None, 300, "the local service")
        local = httpx.Client(base_url=base, timeout=30, limits=httpx.Limits(max_keepalive_connections=0))
        creds = {"username": "smoke", "password": "smoke-" + secrets.token_urlsafe(18)}
        if local.post("/api/v1/auth/setup", json={**creds, "name": "Smoke Test", "organization": "CI"}).status_code != 200:
            fail("administrator setup")
        if local.get("/api/v1/remote/pairing").json()["state"] != "off":
            fail("remote access was on before anyone asked")
        local.post("/api/v1/remote/pairing").raise_for_status()
        code = wait(lambda: (r := local.get("/api/v1/remote/pairing").json())["ready"] and r, 180, "the quick tunnel", 3)
        payload = json.loads(base64.urlsafe_b64decode(code["code"].removeprefix(pairing.PREFIX)))
        url, key = payload["u"], base64.urlsafe_b64decode(payload["k"])
        if not url.startswith("https://") or not url.endswith(".trycloudflare.com"):
            fail("unexpected tunnel address")
        print("tunnel connected", flush=True)
        wait(lambda: announced(key) == url, 90, "the address on ntfy.sh", 5)
        print("address found on ntfy.sh and decrypted", flush=True)

        phone = httpx.Client(base_url=url, timeout=30)
        status = wait(lambda: (r := phone.get("/api/v1/auth/status")).status_code == 200 and r.json(), 120,
                      "the public address", 4)
        if status["setup_allowed_here"]:
            fail("a caller from the internet counts as this computer")
        for path, want in (("/api/v1/users", 404), ("/", 404), ("/api/v1/cameras", 401)):
            got = phone.get(path).status_code
            if got != want:
                fail(f"from outside {path} answered {got}, expected {want}")
        login = phone.post("/api/v1/auth/mobile-login", json=creds)
        if login.status_code != 200:
            fail(f"sign-in through the tunnel: {login.status_code}")
        bearer = {"Authorization": f"Bearer {login.json()['access_token']}"}
        cameras = phone.get("/api/v1/cameras", headers=bearer)
        if cameras.status_code != 200 or "source_uri" in cameras.text:
            fail("camera list from outside is missing or carries addresses")
        print("signed in from outside; cameras:", len(cameras.json()["items"]), flush=True)
        local.post("/api/v1/cameras", json={"name": "Unplugged camera", "source_type": "rtsp",
                                            "source_uri": "rtsp://127.0.0.1:9/none"}).raise_for_status()
        event = wait(lambda: next((e for e in phone.get("/api/v1/events", headers=bearer).json()["items"]
                                   if e["type"] == "camera_offline"), None), 90, "the camera-offline event", 3)
        picture = phone.get(event["snapshot_url"], headers=bearer)
        if picture.status_code != 200 or not picture.content.startswith(b"\xff\xd8"):
            fail("event picture through the tunnel")
        ack = phone.patch(f"/api/v1/events/{event['id']}", headers=bearer, json={"status": "acknowledged"})
        if ack.status_code != 200 or ack.json()["status"] != "acknowledged":
            fail("acknowledge through the tunnel")
        print(f"camera-offline event, picture ({len(picture.content)} bytes) and acknowledge work from outside", flush=True)
        if local.put("/api/v1/settings/remote-access", json={"enabled": False}).json()["state"] != "off":
            fail("remote access did not switch off")
        wait(lambda: _closed(phone), 60, "the public address to stop answering", 3)
        print("switched off: the public address no longer reaches the app", flush=True)
    finally:
        children = []
        try:
            children = psutil.Process(proc.pid).children(recursive=True)
        except psutil.Error:
            pass
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
        time.sleep(3)
        left = [p for p in children if p.is_running() and p.status() != psutil.STATUS_ZOMBIE]
        for p in left:
            p.kill()
        if left:
            print("left running after stop:", [p.name() for p in left], flush=True)
    print("REMOTE SMOKE OK", flush=True)


def _closed(phone: httpx.Client) -> bool:
    try:
        return phone.get("/api/v1/auth/status").status_code != 200
    except httpx.HTTPError:
        return True


if __name__ == "__main__":
    main()
