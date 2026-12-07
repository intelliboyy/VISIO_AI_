"""Real-footage regression: counting on vtest.avi against hand-verified ground truth (tests/fixtures/vtest_walkway_gt.json).

Replays CACHED detector output (tools/cache_detections.py → data/eval/dets_nano_10fps.json, not committed) through the
real ByteTrack + counting plugin, so the test is fast and deterministic. Skipped when the cache is missing.
A counted crossing is correct when a ground-truth crossing with the same direction lies within ±1.5 s (each GT crossing
matches at most once).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.analytics.algorithms_counting import LineCountingAlgorithm

ROOT = Path(__file__).resolve().parents[1]
GT = ROOT / "tests" / "fixtures" / "vtest_walkway_gt.json"
CACHE = ROOT / "data" / "eval" / "dets_nano_10fps.json"


@pytest.mark.skipif(not CACHE.exists(), reason="run tools/cache_detections.py media/vtest.avi first")
@pytest.mark.parametrize("fps", [2, 5, 10])
def test_vtest_walkway_counts(fps: int) -> None:
    fixture = json.loads(GT.read_text())
    dets = json.loads(CACHE.read_text())
    algo = LineCountingAlgorithm()
    state = algo.create_state("VTEST", {"version": 1, "lines": [fixture["line"]]})     # defaults: every crossing counts
    step = 10 // fps
    got = []
    for k in range(0, len(dets), step):
        out = algo.process(state, {"wall_ts": k / 10}, dets[k])
        got += [(r["ts"], r["direction"]) for r in out.metrics["crossings"] if r["total"]]
    left = [(c["t"], c["direction"]) for c in fixture["crossings"]]
    correct = 0
    for t, d in got:
        hit = next((g for g in left if g[1] == d and abs(g[0] - t) <= 1.5), None)
        if hit:
            left.remove(hit)
            correct += 1
    precision, recall = correct / max(1, len(got)), correct / len(fixture["crossings"])
    print(f"\nvtest walkway @ {fps} fps: {correct}/{len(fixture['crossings'])} found, {len(got)} counted, "
          f"precision {precision:.0%}, recall {recall:.0%}, missed {[g[0] for g in left]}")
    assert precision >= 0.9 and recall >= 0.9
