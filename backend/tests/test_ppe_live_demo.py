from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("live_ppe", ROOT / "PPE_detection" / "live_ppe.py")
assert SPEC is not None and SPEC.loader is not None
live_ppe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(live_ppe)


class FakeSession:
    def __init__(self, detections: np.ndarray) -> None:
        self.detections = detections

    def run(self, outputs, inputs) -> list[np.ndarray]:
        assert outputs is None
        assert "images" in inputs
        return [self.detections]


def test_class_nms_indices_map_to_original_detection_rows(monkeypatch) -> None:
    rows = np.zeros((8, 7), dtype=np.float32)
    rows[0] = [100, 100, 60, 120, 0.9, 0.01, 0.01]       # first person
    rows[1] = [110, 95, 20, 20, 0.01, 0.8, 0.01]         # helmet
    rows[2] = [300, 100, 60, 120, 0.85, 0.01, 0.01]     # second person
    rows[3] = [300, 150, 30, 40, 0.01, 0.01, 0.7]       # vest
    selected = iter(([1], [0], [0]))
    def fake_nms(*args):
        assert len(args) == 4
        return next(selected)

    monkeypatch.setattr(cv2.dnn, "NMSBoxes", fake_nms)

    detector = live_ppe.Detector.__new__(live_ppe.Detector)
    detector.sess = FakeSession(rows.T[None, ...])
    detector.inp = SimpleNamespace(name="images")
    detector.h = detector.w = 640
    detector.conf, detector.iou = 0.1, 0.45
    detector.names = {0: "person", 1: "helmet", 2: "vest"}

    detections = detector(np.zeros((640, 640, 3), dtype=np.uint8))

    assert [(name, box) for name, _, box in detections] == [
        ("person", (270, 40, 330, 160)),
        ("helmet", (100, 85, 120, 105)),
        ("vest", (285, 130, 315, 170)),
    ]
    np.testing.assert_allclose([conf for _, conf, _ in detections], [0.85, 0.8, 0.7])


def test_ppe_crop_detections_are_mapped_back_to_frame_coordinates() -> None:
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    received_shapes = []

    def fake_detector(crop: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        assert crop.ndim == 3
        received_shapes.append(crop.shape[:2])
        return [("helmet", 0.8, (10, 10, 30, 30))]

    detections = live_ppe.detect_ppe_for_persons(frame, fake_detector, [(50, 40, 100, 140)])

    assert received_shapes == [(120, 60)]
    assert detections == [("helmet", 0.8, (55, 40, 75, 60))]


def test_ppe_crop_detections_ignore_non_ppe_classes() -> None:
    frame = np.zeros((100, 100, 3), dtype=np.uint8)

    def fake_detector(_crop: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        assert _crop.size > 0
        return [("person", 0.9, (1, 1, 20, 30)), ("helmet", 0.8, (5, 5, 15, 15))]

    detections = live_ppe.detect_ppe_for_persons(frame, fake_detector, [(10, 10, 50, 80)])

    assert detections == [("helmet", 0.8, (11, 8, 21, 18))]
