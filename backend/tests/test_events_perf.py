"""Performance of the SQLite event store at 6 months of history (200k events). Numbers are printed (run with -s)."""
from __future__ import annotations

import os
import statistics
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import event_export
from app.events import EventStore, iso, site_zone
from tests.test_events import cand
from tests.test_events_db import bulk_insert, make_event

N = 200_000
START = datetime(2026, 5, 1, tzinfo=timezone.utc).timestamp()
SPAN = 183 * 86400
# Time limits are the design targets × SLACK: shared CI runners (Windows) and a busy dev box are slower and noisier.
SLACK = float(os.environ.get("VMS_PERF_SLACK") or (3.0 if os.environ.get("CI") else 1.5))
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 600 + b"\xff\xd9"


@pytest.fixture(scope="module")
def big(tmp_path_factory) -> EventStore:
    root = tmp_path_factory.mktemp("perf200k")
    store = EventStore(root)
    t0 = time.perf_counter()
    for lo in range(1, N + 1, 20_000):                                      # 10 transactions of 20k
        bulk_insert(store, [make_event(i, START + (i - 1) * SPAN / N, camera=f"cam-{i % 8}", type_=("ppe", "intrusion", "phone")[i % 3],
                                       severity=("low", "medium", "high", "critical")[i % 4]) for i in range(lo, lo + 20_000)])
    print(f"\n[perf] seeded {N:,} events in {time.perf_counter() - t0:.1f}s; events.db {(root / 'events.db').stat().st_size / 1e6:.0f} MB")
    return store


def best_of(fn, n: int = 5) -> float:
    out = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t)
    return min(out)


def test_first_page_of_a_month_range_under_200ms(big: EventStore) -> None:
    zone, name = site_zone("Europe/Berlin")
    r = event_export.parse_range(zone, name, None, None, "2026-07")                  # a month in the middle of the 6
    page = lambda: big.query(since=r.since, before=r.before, limit=50)               # noqa: E731
    assert len(page()["items"]) == 50
    filtered = lambda: big.query(since=r.since, before=r.before, camera_ids=["cam-3"], types=["ppe"], limit=50)   # noqa: E731
    assert filtered()["items"]
    t_page, t_filtered = best_of(page), best_of(filtered)
    t_newest = best_of(lambda: big.query(limit=50))
    print(f"[perf] first page, 1-month range: {t_page * 1000:.1f} ms; + camera/type filter: {t_filtered * 1000:.1f} ms; no range: {t_newest * 1000:.1f} ms")
    assert max(t_page, t_filtered, t_newest) < 0.2 * SLACK


def test_count_for_preview_under_1s(big: EventStore) -> None:
    zone, name = site_zone("Europe/Berlin")
    r = event_export.parse_range(zone, name, None, None, "2026-07")
    f = {"since": r.since, "before": r.before}
    n = big.count(f)
    assert 30_000 < n < 35_000
    t = best_of(lambda: big.count(f))
    t_all = best_of(lambda: big.count({}))
    print(f"[perf] count 1 month ({n:,} rows): {t * 1000:.1f} ms; count all {N:,}: {t_all * 1000:.1f} ms")
    assert max(t, t_all) < 1.0 * SLACK


def test_timeline_of_six_months_under_1_5s(big: EventStore) -> None:
    zone, name = site_zone("Europe/Berlin")
    r = event_export.parse_range(zone, name, "2026-05-01", "2026-10-31", None)
    run = lambda: big.timeline(r.start, r.end, zone, "day", {})                       # noqa: E731
    buckets = run()
    assert len(buckets) == 184 and sum(b["count"] for b in buckets) >= N - 5_000
    t_day = best_of(run, 3)
    t_week = best_of(lambda: big.timeline(r.start, r.end, zone, "week", {"camera_ids": ["cam-3"]}), 3)
    print(f"[perf] timeline 6 months x {N:,} events: day buckets {t_day * 1000:.0f} ms; week buckets + camera filter {t_week * 1000:.0f} ms")
    assert max(t_day, t_week) < 1.5 * SLACK


def test_create_at_200k_rows_under_20ms(big: EventStore) -> None:
    times = []
    for i in range(40):
        t = time.perf_counter()
        big.process(cand(key=f"perf-{i}", ts=START + SPAN + i), "s", "a", None)          # no snapshot
        times.append(time.perf_counter() - t)
    med, worst = statistics.median(times) * 1000, max(times) * 1000
    print(f"[perf] _create at {N:,} rows (no snapshot): median {med:.2f} ms, worst {worst:.2f} ms")
    assert med < 20 * SLACK and worst < 20 * SLACK
    assert big.count() == N + 40


def test_export_zip_20k_events_with_images_fast_and_bounded_memory(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    n = 20_000
    base = datetime(2026, 5, 1, tzinfo=timezone.utc).timestamp()
    bulk_insert(store, [make_event(i, base + i * 60) for i in range(1, n + 1)])
    store.snap_dir.mkdir(parents=True, exist_ok=True)
    for i in range(1, n + 1):
        (store.snap_dir / f"EVT-{i:06d}.jpg").write_bytes(JPEG)
    zone, name = site_zone("UTC")
    r = event_export.parse_range(zone, name, "2026-05-01", "2026-06-30", None)
    assert store.count({"since": r.since, "before": r.before}) == n
    tracemalloc.start()
    t0, size, chunks = time.perf_counter(), 0, 0
    for chunk in event_export.stream_zip(store, r, {}, None, lambda eid: None, False, lambda c: "Gate 1", None):
        size += len(chunk)
        chunks += 1
    elapsed = time.perf_counter() - t0
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(f"[perf] export.zip of {n:,} events + images: {elapsed:.2f} s, {size / 1e6:.1f} MB in {chunks:,} chunks, tracemalloc peak {peak / 1e6:.1f} MB")
    assert elapsed < 10 * SLACK and peak < 50e6
    # the archive is valid and complete (written to disk here, never held in memory by the exporter)
    import zipfile
    out = tmp_path / "out.zip"
    with out.open("wb") as f:
        for chunk in event_export.stream_zip(store, r, {}, None, lambda eid: None, False, lambda c: "", None):
            f.write(chunk)
    with zipfile.ZipFile(out) as zf:
        assert len(zf.namelist()) == n + 1 and zf.testzip() is None
