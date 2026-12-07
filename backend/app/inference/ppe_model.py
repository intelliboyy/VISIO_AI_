"""PPE (personal protective equipment) ONNX detector wrapper — YOLOv8-style head only.

No model ships with the repository (the licence decision is made outside this module). The wrapper accepts any
YOLOv8/11 PPE detector exported to ONNX with output (1, 4 + C, N), plus a REQUIRED sidecar `<model>.classes.json`
(a JSON list of the C class names in output order, e.g. ["Hardhat", "NO-Hardhat", "Safety Vest", ...]).

Model location: env `VMS_PPE_MODEL` (a .onnx file or a directory holding one) else `<models dir>/ppe*.onnx`
(models dir = env `VMS_MODELS_DIR` or backend/models). `VMS_PPE_MODEL=synthetic` selects `SyntheticPpeDetector` — a
colour-blob stand-in for tests and demos only; it is never chosen automatically.

`get_ppe_detector().detect(img, score_thr)` returns dicts `{"class", "class_id", "conf", "bbox"}` (bbox normalised to
the image passed in, same format as the shared detector). The plugin runs it on a person's body crop.
`canonical(name)` maps a model class name to `(item, positive)`; names it does not know are ignored by the plugin.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .fire_smoke_model import postprocess_v8, preproc_v8

SYNTHETIC = "synthetic"
ITEMS = ("helmet", "vest", "gloves", "shoes", "goggles", "mask")
ITEM_LABELS = {"helmet": "helmet", "vest": "vest", "gloves": "gloves", "shoes": "safety shoes", "goggles": "goggles", "mask": "mask"}

_SYNONYMS: dict[str, tuple[str, ...]] = {
    "helmet": ("helmet", "hardhat", "hard hat", "safety helmet"),
    "vest": ("vest", "safety vest", "hi vis", "high vis", "reflective vest", "hi vis vest", "high vis vest"),
    "gloves": ("glove", "gloves", "safety glove", "safety gloves"),
    "shoes": ("shoe", "shoes", "boot", "boots", "safety shoe", "safety shoes", "safety boot", "safety boots"),
    "goggles": ("goggles", "safety goggles", "safety glasses", "glasses", "eye protection"),
    "mask": ("mask", "face mask", "respirator"),
}
_LOOKUP = {name: item for item, names in _SYNONYMS.items() for name in names}
_NEGATIVE = re.compile(r"^(?:no|without)\s+(.+)$")


def canonical(name: str) -> tuple[str, bool] | None:
    """Model class name → (item, positive), e.g. "NO-Hardhat" → ("helmet", False); None for names that are not PPE."""
    if not isinstance(name, str):
        return None
    text = " ".join(re.split(r"[-_\s]+", name.strip().lower())).strip()
    positive = True
    m = _NEGATIVE.match(text)
    if m:
        positive, text = False, m.group(1)
    item = _LOOKUP.get(text)
    return (item, positive) if item else None


def _models_dir() -> Path:
    return Path(os.environ.get("VMS_MODELS_DIR", Path(__file__).resolve().parents[2] / "models"))


def _is_synthetic() -> bool:
    return os.environ.get("VMS_PPE_MODEL", "").strip().lower() == SYNTHETIC


def find_model_path() -> Path:
    """The PPE .onnx file: env VMS_PPE_MODEL (file or directory) else models/ppe*.onnx. FileNotFoundError if absent."""
    explicit = os.environ.get("VMS_PPE_MODEL", "").strip()
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
        if p.is_dir():
            onnxs = sorted(p.glob("*.onnx"))
            if onnxs:
                return onnxs[0]
        raise FileNotFoundError(f"PPE model not found at {p} (set VMS_PPE_MODEL to a .onnx file or a directory containing one)")
    found = sorted(_models_dir().glob("ppe*.onnx"))
    if found:
        return found[0]
    raise FileNotFoundError("no PPE ONNX model found (place ppe.onnx and ppe.classes.json in the models directory, or set VMS_PPE_MODEL)")


def sidecar_path(model: Path) -> Path:
    return model.with_suffix(".classes.json")


def load_class_names(model: Path) -> tuple[str, ...]:
    """Class names from the REQUIRED sidecar `<model>.classes.json` (a non-empty JSON list of strings)."""
    side = sidecar_path(model)
    if not side.is_file():
        raise FileNotFoundError(f"PPE class-name file missing: {side} (a JSON list of the model's class names in output order)")
    names = json.loads(side.read_text())
    if not (isinstance(names, list) and names and all(isinstance(n, str) for n in names)):
        raise ValueError(f"{side} must contain a non-empty JSON list of class names")
    return tuple(names)


def model_items(names: tuple[str, ...]) -> dict[str, dict[str, bool]]:
    """{item: {"positive": bool, "negative": bool}} — which PPE classes the model can output."""
    out: dict[str, dict[str, bool]] = {}
    for n in names:
        c = canonical(n)
        if c:
            out.setdefault(c[0], {"positive": False, "negative": False})["positive" if c[1] else "negative"] = True
    return out


def _signature(path: Path) -> tuple:
    """(mtime, size) of the model and its class file: a failed load is retried only when one of them changes."""
    sig = []
    for f in (path, sidecar_path(path)):
        try:
            st = f.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


_failed: dict[str, tuple[tuple, str]] = {}


def model_available() -> tuple[bool, str]:
    """(True, model path or "synthetic") when a usable model + class file exist, else (False, reason). Loads nothing."""
    if _is_synthetic():
        return True, SYNTHETIC
    try:
        path = find_model_path()
        load_class_names(path)
        failed = _failed.get(str(path))
        if failed and failed[0] == _signature(path):
            return False, f"PPE model could not be loaded: {failed[1]}"
        return True, str(path)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        return False, str(exc)


class PpeDetector:
    """One ONNX Runtime session on a person crop. YOLOv8 head (1, 4 + C, N) only."""

    nms_thr = 0.45

    def __init__(self, path: Path | None = None, threads: int | None = None) -> None:
        from .runtime import make_session
        from .yolox import cpu_device, selection
        path = path or find_model_path()
        self.model = str(path)
        self.names = load_class_names(path)                       # FileNotFoundError without the sidecar
        self.threads = threads or int(os.environ.get("VMS_PPE_THREADS", "2"))
        device = selection()[1]
        try:
            self.session = make_session(path, device, threads=self.threads)
        except Exception:  # noqa: BLE001 — this model may not run on the chosen device: CPU
            device = cpu_device()
            self.session = make_session(path, device, threads=self.threads)
        self.runtime = f"onnxruntime-{device.short}"
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.input_size = (int(inp.shape[2]), int(inp.shape[3]))
        shape = self.session.get_outputs()[0].shape
        if not (len(shape) == 3 and isinstance(shape[1], int) and shape[1] == 4 + len(self.names)):
            raise ValueError(f"PPE model output {shape} is not a YOLOv8 head (1, {4 + len(self.names)}, N) for the {len(self.names)} "
                             f"classes in {sidecar_path(path).name}; only YOLOv8/11-style exports are supported")
        self.items = model_items(self.names)
        self.warm_ms: float | None = None
        self.timings: dict[str, float] = {}

    def warmup(self, runs: int = 2) -> float:
        frame = np.full((self.input_size[0], self.input_size[1], 3), 114, np.uint8)
        self.detect(frame)
        t = time.perf_counter()
        for _ in range(runs):
            self.detect(frame)
        self.warm_ms = (time.perf_counter() - t) * 1000 / runs
        return self.warm_ms

    def detect(self, img: np.ndarray, score_thr: float = 0.35) -> list[dict[str, Any]]:
        t0 = time.perf_counter()
        tensor, ratio, pad = preproc_v8(img, self.input_size)
        raw = self.session.run(None, {self.input_name: tensor[None]})[0]
        t1 = time.perf_counter()
        dets = postprocess_v8(raw[0], ratio, pad, (img.shape[1], img.shape[0]), score_thr, self.nms_thr, self.names)
        self.timings = {"infer_ms": (t1 - t0) * 1000, "post_ms": (time.perf_counter() - t1) * 1000}
        return dets

    def info(self) -> dict[str, Any]:
        return {"name": Path(self.model).stem, "input": list(self.input_size), "threads": self.threads, "runtime": self.runtime,
                "warm_ms": None if self.warm_ms is None else round(self.warm_ms, 1), "classes": list(self.names)}


class SyntheticPpeDetector:
    """TEST / DEMO ONLY (VMS_PPE_MODEL=synthetic): finds flat colour blobs. Pure yellow (BGR 0,255,255) → "Hardhat",
    pure orange (0,128,255) → "Safety Vest", pure magenta (255,0,255) → "NO-Hardhat". Never selected automatically."""

    COLORS = {"Hardhat": (0, 255, 255), "Safety Vest": (0, 128, 255), "NO-Hardhat": (255, 0, 255)}
    MIN_AREA_PX = 12
    TOLERANCE = 12                     # video compression moves 'pure' colours by a few levels
    model = SYNTHETIC
    runtime = "synthetic"
    names = tuple(COLORS)
    items = model_items(tuple(COLORS))
    warm_ms = 0.0

    def detect(self, img: np.ndarray, score_thr: float = 0.35) -> list[dict[str, Any]]:
        h, w = img.shape[:2]
        dets: list[dict[str, Any]] = []
        for cid, (name, bgr) in enumerate(self.COLORS.items()):
            lo, hi = np.clip(np.array(bgr) - self.TOLERANCE, 0, 255), np.clip(np.array(bgr) + self.TOLERANCE, 0, 255)
            mask = cv2.inRange(img, lo.astype(np.uint8), hi.astype(np.uint8))
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for c in contours:
                x, y, bw, bh = cv2.boundingRect(c)
                if bw * bh >= self.MIN_AREA_PX and 0.9 >= score_thr:
                    dets.append({"class": name, "class_id": cid, "conf": 0.9,
                                 "bbox": [round(x / w, 4), round(y / h, 4), round((x + bw) / w, 4), round((y + bh) / h, 4)]})
        dets.sort(key=lambda d: (d["bbox"][1], d["bbox"][0]))
        return dets


_shared: dict[str, Any] = {}
_lock = threading.Lock()


def get_ppe_detector() -> Any:
    """The PPE detector, loaded ONCE per process (never per frame)."""
    key = SYNTHETIC if _is_synthetic() else str(find_model_path())
    with _lock:
        if key not in _shared:
            if key == SYNTHETIC:
                _shared[key] = SyntheticPpeDetector()
            else:
                sig = _signature(Path(key))
                failed = _failed.get(key)
                if failed and failed[0] == sig:               # a broken model is not rebuilt on every frame
                    raise RuntimeError(f"PPE model could not be loaded: {failed[1]}")
                try:
                    det = PpeDetector(Path(key))
                    det.warmup()
                except Exception as exc:  # noqa: BLE001 — remembered until the files change
                    _failed[key] = (sig, f"{type(exc).__name__}: {exc}"[:300])
                    raise
                _failed.pop(key, None)
                _shared[key] = det
        return _shared[key]


def loaded_detectors() -> list[dict[str, Any]]:
    return [d.info() for d in _shared.values() if isinstance(d, PpeDetector)]
