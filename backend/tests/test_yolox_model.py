"""Real YOLOX models: golden image, negatives, independent-runtime cross-check (skip if not downloaded)."""
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.inference import yolox
from app.inference.yolox import MODELS_DIR, YoloxDetector, preproc

MODELS = ["yolox_nano", "yolox_tiny", "yolox_s"]
GOLDEN = MODELS_DIR / "dog.jpg"
# Reference boxes (normalised) for the official YOLOX sample image, confirmed visually.
REFERENCE = {"dog": [0.175, 0.387, 0.404, 0.954], "bicycle": [0.162, 0.207, 0.730, 0.731], "vehicle": [0.603, 0.133, 0.904, 0.298]}
# Localisation bar per model. nano (COCO mAP 25.8) measurably localises worse: its bicycle box starts at
# x=0.067 instead of 0.162 (IoU 0.79). That is the model's accuracy, documented here rather than hidden.
MIN_IOU = {"yolox_nano": 0.75, "yolox_tiny": 0.85, "yolox_s": 0.85}


def available(model: str) -> bool:
    return (MODELS_DIR / f"{model}.onnx").is_file() and GOLDEN.is_file()


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


@pytest.fixture(scope="module", params=MODELS)
def detector(request):
    if not available(request.param):
        pytest.skip(f"{request.param} not downloaded (backend/scripts/setup.sh)")
    return YoloxDetector(model=request.param, threads=2)


def test_golden_image(detector) -> None:
    dets = detector.detect(cv2.imread(str(GOLDEN)))
    best = lambda classes: max((d for d in dets if d["class"] in classes), key=lambda d: d["conf"], default=None)  # noqa: E731
    for name, classes in (("dog", {"dog"}), ("bicycle", {"bicycle"}), ("vehicle", {"car", "truck"})):
        d = best(classes)
        assert d is not None, f"{detector.model}: no {name} in {dets}"
        assert d["conf"] >= 0.5, (detector.model, d)
        assert iou(d["bbox"], REFERENCE[name]) >= MIN_IOU[detector.model], (detector.model, name, d["bbox"], round(iou(d["bbox"], REFERENCE[name]), 3))
    assert not any(d["class"] == "person" for d in dets)            # there is no person in the image


def test_resolution_independence(detector) -> None:
    """Same scene at ingest resolution (640 wide) → same normalised boxes (coordinate mapping is correct)."""
    img = cv2.imread(str(GOLDEN))
    full = {d["class"]: d["bbox"] for d in detector.detect(img) if d["class"] in ("dog", "bicycle")}
    small = {d["class"]: d["bbox"] for d in detector.detect(cv2.resize(img, (640, 480))) if d["class"] in ("dog", "bicycle")}
    for cls in full:
        assert cls in small and iou(full[cls], small[cls]) > 0.9, (cls, full[cls], small.get(cls))


def synthetic_scenes():
    out = tempfile.mkdtemp()
    for src in ("testsrc2=size=1280x720", "smptehdbars=size=1280x720", "cellauto=s=1280x720:rule=110"):
        path = Path(out) / f"{src.split('=')[0]}.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-frames:v", "1", str(path)], check=True)
        yield path


def test_no_people_or_vehicles_on_synthetic_scenes(detector) -> None:
    watched = {"person", "car", "truck", "bus", "motorcycle", "bicycle"}
    for path in synthetic_scenes():
        dets = [d for d in detector.detect(cv2.imread(str(path))) if d["class"] in watched]
        assert dets == [], (detector.model, path.name, dets)


def test_onnxruntime_matches_opencv_dnn(detector) -> None:
    tensor, _ = preproc(cv2.imread(str(GOLDEN)), detector.input_size)
    ort_out = detector.raw(tensor)
    net = cv2.dnn.readNetFromONNX(str(MODELS_DIR / f"{detector.model}.onnx"))
    net.setInput(tensor[None])
    cv_out = net.forward().reshape(ort_out.shape)
    assert np.abs(ort_out - cv_out).max() < 1e-3


def test_class_filter_and_timings(detector) -> None:
    dets = detector.detect(cv2.imread(str(GOLDEN)), class_ids={16})     # dog only
    assert {d["class"] for d in dets} == {"dog"}
    assert set(detector.timings) == {"pre_ms", "infer_ms", "post_ms"} and detector.timings["infer_ms"] > 0


def test_shared_detector_is_loaded_once_and_warmed(monkeypatch) -> None:
    if not available("yolox_nano"):
        pytest.skip("yolox_nano not downloaded")
    monkeypatch.setattr(yolox, "_shared", {})
    a = yolox.get_detector("yolox_nano")
    b = yolox.get_detector("yolox_nano")
    assert a is b and a.warm_ms is not None and a.warm_ms > 0
    assert yolox.loaded_detectors()[0]["name"] == "yolox_nano"


def test_missing_model_is_a_clear_error() -> None:
    with pytest.raises(FileNotFoundError, match="setup.sh"):
        YoloxDetector(model="does_not_exist")
