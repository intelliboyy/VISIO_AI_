"""End-to-end smoke test of the desktop backend (used by CI on the packaged Windows build; runnable on Linux).

usage: python tools/smoke_desktop.py -- <launcher command…>
  e.g. python tools/smoke_desktop.py -- dist/resources/backend/visio-backend.exe
       python tools/smoke_desktop.py -- python3 -m app.desktop
Starts the launcher with a fresh data folder, waits for `VISIO_READY <url>`, then checks: UI + notices are served,
the hardware/model choice finished and every algorithm loaded its models (self-test), the demo camera was added and
is online, a detection session really processes frames, and stopping the launcher leaves no MediaMTX/ffmpeg behind.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import httpx
import psutil


def fail(msg: str) -> None:
    print(f"SMOKE FAIL: {msg}", flush=True)
    raise SystemExit(1)


def wait(cond, timeout: float, what: str, every: float = 2.0):
    end = time.time() + timeout
    while time.time() < end:
        value = cond()
        if value:
            return value
        time.sleep(every)
    fail(f"timed out after {timeout:.0f} s waiting for {what}")


def main() -> None:
    cmd = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else fail("usage: smoke_desktop.py -- <command>")
    data = tempfile.mkdtemp(prefix="visio-smoke-")
    env = {**os.environ, "VMS_DATA_DIR": data}
    print("starting:", cmd, "data:", data, flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, bufsize=1)
    lines: list[str] = []
    url: list[str] = []

    def read() -> None:
        for line in proc.stdout:                          # type: ignore[union-attr]
            lines.append(line.rstrip())
            if line.startswith("VISIO_READY "):
                url.append(line.split(None, 1)[1].strip())
    threading.Thread(target=read, daemon=True).start()
    try:
        base = wait(lambda: url[0] if url else (fail("launcher exited:\n" + "\n".join(lines[-40:])) if proc.poll() is not None else None),
                    300, "VISIO_READY")
        print("ready at", base, flush=True)
        c = httpx.Client(base_url=base, timeout=30, limits=httpx.Limits(max_keepalive_connections=0))  # no idle-connection races

        st = c.get("/api/v1/auth/status").json()
        if st["setup_required"]:                                  # first start: create the administrator (allowed locally)
            r = c.post("/api/v1/auth/setup", json={"username": "smoke", "password": "smoke-test-" + os.urandom(6).hex(),
                                                   "name": "Smoke Test", "organization": "CI"})
            if r.status_code != 200:
                fail(f"admin setup {r.status_code}: {r.text[:300]}")
            print("signed in as the new administrator", flush=True)
        if c.get("/api/v1/cameras").status_code != 200:
            fail("API refused the signed-in administrator")
        if httpx.get(f"{base}/api/v1/cameras", timeout=10).status_code != 401:
            fail("the API answered without signing in")
        html = c.get("/").text
        if "Visio-IT VMS" not in html:
            fail("UI not served at /")
        if c.get("/legal/NOTICE.txt").status_code != 200 or c.get("/legal/THIRD_PARTY_NOTICES.txt").status_code != 200:
            fail("notices not served")

        rt = wait(lambda: (r := c.get("/api/v1/system/runtime").json())["state"] in ("ready", "error") and r, 900, "runtime choice", 5)
        print("runtime:", json.dumps({k: rt.get(k) for k in ("state", "model", "device", "ep", "latency_ms", "meets_target", "providers")}), flush=True)
        for r in rt.get("results", []):
            print("   bench:", r["device"], r["model"], r["median_ms"], "ms", "meets" if r["meets_target"] else "too slow", flush=True)
        for f in rt.get("fallbacks", []):
            print("   not used:", f["device"], "-", f["reason"], flush=True)
        if rt["state"] != "ready":
            fail(f"runtime selection failed: {rt.get('error')}")
        st = rt.get("self_test") or []
        for t in st:
            print(f"   self-test {t['algorithm']:28} {'ok' if t['ok'] else 'FAIL'} {t.get('models') or t.get('error')}", flush=True)
        if not st or not all(t["ok"] for t in st):
            fail("self-test: not every algorithm loaded its models")

        cams = wait(lambda: [x for x in c.get("/api/v1/cameras").json()["items"] if x["source_type"] == "file"], 60, "demo camera")
        cam = cams[0]
        wait(lambda: c.get(f"/api/v1/cameras/{cam['id']}").json()["status"] == "online", 60, "demo camera online")
        algos = {a["id"]: a for a in c.get("/api/v1/algorithms").json()}
        body = {"algorithm_id": "object_detection", "cameras": [{"camera_id": cam["id"], "config": algos["object_detection"]["defaults"],
                                                                  "target_fps": 2, "mode": "headless"}]}
        r = c.post("/api/v1/analytics/sessions", json=body)
        if r.status_code != 201:
            fail(f"session create {r.status_code}: {r.text[:300]}")
        sid = r.json()["id"]

        def processed():
            s = c.get(f"/api/v1/analytics/sessions/{sid}").json()
            cs = s["cameras"][0]
            return (cs.get("effective_fps") or 0) > 0 and s
        s = wait(processed, 120, "detection frames processed", 3)
        print("session:", s["status"], "camera fps", s["cameras"][0].get("effective_fps"), flush=True)
        c.post(f"/api/v1/analytics/sessions/{sid}/stop")
        inf = c.get("/api/v1/system/health").json()["inference"]
        print("inference:", json.dumps({k: inf.get(k) for k in ("ms_p50", "throughput_fps", "measured")}), flush=True)
    finally:
        children = []
        try:
            children = psutil.Process(proc.pid).children(recursive=True)
        except psutil.Error:
            pass
        t_stop = time.time()
        proc.terminate()
        try:
            proc.wait(20)
            print(f"launcher stopped in {time.time() - t_stop:.1f} s", flush=True)
        except subprocess.TimeoutExpired:
            print("launcher did not stop within 20 s: killed", flush=True)
            proc.kill()
        time.sleep(3)
        left = [p for p in children if p.is_running() and p.status() != psutil.STATUS_ZOMBIE]
        if left:
            print("left running after stop:", [(p.pid, p.name()) for p in left], flush=True)
            for p in left:
                p.kill()
            fail("child processes survived the launcher")
        print("--- launcher output (last lines) ---\n" + "\n".join(lines[-15:]), flush=True)
    print("SMOKE OK", flush=True)


if __name__ == "__main__":
    main()
