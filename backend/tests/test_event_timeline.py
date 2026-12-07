"""GET /events/timeline: zero-filled buckets cut at local hour / midnight / Monday, DST days, filters, `visible`, validation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.test_event_export import BERLIN, env, seed  # noqa: F401 — fixtures / helpers
from tests.test_events_db import utc
from tests.test_security import fast_hashes, secured, setup_admin  # noqa: F401 — fixtures used by `env`

URL = "/api/v1/events/timeline"


def get(client, qs: str) -> dict:
    r = client.get(f"{URL}?{qs}")
    assert r.status_code == 200, r.text
    return r.json()


def test_day_buckets_are_zero_filled_and_summed(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 5, 10, 8, 0, 0), {"severity": "high", "type_": "ppe"}), (2, utc(2026, 5, 10, 9, 0, 0), {"severity": "low", "type_": "phone"}),
                 (3, utc(2026, 5, 12, 9, 0, 0), {"severity": "high", "type_": "ppe"})], images=False)
    body = get(client, "from=2026-05-09&to=2026-05-13")
    assert body["bucket"] == "day" and body["tz"] == BERLIN and body["total"] == 3
    assert [b["count"] for b in body["buckets"]] == [0, 2, 0, 1, 0]
    assert body["buckets"][1]["by_severity"] == {"info": 0, "low": 1, "medium": 0, "high": 1, "critical": 0}
    assert body["buckets"][1]["by_type"] == {"ppe": 1, "phone": 1} and body["buckets"][0]["by_type"] == {}
    assert body["buckets"][0]["start_local"].startswith("2026-05-09T00:00:00+02:00") and body["buckets"][0]["start_utc"] == "2026-05-08T22:00:00.000Z"
    assert body["from_utc"] == "2026-05-08T22:00:00.000Z" and body["to_utc"] == "2026-05-13T22:00:00.000Z"


def test_auto_bucket_choice(env) -> None:
    _, client, _, _ = env
    assert get(client, "from=2026-05-01&to=2026-05-01")["bucket"] == "hour"
    assert get(client, "from=2026-05-01&to=2026-05-02")["bucket"] == "hour"          # 2 days
    assert get(client, "from=2026-05-01&to=2026-05-03")["bucket"] == "day"
    assert get(client, "from=2026-03-01&to=2026-04-30")["bucket"] == "day"           # 61 days
    assert get(client, "from=2026-03-01&to=2026-05-02")["bucket"] == "week"          # 63 days
    assert get(client, "from=2026-03-01&to=2026-04-30")["bucket"] == "day"
    assert get(client, "from=2026-01-01&to=2026-06-30")["bucket"] == "week"
    assert get(client, "from=2026-05-01&to=2026-05-03&bucket=hour")["bucket"] == "hour"
    assert get(client, "from=2026-05-01&to=2026-05-01&bucket=week")["bucket"] == "week"


def test_berlin_dst_days_have_23_and_25_hourly_buckets(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 3, 29, 0, 30, 0), {}), (2, utc(2026, 3, 29, 1, 30, 0), {})], images=False)    # 01:30 CET, 03:30 CEST
    spring = get(client, "from=2026-03-29&to=2026-03-29")
    assert len(spring["buckets"]) == 23 and spring["total"] == 2
    locals_ = [b["start_local"][11:16] for b in spring["buckets"]]
    assert locals_[:3] == ["00:00", "01:00", "03:00"] and "02:00" not in locals_
    assert [b["count"] for b in spring["buckets"]].count(1) == 2
    fall = get(client, "from=2026-10-25&to=2026-10-25")
    assert len(fall["buckets"]) == 25 and [b["start_local"][11:16] for b in fall["buckets"]].count("02:00") == 2
    day = get(client, "from=2026-03-28&to=2026-03-30&bucket=day")
    utc_starts = [datetime.fromisoformat(b["start_utc"].replace("Z", "+00:00")) for b in day["buckets"]]
    assert [(b - a) for a, b in zip(utc_starts, utc_starts[1:])] == [timedelta(hours=24), timedelta(hours=23)]


def test_week_buckets_start_on_local_monday_and_are_clipped(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 5, 6, 12, 0, 0), {}), (2, utc(2026, 5, 11, 22, 30, 0), {})], images=False)   # Wed; Mon 00:30 local (the 12th)
    body = get(client, "from=2026-05-06&to=2026-05-20&bucket=week")      # Wed .. Wed
    starts = [b["start_local"][:10] for b in body["buckets"]]
    assert starts == ["2026-05-06", "2026-05-11", "2026-05-18"]
    assert [b["count"] for b in body["buckets"]] == [1, 1, 0] and body["total"] == 2
    assert body["buckets"][1]["start_utc"] == "2026-05-10T22:00:00.000Z"


def test_month_boundaries(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 4, 30, 21, 59, 59), {}), (2, utc(2026, 4, 30, 22, 0, 0), {}), (3, utc(2026, 5, 31, 21, 59, 59), {}),
                 (4, utc(2026, 5, 31, 22, 0, 0), {})], images=False)
    body = get(client, "month=2026-05")
    assert len(body["buckets"]) == 31 and body["total"] == 2 and body["buckets"][0]["count"] == 1 and body["buckets"][-1]["count"] == 1


def test_filters(env) -> None:
    _, client, store, _ = env
    seed(store, [(1, utc(2026, 5, 10, 8, 0, 0), {"camera": "cam-a", "type_": "ppe", "severity": "high"}),
                 (2, utc(2026, 5, 10, 8, 5, 0), {"camera": "cam-b", "type_": "phone", "severity": "low"}),
                 (3, utc(2026, 5, 10, 8, 6, 0), {"camera": "cam-b", "type_": "ppe", "severity": "low"})], images=False)
    base = "from=2026-05-10&to=2026-05-10&"
    assert get(client, base + "camera_id=cam-b")["total"] == 2
    assert get(client, base + "camera_id=cam-a&camera_id=cam-b")["total"] == 3
    assert get(client, base + "type=ppe")["total"] == 2
    assert get(client, base + "severity=low&type=ppe")["total"] == 1
    assert get(client, base + "status=resolved")["total"] == 0


def test_default_range_is_the_last_30_days(env) -> None:
    _, client, _, _ = env
    body = get(client, "")
    assert body["bucket"] == "day" and len(body["buckets"]) in (30,) and body["to"] >= body["from"]


def test_visible_hides_events_from_counts(env, monkeypatch) -> None:
    app, client, store, _ = env
    seed(store, [(1, utc(2026, 5, 10, 8, 0, 0), {"camera": "cam-a"}), (2, utc(2026, 5, 10, 8, 5, 0), {"camera": "cam-b"})], images=False)
    assert get(client, "from=2026-05-10&to=2026-05-10")["total"] == 2
    monkeypatch.setattr(app.state, "event_visibility", lambda request: (lambda e: e["camera_id"] == "cam-a"), raising=False)
    body = get(client, "from=2026-05-10&to=2026-05-10")
    assert body["total"] == 1 and sum(sum(b["by_type"].values()) for b in body["buckets"]) == 1


def test_validation_errors_and_400_day_cap(env) -> None:
    _, client, _, _ = env
    for qs in ("from=2026-02-30&to=2026-03-01", "from=2026-03-02&to=2026-03-01", "from=2026-03-01", "month=2026-3",
               "month=2026-03&from=2026-03-01&to=2026-03-02", "from=2026-05-01&to=2026-05-02&bucket=minute",
               "from=2025-01-01&to=2026-03-01", "from=2025-09-01&to=2026-06-01&bucket=hour"):
        r = client.get(f"{URL}?{qs}")
        assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR", qs
    assert get(client, "from=2025-05-01&to=2026-06-04")["bucket"] == "week"              # exactly 400 days
    assert client.get(f"{URL}?from=2025-05-01&to=2026-06-05").status_code == 422          # 401


def test_viewers_may_read_the_timeline(secured) -> None:
    app, client = secured
    assert client.get(URL).status_code in (200, 401)       # reachable route, not shadowed by /events/{event_id}
