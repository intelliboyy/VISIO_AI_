"""YOLOX ONNX detector (Apache-2.0, Megvii official 0.1.1rc0 exports) via ONNX Runtime on the device chosen at startup
(`runtime.py` discovers GPUs/NPUs, `autoselect.py` benchmarks and picks the model; CPU when nothing else works).

Pre/post-processing mirrors the official demo (demo/ONNXRuntime/onnx_inference.py and
yolox/utils/demo_utils.py):
* preproc: keep aspect, resize with INTER_LINEAR, pad bottom/right with 114 to the model's
  square input, BGR, CHW float32, NO mean/std normalisation (these exports were trained without it).
* output (1, N, 85): grid/stride decode → (cx, cy, w, h, obj, 80 class probs);
  score = obj × class prob; class-aware NMS.
* boxes are mapped back to the ORIGINAL frame and normalised to [0..1] (contract coordinates).
Detections are plain dicts: {"class", "class_id", "conf", "bbox": [x1, y1, x2, y2]}.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .runtime import Device, cpu_name, make_session

COCO_CLASSES = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
    "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard",
    "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
    "hair drier", "toothbrush",
)
MODELS_DIR = Path(os.environ.get("VMS_MODELS_DIR", Path(__file__).resolve().parents[2] / "models"))
# Used until the startup benchmark (autoselect.py) has chosen, and by tests/tools. VMS_DETECTOR_MODEL fixes the model.
DEFAULT_MODEL = os.environ.get("VMS_DETECTOR_MODEL", "yolox_nano")
# Ladder for the automatic choice: (name, COCO mAP 0.5:0.95 from the YOLOX model zoo). Same pre/post-processing.
LADDER = (("yolox_nano", 25.8), ("yolox_tiny", 32.8), ("yolox_s", 40.5), ("yolox_m", 46.9), ("yolox_l", 49.7))
MODEL_NAMES = tuple(name for name, _ in LADDER)


def preproc(img: np.ndarray, input_size: tuple[int, int]) -> tuple[np.ndarray, float]:
    """Official YOLOX preprocessing. Returns (CHW float32 tensor, ratio)."""
    h, w = input_size
    padded = np.full((h, w, 3), 114, dtype=np.uint8)
    r = min(h / img.shape[0], w / img.shape[1])
    resized = cv2.resize(img, (int(img.shape[1] * r), int(img.shape[0] * r)), interpolation=cv2.INTER_LINEAR)
    padded[: resized.shape[0], : resized.shape[1]] = resized
    return np.ascontiguousarray(padded.transpose(2, 0, 1), dtype=np.float32), r


def decode(outputs: np.ndarray, input_size: tuple[int, int], strides: tuple[int, ...] = (8, 16, 32)) -> np.ndarray:
    """Official demo_postprocess: grid offsets + stride for xy, exp × stride for wh. Works on a copy."""
    out = outputs.astype(np.float32, copy=True)
    grids, expanded = [], []
    for stride in strides:
        hsize, wsize = input_size[0] // stride, input_size[1] // stride
        xv, yv = np.meshgrid(np.arange(wsize), np.arange(hsize))
        grid = np.stack((xv, yv), 2).reshape(1, -1, 2)
        grids.append(grid)
        expanded.append(np.full((*grid.shape[:2], 1), stride))
    grid_all = np.concatenate(grids, 1)
    stride_all = np.concatenate(expanded, 1)
    if grid_all.shape[1] != out.shape[1]:
        raise ValueError(f"output has {out.shape[1]} anchors, expected {grid_all.shape[1]} for input {input_size}")
    out[..., :2] = (out[..., :2] + grid_all) * stride_all
    out[..., 2:4] = np.exp(out[..., 2:4]) * stride_all
    return out


def nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
    """Greedy NMS on xyxy boxes (same algorithm as the official numpy demo)."""
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1 + 1) * np.maximum(0.0, yy2 - yy1 + 1)
        iou = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[np.where(iou <= iou_thr)[0] + 1]
    return keep


def multiclass_nms(boxes: np.ndarray, scores: np.ndarray, nms_thr: float, score_thr: float) -> np.ndarray:
    """Class-aware NMS → rows of (x1, y1, x2, y2, score, class_id)."""
    rows = []
    for cls in np.nonzero((scores > score_thr).any(axis=0))[0]:    # skip classes with no candidate at all
        cls_scores = scores[:, cls]
        mask = cls_scores > score_thr
        if not mask.any():
            continue
        b, s = boxes[mask], cls_scores[mask]
        for i in nms(b, s, nms_thr):
            rows.append([*b[i], s[i], cls])
    return np.array(rows, dtype=np.float32).reshape(-1, 6)


_GRID_CACHE: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}


def _grids(input_size: tuple[int, int], strides: tuple[int, ...] = (8, 16, 32)) -> tuple[np.ndarray, np.ndarray]:
    """Anchor grid + stride per anchor, computed once per input size (same values as decode())."""
    if input_size not in _GRID_CACHE:
        grids, expanded = [], []
        for stride in strides:
            hsize, wsize = input_size[0] // stride, input_size[1] // stride
            xv, yv = np.meshgrid(np.arange(wsize), np.arange(hsize))
            grid = np.stack((xv, yv), 2).reshape(-1, 2).astype(np.float32)
            grids.append(grid)
            expanded.append(np.full((grid.shape[0], 1), stride, np.float32))
        _GRID_CACHE[input_size] = (np.concatenate(grids, 0), np.concatenate(expanded, 0))
    return _GRID_CACHE[input_size]


def postprocess(raw: np.ndarray, input_size: tuple[int, int], ratio: float, frame_wh: tuple[int, int],
                score_thr: float, nms_thr: float, class_ids: set[int] | None = None,
                names: tuple[str, ...] = COCO_CLASSES) -> list[dict[str, Any]]:
    """Same result as the reference path (decode → obj×cls → class-aware NMS), less work:
    only the requested classes are scored and only anchors that can pass the threshold are decoded."""
    out = raw[0]
    grid, stride = _grids(input_size)
    if grid.shape[0] != out.shape[0]:
        raise ValueError(f"output has {out.shape[0]} anchors, expected {grid.shape[0]} for input {input_size}")
    cls = np.array(sorted(class_ids), dtype=np.intp) if class_ids is not None else np.arange(out.shape[1] - 5)
    scores = out[:, 4:5] * out[:, 5 + cls]                         # (N, K) only wanted classes
    keep = scores.max(axis=1) > score_thr                           # anchors that can produce a detection
    if not keep.any():
        return []
    sel, scores, g, st = out[keep], scores[keep], grid[keep], stride[keep]
    cx = (sel[:, 0] + g[:, 0]) * st[:, 0]
    cy = (sel[:, 1] + g[:, 1]) * st[:, 0]
    w = np.exp(sel[:, 2]) * st[:, 0]
    h = np.exp(sel[:, 3]) * st[:, 0]
    boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1) / ratio
    full = np.zeros((boxes.shape[0], out.shape[1] - 5), np.float32)  # NMS per class on the kept anchors only
    full[:, cls] = scores
    dets = multiclass_nms(boxes, full, nms_thr, score_thr)
    fw, fh = frame_wh
    out = []
    for x1, y1, x2, y2, score, cls in dets:
        bbox = [float(np.clip(x1 / fw, 0, 1)), float(np.clip(y1 / fh, 0, 1)), float(np.clip(x2 / fw, 0, 1)), float(np.clip(y2 / fh, 0, 1))]
        if bbox[2] - bbox[0] <= 0 or bbox[3] - bbox[1] <= 0:
            continue
        out.append({"class": names[int(cls)] if int(cls) < len(names) else f"class_{int(cls)}", "class_id": int(cls), "conf": round(float(score), 4), "bbox": [round(v, 4) for v in bbox]})
    out.sort(key=lambda d: d["conf"], reverse=True)
    return out


@dataclass
class YoloxDetector:
    model: str = DEFAULT_MODEL
    threads: int = int(os.environ.get("VMS_DETECTOR_THREADS", "2"))
    score_thr: float = 0.3
    nms_thr: float = 0.45
    session: Any = field(default=None, repr=False)
    input_size: tuple[int, int] = (0, 0)
    input_name: str = ""
    timings: dict[str, float] = field(default_factory=dict)
    warm_ms: float | None = None               # mean detect() time from warm-up (capacity estimate before any session)
    device: Device | None = None               # None → CPU
    _run_lock: Any = field(default_factory=threading.Lock, repr=False)   # DirectML sessions must not run concurrently

    def __post_init__(self) -> None:
        path = Path(self.model) if str(self.model).endswith(".onnx") else MODELS_DIR / f"{self.model}.onnx"
        if not path.is_file():
            raise FileNotFoundError(f"model not found: {path} (run backend/scripts/setup.sh)")
        self.device = self.device or cpu_device()
        # Thread spinning ON (ORT default) measured best for detection capacity (nano: 55 vs 61 ms back-to-back).
        # VMS_ORT_SPINNING=0 frees ~10–15 % CPU per inference for ingest-heavy boxes at ~8 % lower peak capacity.
        self.session = make_session(path, self.device, threads=self.threads, cache_dir=_cache_dir())
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.input_size = (int(inp.shape[2]), int(inp.shape[3]))
        self.model = path.stem

    def warmup(self, runs: int = 3) -> float:
        """Spec: warm models up so the first real frame is not slow. Returns mean ms."""
        frame = np.full((360, 640, 3), 114, np.uint8)
        self.detect(frame)                       # first run pays one-time allocation costs
        start = time.perf_counter()
        for _ in range(runs):
            self.detect(frame)
        self.warm_ms = (time.perf_counter() - start) * 1000 / runs
        return self.warm_ms

    def info(self) -> dict[str, Any]:
        return {"name": self.model, "input": list(self.input_size), "threads": self.threads, "warm_ms": None if self.warm_ms is None else round(self.warm_ms, 1),
                "score_thr": self.score_thr, "nms_thr": self.nms_thr, "runtime": f"onnxruntime-{self.device.short}" if self.device else "onnxruntime-cpu",
                "device": self.device.label if self.device else "CPU"}

    def raw(self, tensor: np.ndarray) -> np.ndarray:
        with self._run_lock:
            return self.session.run(None, {self.input_name: tensor[None, :, :, :]})[0]

    def detect(self, frame: np.ndarray, class_ids: set[int] | None = None, score_thr: float | None = None) -> list[dict[str, Any]]:
        t0 = time.perf_counter()
        tensor, ratio = preproc(frame, self.input_size)
        t1 = time.perf_counter()
        raw = self.raw(tensor)                     # ORT releases the GIL here
        t2 = time.perf_counter()
        dets = postprocess(raw, self.input_size, ratio, (frame.shape[1], frame.shape[0]),
                           self.score_thr if score_thr is None else score_thr, self.nms_thr, class_ids)
        t3 = time.perf_counter()
        self.timings = {"pre_ms": (t1 - t0) * 1000, "infer_ms": (t2 - t1) * 1000, "post_ms": (t3 - t2) * 1000}
        return dets


_shared: dict[tuple[str, str], YoloxDetector] = {}
_lock = threading.Lock()
# The startup benchmark (autoselect.py) sets the model + device; until it runs, nano on the CPU (tests, tools).
_selection: dict[str, Any] = {"model": DEFAULT_MODEL, "device": None}
_selection_ready = threading.Event()
_selection_ready.set()


def cpu_device() -> Device:
    return Device("CPUExecutionProvider", 0, cpu_name())


def _cache_dir() -> Path:
    return Path(os.environ.get("VMS_DATA_DIR", Path(__file__).resolve().parents[2] / "data")) / "ort_cache"


def begin_selection() -> None:
    """Mark the startup benchmark as pending; inference keeps using its current detector until selection completes."""
    _selection_ready.clear()


def set_selection(model: str, device: Device | None, detector: YoloxDetector | None = None) -> None:
    """Switch the default detector (startup choice or a re-run benchmark). Running analyses pick it up on their next
    frame; detectors of the previous choice are released."""
    with _lock:
        _selection["model"], _selection["device"] = model, device
        if detector is not None:
            _shared[(model, (device or cpu_device()).key)] = detector
        keep = (device or cpu_device()).key
        for key in [k for k in _shared if k[1] != keep]:
            del _shared[key]
    _selection_ready.set()


def selection() -> tuple[str, Device]:
    return _selection["model"], _selection["device"] or cpu_device()


def get_detector(model: str | None = None) -> YoloxDetector:
    """Models are loaded ONCE per process and shared by every camera (spec). No `model` = the automatically chosen
    one (nano on CPU until the startup benchmark chooses a faster device/model). All models run on the chosen device;
    falls back to the CPU."""
    with _lock:                                      # model + device read together (a re-run benchmark may swap them)
        model = model or _selection["model"]
        device = _selection["device"] or cpu_device()
        key = (model, device.key)
        if key not in _shared:
            try:
                detector = YoloxDetector(model=model, device=device)
            except FileNotFoundError:
                raise
            except Exception:  # noqa: BLE001 — e.g. a provider that cannot run this model: CPU instead
                if device.short == "cpu":
                    raise
                detector = YoloxDetector(model=model, device=cpu_device())
            detector.warmup()
            _shared[key] = detector
        return _shared[key]


def detector_warm_ms() -> float | None:
    """Warm-up time of the chosen detector for cost estimates. Never waits for the startup benchmark (None while it
    runs — callers use their default); afterwards loads the detector if needed, as before."""
    if not _selection_ready.is_set():
        return None
    return get_detector().warm_ms


def loaded_detectors() -> list[dict[str, Any]]:
    return [d.info() for d in list(_shared.values())]


def class_ids_for(names: list[str]) -> set[int]:
    unknown = [n for n in names if n not in COCO_CLASSES]
    if unknown:
        raise ValueError(f"not COCO classes: {unknown}")
    return {COCO_CLASSES.index(n) for n in names}
