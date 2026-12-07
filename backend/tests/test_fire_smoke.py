"""Fire & smoke — component tests (filtering, confirmation, events, exclusion, color gate)."""
from __future__ import annotations

import time

import pytest

from app.analytics.algorithms_fire_smoke import FireSmokeAlgorithm


def fire_det(x, y, conf=0.9, w=0.08, h=0.1, color_ratio=0.15):
    return {"class": "fire", "conf": conf, "bbox": [x - w / 2, y - h / 2, x + w / 2, y + h / 2],
            "feat": {"color_ratio": color_ratio}}


def smoke_det(x, y, conf=0.9, w=0.08, h=0.1):
    return {"class": "smoke", "conf": conf, "bbox": [x - w / 2, y - h / 2, x + w / 2, y + h / 2]}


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
    algo = FireSmokeAlgorithm()
    cfg = algo.defaults()
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    resolved = algo.resolved(cfg)
    assert resolved["fire"]["enter_conf"] == 0.5
    assert resolved["fire"]["keep_conf"] == 0.3
    assert resolved["smoke"]["enter_conf"] == 0.45
    assert resolved["smoke"]["keep_conf"] == 0.3
    assert resolved["min_persistence_s"] == 2.0
    assert resolved["min_hit_ratio"] == 0.6
    assert resolved["fast_conf"] == 0.85
    assert resolved["fast_hits"] == 2
    assert resolved["min_area"] == 0.0005
    assert resolved["color_gate"] is True
    assert resolved["clear_s"] == 5.0
    assert resolved["cooldown_s"] == 120.0
    assert resolved["severity"]["fire"] == "critical"
    assert resolved["severity"]["smoke"] == "high"


def test_empty_config_runs() -> None:
    algo = FireSmokeAlgorithm()
    cfg = {"version": 1}
    assert algo.validate_config(cfg) == []
    state = algo.create_state("CAM", cfg)
    out = algo.process(state, {"wall_ts": 1.0, "frame_size": {"w": 640, "h": 480}}, [])
    assert out.tracked_objects == []
    assert out.overlay["alerts"] == []


def test_validation_paths() -> None:
    algo = FireSmokeAlgorithm()
    bad = {"version": 1,
           "fire": {"enter_conf": 1.5, "keep_conf": 0.6, "enabled": "yes"},
           "smoke": {"enter_conf": 0.45, "keep_conf": 0.9},
           "min_persistence_s": -1,
           "min_hit_ratio": 1.5,
           "fast_conf": 0.5,
           "fast_hits": 0,
           "min_area": -0.1,
           "color_gate": "yes",
           "clear_s": -1,
           "cooldown_s": -5,
           "severity": {"fire": "bogus", "smoke": "high"}}
    paths = {i.path for i in algo.validate_config(bad)}
    assert {"config.fire.enter_conf", "config.fire.enabled",
            "config.smoke.keep_conf", "config.min_persistence_s", "config.min_hit_ratio",
            "config.fast_hits", "config.min_area", "config.color_gate",
            "config.clear_s", "config.cooldown_s", "config.severity.fire"} <= paths

# ------------------------------------------------------------------ fire persistent

def test_fire_persistent_creates_event() -> None:
    """Fire seen persistently → created event (critical)."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5}
    frames = []
    for k in range(15):  # 1.5s at 10fps > 0.5s persistence
        frames.append([fire_det(0.5, 0.5, conf=0.9)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "fire"]
    assert len(created) == 1
    assert created[0]["severity"] == "critical"


def test_smoke_persistent_creates_event() -> None:
    """Smoke seen persistently → created event (high)."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5}
    frames = []
    for k in range(15):
        frames.append([smoke_det(0.5, 0.5, conf=0.9)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "smoke"]
    assert len(created) == 1
    assert created[0]["severity"] == "high"


def test_fire_fast_path() -> None:
    """Fast path: fast_hits consecutive hits at fast_conf → quick event."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "fast_conf": 0.9, "fast_hits": 2,
           "min_persistence_s": 5.0,   # disable slow path
           "min_hit_ratio": 1.0}
    frames = [[fire_det(0.5, 0.5, conf=0.9)] for _ in range(5)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "fire"]
    assert len(created) == 1


def test_fire_flash_below_persistence_zero() -> None:
    """Fire below persistence → 0 events (fast path also disabled)."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "min_persistence_s": 2.0,
           "fast_conf": 0.99, "fast_hits": 100}  # disable fast path
    frames = [[fire_det(0.5, 0.5, conf=0.9)] for _ in range(3)]  # 0.3s < 2s
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) == 0


def test_fire_below_enter_conf_zero() -> None:
    """Fire below enter_conf → not tracked, no event."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0}
    frames = [[fire_det(0.5, 0.5, conf=0.2)] for _ in range(20)]  # below enter_conf=0.5
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) == 0


# ------------------------------------------------------------------ exclusion & color gate

def test_exclusion_mask_drops_fire() -> None:
    """Fire inside exclusion mask → no event."""
    algo = FireSmokeAlgorithm()
    mask = [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]]
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "exclusion_masks": [mask],
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5}
    frames = [[fire_det(0.5, 0.5, conf=0.9)] for _ in range(15)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) == 0


def test_color_gate_blocks_low_color_fire() -> None:
    """Fire with low color_ratio → dropped by color gate."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "color_gate": True,
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5}
    frames = [[fire_det(0.5, 0.5, conf=0.9, color_ratio=0.01)] for _ in range(15)]
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    assert len(created) == 0


# ------------------------------------------------------------------ ended event

def test_fire_ended_after_clear_s() -> None:
    """Fire ends after clear_s without keep-conf detections."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5,
           "clear_s": 1.0}
    frames = []
    for k in range(10):
        frames.append([fire_det(0.5, 0.5, conf=0.9)])  # confirm
    for k in range(20):
        frames.append([])  # gone for 2s > clear_s=1.0
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    ended = [e for e in evs if e["kind"] == "ended" and e["class"] == "fire"]
    assert len(ended) == 1


# ------------------------------------------------------------------ two regions

def test_two_fire_regions_two_events() -> None:
    """Two separate fire regions → two events."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5}
    frames = []
    for k in range(15):
        frames.append([fire_det(0.3, 0.3, conf=0.9), fire_det(0.7, 0.7, conf=0.9)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "fire"]
    assert len(created) == 2


# ------------------------------------------------------------------ smoke area growth

def test_smoke_area_growth_reported() -> None:
    """Smoke event includes area_growth when bbox grows."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 0,
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5}
    frames = []
    # Growing smoke: gradual size change so the tracker follows one track
    for k in range(8):
        w = 0.05 + 0.02 * k  # 0.05 → 0.19
        frames.append([smoke_det(0.5, 0.5, conf=0.9, w=w, h=w)])
    for k in range(8):
        frames.append([smoke_det(0.5, 0.5, conf=0.9, w=0.2, h=0.2)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "smoke"]
    assert len(created) >= 1
    assert any(e["area_growth"] > 0 for e in created)


# ------------------------------------------------------------------ cooldown

def test_fire_cooldown() -> None:
    """After a fire event, same kind can't re-alert within cooldown_s."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "cooldown_s": 60.0,
           "min_persistence_s": 0.5, "min_hit_ratio": 0.5,
           "clear_s": 1.0}
    frames = []
    for k in range(10):
        frames.append([fire_det(0.5, 0.5, conf=0.9)])
    for k in range(20):
        frames.append([])
    for k in range(10):
        frames.append([fire_det(0.5, 0.5, conf=0.9)])
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created" and e["class"] == "fire"]
    # Only 1 created (second is within cooldown)
    assert len(created) == 1


# ------------------------------------------------------------------ determinism & performance

def test_determinism() -> None:
    algo = FireSmokeAlgorithm()
    cfg = algo.defaults()
    frames = [[fire_det(0.5, 0.5, conf=0.9)] for _ in range(10)]
    outs1, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    outs2, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    evs1 = [(e["kind"], e["class"], round(e["ts"], 3)) for e in events_of(outs1)]
    evs2 = [(e["kind"], e["class"], round(e["ts"], 3)) for e in events_of(outs2)]
    assert evs1 == evs2


def test_performance() -> None:
    algo = FireSmokeAlgorithm()
    cfg = algo.defaults()
    state = algo.create_state("CAM", cfg)
    dets = [fire_det(0.1 + 0.04 * i, 0.5, conf=0.9) for i in range(5)] + \
           [smoke_det(0.3 + 0.04 * i, 0.7, conf=0.9) for i in range(5)]
    t0 = time.perf_counter()
    for k in range(1000):
        algo.process(state, {"wall_ts": 1e6 + k * 0.1, "frame_size": {"w": 640, "h": 480}}, dets)
    ms = (time.perf_counter() - t0) * 1000 / 1000
    assert ms <= 10.0, f"avg {ms:.3f} ms/frame > 10 ms"


# ------------------------------------------------------------------ regressions from the code review (each reproduced)
def test_confirms_at_one_fps_despite_a_miss() -> None:
    """typical_fps is 1: hit ratio is counted over ANALYSED frames, so 1 fps with one missed frame still confirms."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "color_gate": False}
    frames = [[fire_det(0.5, 0.5, conf=0.7)]] * 2 + [[]] + [[fire_det(0.5, 0.5, conf=0.7)]] * 6
    outs, _ = run_frames(algo, frames, fps=1, cfg=cfg)
    created = [e for e in events_of(outs) if e["kind"] == "created"]
    assert len(created) == 1 and 2.0 <= created[0]["ts"] - 1_000_000.0 <= 4.0


def test_shape_changing_smoke_stays_one_region() -> None:
    """Smoke changes shape wildly between frames: one region, one event, no premature `ended` (no tracker ID churn)."""
    algo = FireSmokeAlgorithm()
    shapes = [(0.1, 0.1), (0.25, 0.08), (0.08, 0.3), (0.3, 0.3), (0.12, 0.2)]
    frames = [[smoke_det(0.5, 0.5, conf=0.8, w=shapes[k % 5][0], h=shapes[k % 5][1])] for k in range(60)]
    outs, state = run_frames(algo, frames, fps=2, cfg=algo.defaults())
    evs = events_of(outs)
    assert [e["kind"] for e in evs if e["kind"] in ("created", "ended")] == ["created"]
    assert len(state.regions) == 1


def test_separate_fire_elsewhere_alerts_inside_cooldown() -> None:
    """Cooldown mutes flicker of the SAME fire, never a second fire in a different place."""
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "min_persistence_s": 0.5, "min_hit_ratio": 0.5}
    frames = [[fire_det(0.2, 0.2)]] * 10 + [[fire_det(0.2, 0.2), fire_det(0.8, 0.8)]] * 10
    outs, _ = run_frames(algo, frames, fps=10, cfg=cfg)
    assert len([e for e in events_of(outs) if e["kind"] == "created"]) == 2


def test_ended_closes_the_created_event() -> None:
    algo = FireSmokeAlgorithm()
    cfg = {**algo.defaults(), "min_persistence_s": 0.5, "min_hit_ratio": 0.5, "clear_s": 1.0}
    outs, _ = run_frames(algo, [[fire_det(0.5, 0.5)]] * 10 + [[]] * 15, fps=10, cfg=cfg)
    evs = events_of(outs)
    created = [e for e in evs if e["kind"] == "created"]
    ended = [e for e in evs if e["kind"] == "ended"]
    assert len(created) == len(ended) == 1 and created[0]["key"] == ended[0]["key"]


def test_contract_field_names_are_honoured() -> None:
    algo = FireSmokeAlgorithm()
    cfg = {"version": 1, "fire": {"enabled": True, "min_confidence": 0.8}, "realert_cooldown_s": 30}
    assert algo.validate_config(cfg) == []
    r = algo.resolved(cfg)
    assert r["fire"]["enter_conf"] == 0.8 and r["cooldown_s"] == 30


def test_builtin_detector_when_no_model(monkeypatch, tmp_path) -> None:
    """No trained model installed ⇒ still available, using the built-in colour/motion detector (and saying so)."""
    import numpy as np
    import app.inference.fire_smoke_model as m
    from app.inference.fire_smoke_classic import ClassicFireSmoke
    monkeypatch.setattr(m, "MODEL_PATH", tmp_path / "missing.onnx")
    monkeypatch.setattr(m, "_find_model_path", lambda: (_ for _ in ()).throw(FileNotFoundError("no model")))
    algo = FireSmokeAlgorithm()
    d = algo.descriptor()
    assert d["available"] is True and d["typical_fps"] == 4.0 and "Built-in" in d["caveats"][0]
    state = algo.create_state("CAM", algo.defaults())
    assert algo.infer_with_state(np.zeros((240, 320, 3), np.uint8), algo.defaults(), state) == []
    assert isinstance(state.classic, ClassicFireSmoke)                       # per-camera instance (keeps its own frames)


def test_model_wrapper_normalises_decoded_boxes() -> None:
    import numpy as np
    from app.inference.fire_smoke_model import FIRE_SMOKE_CLASSES, color_ratio_hsv, postprocess_decoded
    raw = np.array([[200, 200, 100, 100, 0.9, 0.9, 0.05]], np.float32)       # 416-input pixels, frame 640×480
    dets = postprocess_decoded(raw, 416 / 640, (640, 480), 0.1, 0.45, FIRE_SMOKE_CLASSES)
    assert len(dets) == 1 and dets[0]["class"] == "fire"
    assert dets[0]["bbox"] == pytest.approx([150 / 0.65 / 640, 150 / 0.65 / 480, 250 / 0.65 / 640, 250 / 0.65 / 480], abs=1e-3)
    orange = np.zeros((20, 20, 3), np.uint8)
    orange[:] = (0, 140, 255)                                                   # BGR orange flame colour
    assert color_ratio_hsv(orange, [0, 0, 20, 20]) == 1.0
