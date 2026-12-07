"""Event export by local date / month: range bounds (DST, month ends), ZIP + CSV contents, preview, role, audit, `visible`."""
from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app import event_export
from app.event_export import ExportError, parse_range
from app.events import EventStore, iso, site_zone
from tests.test_events_db import bulk_insert, make_event, utc
from tests.test_security import fast_hashes, login, secured, setup_admin  # noqa: F401 — fixtures

JPEG = b"\xff\xd8\xff\xe0tiny-jpeg\xff\xd9"
BERLIN = "Europe/Berlin"


def rng(first: str | None, last: str | None, month: str | None = None, tz: str = BERLIN):
    zone, name = site_zone(tz)
    return parse_range(zone, name, first, last, month)


def z(r) -> tuple[str, str]:
    return r.since, r.before


# ---------------------------------------------------------------- bounds
def test_bounds_dst_and_month_ends_in_berlin() -> None:
    assert z(rng("2026-03-28", "2026-03-28")) == ("2026-03-27T23:00:00.000Z", "2026-03-28T23:00:00.000Z")
    assert z(rng("2026-03-29", "2026-03-29")) == ("2026-03-28T23:00:00.000Z", "2026-03-29T22:00:00.000Z")          # 23 h day (spring forward)
    assert z(rng("2026-10-25", "2026-10-25")) == ("2026-10-24T22:00:00.000Z", "2026-10-25T23:00:00.000Z")          # 25 h day (fall back)
    mar = rng(None, None, "2026-03")
    assert z(mar) == ("2026-02-28T23:00:00.000Z", "2026-03-31T22:00:00.000Z") and (mar.first, mar.last) == (date(2026, 3, 1), date(2026, 3, 31))
    assert z(rng(None, None, "2026-12")) == ("2026-11-30T23:00:00.000Z", "2026-12-31T23:00:00.000Z")
    assert z(rng(None, None, "2028-02"))[1] == "2028-02-29T23:00:00.000Z"                                         # leap year
    assert rng("2026-03-29", "2026-03-29").filename == "events_2026-03-29_2026-03-29.zip"
    assert z(rng("2026-01-01", "2026-01-01", tz="Asia/Kolkata")) == ("2025-12-31T18:30:00.000Z", "2026-01-01T18:30:00.000Z")


@pytest.mark.parametrize("args", [("2026-13-01", "2026-13-02", None), ("2026-02-30", "2026-03-01", None), ("2026-03-02", "2026-03-01", None),
                                  ("2026-03-01", None, None), (None, None, None), ("2026-03-01", "2026-03-02", "2026-03"),
                                  (None, None, "2026-3"), (None, None, "2026-13"), ("not-a-date", "2026-03-01", None)])
def test_bad_ranges_are_rejected(args) -> None:
    with pytest.raises(ExportError):
        rng(*args)


# ---------------------------------------------------------------- fixtures
@pytest.fixture()
def env(secured, tmp_path: Path):
    app, client = secured
    setup_admin(client)
    store: EventStore = app.state.events
    store.__init__(tmp_path)                                     # isolated store (same trick as tests/test_events.py)
    store.zone_name = lambda: BERLIN
    yield app, client, store, tmp_path
    store.close()


def seed(store: EventStore, specs: list[tuple[int, float, dict]], images: bool = True) -> None:
    bulk_insert(store, [make_event(i, ts, tz=BERLIN, **kw) for i, ts, kw in specs])
    if images:
        store.snap_dir.mkdir(parents=True, exist_ok=True)
        for i, _, _ in specs:
            (store.snap_dir / f"EVT-{i:06d}.jpg").write_bytes(JPEG)


def zip_of(resp) -> zipfile.ZipFile:
    assert resp.status_code == 200, resp.text
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert zf.testzip() is None
    return zf


def rows_of(zf: zipfile.ZipFile) -> list[dict]:
    raw = zf.read("events.csv")
    assert raw.startswith(b"\xef\xbb\xbf")                       # UTF-8 BOM for Excel
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))


# ---------------------------------------------------------------- API: range semantics
def test_api_range_includes_local_midnight_and_excludes_the_next(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 3, 28, 22, 59, 59), {}),         # 23:59:59 CET on the 28th  → out
                 (2, utc(2026, 3, 28, 23, 0, 0), {}),           # 00:00:00 CET on the 29th   → in
                 (3, utc(2026, 3, 29, 21, 59, 59), {}),         # 23:59:59 CEST on the 29th  → in
                 (4, utc(2026, 3, 29, 22, 0, 0), {})])          # 00:00:00 CEST on the 30th  → out
    zf = zip_of(client.get("/api/v1/events/export.zip?from=2026-03-29&to=2026-03-29"))
    assert sorted(r["id"] for r in rows_of(zf)) == ["EVT-000002", "EVT-000003"]
    both = zip_of(client.get("/api/v1/events/export.zip?month=2026-03"))
    assert len(rows_of(both)) == 4
    only_28 = zip_of(client.get("/api/v1/events/export.zip?from=2026-03-28&to=2026-03-28"))
    assert [r["id"] for r in rows_of(only_28)] == ["EVT-000001"]
    r = client.get("/api/v1/events/export.zip?from=2026-03-28&to=2026-03-30")
    assert r.headers["content-type"] == "application/zip" and 'filename="events_2026-03-28_2026-03-30.zip"' in r.headers["content-disposition"]


def test_api_month_end_and_year_boundary(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 11, 30, 22, 59, 59), {}), (2, utc(2026, 11, 30, 23, 0, 0), {}), (3, utc(2026, 12, 31, 22, 59, 59), {}),
                 (4, utc(2026, 12, 31, 23, 0, 0), {})])
    assert sorted(r["id"] for r in rows_of(zip_of(client.get("/api/v1/events/export.zip?month=2026-12")))) == ["EVT-000002", "EVT-000003"]


@pytest.mark.parametrize("qs", ["from=2026-02-30&to=2026-03-01", "from=2026-03-02&to=2026-03-01", "month=2026-03&from=2026-03-01&to=2026-03-02",
                                "from=2026-03-01", "", "month=2026-3", "from=x&to=y"])
def test_api_validation_errors_are_422_envelopes(env, qs: str) -> None:
    _, client, _, _ = env
    for path in ("export.zip", "export/preview"):
        r = client.get(f"/api/v1/events/{path}?{qs}")
        assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR" and r.json()["error"]["message"], (path, qs)


def test_export_csv_dates_and_backward_compatible_iso(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 3, 28, 22, 0, 0), {}), (2, utc(2026, 3, 29, 12, 0, 0), {})], images=False)
    local = client.get("/api/v1/events/export.csv?from=2026-03-29&to=2026-03-29")
    assert local.status_code == 200 and local.headers["content-type"].startswith("text/csv")
    assert [r["id"] for r in csv.DictReader(io.StringIO(local.text))] == ["EVT-000002"]
    iso_mode = client.get(f"/api/v1/events/export.csv?from={iso(utc(2026, 3, 28, 0, 0, 0))}&to={iso(utc(2026, 3, 28, 23, 0, 0))}")
    assert [r["id"] for r in csv.DictReader(io.StringIO(iso_mode.text))] == ["EVT-000001"]        # ISO instants, inclusive `to`
    assert [r["id"] for r in csv.DictReader(io.StringIO(client.get("/api/v1/events/export.csv").text))] == ["EVT-000002", "EVT-000001"]
    assert client.get("/api/v1/events/export.csv?from=2026-03-29").status_code == 422             # date mode needs both ends


# ---------------------------------------------------------------- ZIP contents
def test_zip_contents_csv_matches_images_and_clips_only_when_asked(env, monkeypatch) -> None:
    app, client, store, _ = env
    base = utc(2026, 5, 10, 8, 0, 0)
    seed(store, [(i, base + i * 60, {"camera": "cam-a" if i % 2 else "cam-b"}) for i in range(1, 7)])
    (store.snap_dir / "EVT-000002.jpg").unlink()                 # one event has no snapshot
    clips = app.state.evidence.clips_dir
    clips.mkdir(parents=True, exist_ok=True)
    for i in (1, 3):
        (clips / f"EVT-{i:06d}.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42-clip-%d" % i)
    store.patch("EVT-000001", None, '=HYPERLINK("http://evil")')
    store.patch("EVT-000003", "acknowledged", "-2+3 @sum")
    monkeypatch.setitem(app.state.cameras.cameras, "cam-a", type("C", (), {"name": "\tGate 1"})())      # leading tab → guarded too

    plain = zip_of(client.get("/api/v1/events/export.zip?month=2026-05"))
    names = plain.namelist()
    assert sorted(names) == sorted(["events.csv"] + [f"images/EVT-{i:06d}.jpg" for i in (1, 3, 4, 5, 6)])
    assert all(i.compress_type == zipfile.ZIP_STORED for i in plain.infolist() if i.filename.startswith("images/"))
    assert plain.getinfo("events.csv").compress_type == zipfile.ZIP_DEFLATED
    rows = rows_of(plain)
    assert len(rows) == 6 and {r["image"] for r in rows if r["image"]} == {n for n in names if n.startswith("images/")}
    assert all(r["image"] == "" for r in rows if r["id"] == "EVT-000002") and all(r["clip"] == "" for r in rows)
    assert plain.read("images/EVT-000001.jpg") == JPEG
    head = list(rows[0])
    assert head[:15] == ["id", "ts", "local_date", "local_time", "tz", "camera_id", "algorithm_id", "type", "severity", "status", "track_id",
                         "zone_id", "confidence", "dwell_s", "note"]
    assert head[15:] == ["camera_name", "zone_name", "department", "utc_offset", "acknowledged_at", "image", "clip"]
    by = {r["id"]: r for r in rows}
    assert by["EVT-000001"]["note"] == "'=HYPERLINK(\"http://evil\")" and by["EVT-000003"]["note"] == "'-2+3 @sum"       # injection guard
    assert by["EVT-000001"]["camera_name"] == "'\tGate 1" and by["EVT-000002"]["camera_name"] == ""
    assert by["EVT-000001"]["zone_name"] == "Boiler" and by["EVT-000001"]["utc_offset"] == "+02:00" and by["EVT-000003"]["acknowledged_at"]
    assert by["EVT-000001"]["local_date"] == "2026-05-10"

    with_clips = zip_of(client.get("/api/v1/events/export.zip?month=2026-05&include_clips=true"))
    assert sorted(n for n in with_clips.namelist() if n.startswith("clips/")) == ["clips/EVT-000001.mp4", "clips/EVT-000003.mp4"]
    assert with_clips.read("clips/EVT-000003.mp4").endswith(b"clip-3")
    got = {r["id"]: r["clip"] for r in rows_of(with_clips) if r["clip"]}
    assert got == {"EVT-000001": "clips/EVT-000001.mp4", "EVT-000003": "clips/EVT-000003.mp4"}


def test_zip_filters_and_empty_range(env) -> None:
    _, client, store, _ = env
    base = utc(2026, 5, 10, 8, 0, 0)
    seed(store, [(1, base, {"camera": "cam-a", "type_": "ppe", "severity": "low"}), (2, base + 1, {"camera": "cam-b", "type_": "ppe", "severity": "high"}),
                 (3, base + 2, {"camera": "cam-a", "type_": "fire", "severity": "critical"})])
    q = "/api/v1/events/export.zip?month=2026-05"
    assert [r["id"] for r in rows_of(zip_of(client.get(q + "&camera_id=cam-a&type=fire")))] == ["EVT-000003"]
    assert {r["id"] for r in rows_of(zip_of(client.get(q + "&severity=low&severity=high")))} == {"EVT-000001", "EVT-000002"}
    assert {r["id"] for r in rows_of(zip_of(client.get(q + "&type=ppe&type=fire&camera_id=cam-b")))} == {"EVT-000002"}
    assert [r["id"] for r in rows_of(zip_of(client.get(q + "&status=resolved")))] == []
    empty = zip_of(client.get("/api/v1/events/export.zip?month=2025-01"))
    assert empty.namelist() == ["events.csv"] and rows_of(empty) == []


def test_export_cap_is_a_clear_422(env, monkeypatch) -> None:
    _, client, store, _ = env
    seed(store, [(i, utc(2026, 5, 10) + i, {}) for i in range(1, 6)], images=False)
    monkeypatch.setattr(event_export, "EXPORT_MAX_EVENTS", 4)
    for path in ("export.zip?month=2026-05", "export.csv?month=2026-05"):
        r = client.get(f"/api/v1/events/{path}")
        assert r.status_code == 422 and "narrow" in r.json()["error"]["message"].lower() and r.json()["error"]["details"]["limit"] == 4
    assert client.get("/api/v1/events/export/preview?month=2026-05").json()["too_large"] is True
    assert client.get("/api/v1/events/export.zip?month=2026-05&camera_id=cam-a").status_code == 422
    assert client.get("/api/v1/events/export.zip?from=2026-05-10&to=2026-05-10&type=nothing").status_code == 200


# ---------------------------------------------------------------- preview
def test_preview_numbers(env) -> None:
    app, client, store, _ = env
    base = utc(2026, 5, 10, 8, 0, 0)
    seed(store, [(i, base + i, {}) for i in range(1, 5)] + [(5, utc(2026, 6, 20), {})])
    (store.snap_dir / "EVT-000004.jpg").unlink()
    clips = app.state.evidence.clips_dir
    clips.mkdir(parents=True, exist_ok=True)
    (clips / "EVT-000001.mp4").write_bytes(b"x" * 1000)
    (clips / "EVT-000002.mp4").write_bytes(b"x" * 500)
    p = client.get("/api/v1/events/export/preview?month=2026-05").json()
    assert (p["count"], p["images"], p["image_bytes"], p["clips"], p["clip_bytes"]) == (4, 3, 3 * len(JPEG), 2, 1500)
    assert p["tz"] == BERLIN and p["from_utc"] == "2026-04-30T22:00:00.000Z" and p["to_utc"] == "2026-05-31T22:00:00.000Z"
    assert p["estimated_bytes"] == 4 * event_export.CSV_EST_BYTES + 3 * len(JPEG)
    with_clips = client.get("/api/v1/events/export/preview?month=2026-05&include_clips=true").json()
    assert with_clips["estimated_bytes"] == p["estimated_bytes"] + 1500
    assert client.get("/api/v1/events/export/preview?from=2026-06-20&to=2026-06-20").json()["count"] == 1
    assert client.get("/api/v1/events/export/preview?month=2026-05&camera_id=zzz").json()["count"] == 0


# ---------------------------------------------------------------- role + audit
def test_viewer_is_forbidden_operator_allowed(env) -> None:
    app, client, store, _ = env
    seed(store, [(1, utc(2026, 5, 10), {})])
    for u, role in (("vera", "viewer"), ("otto", "operator")):
        assert client.post("/api/v1/users", json={"username": u, "role": role, "password": "long enough 1"}).status_code == 201
    urls = ["/api/v1/events/export.zip?month=2026-05", "/api/v1/events/export/preview?month=2026-05", "/api/v1/events/export.csv?month=2026-05"]
    assert login(client, "vera", "long enough 1").status_code == 200
    for u in urls:
        r = client.get(u)
        assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN", u
    assert client.get("/api/v1/events").status_code == 200                      # viewers still read events
    assert not app.state.audit.list(action="event.export")                      # a refused export is not an export
    assert login(client, "otto", "long enough 1").status_code == 200
    for u in urls:
        assert client.get(u).status_code == 200, u


def test_every_export_is_audited(env) -> None:
    app, client, store, _ = env
    seed(store, [(1, utc(2026, 5, 10), {"camera": "cam-a"}), (2, utc(2026, 5, 11), {"camera": "cam-b"})])
    assert client.get("/api/v1/events/export.zip?from=2026-05-10&to=2026-05-12&include_clips=true&camera_id=cam-a").status_code == 200
    assert client.get("/api/v1/events/export.csv?month=2026-05").status_code == 200
    zip_e, csv_e = sorted(app.state.audit.list(action="event.export"), key=lambda r: r["details"]["format"], reverse=True)
    assert zip_e["actor"] == "admin" and zip_e["role"] == "admin" and zip_e["ip"] and zip_e["outcome"] == "ok"
    assert zip_e["details"] == {"format": "zip", "from": "2026-05-10", "to": "2026-05-12", "month": None, "include_clips": True, "count": 1,
                                "filters": {"camera_ids": ["cam-a"]}}
    assert csv_e["details"]["format"] == "csv" and csv_e["details"]["month"] == "2026-05" and csv_e["details"]["count"] == 2


# ---------------------------------------------------------------- department hooks (fakes on app.state)
def test_visible_hook_hides_everywhere_and_department_column(env, monkeypatch) -> None:
    app, client, store, _ = env
    base = utc(2026, 5, 10, 8, 0, 0)
    seed(store, [(1, base, {"type_": "ppe"}), (2, base + 1, {"type_": "fire"}), (3, base + 2, {"type_": "ppe"})])
    clips = app.state.evidence.clips_dir
    clips.mkdir(parents=True, exist_ok=True)
    (clips / "EVT-000002.mp4").write_bytes(b"x" * 10)
    seen_requests = []

    def hook(request):
        seen_requests.append(request.url.path)
        return lambda e: e["type"] == "ppe"                     # the caller's departments only receive PPE

    monkeypatch.setattr(app.state, "event_visibility", hook, raising=False)
    monkeypatch.setattr(app.state, "event_departments", lambda e: ["Safety manager", "Plant head"] if e["type"] == "ppe" else [], raising=False)
    api = "/api/v1/events"
    assert [e["id"] for e in client.get(api).json()["items"]] == ["EVT-000003", "EVT-000001"]
    assert client.get(f"{api}/stats?range=3650d").json()["total"] == 2
    for path in ("EVT-000002", "EVT-000002/snapshot", "EVT-000002/clip"):
        r = client.get(f"{api}/{path}")
        assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND", path
    assert client.patch(f"{api}/EVT-000002", json={"status": "resolved"}).status_code == 404
    assert store.get("EVT-000002")["status"] == "new"                           # and it was NOT changed
    assert client.get(f"{api}/EVT-000001").status_code == 200 and client.get(f"{api}/EVT-000001/snapshot").status_code == 200
    assert client.patch(f"{api}/EVT-000001", json={"status": "resolved"}).status_code == 200
    zf = zip_of(client.get(f"{api}/export.zip?month=2026-05&include_clips=true"))
    assert sorted(r["id"] for r in rows_of(zf)) == ["EVT-000001", "EVT-000003"] and "images/EVT-000002.jpg" not in zf.namelist()
    assert not any(n.startswith("clips/") for n in zf.namelist())
    assert {r["department"] for r in rows_of(zf)} == {"Safety manager; Plant head"}
    pv = client.get(f"{api}/export/preview?month=2026-05").json()
    assert pv["count"] == 2 and pv["images"] == 2 and pv["clips"] == 0
    csv_rows = list(csv.DictReader(io.StringIO(client.get(f"{api}/export.csv?month=2026-05").text)))
    assert sorted(r["id"] for r in csv_rows) == ["EVT-000001", "EVT-000003"] and csv_rows[0]["department"] == "Safety manager; Plant head"
    assert seen_requests                                                        # the hook receives the request (caller identity)
    monkeypatch.delattr(app.state, "event_visibility")
    assert client.get(f"{api}/EVT-000002").status_code == 200                   # no hook → everything visible again
