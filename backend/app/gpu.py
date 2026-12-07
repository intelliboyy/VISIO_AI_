"""Vendor-neutral GPU discovery and sampling (Linux; on Windows the DXGI adapters are listed by name).

Discovery walks /sys/class/drm/card<N> (one entry per GPU, connectors are skipped) and
identifies each device by PCI slot. Per-vendor sampling:

* AMD (amdgpu)   : sysfs gpu_busy_percent, mem_info_vram_*, hwmon temp.
* NVIDIA         : one `nvidia-smi --query-gpu` call per sample for all NVIDIA GPUs
                   (also finds NVIDIA GPUs that have no DRM node).
* Intel (i915/xe): utilisation estimated from RC6/idle residency deltas
                   (busy = 100 - idle_ms/elapsed_ms), plus actual/max frequency.
* anything else  : listed with name, metrics null.

Every metric that cannot be read is null; nothing is estimated beyond the RC6 method above.
"""
from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

GB = 1024 ** 3
VENDORS = {"0x1002": "amd", "0x10de": "nvidia", "0x8086": "intel"}
VENDOR_LABEL = {"amd": "AMD", "nvidia": "NVIDIA", "intel": "Intel", "other": "GPU"}
INTEL_IDLE_FILES = (
    "gt/gt0/rc6_residency_ms",                   # i915, kernel >= 5.x multi-gt layout
    "power/rc6_residency_ms",                    # older i915
    "device/tile0/gt0/gtidle/idle_residency_ms",  # xe driver
)
NVIDIA_QUERY = "pci.bus_id,index,name,utilization.gpu,memory.used,memory.total,temperature.gpu"

Runner = Callable[[list[str]], str]


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=3, check=True).stdout


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _read_num(path: Path) -> float | None:
    raw = _read(path)
    try:
        return float(raw) if raw is not None else None
    except ValueError:
        return None


def normalize_slot(bus_id: str) -> str:
    """'00000000:01:00.0' (nvidia-smi) and '0000:01:00.0' (sysfs) → '0000:01:00.0'."""
    bus_id = bus_id.strip().lower()
    parts = bus_id.split(":")
    if len(parts) == 3:
        return f"{parts[0][-4:].rjust(4, '0')}:{parts[1]}:{parts[2]}"
    if len(parts) == 2:
        return f"0000:{bus_id}"
    return bus_id


def _nvidia_float(value: str) -> float | None:
    value = value.strip()
    try:
        return float(value)
    except ValueError:  # "[N/A]", "[Not Supported]"
        return None


def parse_nvidia_smi(output: str) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for line in output.strip().splitlines():
        cols = [col.strip() for col in line.split(",")]
        if len(cols) < 7:
            continue
        bus, index, name, util, used, total, temp = cols[:7]
        used_mib, total_mib = _nvidia_float(used), _nvidia_float(total)
        rows[normalize_slot(bus)] = {
            "index": int(index) if index.isdigit() else None,
            "name": name,
            "util_pct": _nvidia_float(util),
            "mem_used_gb": round(used_mib / 1024, 2) if used_mib is not None else None,
            "mem_total_gb": round(total_mib / 1024, 2) if total_mib is not None else None,
            "mem_pct": round(used_mib / total_mib * 100, 1) if used_mib is not None and total_mib else None,
            "temp_c": _nvidia_float(temp),
        }
    return rows


def _lspci_name(slot: str, runner: Runner) -> str | None:
    if not shutil.which("lspci"):
        return None
    try:
        fields = shlex.split(runner(["lspci", "-mm", "-s", slot]))
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    # [slot, class, vendor, device, ...]; device often "Codename [Marketing Name / Alt]"
    if len(fields) < 4:
        return None
    device = fields[3]
    bracket = re.findall(r"\[([^\]]+)\]", device)
    return bracket[-1].split(" / ")[0].strip() if bracket else device


@dataclass
class GpuDevice:
    id: str              # PCI slot, e.g. "0000:03:00.0"
    vendor: str          # amd | nvidia | intel | other
    name: str
    driver: str | None
    card_dir: Path | None = None
    _idle: tuple[float, float] | None = field(default=None, repr=False)  # (monotonic s, idle ms) for Intel

    def describe(self) -> dict[str, Any]:
        return {"id": self.id, "vendor": self.vendor, "name": self.name, "driver": self.driver}


class GpuMonitor:
    def __init__(self, drm_root: Path = Path("/sys/class/drm"), runner: Runner = _run, nvidia_smi: str | None = None) -> None:
        self.drm_root = drm_root
        self.runner = runner
        self.nvidia_smi = nvidia_smi if nvidia_smi is not None else shutil.which("nvidia-smi")
        self.devices: list[GpuDevice] = []

    # ---------- discovery ----------
    def discover(self) -> list[GpuDevice]:
        devices: dict[str, GpuDevice] = {}
        cards = sorted(self.drm_root.glob("card*"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0))
        for card in cards:
            if not re.fullmatch(r"card\d+", card.name):
                continue  # connectors like card1-eDP-1
            device_dir = card / "device"
            uevent = _read(device_dir / "uevent") or ""
            slot_match = re.search(r"^PCI_SLOT_NAME=(.+)$", uevent, re.M)
            if not slot_match:
                continue  # non-PCI (e.g. virtual/simple framebuffer)
            slot = normalize_slot(slot_match.group(1))
            if slot in devices:
                continue
            vendor = VENDORS.get((_read(device_dir / "vendor") or "").lower(), "other")
            driver_link = device_dir / "driver"
            driver = driver_link.resolve().name if driver_link.exists() else None
            name = _read(device_dir / "product_name") or _lspci_name(slot, self.runner) or f"{VENDOR_LABEL[vendor]} {_read(device_dir / 'device') or ''}".strip()
            devices[slot] = GpuDevice(id=slot, vendor=vendor, name=name, driver=driver, card_dir=card)
        for slot, row in self._nvidia_rows().items():
            if slot in devices:
                devices[slot].name = row["name"] or devices[slot].name
                devices[slot].vendor = "nvidia"
            else:  # NVIDIA GPU without a DRM node (compute-only setups)
                devices[slot] = GpuDevice(id=slot, vendor="nvidia", name=row["name"], driver="nvidia")
        if sys.platform == "win32" and not self.drm_root.exists():   # Windows (no sysfs): DXGI adapters, metrics null
            from .inference.runtime import dxgi_adapters
            vendor_ids = {0x10DE: "nvidia", 0x1002: "amd", 0x8086: "intel"}
            have_nvidia = any(d.vendor == "nvidia" for d in devices.values())
            for a in dxgi_adapters():
                vendor = vendor_ids.get(int(a.get("vendor_id", 0)), "other")
                if a.get("software") or (vendor == "nvidia" and have_nvidia):
                    continue
                devices[f"dxgi:{a['index']}"] = GpuDevice(id=f"dxgi:{a['index']}", vendor=vendor, name=a["name"], driver="DirectX")
        self.devices = list(devices.values())
        return self.devices

    def _nvidia_rows(self) -> dict[str, dict[str, Any]]:
        if not self.nvidia_smi:
            return {}
        try:
            return parse_nvidia_smi(self.runner([self.nvidia_smi, f"--query-gpu={NVIDIA_QUERY}", "--format=csv,noheader,nounits"]))
        except (subprocess.SubprocessError, OSError):
            return {}

    # ---------- sampling ----------
    def sample(self) -> list[dict[str, Any]]:
        nvidia = self._nvidia_rows() if any(d.vendor == "nvidia" for d in self.devices) else {}
        return [self._sample_one(device, nvidia) for device in self.devices]

    def _sample_one(self, device: GpuDevice, nvidia: dict[str, dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {**device.describe(), "util_pct": None, "util_source": None, "mem_pct": None,
                               "mem_used_gb": None, "mem_total_gb": None, "temp_c": None, "freq_mhz": None, "freq_max_mhz": None}
        if device.vendor == "nvidia" and device.id in nvidia:
            row = nvidia[device.id]
            out.update({k: row[k] for k in ("util_pct", "mem_pct", "mem_used_gb", "mem_total_gb", "temp_c")})
            out["util_source"] = "nvidia-smi" if row["util_pct"] is not None else None
            return out
        if device.card_dir is None:
            return out
        dev = device.card_dir / "device"
        temp = self._hwmon_temp(dev)
        out["temp_c"] = temp
        if device.vendor == "amd" or device.driver == "amdgpu":
            util = _read_num(dev / "gpu_busy_percent")
            used, total = _read_num(dev / "mem_info_vram_used"), _read_num(dev / "mem_info_vram_total")
            out["util_pct"] = util
            out["util_source"] = "sysfs" if util is not None else None
            if used is not None and total:
                out.update(mem_used_gb=round(used / GB, 2), mem_total_gb=round(total / GB, 2), mem_pct=round(used / total * 100, 1))
            sclk = self._amd_sclk(dev)
            if sclk:
                out["freq_mhz"], out["freq_max_mhz"] = sclk
        elif device.vendor == "intel":
            out["util_pct"] = self._intel_busy(device)
            out["util_source"] = "rc6" if out["util_pct"] is not None else None
            out["freq_mhz"] = _read_num(device.card_dir / "gt_act_freq_mhz") or _read_num(device.card_dir / "gt" / "gt0" / "rps_act_freq_mhz")
            out["freq_max_mhz"] = _read_num(device.card_dir / "gt_max_freq_mhz") or _read_num(device.card_dir / "gt" / "gt0" / "rps_max_freq_mhz")
        return out

    @staticmethod
    def _hwmon_temp(dev: Path) -> float | None:
        for temp_file in sorted(dev.glob("hwmon/hwmon*/temp1_input")):
            value = _read_num(temp_file)
            if value is not None:
                return round(value / 1000, 1)
        return None

    @staticmethod
    def _amd_sclk(dev: Path) -> tuple[float, float] | None:
        """pp_dpm_sclk lines look like '1: 1400Mhz *'; the starred line is current."""
        raw = _read(dev / "pp_dpm_sclk")
        if not raw:
            return None
        levels = [(float(m.group(1)), "*" in line) for line in raw.splitlines() if (m := re.search(r"(\d+)\s*Mhz", line, re.I))]
        if not levels:
            return None
        current = next((mhz for mhz, active in levels if active), levels[0][0])
        return current, max(mhz for mhz, _ in levels)

    @staticmethod
    def _intel_busy(device: GpuDevice) -> float | None:
        assert device.card_dir is not None
        for rel in INTEL_IDLE_FILES:
            idle_ms = _read_num(device.card_dir / rel)
            if idle_ms is None:
                continue
            now = time.monotonic()
            previous, device._idle = device._idle, (now, idle_ms)
            if previous is None:
                return None  # need two samples
            elapsed_ms = (now - previous[0]) * 1000
            if elapsed_ms <= 0:
                return None
            return round(max(0.0, min(100.0, 100 - (idle_ms - previous[1]) / elapsed_ms * 100)), 1)
        return None
