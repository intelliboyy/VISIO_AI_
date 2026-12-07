"""Event engine + events API."""
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.events import EventStore

POLY = [[0.3, 0.4], [0.7, 0.4], [0.7, 0.9], [0.3, 0.9]]


def cand(kind="created", key="CAM-1:7:Z1:100.0", ts=None, **kw):
    return {"kind": kind, "type": "restricted_zone_intrusion", "key": key, "camera_id": "CAM-1", "track_id": 7, "zone_id": "Z1",
            "zone_name": "Boiler", "severity": "high", "confidence": 0.88, "class": "person", "dwell_s": 5.2,
            "bbox": [0.45, 0.3, 0.55, 0.8], "ts": ts or time.time(), "entered_at": 100.0, "ended_at": None, "polygon": POLY, "exclusions": [], **kw}


def frame():
    return np.full((360, 640, 3), 90, np.uint8)


def test_create_saves_snapshot_before_announcing(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    seen = []
    store.on_created = lambda e: seen.append((e["id"], (tmp_path / "events" / f"{e['id']}.jpg").is_file()))
    e = store.process(cand(), "ses_1", "restricted_zone_intrusion", frame())
    assert seen == [(e["id"], True)]                                         # file existed when announced
    assert e["id"] == "EVT-000001" and e["status"] == "new" and e["snapshot_url"] == "/api/v1/events/EVT-000001/snapshot"
    assert e["payload"]["bbox"] == [0.45, 0.3, 0.55, 0.8] and e["payload"]["ongoing"] and e["clip_status"] == "unavailable"
    img = cv2.imread(str(tmp_path / "events" / "EVT-000001.jpg"))
    assert img.shape == (360, 640, 3)
    # the annotation is drawn: red box edge at the bbox's left side, tinted zone inside the polygon
    assert tuple(img[200, int(0.45 * 640)]) != (90, 90, 90)
    assert tuple(img[int(0.85 * 360), int(0.35 * 640)]) != (90, 90, 90)


def test_ended_closes_all_events_of_the_stay(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    updated = []
    store.on_updated = updated.append
    a = store.process(cand(), "s", "a", frame())
    b = store.process(cand(), "s", "a", frame())                             # re-alert, same stay
    other = store.process(cand(key="CAM-1:8:Z1:120.0"), "s", "a", frame())
    store.process(cand(kind="ended", dwell_s=71.0, ended_at=171.0), "s", "a", None)
    assert [u["id"] for u in updated] == [a["id"], b["id"]]
    assert all(not store.get(i)["payload"]["ongoing"] and store.get(i)["payload"]["total_dwell_s"] == 71.0 for i in (a["id"], b["id"]))
    assert store.get(other["id"])["payload"]["ongoing"]


def test_query_filters_cursor_patch_stats_and_persistence(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    for i in range(7):
        store.process(cand(key=f"k{i}", severity="critical" if i % 3 == 0 else "high", camera_id=f"CAM-{i % 2}"), "s", "a", frame())
    page1 = store.query(limit=3)
    assert [e["id"] for e in page1["items"]] == ["EVT-000007", "EVT-000006", "EVT-000005"] and page1["next_cursor"] == "EVT-000005"
    page2 = store.query(limit=3, cursor=page1["next_cursor"])
    assert [e["id"] for e in page2["items"]] == ["EVT-000004", "EVT-000003", "EVT-000002"]
    assert {e["severity"] for e in store.query(severities=["critical"])["items"]} == {"critical"}
    assert {e["camera_id"] for e in store.query(camera_ids=["CAM-1"])["items"]} == {"CAM-1"}
    store.patch("EVT-000001", "acknowledged", "checked on site")
    with pytest.raises(ValueError):
        store.patch("EVT-000001", "bogus", None)
    st = store.stats()
    assert st["total"] == 7 and st["by_severity"] == {"critical": 3, "high": 4} and st["by_status"] == {"acknowledged": 1, "new": 6}
    again = EventStore(tmp_path)
    again.load()
    assert again.get("EVT-000001")["note"] == "checked on site"
    assert again.process(cand(key="new"), "s", "a", None)["id"] == "EVT-000008"   # numbering continues


def test_store_is_no_longer_capped_and_retention_deletes_snapshots(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    for i in range(5):
        store.process(cand(key=f"k{i}", ts=1_700_000_000 + i * 100), "s", "a", frame())
    assert [e["id"] for e in store.query(limit=10)["items"]] == [f"EVT-00000{i}" for i in (5, 4, 3, 2, 1)]
    assert store.remove_older_than(1_700_000_250) == 3                       # EVT-1..3 are older
    assert [e["id"] for e in store.query(limit=10)["items"]] == ["EVT-000005", "EVT-000004"]
    assert not (tmp_path / "events" / "EVT-000001.jpg").exists() and (tmp_path / "events" / "EVT-000005.jpg").exists()


def test_csv_export_neutralises_formulas(tmp_path: Path) -> None:
    store = EventStore(tmp_path)
    store.process(cand(key="x"), "s", "a", None)
    store.patch("EVT-000001", None, "=HYPERLINK(\"http://evil\")")
    assert "'=HYPERLINK" in store.export_csv()


def test_api(tmp_path: Path, monkeypatch) -> None:
    from app.main import app
    with TestClient(app) as client:
        store: EventStore = app.state.events
        store.__init__(tmp_path)                                                # isolated store for the test
        e = store.process(cand(), "ses_1", "restricted_zone_intrusion", frame())
        assert client.get("/api/v1/events").json()["items"][0]["id"] == e["id"]
        assert client.get(f"/api/v1/events/{e['id']}").json()["zone_id"] == "Z1"
        snap = client.get(f"/api/v1/events/{e['id']}/snapshot")
        assert snap.status_code == 200 and snap.headers["content-type"] == "image/jpeg" and snap.content[:2] == b"\xff\xd8"
        assert client.get("/api/v1/events/..%2F..%2Fsettings/snapshot").status_code == 404
        assert client.get("/api/v1/events/EVT-999999").status_code == 404
        r = client.patch(f"/api/v1/events/{e['id']}", json={"status": "resolved", "note": "ok"})
        assert r.status_code == 200 and r.json()["status"] == "resolved" and r.json()["acknowledged_at"]
        assert client.patch(f"/api/v1/events/{e['id']}", json={"status": "nope"}).status_code == 422
        assert client.get("/api/v1/events/stats?range=24h").json()["total"] == 1
        assert client.get("/api/v1/events?severity=critical").json()["items"] == []
        assert "restricted_zone_intrusion" in client.get("/api/v1/events/export.csv").text
