"""Scripted fire/smoke scenarios (spec §6): scripted detections → fire/smoke plugin.

Each scenario runs at 1 (the algorithm's own typical rate), 2, 5 and 10 fps.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from app.analytics.algorithms_fire_smoke import FireSmokeAlgorithm

SCENARIOS = sorted((Path(__file__).parent / "scenarios" / "fire_smoke").glob("*.json"))
FPS = [1, 2, 5, 10]


def run_scenario(sc, fps, seed=None):
    algo = FireSmokeAlgorithm()
    cfg = {"version": 1, **sc["config"]}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("SIM", cfg)
    start = dt.datetime.fromisoformat(sc["start_local"]).timestamp()
    events = []
    for k in range(int(sc["duration"] * fps) + 1):
        t = k / fps
        dets = []
        for obj in sc["script"]:
            if t < obj["t_start"] or t > obj["t_end"]:
                continue
            dets.append({"class": obj["class"], "conf": obj["conf"],
                         "bbox": obj["bbox"], "feat": obj.get("feat", {})})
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
    problems += [f"unexpected event cls={e['class']} kind={e['kind']} t={e['t']}"
                 for e in remaining]
    return problems


CASES = [(p.stem, fps, None) for p in SCENARIOS for fps in json.loads(p.read_text()).get("fps", FPS)]


@pytest.mark.parametrize("name,fps,seed", CASES,
                         ids=[f"{n}-{f}fps" for n, f, s in CASES])
def test_scenario(name, fps, seed):
    sc = json.loads((Path(__file__).parent / "scenarios" / "fire_smoke" / f"{name}.json").read_text())
    events, _ = run_scenario(sc, fps, seed)
    problems = check(sc, events)
    assert not problems, f"{name} @ {fps} fps: {sc['doc']}\n  " + "\n  ".join(problems)
