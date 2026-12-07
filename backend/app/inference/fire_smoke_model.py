"""Fire & smoke ONNX detector wrapper (contract §6.2, Option B: pre-trained ONNX).

Smallest possible plumbing: a single ONNX Runtime session per process, limited
intra-op threads, warm-up at startup, preallocated letterbox buffer.

Exposes ``get_fire_smoke_detector().detect(frame, score_thr=0.1)`` returning the
same detection dict format as the shared detector with classes ``fire``/``smoke``,
plus ``det["feat"]["color_ratio"]`` for fire boxes (HSV red/orange/yellow share).

The model path is configurable via ``VMS_FIRE_SMOKE_MODEL`` (a .onnx file or a
directory containing one). If no model file is found, ``get_fire_smoke_detector``
raises FileNotFoundError with a clear message — the plugin's ``infer()`` then
surfaces that so the session can degrade gracefully rather than silently emit
detections.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .yolox import _grids, multiclass_nms, postprocess, preproc

# Classes emitted by the fire/smoke model.
FIRE_SMOKE_CLASSES = ("fire", "smoke")

# Where to look for the model: a .onnx file or a directory containing one.
MODEL_PATH = Path(
    os.environ.get("VMS_FIRE_SMOKE_MODEL", "")
) if os.environ.get("VMS_FIRE_SMOKE_MODEL") else None

# Default input size: 416 for CPU-only, 640 when a GPU is available.
DEFAULT_INPUT_SIZE = (416, 416)


def _find_model_path() -> Path:
    """Resolve the fire/smoke ONNX model path from env or bundled candidates."""
    explicit = MODEL_PATH
    if explicit:
        if explicit.is_file():
            return explicit
        if explicit.is_dir():
            onnxs = list(explicit.glob("*.onnx"))
            if onnxs:
                return sorted(onnxs)[0]
        raise FileNotFoundError(
            f"fire/smoke model not found at {explicit} "
            f"(set VMS_FIRE_SMOKE_MODEL to a .onnx file or directory)"
        )
    # Fallback: look next to this file and in the models dir.
    here = Path(__file__).resolve().parent
    for cand in [here / "fire_smoke.onnx", here / "fire_smoke_s.onnx"]:
        if cand.is_file():
            return cand
    models_dir = Path(os.environ.get("VMS_MODELS_DIR", Path(__file__).resolve().parents[2] / "models"))
    for cand in [models_dir / "fire_smoke.onnx", models_dir / "fire_smoke_s.onnx"]:
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        "no fire/smoke ONNX model found (set VMS_FIRE_SMOKE_MODEL or place "
        "fire_smoke.onnx in the models directory)"
    )


def class_names(model_path: Path) -> tuple[str, ...]:
    """Class names in output order: `<model>.classes.json` (a JSON list) next to the model, else ("fire", "smoke")."""
    sidecar = model_path.with_suffix(".classes.json")
    if sidecar.is_file():
        names = json.loads(sidecar.read_text())
        if isinstance(names, list) and all(isinstance(n, str) for n in names) and names:
            return tuple(names)
        raise ValueError(f"{sidecar} must contain a non-empty JSON list of class names")
    return FIRE_SMOKE_CLASSES


def color_ratio_hsv(frame: np.ndarray, bbox_px: list[float]) -> float:
    """Share of bright, saturated flame-coloured pixels (red, orange, yellow) inside a PIXEL bbox (0..1).

    OpenCV hue is 0..180: red ≈ 0–10 and 170–180, orange ≈ 10–20, yellow ≈ 20–35. Used only as an extra gate."""
    x1, y1, x2, y2 = (int(round(v)) for v in bbox_px)
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(frame.shape[1], x2), min(frame.shape[0], y2)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    hsv = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    mask = ((hue <= 35) | (hue >= 170)) & (sat >= 70) & (val >= 150)
    return float(mask.mean())


def preproc_v8(img: np.ndarray, input_size: tuple[int, int]) -> tuple[np.ndarray, float, tuple[float, float]]:
    """Ultralytics YOLOv8/11 preprocessing: letterbox CENTRED with grey 114, RGB, scaled to 0..1, CHW float32.
    Returns (tensor, ratio, (pad_x, pad_y))."""
    h, w = input_size
    r = min(h / img.shape[0], w / img.shape[1])
    nw, nh = int(round(img.shape[1] * r)), int(round(img.shape[0] * r))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    pad_x, pad_y = (w - nw) / 2, (h - nh) / 2
    top, left = int(round(pad_y - 0.1)), int(round(pad_x - 0.1))
    canvas = np.full((h, w, 3), 114, dtype=np.uint8)
    canvas[top:top + nh, left:left + nw] = resized
    tensor = canvas[:, :, ::-1].transpose(2, 0, 1).astype(np.float32) / 255.0
    return np.ascontiguousarray(tensor), r, (float(left), float(top))


def postprocess_v8(out: np.ndarray, ratio: float, pad: tuple[float, float], frame_wh: tuple[int, int], score_thr: float,
                   nms_thr: float, names: tuple[str, ...]) -> list[dict[str, Any]]:
    """YOLOv8/11 head (4 + classes, anchors): rows (cx, cy, w, h, class scores…) in input pixels, no objectness."""
    rows = out.T
    scores = rows[:, 4:]
    keep = scores.max(axis=1) > score_thr
    if not keep.any():
        return []
    sel, scores = rows[keep], scores[keep]
    cx, cy = sel[:, 0] - pad[0], sel[:, 1] - pad[1]
    boxes = np.stack([cx - sel[:, 2] / 2, cy - sel[:, 3] / 2, cx + sel[:, 2] / 2, cy + sel[:, 3] / 2], axis=1) / ratio
    fw, fh = frame_wh
    dets = []
    for x1, y1, x2, y2, score, cls in multiclass_nms(boxes, scores, nms_thr, score_thr):
        bbox = [float(np.clip(x1 / fw, 0, 1)), float(np.clip(y1 / fh, 0, 1)), float(np.clip(x2 / fw, 0, 1)), float(np.clip(y2 / fh, 0, 1))]
        if bbox[2] - bbox[0] <= 0 or bbox[3] - bbox[1] <= 0:
            continue
        dets.append({"class": names[int(cls)] if int(cls) < len(names) else f"class_{int(cls)}", "class_id": int(cls),
                     "conf": round(float(score), 4), "bbox": [round(v, 4) for v in bbox]})
    dets.sort(key=lambda d: d["conf"], reverse=True)
    return dets


def postprocess_decoded(out: np.ndarray, ratio: float, frame_wh: tuple[int, int], score_thr: float, nms_thr: float,
                        names: tuple[str, ...]) -> list[dict[str, Any]]:
    """Models exported WITH box decoding: rows (cx, cy, w, h, obj, cls…) in input pixels → normalised detections."""
    scores = out[:, 4:5] * out[:, 5:]
    keep = scores.max(axis=1) > score_thr
    if not keep.any():
        return []
    sel, scores = out[keep], scores[keep]
    boxes = np.stack([sel[:, 0] - sel[:, 2] / 2, sel[:, 1] - sel[:, 3] / 2,
                      sel[:, 0] + sel[:, 2] / 2, sel[:, 1] + sel[:, 3] / 2], axis=1) / ratio      # → frame pixels
    fw, fh = frame_wh
    dets = []
    for x1, y1, x2, y2, score, cls in multiclass_nms(boxes, scores, nms_thr, score_thr):
        bbox = [float(np.clip(x1 / fw, 0, 1)), float(np.clip(y1 / fh, 0, 1)), float(np.clip(x2 / fw, 0, 1)), float(np.clip(y2 / fh, 0, 1))]
        if bbox[2] - bbox[0] <= 0 or bbox[3] - bbox[1] <= 0:
            continue
        dets.append({"class": names[int(cls)] if int(cls) < len(names) else f"class_{int(cls)}", "class_id": int(cls),
                     "conf": round(float(score), 4), "bbox": [round(v, 4) for v in bbox]})
    dets.sort(key=lambda d: d["conf"], reverse=True)
    return dets


@dataclass
class FireSmokeDetector:
    model: str = ""
    threads: int = int(os.environ.get("VMS_FIRE_SMOKE_THREADS", "2"))
    score_thr: float = 0.3
    nms_thr: float = 0.45
    session: Any = field(default=None, repr=False)
    input_size: tuple[int, int] = DEFAULT_INPUT_SIZE
    input_name: str = ""
    names: tuple[str, ...] = FIRE_SMOKE_CLASSES
    timings: dict[str, float] = field(default_factory=dict)
    warm_ms: float | None = None
    runtime: str = "onnxruntime-cpu"
    family: str = "yolox"                    # "yolox" (N, 5+C) or "yolov8" (4+C, N) — from the output shape

    def __post_init__(self) -> None:
        from .runtime import make_session
        from .yolox import cpu_device, selection

        path = _find_model_path()
        self.model = str(path)
        self.names = class_names(path)
        # same device as the main detector (chosen at startup); CPU when this model cannot run there
        _, device = selection()
        try:
            self.session = make_session(path, device, threads=self.threads)
        except Exception:  # noqa: BLE001
            device = cpu_device()
            self.session = make_session(path, device, threads=self.threads)
        self.runtime = f"onnxruntime-{device.short}"
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.input_size = (int(inp.shape[2]), int(inp.shape[3]))
        out_shape = self.session.get_outputs()[0].shape
        if len(out_shape) == 3 and isinstance(out_shape[1], int) and out_shape[1] == 4 + len(self.names):
            self.family = "yolov8"

    def warmup(self, runs: int = 3) -> float:
        """Warm the model up so the first real frame is not slow."""
        frame = np.full((self.input_size[1], self.input_size[0], 3), 114, np.uint8)
        self.detect(frame)  # first run pays one-time allocation costs
        start = time.perf_counter()
        for _ in range(runs):
            self.detect(frame)
        self.warm_ms = (time.perf_counter() - start) * 1000 / runs
        return self.warm_ms

    def info(self) -> dict[str, Any]:
        return {
            "name": Path(self.model).stem if self.model else "",
            "input": list(self.input_size),
            "threads": self.threads,
            "warm_ms": None if self.warm_ms is None else round(self.warm_ms, 1),
            "score_thr": self.score_thr,
            "nms_thr": self.nms_thr,
            "runtime": self.runtime,
            "classes": list(self.names),
        }

    def raw(self, tensor: np.ndarray) -> np.ndarray:
        return self.session.run(None, {self.input_name: tensor[None, :, :, :]})[0]

    def detect(self, frame: np.ndarray, score_thr: float | None = None) -> list[dict[str, Any]]:
        """Detections in the shared-detector format (normalised bbox) + feat.color_ratio for fire boxes."""
        thr = self.score_thr if score_thr is None else score_thr
        t0 = time.perf_counter()
        frame_wh = (frame.shape[1], frame.shape[0])
        if self.family == "yolov8":
            tensor, ratio, pad = preproc_v8(frame, self.input_size)
        else:
            tensor, ratio = preproc(frame, self.input_size)
        raw = self.raw(tensor)
        t1 = time.perf_counter()
        out = raw[0] if raw.ndim == 3 else raw
        if self.family == "yolov8":
            dets = postprocess_v8(out, ratio, pad, frame_wh, thr, self.nms_thr, self.names)
        elif out.shape[0] == _grids(self.input_size)[0].shape[0]:          # raw YOLOX head → decode like the shared detector
            dets = postprocess(out[None], self.input_size, ratio, frame_wh, thr, self.nms_thr, names=self.names)
        else:                                                               # exported with decoding
            dets = postprocess_decoded(out, ratio, frame_wh, thr, self.nms_thr, self.names)
        for d in dets:
            if d["class"] == "fire":
                x1, y1, x2, y2 = d["bbox"]
                d["feat"] = {"color_ratio": round(color_ratio_hsv(frame, [x1 * frame_wh[0], y1 * frame_wh[1], x2 * frame_wh[0], y2 * frame_wh[1]]), 4)}
        self.timings = {"pre_ms": 0.0, "infer_ms": (t1 - t0) * 1000, "post_ms": (time.perf_counter() - t1) * 1000}
        return dets


def model_available() -> tuple[bool, str]:
    """(True, path) when a fire/smoke model file exists, else (False, reason) — no model is loaded."""
    try:
        return True, str(_find_model_path())
    except FileNotFoundError as exc:
        return False, str(exc)


_shared: dict[str, FireSmokeDetector] = {}
_lock = threading.Lock()


def get_fire_smoke_detector(model: str = "") -> FireSmokeDetector:
    """Fire/smoke detector loaded ONCE per process (spec: never load a model per frame)."""
    key = model or "default"
    with _lock:
        if key not in _shared:
            detector = FireSmokeDetector(model=key)
            detector.warmup()
            _shared[key] = detector
        return _shared[key]


def loaded_detectors() -> list[dict[str, Any]]:
    return [d.info() for d in _shared.values()]
