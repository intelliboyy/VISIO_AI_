"""Mobile phone usage — components (region, association, persistence, rate limit) on hand-made inputs."""
from __future__ import annotations

import numpy as np
import pytest

from app.analytics.algorithms_phone import PhoneUsageAlgorithm, upper_region

START = 1_000_000.0
PERSON = [0.40, 0.20, 0.50, 0.80]


def person() -> dict:
    return {"class": "person", "conf": 0.9, "bbox": list(PERSON)}


def phone(cx: float, cy: float) -> dict:
    return {"class": "cell phone", "conf": 0.6, "bbox": [cx - 0.01, cy - 0.01, cx + 0.01, cy + 0.01]}


def run(frames, cfg=None, fps=2.0):
    algo = PhoneUsageAlgorithm()
    full = {**algo.defaults(), **(cfg or {})}
    assert algo.validate_config(full) == []
    state = algo.create_state("CAM", full)
    outs = [algo.process(state, {"wall_ts": START + k / fps, "frame_size": [640, 360]}, f) for k, f in enumerate(frames)]
    return [{**e, **e.get("extra", {})} for o in outs for e in o.candidate_events], state


def checked(found: bool, where=(0.46, 0.40)) -> list[dict]:
    """A frame where stage 2 checked the person (and found a phone at `where`, or nothing)."""
    f = [person(), {"class": "__checked", "conf": 1.0, "bbox": list(PERSON)}]
    return f + [phone(*where)] if found else f


def test_upper_region() -> None:
    r = upper_region(PERSON)
    assert r == pytest.approx([0.385, 0.17, 0.515, 0.62])


def test_sustained_phone_in_hands_alerts_once_and_ends() -> None:
    frames = [checked(True) for _ in range(10)] + [[person()] for _ in range(30)]        # 5 s using, then 15 s without
    evs, _ = run(frames)
    assert [e["kind"] for e in evs] == ["created", "ended"]
    assert evs[0]["type"] == "phone_usage" and evs[0]["positive_checks"] >= 2
    assert evs[1]["key"] == evs[0]["key"]


def test_single_glimpse_is_not_use() -> None:
    frames = [checked(True)] + [checked(False) for _ in range(9)]
    assert run(frames)[0] == []


def test_phone_outside_the_upper_body_is_not_associated() -> None:
    frames = [checked(True, where=(0.70, 0.75)) for _ in range(10)]                     # a phone lying on a desk
    assert run(frames)[0] == []


def test_cooldown_and_schedule() -> None:
    use, pause = [checked(True) for _ in range(10)], [[person()] for _ in range(25)]
    evs, _ = run(use + pause + use)                                                    # two episodes within 120 s
    assert [e["kind"] for e in evs if e["kind"] == "created"] == ["created"]
    off = {"schedule": {"always": False, "windows": [{"days": [0], "from": "00:00", "to": "00:01"}]}}
    assert run(use, off)[0] == []


def test_stage2_is_rate_limited_and_round_robin(monkeypatch) -> None:
    import app.inference.yolox as y

    class Fake:
        def __init__(self, kind):
            self.kind, self.calls = kind, 0

        def detect(self, img, class_ids=None, score_thr=0.1):
            self.calls += 1
            if self.kind == "stage1":
                return [{"class": "person", "conf": 0.9, "bbox": [0.1 + 0.2 * i, 0.2, 0.18 + 0.2 * i, 0.8]} for i in range(4)]
            return [{"class": "cell phone", "conf": 0.7, "bbox": [0.4, 0.4, 0.5, 0.5]}]
    s1, s2 = Fake("stage1"), Fake("stage2")
    monkeypatch.setattr(y, "get_detector", lambda model="yolox_nano": s1 if model == "yolox_nano" else s2)
    algo = PhoneUsageAlgorithm()
    cfg = {**algo.defaults(), "max_crops_per_frame": 2, "stage2_interval_s": 1000}
    state = algo.create_state("CAM", cfg)
    frame = np.zeros((360, 640, 3), np.uint8)
    per_frame = [sum(d["class"] == "__checked" for d in algo.infer_with_state(frame, cfg, state)) for _ in range(4)]
    assert per_frame == [2, 2, 0, 0]                  # 4 people: 2 per frame, then each is rate-limited
    assert s2.calls == 4
