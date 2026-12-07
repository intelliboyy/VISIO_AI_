"""SQLite event store: migration from events.json, ids, threads, paging, retention at 183 days, `visible` predicate."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.events import INSERT_SQL, EventStore, _row, iso, local_stamp, site_zone
from tests.test_events import cand, frame


def utc(*a) -> float:
    return datetime(*a, tzinfo=timezone.utc).timestamp()


_ZONES: dict[str, tuple] = {}


def make_event(seq: int, ts: float, camera: str = "cam-a", type_: str = "intrusion", severity: str = "high", tz: str = "UTC") -> dict:
    zone, name = _ZONES.setdefault(tz, site_zone(tz))
    return {"id": f"EVT-{seq:06d}", "session_id": "s", "camera_id": camera, "algorithm_id": "a", "type": type_, "severity": severity,
            "status": "new", "ts": iso(ts), **local_stamp(ts, zone, name), "track_id": seq % 50, "zone_id": "Z1", "confidence": 0.9,
            "dwell_s": 1.5, "payload": {"bbox": [0.1, 0.1, 0.2, 0.2], "class": "person", "zone_name": "Boiler", "ended_at": None, "ongoing": False},
            "snapshot_url": f"/api/v1/events/EVT-{seq:06d}/snapshot", "clip_url": None, "clip_status": "unavailable", "note": None,
            "acknowledged_at": None, "updated_at": iso(ts), "key": f"k{seq}"}


def bulk_insert(store: EventStore, events: list[dict]) -> None:
    """Test helper: insert many prepared events in one transaction (bypasses snapshot + announce)."""
    rows = [_row(int(e["id"][4:]), e) for e in events]
    with store._lock:
        store._transaction(lambda: (store._db.executemany(INSERT_SQL, rows), store._bump_seq(max(r[0] for r in rows) + 1)))
        store._next_seq = max(store._next_seq, max(r[0] for r in rows) + 1)


def ids(page: dict) -> list[str]:
    return [e["id"] for e in page["items"]]


# ---------------------------------------------------------------- migration
def legacy_rows() -> list[dict]:
    rows = [make_event(i, utc(2026, 3, 29, 1, 0) + i * 60) for i in (1, 2, 3)]
    for r in rows[:1]:                                  # an old event without stamps
        for k in ("local_date", "local_time", "tz", "tz_abbr", "utc_offset"):
            r.pop(k)
    return rows


def test_migration_imports_once_backfills_and_continues_numbering(tmp_path: Path) -> None:
    (tmp_path / "events.json").write_text(json.dumps(legacy_rows()))
    store = EventStore(tmp_path)
    store.zone_name = lambda: "Europe/Berlin"
    store.load()
    assert not (tmp_path / "events.json").exists() and (tmp_path / "events.json.migrated").is_file()
    assert [e["id"] for e in store.query(limit=10)["items"]] == ["EVT-000003", "EVT-000002", "EVT-000001"]
    old = store.get("EVT-000001")
    assert (old["local_date"], old["local_time"], old["tz"], old["utc_offset"]) == ("2026-03-29", "03:01:00", "Europe/Berlin", "+02:00")
    assert store.get("EVT-000002")["tz"] == "UTC"                              # events that had stamps keep them
    assert store.process(cand(key="n"), "s", "a", None)["id"] == "EVT-000004"  # seq continues
    # idempotent: a second start, and even a restored events.json, never duplicate or re-import
    again = EventStore(tmp_path)
    (tmp_path / "events.json").write_text(json.dumps(legacy_rows()))
    again.load()
    assert again.count() == 4 and not (tmp_path / "events.json").exists()
    assert len(list(tmp_path.glob("events.json.migrated*"))) == 2              # earlier backup not overwritten


def test_corrupt_legacy_file_does_not_crash_startup(tmp_path: Path) -> None:
    (tmp_path / "events.json").write_text("{not json")
    store = EventStore(tmp_path)
    store.load()
    assert (tmp_path / "events.json.corrupt").is_file() and store.count() == 0
    assert store.process(cand(), "s", "a", None)["id"] == "EVT-000001"
    (tmp_path / "events.json").write_text('{"a": 1}')                          # valid JSON, wrong shape
    store.load()
    assert store.count() == 1


def test_unreadable_database_is_set_aside(tmp_path: Path) -> None:
    (tmp_path / "events.db").write_bytes(b"this is not a sqlite file" * 50)
    store = EventStore(tmp_path)
    assert store.process(cand(), "s", "a", None)["id"] == "EVT-000001"
    assert list(tmp_path.glob("events.db.corrupt*"))


def test_ids_never_repeat_after_retention_empties_the_table(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    for i in range(3):
        store.process(cand(key=f"k{i}", ts=utc(2020, 1, 1) + i), "s", "a", None)
    assert store.remove_older_than(time.time()) == 3 and store.count() == 0
    store.close()
    reopened = EventStore(tmp_path)
    assert reopened.process(cand(key="again"), "s", "a", None)["id"] == "EVT-000004"


def test_schema_is_what_the_brief_says(tmp_path: Path) -> None:
    EventStore(tmp_path)
    db = sqlite3.connect(tmp_path / "events.db")
    cols = [r[1] for r in db.execute("PRAGMA table_info(events)")]
    assert cols == ["seq", "id", "ts", "camera_id", "algorithm_id", "type", "severity", "status", "key", "data"]
    assert {r[1] for r in db.execute("PRAGMA index_list(events)")} >= {"ix_events_ts", "ix_events_camera_ts", "ix_events_type_ts", "ix_events_key"}
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


# ---------------------------------------------------------------- threads, paging, lifecycle
def test_four_threads_create_and_query_concurrently(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    seen, errors = [], []
    store.on_created = lambda e: seen.append(e["id"])

    def worker(n: int) -> None:
        try:
            for i in range(50):
                store.process(cand(key=f"t{n}-{i}", camera_id=f"cam-{n}"), "s", "a", frame() if i % 10 == 0 else None)
                store.query(limit=5)
                store.stats()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and store.count() == 200 and len(set(seen)) == 200
    got = [e["id"] for e in store.iter_events()]
    assert got == [f"EVT-{i:06d}" for i in range(1, 201)]                      # unique, contiguous, oldest first
    assert store.stats()["total"] == 200 and sum(store.stats()["by_camera"].values()) == 200


def test_cursor_paging_is_stable_while_events_arrive(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    bulk_insert(store, [make_event(i, utc(2026, 1, 1) + i) for i in range(1, 131)])
    p1 = store.query(limit=50)
    store.process(cand(key="late"), "s", "a", None)                           # arrives between page loads
    p2 = store.query(limit=50, cursor=p1["next_cursor"])
    p3 = store.query(limit=50, cursor=p2["next_cursor"])
    assert p3["next_cursor"] is None and len(p1["items"]) == len(p2["items"]) == 50 and len(p3["items"]) == 30
    got = ids(p1) + ids(p2) + ids(p3)
    assert len(set(got)) == 130 and got == [f"EVT-{i:06d}" for i in range(130, 0, -1)]
    assert store.query(limit=3, cursor="EVT-999999")["items"][0]["id"] == "EVT-000131"    # unknown cursor id → keyset still defined
    assert len(store.query(limit=3, cursor="garbage")["items"]) == 3                  # malformed cursor → first page


def test_end_and_update_by_key(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    updated = []
    store.on_updated = updated.append
    a = store.process(cand(key="stay"), "s", "a", None)
    b = store.process(cand(key="stay"), "s", "a", None)
    c = store.process(cand(key="other"), "s", "a", None)
    last = store.process(cand(kind="updated", key="other", extra={"count": 4}), "s", "a", None)
    assert last["payload"]["count"] == 4 and store.get(c["id"])["payload"]["ongoing"] is True
    store.process(cand(kind="updated", key="other", final=True, extra={"count": 9}), "s", "a", None)
    assert store.get(c["id"])["payload"]["ongoing"] is False and store.get(c["id"])["payload"]["count"] == 9
    updated.clear()
    store.process(cand(kind="ended", key="stay", dwell_s=12.0, ended_at=time.time()), "s", "a", None)
    assert [u["id"] for u in updated] == [a["id"], b["id"]]
    assert store.process(cand(kind="ended", key="stay"), "s", "a", None) is None   # already closed: nothing to do
    assert store.process(cand(kind="ended", key="nope"), "s", "a", None) is None
    assert store.get(a["id"])["payload"]["total_dwell_s"] == 12.0


def test_patch_updates_filter_columns(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    e = store.process(cand(), "s", "a", None)
    assert store.patch("EVT-999999", "resolved", None) is None
    with pytest.raises(ValueError):
        store.patch(e["id"], "bogus", None)
    store.patch(e["id"], "resolved", "done")
    assert ids(store.query(statuses=["resolved"])) == [e["id"]] and store.query(statuses=["new"])["items"] == []
    assert store.stats()["by_status"] == {"resolved": 1}


def test_filters_q_types_and_bounds(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    base = utc(2026, 5, 1)
    bulk_insert(store, [make_event(1, base, "cam-a", "ppe", "low"), make_event(2, base + 10, "cam-b", "intrusion", "high"),
                        make_event(3, base + 20, "cam-a", "intrusion", "critical")])
    assert ids(store.query(types=["intrusion"])) == ["EVT-000003", "EVT-000002"]
    assert ids(store.query(camera_ids=["cam-a"], types=["intrusion"])) == ["EVT-000003"]
    assert ids(store.query(q="PPE")) == ["EVT-000001"]                         # case-insensitive substring of the event JSON
    assert ids(store.query(since=iso(base + 10), before=iso(base + 20))) == ["EVT-000002"]      # `before` is exclusive
    assert ids(store.query(since=iso(base + 10), until=iso(base + 20))) == ["EVT-000003", "EVT-000002"]
    assert store.count({"camera_ids": ["cam-a"]}) == 2 and store.count() == 3


# ---------------------------------------------------------------- retention
def test_retention_batches_and_removes_files(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    clips = tmp_path / "evidence" / "clips"
    clips.mkdir(parents=True)
    now = time.time()
    store.process(cand(key="old", ts=now - 200 * 86400), "s", "a", frame())
    for i in range(20):
        store.process(cand(key=f"o{i}", ts=now - (190 + i) * 86400), "s", "a", frame())
        (clips / f"EVT-{i + 2:06d}.mp4").write_bytes(b"x")
    keep = store.process(cand(key="new", ts=now - 86400), "s", "a", frame())
    assert store.remove_older_than(now - 183 * 86400, clips, batch=7) == 21
    assert [e["id"] for e in store.iter_events()] == [keep["id"]]
    assert sorted(p.name for p in (tmp_path / "events").iterdir()) == [f"{keep['id']}.jpg"] and not list(clips.iterdir())


def test_evidence_retention_default_is_183_days(tmp_path: Path, monkeypatch) -> None:
    from app.evidence import DEFAULTS, LIMITS, settings_of
    from tests.test_evidence import make_app
    monkeypatch.setenv("VMS_DATA_DIR", str(tmp_path))
    assert DEFAULTS["events_days"] == 183 and settings_of(None)["events_days"] == 183 and LIMITS["events_days"] == (1, 3650)
    assert settings_of({"events_days": 30})["events_days"] == 30               # a saved value is NOT rewritten
    import asyncio

    async def run() -> None:
        app, store, svc = make_app(tmp_path, recording=False)
        app.state.metrics.settings.data["evidence"] = {"clips_days": 400}          # events_days left at its default
        now = time.time()
        gone = store.process(cand(ts=now - 184 * 86400, key="g", camera_id="CAM-001"), "s", "a", frame())
        kept = store.process(cand(ts=now - 182 * 86400, key="k", camera_id="CAM-001"), "s", "a", frame())
        svc.clips_dir.mkdir(parents=True, exist_ok=True)
        for e in (gone, kept):
            (svc.clips_dir / f"{e['id']}.mp4").write_bytes(b"x")
        r = svc.retention(now)
        assert r["events_removed"] == 1
        assert store.get(gone["id"]) is None and store.get(kept["id"]) is not None
        assert not (tmp_path / "events" / f"{gone['id']}.jpg").exists() and not (svc.clips_dir / f"{gone['id']}.mp4").exists()
        assert (tmp_path / "events" / f"{kept['id']}.jpg").exists() and (svc.clips_dir / f"{kept['id']}.mp4").exists()
        await svc.client.aclose()
    asyncio.run(run())


# ---------------------------------------------------------------- `visible` predicate (department routing)
def test_visible_applies_before_paging_counting_stats_and_export(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    bulk_insert(store, [make_event(i, utc(2026, 2, 1) + i, type_="ppe" if i % 3 == 0 else "intrusion") for i in range(1, 91)])
    calls = []

    def only_ppe(e: dict) -> bool:
        calls.append(e["id"])
        return e["type"] == "ppe"

    p1 = store.query(limit=10, visible=only_ppe)                              # pages are filled with VISIBLE items only
    assert len(p1["items"]) == 10 and all(e["type"] == "ppe" for e in p1["items"]) and p1["next_cursor"] == p1["items"][-1]["id"]
    p2 = store.query(limit=25, cursor=p1["next_cursor"], visible=only_ppe)
    assert len(p2["items"]) == 20 and p2["next_cursor"] is None
    assert store.count({}, visible=only_ppe) == 30 and store.count({}, visible=only_ppe, stop_at=5) == 5
    assert store.stats(86400 * 3650, visible=only_ppe)["total"] == 30 and store.stats(86400 * 3650)["total"] == 90
    assert len(list(store.iter_events({}, only_ppe))) == 30
    rows = store.export_csv(visible=only_ppe).splitlines()
    assert len(rows) == 31 and all(",ppe," in r for r in rows[1:])


def test_visible_attributes_are_only_an_optimisation(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    bulk_insert(store, [make_event(1, utc(2026, 2, 1), type_="ppe", severity="low"), make_event(2, utc(2026, 2, 1) + 1, type_="ppe", severity="high"),
                        make_event(3, utc(2026, 2, 1) + 2, type_="fire", severity="critical")])
    calls: list[str] = []

    def vis(e: dict) -> bool:
        calls.append(e["id"])
        return e["id"] != "EVT-000002"                                          # the predicate has the last word

    vis.types, vis.min_severity = frozenset({"ppe", "fire"}), "medium"          # type: ignore[attr-defined]
    assert ids(store.query(visible=vis)) == ["EVT-000003"]
    assert calls == ["EVT-000003", "EVT-000002"] and "EVT-000001" not in calls   # low severity never reached the predicate
    vis.types = frozenset()                                                     # type: ignore[attr-defined]
    assert store.query(visible=vis)["items"] == []                              # empty allow-list → nothing
