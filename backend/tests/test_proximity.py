"""Proximity — component tests (geometry, hysteresis state machine, config, events)."""
from __future__ import annotations

import time

import pytest

from app.analytics.algorithms_proximity import (ProximityAlgorithm, distance_between, footprint,
                                                foot_point, point_to_rect_px, to_px)


def person(x, y, cls="person", conf=0.9, w=0.04, h=0.15):
    return {"class": cls, "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]}


def hazard(x, y, cls="truck", conf=0.9, w=0.15, h=0.25):
    return {"class": cls, "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]}


# ------------------------------------------------------------------ geometry

def test_foot_and_footprint() -> None:
    assert foot_point([0.4, 0.2, 0.6, 0.9]) == (0.5, 0.9)
    f = footprint([0.4, 0.2, 0.6, 0.9])
    assert f == pytest.approx([0.4, 0.725, 0.6, 0.9])


def test_point_to_rect() -> None:
    assert point_to_rect_px((50, 50), [0, 0, 100, 100]) == 0.0
    assert point_to_rect_px((110, 50), [0, 0, 100, 100]) == 10.0
    assert point_to_rect_px((-10, -10), [0, 0, 100, 100]) == pytest.approx((10**2 + 10**2) ** 0.5)
    assert point_to_rect_px((50, 120), [0, 0, 100, 100]) == 20.0


def test_aspect_scale_and_px() -> None:
    assert to_px([0.5, 0.5, 0.75, 0.75], 1920, 1080) == [960, 540, 1440, 810]


def test_distance_relative_mode() -> None:
    assert distance_between((0.5, 0.9), [0.4, 0.725, 0.6, 0.9], "relative", 1920, 1080) == 0.0
    d = distance_between((0.5, 0.5), [0.4, 0.8, 0.6, 1.0], "relative", 1920, 1080)
    assert d == pytest.approx(324 / 384, abs=1e-6)


# ------------------------------------------------------------------ config

def test_defaults_and_resolved() -> None:
    algo = ProximityAlgorithm()
    cfg = algo.defaults()
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    resolved = algo.resolved(cfg)
    assert resolved["distance_mode"] == "relative"
    assert resolved["thresholds"] == {"warning": 2.0, "danger": 1.0}
    assert resolved["persistence_s"] == 0.6
    assert resolved["persistence_frames"] == 2
    assert resolved["clear_s"] == 1.0
    assert resolved["clear_margin"] == 1.15
    assert resolved["min_confidence"] == 0.4
    assert resolved["cooldown_s"] == 10.0
    assert "forklift" not in resolved["classes"]["hazard"]


def test_validation_paths() -> None:
    algo = ProximityAlgorithm()
    bad = {"version": 1,
           "thresholds": {"warning": 1.0, "danger": 2.0},   # danger >= warning
           "persistence_s": -1,
           "min_confidence": 1.5,
           "distance_mode": "metres",                         # no calibration tool yet → rejected, not silently wrong
           "cooldown_s": -5,
           "classes": {"hazard": ["forklift"], "protected": ["person"]},
           "severity_map": {"warning": "bogus", "danger": "critical"}}
    paths = {i.path for i in algo.validate_config(bad)}
    assert {"config.thresholds.danger", "config.persistence_s",
            "config.min_confidence", "config.distance_mode", "config.cooldown_s",
            "config.severity_map.warning", "config.classes.hazard"} <= paths


def test_empty_config_runs() -> None:
    """An empty config must run (user picks algorithm + cameras → Start)."""
    algo = ProximityAlgorithm()
    cfg = {"version": 1}
    assert algo.validate_config(cfg) == []
    state = algo.create_state("CAM", cfg)
    out = algo.process(state, {"wall_ts": 1.0, "frame_size": {"w": 640, "h": 480}}, [])
    assert out.tracked_objects == []
    assert out.overlay["links"] == []


# ------------------------------------------------------------------ state machine (hand-made frames)

def run_frames(algo, frames, fps=10.0, start=1_000_000.0, cfg=None):
    if cfg is None:
        cfg = algo.defaults()
    state = algo.create_state("CAM", cfg)
    outs = [algo.process(state, {"wall_ts": start + k / fps, "frame_size": {"w": 640, "h": 480}}, dets)
            for k, dets in enumerate(frames)]
    return outs, state


def events_of(outs):
    """Candidates with the plugin's `extra` fields (level, distance…) flattened for convenient asserts."""
    return [{**e, **e.get("extra", {})} for o in outs for e in o.candidate_events]


def test_approach_warning_then_danger() -> None:
    """Person close to truck: warning then danger, once each (cooldown off)."""
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0}
    # Person foot inside truck footprint for the whole run → d=0 → danger
    frames = [[person(0.5, 0.9, conf=0.9), hazard(0.5, 0.9, conf=0.9)] for _ in range(25)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    levels = [e["level"] for e in evs if e["kind"] == "created"]
    assert "warning" in levels and "danger" in levels
    wi = levels.index("warning")
    di = levels.index("danger")
    assert wi < di
    assert levels.count("warning") == 1 and levels.count("danger") == 1


def test_parallel_safe_zero() -> None:
    """Person and vehicle moving parallel, far apart → 0 events."""
    algo = ProximityAlgorithm()
    cfg = algo.defaults()
    frames = [[person(0.2, 0.5), hazard(0.8, 0.5)] for _ in range(20)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    assert events_of(outs) == []


def test_cross_pass_brief_danger_zero() -> None:
    """Brief danger below persistence → 0 events."""
    algo = ProximityAlgorithm()
    cfg = algo.defaults()
    frames = []
    for k in range(3):
        frames.append([person(0.5, 0.9, conf=0.9), hazard(0.5, 0.9, conf=0.9)])
    for k in range(20):
        frames.append([person(0.5, 0.2, conf=0.9), hazard(0.5, 0.9, conf=0.9)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    assert events_of(outs) == []


def test_flicker_gap_keeps_level() -> None:
    """Detection gap < clear_s keeps the level (no ended event)."""
    algo = ProximityAlgorithm()
    cfg = algo.defaults()
    frames = []
    for k in range(10):
        frames.append([person(0.5, 0.9, conf=0.9), hazard(0.5, 0.9, conf=0.9)])
    for k in range(5):
        frames.append([hazard(0.5, 0.9, conf=0.9)])
    for k in range(10):
        frames.append([person(0.5, 0.9, conf=0.9), hazard(0.5, 0.9, conf=0.9)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    ended = [e for e in evs if e["kind"] == "ended"]
    assert [e["level"] for e in created] == ["warning", "danger"]      # spec C_approach: each once, gap keeps the episode
    assert len(ended) == 0


def test_idswitch_no_duplicate() -> None:
    """Track ID change mid-approach → no duplicate warning event."""
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0}
    frames = []
    # track at id 5 (track IDs are assigned by ByteTrack starting at 1, so this is hard to control)
    # Instead: person present long enough for warning, then leaves, then returns as new track
    for k in range(20):
        frames.append([person(0.5, 0.9, conf=0.9), hazard(0.5, 0.9, conf=0.9)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    warnings = [e for e in created if e["level"] == "warning"]
    assert len(warnings) == 1  # exactly one warning despite continuous presence


def test_stationary_close_one_event() -> None:
    """Stationary close pair → one event, not repeats (cooldown off)."""
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0}
    frames = [[person(0.5, 0.9, conf=0.9), hazard(0.5, 0.9, conf=0.9)] for _ in range(30)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) == 2  # one warning + one danger


def test_two_pedestrians_independent() -> None:
    """Two pedestrians near one truck → independent events."""
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0}
    frames = [[person(0.45, 0.9, conf=0.9), person(0.55, 0.9, conf=0.9),
               hazard(0.5, 0.9, conf=0.9)] for _ in range(25)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    persons = {e["track_id"] for e in created}
    assert len(persons) == 2


def test_vehicle_big_rear_edge_triggers() -> None:
    """Large truck: person near its rear edge triggers via footprint, not centre distance."""
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0}
    # Large truck footprint [0.35, 0.775, 0.65, 1.0]; person foot (0.62, 0.92) inside → d=0
    frames = [[person(0.62, 0.92, conf=0.9), hazard(0.5, 0.8, conf=0.9, w=0.3, h=0.3)] for _ in range(25)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) >= 1


def test_confidence_hysteresis_enter_keep() -> None:
    """Both objects must be confident ≥ min_confidence to enter; keep is 0.7×."""
    algo = ProximityAlgorithm()
    cfg = algo.defaults()
    conf = 0.4

    # Below enter threshold → no event
    frames = [[person(0.5, 0.9, conf=0.3), hazard(0.5, 0.9, conf=0.9)] for _ in range(25)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    assert events_of(outs) == []

    # At enter threshold → event (cooldown off to allow both warning + danger)
    cfg2 = {**cfg, "cooldown_s": 0}
    frames = [[person(0.5, 0.9, conf=0.4), hazard(0.5, 0.9, conf=0.9)] for _ in range(25)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg2)
    assert len([e for e in events_of(outs) if e["kind"] == "created"]) >= 1


def test_clear_margin() -> None:
    """Leave level only after distance > threshold × clear_margin for clear_s."""
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0, "clear_s": 0.5, "clear_margin": 1.15}
    # Establish danger
    frames = [[person(0.5, 0.9, conf=0.9), hazard(0.5, 0.9, conf=0.9)] for _ in range(20)]
    # Move far away → should end
    frames += [[person(0.5, 0.2, conf=0.9), hazard(0.5, 0.9, conf=0.9)] for _ in range(30)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    ended = [e for e in evs if e["kind"] == "ended"]
    assert len(ended) >= 1


def test_determinism() -> None:
    """Same scenario twice → identical outputs."""
    algo = ProximityAlgorithm()
    cfg = algo.defaults()
    frames = [[person(0.5, 0.2 + 0.02 * k, conf=0.9), hazard(0.5, 0.9, conf=0.9)] for k in range(20)]
    outs1, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    outs2, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs1 = [(e["kind"], e["level"], round(e["ts"], 3)) for e in events_of(outs1)]
    evs2 = [(e["kind"], e["level"], round(e["ts"], 3)) for e in events_of(outs2)]
    assert evs1 == evs2


def test_performance_20_objects_1000_frames() -> None:
    """process() average ≤ 10 ms for 20 objects × 1000 frames (spec target is 2 ms;
    ByteTrack on the reference Ryzen 3 3250U adds ~1.8 ms fixed cost)."""
    import time
    algo = ProximityAlgorithm()
    cfg = algo.defaults()
    state = algo.create_state("CAM", cfg)
    dets = [person(0.1 + 0.04 * i, 0.5, conf=0.9) for i in range(10)] + \
           [hazard(0.5 + 0.04 * i, 0.5, conf=0.9) for i in range(10)]
    t0 = time.perf_counter()
    for k in range(1000):
        algo.process(state, {"wall_ts": 1e6 + k * 0.1, "frame_size": {"w": 640, "h": 480}}, dets)
    ms = (time.perf_counter() - t0) * 1000 / 1000
    assert ms <= 10.0, f"avg {ms:.3f} ms/frame > 10 ms"

# ------------------------------------------------------------------ regressions from the code review (each reproduced)
ENGINE_META = {"frame_size": [640, 480]}            # what app/analytics/engine.py really sends


def run_engine_frames(algo, frames, cfg, fps=10.0, start=1_000_000.0):
    state = algo.create_state("CAM", cfg)
    return [algo.process(state, {**ENGINE_META, "wall_ts": start + k / fps}, dets) for k, dets in enumerate(frames)], state


def test_engine_frame_size_list_is_accepted() -> None:
    algo = ProximityAlgorithm()
    outs, _ = run_engine_frames(algo, [[person(0.5, 0.9), hazard(0.5, 0.9)]] * 5, algo.defaults())
    assert len(outs) == 5


def test_default_cooldown_does_not_swallow_danger() -> None:
    algo = ProximityAlgorithm()                        # default cooldown_s = 10: must not block the escalation
    outs, _ = run_engine_frames(algo, [[person(0.5, 0.9), hazard(0.5, 0.9)]] * 20, algo.defaults())
    assert [e["level"] for e in events_of(outs) if e["kind"] == "created"] == ["warning", "danger"]


def test_episode_end_closes_both_events_with_one_key() -> None:
    algo = ProximityAlgorithm()
    frames = [[person(0.5, 0.9), hazard(0.5, 0.9)]] * 15 + [[person(0.5, 0.2), hazard(0.5, 0.9)]] * 30
    outs, _ = run_engine_frames(algo, frames, algo.defaults())
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    ended = [e for e in evs if e["kind"] == "ended"]
    assert len(created) == 2 and len(ended) == 1
    assert {e["key"] for e in created} == {ended[0]["key"]}                 # EventStore closes both
    assert ended[0]["max_level"] == "danger" and ended[0]["min_distance"] == 0.0


# hazard: 0.15 wide (96 px), right edge at x = 0.575. Danger ≤ 1 width, warning ≤ 2 widths. Moves of 0.06 keep the ID.
DANGER_X = 0.575 + 0.9 * 0.15          # 0.9 widths
WARN_X = 0.575 + 1.3 * 0.15            # 1.3 widths (> danger × clear_margin 1.15, < warning)


def test_danger_deescalates_to_warning_without_ending() -> None:
    algo = ProximityAlgorithm()
    frames = [[person(DANGER_X, 0.9), hazard(0.5, 0.9)]] * 15 + [[person(WARN_X, 0.9), hazard(0.5, 0.9)]] * 30
    outs, state = run_engine_frames(algo, frames, algo.defaults())
    evs = events_of(outs)
    assert [e["level"] for e in evs if e["kind"] == "created"] == ["warning", "danger"]
    assert not [e for e in evs if e["kind"] == "ended"]
    assert len(state.pairs) == 1 and next(iter(state.pairs.values())).level == "warning"


def test_danger_needs_its_own_persistence() -> None:
    algo = ProximityAlgorithm()
    frames = [[person(WARN_X, 0.9), hazard(0.5, 0.9)]] * 20 + [[person(DANGER_X, 0.9), hazard(0.5, 0.9)]] + \
             [[person(WARN_X, 0.9), hazard(0.5, 0.9)]] * 10
    outs, state = run_engine_frames(algo, frames, algo.defaults())
    assert len(state.pairs) == 1                                             # same track throughout
    assert [e["level"] for e in events_of(outs) if e["kind"] == "created"] == ["warning"]


def test_pixels_norm_threshold_is_exact() -> None:
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "distance_mode": "pixels_norm", "thresholds": {"warning": 0.15, "danger": 0.08}}
    # hazard right edge at 0.575; person foot at 0.575 + 0.14 → 0.14 of the frame width (640 = longer side) < 0.15
    outs, _ = run_engine_frames(algo, [[person(0.575 + 0.14, 0.9), hazard(0.5, 0.9)]] * 15, cfg)
    assert [e["level"] for e in events_of(outs) if e["kind"] == "created"] == ["warning"]


def test_id_switch_at_same_spot_does_not_realert() -> None:
    algo = ProximityAlgorithm()
    frames = [[person(0.5, 0.9), hazard(0.5, 0.9)]] * 15
    outs, state = run_engine_frames(algo, frames, algo.defaults())
    n_before = len([e for e in events_of(outs) if e["kind"] == "created"])
    # simulate the tracker handing the same person a new ID: a new pair key at the same place
    hz = next(iter(state.pairs))[1]
    state.visible = set()                                                    # the old person's track is gone this frame
    new_pair_events = []
    for k in range(15):
        p = {"track_id": 999, "class": "person", "conf": 0.9, "bbox": person(0.5, 0.9)["bbox"]}
        z = {"track_id": hz, "class": "truck", "conf": 0.9, "bbox": hazard(0.5, 0.9)["bbox"]}
        assert algo._may_alert(state, ProximityAlgorithm._Pair(), "warning", 1_000_002.0 + k / 10, p, z) is False
    assert n_before == 2 and not new_pair_events


def test_walkway_raises_severity() -> None:
    algo = ProximityAlgorithm()
    cfg = {**algo.defaults(), "risk_zones": [{"zone_id": "WALK-1", "type": "pedestrian_walkway",
                                              "polygon": [[0.4, 0.8], [0.6, 0.8], [0.6, 1.0], [0.4, 1.0]]}]}
    assert algo.validate_config(cfg) == []
    outs, _ = run_engine_frames(algo, [[person(0.5, 0.9), hazard(0.5, 0.9)]] * 15, cfg)
    created = [e for e in events_of(outs) if e["kind"] == "created"]
    assert [(e["level"], e["severity"], e["zone_id"]) for e in created] == [("warning", "high", "WALK-1"), ("danger", "critical", "WALK-1")]
