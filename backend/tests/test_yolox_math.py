"""YOLOX pre/post-processing against hand-built inputs with known answers (no model needed)."""
import itertools
import random

import numpy as np
import pytest

from app.inference.yolox import COCO_CLASSES, class_ids_for, decode, multiclass_nms, nms, postprocess, preproc

INPUT = (416, 416)
N_ANCHORS = sum((416 // s) ** 2 for s in (8, 16, 32))   # 52² + 26² + 13² = 3549


def anchor_index(stride: int, gx: int, gy: int, size: int = 416) -> int:
    """Row of the raw output that belongs to grid cell (gx, gy) at this stride."""
    offset = 0
    for s in (8, 16, 32):
        if s == stride:
            return offset + gy * (size // s) + gx
        offset += (size // s) ** 2
    raise ValueError(stride)


def test_preproc_keeps_aspect_pads_bottom_right_with_114() -> None:
    frame = np.full((360, 640, 3), 200, np.uint8)
    tensor, r = preproc(frame, INPUT)
    assert tensor.shape == (3, 416, 416) and tensor.dtype == np.float32
    assert r == pytest.approx(0.65)                                   # min(416/360, 416/640)
    assert (tensor[:, :234, :] == 200).all()                          # 360 × 0.65 = 234 rows of image
    assert (tensor[:, 234:, :] == 114).all()                          # padding below, not centred
    assert tensor.max() == 200                                        # no normalisation


def test_decode_matches_formula() -> None:
    raw = np.zeros((1, N_ANCHORS, 85), np.float32)
    i = anchor_index(16, gx=10, gy=7)
    raw[0, i, :4] = [0.25, 0.5, np.log(3.0), np.log(2.0)]
    out = decode(raw, INPUT)
    cx, cy, w, h = out[0, i, :4]
    assert (cx, cy) == pytest.approx(((10 + 0.25) * 16, (7 + 0.5) * 16))
    assert (w, h) == pytest.approx((3.0 * 16, 2.0 * 16))
    assert raw[0, i, 0] == 0.25                                       # input not modified


def test_decode_rejects_wrong_input_size() -> None:
    with pytest.raises(ValueError):
        decode(np.zeros((1, 100, 85), np.float32), INPUT)


def brute_force_nms(boxes, scores, thr):
    keep, removed = [], set()
    for i in sorted(range(len(scores)), key=lambda k: -scores[k]):
        if i in removed:
            continue
        keep.append(i)
        for j in range(len(scores)):
            if j in removed or j == i or j in keep:
                continue
            ix1, iy1 = max(boxes[i][0], boxes[j][0]), max(boxes[i][1], boxes[j][1])
            ix2, iy2 = min(boxes[i][2], boxes[j][2]), min(boxes[i][3], boxes[j][3])
            inter = max(0, ix2 - ix1 + 1) * max(0, iy2 - iy1 + 1)
            area = lambda b: (b[2] - b[0] + 1) * (b[3] - b[1] + 1)  # noqa: E731
            if inter / (area(boxes[i]) + area(boxes[j]) - inter) > thr:
                removed.add(j)
    return keep


@pytest.mark.parametrize("seed", range(20))
def test_nms_matches_brute_force(seed) -> None:
    rng = random.Random(seed)
    boxes = []
    for _ in range(rng.randint(1, 40)):
        x, y = rng.uniform(0, 300), rng.uniform(0, 300)
        boxes.append([x, y, x + rng.uniform(5, 120), y + rng.uniform(5, 120)])
    scores = [rng.random() for _ in boxes]
    assert nms(np.array(boxes), np.array(scores), 0.45) == brute_force_nms(boxes, scores, 0.45)


def test_multiclass_nms_is_class_aware() -> None:
    boxes = np.array([[10, 10, 100, 100], [12, 12, 102, 102], [11, 11, 101, 101]], np.float32)
    scores = np.zeros((3, 80), np.float32)
    scores[0, 0], scores[1, 0] = 0.9, 0.8          # two overlapping persons → one survives
    scores[2, 2] = 0.7                              # an overlapping car is a different class → kept
    dets = multiclass_nms(boxes, scores, nms_thr=0.45, score_thr=0.3)
    assert sorted((int(c), round(float(s), 2)) for *_, s, c in dets) == [(0, 0.9), (2, 0.7)]


def synthetic_raw(objects):
    """objects: (stride, gx, gy, w_cells, h_cells, obj, class_id, cls_prob) → raw logits-space output."""
    raw = np.zeros((1, N_ANCHORS, 85), np.float32)
    for stride, gx, gy, wc, hc, obj, cls, prob in objects:
        i = anchor_index(stride, gx, gy)
        raw[0, i, :4] = [0.5, 0.5, np.log(wc), np.log(hc)]
        raw[0, i, 4] = obj
        raw[0, i, 5 + cls] = prob
    return raw


def test_postprocess_maps_back_to_original_frame_normalised() -> None:
    frame_wh = (640, 360)
    _, ratio = preproc(np.zeros((360, 640, 3), np.uint8), INPUT)
    # person centred at grid (20, 10) of stride 8 → centre (164, 84) px in model space, 4×10 cells = 32×80 px
    raw = synthetic_raw([(8, 20, 10, 4, 10, 0.9, 0, 0.9)])
    dets = postprocess(raw, INPUT, ratio, frame_wh, score_thr=0.3, nms_thr=0.45)
    assert len(dets) == 1
    d = dets[0]
    assert d["class"] == "person" and d["conf"] == pytest.approx(0.81)
    cx, cy, w, h = 164 / ratio, 84 / ratio, 32 / ratio, 80 / ratio   # original pixels
    expected = [(cx - w / 2) / 640, (cy - h / 2) / 360, (cx + w / 2) / 640, (cy + h / 2) / 360]
    assert d["bbox"] == pytest.approx(expected, abs=1e-4)


def test_postprocess_threshold_class_filter_and_clipping() -> None:
    _, ratio = preproc(np.zeros((360, 640, 3), np.uint8), INPUT)
    raw = synthetic_raw([
        (8, 20, 10, 4, 10, 0.9, 0, 0.9),     # person 0.81
        (16, 20, 5, 4, 4, 0.5, 2, 0.5),      # car 0.25  (below 0.3)
        (32, 12, 0, 6, 6, 0.9, 7, 0.9),      # truck near the top-right edge → clipped to [0, 1]
    ])
    dets = postprocess(raw, INPUT, ratio, (640, 360), score_thr=0.3, nms_thr=0.45)
    assert [d["class"] for d in dets] == ["person", "truck"]
    assert all(0 <= v <= 1 for d in dets for v in d["bbox"])
    only_trucks = postprocess(raw, INPUT, ratio, (640, 360), 0.3, 0.45, class_ids=class_ids_for(["truck"]))
    assert [d["class"] for d in only_trucks] == ["truck"]


def test_class_ids_for() -> None:
    assert class_ids_for(["person", "cell phone"]) == {0, 67}
    assert COCO_CLASSES[67] == "cell phone" and len(COCO_CLASSES) == 80
    with pytest.raises(ValueError):
        class_ids_for(["forklift"])          # COCO has no forklift (spec caveat)
