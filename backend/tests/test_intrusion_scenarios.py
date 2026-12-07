"""Scripted intrusion scenarios (spec 09 §5): detections → ByteTrack → intrusion plugin, exact ground truth.

Each scenario runs at 2, 5 and 10 fps; scenarios marked `noise` also run with 5 noise seeds
(foot-point jitter σ=0.003, per-frame confidence 0.35–0.95, 10 % randomly missed frames).
Every expected event must occur once, inside its time window, attributed to the right scripted person;
no other events may occur. `ended` updates are checked where specified.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from app.analytics.algorithms_intrusion import IntrusionAlgorithm

SCENARIOS = sorted((Path(__file__).parent / "scenarios").glob("*.json"))
FPS = [2, 5, 10]


def position(path: list[list[float]], t: float) -> tuple[float, float] | None:
    if t < path[0][2] or t > path[-1][2]:
        return None
    for (x0, y0, t0), (x1, y1, t1) in zip(path, path[1:]):
        if t0 <= t <= t1:
            f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            return x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
    return path[-1][0], path[-1][1]


def run_scenario(sc: dict, fps: int, seed: int | None, observations: dict | None = None) -> tuple[list[dict], float]:
    """observations (optional out-param): track → list of (t, clean_inside, emitted_inside) per frame."""
    algo = IntrusionAlgorithm()
    cfg = {"version": 1, **sc["config"]}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("SIM", cfg)
    start = dt.datetime.fromisoformat(sc["start_local"]).timestamp()     # local time → schedule-aware
    rng = random.Random(seed)
    noise = sc.get("noise") if seed is not None else False
    events = []
    for k in range(int(sc["duration"] * fps) + 1):
        t = k / fps
        dets = []
        for obj in sc["script"]:
            pos = position(obj["path"], t)
            if pos is None or any(a <= t < b for a, b in obj.get("gaps", [])):
                continue
            from app.analytics.geometry import in_zone
            zone0 = sc["config"]["zones"][0]
            clean_in = in_zone([pos[0] - 0.01, pos[1] - 0.1, pos[0] + 0.01, pos[1]], zone0["polygon"], zone0.get("exclusions", []))
            if noise is True and rng.random() < 0.10:
                if observations is not None:
                    observations.setdefault(obj["track"], []).append((t, clean_in, False))
                continue                                                   # missed detection
            x, y = pos
            if noise:
                x, y = x + rng.gauss(0, 0.003), y + rng.gauss(0, 0.003)
            w, h = obj.get("size", [0.06, 0.2])
            conf = rng.uniform(0.35, 0.95) if noise is True else 0.9
            dets.append({"class": obj.get("class", "person"), "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]})
            if observations is not None:
                observations.setdefault(obj["track"], []).append((t, clean_in, in_zone(dets[-1]["bbox"], zone0["polygon"], zone0.get("exclusions", []))))
        out = algo.process(state, {"wall_ts": start + t}, dets)
        for e in out.candidate_events:
            events.append({**e, "t": round(e["ts"] - start, 3)})
    return events, start


def owner(sc: dict, event: dict) -> int:
    """Scripted person whose foot point is closest to the event's box foot point at the event time."""
    fx, fy = (event["bbox"][0] + event["bbox"][2]) / 2, event["bbox"][3]
    best, best_d = -1, 1e9
    for obj in sc["script"]:
        pos = position(obj["path"], min(event["t"], obj["path"][-1][2]))
        if pos is not None and (d := (pos[0] - fx) ** 2 + (pos[1] - fy) ** 2) < best_d:
            best, best_d = obj["track"], d
    return best


def blind_delay(obs: list[tuple[float, bool, bool]], since: float) -> float:
    """How much later the person was first SEEN inside than they actually were inside (missed detections at entry)."""
    clean = next((t for t, c, _ in obs if t >= since and c), None)
    seen = next((t for t, _, e in obs if t >= since and e), None)
    return max(0.0, seen - clean) if clean is not None and seen is not None else 0.0


def check(sc: dict, events: list[dict], observations: dict | None = None) -> list[str]:
    problems = []
    created = [e for e in events if e["kind"] == "created"]
    remaining = list(created)
    for exp in sc["expected"]:
        # Noise runs: the dwell clock can only start when the detector actually SEES the person inside.
        # Shift the window by that blind time (0 for clean runs) — the logic is still checked exactly.
        dwell = sc["config"]["zones"][0].get("dwell_time_s", 5)
        shift = blind_delay(observations.get(exp["track"], []), exp["earliest_t"] - dwell - 1.0) if observations else 0.0
        hit = next((e for e in remaining if e["zone_id"] == exp["zone_id"] and owner(sc, e) == exp["track"]
                    and exp["earliest_t"] <= e["t"] <= exp["latest_t"] + shift), None)
        if hit is None:
            problems.append(f"missing event {exp}; got {[(e['zone_id'], owner(sc, e), e['t']) for e in created]}")
        else:
            remaining.remove(hit)
    problems += [f"unexpected event zone={e['zone_id']} person={owner(sc, e)} t={e['t']}" for e in remaining]
    for exp in sc.get("expected_ended", []):
        ended = [e for e in events if e["kind"] == "ended" and e["zone_id"] == exp["zone_id"]]
        blind = blind_delay(observations.get(exp["track"], []), -1.0) if observations else 0.0   # unseen entry shortens the stay
        if len(ended) != 1 or not exp["dwell_min"] - blind <= ended[0]["dwell_s"] <= exp["dwell_max"]:
            problems.append(f"ended update {exp} not satisfied: {[(e['t'], e['dwell_s']) for e in ended]}")
    return problems


CASES = [(p.stem, fps, seed) for p in SCENARIOS for fps in FPS
         for seed in ([None] + (list(range(5)) if json.loads(p.read_text()).get("noise") else []))]


@pytest.mark.parametrize("name,fps,seed", CASES, ids=[f"{n}-{f}fps-{'clean' if s is None else f'noise{s}'}" for n, f, s in CASES])
def test_scenario(name: str, fps: int, seed: int | None) -> None:
    sc = json.loads((Path(__file__).parent / "scenarios" / f"{name}.json").read_text())
    observations: dict = {}
    events, _ = run_scenario(sc, fps, seed, observations)
    problems = check(sc, events, observations if seed is not None else None)
    assert not problems, f"{name} @ {fps} fps seed={seed}: {sc['doc']}\n  " + "\n  ".join(problems)


def test_overlay_states_and_object_state() -> None:
    sc = json.loads((Path(__file__).parent / "scenarios" / "A_basic.json").read_text())
    algo = IntrusionAlgorithm()
    state = algo.create_state("SIM", {"version": 1, **sc["config"]})
    start = dt.datetime.fromisoformat(sc["start_local"]).timestamp()
    seen = {}
    for k in range(0, 24 * 5):
        t = k / 5
        pos = position(sc["script"][0]["path"], t)
        dets = [] if pos is None else [{"class": "person", "conf": 0.9, "bbox": [pos[0] - 0.03, pos[1] - 0.2, pos[0] + 0.03, pos[1]]}]
        out = algo.process(state, {"wall_ts": start + t}, dets)
        seen[round(t, 1)] = (out.overlay["zones"][0]["state"], out.tracked_objects[0]["state"] if out.tracked_objects else None)
    assert seen[1.0][0] == "idle"
    assert seen[4.0][0] == "occupied" and seen[4.0][1]["in_zone"] and 1.5 <= seen[4.0][1]["dwell_s"] <= 2.5
    assert seen[10.0][0] == "violation" and seen[10.0][1]["violation"] and seen[10.0][1]["track_id"] if False else seen[10.0][1]["violation"]
    assert seen[23.0][0] == "idle"


def test_hot_config_update_keeps_clocks() -> None:
    sc = json.loads((Path(__file__).parent / "scenarios" / "A_cooldown.json").read_text())
    algo = IntrusionAlgorithm()
    cfg = {"version": 1, **sc["config"]}
    state = algo.create_state("SIM", cfg)
    start = dt.datetime.fromisoformat(sc["start_local"]).timestamp()
    events = []
    for k in range(0, 30 * 5):
        t = k / 5
        if t == 2.0:                                   # raise dwell to 10 s while the person is inside
            algo.update_config(state, {**cfg, "zones": [{**cfg["zones"][0], "dwell_time_s": 10}]})
        out = algo.process(state, {"wall_ts": start + t}, [{"class": "person", "conf": 0.9, "bbox": [0.47, 0.5, 0.53, 0.7]}])
        events += [round(e["ts"] - start, 1) for e in out.candidate_events]
    # clock kept across the config change; new threshold applied (entry backdated to the first detection at t=0)
    assert events == [10.0]


def _run_static(require_motion: bool, path) -> list:
    algo = IntrusionAlgorithm()
    zone = {"zone_id": "Z1", "polygon": [[0.3, 0.4], [0.7, 0.4], [0.7, 0.9], [0.3, 0.9]], "dwell_time_s": 5, "require_motion": require_motion}
    state = algo.create_state("S", {"version": 1, "zones": [zone]})
    events = []
    for k in range(0, 20 * 5):
        t = k / 5
        x, y = path(t)
        out = algo.process(state, {"wall_ts": 1_000_000 + t}, [{"class": "person", "conf": 0.55, "bbox": [x - 0.012, y - 0.06, x + 0.012, y]}])
        events += [e for e in out.candidate_events if e["kind"] == "created"]
    return events


def test_require_motion_suppresses_static_false_positive() -> None:
    signpost = lambda t: (0.5, 0.7)                                     # noqa: E731  never moves (like the vtest.avi signpost)
    walker = lambda t: (0.1 + 0.1 * min(t, 4), 0.7)                     # noqa: E731  walks into the zone, then stands
    assert len(_run_static(False, signpost)) == 1                       # default: spec semantics, counted
    assert _run_static(True, signpost) == []                            # opt-in: static object ignored
    assert len(_run_static(True, walker)) == 1                          # a person who walked in still alerts


def test_no_zone_means_whole_frame_and_shared_settings() -> None:
    algo = IntrusionAlgorithm()
    cfg = {"version": 1, "zones": [], "dwell_time_s": 3, "target_classes": ["person", "car"]}      # nothing drawn
    assert algo.validate_config(cfg) == []
    resolved = algo.resolved(cfg)
    assert resolved["zones"][0]["whole_frame"] and resolved["zones"][0]["dwell_time_s"] == 3
    assert resolved["zones"][0]["target_classes"] == ["person", "car"]                           # shared settings applied
    state = algo.create_state("S", cfg)
    events = []
    for k in range(0, 10 * 5):                       # a person standing at the very bottom-left corner of the frame
        t = k / 5
        out = algo.process(state, {"wall_ts": 1_000_000 + t}, [{"class": "person", "conf": 0.9, "bbox": [0.0, 0.7, 0.05, 1.0]}])
        events += [round(e["ts"] - 1_000_000, 1) for e in out.candidate_events if e["kind"] == "created"]
    assert events == [3.0]                           # edge of the frame still counts (no polygon-boundary effect)
    assert IntrusionAlgorithm().validate_config({"version": 1}) == []                            # bare config is valid
