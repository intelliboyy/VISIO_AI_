"""ONNX Runtime execution providers: discover the hardware, create sessions on it, prove it computes correctly.

Every ORT session of the app is created here (`make_session`), so all models run on the device chosen at startup.

* Providers are taken from the INSTALLED onnxruntime package (`get_available_providers()`), in priority order
  TensorRT → CUDA → DirectML → OpenVINO → CoreML → CPU. The Windows build ships `onnxruntime-directml` (any DX12 GPU:
  NVIDIA, AMD, Intel); a Linux NVIDIA box can install `onnxruntime-gpu`; the plain package gives CPU only.
* Devices: one per provider, except DirectML (one per DXGI adapter — a hybrid laptop has an iGPU and a dGPU; the
  benchmark picks the faster) and OpenVINO (NPU / GPU / CPU device types).
* `make_session()` fails loudly when ORT silently falls back to the CPU (it only warns), so a "GPU" result is real.
* Accuracy gate (`check_accuracy`): before a device is used, the model must reproduce the golden CPU detections on the
  reference image (models/dog.jpg) — same classes, IoU ≥ GATE_IOU, |Δconf| ≤ GATE_CONF. Catches broken drivers and
  numerically different kernels (e.g. FP16) before they reach the analytics.
Overrides: VMS_EP = auto | cpu | cuda | tensorrt | dml | dml:<n> | openvino | openvino:<NPU|GPU|CPU> | coreml.
"""
from __future__ import annotations

import json
import os
import platform
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PRIORITY = (
    "TensorrtExecutionProvider",
    "CUDAExecutionProvider",
    "DmlExecutionProvider",
    "OpenVINOExecutionProvider",
    "CoreMLExecutionProvider",
    "CPUExecutionProvider",
)
SHORT = {"TensorrtExecutionProvider": "tensorrt", "CUDAExecutionProvider": "cuda", "DmlExecutionProvider": "dml",
         "OpenVINOExecutionProvider": "openvino", "CoreMLExecutionProvider": "coreml", "CPUExecutionProvider": "cpu"}
LABEL = {"tensorrt": "TensorRT", "cuda": "CUDA", "dml": "DirectML", "openvino": "OpenVINO", "coreml": "Core ML", "cpu": "CPU"}
OPENVINO_TYPES = ("NPU", "GPU", "CPU")
GATE_IOU = 0.9
GATE_CONF = 0.05
GATE_MIN_CONF = 0.5          # golden detections that must be reproduced (weaker ones may legitimately flip)
GOLDEN_PATH = Path(__file__).with_name("golden_dog.json")


@dataclass(frozen=True)
class Device:
    provider: str                 # full ORT provider name
    device_id: int | str = 0      # DirectML adapter index / OpenVINO device type / CUDA device
    name: str = ""                # human label (adapter name, CPU name)

    @property
    def short(self) -> str:
        return SHORT.get(self.provider, self.provider)

    @property
    def key(self) -> str:
        return self.short if self.short in ("cpu", "coreml") else f"{self.short}:{self.device_id}"

    @property
    def label(self) -> str:
        return f"{LABEL.get(self.short, self.short)} · {self.name}" if self.name else LABEL.get(self.short, self.short)

    def providers(self, cache_dir: Path | None = None) -> list[Any]:
        """ORT `providers=` list. CPU is NOT appended: a session must run fully on the chosen provider or fail
        (ORT still assigns single unsupported nodes to its CPU fallback inside the session — expected)."""
        p = self.provider
        if p == "DmlExecutionProvider":
            return [(p, {"device_id": int(self.device_id)})]
        if p == "CUDAExecutionProvider":
            return [(p, {"device_id": int(self.device_id)})]
        if p == "TensorrtExecutionProvider":
            opts: dict[str, Any] = {"device_id": int(self.device_id)}
            if cache_dir:
                opts |= {"trt_engine_cache_enable": True, "trt_engine_cache_path": str(cache_dir / "trt")}
            return [(p, opts), ("CUDAExecutionProvider", {"device_id": int(self.device_id)})]
        if p == "OpenVINOExecutionProvider":
            return [(p, {"device_type": str(self.device_id)})]
        return [p]


def cpu_name() -> str:
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
        if sys.platform == "win32":
            import winreg  # noqa: PLC0415
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def available_providers() -> list[str]:
    import onnxruntime as ort
    have = set(ort.get_available_providers())
    return [p for p in PRIORITY if p in have]


def dxgi_adapters() -> list[dict[str, Any]]:
    """DXGI adapters in EnumAdapters1 order (= DirectML device_id). Windows only; [] elsewhere or on error."""
    if sys.platform != "win32":
        return []
    try:
        return _dxgi_adapters()
    except Exception:  # noqa: BLE001 — discovery must never break startup; DirectML then uses adapter 0 only
        return []


def _dxgi_adapters() -> list[dict[str, Any]]:
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class DESC1(ctypes.Structure):
        _fields_ = [("Description", wintypes.WCHAR * 128), ("VendorId", wintypes.UINT), ("DeviceId", wintypes.UINT),
                    ("SubSysId", wintypes.UINT), ("Revision", wintypes.UINT), ("DedicatedVideoMemory", ctypes.c_size_t),
                    ("DedicatedSystemMemory", ctypes.c_size_t), ("SharedSystemMemory", ctypes.c_size_t),
                    ("AdapterLuid", LUID), ("Flags", wintypes.UINT)]

    iid = GUID(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))  # IDXGIFactory1
    factory = ctypes.c_void_p()
    if ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0:
        return []

    def method(obj: ctypes.c_void_p, index: int, *argtypes: Any) -> Any:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])

    out = []
    try:
        for i in range(16):
            adapter = ctypes.c_void_p()
            # IDXGIFactory1::EnumAdapters1 = vtable 12 (IUnknown 3 + IDXGIObject 4 + IDXGIFactory 5)
            if method(factory, 12, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(factory, i, ctypes.byref(adapter)) != 0:
                break                                       # DXGI_ERROR_NOT_FOUND: no more adapters
            desc = DESC1()
            method(adapter, 10, ctypes.POINTER(DESC1))(adapter, ctypes.byref(desc))   # IDXGIAdapter1::GetDesc1
            method(adapter, 2)(adapter)                                                # Release
            out.append({"index": i, "name": desc.Description, "vendor_id": desc.VendorId,
                        "vram_mb": desc.DedicatedVideoMemory // (1024 * 1024), "software": bool(desc.Flags & 2)})
    finally:
        method(factory, 2)(factory)
    return out


def candidate_devices(providers: list[str] | None = None, adapters: list[dict[str, Any]] | None = None,
                      override: str | None = None) -> list[Device]:
    """Devices to try, best first. `override` = VMS_EP value (auto when empty)."""
    providers = available_providers() if providers is None else providers
    override = (os.environ.get("VMS_EP", "auto") if override is None else override).strip().lower() or "auto"
    out: list[Device] = []
    for p in providers:
        short = SHORT.get(p, p)
        if p == "DmlExecutionProvider":
            ads = dxgi_adapters() if adapters is None else adapters
            if not ads:
                out.append(Device(p, 0, "adapter 0"))
            # hardware adapters first (by VRAM, largest first), software (WARP) last
            for a in sorted(ads, key=lambda a: (a.get("software", False), -int(a.get("vram_mb", 0)))):
                out.append(Device(p, int(a["index"]), str(a.get("name", f"adapter {a['index']}"))))
        elif p == "OpenVINOExecutionProvider":
            out += [Device(p, t, f"OpenVINO {t}") for t in OPENVINO_TYPES]
        elif p == "CPUExecutionProvider":
            out.append(Device(p, 0, cpu_name()))
        else:
            out.append(Device(p, 0, LABEL.get(short, short)))
    if override != "auto":
        kind, _, dev = override.partition(":")
        out = [d for d in out if d.short == kind and (not dev or str(d.device_id).lower() == dev.lower())]
        if not any(d.short == "cpu" for d in out) and "CPUExecutionProvider" in providers:
            out.append(Device("CPUExecutionProvider", 0, cpu_name()))   # always keep a working fallback
    return out


def make_session(path: str | Path, device: Device, threads: int = 2, cache_dir: Path | None = None) -> Any:
    """InferenceSession on `device`. Raises RuntimeError when ORT would quietly run it on the CPU instead."""
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = threads
    if device.provider == "DmlExecutionProvider":
        opts.enable_mem_pattern = False                  # required by DirectML
    # Thread spinning ON (ORT default) measured best for CPU detection capacity; VMS_ORT_SPINNING=0 frees CPU.
    if os.environ.get("VMS_ORT_SPINNING", "1") == "0":
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(str(path), sess_options=opts, providers=device.providers(cache_dir))
    if session.get_providers()[0] != device.provider:
        raise RuntimeError(f"{device.label} not used by onnxruntime (got {session.get_providers()})")
    return session


# ------------------------------------------------------------------ accuracy gate
def _iou(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def compare_detections(golden: list[dict[str, Any]], got: list[dict[str, Any]]) -> str | None:
    """None when `got` reproduces every confident golden detection (and adds no confident one); else the reason."""
    want = [g for g in golden if g["conf"] >= GATE_MIN_CONF]
    used: set[int] = set()
    for g in want:
        best, bi = 0.0, -1
        for i, d in enumerate(got):
            if i in used or d["class"] != g["class"]:
                continue
            iou = _iou(g["bbox"], d["bbox"])
            if iou > best:
                best, bi = iou, i
        if bi < 0 or best < GATE_IOU:
            return f"{g['class']} {g['conf']:.2f} not reproduced (best IoU {best:.2f})"
        if abs(got[bi]["conf"] - g["conf"]) > GATE_CONF:
            return f"{g['class']} confidence {got[bi]['conf']:.3f} vs {g['conf']:.3f}"
        used.add(bi)
    extra = [d for i, d in enumerate(got) if i not in used and d["conf"] >= GATE_MIN_CONF + GATE_CONF]
    if extra:
        return f"unexpected {extra[0]['class']} {extra[0]['conf']:.2f}"
    return None


def golden() -> dict[str, list[dict[str, Any]]]:
    try:
        return json.loads(GOLDEN_PATH.read_text())["models"]
    except (OSError, ValueError, KeyError):
        return {}
