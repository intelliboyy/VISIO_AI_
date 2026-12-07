"""`from`/`to` instants are normalised to UTC (offset, naive, Z) and retention unlinks files outside the store lock."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from app.events import EventStore
from tests.test_event_export import env, seed  # noqa: F401 — fixtures / helpers
from tests.test_events import cand
from tests.test_security import fast_hashes, secured, setup_admin  # noqa: F401 — fixtures used by `env`
from tests.test_events_db import bulk_insert, make_event, utc


def ids(resp) -> list[str]:
    assert resp.status_code == 200, resp.text
    return sorted(e["id"] for e in resp.json()["items"]) if "items" in resp.json() else []


def csv_ids(resp) -> list[str]:
    assert resp.status_code == 200, resp.text
    return sorted(line.split(",")[0] for line in resp.text.splitlines()[1:])


@pytest.fixture()
def seeded(env):  # noqa: F811
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 11, 1, 0, 0, 0), {}), (2, utc(2026, 11, 1, 6, 0, 0), {}), (3, utc(2026, 11, 1, 18, 29, 59), {}),
                 (4, utc(2026, 11, 1, 18, 30, 0), {}), (5, utc(2026, 11, 2, 12, 0, 0), {})], images=False)
    return client


def test_offset_value_matches_the_equivalent_z_value(seeded) -> None:
    z = seeded.get("/api/v1/events?from=2026-11-01T00:00:00.000Z&to=2026-11-01T18:29:59.999Z")
    offset = seeded.get("/api/v1/events", params={"from": "2026-11-01T05:30:00+05:30", "to": "2026-11-01T23:59:59.999+05:30"})
    assert ids(z) == ids(offset) == ["EVT-000001", "EVT-000002", "EVT-000003"]


def test_naive_and_second_precision_values_are_utc(seeded) -> None:
    assert ids(seeded.get("/api/v1/events?from=2026-11-01T06:00:00&to=2026-11-01T18:30:00")) == ["EVT-000002", "EVT-000003", "EVT-000004"]
    assert ids(seeded.get("/api/v1/events?from=2026-11-01T06:00:00Z")) == ["EVT-000002", "EVT-000003", "EVT-000004", "EVT-000005"]


def test_export_csv_iso_mode_normalises_too(seeded) -> None:
    a = seeded.get("/api/v1/events/export.csv", params={"from": "2026-11-01T11:30:00+05:30", "to": "2026-11-01T23:59:59+05:30"})
    b = seeded.get("/api/v1/events/export.csv?from=2026-11-01T06:00:00.000Z&to=2026-11-01T18:29:59.000Z")
    assert csv_ids(a) == csv_ids(b) == ["EVT-000002", "EVT-000003"]


@pytest.mark.parametrize("path", ["events", "events/export.csv"])
@pytest.mark.parametrize("qs", ["from=yesterday", "to=2026-13-45T00:00:00Z", "from=2026-11-01T25:00:00"])
def test_unparseable_instant_is_422(seeded, path: str, qs: str) -> None:
    r = seeded.get(f"/api/v1/{path}?{qs}")
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_retention_unlinks_outside_the_lock(tmp_path: Path, monkeypatch) -> None:
    store = EventStore(tmp_path)
    old = utc(2026, 1, 1, 0, 0, 0)
    bulk_insert(store, [make_event(i, old + i) for i in range(1, 301)])
    clips = tmp_path / "clips"
    real_unlink = Path.unlink

    def slow_unlink(self, *a, **k):
        time.sleep(0.004)
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", slow_unlink)
    done: dict[str, float] = {}

    def retention() -> None:
        t = time.perf_counter()
        done["removed"] = store.remove_older_than(utc(2026, 6, 1, 0, 0, 0), clips, batch=300)
        done["total"] = time.perf_counter() - t
    th = threading.Thread(target=retention)
    th.start()
    time.sleep(0.05)                                      # retention is now in its unlink phase
    worst = 0.0
    while th.is_alive():
        t = time.perf_counter()
        store.process(cand(key=f"live-{time.monotonic()}", ts=time.time()), "s", "a", None)
        worst = max(worst, time.perf_counter() - t)
        time.sleep(0.02)
    th.join()
    assert done["removed"] == 300 and done["total"] > 1.0                          # 600 slow unlinks
    assert worst < done["total"] / 5, f"create waited {worst:.2f}s of {done['total']:.2f}s retention"
