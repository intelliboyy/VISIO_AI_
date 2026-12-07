"""Thin swappable wrapper for Ultralytics pose inference."""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

DEFAULT_WEIGHTS = "yolo11s-pose.pt"
RETRY_AFTER_S = 60.0          # a failed load is retried at most this often (never once per frame)
_BACKEND_DIR = Path(__file__).resolve().parents[2]


@dataclass
class Persons:
    kp: np.ndarray
    kc: np.ndarray
    boxes: np.ndarray


def _empty() -> Persons:
    return Persons(
        np.zeros((0, 17, 2), dtype=np.float32),
        np.zeros((0, 17), dtype=np.float32),
        np.zeros((0, 4), dtype=np.float32),
    )


def resolve_weights(weights: str | None) -> str:
    """A bare weights name is looked up in the models dir and the backend dir, so the result does not depend on the
    working directory (desktop build, service). Unknown names are returned unchanged (Ultralytics may download them)."""
    name = (weights or os.environ.get("VMS_SEAT_POSE_MODEL") or DEFAULT_WEIGHTS).strip()
    path = Path(name)
    if path.is_absolute() or path.exists():
        return str(path.resolve())
    models_dir = Path(os.environ.get("VMS_MODELS_DIR", _BACKEND_DIR / "models"))
    for candidate in (models_dir / name, _BACKEND_DIR / name):
        if candidate.exists():
            return str(candidate)
    return name


class PoseModel:
    """Lazy-load YOLO pose weights; falls back safely when no model is installed. Thread safe (one predict at a time)."""

    def __init__(
        self,
        weights: str | None = None,
        imgsz: int = 960,
        conf: float = 0.35,
        device: Any = 0,
        half: bool = True,
    ) -> None:
        self.weights = resolve_weights(weights)
        self.imgsz = imgsz
        self.conf = conf
        self.device = device
        self.half = half
        self._model: Any | None = None
        self._lock = threading.Lock()
        self._failed_at: float | None = None
        self.load_error: str | None = None
        self.last_ms: float | None = None

    @property
    def available(self) -> bool:
        return self._model is not None

    def _predict(self, frame: np.ndarray, imgsz: int) -> Any:
        kwargs: dict[str, Any] = {"imgsz": imgsz, "conf": self.conf, "device": self.device, "verbose": False}
        if self.half:                       # passing half=False only triggers a deprecation warning on every call
            kwargs["half"] = True
        return self._model.predict(frame, **kwargs)

    def _load_locked(self) -> bool:
        if self._model is not None:
            return True
        if self._failed_at is not None and time.monotonic() - self._failed_at < RETRY_AFTER_S:
            return False
        try:
            from ultralytics import YOLO

            try:
                self._model = YOLO(self.weights)
                self._predict(np.zeros((32, 32, 3), dtype=np.uint8), 32)
            except Exception as device_exc:
                if str(self.device).lower() not in ("", "cpu"):
                    log.warning("seat pose device %s unavailable; falling back to CPU", self.device)
                    self.device = "cpu"
                    self.half = False
                    self._model = YOLO(self.weights)
                    self._predict(np.zeros((32, 32, 3), dtype=np.uint8), 32)
                else:
                    raise device_exc
            self._failed_at, self.load_error = None, None
            log.info("seat pose model loaded: %s on %s", self.weights, self.device)
            return True
        except Exception as exc:  # noqa: BLE001 - pose is optional; detector must remain usable
            self._model = None
            self._failed_at = time.monotonic()
            self.load_error = str(exc)
            log.warning("seat pose model unavailable (%s): using person-box fallback, retry in %.0f s", exc, RETRY_AFTER_S)
            return False

    def load(self) -> bool:
        with self._lock:
            return self._load_locked()

    def infer(self, frame: np.ndarray) -> Persons:
        with self._lock:
            if not self._load_locked():
                return _empty()
            started = time.perf_counter()
            try:
                result = self._predict(frame, self.imgsz)[0]
            except Exception as exc:  # noqa: BLE001 - one bad frame must not stop analytics
                log.warning("seat pose inference failed: %s", exc)
                return _empty()
            finally:
                self.last_ms = (time.perf_counter() - started) * 1000.0
        if result.keypoints is None or result.boxes is None or len(result.boxes) == 0:
            return _empty()
        kp = result.keypoints.xy.cpu().numpy()
        if result.keypoints.conf is None:
            kc = np.ones(kp.shape[:2], dtype=np.float32)
        else:
            kc = result.keypoints.conf.cpu().numpy()
        boxes = result.boxes.xyxy.cpu().numpy()
        return Persons(kp, kc, boxes)


_SHARED: dict[tuple[Any, ...], PoseModel] = {}
_SHARED_LOCK = threading.Lock()


def get_pose_model(weights: str | None, imgsz: int, conf: float, device: Any, half: bool) -> PoseModel:
    """One model per distinct configuration, shared by every camera (weights are loaded once, not per camera)."""
    key = (resolve_weights(weights), int(imgsz), float(conf), str(device), bool(half))
    with _SHARED_LOCK:
        model = _SHARED.get(key)
        if model is None:
            model = _SHARED[key] = PoseModel(weights=key[0], imgsz=key[1], conf=key[2], device=device, half=key[4])
        return model
