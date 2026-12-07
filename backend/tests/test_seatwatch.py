"""Tests for the separate pose-based seat detection module."""
from __future__ import annotations

import numpy as np
import pytest

from app.seatwatch.geometry import angle_deg, midpoint, point_in_polygon, to_pixels
from app.seatwatch.posture import PostureCfg, classify_posture


def keypoints(
    seated: bool,
    shoulders_y: float = 200.0,
) -> tuple[np.ndarray, np.ndarray]:
    kp = np.zeros((17, 2), dtype=np.float32)
    kc = np.ones(17, dtype=np.float32)
    kp[5] = [90, shoulders_y]
    kp[6] = [110, shoulders_y]
    kp[11] = [95, 300]
    kp[12] = [105, 300]
    if seated:
        kp[13] = [95, 330]
        kp[14] = [105, 330]
        kp[15] = [125, 300]
        kp[16] = [135, 300]
    else:
        kp[13] = [95, 500]
        kp[14] = [105, 500]
        kp[15] = [95, 600]
        kp[16] = [105, 600]
    return kp, kc


def test_angle_deg_right_angle() -> None:
    assert angle_deg(np.array([1.0, 0.0]), np.array([0.0, 0.0]), np.array([0.0, 1.0])) == pytest.approx(90.0)


def test_point_in_polygon_and_normalized_conversion() -> None:
    polygon = np.array([[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]], dtype=np.float32)
    pixel = to_pixels(polygon, 1000, 500)
    assert point_in_polygon(np.array([200.0, 100.0]), pixel)
    assert not point_in_polygon(np.array([50.0, 50.0]), pixel)
    assert midpoint(np.array([[0.0, 0.0], [2.0, 4.0]]), 0, 1).tolist() == [1.0, 2.0]


def test_posture_classifier_sitting() -> None:
    kp, kc = keypoints(seated=True)
    assert classify_posture(kp, kc, (640, 640), PostureCfg()) is True


def test_posture_classifier_standing() -> None:
    kp, kc = keypoints(seated=False)
    assert classify_posture(kp, kc, (640, 640), PostureCfg()) is False


def test_posture_classifier_occluded_legs() -> None:
    kp, kc = keypoints(seated=True)
    kc[13:17] = 0.1
    cfg = PostureCfg(kp_conf=0.4)
    assert classify_posture(kp, kc, (640, 640), cfg, shoulder_y_range=[0.25, 0.45]) is True


def test_posture_with_one_hip_hidden_by_the_desk() -> None:
    kp, kc = keypoints(seated=True)
    kc[11] = 0.1                                                                          # left hip hidden
    kc[13] = kc[15] = 0.1
    assert classify_posture(kp, kc, (640, 640), PostureCfg()) is True
    kp, kc = keypoints(seated=False)
    kc[12] = kc[14] = kc[16] = 0.1                                                         # right side hidden
    assert classify_posture(kp, kc, (640, 640), PostureCfg()) is False


def test_posture_unknown_without_shoulders() -> None:
    kp, kc = keypoints(seated=True)
    kc[5] = 0.1
    assert classify_posture(kp, kc, (640, 640), PostureCfg()) is None


def test_pose_weights_resolved_independent_of_cwd(tmp_path, monkeypatch) -> None:
    from app.seatwatch import pose
    (tmp_path / "custom-pose.pt").write_bytes(b"x")
    monkeypatch.setenv("VMS_MODELS_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path.parent)
    assert pose.resolve_weights("custom-pose.pt") == str(tmp_path / "custom-pose.pt")
    assert pose.resolve_weights("does-not-exist.pt") == "does-not-exist.pt"


def test_failed_pose_load_is_not_retried_every_frame(monkeypatch) -> None:
    import sys
    import types
    from app.seatwatch import pose
    calls = []

    class Broken:
        def __init__(self, weights):
            calls.append(weights)
            raise RuntimeError("no weights")

    monkeypatch.setitem(sys.modules, "ultralytics", types.SimpleNamespace(YOLO=Broken))
    model = pose.PoseModel(weights="missing.pt", device="cpu", half=False)
    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    for _ in range(5):
        assert len(model.infer(frame).boxes) == 0
    assert len(calls) == 1 and model.load_error == "no weights" and not model.available


def test_pose_model_shared_between_cameras() -> None:
    from app.seatwatch.pose import get_pose_model
    a = get_pose_model("shared-test.pt", 640, 0.4, "cpu", False)
    b = get_pose_model("shared-test.pt", 640, 0.4, "cpu", False)
    c = get_pose_model("shared-test.pt", 960, 0.4, "cpu", False)
    assert a is b and a is not c
