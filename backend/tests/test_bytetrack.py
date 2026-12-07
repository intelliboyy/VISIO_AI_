"""ByteTrack: identity preservation under the conditions our pipeline produces (low/variable fps,
occlusion, low-confidence frames, crossings, class flips). Ground truth = which scripted object a
detection came from; every reported track must map to exactly one object and vice versa."""
import random
from collections import defaultdict

import numpy as np
import pytest

from app.tracking.bytetrack import ByteTracker, KalmanXYAH, class_group, iou_matrix, xyah_to_xyxy, xyxy_to_xyah


def box(cx, cy, w=0.06, h=0.18):
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]


def run(objects, fps, seconds, tracker=None, conf=0.85, gaps=(), low_conf=(), jitter=0.0, seed=0, classes=None):
    """objects: name → f(t) → (cx, cy) or None. Returns {name: [track ids seen per frame]}, tracker."""
    tr = tracker or ByteTracker()
    rng = random.Random(seed)
    seen = defaultdict(list)
    n = int(seconds * fps)
    for k in range(n + 1):
        t = k / fps
        dets, owners = [], []
        for name, f in objects.items():
            pos = f(t)
            if pos is None or any(g[0] == name and g[1] <= t < g[2] for g in gaps):
                continue
            c = conf
            if any(g[0] == name and g[1] <= t < g[2] for g in low_conf):
                c = 0.3
            cx, cy = pos
            cx += rng.gauss(0, jitter)
            cy += rng.gauss(0, jitter)
            cls = (classes or {}).get(name, "person")
            if callable(cls):
                cls = cls(t)
            dets.append({"class": cls, "conf": c, "bbox": box(cx, cy)})
            owners.append(name)
        out = tr.update(dets, t)
        for o in out:
            # map output back to its source object by exact bbox equality (output = detector box)
            # (bbox + class: a car driving exactly over a person has the same box at that instant)
            idx = next(i for i, d in enumerate(dets) if d["bbox"] == o["bbox"] and class_group(d["class"]) == class_group(o["class"]))
            seen[owners[idx]].append(o["track_id"])
    return seen, tr


def linear(x0, y0, vx, vy, t_start=0.0, t_end=1e9):
    return lambda t: (x0 + vx * (t - t_start), y0 + vy * (t - t_start)) if t_start <= t <= t_end else None


# ------------------------------------------------------------------ primitives
def test_iou_and_conversions() -> None:
    a = np.array([[0, 0, 1, 1]], float)
    b = np.array([[0.5, 0, 1.5, 1], [2, 2, 3, 3]], float)
    assert iou_matrix(a, b) == pytest.approx(np.array([[1 / 3, 0]]))
    bb = [0.1, 0.2, 0.3, 0.6]
    assert xyah_to_xyxy(xyxy_to_xyah(bb)) == pytest.approx(bb)


def test_kalman_learns_velocity() -> None:
    kf = KalmanXYAH()
    m, c = kf.initiate(xyxy_to_xyah(box(0.1, 0.5)))
    for k in range(1, 11):                      # 0.2 normalised units / s, sampled at 5 fps
        m, c = kf.predict(m, c, 0.2)
        m, c = kf.update(m, c, xyxy_to_xyah(box(0.1 + 0.04 * k, 0.5)))
    assert m[4] == pytest.approx(0.2, rel=0.15)
    m2, _ = kf.predict(m, c, 0.5)
    assert m2[0] == pytest.approx(0.5 + 0.1, abs=0.01)   # extrapolates half a second ahead


# ------------------------------------------------------------------ identity
@pytest.mark.parametrize("fps", [2, 3, 5, 10])
@pytest.mark.parametrize("speed", [0.05, 0.15, 0.3])    # 0.3 = crosses the whole frame in ~3 s
def test_single_walker_keeps_one_id(fps, speed) -> None:
    seen, _ = run({"a": linear(0.05, 0.5, speed, 0.0)}, fps, 0.9 / speed)
    ids = seen["a"]
    assert len(set(ids)) == 1 and len(ids) >= int(0.9 / speed * fps) - 2   # confirmed from frame 2 on


def test_iou_zero_between_frames_still_one_id() -> None:
    # 2 fps, 0.3/s: consecutive boxes are 0.15 apart but only 0.06 wide → IoU = 0; centre stage keeps the ID
    seen, _ = run({"a": linear(0.05, 0.5, 0.3, 0.0)}, 2, 3)
    assert len(set(seen["a"])) == 1


@pytest.mark.parametrize("fps", [3, 5, 10])
def test_two_people_crossing_do_not_swap(fps) -> None:
    objs = {"left": linear(0.1, 0.50, 0.15, 0.0), "right": linear(0.9, 0.52, -0.15, 0.0)}
    seen, _ = run(objs, fps, 5.3, jitter=0.002)
    assert len(set(seen["left"])) == 1 and len(set(seen["right"])) == 1
    assert set(seen["left"]).isdisjoint(seen["right"])


def test_side_by_side_group_keeps_ids() -> None:
    objs = {f"p{i}": linear(0.1, 0.3 + 0.08 * i, 0.1, 0.0) for i in range(5)}   # 5 people walking together
    seen, _ = run(objs, 5, 6, jitter=0.003, seed=3)
    ids = [set(v) for v in seen.values()]
    assert all(len(s) == 1 for s in ids) and len(set.union(*ids)) == 5


def test_short_occlusion_keeps_id_long_one_does_not() -> None:
    walker = linear(0.1, 0.5, 0.1, 0.0)
    seen, _ = run({"a": walker}, 5, 8, gaps=[("a", 3.0, 4.0)])            # 1 s gap < lost_s 3 s
    assert len(set(seen["a"])) == 1
    seen, _ = run({"a": walker}, 5, 8, gaps=[("a", 2.0, 5.5)])            # 3.5 s gap > lost_s
    assert len(set(seen["a"])) == 2


def test_person_who_stops_while_occluded_keeps_id() -> None:
    # walks right at 0.15/s, stops at t=2, unseen 2.25–3.75 s: Kalman extrapolates ~0.2 too far
    walk_then_stop = lambda t: (0.1 + 0.15 * min(t, 2.0), 0.6)            # noqa: E731
    for fps in (2, 5):
        seen, _ = run({"a": walk_then_stop}, fps, 8, gaps=[("a", 2.25, 3.75)])
        assert len(set(seen["a"])) == 1, (fps, seen["a"])


def test_low_confidence_frames_keep_track_alive() -> None:
    seen, tr = run({"a": linear(0.1, 0.5, 0.1, 0.0)}, 5, 6, low_conf=[("a", 2.0, 3.0)])
    assert len(set(seen["a"])) == 1
    assert len(seen["a"]) >= 6 * 5 - 1                                       # reported in the low-conf frames too


def test_low_confidence_object_never_starts_a_track() -> None:
    seen, _ = run({"a": linear(0.1, 0.5, 0.1, 0.0)}, 5, 3, conf=0.3)
    assert seen["a"] == []


def test_single_frame_false_positive_is_never_confirmed() -> None:
    tr = ByteTracker()
    for k in range(10):
        dets = [{"class": "person", "conf": 0.9, "bbox": box(0.2 + 0.01 * k, 0.5)}]
        if k == 4:
            dets.append({"class": "person", "conf": 0.95, "bbox": box(0.8, 0.3)})   # flash
        out = tr.update(dets, k * 0.2)
        assert all(o["bbox"][0] < 0.5 for o in out)
    assert tr.next_id == 3                                                   # flash got an id but never output


def test_class_flip_keeps_id_and_majority_class() -> None:
    flip = lambda t: "truck" if int(t * 5) % 4 == 0 else "car"             # noqa: E731
    seen, tr = run({"v": linear(0.1, 0.6, 0.1, 0.0)}, 5, 5, classes={"v": flip})
    assert len(set(seen["v"])) == 1
    assert tr.tracks[0].cls == "car"


def test_person_never_matched_to_vehicle() -> None:
    objs = {"p": linear(0.5, 0.5, 0.0, 0.0), "c": linear(0.2, 0.5, 0.1, 0.0)}   # car drives through the person
    seen, _ = run(objs, 5, 6, classes={"c": "car"})
    assert len(set(seen["p"])) == 1 and len(set(seen["c"])) == 1 and set(seen["p"]).isdisjoint(seen["c"])


def test_variable_frame_intervals() -> None:
    tr = ByteTracker()
    rng = random.Random(7)
    t, ids = 0.0, []
    while t < 10:
        out = tr.update([{"class": "person", "conf": 0.9, "bbox": box(0.1 + 0.08 * t, 0.5)}], t)
        ids += [o["track_id"] for o in out]
        t += rng.choice([0.1, 0.25, 0.5, 0.8])                               # scheduler-like jitter
    assert len(set(ids)) == 1


def test_deterministic() -> None:
    objs = {f"p{i}": linear(0.1 + 0.1 * i, 0.3 + 0.1 * i, 0.05 * (-1) ** i, 0.02) for i in range(4)}
    a, _ = run(objs, 5, 6, jitter=0.004, seed=11)
    b, _ = run(objs, 5, 6, jitter=0.004, seed=11)
    assert a == b


def test_output_contract() -> None:
    seen, tr = run({"a": linear(0.1, 0.5, 0.1, 0.0)}, 5, 2)
    out = tr.update([{"class": "person", "conf": 0.9, "bbox": box(0.32, 0.5)}], 2.2)
    assert set(out[0]) == {"track_id", "class", "conf", "bbox", "age_s", "trail", "history"}
    assert out[0]["age_s"] == pytest.approx(2.2) and len(out[0]["trail"]) >= 5
