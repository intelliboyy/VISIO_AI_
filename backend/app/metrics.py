"""Host metrics sampler.

A single background task samples the host every SAMPLE_INTERVAL_S seconds and keeps the
latest snapshot in memory. Request handlers only read that snapshot, so no request ever
blocks on psutil's measurement window.
"""
from __future__ import annotations

import asyncio
import os
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

from .gpu import GpuMonitor
from .settings_store import SettingsStore

SAMPLE_INTERVAL_S = 2.0
GB = 1024 ** 3


@dataclass
class MetricsSampler:
    disk_path: str = "/"
    latest: dict[str, Any] = field(default_factory=dict)
    gpu_monitor: GpuMonitor = field(default_factory=lambda: GpuMonitor())
    settings: SettingsStore = field(default_factory=lambda: SettingsStore())
    selected_gpu_id: str | None = None
    _task: asyncio.Task[None] | None = None
    _last_net: tuple[float, int, int] | None = None
    _cpu_window: list[float] = field(default_factory=list)  # last 5 samples ≈ 10 s
    _cpu_model: str = ""

    def start(self) -> None:
        devices = self.gpu_monitor.discover()
        saved = self.settings.load().get("gpu_device_id")
        ids = [device.id for device in devices]
        # Saved choice if the device still exists, else the first GPU with readable utilisation, else the first GPU.
        self.selected_gpu_id = saved if saved in ids else None
        self._cpu_model = _cpu_model()
        psutil.cpu_percent(interval=None)  # prime the counter; first real value comes next tick
        self.latest = self._sample()
        if self.selected_gpu_id is None and self.latest["gpus"]:
            readable = [gpu for gpu in self.latest["gpus"] if gpu["util_pct"] is not None]
            self.selected_gpu_id = (readable or self.latest["gpus"])[0]["id"]
        self._task = asyncio.create_task(self._loop())

    def _cpu_avg(self, cpu: float) -> float:
        """10 s moving average: alert levels use this so a single busy sample doesn't flap the status."""
        self._cpu_window = (self._cpu_window + [cpu])[-5:]
        return round(sum(self._cpu_window) / len(self._cpu_window), 1)

    def select_gpu(self, device_id: str) -> None:
        if device_id not in {device.id for device in self.gpu_monitor.devices}:
            raise KeyError(device_id)
        self.selected_gpu_id = device_id
        self.settings.update(gpu_device_id=device_id)

    def selected_gpu(self) -> dict[str, Any] | None:
        return next((gpu for gpu in self.latest.get("gpus", []) if gpu["id"] == self.selected_gpu_id), None)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(SAMPLE_INTERVAL_S)
            try:
                self.latest = await asyncio.to_thread(self._sample)
            except Exception:  # never let a sampling glitch kill the loop
                continue

    def _sample(self) -> dict[str, Any]:
        now = time.monotonic()
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage(self.disk_path)
        # Exclude loopback: local traffic (e.g. simulator → MediaMTX) is not network load.
        nics = psutil.net_io_counters(pernic=True)
        recv = sum(c.bytes_recv for name, c in nics.items() if name != "lo")
        sent = sum(c.bytes_sent for name, c in nics.items() if name != "lo")
        rx_mbps = tx_mbps = 0.0
        if self._last_net is not None:
            dt = now - self._last_net[0]
            if dt > 0:
                rx_mbps = (recv - self._last_net[1]) * 8 / dt / 1e6
                tx_mbps = (sent - self._last_net[2]) * 8 / dt / 1e6
        self._last_net = (now, recv, sent)
        load1, load5, load15 = psutil.getloadavg()          # emulated on Windows (os.getloadavg is POSIX-only)
        return {
            "ts": time.time(),
            "cpu_pct": (cpu := round(psutil.cpu_percent(interval=None), 1)),
            "cpu_avg_pct": self._cpu_avg(cpu),
            "ram_pct": round(vm.percent, 1),
            "gpus": self.gpu_monitor.sample(),
            "disk": {
                "path": self.disk_path,
                "used_pct": round(disk.percent, 1),
                "free_gb": round(disk.free / GB, 1),
                "total_gb": round(disk.total / GB, 1),
                "evidence_free_gb": round(disk.free / GB, 1),
            },
            "host": {
                "hostname": socket.gethostname(),
                "cpu_model": self._cpu_model,
                "cpu_cores": psutil.cpu_count(logical=False) or psutil.cpu_count() or 0,
                "cpu_threads": psutil.cpu_count() or 0,
                "load_avg": [round(load1, 2), round(load5, 2), round(load15, 2)],
                "ram_used_gb": round((vm.total - vm.available) / GB, 2),
                "ram_total_gb": round(vm.total / GB, 2),
                "net_rx_mbps": round(max(rx_mbps, 0.0), 2),
                "net_tx_mbps": round(max(tx_mbps, 0.0), 2),
                "uptime_s": int(time.time() - psutil.boot_time()),
            },
        }


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""
