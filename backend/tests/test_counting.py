"""Line counting — component tests (geometry, hysteresis state machine, rules, config, events), before scenarios."""
from __future__ import annotations

import datetime as dt
import random

import pytest

from app.analytics.algorithms_counting import (BATCH_S, LineCountingAlgorithm, LineTrack, crossing_param, period_start,
                                               signed_distance)

H_LINE = {"p1": [0.0, 0.5], "p2": [1.0, 0.5]}


# ------------------------------------------------------------------ geometry
def test_side_convention_matches_screen_left_right() -> None:
    # p1→p2 points right on screen: "left" of it is UP (smaller y) → negative
    assert signed_distance((0.5, 0.4), [0, 0.5], [1, 0.5]) == pytest.approx(-0.1)
    assert signed_distance((0.5, 0.6), [0, 0.5], [1, 0.5]) == pytest.approx(0.1)
    # p1→p2 points down: "left" of it is to the RIGHT on screen (+x) when facing down... facing down, left hand = +x
    assert signed_distance((0.6, 0.5), [0.5, 0], [0.5, 1]) < 0
    assert signed_distance((0.4, 0.5), [0.5, 0], [0.5, 1]) > 0
    # distance is perpendicular and scale-free
    assert signed_distance((0.0, 1.0), [0, 0], [1, 1]) == pytest.approx(2 ** 0.5 / 2)


def test_crossing_param_inside_and_outside_segment() -> None:
    assert crossing_param((0.5, 0.4), (0.5, 0.6), [0.2, 0.5], [0.8, 0.5]) == pytest.approx(0.5)
    assert crossing_param((0.1, 0.4), (0.1, 0.6), [0.2, 0.5], [0.8, 0.5]) < 0          # left of p1
    assert crossing_param((0.9, 0.4), (0.9, 0.6), [0.2, 0.5], [0.8, 0.5]) > 1          # right of p2
    assert crossing_param((0.3, 0.3), (0.7, 0.7), [0.2, 0.5], [0.8, 0.5]) == pytest.approx(0.5)   # diagonal movement


def test_crossing_param_property_random() -> None:
    rng = random.Random(1)
    for _ in range(2000):
        p1, p2 = [rng.random(), rng.random()], [rng.random(), rng.random()]
        if ((p2[0] - p1[0]) ** 2 + (p2[1] - p1[1]) ** 2) < 1e-3:
            continue
        u = rng.uniform(-0.5, 1.5)
        ix, iy = p1[0] + (p2[0] - p1[0]) * u, p1[1] + (p2[1] - p1[1]) * u
        a = (ix + rng.uniform(-0.3, 0.3), iy + rng.uniform(-0.3, 0.3))
        b = (2 * ix - a[0] + rng.uniform(-1e-3, 1e-3) * 0, 2 * iy - a[1])                # mirror through the point
        if abs(signed_distance(a, p1, p2)) < 1e-4:
            continue
        assert crossing_param(a, b, p1, p2) == pytest.approx(u, abs=1e-6)


def test_period_start_daily_reset() -> None:
    ts = dt.datetime(2026, 11, 14, 10, 30).timestamp()
    assert period_start(ts, "00:00") == dt.datetime(2026, 11, 14, 0, 0).timestamp()
    assert period_start(ts, "12:00") == dt.datetime(2026, 11, 13, 12, 0).timestamp()        # before today's reset
    assert period_start(ts, "10:30") == ts
    assert period_start(ts, None) == 0.0


# ------------------------------------------------------------------ state machine
def walk(algo, ln, points, deb=0.01):
    lt, out = LineTrack(), []
    for p in points:
        r = algo._step(lt, p, ln, deb)
        if r:
            out.append(r)
    return out


def test_step_basic_and_direction() -> None:
    algo = LineCountingAlgorithm()
    assert walk(algo, H_LINE, [(0.5, 0.3), (0.5, 0.45), (0.5, 0.55), (0.5, 0.7)]) == ["left_to_right"]   # moving down
    assert walk(algo, H_LINE, [(0.5, 0.7), (0.5, 0.3)]) == ["right_to_left"]                               # one jump (low fps)


def test_step_hysteresis_band_and_jitter() -> None:
    algo = LineCountingAlgorithm()
    # hovering within ±debounce never changes side
    assert walk(algo, H_LINE, [(0.5, 0.45)] + [(0.5, 0.5 + d) for d in (0.009, -0.009, 0.005, -0.002, 0.0099)] * 20) == []
    # entering the band and going back is not a crossing
    assert walk(algo, H_LINE, [(0.5, 0.40), (0.5, 0.505), (0.5, 0.509), (0.5, 0.40)]) == []
    # the anchor is the last point held on the old side: band wandering then exit on the far side = 1 crossing
    assert walk(algo, H_LINE, [(0.5, 0.40), (0.5, 0.495), (0.5, 0.505), (0.5, 0.499), (0.5, 0.52)]) == ["left_to_right"]


def test_step_round_the_end_is_not_a_crossing() -> None:
    algo = LineCountingAlgorithm()
    short = {"p1": [0.3, 0.5], "p2": [0.7, 0.5]}
    assert walk(algo, short, [(0.1, 0.3), (0.1, 0.7)]) == []                    # passes left of the segment
    assert walk(algo, short, [(0.1, 0.3), (0.1, 0.7), (0.5, 0.7), (0.5, 0.3)]) == ["right_to_left"]   # then through it


def test_step_first_observation_only_sets_side() -> None:
    algo = LineCountingAlgorithm()
    assert walk(algo, H_LINE, [(0.5, 0.7)]) == []                               # appears on a side: nothing to count


# ------------------------------------------------------------------ full plugin, hand-made frames
def run(cfg, frames, fps=5.0, start=1_000_000.0):
    """frames: list of per-frame detection lists. Returns (outputs, algo, state)."""
    algo = LineCountingAlgorithm()
    full = {"version": 1, **cfg}
    assert algo.validate_config(full) == [], algo.validate_config(full)
    state = algo.create_state("CAM", full)
    outs = [algo.process(state, {"wall_ts": start + k / fps}, dets) for k, dets in enumerate(frames)]
    return outs, algo, state


def person(x, y, cls="person", conf=0.9, w=0.04, h=0.15):
    return {"class": cls, "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]}


def straight(y0, y1, n, x=0.5, cls="person"):
    return [[person(x, y0 + (y1 - y0) * k / (n - 1), cls)] for k in range(n)]


def test_counts_in_and_out_with_classes() -> None:
    outs, _, state = run({"lines": [{"line_id": "L1", "p1": [0.1, 0.5], "p2": [0.9, 0.5]}]},
                         straight(0.3, 0.7, 20) + [[]] * 20 + straight(0.75, 0.3, 20, x=0.3, cls="car"))
    assert state.counts["L1"]["in"] == 1 and state.counts["L1"]["out"] == 1
    assert state.counts["L1"]["by_class"] == {"person": {"in": 1, "out": 0}, "car": {"in": 0, "out": 1}}
    last = outs[-1].overlay["lines"][0]
    assert (last["in"], last["out"], last["line_id"]) == (1, 1, "L1")


def test_no_line_means_middle_line_and_shared_settings() -> None:
    algo = LineCountingAlgorithm()
    cfg = {"version": 1, "classes": ["person"], "in_direction": "right_to_left"}
    assert algo.validate_config(cfg) == []
    line = algo.resolved(cfg)["lines"][0]
    assert line["line_id"] == "MID-LINE" and line["p1"] == [0.0, 0.5] and line["classes"] == ["person"]
    _, _, state = run(cfg, straight(0.3, 0.7, 20))                              # moving down = left_to_right → OUT here
    assert (state.counts["MID-LINE"]["in"], state.counts["MID-LINE"]["out"]) == (0, 1)
    assert algo.validate_config({"version": 1}) == []


def test_count_once_per_track_vs_every_crossing() -> None:
    zigzag = straight(0.3, 0.7, 10) + straight(0.7, 0.3, 10)[1:] + straight(0.3, 0.7, 10)[1:]
    _, _, once = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5], "count_once_per_track": True}]}, zigzag)
    _, _, every = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5], "count_once_per_track": False}]}, zigzag)
    assert (once.counts["L"]["in"], once.counts["L"]["out"]) == (1, 0)          # first crossing only
    assert (every.counts["L"]["in"], every.counts["L"]["out"]) == (2, 1)


def test_count_mode_filters_without_using_up_the_count() -> None:
    back_and_forth = straight(0.7, 0.3, 10) + straight(0.3, 0.7, 10)[1:]        # OUT first, then IN
    _, _, s = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5], "count_mode": "in"}]}, back_and_forth)
    assert (s.counts["L"]["in"], s.counts["L"]["out"]) == (1, 0)


def test_class_not_in_line_classes_is_ignored() -> None:
    _, _, s = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5], "classes": ["car"]}]}, straight(0.3, 0.7, 20))
    assert s.counts["L"]["in"] == 0


def test_crossing_before_confirmation_counts() -> None:
    # walking pace (0.8 box heights/s) at 2 fps: first sighting above the line, second (= confirmation) already below
    frames = [[person(0.5, 0.46)], [person(0.5, 0.52)], [person(0.5, 0.58)]]
    _, _, s = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5]}]}, frames, fps=2)
    assert s.counts["L"]["in"] == 1


def test_majority_vote_reattributes_class() -> None:
    # vehicle labelled car at the crossing, then mostly truck afterwards: totals stay 1, class moves to truck
    frames = [[person(0.5, 0.3 + 0.02 * k, "car" if k < 12 else "truck", w=0.2, h=0.2)] for k in range(40)]
    _, _, s = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5], "classes": ["car", "truck"]}]}, frames)
    assert s.counts["L"]["in"] == 1
    assert s.counts["L"]["by_class"] == {"truck": {"in": 1, "out": 0}}


def test_daily_reset() -> None:
    start = dt.datetime(2026, 11, 14, 23, 59, 50).timestamp()
    frames = straight(0.3, 0.7, 20) + [[]] * 60 + straight(0.3, 0.7, 20, x=0.2)
    outs, _, s = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5]}]}, frames, start=start)
    assert outs[30].overlay["lines"][0]["in"] == 1                               # before midnight
    assert s.counts["L"]["in"] == 1                                               # reset at 00:00, then one more


def test_events_batched_per_minute() -> None:
    # 5 people cross within the first minute, 1 more after → 2 events; the first is updated, then closed
    frames = []
    for k in range(5):
        frames += straight(0.3, 0.7, 10, x=0.1 + 0.15 * k)
    frames += [[]] * int((BATCH_S + 5) * 5) + straight(0.3, 0.7, 10, x=0.5)
    outs, _, s = run({"lines": [{"line_id": "L", "p1": [0, 0.5], "p2": [1, 0.5]}]}, frames)
    cands = [c for o in outs for c in o.candidate_events]
    created = [c for c in cands if c["kind"] == "created"]
    finals = [c for c in cands if c.get("final")]
    assert len(created) == 2 and all(c["type"] == "count_increment" and c["severity"] == "info" for c in created)
    assert len(finals) == 1 and finals[0]["key"] == created[0]["key"] and finals[0]["extra"]["in"] == 5
    assert s.counts["L"]["in"] == 6
    crossings = [r for o in outs for r in o.metrics["crossings"] if r["total"]]
    assert len(crossings) == 6                                                     # one aggregate record per crossing


def test_hot_update_keeps_unchanged_lines_and_resets_moved_ones() -> None:
    algo = LineCountingAlgorithm()
    cfg = {"version": 1, "lines": [{"line_id": "A", "p1": [0, 0.5], "p2": [1, 0.5]}, {"line_id": "B", "p1": [0, 0.6], "p2": [1, 0.6]}]}
    state = algo.create_state("C", cfg)
    for k, dets in enumerate(straight(0.3, 0.8, 20)):
        algo.process(state, {"wall_ts": 1e6 + k / 5}, dets)
    assert state.counts["A"]["in"] == 1 and state.counts["B"]["in"] == 1
    algo.update_config(state, {**cfg, "lines": [cfg["lines"][0], {**cfg["lines"][1], "p1": [0, 0.65], "p2": [1, 0.65]}]})
    assert state.counts["A"]["in"] == 1 and state.counts["B"]["in"] == 0


def test_validation_errors_have_paths() -> None:
    algo = LineCountingAlgorithm()
    bad = {"version": 1, "daily_reset": "25:00", "lines": [
        {"line_id": "L", "p1": [0.5, 0.5], "p2": [0.505, 0.5]},
        {"line_id": "L", "p1": [0, 0], "p2": [1, 2], "in_direction": "up", "classes": ["forklift"], "count_mode": "x"}]}
    paths = {i.path for i in algo.validate_config(bad)}
    assert {"config.daily_reset", "config.lines[0].p2", "config.lines[1].line_id", "config.lines[1].p2",
            "config.lines[1].in_direction", "config.lines[1].classes", "config.lines[1].count_mode"} <= paths


def test_restore_hook_seeds_counts() -> None:
    algo = LineCountingAlgorithm()
    algo.restore = lambda sid, cam, since: {"MID-LINE": {"in": 7, "out": 3, "by_class": {"person": {"in": 7, "out": 3}}}}
    state = algo.create_state("C", {"version": 1})
    out = algo.process(state, {"wall_ts": 1e6, "session_id": "S"}, [])
    assert out.overlay["lines"][0]["in"] == 7 and algo.summary(state)["out"] == 3
