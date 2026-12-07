"""Local date/time stamps on events: DST edges, backfill, snapshot text, site-timezone API and its role rule."""
import json
from datetime import datetime, timezone
from pathlib import Path

from app.events import EventStore, annotate, local_stamp, site_zone, stamp_text, system_zone
from tests.test_events import cand, frame
from tests.test_security import fast_hashes, login, secured, setup_admin  # noqa: F401 — fixtures


def utc(*a) -> float:
    return datetime(*a, tzinfo=timezone.utc).timestamp()


def stamp(ts: float, name: str) -> dict:
    zone, n = site_zone(name)
    return local_stamp(ts, zone, n)


def test_berlin_spring_forward():
    before = stamp(utc(2026, 3, 29, 0, 59, 59), "Europe/Berlin")
    after = stamp(utc(2026, 3, 29, 1, 0, 0), "Europe/Berlin")
    assert (before["local_time"], before["utc_offset"], before["tz_abbr"]) == ("01:59:59", "+01:00", "CET")
    assert (after["local_time"], after["utc_offset"], after["tz_abbr"]) == ("03:00:00", "+02:00", "CEST")
    assert after["local_date"] == "2026-03-29" and after["tz"] == "Europe/Berlin"


def test_new_york_fall_back_repeats_the_hour():
    first = stamp(utc(2026, 11, 1, 5, 30), "America/New_York")
    second = stamp(utc(2026, 11, 1, 6, 30), "America/New_York")
    assert (first["local_time"], first["utc_offset"], first["tz_abbr"]) == ("01:30:00", "-04:00", "EDT")
    assert (second["local_time"], second["utc_offset"], second["tz_abbr"]) == ("01:30:00", "-05:00", "EST")


def test_kolkata_half_hour_offset_no_dst():
    for month in (1, 7):
        s = stamp(utc(2026, month, 15, 12, 0), "Asia/Kolkata")
        assert (s["local_time"], s["utc_offset"], s["tz_abbr"]) == ("17:30:00", "+05:30", "IST")


def test_zone_resolution_order(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert site_zone("Europe/Berlin")[1] == "Europe/Berlin"            # setting wins
    assert site_zone(None)[1] == "Asia/Tokyo" and system_zone()[1] == "Asia/Tokyo"   # then TZ
    assert site_zone("Not/AZone")[1] == "Asia/Tokyo"                   # bad setting falls through
    monkeypatch.setenv("TZ", "garbage")
    name = site_zone(None)[1]                                          # /etc/localtime or fixed offset
    assert name and (name.startswith("UTC") or "/" in name)


def test_event_created_carries_stamps_and_keeps_utc_ts(tmp_path: Path):
    store = EventStore(tmp_path)
    store.zone_name = lambda: "Asia/Kolkata"
    e = store.process(cand(ts=utc(2026, 11, 16, 8, 33, 22)), "ses_1", "restricted_zone_intrusion", frame())
    assert e["ts"] == "2026-11-16T08:33:22.000Z"
    assert (e["local_date"], e["local_time"], e["tz"], e["tz_abbr"], e["utc_offset"]) == ("2026-11-16", "14:03:22", "Asia/Kolkata", "IST", "+05:30")
    row = store.export_csv().splitlines()
    assert row[0].startswith("id,ts,local_date,local_time,tz,camera_id") and ",2026-11-16,14:03:22,Asia/Kolkata,CAM-1," in row[1]


def test_zone_change_does_not_rewrite_stored_stamps(tmp_path: Path):
    store = EventStore(tmp_path)
    zone = ["Asia/Kolkata"]
    store.zone_name = lambda: zone[0]
    a = store.process(cand(key="a", ts=utc(2026, 1, 1, 0, 0)), "s", "x", None)
    zone[0] = "Europe/Berlin"
    store._zone_cache = None
    b = store.process(cand(key="b", ts=utc(2026, 1, 1, 0, 0)), "s", "x", None)
    assert a["tz"] == "Asia/Kolkata" and a["local_time"] == "05:30:00" and b["tz"] == "Europe/Berlin" and b["local_time"] == "01:00:00"


def test_load_backfills_old_events_only(tmp_path: Path):
    old = {"id": "EVT-000001", "ts": "2026-03-29T01:00:00.000Z", "camera_id": "CAM-1", "payload": {}, "key": None}
    keep = {**old, "id": "EVT-000002", "local_date": "1999-01-01", "local_time": "00:00:00", "tz": "Etc/UTC", "tz_abbr": "UTC", "utc_offset": "+00:00"}
    (tmp_path / "events.json").write_text(json.dumps([old, keep]))
    store = EventStore(tmp_path)
    store.zone_name = lambda: "Europe/Berlin"
    store.load()
    e1, e2 = store.get("EVT-000001"), store.get("EVT-000002")
    assert (e1["local_date"], e1["local_time"], e1["tz"], e1["utc_offset"]) == ("2026-03-29", "03:00:00", "Europe/Berlin", "+02:00")
    assert e2["local_date"] == "1999-01-01"


def test_snapshot_stamp_text_and_annotate_signature():
    zone, _ = site_zone("Asia/Kolkata")
    assert stamp_text(utc(2026, 11, 16, 8, 33, 22), zone) == "2026-11-16 14:03:22 IST"
    assert stamp_text(utc(2026, 3, 29, 1, 0), site_zone("Europe/Berlin")[0]) == "2026-03-29 03:00:00 CEST"
    img = frame()
    c = cand(ts=utc(2026, 11, 16, 8, 33, 22))
    assert annotate(img, c).shape == img.shape and annotate(img, c, zone).shape == img.shape     # old + new signature


def test_csv_injection_guard_kept(tmp_path: Path):
    store = EventStore(tmp_path)
    store.process(cand(), "s", "x", None)
    store.patch("EVT-000001", None, "=cmd()")
    assert "'=cmd()" in store.export_csv()


def test_api_event_fields_and_site_settings(secured):
    app, client = secured
    setup_admin(client)
    r = client.put("/api/v1/settings/site", json={"timezone": "Asia/Kolkata"})
    assert r.status_code == 200 and r.json()["timezone"] == "Asia/Kolkata" and r.json()["source"] == "setting"
    assert r.json()["tz_abbr"] == "IST" and r.json()["utc_offset"] == "+05:30" and r.json()["system_timezone"]
    assert client.get("/api/v1/settings/site").json()["timezone"] == "Asia/Kolkata"
    assert app.state.metrics.settings.load()["site_timezone"] == "Asia/Kolkata"
    app.state.events.process(cand(key="api", ts=utc(2026, 11, 16, 8, 33, 22)), "s", "x", None)     # via the wired zone_name
    item = client.get("/api/v1/events").json()["items"][0]
    assert (item["local_date"], item["local_time"], item["tz"], item["tz_abbr"], item["utc_offset"]) == ("2026-11-16", "14:03:22", "Asia/Kolkata", "IST", "+05:30")
    bad = client.put("/api/v1/settings/site", json={"timezone": "Mars/Olympus"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert client.get("/api/v1/settings/site").json()["timezone"] == "Asia/Kolkata"           # unchanged
    back = client.put("/api/v1/settings/site", json={"timezone": None})
    assert back.status_code == 200 and back.json()["source"] == "system" and back.json()["timezone"] == back.json()["system_timezone"]
    assert app.state.metrics.settings.load()["site_timezone"] is None


def test_site_put_is_admin_only(secured):
    _, client = secured
    setup_admin(client)
    for u, role in (("vera", "viewer"), ("otto", "operator")):
        assert client.post("/api/v1/users", json={"username": u, "role": role, "password": "long enough 1"}).status_code == 201
    for u in ("vera", "otto"):
        assert login(client, u, "long enough 1").status_code == 200
        r = client.put("/api/v1/settings/site", json={"timezone": "Europe/Berlin"})
        assert r.status_code == 403 and r.json()["error"]["details"]["required_role"] == "admin"
        assert client.get("/api/v1/settings/site").status_code == 200


def test_load_survives_bad_ts(tmp_path: Path):
    rows = [{"id": "EVT-000001", "ts": None, "camera_id": "CAM-1", "payload": {}, "key": None},
            {"id": "EVT-000002", "camera_id": "CAM-1", "payload": {}, "key": None},
            {"id": "EVT-000003", "ts": 12345, "camera_id": "CAM-1", "payload": {}, "key": None}]
    (tmp_path / "events.json").write_text(json.dumps(rows))
    store = EventStore(tmp_path)
    store.load()
    ids = [e["id"] for e in store.query(limit=10)["items"]]
    assert len(ids) == 3 and all("local_date" not in store.get(i) for i in ids)
