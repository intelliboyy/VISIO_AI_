"""Scripted animals scenarios (spec §4): detections → filtering → presence → events.

Each scenario runs at 2, 5 and 10 fps; scenarios marked `noise` also run with 5 noise seeds.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from app.analytics.algorithms_animals import AnimalsAlgorithm

SCENARIOS = sorted((Path(__file__).parent / "scenarios" / "animals").glob("*.json"))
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
    algo = AnimalsAlgorithm()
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
            cls = obj.get("class", "dog")
            conf = 0.9
            if noisy:
                x, y = x + rng.gauss(0, 0.003), y + rng.gauss(0, 0.003)
                conf = rng.uniform(0.35, 0.95)
            w, h = obj.get("size", [0.06, 0.08])
            dets.append({"class": cls, "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]})
        out = algo.process(state, {"wall_ts": start + t, "frame_size": [640, 480]}, dets)
        for e in out.candidate_events:
            events.append({**e, "t": round(e["ts"] - start, 3)})
    return events, state


def check(sc, events):
    problems = []
    created = [e for e in events if e["kind"] == "created"]
    remaining = list(created)
    for exp in sc.get("expected", []):
        hit = next((e for e in remaining
                    if e.get("class") == exp.get("class")
                    and exp["earliest_t"] <= e["t"] <= exp["latest_t"]), None)
        if hit is None:
            problems.append(f"missing expected event {exp}; got {[(e['class'], e['t']) for e in created]}")
        else:
            remaining.remove(hit)
    problems += [f"unexpected event cls={e['class']} t={e['t']}" for e in remaining]
    for exp in sc.get("expected_ended", []):
        ended = [e for e in events if e["kind"] == "ended" and e.get("class") == exp.get("class")]
        if len(ended) != 1:
            problems.append(f"expected 1 ended event for {exp.get('class')}, got {len(ended)}")
    return problems


CASES = [(p.stem, fps, seed) for p in SCENARIOS for fps in json.loads(p.read_text()).get("fps", FPS)
         for seed in ([None] + (list(range(5)) if json.loads(p.read_text()).get("noise") else []))]


@pytest.mark.parametrize("name,fps,seed", CASES,
                         ids=[f"{n}-{f}fps-{'clean' if s is None else f'noise{s}'}" for n, f, s in CASES])
def test_scenario(name, fps, seed):
    sc = json.loads((Path(__file__).parent / "scenarios" / "animals" / f"{name}.json").read_text())
    events, _ = run_scenario(sc, fps, seed)
    problems = check(sc, events)
    assert not problems, f"{name} @ {fps} fps seed={seed}: {sc['doc']}\n  " + "\n  ".join(problems)
