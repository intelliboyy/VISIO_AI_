"""Scheduler: exact budget math + discrete-time simulations of a single inference worker.

The simulation is the real dispatch loop with a fake clock: cameras deliver frames at their
ingest fps, the worker takes `cost` seconds per analysis, and we measure what each camera got.
"""
import random

import pytest

from app.analytics.scheduler import CameraSched, FrameMeta, Scheduler, water_fill


def cam(cid: str, target: float, prio: int = 3, displayed: bool = False) -> CameraSched:
    return CameraSched(cid, prio, target, displayed)


# ------------------------------------------------------------------ water filling (exact)
def test_under_capacity_everyone_gets_target() -> None:
    b = water_fill(100, [cam("a", 5), cam("b", 2)])
    assert b == {"a": 5, "b": 2}


def test_over_capacity_split_by_weight() -> None:
    b = water_fill(10, [cam(str(i), 5) for i in range(10)])
    assert all(v == pytest.approx(1.0) for v in b.values())


def test_leftover_from_capped_camera_is_redistributed() -> None:
    # 3 cameras, capacity 9: "slow" wants only 1 → the other two share the remaining 8.
    b = water_fill(9, [cam("slow", 1), cam("a", 10), cam("b", 10)])
    assert b["slow"] == pytest.approx(1) and b["a"] == pytest.approx(4) and b["b"] == pytest.approx(4)


def test_displayed_gets_double_weight_and_priority_scales() -> None:
    b = water_fill(9, [cam("disp", 10, displayed=True), cam("head", 10), cam("low", 10, prio=1)])
    # weights 2 : 1 : 0.5
    assert b["disp"] == pytest.approx(9 * 2 / 3.5) and b["head"] == pytest.approx(9 / 3.5) and b["low"] == pytest.approx(9 * 0.5 / 3.5)


@pytest.mark.parametrize("seed", range(25))
def test_water_fill_properties(seed: int) -> None:
    rng = random.Random(seed)
    cams = [cam(str(i), rng.choice([0.5, 1, 2, 5, 10]), rng.randint(1, 5), rng.random() < 0.2) for i in range(rng.randint(1, 100))]
    capacity = rng.uniform(0, 300)
    b = water_fill(capacity, cams)
    assert sum(b.values()) <= capacity + 1e-6                                 # never over-allocates
    assert all(b[c.camera_id] <= c.target_fps + 1e-9 for c in cams)          # never above target
    if capacity >= sum(c.target_fps for c in cams):
        assert all(b[c.camera_id] == pytest.approx(c.target_fps) for c in cams)
    else:
        assert sum(b.values()) == pytest.approx(capacity)                      # work-conserving
    for x in cams:                                                            # displayed ≥ headless at equal priority/target
        for y in cams:
            if x.displayed and not y.displayed and x.priority == y.priority and x.target_fps == y.target_fps:
                assert b[x.camera_id] >= b[y.camera_id] - 1e-9


# ------------------------------------------------------------------ simulation
def simulate(sched: Scheduler, ingest_fps: dict[str, float], cost_s: float, seconds: float, dt: float = 0.01,
             frame_gaps: dict[str, tuple[float, float]] | None = None) -> dict[str, int]:
    """Single worker. Returns analyses per camera. frame_gaps: camera → (from, to) seconds with no frames."""
    now, busy_until = 0.0, 0.0
    seq = {c: 0 for c in ingest_fps}
    latest: dict[str, FrameMeta | None] = {c: None for c in ingest_fps}
    next_frame = {c: 0.0 for c in ingest_fps}
    counts = {c: 0 for c in ingest_fps}
    pending: tuple[str, FrameMeta] | None = None
    while now < seconds:
        for c, fps in ingest_fps.items():
            gap = (frame_gaps or {}).get(c)
            while next_frame[c] <= now:
                if not (gap and gap[0] <= next_frame[c] < gap[1]):
                    seq[c] += 1
                    latest[c] = FrameMeta(seq[c], next_frame[c])
                next_frame[c] += 1.0 / fps
        if pending and now >= busy_until - 1e-9:   # float tolerance (0.1+0.2 != 0.3)
            sched.complete(pending[0], now, pending[1], cost_s)
            counts[pending[0]] += 1
            pending = None
        if pending is None:
            choice = sched.pick(now, latest)
            if choice:
                pending, busy_until = choice, now + cost_s
        now = round(now + dt, 6)
    return counts


def test_simulation_over_capacity_fair_and_saturated() -> None:
    s = Scheduler(initial_throughput=10)
    for i in range(8):
        s.register(f"c{i}", 0.0, target_fps=5)
    counts = simulate(s, {f"c{i}": 10 for i in range(8)}, cost_s=0.1, seconds=60)
    total = sum(counts.values())
    assert s.throughput == pytest.approx(10, rel=0.05)
    assert total >= 0.95 * 10 * 60                       # worker stays busy (work-conserving)
    per = [n / 60 for n in counts.values()]
    assert max(per) - min(per) < 0.1                     # fair: each ≈ 10/8 = 1.25 fps
    assert all(abs(p - 1.25) < 0.1 for p in per)


def test_simulation_under_capacity_respects_target() -> None:
    s = Scheduler(initial_throughput=10)
    s.register("a", 0.0, target_fps=2)
    s.register("b", 0.0, target_fps=3)
    counts = simulate(s, {"a": 15, "b": 15}, cost_s=0.02, seconds=60)   # capacity 50 ≫ 5 requested
    assert counts["a"] / 60 == pytest.approx(2, abs=0.1)
    assert counts["b"] / 60 == pytest.approx(3, abs=0.1)


def test_simulation_displayed_beats_headless_and_priority_orders() -> None:
    s = Scheduler(initial_throughput=10)
    s.register("disp", 0.0, target_fps=10, displayed=True)
    s.register("high", 0.0, target_fps=10, priority=5)
    s.register("norm", 0.0, target_fps=10)
    s.register("low", 0.0, target_fps=10, priority=1)
    counts = simulate(s, {k: 15 for k in ("disp", "high", "norm", "low")}, cost_s=0.1, seconds=60)
    # weights 2 : 2 : 1 : 0.5 of 10 fps → 3.64 : 3.64 : 1.82 : 0.91
    assert counts["disp"] / 60 == pytest.approx(3.64, abs=0.2)
    assert counts["high"] / 60 == pytest.approx(3.64, abs=0.2)
    assert counts["norm"] / 60 == pytest.approx(1.82, abs=0.15)
    assert counts["low"] / 60 == pytest.approx(0.91, abs=0.15)


def test_flooding_camera_cannot_starve_others() -> None:
    s = Scheduler(initial_throughput=10)
    s.register("flood", 0.0, target_fps=30)
    s.register("quiet", 0.0, target_fps=2)
    counts = simulate(s, {"flood": 100, "quiet": 2}, cost_s=0.1, seconds=60)
    assert counts["quiet"] / 60 == pytest.approx(2, abs=0.1)        # gets its full target
    assert counts["flood"] / 60 == pytest.approx(8, abs=0.3)        # the rest


def test_never_analyses_the_same_frame_twice() -> None:
    s = Scheduler(initial_throughput=50)
    s.register("slowsrc", 0.0, target_fps=10)
    counts = simulate(s, {"slowsrc": 2}, cost_s=0.01, seconds=30)   # source only delivers 2 fps
    assert counts["slowsrc"] <= 2 * 30 + 1


def test_stale_frames_are_skipped_and_capacity_moves_to_others() -> None:
    s = Scheduler(initial_throughput=10, max_frame_age_s=1.0)
    s.register("a", 0.0, target_fps=10)
    s.register("b", 0.0, target_fps=10)
    counts = simulate(s, {"a": 15, "b": 15}, cost_s=0.1, seconds=20, frame_gaps={"b": (5.0, 20.0)})
    assert counts["b"] <= 5 * 5 + 6                       # nothing after its frames stopped (+ ≤ 1 s of stale frames)
    # first 5 s: 5 fps each; after b starves (≤ 2 s detection), a gets the whole 10 fps
    assert counts["a"] >= 5 * 5 + 13 * 9.5
    assert s.camera_stats(20.0)["b"]["health"] == "starved"
    assert s.camera_stats(20.0)["a"]["health"] == "ok"
    assert s.cams["b"].budget == 0 and s.cams["a"].budget == pytest.approx(10)


def test_starved_camera_rejoins_when_frames_return() -> None:
    s = Scheduler(initial_throughput=10, max_frame_age_s=1.0)
    s.register("a", 0.0, target_fps=10)
    s.register("b", 0.0, target_fps=10)
    counts = simulate(s, {"a": 15, "b": 15}, cost_s=0.1, seconds=30, frame_gaps={"b": (5.0, 15.0)})
    assert s.cams["b"].budget == pytest.approx(5) and s.cams["a"].budget == pytest.approx(5)
    assert counts["b"] >= 5 * 5 + 14 * 4.5                # served again after the gap


def test_paused_and_offline_get_nothing_and_free_capacity() -> None:
    s = Scheduler(initial_throughput=10)
    for c in ("a", "b"):
        s.register(c, 0.0, target_fps=10)
    s.update("b", paused=True)
    assert s.cams["b"].budget == 0 and s.cams["a"].budget == pytest.approx(10)
    s.update("b", paused=False, online=False)
    assert s.cams["b"].budget == 0
    assert s.camera_stats(1.0)["b"]["health"] == "offline"


def test_stalled_when_worker_never_completes() -> None:
    s = Scheduler(initial_throughput=10)
    s.register("a", 0.0, target_fps=5)
    assert s.camera_stats(2.0)["a"]["health"] == "ok"
    assert s.camera_stats(10.0)["a"]["health"] == "stalled"


def test_phase_jitter_is_not_starvation() -> None:
    s = Scheduler(initial_throughput=50)
    s.register("a", 0.0, target_fps=3)
    simulate(s, {"a": 3}, cost_s=0.06, seconds=20)        # ingest fps == target fps: often due just before a frame
    assert s.camera_stats(20.0)["a"]["health"] == "ok"
    assert s.camera_stats(20.0)["a"]["effective_fps"] == pytest.approx(3, abs=0.25)


def test_slow_budget_camera_is_not_called_stalled() -> None:
    s = Scheduler(initial_throughput=0.2)
    s.register("a", 0.0, target_fps=5)                     # budget 0.2 fps → one analysis per 5 s is normal
    assert s.camera_stats(10.0)["a"]["health"] == "ok"
    assert s.camera_stats(16.0)["a"]["health"] == "stalled"


def test_no_burst_after_idle() -> None:
    s = Scheduler(initial_throughput=100, credit_cap_s=1.0, max_frame_age_s=100)
    s.register("a", 0.0, target_fps=5)
    picks = 0
    for i in range(6000):                                  # 60 s idle with no frames, then frames every 10 ms for 1 s
        now = 60.0 + i * 0.01 if i < 100 else None
        if now is None:
            break
        if s.pick(now, {"a": FrameMeta(i + 1, now)}):
            picks += 1
    assert picks <= 5 * (1 + 1) + 1                        # target 5/s + at most 1 s of catch-up


def test_throughput_tracks_measured_cost() -> None:
    s = Scheduler(initial_throughput=10)
    for _ in range(50):
        s.observe_cost(0.25)
    assert s.throughput == pytest.approx(4.0, rel=0.01)
    lat = s.latency_ms()
    assert lat["ms_p50"] == 250.0 and lat["ms_p95"] == 250.0


def test_validation() -> None:
    s = Scheduler()
    with pytest.raises(ValueError):
        s.register("x", 0.0, priority=9)
    with pytest.raises(ValueError):
        s.register("x", 0.0, target_fps=0)
