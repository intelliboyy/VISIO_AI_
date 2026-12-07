"""Counting integration pieces: batched events in the EventStore, line snapshot, per-minute CountStore, restore."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import cv2
import numpy as np

from app.analytics.algorithms_counting import LineCountingAlgorithm
from app.counts import CountStore
from app.events import EventStore


def crossing_frames(n_people: int, start_x: float = 0.1):
    frames = []
    for k in range(n_people):
        x = start_x + 0.15 * k
        frames += [[{"class": "person", "conf": 0.9, "bbox": [x - 0.02, 0.15 + 0.04 * i, x + 0.02, 0.3 + 0.04 * i]}] for i in range(12)]
    return frames


def yesterday_at(*hms: int) -> float:
    """A recent local time: CountStore drops buckets older than its retention window, so the date cannot be fixed."""
    return dt.datetime.combine(dt.date.today() - dt.timedelta(days=1), dt.time(*hms)).timestamp()


def test_counting_events_through_event_store(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    created, updated = [], []
    store.on_created, store.on_updated = created.append, updated.append
    algo = LineCountingAlgorithm()
    state = algo.create_state("CAM-1", {"version": 1, "lines": [{"line_id": "L1", "name": "Gate", "p1": [0.05, 0.5], "p2": [0.95, 0.5]}]})
    frame = np.full((360, 640, 3), 90, np.uint8)
    frames = crossing_frames(4) + [[]] * 400                                      # 4 crossings, then 80 s idle at 5 fps
    for k, dets in enumerate(frames):
        out = algo.process(state, {"wall_ts": 1_000_000 + k / 5}, dets)
        for cand in out.candidate_events:
            store.process(cand, "ses_1", algo.id, frame)
    assert len(created) == 1                                                      # batched: one event for the minute
    e = store.get(created[0]["id"])
    assert e["type"] == "count_increment" and e["severity"] == "info" and e["zone_id"] == "L1"
    assert e["payload"]["in"] == 4 and e["payload"]["crossings_total"] == 4 and e["payload"]["ongoing"] is False
    assert e["payload"]["totals"] == {"in": 4, "out": 0} and e["dwell_s"] is None
    assert updated and updated[-1]["payload"]["ended_at"]                         # closed after the window
    img = cv2.imread(str(tmp_path / "events" / f"{e['id']}.jpg"))
    assert img is not None and img.shape[:2] == (360, 640)
    # the line is drawn across the middle row (BGR "info" colour), the frame was flat grey before
    row = img[180, 40:600].astype(int)
    assert (np.abs(row - 90).sum(axis=1) > 60).mean() > 0.9


def test_count_store_minutes_totals_query_and_persistence(tmp_path: Path) -> None:
    cs = CountStore(tmp_path)
    t0 = yesterday_at(10, 0, 30)
    cs.add("S", "C", [{"line_id": "L", "direction": "in", "class": "person", "ts": t0, "n": 1, "total": True},
                      {"line_id": "L", "direction": "in", "class": "car", "ts": t0 + 40, "n": 1, "total": True},   # next minute
                      {"line_id": "L", "direction": "out", "class": "person", "ts": t0 + 45, "n": 1, "total": True},
                      # car → truck re-attribution: by_class only
                      {"line_id": "L", "direction": "in", "class": "car", "ts": t0 + 50, "n": -1, "total": False},
                      {"line_id": "L", "direction": "in", "class": "truck", "ts": t0 + 50, "n": 1, "total": False}])
    tot = cs.totals("S", "C", t0 - 3600)["L"]
    assert (tot["in"], tot["out"]) == (2, 1)
    assert tot["by_class"] == {"person": {"in": 1, "out": 1}, "car": {"in": 0, "out": 0}, "truck": {"in": 1, "out": 0}}
    assert cs.totals("S", "C", t0 + 30)["L"]["in"] == 1                          # only the second minute
    assert cs.totals("OTHER", "C", 0) == {}
    q = cs.query("S", None, t0 - 3600, 60)[0]
    assert [p["in"] for p in q["series"]] == [1, 1] and (q["in"], q["out"]) == (2, 1)
    assert len(cs.query("S", None, t0 - 3600, 3600)[0]["series"]) == 1          # hourly re-bucketing
    cs.save(force=True)
    again = CountStore(tmp_path)
    again.load()
    assert again.totals("S", "C", 0)["L"]["in"] == 2


def test_restore_after_restart_continues_counts(tmp_path: Path) -> None:
    cs = CountStore(tmp_path)
    algo = LineCountingAlgorithm()
    algo.restore = cs.totals
    cfg = {"version": 1, "lines": [{"line_id": "L1", "p1": [0.05, 0.5], "p2": [0.95, 0.5]}]}
    start = yesterday_at(10, 0, 0)
    state = algo.create_state("C", cfg)
    for k, dets in enumerate(crossing_frames(3)):
        out = algo.process(state, {"wall_ts": start + k / 5, "session_id": "S"}, dets)
        cs.add("S", "C", out.metrics["crossings"])
    assert state.counts["L1"]["in"] == 3
    restarted = algo.create_state("C", cfg)                                        # backend restart, same session
    out = algo.process(restarted, {"wall_ts": start + 60, "session_id": "S"}, [])
    assert out.overlay["lines"][0]["in"] == 3
    fresh = algo.create_state("C", cfg)                                            # a NEW session starts at zero
    assert algo.process(fresh, {"wall_ts": start + 60, "session_id": "S2"}, []).overlay["lines"][0]["in"] == 0
    tomorrow = algo.create_state("C", cfg)                                         # after the daily reset: zero
    assert algo.process(tomorrow, {"wall_ts": start + 86400, "session_id": "S"}, []).overlay["lines"][0]["in"] == 0
