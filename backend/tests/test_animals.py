"""Animals — component tests (filtering, suppression, presence window, events)."""
from __future__ import annotations

import time

import pytest

from app.analytics.algorithms_animals import AnimalsAlgorithm


def animal(x, y, cls="dog", conf=0.9, w=0.06, h=0.08):
    return {"class": cls, "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]}


def person(x, y, conf=0.9, w=0.04, h=0.15):
    return {"class": "person", "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]}


def run_frames(algo, frames, fps=10.0, start=1_000_000.0, cfg=None):
    if cfg is None:
        cfg = algo.defaults()
    state = algo.create_state("CAM", cfg)
    outs = [algo.process(state, {"wall_ts": start + k / fps, "frame_size": {"w": 640, "h": 480}}, dets)
            for k, dets in enumerate(frames)]
    return outs, state


def events_of(outs):
    """Candidates with the plugin's `extra` fields flattened for convenient asserts."""
    return [{**e, **e.get("extra", {})} for o in outs for e in o.candidate_events]


def test_defaults_and_resolved() -> None:
    algo = AnimalsAlgorithm()
    cfg = algo.defaults()
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    resolved = algo.resolved(cfg)
    assert resolved["target_classes"] == ["cat", "dog", "bird"]
    assert resolved["class_params"]["cat"]["conf"] == 0.45
    assert resolved["class_params"]["bird"]["conf"] == 0.30
    assert resolved["presence"]["hits"] == 3
    assert resolved["presence"]["window_s"] == 3.0
    assert resolved["presence"]["clear_s"] == 10.0
    assert resolved["cooldown_s"] == 60.0
    assert resolved["suppress_person_overlap"] == 0.7
    assert resolved["static_suppress_s"] == 600.0


def test_empty_config_runs() -> None:
    algo = AnimalsAlgorithm()
    cfg = {"version": 1}
    assert algo.validate_config(cfg) == []
    state = algo.create_state("CAM", cfg)
    out = algo.process(state, {"wall_ts": 1.0, "frame_size": {"w": 640, "h": 480}}, [])
    assert out.tracked_objects == []
    assert out.candidate_events == []


def test_validation_paths() -> None:
    algo = AnimalsAlgorithm()
    bad = {"version": 1,
           "target_classes": ["cat", "unicorn"],
           "class_params": {"cat": {"conf": 1.5, "min_area": 0.001}},
           "presence": {"hits": 0, "window_s": -1, "clear_s": -1},
           "cooldown_s": -5,
           "suppress_person_overlap": 1.5,
           "static_suppress_s": -1,
           "severity": {"cat": "bogus"}}
    paths = {i.path for i in algo.validate_config(bad)}
    assert {"config.target_classes", "config.class_params.cat.conf",
            "config.presence.hits", "config.presence.window_s", "config.presence.clear_s",
            "config.cooldown_s", "config.suppress_person_overlap",
            "config.static_suppress_s", "config.severity.cat"} <= paths


# ------------------------------------------------------------------ presence window

def test_dog_enter_leave() -> None:
    """Dog present for ≥ hits within window_s → created; then absent for clear_s → ended."""
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "presence": {"hits": 3, "window_s": 3.0, "clear_s": 2.0}}
    frames = []
    # Tracker needs 1 frame to confirm; then 3 hits within window_s
    for k in range(4):
        frames.append([animal(0.5, 0.5, cls="dog")])
    # gap
    for k in range(4, 12):
        frames.append([])
    # dog gone long enough for clear
    for k in range(12, 40):
        frames.append([])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    ended = [e for e in evs if e["kind"] == "ended"]
    assert len(created) == 1
    assert created[0]["class"] == "dog"
    assert created[0]["count"] >= 1
    assert len(ended) == 1


def test_bird_flyby_one_event() -> None:
    """Fragmented tracks with ID switches → exactly 1 event per class."""
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "presence": {"hits": 2, "window_s": 2.0, "clear_s": 5.0}}
    frames = []
    # bird appears (needs 1 frame for tracker confirm), then gap, then reappears
    for k in range(3):
        frames.append([animal(0.5, 0.3, cls="bird")])
    for k in range(5):
        frames.append([])  # gap
    for k in range(3):
        frames.append([animal(0.6, 0.4, cls="bird")])
    for k in range(20):
        frames.append([])  # clear
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) == 1


def test_lowconf_flicker_zero() -> None:
    """Low-confidence flicker → 0 events."""
    algo = AnimalsAlgorithm()
    cfg = algo.defaults()
    frames = [[animal(0.5, 0.5, cls="dog", conf=0.2)] for _ in range(20)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    assert events_of(outs) == []


def test_two_dogs_one_event_count_2() -> None:
    """Two dogs → 1 event with count=2."""
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "presence": {"hits": 2, "window_s": 2.0, "clear_s": 5.0}}
    frames = []
    for k in range(5):
        frames.append([animal(0.45, 0.5, cls="dog"), animal(0.55, 0.5, cls="dog")])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) == 1
    assert created[0]["count"] == 2


def test_handbag_on_person_suppressed() -> None:
    """Cat/dog overlapping person → suppressed."""
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "presence": {"hits": 2, "window_s": 2.0, "clear_s": 5.0},
           "suppress_person_overlap": 0.7}
    # handbag-like cat entirely inside person bbox
    frames = [[person(0.5, 0.5), animal(0.5, 0.5, cls="cat", w=0.02, h=0.03)]
              for _ in range(10)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "cat"]
    assert len(created) == 0


def test_cat_static_statue_muted() -> None:
    """Static cat (statue) → muted after static_suppress_s."""
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "static_suppress_s": 1.0,   # shortened for test
           "presence": {"hits": 2, "window_s": 2.0, "clear_s": 5.0}}
    # static cat at same position for > static_suppress_s
    frames = [[animal(0.5, 0.5, cls="cat")] for _ in range(25)]
    outs, state = run_frames(algo, frames, fps=10, cfg=cfg)
    # find the muted track
    muted = [o for o in outs if any(obj.get("muted") for obj in o.tracked_objects)]
    assert len(muted) > 0, "no muted objects found"


# ------------------------------------------------------------------ cooldown

def test_cooldown() -> None:
    """After an event, same class can't re-alert within cooldown_s."""
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "presence": {"hits": 2, "window_s": 1.0, "clear_s": 1.0},
           "cooldown_s": 10.0}
    frames = []
    # dog enters → created (needs tracker confirm + 2 hits)
    for k in range(5):
        frames.append([animal(0.5, 0.5, cls="dog")])
    # dog leaves → ended
    for k in range(5, 25):
        frames.append([])
    # dog re-enters immediately after clear → should be blocked by cooldown
    for k in range(25, 40):
        frames.append([animal(0.5, 0.5, cls="dog")])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    # Only 1 created (the second one is within cooldown)
    assert len(created) == 1


# ------------------------------------------------------------------ ignore zone

def test_ignore_zone() -> None:
    """Animal in ignore zone → no event."""
    algo = AnimalsAlgorithm()
    ignore_poly = [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]]
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "presence": {"hits": 2, "window_s": 2.0, "clear_s": 5.0},
           "ignore_zones": [ignore_poly]}
    # animal in centre (inside ignore zone)
    frames = [[animal(0.5, 0.5, cls="dog")] for _ in range(10)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "dog"]
    assert len(created) == 0


# ------------------------------------------------------------------ determinism & performance

def test_determinism() -> None:
    algo = AnimalsAlgorithm()
    cfg = algo.defaults()
    frames = [[animal(0.5, 0.5, cls="dog"), animal(0.6, 0.5, cls="cat")] for _ in range(10)]
    outs1, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    outs2, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs1 = [(e["kind"], e["class"], round(e["ts"], 3)) for e in events_of(outs1)]
    evs2 = [(e["kind"], e["class"], round(e["ts"], 3)) for e in events_of(outs2)]
    assert evs1 == evs2


def test_performance() -> None:
    import time
    algo = AnimalsAlgorithm()
    cfg = algo.defaults()
    state = algo.create_state("CAM", cfg)
    dets = [animal(0.1 + 0.04 * i, 0.5, cls="dog", conf=0.9) for i in range(10)] + \
           [animal(0.3 + 0.04 * i, 0.7, cls="cat", conf=0.9) for i in range(10)]
    t0 = time.perf_counter()
    for k in range(1000):
        algo.process(state, {"wall_ts": 1e6 + k * 0.1, "frame_size": {"w": 640, "h": 480}}, dets)
    ms = (time.perf_counter() - t0) * 1000 / 1000
    assert ms <= 10.0, f"avg {ms:.3f} ms/frame > 10 ms"


# ------------------------------------------------------------------ regressions from the code review (each reproduced)
def test_configured_severity_is_used() -> None:
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "severity": {"cat": "low", "dog": "high", "bird": "low"}}
    frames = [[{"class": "dog", "conf": 0.9, "bbox": [0.4 + 0.01 * k, 0.5, 0.48 + 0.01 * k, 0.6]}] for k in range(10)]
    state = algo.create_state("CAM", cfg)
    evs = [e for k, f in enumerate(frames) for e in algo.process(state, {"wall_ts": 1e6 + k / 5, "frame_size": [640, 480]}, f).candidate_events]
    assert [e["severity"] for e in evs if e["kind"] == "created"] == ["high"]


def test_hot_update_adding_a_class_does_not_crash() -> None:
    algo = AnimalsAlgorithm()
    state = algo.create_state("CAM", {**algo.defaults(), "target_classes": ["dog"]})
    algo.update_config(state, {**algo.defaults(), "target_classes": ["dog", "cat"]})
    algo.process(state, {"wall_ts": 1e6, "frame_size": [640, 480]}, [{"class": "cat", "conf": 0.9, "bbox": [0.4, 0.5, 0.48, 0.6]}])


def test_episode_key_shared_and_count_resets() -> None:
    algo = AnimalsAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0, "presence": {"hits": 2, "window_s": 3.0, "clear_s": 1.0}}
    dog = lambda x: {"class": "dog", "conf": 0.9, "bbox": [x, 0.5, x + 0.08, 0.6]}  # noqa: E731
    frames = [[dog(0.1), dog(0.6)]] * 6 + [[]] * 10 + [[dog(0.3)]] * 6 + [[]] * 10
    state = algo.create_state("CAM", cfg)
    evs = [e for k, f in enumerate(frames) for e in algo.process(state, {"wall_ts": 1e6 + k / 5, "frame_size": [640, 480]}, f).candidate_events]
    created = [e for e in evs if e["kind"] == "created"]
    ended = [e for e in evs if e["kind"] == "ended"]
    assert len(created) == len(ended) == 2
    assert [c["key"] for c in created] == [e["key"] for e in ended]
    assert [e["extra"]["count"] for e in ended] == [2, 1]                      # second episode does not inherit "2"
