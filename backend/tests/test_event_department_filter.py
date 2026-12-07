"""`department=<id>` report filter (admin only) on /events, /events/timeline and the export endpoints."""
from __future__ import annotations

import csv
import io
import time
import zipfile

import pytest

from app.security.routing import Visibility, narrow
from tests.test_security import fast_hashes, login, secured, setup_admin  # noqa: F401  (fixtures)

PW = "long enough 1"
CASES = [("a", "ppe_missing", "high"), ("b", "ppe_missing", "low"), ("c", "animal_detected", "low"), ("d", "fire_detected", "critical"),
         ("e", "talking", "medium")]
ENDPOINTS = ["/api/v1/events", "/api/v1/events/timeline", "/api/v1/events/export.csv", "/api/v1/events/export.zip", "/api/v1/events/export/preview"]


@pytest.fixture()
def world(secured, tmp_path):
    from app.events import EventStore
    app, client = secured
    app.state.events = EventStore(tmp_path / "ev")                                 # isolated from events other tests created
    setup_admin(client)
    client.post("/api/v1/departments", json={"name": "Dept A", "event_types": ["ppe_missing", "fire_detected"], "severity_floor": "high"})
    client.post("/api/v1/users", json={"username": "op1", "name": "op1", "role": "operator", "password": PW, "department": "dept-a"})
    ids = {}
    for key, type_, sev in CASES:
        e = app.state.events.process({"kind": "created", "type": type_, "severity": sev, "key": key, "camera_id": "CAM-1", "track_id": 1,
                                      "bbox": [0.1, 0.1, 0.2, 0.2], "confidence": 0.9, "ts": time.time()}, "ses_1", "test", None)
        ids[key] = e["id"]
    return app, client, ids


def test_admin_filter_narrows_every_endpoint(world):
    _, client, ids = world
    got = client.get("/api/v1/events?department=dept-a").json()["items"]
    assert {e["id"] for e in got} == {ids["a"], ids["d"]}                         # type in list AND severity >= high
    assert len(client.get("/api/v1/events").json()["items"]) == 5                 # without it: everything
    tl = client.get("/api/v1/events/timeline?department=dept-a").json()
    assert tl["total"] == 2 and client.get("/api/v1/events/timeline").json()["total"] == 5
    rows = list(csv.DictReader(io.StringIO(client.get("/api/v1/events/export.csv?department=dept-a").content.decode("utf-8-sig"))))
    assert {r["id"] for r in rows} == {ids["a"], ids["d"]}
    z = zipfile.ZipFile(io.BytesIO(client.get("/api/v1/events/export.zip?department=dept-a&month=" + time.strftime("%Y-%m")).content))
    assert {r["id"] for r in csv.DictReader(io.StringIO(z.read("events.csv").decode("utf-8-sig")))} == {ids["a"], ids["d"]}
    month = time.strftime("%Y-%m")
    assert client.get(f"/api/v1/events/export/preview?department=dept-a&month={month}").json()["count"] == 2
    assert client.get(f"/api/v1/events/export/preview?month={month}").json()["count"] == 5


def test_other_filters_combine_with_and(world):
    _, client, ids = world
    got = client.get("/api/v1/events?department=dept-a&severity=critical").json()["items"]
    assert [e["id"] for e in got] == [ids["d"]]
    assert client.get("/api/v1/events?department=dept-a&type=talking").json()["items"] == []


@pytest.mark.parametrize("path", ENDPOINTS)
def test_unknown_department_is_422(world, path):
    _, client, _ = world
    r = client.get(path + "?department=nope&month=" + time.strftime("%Y-%m"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("path", ENDPOINTS)
def test_non_admin_gets_403_not_ignored(world, path):
    _, client, _ = world
    login(client, "op1", PW)
    assert client.get(path + "?month=" + time.strftime("%Y-%m")).status_code == 200
    r = client.get(path + "?department=dept-a&month=" + time.strftime("%Y-%m"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"


def test_export_audit_records_the_department(world):
    _, client, _ = world
    client.get("/api/v1/events/export.csv?department=dept-a")
    row = client.get("/api/v1/audit", params={"action": "event.export"}).json()["items"][0]
    assert row["details"]["filters"]["department"] == "dept-a"


def test_narrow_is_a_logical_and():
    dept = {"event_types": ["ppe_missing", "fire_detected"], "severity_floor": "high"}
    own = Visibility(frozenset({"ppe_missing", "talking"}), "critical")
    both = narrow(own, dept)
    assert both.types == {"ppe_missing"} and both.min_severity == "critical"
    assert not both({"type": "ppe_missing", "severity": "high"}) and both({"type": "ppe_missing", "severity": "critical"})
    custom = narrow(lambda e: e.get("camera_id") == "cam-a", dept)                 # a plain callable keeps working
    assert custom({"type": "fire_detected", "severity": "high", "camera_id": "cam-a"})
    assert not custom({"type": "fire_detected", "severity": "high", "camera_id": "cam-b"})
    assert not custom({"type": "talking", "severity": "critical", "camera_id": "cam-a"})
    assert narrow(None, dept)({"type": "ppe_missing", "severity": "critical"})
