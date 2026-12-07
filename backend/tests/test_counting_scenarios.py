"""Scripted counting scenarios (spec 09 §5 B): detections → ByteTrack → counting plugin, exact ground truth.

Each scenario runs at 2, 5 and 10 fps (a scenario may restrict fps, e.g. vehicles need ≥ 5 fps per the spec); scenarios
marked `noise` also run with 5 noise seeds: foot-point jitter σ=0.003, confidence 0.35–0.95 per frame, 10 % missed
detections, and 15 % car↔truck class flips per frame for vehicles.
Checks: `expected_counts` = final IN/OUT and per-class counters exactly; `expected_max` = per class IN+OUT ≤ limit.

Acceptance (spec: counting runs at 5–10 fps, "needs ≥ 5 FPS for vehicles at gate speeds"):
* clean runs: exact at 2, 5 and 10 fps;  noisy runs: exact at 5 and 10 fps;
* noisy runs at 2 fps (below the operating point): NEVER an overcount, and recall over all seeds ≥ 95 % (measured and
  printed by test_low_fps_noisy_recall). Misses there are tracks that were never confidently seen before the line
  (e.g. 2 dropped frames + 2 boxes under 0.4 confidence): no evidence of the side they came from, so no count.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from app.analytics.algorithms_counting import LineCountingAlgorithm

from .test_intrusion_scenarios import position

SCENARIOS = sorted((Path(__file__).parent / "scenarios" / "counting").glob("*.json"))
FPS = [2, 5, 10]
FLIP = {"car": "truck", "truck": "car"}


def run_scenario(sc: dict, fps: int, seed: int | None):
    algo = LineCountingAlgorithm()
    cfg = {"version": 1, **sc["config"]}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("SIM", cfg)
    start = dt.datetime.fromisoformat(sc["start_local"]).timestamp()
    rng = random.Random(seed)
    noisy = seed is not None and sc.get("noise")
    outputs = []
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
                if cls in FLIP and rng.random() < 0.15:
                    cls = FLIP[cls]
            w, h = obj.get("size", [0.04, 0.15])
            dets.append({"class": cls, "conf": conf, "bbox": [x - w / 2, y - h, x + w / 2, y]})
        outputs.append(algo.process(state, {"wall_ts": start + t}, dets))
    return outputs, state


def check(sc: dict, state, exact: bool = True) -> list[str]:
    problems = []
    for lid, exp in sc.get("expected_counts", {}).items():
        got = state.counts[lid]
        if not exact:                                       # low-fps noisy run: misses allowed, overcounts never
            for cls, row in got["by_class"].items():
                want = exp["by_class"].get(cls, {"in": 0, "out": 0})
                if row["in"] > want["in"] or row["out"] > want["out"]:
                    problems.append(f"{lid}: OVERCOUNT {cls} {row} > {want}")
            continue
        if (got["in"], got["out"]) != (exp["in"], exp["out"]):
            problems.append(f"{lid}: IN/OUT {got['in']}/{got['out']} expected {exp['in']}/{exp['out']}")
        if got["by_class"] != exp["by_class"]:
            problems.append(f"{lid}: by_class {got['by_class']} expected {exp['by_class']}")
    for lid, limits in sc.get("expected_max", {}).items():
        for cls, limit in limits.items():
            row = state.counts[lid]["by_class"].get(cls, {"in": 0, "out": 0})
            if row["in"] + row["out"] > limit:
                problems.append(f"{lid}: {cls} counted {row['in'] + row['out']} times, at most {limit} allowed")
    for lid, c in state.counts.items():
        if any(v < 0 for row in c["by_class"].values() for v in row.values()):
            problems.append(f"{lid}: negative counter {c['by_class']}")
    return problems


CASES = [(p.stem, fps, seed) for p in SCENARIOS for fps in json.loads(p.read_text()).get("fps", FPS)
         for seed in ([None] + (list(range(5)) if json.loads(p.read_text()).get("noise") else []))]


@pytest.mark.parametrize("name,fps,seed", CASES, ids=[f"{n}-{f}fps-{'clean' if s is None else f'noise{s}'}" for n, f, s in CASES])
def test_scenario(name: str, fps: int, seed: int | None) -> None:
    sc = json.loads((Path(__file__).parent / "scenarios" / "counting" / f"{name}.json").read_text())
    _, state = run_scenario(sc, fps, seed)
    problems = check(sc, state, exact=not (fps < 5 and seed is not None))
    assert not problems, f"{name} @ {fps} fps seed={seed}: {sc['doc']}\n  " + "\n  ".join(problems)


def test_low_fps_noisy_recall() -> None:
    expected = counted = 0
    for p in SCENARIOS:
        sc = json.loads(p.read_text())
        if not sc.get("noise") or "expected_counts" not in sc or 2 not in sc.get("fps", FPS):
            continue
        for seed in range(5):
            _, state = run_scenario(sc, 2, seed)
            for lid, exp in sc["expected_counts"].items():
                expected += exp["in"] + exp["out"]
                got = state.counts[lid]["by_class"]
                counted += sum(min(got.get(c, {}).get(d, 0), v[d]) for c, v in exp["by_class"].items() for d in ("in", "out"))
    recall = counted / expected
    print(f"\n2 fps + noise: {counted}/{expected} crossings counted, recall {recall:.1%}")
    assert recall >= 0.95


def test_gate_events_and_aggregate_records_agree() -> None:
    sc = json.loads((Path(__file__).parent / "scenarios" / "counting" / "B_gate_mixed.json").read_text())
    outputs, state = run_scenario(sc, 5, None)
    records = [r for o in outputs for r in o.metrics["crossings"]]
    assert sum(r["n"] for r in records if r["total"] and r["direction"] == "in") == state.counts["L1"]["in"]
    assert sum(r["n"] for r in records if r["total"] and r["direction"] == "out") == state.counts["L1"]["out"]
    cands = [c for o in outputs for c in o.candidate_events]
    created = [c for c in cands if c["kind"] == "created"]
    # 95 s of traffic → 2 one-minute batches; every crossing is in exactly one batch
    assert len(created) == 2
    finals = {c["key"]: c["extra"] for c in cands if c.get("final")}
    last_open = {c["key"]: c["extra"] for c in cands if c["kind"] in ("created", "updated")}
    batch_totals = sum(e["in"] + e["out"] for e in {**last_open, **finals}.values())
    assert batch_totals == 25
