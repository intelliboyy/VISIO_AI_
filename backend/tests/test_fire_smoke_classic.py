"""Built-in fire/smoke detector — each cue on synthetic frames (the real-clip evaluation is tools/eval_fire_smoke.py)."""
from __future__ import annotations

import numpy as np

from app.inference.fire_smoke_classic import ClassicFireSmoke, fire_candidates

W, H = 320, 180
BG = (120, 40, 90)          # purple-ish backdrop (BGR)


def frame() -> np.ndarray:
    f = np.zeros((H, W, 3), np.uint8)
    f[:] = BG
    return f


def flame(f: np.ndarray, cx: int, cy: int, r: int, phase: int = 0) -> None:
    """White-yellow core with an orange rim; `phase` changes its shape (a flame flickers)."""
    import cv2
    rx, ry = r + phase % 3, r + 2 + (phase * 2) % 5
    cv2.ellipse(f, (cx, cy), (rx + 4, ry + 5), 0, 0, 360, (0, 120, 255), -1)       # orange rim
    cv2.ellipse(f, (cx, cy + phase % 2), (rx, ry), 0, 0, 360, (190, 250, 255), -1)  # over-exposed core


def test_colour_rule_rejects_skin_and_cardboard_accepts_flame() -> None:
    f = frame()
    f[20:60, 20:60] = (150, 180, 230)          # skin (BGR): bright, warm, green not saturated
    f[20:60, 80:120] = (60, 120, 200)          # orange-brown cardboard
    f[20:60, 140:180] = (255, 255, 255)        # white: no orange rim
    flame(f, 240, 40, 8)
    mask = fire_candidates(f)
    assert mask[:, :200].sum() == 0 and mask[:, 220:260].sum() > 20


def run(frames: list[np.ndarray]) -> list[list[dict]]:
    det = ClassicFireSmoke()
    return [det.detect(fr) for fr in frames]


def test_flickering_flame_is_detected_static_and_carried_objects_are_not() -> None:
    flicker = []
    for k in range(6):
        f = frame()
        flame(f, 160, 90, 8, phase=k)
        flicker.append(f)
    out = run(flicker)
    assert sum(any(d["class"] == "fire" for d in o) for o in out[2:]) >= 3            # first frames: no history yet
    static = []
    for _ in range(6):
        f = frame()
        flame(f, 160, 90, 8, phase=0)            # flame-coloured but perfectly still (cone, sticker, lamp)
        static.append(f)
    assert not any(run(static))
    carried = []
    for k in range(6):
        f = frame()
        flame(f, 60 + 12 * k, 90, 8, phase=0)    # same shape, moved by a hand: rigid motion
        carried.append(f)
    assert not any(d["class"] == "fire" for o in run(carried) for d in o)


def test_occluded_and_revealed_object_is_not_fire() -> None:
    seq = []
    for k in range(6):
        f = frame()
        flame(f, 160, 90, 8, phase=0)
        if k % 2:
            f[70:115, 145:175] = (30, 30, 30)    # a person walking past covers it every other frame
        seq.append(f)
    assert not any(d["class"] == "fire" for o in run(seq) for d in o)


def test_smoke_needs_persistent_change_not_a_passing_trail() -> None:
    rng = np.random.default_rng(0)
    churn = []
    for _ in range(12):
        f = np.full((H, W, 3), 90, np.uint8)
        import cv2
        field = cv2.GaussianBlur(rng.normal(0, 1, (60, 50)).astype(np.float32), (0, 0), 6)
        blob = np.clip(200 + 30 * field / (field.std() + 1e-6), 0, 255).astype(np.uint8)  # smooth, churning grey plume
        f[60:120, 140:190] = blob[..., None]
        churn.append(f)
    out = run(churn)
    assert sum(any(d["class"] == "smoke" for d in o) for o in out[6:]) >= 4
    walker = []
    for k in range(12):
        f = np.full((H, W, 3), 200, np.uint8)                                          # bright smooth pavement
        f[60:120, 20 + 22 * k:40 + 22 * k] = 30                                        # dark person walking across
        walker.append(f)
    assert not any(d["class"] == "smoke" for o in run(walker) for d in o)
