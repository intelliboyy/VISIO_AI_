"""Scripted proximity scenarios (spec §3): detections → ByteTrack → proximity plugin.

Each scenario runs at 2, 5 and 10 fps; scenarios marked `noise` also run with 5 noise seeds.
Checks expected event counts, types, levels and timing.

Acceptance (spec: proximity needs ≥ 8 analysed fps because both objects move):
* clean runs and noisy runs at ≥ 5 fps: every expected event inside its time window, no other events;
* noisy runs at 2 fps (below the operating point): every expected event still occurs, in order, with the right level
  and severity and NO extra/duplicate event — but it may be late (a track that must be re-confirmed after dropped and
  low-confidence frames restarts persistence). The lateness is measured and printed by test_low_fps_lateness.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from app.analytics.algorithms_proximity import ProximityAlgorithm

SCENARIOS = sorted((Path(__file__).parent / "scenarios" / "proximity").glob("*.json"))
FPS = [2, 5, 10]


def position(path, t):
    if t < path[0][2] or t > path[-1][2]:
        return None
    for (x0, y0, t0), (x1, y1, t1) in zip(path, path[1:]):
        if t0 <= t <= t1:
            f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            return x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
    return path[-1][0], path[-1][1]


def run_scenario(sc, fps, seed):
    algo = ProximityAlgorithm()
    cfg = {"version": 1, **sc["config"]}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("SIM", cfg)
    start = dt.datetime.fromisoformat(sc["start_local"]).timestamp()
    rng = random.Random(seed)
    noisy = seed is not None and sc.get("noise")
    events = []
    for k in range(int(sc["duration"] * fps) + 1):
        t = k / fps
        dets = []
        for obj in sc["script"]:
            pos = position(obj["path"], t)
            if pos is None or any(a <= t < b for a, b in obj.get("gaps", [])):
                continue
            if noisy and rng.random() < 0.10:
                continue
            x, y = pos
            cls = obj.get("class", "person")
            conf = 0.9
            if noisy:
                x, y = x + rng.gauss(0, 0.003), y + rng.gauss(0, 0.003)
                conf = rng.uniform(0.35, 0.95)
            w, h = obj.get("size", [0.04, 0.15])
            dets.append({"class": cls, "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]})
        out = algo.process(state, {"wall_ts": start + t, "frame_size": [640, 480]}, dets)   # engine-shaped meta
        for e in out.candidate_events:
            events.append({**e, **e.get("extra", {}), "t": round(e["ts"] - start, 3)})
    return events, state


def check(sc, events, strict_time=True):
    problems = []
    created = [e for e in events if e["kind"] == "created"]
    remaining = list(created)
    for exp in sc.get("expected", []):
        hit = next((e for e in remaining
                    if e.get("level") == exp.get("level")
                    and exp["earliest_t"] <= e["t"] <= (exp["latest_t"] if strict_time else float("inf"))
                    and all(e.get(k) == exp[k] for k in ("severity", "zone_id") if k in exp)), None)
        if hit is None:
            problems.append(f"missing expected event {exp}; got {[(e['level'], e['track_id'], e['t']) for e in created]}")
        else:
            remaining.remove(hit)
    problems += [f"unexpected event level={e['level']} track={e['track_id']} t={e['t']}"
                 for e in remaining]
    for exp in sc.get("expected_ended", []):
        ended = [e for e in events if e["kind"] == "ended" and e.get("level") == exp.get("level")]
        if len(ended) != 1:
            problems.append(f"expected 1 ended event for {exp}, got {len(ended)}")
    return problems


CASES = [(p.stem, fps, seed) for p in SCENARIOS for fps in json.loads(p.read_text()).get("fps", FPS)
         for seed in ([None] + (list(range(5)) if json.loads(p.read_text()).get("noise") else []))]


@pytest.mark.parametrize("name,fps,seed", CASES,
                         ids=[f"{n}-{f}fps-{'clean' if s is None else f'noise{s}'}" for n, f, s in CASES])
def test_scenario(name, fps, seed):
    sc = json.loads((Path(__file__).parent / "scenarios" / "proximity" / f"{name}.json").read_text())
    events, _ = run_scenario(sc, fps, seed)
    problems = check(sc, events, strict_time=not (fps < 5 and seed is not None))
    assert not problems, f"{name} @ {fps} fps seed={seed}: {sc['doc']}\n  " + "\n  ".join(problems)


def test_low_fps_lateness() -> None:
    late = []
    for p in SCENARIOS:
        sc = json.loads(p.read_text())
        if not sc.get("noise") or 2 not in sc.get("fps", FPS):
            continue
        for seed in range(5):
            events, _ = run_scenario(sc, 2, seed)
            created = [e for e in events if e["kind"] == "created"]
            for exp in sc.get("expected", []):
                hit = next((e for e in created if e.get("level") == exp["level"] and e["t"] >= exp["earliest_t"]), None)
                assert hit is not None, f"{p.stem} seed {seed}: missing {exp}"
                late.append(max(0.0, hit["t"] - exp["latest_t"]))
    print(f"\n2 fps + noise: {len(late)} alerts, {sum(x > 0 for x in late)} late, worst {max(late):.1f} s, mean {sum(late) / len(late):.2f} s")
