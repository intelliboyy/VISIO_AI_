"""Startup step: benchmark this machine and pick the detector (device + largest model that meets the target rate).

1. Devices = `runtime.candidate_devices()` (GPUs/NPUs found by the installed onnxruntime, then the CPU).
2. Each device must pass the accuracy gate with yolox_nano (golden CPU detections on the reference image) — a device
   that cannot load the model or computes differently is skipped and listed under `fallbacks` with the reason.
3. On each passing device the ladder (nano → tiny → s → m → l) is timed: warm-up, then the median of repeated full
   detect() calls on a 640×360 frame. Timing stops at the first model that misses the target — larger ones are slower
   still, so a slow machine never loads the big models. Each larger model also passes the gate before it counts.
4. Choice: the largest model that meets the target, on the device where that model is fastest. None meets it →
   yolox_nano on the fastest device, `meets_target: false` (the UI says so).
Target: `detector_target_fps` in settings.json (total analysed frames per second over all cameras, default 10);
required median latency ≤ HEADROOM / target, leaving room for ingest, tracking and the algorithms.
The result is cached in DATA_DIR/runtime.json under a fingerprint of the hardware, onnxruntime and model files; the
next start with the same fingerprint only loads the chosen model (no benchmark).
Overrides: VMS_DETECTOR_MODEL fixes the model (no benchmark; device still chosen + gated); VMS_EP restricts devices.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import statistics
import threading
import time
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from . import runtime
from .runtime import Device
from .yolox import MODEL_NAMES, MODELS_DIR, LADDER, YoloxDetector, begin_selection, cpu_device, set_selection

log = logging.getLogger("vms.autoselect")

DEFAULT_TARGET_FPS = 10.0
HEADROOM = 0.8
MIN_TARGET, MAX_TARGET = 0.5, 240.0
WARMUP_RUNS = 3
TIMED_RUNS = 10
TIME_BUDGET_S = 4.0          # per model: stop timing early on slow devices (at least MIN_RUNS)
MIN_RUNS = 3
CACHE_VERSION = 1
MAP = dict(LADDER)

Factory = Callable[[str, Device], YoloxDetector]


def _default_factory(model: str, device: Device) -> YoloxDetector:
    return YoloxDetector(model=model, device=device)


class RuntimeSelector:
    def __init__(self, data_dir: Path, settings: Any = None, factory: Factory = _default_factory,
                 devices: Callable[[], list[Device]] = runtime.candidate_devices, models_dir: Path = MODELS_DIR,
                 after_select: Callable[[np.ndarray], list[dict[str, Any]]] | None = None) -> None:
        self.after_select = after_select          # startup self-test of every algorithm on the chosen device
        self.cache_path = data_dir / "runtime.json"
        self.settings = settings
        self.factory = factory
        self.devices = devices
        self.models_dir = models_dir
        self.state = "pending"            # pending | benchmarking | ready | error
        self.progress = ""
        self.result: dict[str, Any] = {}
        self.error: str | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ settings / fingerprint
    def target_fps(self) -> float:
        try:
            value = float((self.settings.load() if self.settings else {}).get("detector_target_fps", DEFAULT_TARGET_FPS))
        except (TypeError, ValueError):
            value = DEFAULT_TARGET_FPS
        return min(MAX_TARGET, max(MIN_TARGET, value))

    def models(self) -> list[str]:
        return [m for m in MODEL_NAMES if (self.models_dir / f"{m}.onnx").is_file()]

    def fingerprint(self, devices: list[Device], target: float) -> str:
        import onnxruntime as ort
        blob = {"v": CACHE_VERSION, "ort": ort.__version__, "cpu": runtime.cpu_name(),
                "devices": [[d.key, d.name] for d in devices], "target": target, "headroom": HEADROOM,
                "models": {m: (self.models_dir / f"{m}.onnx").stat().st_size for m in self.models()},
                "fixed": os.environ.get("VMS_DETECTOR_MODEL", ""), "ep": os.environ.get("VMS_EP", "auto")}
        return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()[:16]

    # ------------------------------------------------------------------ public
    def start(self, force: bool = False, target: float | None = None) -> bool:
        """Run in a background thread (startup / re-run). False when one is already running."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            if self.state == "pending":
                begin_selection()          # first selection: get_detector() waits for it
            self.state, self.error, self.progress = "benchmarking", None, "Looking for GPUs / NPUs"
            self._thread = threading.Thread(target=self._run_safe, args=(force, target), name="runtime-select", daemon=True)
            self._thread.start()
            return True

    def disable(self) -> None:
        """VMS_AUTOSELECT=off: keep the default detector (yolox_nano, or VMS_DETECTOR_MODEL) on the CPU."""
        from .yolox import selection
        model, device = selection()
        self.state, self.result = "ready", {"model": model, "map": MAP.get(model), "device": device.label, "device_key": device.key,
                                            "ep": device.short, "source": "disabled", "results": [], "fallbacks": []}

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "progress": self.progress, "error": self.error, **self.result}

    # ------------------------------------------------------------------ work
    def _run_safe(self, force: bool, target: float | None) -> None:
        try:
            result = self.select(force=force, target=target)
            state = "ready"
        except Exception as exc:  # noqa: BLE001 — never leave the analytics without a detector
            log.exception("detector selection failed; using yolox_nano on the CPU")
            set_selection(MODEL_NAMES[0], cpu_device())
            result, state, self.error = {"model": MODEL_NAMES[0], "ep": "cpu", "device": cpu_device().label}, "error", str(exc)
        if self.after_select:
            self.progress = "Loading and testing every analytics model"
            try:
                result["self_test"] = self.after_select(_bench_frame(self.models_dir)[0])
            except Exception as exc:  # noqa: BLE001
                log.exception("self-test failed")
                result["self_test"] = [{"algorithm": "*", "ok": False, "error": str(exc)[:300]}]
        self.result, self.state, self.progress = result, state, ""

    def select(self, force: bool = False, target: float | None = None) -> dict[str, Any]:
        target = min(MAX_TARGET, max(MIN_TARGET, float(target))) if target is not None else self.target_fps()
        devices = self.devices()
        if not devices:
            raise RuntimeError("onnxruntime reports no execution provider")
        fp = self.fingerprint(devices, target)
        cached = self._load_cache()
        if not force and cached.get("fingerprint") == fp:
            chosen = next((d for d in devices if d.key == cached["device_key"]), None)
            if chosen is not None:
                self.progress = f"Loading {cached['model']} on {chosen.label}"
                try:
                    det = self.factory(cached["model"], chosen)
                    det.warmup()
                    set_selection(cached["model"], chosen, det)
                    return {**cached, "source": "cache"}             # latency_ms = the benchmark's median
                except Exception as exc:  # noqa: BLE001 — driver changed under us: benchmark again
                    log.warning("cached choice failed (%s); benchmarking", exc)
        result = self._benchmark(devices, target)
        result["fingerprint"] = fp
        self._save_cache(result)
        return {**result, "source": "benchmark"}

    def _benchmark(self, devices: list[Device], target: float) -> dict[str, Any]:
        budget_ms = 1000.0 * HEADROOM / target
        fixed = os.environ.get("VMS_DETECTOR_MODEL", "")
        ladder = [fixed] if fixed else self.models()
        if not ladder:
            raise FileNotFoundError(f"no YOLOX model in {self.models_dir} (run backend/scripts/setup.sh)")
        frame, ref_img, golden_ok = _bench_frame(self.models_dir)
        golden = runtime.golden() if golden_ok else {}             # different reference image → live CPU reference
        results: list[dict[str, Any]] = []
        fallbacks: list[dict[str, Any]] = []
        keep: dict[str, tuple[str, YoloxDetector]] = {}           # per device: its largest model meeting the target
        for dev in devices:
            for model in ladder:
                self.progress = f"Testing {model} on {dev.label}"
                try:
                    det = self.factory(model, dev)
                except Exception as exc:  # noqa: BLE001
                    fallbacks.append({"device": dev.label, "device_key": dev.key, "model": model, "reason": f"cannot load: {exc}"[:300]})
                    break
                reason = self._gate(det, model, golden, ref_img) if dev.short != "cpu" else None
                if reason:
                    fallbacks.append({"device": dev.label, "device_key": dev.key, "model": model, "reason": f"accuracy check failed: {reason}"})
                    break
                median, p90, runs = _time(det, frame)
                ok = median <= budget_ms
                results.append({"device": dev.label, "device_key": dev.key, "ep": dev.short, "model": model,
                                "map": MAP.get(model), "median_ms": round(median, 1), "p90_ms": round(p90, 1),
                                "fps": round(1000.0 / median, 1) if median > 0 else None, "runs": runs, "meets_target": ok})
                if not ok:
                    break                                          # larger models are slower still
                keep[dev.key] = (model, det)                       # replaces (releases) the smaller one
        if not results:
            raise RuntimeError("no device could run the detector: " + "; ".join(f["reason"] for f in fallbacks))
        meeting = [r for r in results if r["meets_target"]]
        rank = (lambda r: (ladder.index(r["model"]), -r["median_ms"]))
        best = max(meeting, key=rank) if meeting else min((r for r in results if r["model"] == ladder[0]), key=lambda r: r["median_ms"],
                                                           default=min(results, key=lambda r: r["median_ms"]))
        dev = next(d for d in devices if d.key == best["device_key"])
        kept = keep.get(dev.key)
        det = kept[1] if kept and kept[0] == best["model"] else None
        keep.clear()
        if det is None:
            det = self.factory(best["model"], dev)
        det.warmup()
        set_selection(best["model"], dev, det)
        return {"model": best["model"], "map": MAP.get(best["model"]), "device": dev.label, "device_key": dev.key, "ep": dev.short,
                "latency_ms": best["median_ms"], "target_fps": target, "budget_ms": round(budget_ms, 1),
                "meets_target": bool(meeting), "results": results, "fallbacks": fallbacks,
                "benchmarked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}

    def _gate(self, det: YoloxDetector, model: str, golden: dict[str, Any], ref_img: np.ndarray | None) -> str | None:
        if ref_img is None:
            return "reference image models/dog.jpg missing"
        expected = golden.get(model)
        if expected is None:                                       # no golden for this file: live CPU reference
            expected = self.factory(model, cpu_device()).detect(ref_img)
        return runtime.compare_detections(expected, det.detect(ref_img))

    # ------------------------------------------------------------------ cache
    def _load_cache(self) -> dict[str, Any]:
        try:
            return json.loads(self.cache_path.read_text())
        except (OSError, ValueError):
            return {}

    def _save_cache(self, result: dict[str, Any]) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(result, indent=1))
            tmp.replace(self.cache_path)
        except OSError:
            log.warning("could not write %s", self.cache_path)


def _bench_frame(models_dir: Path) -> tuple[np.ndarray, np.ndarray | None, bool]:
    """(640×360 benchmark frame — the ingest size, reference image or None, golden file matches that image)."""
    path = models_dir / "dog.jpg"
    img = cv2.imread(str(path)) if path.is_file() else None
    golden_ok = False
    if img is not None:
        try:
            want = json.loads(runtime.GOLDEN_PATH.read_text()).get("image_sha256")
        except (OSError, ValueError):
            want = None
        golden_ok = bool(want) and hashlib.sha256(path.read_bytes()).hexdigest() == want
    frame = cv2.resize(img, (640, 360)) if img is not None else np.full((360, 640, 3), 114, np.uint8)
    return frame, img, golden_ok


def _time(det: YoloxDetector, frame: np.ndarray) -> tuple[float, float, int]:
    for _ in range(WARMUP_RUNS):
        det.detect(frame)
    times: list[float] = []
    start = time.perf_counter()
    while len(times) < TIMED_RUNS and (len(times) < MIN_RUNS or time.perf_counter() - start < TIME_BUDGET_S):
        t = time.perf_counter()
        det.detect(frame)
        times.append((time.perf_counter() - t) * 1000.0)
    det.warm_ms = statistics.median(times)
    times.sort()
    return statistics.median(times), times[min(len(times) - 1, int(0.9 * len(times)))], len(times)
