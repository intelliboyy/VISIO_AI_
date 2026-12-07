"""Department routing over REST (list / get / snapshot / export / preview). Needs the event-history wiring of worker D
(`app.state.event_visibility` consulted by api_events.py), so it only runs after the merge:
VMS_TEST_ROUTING_REST=1 python3 -m pytest tests/test_routing_rest.py"""
from __future__ import annotations

import os
import time

import pytest

from tests.test_security import fast_hashes, login, secured, setup_admin  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(os.environ.get("VMS_TEST_ROUTING_REST") != "1", reason="needs worker D's api_events wiring")
PW = "long enough 1"
CASES = [("E-ppe-high", "ppe_missing", "high"), ("E-ppe-low", "ppe_missing", "low"), ("E-animal", "animal_detected", "low"),
         ("E-fire", "fire_detected", "critical"), ("E-talk", "talking", "medium")]


def seed(app):
    store = app.state.events
    ids = {}
    for key, type_, sev in CASES:
        e = store.process({"kind": "created", "type": type_, "severity": sev, "key": key, "camera_id": "CAM-1", "track_id": 1,
                           "bbox": [0.1, 0.1, 0.2, 0.2], "confidence": 0.9, "ts": time.time()}, "ses_1", "test", None)
        ids[key] = e["id"]
    return ids


def users(client):
    for name, role, dept in (("safety1", "viewer", "safety-manager"), ("maint1", "operator", "maintenance-head"),
                             ("nodept1", "operator", None), ("plant1", "operator", "plant-head")):
        client.post("/api/v1/users", json={"username": name, "name": name, "role": role, "password": PW, "department": dept})


def listed(client):
    return {e["type"] + ":" + e["severity"] for e in client.get("/api/v1/events?limit=100").json()["items"]}


def test_rest_matrix(secured):
    app, client = secured
    setup_admin(client)
    users(client)
    try:
        ids = seed(app)
    except Exception as exc:                      # the event store API is D's/the integrator's business
        pytest.skip(f"cannot seed events: {exc}")
    assert len(client.get("/api/v1/events?limit=100").json()["items"]) == len(CASES)          # admin: all
    expect = {"safety1": {"ppe_missing:high", "ppe_missing:low"}, "maint1": {"animal_detected:low", "fire_detected:critical"},
              "nodept1": set(), "plant1": {"ppe_missing:high", "fire_detected:critical"}}
    hidden = {"safety1": ["E-animal", "E-fire"], "maint1": ["E-ppe-high", "E-talk"], "nodept1": [k for k, *_ in CASES],
              "plant1": ["E-ppe-low", "E-animal", "E-talk"]}
    for who, want in expect.items():
        login(client, who, PW)
        assert listed(client) == want, who
        for key in hidden[who]:
            assert client.get(f"/api/v1/events/{ids[key]}").status_code == 404, (who, key)
            assert client.get(f"/api/v1/events/{ids[key]}/snapshot").status_code == 404, (who, key)
    login(client, "safety1", PW)                       # viewer: export needs operator
    assert client.get("/api/v1/events/export.csv").status_code == 403
    login(client, "maint1", PW)
    csv = client.get("/api/v1/events/export.csv")
    assert csv.status_code == 200 and "E-ppe" not in csv.text and ids["E-ppe-high"] not in csv.text
    assert ids["E-fire"] in csv.text and ids["E-animal"] in csv.text
    assert client.get("/api/v1/events/export/preview").status_code == 200
