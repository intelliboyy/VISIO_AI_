"""CI (Windows): install the built MSI or setup.exe, start the real app, check it, and clean it up.

usage: python desktop/smoke_installed.py <path to Visio-IT VMS installer>
Checks: the installer runs without prompts; the app starts its local service, which comes up on free ports
with the UI and every algorithm's models loaded; ending ONLY the app window process (as Task Manager would) also
ends the service, MediaMTX and ffmpeg (parent watch + job object); the uninstaller runs.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import winreg
from pathlib import Path

import check_bundle
import httpx
import psutil

LOCAL = Path(os.environ["LOCALAPPDATA"])
DATA = LOCAL / "VisioIT Solutions" / "Visio-IT VMS"
OURS = ("visio-backend.exe", "mediamtx.exe", "ffmpeg.exe")


APP: list[subprocess.Popen] = []


def installed_dir() -> Path:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\VisioIT Solutions\Visio-IT VMS") as key:
        path, _ = winreg.QueryValueEx(key, "")
    if not path:
        raise RuntimeError("the installer did not register its per-user install location")
    return Path(path)


def msi_registration() -> tuple[Path, str]:
    uninstall_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    views = (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)
    roots = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
    for root in roots:
        for view in views:
            try:
                parent = winreg.OpenKey(root, uninstall_key, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with parent:
                for i in range(winreg.QueryInfoKey(parent)[0]):
                    try:
                        name = winreg.EnumKey(parent, i)
                        with winreg.OpenKey(parent, name) as key:
                            display, _ = winreg.QueryValueEx(key, "DisplayName")
                            if display != "Visio-IT VMS":
                                continue
                            try:
                                icon, _ = winreg.QueryValueEx(key, "DisplayIcon")
                                match_icon = re.match(r'^"([^"]+\.exe)"', icon, re.IGNORECASE)
                                exe = Path(match_icon.group(1) if match_icon else icon.split(",")[0].strip('"'))
                            except OSError:
                                location, _ = winreg.QueryValueEx(key, "InstallLocation")
                                exe = Path(location) / "visio-it-vms.exe"
                            match = re.search(r"\{[0-9A-Fa-f-]{36}\}", name)
                            if exe.is_file() and match:
                                return exe.parent, match.group(0)
                    except OSError:
                        continue
    raise RuntimeError("the MSI did not register its installed app and product code")


def fail(msg: str) -> None:
    print(f"INSTALLED SMOKE FAIL: {msg}", flush=True)
    if APP:
        print("app window process:", "running" if APP[0].poll() is None else f"EXITED with code {APP[0].returncode}", flush=True)
    print("our processes:", ours_running(), flush=True)
    for name in ("backend.log", "mediamtx.log"):
        log = DATA / "logs" / name
        if log.is_file():
            print(f"--- {name} (tail) ---\n" + "\n".join(log.read_text(errors="replace").splitlines()[-60:]), flush=True)
    raise SystemExit(1)


def ours_running() -> list[str]:
    out = []
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() in OURS:
            out.append(f"{p.info['name']}:{p.pid}")
    return out


def main() -> None:
    setup = Path(sys.argv[1])
    print("installing", setup, flush=True)
    msi = setup.suffix.lower() == ".msi"
    command = ["msiexec.exe", "/i", str(setup), "/qn", "/norestart"] if msi else [str(setup), "/S"]
    r = subprocess.run(command, timeout=600)
    if r.returncode not in (0, 3010):
        fail(f"installer exit code {r.returncode}")
    uninstall_code = None
    if msi:
        install, uninstall_code = msi_registration()
    else:
        install = installed_dir()
    exes = [p for p in install.glob("*.exe") if "uninstall" not in p.name.lower()]
    if len(exes) != 1:
        fail(f"expected the app exe in {install}, found {[p.name for p in install.glob('*')]}")
    print("installed:", exes[0], "| bundled service:", (install / "app" / "backend" / "visio-backend.exe").is_file(), flush=True)
    problems = check_bundle.check(install / "app")                # everything arrived with the installer
    if problems:
        fail("installed app is incomplete: " + "; ".join(problems))
    print("installed copy is complete (tools, models, runtime)", flush=True)
    lock = DATA / "runtime.lock"
    lock.unlink(missing_ok=True)

    app = subprocess.Popen([str(exes[0])])
    APP.append(app)
    ready_deadline = time.time() + 180
    started = time.monotonic()
    url = None
    while time.time() < ready_deadline and url is None:
        if app.poll() is not None:
            fail(f"app exited with {app.returncode}")
        try:
            url = json.loads(lock.read_text())["url"]
        except (OSError, ValueError, KeyError):
            time.sleep(3)
    if not url:
        fail("the app's local service did not become ready within 180 seconds")
    print(f"app service became responsive in {time.monotonic() - started:.1f} s", flush=True)
    print("service ready at", url, flush=True)
    c = httpx.Client(base_url=url, timeout=30, limits=httpx.Limits(max_keepalive_connections=0))  # no idle-connection races
    st = c.get("/api/v1/auth/status").json()
    if st["setup_required"]:                                      # first start: the administrator account
        r = c.post("/api/v1/auth/setup", json={"username": "smoke", "password": "smoke-test-" + os.urandom(6).hex(),
                                               "name": "Smoke Test", "organization": "CI"})
        if r.status_code != 200:
            fail(f"admin setup {r.status_code}: {r.text[:300]}")
    if httpx.get(f"{url}/api/v1/cameras", timeout=10).status_code != 401:
        fail("the API answered without signing in")
    if "Visio-IT VMS" not in c.get("/").text:
        fail("UI not served")
    rt = None
    runtime_deadline = time.time() + 900
    while time.time() < runtime_deadline:
        rt = c.get("/api/v1/system/runtime").json()
        if rt["state"] in ("ready", "error"):
            break
        time.sleep(5)
    print("runtime:", rt.get("state"), rt.get("model"), rt.get("device"), rt.get("latency_ms"), "ms", flush=True)
    st = rt.get("self_test") or []
    if rt.get("state") != "ready" or not st or not all(t["ok"] for t in st):
        fail(f"runtime/self-test not ok: {json.dumps(rt)[:1500]}")
    if not any(t.get("algorithm") == "ppe_safety" and t.get("ok") for t in st):
        fail("the PPE detector did not pass its startup self-test")
    cams = c.get("/api/v1/cameras").json()["items"]
    print("cameras:", [(x["id"], x["name"], x["status"]) for x in cams], flush=True)
    if not any(x["source_type"] == "file" for x in cams):
        fail("demo camera was not added on first run")
    print("running before kill:", ours_running(), flush=True)

    app.kill()                                            # only the window process, like ending it in Task Manager
    app.wait(30)
    deadline = time.time() + 30
    while time.time() < deadline and ours_running():
        time.sleep(1)
    left = ours_running()
    if left:
        fail(f"still running 30 s after the app was killed: {left}")
    print("service, MediaMTX and ffmpeg ended with the app", flush=True)

    if uninstall_code:
        result = subprocess.run(["msiexec.exe", "/x", uninstall_code, "/qn", "/norestart"], timeout=300)
        if result.returncode not in (0, 3010):
            fail(f"MSI uninstaller exit code {result.returncode}")
        time.sleep(5)
        print("uninstalled; data kept at", DATA, "exists:", DATA.exists(), flush=True)
    else:
        uninstaller = next(install.glob("uninstall*.exe"), None)
        if uninstaller:
            result = subprocess.run([str(uninstaller), "/S"], timeout=300)
            if result.returncode != 0:
                fail(f"uninstaller exit code {result.returncode}")
            time.sleep(5)
            print("uninstalled; data kept at", DATA, "exists:", DATA.exists(), flush=True)
    print("INSTALLED SMOKE OK", flush=True)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 — report with the app state and service logs
        import traceback
        traceback.print_exc()
        fail(f"{type(exc).__name__}: {exc}")
