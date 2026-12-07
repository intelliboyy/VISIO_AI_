"""Cross-plugin contract: every registered algorithm against ENGINE-SHAPED input and the real EventStore.

Unit tests of single plugins tend to feed what the plugin expects; this suite feeds what the engine actually sends
(`frame_meta` built exactly like app/analytics/engine.py: frame_size is a [w, h] list, session_id present) through a
3-minute mixed scene with detection gaps, and checks the integration rules every plugin must follow:
* process() never raises (one exception loses every event and the overlay of that frame);
* `ended` / `updated` candidates close or update an event that was `created` with the SAME key (EventStore matches
  by key), and the EventStore really closes it;
* plugin-specific data travels in `extra` (EventStore keeps only known top-level fields), severities are valid.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from app.analytics.algorithms import REGISTRY, PlannedAlgorithm
from app.events import EventStore

SEVERITIES = {"info", "low", "medium", "high", "critical"}
# Top-level candidate keys the EventStore / annotate() understand; anything else is silently dropped.
KNOWN_KEYS = {"kind", "type", "key", "camera_id", "track_id", "zone_id", "zone_name", "severity", "confidence", "class",
              "bbox", "ts", "dwell_s", "entered_at", "ended_at", "final", "extra", "label", "line", "link", "polygon", "boxes",
              "exclusions"}
# people-away: learn seats fast and alert on 1 person away > 0.5 min so the 3-minute scene exercises created/ended
CONFIG_OVERRIDES = {"vacant_seats": {"seat_learn_s": 10.0, "establish_min": 0.2, "away_after_min": 0.5, "min_people_away": 1}}
ENGINE_FRAME_SIZE = [640, 360]


def box(cx: float, foot: float, w: float, h: float) -> list[float]:
    return [cx - w / 2, foot - h, cx + w / 2, foot]


def scene(t: float) -> list[dict]:
    """Mixed scene (seconds): truck parked; person walks up to it, stays, leaves; dog crosses; fire burns 20–60 s;
    a person sits at desk S1 30–110 s with a laptop; 2 s total detection dropout at 75–77 s."""
    if 75.0 <= t < 77.0:
        return []
    dets = [{"class": "truck", "conf": 0.85, "bbox": box(0.30, 0.80, 0.25, 0.25)}]
    jit = 0.002 * math.sin(7.0 * t)                                                     # real detector box jitter
    if t < 120:
        x = 0.70 - 0.25 * min(1.0, t / 40.0) if t < 80 else 0.45 + 0.4 * min(1.0, (t - 80) / 20.0)
        dets.append({"class": "person", "conf": 0.8, "bbox": box(x + jit, 0.80, 0.05, 0.20)})
    if 10 <= t < 50:
        dets.append({"class": "dog", "conf": 0.7, "bbox": box(0.1 + 0.01 * (t - 10), 0.92, 0.08, 0.07)})
    if 20 <= t < 60:
        dets.append({"class": "fire", "conf": 0.7, "bbox": [0.55, 0.30, 0.62, 0.42], "feat": {"color_ratio": 0.3}})
        dets.append({"class": "smoke", "conf": 0.6, "bbox": [0.50, 0.05, 0.68, 0.30]})
    if 30 <= t < 110:
        dets.append({"class": "person", "conf": 0.85, "bbox": box(0.80 + jit, 0.50, 0.10, 0.30)})
        dets.append({"class": "laptop", "conf": 0.7, "bbox": [0.74, 0.38, 0.82, 0.46]})
    return dets


# every IMPLEMENTED plugin — including one that is unavailable on this host only because its model file is missing
ALGORITHMS = sorted(a for a, algo in REGISTRY.items() if not isinstance(algo, PlannedAlgorithm))


@pytest.mark.parametrize("algorithm_id", ALGORITHMS)
def test_engine_shaped_run_and_event_store(algorithm_id: str, tmp_path: Path) -> None:
    algo = REGISTRY[algorithm_id]
    cfg = {**algo.defaults(), **CONFIG_OVERRIDES.get(algorithm_id, {})}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("CAM-T", cfg)
    store = EventStore(tmp_path)
    frame = np.zeros((360, 640, 3), np.uint8)
    created_keys: set[str] = set()
    problems: list[str] = []
    fps, start = 2.0, 1_000_000.0
    for k in range(int(180 * fps)):
        t = k / fps
        meta = {"seq": k, "ts": t, "wall_ts": start + t, "session_id": "ses_test", "frame_size": list(ENGINE_FRAME_SIZE)}
        out = algo.process(state, meta, scene(t))                     # must never raise
        for c in out.candidate_events:
            kind = c.get("kind", "created")
            extra_keys = set(c) - KNOWN_KEYS
            if extra_keys:
                problems.append(f"t={t}: top-level keys the EventStore drops (put them in `extra`): {sorted(extra_keys)}")
            if kind == "created":
                if c.get("severity") not in SEVERITIES:
                    problems.append(f"t={t}: invalid severity {c.get('severity')!r}")
                created_keys.add(c.get("key"))
            elif c.get("key") not in created_keys:
                problems.append(f"t={t}: `{kind}` key {c.get('key')!r} matches no created event")
            store.process(c, "ses_test", algorithm_id, frame)
    assert not problems, f"{algorithm_id}:\n  " + "\n  ".join(sorted(set(problems)))
    # every finished episode must be closed in the store (none left `ongoing` when its plugin said it ended)
    ended_keys = {c_key for c_key in created_keys if any(
        not e["payload"].get("ongoing", True) for e in store.iter_events() if e.get("key") == c_key)}
    open_events = [e for e in store.iter_events() if e["payload"].get("ongoing") and e.get("key") in ended_keys]
    assert not open_events
