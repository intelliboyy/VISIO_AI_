"""Visio-IT VMS desktop launcher: starts the whole stack on one PC with nothing to configure.

Used by the Windows app (Tauri starts the packaged `visio-backend.exe`, which runs `desktop_main.py` → `main()`), and
runnable on Linux for testing (`python3 -m app.desktop`). What the person running the app never has to deal with:
* ports — the API, MediaMTX RTSP / WebRTC / API and the WebRTC ICE port are picked free at every start (preferred
  numbers first), MediaMTX gets a generated config, and the UI is served by the backend itself (same origin);
* network prompts — every listener is bound to 127.0.0.1 (no Windows firewall dialog, nothing reachable from the LAN);
* tools and models — ffmpeg/ffprobe/MediaMTX/models/UI come from the install folder (PATH and env set here);
* data — `%LOCALAPPDATA%\\VisioIT Solutions\\Visio-IT VMS` (Windows; never the install folder) or `~/.local/share/visio-it-vms`; logs in `<data>/logs`;
* a crashed MediaMTX — restarted by a watchdog; leftover processes — on Windows the backend puts itself in a
  kill-on-close job object (MediaMTX and every ffmpeg die with it) and exits when the app window process is gone;
* a second start — Tauri focuses the existing window; a per-data-directory lock prevents a duplicate backend;
* an empty app — the first start adds a demo camera (bundled clip) and the built-in webcam when one is found.
Prints `VISIO_READY <url>` on stdout when the UI can be opened (the Tauri shell waits for that line).
"""
from __future__ import annotations

import argparse
import errno
import json
import logging
import os
import random
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO, Callable

def _edition() -> str:
    from . import _edition as e
    return "demo" if (e.EDITION == "demo" or os.environ.get("VMS_EDITION") == "demo") else "standard"


APP_NAME = "Visio-IT VMS Demo" if _edition() == "demo" else "Visio-IT VMS"
PREFERRED = {"api": 8765, "rtsp": 8554, "webrtc": 8889, "mtx_api": 9997, "ice": 8189, "playback": 9996}
RESTART_BACKOFF_S = (1, 2, 5, 10, 30)
READY_TIMEOUT_S = 15 * 60          # first start on a slow PC (antivirus scanning ~1 GB of new files) can take minutes
log = logging.getLogger("visio.desktop")


# ------------------------------------------------------------------ locations
def resource_dir() -> Path:
    """Install folder: bin/ (mediamtx, ffmpeg, ffprobe), models/, media/, ui/, legal/, mediamtx.yml, backend/ (this exe)."""
    if os.environ.get("VMS_RESOURCES"):
        return Path(os.environ["VMS_RESOURCES"])
    if getattr(sys, "frozen", False):                                # <res>/backend/visio-backend.exe
        return Path(sys.executable).absolute().parent.parent         # not resolve(): keep links/junctions as installed
    return Path(__file__).resolve().parents[1]                     # source checkout: backend/


def data_dir() -> Path:
    if os.environ.get("VMS_DATA_DIR"):
        return Path(os.environ["VMS_DATA_DIR"])
    if sys.platform == "win32":
        # NOT the install folder (%LOCALAPPDATA%\\Visio-IT VMS): updates/uninstall must never touch the data
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "VisioIT Solutions" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "visio-it-vms"


# ------------------------------------------------------------------ ports
def port_free(port: int) -> bool:
    """Free for TCP and UDP on 127.0.0.1 (the ICE port uses both)."""
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        with socket.socket(socket.AF_INET, kind) as s:
            if kind == socket.SOCK_STREAM and sys.platform != "win32":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                return False
    return True


def pick_ports(preferred: dict[str, int] = PREFERRED, is_free=port_free) -> dict[str, int]:
    """Preferred port when free, else a free one from the OS; all distinct."""
    chosen: dict[str, int] = {}
    for name, want in preferred.items():
        port = want
        if port in chosen.values() or not is_free(port):
            for _ in range(50):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                if port not in chosen.values() and is_free(port):
                    break
            else:
                raise RuntimeError(f"no free port for {name}")
        chosen[name] = port
    return chosen


# ------------------------------------------------------------------ MediaMTX
_LISTENERS = {                                    # key → value template; every listener on 127.0.0.1
    "apiAddress": "127.0.0.1:{mtx_api}",
    "rtspAddress": "127.0.0.1:{rtsp}",
    "webrtcAddress": "127.0.0.1:{webrtc}",
    "webrtcLocalUDPAddress": "127.0.0.1:{ice}",
    "webrtcLocalTCPAddress": "127.0.0.1:{ice}",
    "webrtcIPsFromInterfaces": "false",
    "logLevel": "warn",                                                            # mediamtx.log only grows on problems
    "playbackAddress": "127.0.0.1:{playback}",                                    # evidence clips
    "authHTTPAddress": "http://127.0.0.1:{api}/api/v1/internal/mediamtx-auth",   # stream checks → this backend
}


def mediamtx_config(template: str, ports: dict[str, int]) -> str:
    """The repo's mediamtx.yml with every listener moved to 127.0.0.1 and the chosen ports; the browser (same PC) is
    offered only the 127.0.0.1 ICE candidate."""
    out = template
    for key, value in _LISTENERS.items():
        out, n = re.subn(rf"(?m)^{key}:[^\n]*", f"{key}: {value.format(**ports)}", out)   # whole line (drops comments)
        if n != 1:
            raise ValueError(f"mediamtx.yml: expected exactly one '{key}:' line, found {n}")
    out, n = re.subn(r"(?m)^webrtcAdditionalHosts:[^\n]*\n?", "", out)
    return out.replace("webrtcIPsFromInterfaces: false", "webrtcIPsFromInterfaces: false\nwebrtcAdditionalHosts: [127.0.0.1]", 1)


def static_cache_control(path: str, status_code: int = 200) -> str | None:
    if status_code >= 400:
        if path.startswith("/_next/static/") or path.endswith(("/", ".html", ".txt")):
            return "no-store"
        return None
    if path.startswith("/_next/static/"):
        return "public, max-age=31536000, immutable"
    if path == "/" or path.endswith(("/", ".html", ".txt")):
        return "no-cache, must-revalidate"
    return None


class Supervised:
    """Run a process for months: restart it when it exits (back-off with jitter, monotonic clock), kill and restart it
    when it HANGS (`health` keeps failing for `unhealthy_after_s`), keep its log bounded (rotating, 5 MB x 2), and
    leave no file descriptors, threads or zombie children behind across restarts. stop() ends it for good."""

    LOG_BYTES, LOG_BACKUPS = 5 * 1024 * 1024, 2

    def __init__(self, name: str, argv: list[str], log_path: Path, env: dict[str, str] | None = None,
                 health: "Callable[[], bool] | None" = None, unhealthy_after_s: float = 30.0, health_every_s: float = 5.0,
                 start_grace_s: float = 20.0) -> None:
        self.name, self.argv, self.log_path, self.env = name, argv, log_path, env
        self.health, self.unhealthy_after_s, self.health_every_s, self.start_grace_s = health, unhealthy_after_s, health_every_s, start_grace_s
        self.proc: subprocess.Popen[bytes] | None = None
        self.restarts = 0
        self.hang_kills = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"supervise-{name}", daemon=True)
        self._log = logging.getLogger(f"vms.proc.{name}.{id(self)}")        # file-only logger with size-capped rotation
        self._log.propagate, self._log.level = False, logging.INFO

    def start(self) -> "Supervised":
        from logging.handlers import RotatingFileHandler
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(self.log_path, maxBytes=self.LOG_BYTES, backupCount=self.LOG_BACKUPS, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        self._log.addHandler(handler)
        self._thread.start()
        return self

    def _pump(self, proc: "subprocess.Popen[bytes]") -> None:
        """Child output → rotating log (the child never blocks on a full pipe, the log never outgrows its cap)."""
        assert proc.stdout
        for raw in iter(proc.stdout.readline, b""):
            self._log.info(raw.decode("utf-8", "replace").rstrip())
        proc.stdout.close()

    def _watchdog(self, proc: "subprocess.Popen[bytes]") -> None:
        started = time.monotonic()
        bad_since: float | None = None
        while proc.poll() is None and not self._stop.wait(self.health_every_s):
            if time.monotonic() - started < self.start_grace_s:
                continue
            try:
                ok = bool(self.health and self.health())
            except Exception:  # noqa: BLE001  a crashing probe counts as unhealthy
                ok = False
            bad_since = None if ok else (bad_since or time.monotonic())
            if bad_since is not None and time.monotonic() - bad_since >= self.unhealthy_after_s:
                log.warning("%s is running but not answering for %.0f s; killing it to restart", self.name, self.unhealthy_after_s)
                self.hang_kills += 1
                proc.kill()
                return

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.proc = proc = subprocess.Popen(self.argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.env,
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                                    preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None)
            except OSError:
                log.exception("%s could not start: %s", self.name, self.argv[0])
                self.proc = None
                if time.monotonic() - started > 60:
                    self.restarts = 0
                backoff = RESTART_BACKOFF_S[min(self.restarts, len(RESTART_BACKOFF_S) - 1)] * (0.8 + 0.4 * random.random())
                self.restarts += 1
                self._stop.wait(backoff)
                continue
            pump = threading.Thread(target=self._pump, args=(proc,), name=f"pump-{self.name}", daemon=True)
            pump.start()
            if self.health:
                threading.Thread(target=self._watchdog, args=(proc,), name=f"watch-{self.name}", daemon=True).start()
            code = proc.wait()                                   # reaps the child: no zombies
            pump.join(5)
            if self._stop.is_set():
                return
            if time.monotonic() - started > 60:
                self.restarts = 0                          # ran fine for a while: start again at the short delay
            backoff = RESTART_BACKOFF_S[min(self.restarts, len(RESTART_BACKOFF_S) - 1)] * (0.8 + 0.4 * random.random())
            self.restarts += 1
            log.warning("%s exited with %s; restarting in %.1fs", self.name, code, backoff)
            self._stop.wait(backoff)

    def stop(self) -> None:
        self._stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for handler in list(self._log.handlers):
            handler.close()
            self._log.removeHandler(handler)


# ------------------------------------------------------------------ process lifetime
def _die_with_parent() -> None:
    """Linux (in the child before exec): SIGTERM when the launcher dies, even by SIGKILL (Windows: job object)."""
    import ctypes
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, 15)            # PR_SET_PDEATHSIG, SIGTERM


def kill_children_with_me() -> bool:
    """Windows: put this process in a job object with KILL_ON_JOB_CLOSE — MediaMTX, ffmpeg and every other child die
    when the backend ends, however it ends. False elsewhere / on failure."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL                 # 64-bit handles: declare every argument

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
        job = k32.CreateJobObjectW(None, None)
        info = EXTENDED()
        info.Basic.LimitFlags = 0x2000                    # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))    # JobObjectExtendedLimitInformation
        ok = ok and k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())
        globals()["_JOB_HANDLE"] = job                    # keep the handle open for the life of the process
        return bool(ok)
    except Exception:  # noqa: BLE001
        log.exception("job object setup failed")
        return False


def exit_with_parent(parent_pid: int, server: Any, poll_s: float = 2.0) -> None:
    """Request a graceful server shutdown when its Tauri parent exits."""
    import psutil

    try:
        parent_created = psutil.Process(parent_pid).create_time()
    except psutil.Error:
        server.should_exit = True
        return

    def watch() -> None:
        while True:
            try:
                parent = psutil.Process(parent_pid)
                if not parent.is_running() or abs(parent.create_time() - parent_created) > 0.01:
                    break
            except psutil.Error:
                break
            time.sleep(poll_s)
        log.warning("parent %s is gone; requesting shutdown", parent_pid)
        server.should_exit = True

    t = threading.Thread(target=watch, name="parent-watch", daemon=True)
    t.start()


# ------------------------------------------------------------------ single instance
def try_instance_lock(data: Path) -> BinaryIO | None:
    """Acquire the per-data-directory process lock, or return None if another launcher owns it."""
    data.mkdir(parents=True, exist_ok=True)
    handle = open(data / "instance.lock", "a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return None
        raise
    return handle


def running_instance(data: Path) -> str | None:
    """URL of an already running backend for this data folder, else None."""
    import httpx
    import psutil

    try:
        info = json.loads((data / "runtime.lock").read_text(encoding="utf-8"))
        pid = int(info["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        process = psutil.Process(pid)
        if not process.is_running():
            return None
        created = info.get("process_created_at")
        if created is not None and abs(process.create_time() - float(created)) > 0.01:
            return None
        if httpx.get(f"{info['url']}/api/v1/auth/status", timeout=2).status_code == 200:
            return str(info["url"])
    except (psutil.Error, httpx.HTTPError, KeyError, TypeError, ValueError):
        return None
    return None


def _write_runtime_lock(data: Path, url: str, ports: dict[str, int]) -> None:
    import psutil
    info = {"pid": os.getpid(), "process_created_at": psutil.Process().create_time(), "url": url, "ports": ports}
    tmp = data / f"runtime.lock.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(info), encoding="utf-8")
    os.replace(tmp, data / "runtime.lock")


def _remove_runtime_lock(data: Path) -> None:
    try:
        path = data / "runtime.lock"
        info = json.loads(path.read_text(encoding="utf-8"))
        if int(info.get("pid", -1)) == os.getpid():
            path.unlink()
    except (OSError, ValueError, TypeError):
        pass


def wait_ready(url: str, server: Any, timeout: float = READY_TIMEOUT_S) -> str | None:
    """Wait for both the API and exported UI; return a diagnostic instead of announcing a dead page."""
    import httpx

    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=2) as client:
        while time.monotonic() < deadline and not server.should_exit:
            try:
                api = client.get(f"{url}/api/v1/auth/status")
                if api.status_code == 200:
                    ui = client.get(f"{url}/")
                    content_type = ui.headers.get("content-type", "").lower()
                    if ui.status_code != 200 or "text/html" not in content_type:
                        return f"UI not served (GET / -> {ui.status_code}, {content_type or 'unknown content type'}); check VMS_UI_DIR"
                    return None
            except httpx.HTTPError:
                pass
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
    if server.should_exit:
        return "backend stopped before becoming ready"
    return f"backend did not become ready within {timeout:.0f} seconds"


def validate_desktop_resources(res: Path, env: dict[str, str]) -> None:
    ui_dir = Path(env.get("VMS_UI_DIR", res / "ui"))
    executable = "mediamtx.exe" if sys.platform == "win32" else "mediamtx"
    required = (res / "mediamtx.yml", res / "bin" / executable, ui_dir / "index.html")
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError("required desktop resource(s) missing: " + ", ".join(missing))


def watch_stdin_shutdown(server: Any) -> None:
    """Tauri sends this before exiting so the API and MediaMTX can shut down cleanly."""
    try:
        for line in sys.stdin:
            if line.strip() == "SHUTDOWN":
                log.info("shutdown requested by desktop shell")
                server.should_exit = True
                return
    except OSError:
        pass
    server.should_exit = True


# ------------------------------------------------------------------ first run
DEMO_CLIPS = ("vtest.avi", "demo.mp4")


def seed_first_run(api: str, data: Path, media: Path, internal_token: str = "") -> list[str]:
    """First start only: a demo camera (bundled clip, loops) and the built-in webcam when one is found. Runs before
    anyone has signed in, with this process's internal credential (accepted from loopback only, audited as "system")."""
    marker = data / ".first-run-done"
    if marker.exists():
        return []
    import httpx

    from app.security.access import INTERNAL_HEADER
    added: list[str] = []
    with httpx.Client(headers={INTERNAL_HEADER: internal_token} if internal_token else {}) as client:
        existing_response = client.get(f"{api}/api/v1/cameras", timeout=10)
        existing_response.raise_for_status()
        existing = existing_response.json()
        if (existing.get("items") if isinstance(existing, dict) else existing):
            marker.write_text(json.dumps({"added": [], "at": time.time()}), encoding="utf-8")
            return added

        clip = next((c for c in DEMO_CLIPS if (media / c).is_file()), None)
        if not clip:
            log.error("first-run demo camera was not created: no bundled sample clip in %s", media)
            return added
        response = client.post(f"{api}/api/v1/cameras", timeout=30, json={"name": "Demo camera (sample video)", "source_type": "file",
                                                                          "file": {"path": clip, "loop": True}, "group": "Demo", "area": "Sample"})
        if response.status_code != 201:
            log.error("first-run demo camera was not created: API returned %s: %s", response.status_code, response.text[:300])
            return added
        added.append(response.json()["id"])

        try:
            devices_response = client.get(f"{api}/api/v1/usb-devices", timeout=20)
            devices_response.raise_for_status()
            devices = devices_response.json()
        except httpx.HTTPError:
            log.exception("first-run webcam discovery failed")
            devices = []
        if devices:
            device = devices[0]
            mode = next((fmt for fmt in device.get("formats", []) if (fmt["w"], fmt["h"]) == (1280, 720)), None) or (device.get("formats") or [{}])[0]
            usb = {"device": device["device"], "width": mode.get("w", 1280), "height": mode.get("h", 720),
                   "fps": min(30, (mode.get("fps") or [30])[0])}
            response = client.post(f"{api}/api/v1/cameras", timeout=30, json={"name": "Laptop webcam", "source_type": "usb", "usb": usb,
                                                                              "group": "This PC", "area": device.get("name", "")})
            if response.status_code == 201:
                added.append(response.json()["id"])
            else:
                log.warning("first-run webcam was not added: API returned %s: %s", response.status_code, response.text[:300])
    marker.write_text(json.dumps({"added": added, "at": time.time()}), encoding="utf-8")
    return added


# ------------------------------------------------------------------ main
def prepare(ports: dict[str, int], res: Path, data: Path) -> dict[str, str]:
    """Environment for the backend + its children (set BEFORE importing app.*: modules read it at import)."""
    tools = res / "bin"
    dirs = {"VMS_DATA_DIR": data, "VMS_MODELS_DIR": res / "models", "VMS_MEDIA_DIR": res / "media", "VMS_UI_DIR": res / "ui", "VMS_LEGAL_DIR": res / "legal"}
    env = {   # explicit env wins (tests, dev checkout); install folders only when they exist (else the app defaults apply)
        **{k: os.environ.get(k) or str(v) for k, v in dirs.items() if os.environ.get(k) or k == "VMS_DATA_DIR" or Path(v).exists()},
        "MEDIAMTX_API": f"http://127.0.0.1:{ports['mtx_api']}/v3",
        "MEDIAMTX_RTSP": f"rtsp://127.0.0.1:{ports['rtsp']}", "MEDIAMTX_WEBRTC_PORT": str(ports["webrtc"]),
        "MEDIAMTX_PLAYBACK": f"http://127.0.0.1:{ports['playback']}",
        "PATH": os.pathsep.join([str(tools), os.environ.get("PATH", "")]),
    }
    os.environ.update(env)
    return env


def wait_until_ready(url: str, timeout_s: float = READY_TIMEOUT_S, alive: Callable[[], bool] = lambda: True,
                     sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> bool:
    """True once GET <url>/api/v1/auth/status answers 200; False when `alive()` turns false or after timeout_s."""
    import httpx
    deadline = clock() + timeout_s
    while clock() < deadline and alive():
        try:
            if httpx.get(f"{url}/api/v1/auth/status", timeout=2).status_code == 200:
                return True
        except Exception:  # noqa: BLE001 — not listening yet
            pass
        sleep(0.2)
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="visio-backend")
    ap.add_argument("--parent-pid", type=int, default=None, help="exit when this process (the app window) ends")
    args = ap.parse_args(argv)
    res, data = resource_dir(), data_dir()
    (data / "logs").mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[RotatingFileHandler(data / "logs" / "backend.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"),
                                  logging.StreamHandler(sys.stderr)])
    for noisy in ("httpx", "httpcore"):                         # one line per internal API call: bounded logs
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        return _run(args, res, data)
    except Exception as exc:
        log.exception("Visio-IT VMS service failed to start")         # the app window shows where this log is
        message = " ".join(str(exc).splitlines())
        print(f"VISIO_FAILED {message} | logs: {data / 'logs'}", flush=True)
        return 1


def _run(args: argparse.Namespace, res: Path, data: Path) -> int:
    lock = try_instance_lock(data)
    if lock is None:
        deadline = time.monotonic() + READY_TIMEOUT_S
        while lock is None and time.monotonic() < deadline:
            if running_instance(data):
                raise RuntimeError("another Visio-IT VMS service is already running; close it before starting a new instance")
            time.sleep(0.2)
            lock = try_instance_lock(data)
        if lock is None:
            raise RuntimeError("another Visio-IT VMS service is still starting; check the backend.log file")

    mediamtx: Supervised | None = None
    runtime_published = False
    try:
        if running_instance(data):
            raise RuntimeError("another Visio-IT VMS service is already running; close it before starting a new instance")
        kill_children_with_me()
        ports = pick_ports()
        env = prepare(ports, res, data)
        validate_desktop_resources(res, env)
        log.info("starting %s: resources %s, data %s, ui %s, ports %s", APP_NAME, res, data, env.get("VMS_UI_DIR"), ports)

        os.environ.setdefault("VMS_MEDIAMTX_LOG", str(data / "logs" / "mediamtx.log"))
        cfg_path = data / "mediamtx.yml"
        cfg_path.write_text(mediamtx_config((res / "mediamtx.yml").read_text(encoding="utf-8"), ports), encoding="utf-8")
        try:
            os.chmod(cfg_path, 0o600)
        except OSError:
            pass

        def mediamtx_alive() -> bool:
            import httpx
            return httpx.get(f"http://127.0.0.1:{ports['mtx_api']}/v3/paths/list?itemsPerPage=1", timeout=3).status_code == 200

        from app.licensing import get_guard
        lic = get_guard(data)                          # Demo edition: expired or never-activated copies get no media server
        exe = res / "bin" / ("mediamtx.exe" if sys.platform == "win32" else "mediamtx")

        def start_mediamtx() -> None:
            nonlocal mediamtx
            if mediamtx is None:
                mediamtx = Supervised("mediamtx", [str(exe), str(cfg_path)], data / "logs" / "mediamtx.log", env={**os.environ, **env},
                                      health=mediamtx_alive).start()
                lic.add_lock_hook(lambda: mediamtx.stop() if mediamtx is not None else None)

        if lic.enabled and lic.check() != "active":
            log.warning("licence %s: media server and services are not started", lic.state)
            if not lic.is_locked:
                lic.add_start_hook(start_mediamtx)
        else:
            start_mediamtx()

        url = f"http://127.0.0.1:{ports['api']}"
        import uvicorn
        import secrets
        from app.main import app

        app.state.internal_token = secrets.token_urlsafe(32)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=ports["api"], log_level="warning", access_log=False,
                                               timeout_keep_alive=30))
        if args.parent_pid:
            exit_with_parent(args.parent_pid, server)
            threading.Thread(target=watch_stdin_shutdown, args=(server,), name="stdin-shutdown", daemon=True).start()

        def announce() -> None:
            nonlocal runtime_published
            try:
                error = wait_ready(url, server)
                if error:
                    log.error("startup failed: %s", error)
                    print(f"VISIO_FAILED {error} | logs: {data / 'logs'}", flush=True)
                    server.should_exit = True
                    return
                _write_runtime_lock(data, url, ports)
                runtime_published = True
                print(f"VISIO_READY {url}", flush=True)
                while lic.enabled and not (lic.state == "active" and getattr(app.state, "services_ready", False)):
                    if lic.is_locked or server.should_exit:        # first-run setup waits for the licence key
                        return
                    time.sleep(1)
                try:
                    added = seed_first_run(url, data, res / "media", app.state.internal_token)
                    if added:
                        log.info("first run: added cameras %s", added)
                except Exception:
                    log.exception("first-run setup failed")
            except Exception as exc:  # noqa: BLE001 — startup thread must report failure to the Tauri shell
                log.exception("desktop startup announcement failed")
                message = " ".join(str(exc).splitlines())
                print(f"VISIO_FAILED {message} | logs: {data / 'logs'}", flush=True)
                server.should_exit = True

        threading.Thread(target=announce, name="announce", daemon=True).start()
        server.run()
        return 0
    finally:
        if mediamtx is not None:
            mediamtx.stop()
        if runtime_published:
            _remove_runtime_lock(data)
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
