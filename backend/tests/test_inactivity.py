"""Inactivity / sleeping — components on hand-made inputs (patch motion energy, posture, post presence)."""
from __future__ import annotations

import numpy as np

from app.analytics.algorithms_inactivity import InactivityAlgorithm, still_threshold

START = 1_000_000.0
BOX = [0.40, 0.30, 0.50, 0.80]
RNG = np.random.default_rng(0)
BASE = RNG.integers(0, 255, (24, 24)).astype(np.uint8)


def walk_in(n: int = 6) -> list[list[dict]]:
    """Walks to the post (box travels), moving all the way."""
    return [[person(True, [BOX[0] - 0.05 * (n - k), BOX[1], BOX[2] - 0.05 * (n - k), BOX[3]])] for k in range(n)]


def person(moving: bool, box=BOX) -> dict:
    patch = BASE if not moving else RNG.integers(0, 255, (24, 24)).astype(np.uint8)
    noise = np.clip(patch.astype(np.int16) + RNG.integers(-2, 3, patch.shape), 0, 255).astype(np.uint8)
    return {"class": "person", "conf": 0.9, "bbox": list(box), "feat": {"patch": noise}}


def run(frames, cfg=None, fps=1.0):
    algo = InactivityAlgorithm()
    full = {**algo.defaults(), "inactivity_threshold_s": 30, "grace_s": 5, **(cfg or {})}
    assert algo.validate_config(full) == []
    state = algo.create_state("CAM", full)
    outs = [algo.process(state, {"wall_ts": START + k / fps, "frame_size": [640, 360]}, f) for k, f in enumerate(frames)]
    return [e for o in outs for e in o.candidate_events], outs


def test_threshold_from_sensitivity() -> None:
    assert still_threshold(0.5) == 6.0 and still_threshold(1.0) < still_threshold(0.0)


def test_still_person_alerts_after_threshold_moving_person_never() -> None:
    evs, _ = run(walk_in() + [[person(False)] for _ in range(40)])                     # walks in, then still
    created = [e for e in evs if e["kind"] == "created"]
    assert [e["type"] for e in created] == ["inactivity_detected"]
    assert 40 <= created[0]["ts"] - START <= 47        # still clock starts once the walk-in motion has decayed (~8 s)
    assert run([[person(True)] for _ in range(60)])[0] == []


def test_object_that_never_moved_never_alerts() -> None:
    assert run([[person(False)] for _ in range(60)])[0] == []                          # a post / statue
    occluded = [[person(k % 3 == 0)] for k in range(60)]                                # patch changes (passers-by), box never moves
    assert run(occluded)[0] == []
    evs, _ = run([[person(False)] for _ in range(40)], {"require_prior_motion": False})
    assert [e["type"] for e in evs] == ["inactivity_detected"]                           # opt-out: already-still people count


def test_brief_movement_does_not_reset_but_sustained_movement_ends() -> None:
    frames = walk_in() + [[person(False)] for _ in range(28)] + [[person(True)] for _ in range(2)] + [[person(False)] for _ in range(15)]
    evs, _ = run(frames)
    assert [e["kind"] for e in evs] == ["created"]                                     # 2 s twitch < 5 s grace
    frames = walk_in() + [[person(False)] for _ in range(40)] + [[person(True)] for _ in range(12)]
    evs, _ = run(frames)
    assert [e["kind"] for e in evs] == ["created", "ended"] and evs[0]["key"] == evs[1]["key"]


def test_lying_posture() -> None:
    lying = [0.30, 0.60, 0.60, 0.75]                                                   # wider than tall
    evs, _ = run([[person(True, lying)] for _ in range(10)])
    assert [e["type"] for e in evs if e["kind"] == "created"] == ["posture_suspect_sleeping"]
    assert run([[person(True, lying)] for _ in range(10)], {"posture_check": False})[0] == []


def test_post_unattended_and_people_outside_the_post() -> None:
    post = {"post_areas": [{"zone_id": "GUARD", "name": "Guard post", "polygon": [[0.3, 0.6], [0.6, 0.6], [0.6, 0.95], [0.3, 0.95]]}]}
    outside = [0.80, 0.30, 0.90, 0.80]                                                 # someone elsewhere, perfectly still
    frames = [[person(True)] for _ in range(5)] + [[person(False, outside)] for _ in range(40)] + [[person(True)] for _ in range(3)]
    evs, outs = run(frames, post)
    kinds = [(e["kind"], e.get("type")) for e in evs]
    assert kinds == [("created", "post_unattended"), ("ended", None)]                  # the still person outside never alerts
    assert outs[30].overlay["zones"] == [{"zone_id": "GUARD", "state": "idle"}] or outs[40].overlay["zones"][0]["state"] == "violation"
