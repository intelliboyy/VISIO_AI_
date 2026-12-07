"""Scripted office scenarios for people-away (vacant_seats): ground-truth timelines → detections → plugin.

Timeline rendering (normalised frame, desks along y = 0.70):
* seated: box 0.06 × 0.12 at the desk;  standing up: 3 s at the desk with a 0.2-high box;
* leaving: walks right along y = 0.80 at 0.15 frame/s until off-frame; returning: the reverse, arriving at the desk at
  `back`, then sits; walkers cross the room along y = 0.85; a visitor sits at a spare desk for a while;
* `occlusion`: every seated person is fully hidden behind a monitor for `length_s` every `every_s` (phase per desk).
Noise seeds add seated box jitter (σ 0.003), 15 % missed detections and confidence 0.3–0.9.
Runs at 1 fps (the operating rate: clean + 3 noise seeds) and 2 fps (clean + 1 seed). Checks: expected events (kind, time window,
people_away) and nothing else; optional number of established seats at the end.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from app.analytics.algorithms_vacant_seats import VacantSeatsAlgorithm

SCENARIOS = sorted((Path(__file__).parent / "scenarios" / "people_away").glob("*.json"))
WALK = 0.15


def person_box(p: dict, i: int, t: float, sc: dict) -> list[float] | None:
    x = p["x"]
    for a, b in p["leaves"]:
        if a <= t < b:
            travel = (1.1 - x) / WALK
            if t < a + 3:
                return [x - 0.03, 0.50, x + 0.03, 0.70]                              # standing up at the desk
            if t >= b - travel:
                xt = 1.1 - WALK * (t - (b - travel))                                 # walking back in
            else:
                xt = x + WALK * (t - (a + 3))                                         # walking out
            return None if xt > 1.05 else [xt - 0.03, 0.60, xt + 0.03, 0.80]
    occ = sc.get("occlusion")
    if occ and (t + 7 * i) % occ["every_s"] < occ["length_s"]:
        return None                                                                  # hidden behind the monitor
    return [x - 0.03, 0.58, x + 0.03, 0.70]


def run_scenario(sc: dict, fps: int, seed: int | None):
    algo = VacantSeatsAlgorithm()
    cfg = {"version": 1, **sc["config"]}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("SIM", cfg)
    start = dt.datetime.fromisoformat(sc["start_local"]).timestamp()
    rng = random.Random(seed)
    noisy = seed is not None
    events, last = [], None
    for k in range(int(sc["duration"] * fps)):
        t = k / fps
        dets = []
        boxes = [(person_box(p, i, t, sc), True) for i, p in enumerate(sc["people"])]
        if sc.get("visitor") and sc["visitor"]["from"] <= t < sc["visitor"]["to"]:
            vx = sc["visitor"]["x"]
            boxes.append(([vx - 0.03, 0.58, vx + 0.03, 0.70], True))
        for wk in sc.get("walkers", []):
            if t >= wk["start"]:
                xt = -0.05 + wk["speed"] * (t - wk["start"])
                if xt < 1.05:
                    boxes.append(([xt - 0.03, 0.65, xt + 0.03, 0.85], False))
        for box, seatedish in boxes:
            if box is None:
                continue
            conf = 0.8
            if noisy:
                if rng.random() < 0.15:
                    continue
                conf = rng.uniform(0.3, 0.9)
                if seatedish:
                    jx, jy = rng.gauss(0, 0.003), rng.gauss(0, 0.003)
                    box = [box[0] + jx, box[1] + jy, box[2] + jx, box[3] + jy]
            dets.append({"class": "person", "conf": conf, "bbox": box})
        last = algo.process(state, {"wall_ts": start + t, "frame_size": [640, 480]}, dets)
        events += [{**e, **e.get("extra", {}), "t": round(e["ts"] - start, 1)} for e in last.candidate_events]
    return events, last


def check(sc: dict, events: list[dict], last) -> list[str]:
    problems, remaining = [], list(events)
    for exp in sc["expected"]:
        hit = next((e for e in remaining if e["kind"] == exp["kind"] and exp["earliest_t"] <= e["t"] <= exp["latest_t"]
                    and e.get("people_away", exp.get("people_away")) == exp.get("people_away", e.get("people_away"))), None)
        if hit is None:
            problems.append(f"missing {exp}; got {[(e['kind'], e['t'], e.get('people_away')) for e in events]}")
        else:
            remaining.remove(hit)
    problems += [f"unexpected {e['kind']} at t={e['t']} people_away={e.get('people_away')}" for e in remaining]
    if "expected_seats" in sc and last.metrics["seats"] != sc["expected_seats"]:
        problems.append(f"{last.metrics['seats']} established seats, expected {sc['expected_seats']} (learning {last.metrics['learning']})")
    return problems


# operating rate (1 fps): clean + 3 noise seeds; 2 fps: clean + 1 seed (each run simulates up to 40 office minutes)
SEEDS = {1: [None, 0, 1, 2], 2: [None, 0]}
CASES = [(p.stem, fps, seed) for p in SCENARIOS for fps in json.loads(p.read_text())["fps"] for seed in SEEDS[fps]]


@pytest.mark.parametrize("name,fps,seed", CASES, ids=[f"{n}-{f}fps-{'clean' if s is None else f'noise{s}'}" for n, f, s in CASES])
def test_scenario(name: str, fps: int, seed: int | None) -> None:
    sc = json.loads((Path(__file__).parent / "scenarios" / "people_away" / f"{name}.json").read_text())
    events, last = run_scenario(sc, fps, seed)
    problems = check(sc, events, last)
    assert not problems, f"{name} @ {fps} fps seed={seed}: {sc['doc']}\n  " + "\n  ".join(problems)
