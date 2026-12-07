#!/usr/bin/env python3
"""Soak test for the RTSP pipeline: local "cameras" -> flaky network -> MediaMTX -> CameraRegistry -> viewers.

    python3 tools/soak_rtsp.py soak  --minutes 60 --cams 4 --out /tmp/soak      # resource trends + injected failures
    python3 tools/soak_rtsp.py first-picture --out /tmp/fp                       # "Add camera" -> first live picture

Topology (everything on 127.0.0.1, ports chosen free at start):

    feeder thread -> ffmpeg (camera, H.264 or H.265, optional login) -> CAMERA-SIDE MediaMTX
        -> TCP proxy (can be blocked) -> VMS MediaMTX (supervised, provisioned by the real CameraRegistry)
        -> viewers: a persistent ffmpeg reader per camera (like analytics ingest / a wall tile) + a latency sampler

The picture carries the sender's clock as 32 black/white blocks, so the sampler measures real end-to-end latency
(camera encoder -> camera-side server -> VMS MediaMTX [-> transcoder] -> reader) from one decoded frame.

Every camera is reached on a non-554 port; camera 1 by host name (localhost) instead of an IP.
Injected failures (one at a time, cycling over cameras): kill_source, block_port, restart_mediamtx, new_sps (restart the
camera with another resolution), freeze_source (SIGSTOP: connection up, no data = a hung camera), freeze_mediamtx
(SIGSTOP the VMS MediaMTX: a hung child). Sampled every --sample seconds: RSS / open fds / threads / child processes of the
backend process and MediaMTX, wall latency per camera, camera statuses. Pass = flat trends and every recovery within limits.
Linux only (uses /proc via psutil)."""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

BITS, BLOCK_W, BAND_H = 32, 10, 12
FPS = 10
LOGIN = ("viewer", "p@ss#1")                      # exercises percent-encoding + digest/basic through MediaMTX
SIZES = [(320, 240), (480, 360)]


def _die_with_parent() -> None:
    import ctypes
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, 15)           # PR_SET_PDEATHSIG, SIGTERM (Linux)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def mediamtx_bin() -> str:
    return str(BACKEND / "bin" / "mediamtx")


# ------------------------------------------------------------------ cameras
class Camera:
    """ffmpeg encoder fed by a Python thread that draws the clock blocks; publishes to the camera-side MediaMTX."""

    def __init__(self, name: str, codec: str, camside_port: int, size=SIZES[0]) -> None:
        self.name, self.codec, self.camside_port, self.size = name, codec, camside_port, size
        self.proc: subprocess.Popen | None = None
        self.stop = threading.Event()

    def start(self) -> None:
        w, h = self.size
        enc = (["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-profile:v", "baseline", "-g", str(FPS)]
               if self.codec == "h264" else
               ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", f"keyint={FPS}:bframes=0:log-level=none"])
        argv = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-use_wallclock_as_timestamps", "1", "-f", "rawvideo",
                "-pix_fmt", "gray", "-s", f"{w}x{h}", "-i", "-", "-fps_mode", "passthrough", *enc, "-pix_fmt", "yuv420p", "-b:v", "400k",
                "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{self.camside_port}/{self.name}"]
        self.stop = threading.Event()
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_die_with_parent)
        threading.Thread(target=self._feed, args=(self.proc, self.stop, w, h), daemon=True, name=f"feed-{self.name}").start()

    def _feed(self, proc: subprocess.Popen, stop: threading.Event, w: int, h: int) -> None:
        import numpy as np
        base = np.full((h, w), 90, dtype=np.uint8)
        base[BAND_H:, :] = np.linspace(40, 200, w, dtype=np.uint8)[None, :]             # something to encode below the clock
        block = w // BITS
        nxt = time.monotonic()
        try:
            while not stop.is_set():
                stamp = int(time.monotonic() * 1000) & 0xFFFFFFFF
                frame = base.copy()
                for i in range(BITS):
                    frame[:BAND_H, i * block:(i + 1) * block] = 255 if (stamp >> (BITS - 1 - i)) & 1 else 0
                frame[BAND_H:, :4] = (stamp >> 4) & 0xFF                                  # moving content
                proc.stdin.write(frame.tobytes())
                proc.stdin.flush()
                nxt += 1 / FPS
                time.sleep(max(0.0, nxt - time.monotonic()))
        except (BrokenPipeError, ValueError, OSError):
            pass

    def kill(self) -> None:
        self.stop.set()
        if self.proc:
            self.proc.kill()
            self.proc.wait()

    def signal(self, sig: int) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(sig)


class Proxy:
    """TCP forwarder in front of a camera that can be blocked (refuses/drops connections) and unblocked."""

    def __init__(self, port: int, target: int) -> None:
        self.port, self.target, self.server, self.conns = port, target, None, set()
        self.blocked = False
        self.hold = False                   # keep connections open but forward nothing (a hung link / black-holed route)
        self.break_on_play = False          # DESCRIBE/SETUP pass (a probe succeeds) but PLAY kills the connection (a real pull fails)

    async def start(self) -> None:
        self.blocked = False
        self.server = await asyncio.start_server(self._on_client, "127.0.0.1", self.port)

    async def block(self) -> None:
        self.blocked = True
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
        for w in list(self.conns):
            w.close()

    async def _on_client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            ur, uw = await asyncio.open_connection("127.0.0.1", self.target)
        except OSError:
            w.close()
            return
        self.conns |= {w, uw}

        async def pipe(a: asyncio.StreamReader, b: asyncio.StreamWriter, upstream: bool = False) -> None:
            try:
                while True:
                    while self.hold:
                        await asyncio.sleep(0.1)
                    data = await a.read(65536)
                    if not data:
                        break
                    if upstream and self.break_on_play and b"PLAY " in data:
                        break
                    b.write(data)
                    await b.drain()
            except (ConnectionError, OSError, asyncio.CancelledError):
                pass
            finally:
                b.close()
        await asyncio.gather(pipe(r, uw, upstream=True), pipe(ur, w))
        self.conns -= {w, uw}


# ------------------------------------------------------------------ viewers
class Viewer(threading.Thread):
    """Persistent reader of one path (what analytics ingest / a wall tile is): restarts itself when the stream drops."""

    def __init__(self, url: str) -> None:
        super().__init__(daemon=True, name="viewer")
        self.url, self.halt, self.proc = url, threading.Event(), None
        self.url_lock = threading.Lock()

    def run(self) -> None:
        while not self.halt.is_set():
            self.proc = subprocess.Popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer", "-flags", "low_delay",
                                          "-rtsp_transport", "tcp", "-i", self.url, "-an", "-f", "null", "-"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.proc.wait()
            self.halt.wait(2.0)

    def stop(self) -> None:
        self.halt.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


def sample_latency_ms(url: str, timeout: float = 15.0) -> float | None:
    """Grab one frame from `url`, decode the clock blocks, return (now - sender clock) in ms; None when no frame."""
    t0 = time.monotonic()
    try:
        out = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer", "-flags", "low_delay",
                              "-probesize", "32768", "-analyzeduration", "0", "-rtsp_transport", "tcp", "-i", url, "-frames:v", "1", "-vf", "scale=320:240", "-pix_fmt", "gray",
                              "-f", "rawvideo", "-"], capture_output=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return None
    now = int(time.monotonic() * 1000) & 0xFFFFFFFF
    if len(out) != 320 * 240:
        return None
    stamp = 0
    for i in range(BITS):
        stamp = (stamp << 1) | (1 if out[5 * 320 + i * BLOCK_W + BLOCK_W // 2] > 128 else 0)
    age = (now - stamp) & 0xFFFFFFFF
    return float(age) if age < 60_000 else None


# ------------------------------------------------------------------ MediaMTX processes
def write_conf(path: Path, rtsp: int, api: int | None, auth: bool = False) -> None:
    lines = ["logLevel: warn", "rtspAddress: 127.0.0.1:%d" % rtsp, "rtspTransports: [tcp]", "rtpAddress: ''", "rtcpAddress: ''",
             "webrtc: no", "moq: no", "hls: no", "rtmp: no", "srt: no", "playback: no", "metrics: no"]
    lines += [f"api: yes", f"apiAddress: 127.0.0.1:{api}"] if api else ["api: no"]
    if auth:
        lines += ["authInternalUsers:", "  - user: any", "    ips: ['127.0.0.1']", "    permissions:", "      - action: publish",
                  "      - action: api", "      - action: read", "        path: '~^(soak-[0-9]+|fp-.*)$'",   # all but the login camera
                  f"  - user: {LOGIN[0]}", f"    pass: '{LOGIN[1]}'", "    permissions:", "      - action: read"]
    lines += ["paths:", "  all_others:"]
    path.write_text("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


# ------------------------------------------------------------------ resource sampling
def proc_stats(p: psutil.Process) -> dict[str, float]:
    with p.oneshot():
        kids = p.children(recursive=True)
        return {"rss_mb": p.memory_info().rss / 1e6, "fds": p.num_fds(), "threads": p.num_threads(), "children": len(kids)}


def slope_per_hour(points: list[tuple[float, float]]) -> float:
    n = len(points)
    if n < 3:
        return 0.0
    mx, my = sum(t for t, _ in points) / n, sum(v for _, v in points) / n
    den = sum((t - mx) ** 2 for t, _ in points)
    return sum((t - mx) * (v - my) for t, v in points) / den * 3600 if den else 0.0


# ------------------------------------------------------------------ the soak
class Soak:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args, self.out = args, Path(args.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.work = Path(tempfile.mkdtemp(prefix="soak-", dir=self.out))
        self.camside_port, self.vms_rtsp, self.vms_api = free_port(), free_port(), free_port()
        self.cams: list[Camera] = []
        self.proxies: list[Proxy] = []
        self.viewers: list[Viewer] = []
        self.events: list[dict] = []
        self.latency: dict[str, list[tuple[float, float | None]]] = {}
        self.rows: list[dict] = []
        self.base_ids: list[str] = []                # the long-lived cameras (injections may add transient ones)

    async def setup(self) -> None:
        os.environ.update(VMS_DATA_DIR=str(self.work), MEDIAMTX_API=f"http://127.0.0.1:{self.vms_api}/v3",
                          MEDIAMTX_RTSP=f"rtsp://127.0.0.1:{self.vms_rtsp}", VMS_AUTH="off", VMS_HW_ENCODE="off",
                          VMS_MEDIAMTX_LOG=str(self.work / "vms-mediamtx.log"))
        write_conf(self.work / "camside.yml", self.camside_port, None, auth=True)
        write_conf(self.work / "vms.yml", self.vms_rtsp, self.vms_api)
        self.camside = subprocess.Popen([mediamtx_bin(), str(self.work / "camside.yml")], stdout=open(self.work / "camside.log", "wb"), stderr=subprocess.STDOUT, cwd=self.work,
                                        preexec_fn=_die_with_parent)       # no orphans if this tool is killed
        from app import cameras as cam_mod, desktop
        from app.mediamtx import MediaMTX
        self.cam_mod = cam_mod
        self.sup = desktop.Supervised("vms-mediamtx", [mediamtx_bin(), str(self.work / "vms.yml")], self.work / "vms-mediamtx.log",
                                      health=self._vms_alive, unhealthy_after_s=20, health_every_s=3, start_grace_s=5).start()
        self.mtx = MediaMTX()
        self.reg = cam_mod.CameraRegistry(self.mtx, store_path=self.work / "cameras.json")
        await asyncio.sleep(1.5)
        await self.reg.start()
        n = self.args.cams
        for i in range(1, n + 1):
            name = f"soak-{i}"
            codec = "hevc" if i == n and n >= 3 else "h264"                       # the last camera is H.265 -> transcoded wall path
            login = i == n - 1 and n >= 3                                           # the one before it needs a login
            cam = Camera(f"soak-{i}" if not login else "login-cam", codec, self.camside_port)
            cam.start()
            proxy = Proxy(free_port(), self.camside_port)
            await proxy.start()
            self.cams.append(cam)
            self.proxies.append(proxy)
            userinfo = "viewer:p%40ss%231@" if login else ""
            host = "localhost" if i == 1 else "127.0.0.1"                         # camera 1: reached by host name (re-resolved on every reconnect)
            rec = await self.reg.create({"id": f"SOAK-{i}", "name": f"Soak {i}", "source_type": "rtsp",
                                         "source_uri": f"rtsp://{userinfo}{host}:{proxy.port}/{cam.name}"})
            self.latency[rec.id] = []
            self.base_ids.append(rec.id)

    def _vms_alive(self) -> bool:
        import httpx
        return httpx.get(f"http://127.0.0.1:{self.vms_api}/v3/paths/list?itemsPerPage=1", timeout=3).status_code == 200

    def web_url(self, rec) -> str:
        return f"rtsp://127.0.0.1:{self.vms_rtsp}/{rec.web_tile_path}"

    def base(self):
        return [self.reg.cameras[i] for i in self.base_ids if i in self.reg.cameras]

    def start_viewers(self) -> None:
        for rec in self.base():
            v = Viewer(self.web_url(rec))
            v.start()
            self.viewers.append(v)

    # ---------- injections ----------
    def recovered(self, rec) -> bool:
        path = self.mtx.runtime.get(rec.tile_path) or {}
        return rec.status == "online" and bool(path.get("ready"))

    async def wait_recovered(self, rec, since: float, limit: float = 180.0) -> float | None:
        while time.monotonic() - since < limit:
            if self.recovered(rec):
                lat = await asyncio.to_thread(sample_latency_ms, self.web_url(rec), 10.0)
                if lat is not None:
                    return time.monotonic() - since
            await asyncio.sleep(0.5)
        return None

    async def inject_pull_fails(self) -> None:
        """Probe OK, MediaMTX pull fails: a new camera whose proxy lets DESCRIBE/SETUP through but kills PLAY. The registry must
        show offline with the 'media server cannot pull' reason (not online, not a probe-derived transport), then recover."""
        t0 = time.monotonic()
        ev = {"t": round(t0 - self.t_start, 1), "kind": "pull_fails", "camera": "SOAK-PF"}
        cam = Camera("soak-9", "h264", self.camside_port)
        cam.start()
        proxy = Proxy(free_port(), self.camside_port)
        proxy.break_on_play = True
        await proxy.start()
        await asyncio.sleep(1.5)
        rec = await self.reg.create({"id": "SOAK-PF", "name": "Pull fails", "source_type": "rtsp",
                                     "source_uri": f"rtsp://127.0.0.1:{proxy.port}/{cam.name}"})
        reason = None
        while time.monotonic() - t0 < 60:
            if rec.status == "offline" and rec.source_error_code == "PULL_FAILED":
                reason = rec.status_reason
                break
            await asyncio.sleep(0.5)
        ev["reason"] = reason
        ev["detected_s"] = round(time.monotonic() - t0, 1)
        ev["transport_after"] = rec.transport
        proxy.break_on_play = False                        # the fault clears: MediaMTX's own retry must bring the camera online
        fixed = time.monotonic()
        ev["recovery_s"] = {rec.id: await self.wait_recovered(rec, fixed, limit=120)}
        await self.reg.delete(rec.id)
        cam.kill()
        await proxy.block()
        ev["ok"] = bool(reason and "media server cannot pull" in reason and rec.transport == "tcp")
        self.events.append(ev)
        print("  inject", json.dumps(ev), flush=True)

    async def inject(self, kind: str, idx: int) -> None:
        if kind == "pull_fails":
            return await self.inject_pull_fails()
        rec, cam, proxy = self.base()[idx], self.cams[idx], self.proxies[idx]
        t0 = time.monotonic()
        ev = {"t": round(t0 - self.t_start, 1), "kind": kind, "camera": rec.id}
        if kind == "kill_source":
            cam.kill()
            await asyncio.sleep(8)
            cam.start()
        elif kind == "block_port":
            await proxy.block()
            await asyncio.sleep(25)
            await proxy.start()
        elif kind == "new_sps":
            cam.kill()
            cam.size = SIZES[1] if cam.size == SIZES[0] else SIZES[0]
            cam.start()
        elif kind == "freeze_source":
            cam.signal(signal.SIGSTOP)
            await asyncio.sleep(40)
            cam.signal(signal.SIGCONT)
            await asyncio.sleep(1)
            if cam.proc and cam.proc.poll() is not None:          # the camera-side server dropped the silent publisher: the "camera" reboots
                cam.kill()
                cam.start()
        elif kind == "freeze_link":
            proxy.hold = True
            await asyncio.sleep(30)
            proxy.hold = False
        elif kind in ("restart_mediamtx", "freeze_mediamtx"):
            pid = self.sup.proc.pid
            if kind == "restart_mediamtx":
                os.kill(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGSTOP)               # hung child: the watchdog must notice and replace it
        fault_end = time.monotonic()
        ev["fault_s"] = round(fault_end - t0, 1)
        if kind == "freeze_mediamtx":
            await asyncio.sleep(1)
        wait_for = [r for r in self.base() if kind in ("restart_mediamtx", "freeze_mediamtx") or r is rec]    # MediaMTX faults hit every camera
        since = fault_end if kind != "freeze_mediamtx" else t0
        times = await asyncio.gather(*(self.wait_recovered(r, since) for r in wait_for))
        ev["recovery_s"] = {r.id: t for r, t in zip(wait_for, times)}
        ev["resets"] = {r.id: r.path_resets for r in self.base()}
        self.events.append(ev)
        print("  inject", json.dumps(ev), flush=True)

    # ---------- main loops ----------
    async def injector(self) -> None:
        kinds = ["pull_fails", "kill_source", "block_port", "new_sps", "freeze_link", "freeze_source", "restart_mediamtx", "freeze_mediamtx"]
        await asyncio.sleep(self.args.warmup)
        i = 0
        while time.monotonic() < self.t_end - 120:
            kind = kinds[i % len(kinds)]
            await self.inject(kind, i % len(self.cams))
            i += 1
            await asyncio.sleep(max(0.0, min(self.args.inject_every, self.t_end - 120 - time.monotonic())))

    async def sampler(self) -> None:
        me = psutil.Process()
        while time.monotonic() < self.t_end:
            t = time.monotonic() - self.t_start
            row = {"t_s": round(t, 1), **{f"backend_{k}": round(v, 2) for k, v in proc_stats(me).items()}}
            for label, proc in (("vms_mtx", self.sup.proc), ("cam_mtx", self.camside)):
                try:
                    row |= {f"{label}_{k}": round(v, 2) for k, v in proc_stats(psutil.Process(proc.pid)).items()}
                except psutil.Error:
                    pass
            row["status"] = ",".join(f"{r.id}:{r.status}" for r in self.base())
            lats = await asyncio.gather(*(asyncio.to_thread(sample_latency_ms, self.web_url(r), 12.0) for r in self.base()))
            for r, lat in zip(self.base(), lats):
                row[f"lat_{r.id}_ms"] = None if lat is None else round(lat)
                self.latency[r.id].append((t, lat))
            self.rows.append(row)
            if len(self.rows) % 6 == 0:
                print(f"  t={t / 60:5.1f}min rss={row['backend_rss_mb']}MB fds={row['backend_fds']} thr={row['backend_threads']} "
                      f"kids={row['backend_children']} load={os.getloadavg()[0]:.1f} {row['status']}", flush=True)
            await asyncio.sleep(max(0.0, self.args.sample - 1))

    async def run(self) -> int:
        await self.setup()
        self.t_start = time.monotonic()
        self.t_end = self.t_start + self.args.minutes * 60
        for _ in range(60):                                # wait for the first pictures before sampling
            if all(self.recovered(r) for r in self.base()):
                break
            await asyncio.sleep(1)
        self.start_viewers()
        load0 = os.getloadavg()
        try:
            await asyncio.gather(self.injector(), self.sampler())
        finally:
            await self.teardown()
        return self.report(load0)

    async def teardown(self) -> None:
        for v in self.viewers:
            v.stop()
        for c in self.cams:
            c.kill()
        await self.reg.stop()
        await self.mtx.close()
        self.sup.stop()
        self.camside.kill()
        self.camside.wait()

    def report(self, load0) -> int:
        keys = [k for k in self.rows[0] if k not in ("status",) and not k.startswith("lat_")]
        with open(self.out / "soak.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(self.rows[0]))
            w.writeheader()
            w.writerows(self.rows)
        warm = self.args.warmup + 120
        trends = {}
        for k in keys:
            if k == "t_s":
                continue
            pts = [(r["t_s"], r[k]) for r in self.rows if r["t_s"] >= warm and r.get(k) is not None]
            vals = [v for _, v in pts]
            if vals:
                trends[k] = {"first": round(vals[0], 2), "last": round(vals[-1], 2), "min": min(vals), "max": max(vals), "slope_per_hour": round(slope_per_hour(pts), 3)}
        lat = {}
        for cid, series in self.latency.items():
            ok = [(t, v) for t, v in series if v is not None and t >= warm]
            if ok:
                vs = sorted(v for _, v in ok)
                lat[cid] = {"samples": len(ok), "p50_ms": vs[len(vs) // 2], "p95_ms": vs[int(len(vs) * .95) - 1], "max_ms": vs[-1],
                            "slope_ms_per_hour": round(slope_per_hour(ok), 1)}
        recov = [v for e in self.events for v in (e.get("recovery_s") or {}).values()]
        def growth(k: str) -> float:
            vals = [r[k] for r in self.rows if r["t_s"] >= warm and r.get(k) is not None]
            if len(vals) < 6:
                return 0.0
            third = len(vals) // 3
            med = lambda xs: sorted(xs)[len(xs) // 2]  # noqa: E731
            return med(vals[-third:]) - med(vals[:third])
        verdict = {
            "rss_flat": all(growth(k) < 0.1 * max(trends[k]["first"], 1) + 3 for k in trends if k.endswith("rss_mb")),
            "fds_flat": all(growth(k) <= 2 for k in trends if k.endswith("_fds")),
            "threads_flat": all(growth(k) <= 2 for k in trends if k.endswith("_threads")),
            "children_flat": all(trends[k]["max"] - trends[k]["min"] <= 3 for k in trends if k.endswith("_children")),
            "latency_not_growing": all(v["slope_ms_per_hour"] < 200 for v in lat.values()),
            "all_recovered": all(r is not None for r in recov) and bool(recov),
            "pull_fails_detected": all(e.get("ok") for e in self.events if e["kind"] == "pull_fails") and any(e["kind"] == "pull_fails" for e in self.events),
        }
        for k in trends:
            trends[k]["growth_last_vs_first_third"] = round(growth(k), 2)
        summary = {"minutes": self.args.minutes, "cams": self.args.cams, "load_start": load0, "load_end": os.getloadavg(),
                   "events": self.events, "trends_after_warmup": trends, "latency": lat, "verdict": verdict,
                   "max_recovery_s": max((r for r in recov if r is not None), default=None),
                   "path_resets": {r.id: r.path_resets for r in self.base()}}
        (self.out / "summary.json").write_text(json.dumps(summary, indent=2))
        print(json.dumps({k: summary[k] for k in ("verdict", "latency", "max_recovery_s", "path_resets")}, indent=2))
        return 0 if all(verdict.values()) else 1


# ------------------------------------------------------------------ first picture
async def first_picture(args: argparse.Namespace) -> int:
    """Add camera -> first picture on the wall path, for an H.264 and an H.265 camera (repeat --runs times)."""
    soak = Soak(args)
    args.cams = 0
    await soak.setup()
    results: dict[str, list[float]] = {"h264": [], "hevc": []}
    try:
        base_cam = Camera("fp-baseline", "h264", soak.camside_port)          # cost of the measuring reader itself on a live stream
        base_cam.start()
        base_rec = await soak.reg.create({"id": "FP-BASE", "name": "baseline", "source_type": "rtsp", "source_uri": f"rtsp://127.0.0.1:{soak.camside_port}/fp-baseline"})
        await asyncio.sleep(6)
        cost = []
        for _ in range(5):
            t = time.monotonic()
            await asyncio.to_thread(sample_latency_ms, soak.web_url(base_rec), 10.0)
            cost.append(time.monotonic() - t)
        results["reader_overhead_s"] = round(sorted(cost)[len(cost) // 2], 2)
        print(f"  measuring-reader overhead on a live stream (median of 5): {results['reader_overhead_s']} s", flush=True)
        base_cam.kill()
        await soak.reg.delete(base_rec.id)
        for run in range(args.runs):
            for codec in ("h264", "hevc"):
                name = f"fp-{codec}-{run}"
                cam = Camera(name, codec, soak.camside_port)
                cam.start()
                await asyncio.sleep(1.5)                                       # camera has been running; the user now adds it
                t0 = time.monotonic()
                rec = await soak.reg.create({"id": f"FP-{codec.upper()}-{run}", "name": name, "source_type": "rtsp",
                                             "source_uri": f"rtsp://127.0.0.1:{soak.camside_port}/{name}"})
                lat, ready = None, {}

                async def watch_ready(rec=rec, t0=t0, ready=ready) -> None:        # when MediaMTX reports the source path ready
                    while time.monotonic() - t0 < 30 and not ready:
                        if (soak.mtx.runtime.get(rec.tile_path) or {}).get("ready"):
                            ready["t"] = round(time.monotonic() - t0, 2)
                        await asyncio.sleep(0.05)
                watcher = asyncio.create_task(watch_ready())
                while time.monotonic() - t0 < 30 and lat is None:
                    lat = await asyncio.to_thread(sample_latency_ms, soak.web_url(rec), 10.0)
                results[codec].append(round(time.monotonic() - t0, 2))
                status_at = rec.status
                watcher.cancel()
                t_online = ready.get("t")
                results.setdefault(codec + "_path_ready", []).append(t_online)
                print(f"  {codec} run {run}: path ready/online after {t_online} s, first decoded picture after {results[codec][-1]} s "
                      f"(status {status_at}, transcoding={rec.transcoding})", flush=True)
                cam.kill()
                await soak.reg.delete(rec.id)
        (args.out_path / "first_picture.json").write_text(json.dumps(results, indent=2))
        print(json.dumps(results))
    finally:
        await soak.teardown()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("soak")
    s.add_argument("--minutes", type=float, default=60)
    s.add_argument("--cams", type=int, default=4)
    s.add_argument("--sample", type=float, default=10.0)
    s.add_argument("--inject-every", type=float, default=150.0)
    s.add_argument("--warmup", type=float, default=180.0)
    f = sub.add_parser("first-picture")
    f.add_argument("--runs", type=int, default=5)
    for p in (s, f):
        p.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "soak_rtsp"))
    args = ap.parse_args()
    args.out_path = Path(args.out)
    if args.cmd == "soak":
        return asyncio.run(Soak(args).run())
    args.out_path.mkdir(parents=True, exist_ok=True)
    return asyncio.run(first_picture(args))


if __name__ == "__main__":
    sys.exit(main())
