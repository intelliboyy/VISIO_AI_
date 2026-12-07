"""Outbox, sender, retries, digest, message building and the event hook (fake clock, fake sender, fake SMTP)."""
from __future__ import annotations

import email.policy
import logging
import time

import pytest

from app import notify
from app.notify import Notifier
from app.security import crypto
from tests import fake_smtp
from tests.test_security import fast_hashes, secured, setup_admin  # noqa: F401  (fixtures)

T0 = 1_800_000_000.0
CFG = {**notify.DEFAULTS, "enabled": True, "host": "smtp.example.com", "port": 25, "security": "none", "from_address": "vms@example.com",
       "from_name": "Visio-IT VMS", "public_url": "https://vms.example.com"}
DEPT = {"id": "plant-head", "name": "Plant head", "event_types": ["restricted_zone_intrusion", "fire_detected"], "severity_floor": "high",
        "emails": ["ops@example.com", "lead@example.com"], "email_enabled": True}


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def event(n: int = 1, **over):
    e = {"id": f"EVT-{n:06d}", "type": "restricted_zone_intrusion", "severity": "high", "camera_id": "cam-a", "zone_id": "z1",
         "payload": {"zone_name": "Zone 1"}, "local_date": "2026-11-17", "local_time": "14:22:05", "tz": "Asia/Kolkata", "tz_abbr": "IST"}
    return {**e, **over}


class Env:
    def __init__(self, tmp_path, **kw) -> None:
        self.settings, self.depts, self.clock = dict(CFG), [dict(DEPT)], Clock()
        self.sent: list[tuple] = []
        self.fail: Exception | None = None
        self.snapshots: dict[str, object] = {}
        self.path = tmp_path / "notify.db"
        self.kw = kw
        self.n = self.make()

    def sender(self, cfg, password, msg, recipients, timeout):
        if self.fail:
            raise self.fail
        self.sent.append((msg, recipients))

    def make(self) -> Notifier:
        return Notifier(self.path, lambda: self.settings, lambda: [dict(d) for d in self.depts], lambda cid: "Gate <1>",
                        lambda eid: self.snapshots.get(eid), self.clock, self.sender, **self.kw)

    def rows(self, status=None):
        return self.n.list_outbox(status, 500)


@pytest.fixture()
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.n.stop()


@pytest.fixture()
def secured_app(secured):
    app, client = secured
    setup_admin(client)
    return app, client


# ------------------------------------------------------------------ queueing
def test_rows_only_for_allowed_enabled_departments(env):
    env.depts = [DEPT, {**DEPT, "id": "low", "name": "Low", "severity_floor": None, "event_types": ["talking"]},
                 {**DEPT, "id": "off", "name": "Off", "email_enabled": False}, {**DEPT, "id": "none", "name": "None", "emails": []}]
    env.n.on_event_created(event())
    rows = {r["department_id"]: r for r in env.rows()}
    assert set(rows) == {"plant-head", "none"}                           # wrong type / disabled → no row at all
    assert rows["plant-head"]["status"] == "pending" and rows["plant-head"]["recipients"] == ["ops@example.com", "lead@example.com"]
    assert rows["none"]["status"] == "skipped" and "no recipients" in rows["none"]["last_error"]
    env.n.on_event_created(event(2, severity="medium"))                  # below the floor
    assert len(env.rows()) == 2


def test_smtp_disabled_or_unconfigured_rows_are_skipped_with_reason(env):
    env.settings = {**CFG, "enabled": False}
    env.n.on_event_created(event())
    env.settings = {**CFG, "host": ""}
    env.n.on_event_created(event(2))
    rows = env.rows()
    assert [r["status"] for r in rows] == ["skipped", "skipped"] and "disabled" in rows[1]["last_error"] and "not configured" in rows[0]["last_error"]
    assert env.n.run_once() == 0 and not env.sent                        # never retried


def test_pending_row_is_skipped_when_smtp_gets_disabled_before_sending(env):
    env.n.on_event_created(event())
    env.settings = {**CFG, "enabled": False}
    env.n.run_once()
    assert env.rows()[0]["status"] == "skipped" and not env.sent


def test_hook_never_raises(env, caplog):
    env.depts = None                                                      # get_departments() returns garbage
    with caplog.at_level(logging.ERROR, logger="notify"):
        env.n.on_event_created(event())
    assert "could not queue" in caplog.text
    env.depts = [DEPT]
    env.n.on_event_created({"id": None})                                  # malformed event: no row, no exception
    env.n._db.close()                                                     # even a dead database stays inside the hook
    env.n.on_event_created(event())


def test_hook_cost_is_small(env):
    env.n.on_event_created(event(0))
    t0 = time.perf_counter()
    for i in range(1, 201):
        env.n.on_event_created(event(i, severity="medium"))               # filtered by the floor: the common case
    filtered = (time.perf_counter() - t0) / 200
    assert filtered < 0.002


# ------------------------------------------------------------------ sending + retries
def test_send_marks_sent_and_builds_the_mail(env, tmp_path):
    snap = tmp_path / "s.jpg"
    snap.write_bytes(b"\xff\xd8jpegdata")
    env.snapshots["EVT-000001"] = snap
    env.n.on_event_created(event())
    assert env.n.run_once() == 1
    row = env.rows()[0]
    assert row["status"] == "sent" and row["attempts"] == 1 and row["sent_at"]
    msg, rcpts = env.sent[0]
    assert rcpts == ["ops@example.com", "lead@example.com"]
    assert msg["Subject"] == "[Visio-IT VMS] HIGH · Restricted zone intrusion · Gate <1> · 2026-11-17 14:22 IST"
    body = msg.get_body(("plain",)).get_content()
    for needle in ("HIGH", "Restricted zone intrusion", "Gate <1> (cam-a)", "Zone 1", "2026-11-17 14:22:05 IST", "EVT-000001",
                   "https://vms.example.com/?event=EVT-000001", "You receive this because you are in Plant head"):
        assert needle in body
    page = msg.get_body(("html",)).get_content()
    assert "Gate &lt;1&gt;" in page and "Gate <1>" not in page            # user text is escaped
    assert [p.get_content_type() for p in msg.iter_attachments()] == ["image/jpeg"]


def test_no_link_without_public_url_and_no_attachment_when_off_or_too_big(env, tmp_path):
    big = tmp_path / "big.jpg"
    big.write_bytes(b"x" * (notify.SNAPSHOT_MAX_BYTES + 1))
    env.snapshots["EVT-000001"] = big
    env.settings = {**CFG, "public_url": ""}
    env.n.on_event_created(event())
    env.n.run_once()
    msg = env.sent[0][0]
    assert "?event=" not in msg.get_body(("plain",)).get_content() and not list(msg.iter_attachments())
    small = tmp_path / "small.jpg"
    small.write_bytes(b"x")
    env.snapshots["EVT-000002"] = small
    env.settings = {**CFG, "attach_snapshot": False}
    env.n.on_event_created(event(2))
    env.n.run_once()
    assert not list(env.sent[1][0].iter_attachments())


def test_retry_backoff_then_failed(env):
    env.fail = ConnectionRefusedError("down")
    env.n.on_event_created(event())
    attempts, waits = 0, []
    while True:
        assert env.n.run_once() == 1
        row = env.rows()[0]
        attempts += 1
        if row["status"] == "failed":
            break
        assert row["status"] == "pending" and row["attempts"] == attempts and "ConnectionRefusedError" in row["last_error"]
        due = notify.BACKOFF_MIN[attempts - 1] * 60
        waits.append(due)
        env.clock.advance(due - 1)
        assert env.n.run_once() == 0                                       # not yet due
        env.clock.advance(1)
    assert attempts == 6 and waits == [60, 300, 900, 3600, 10800] and row["last_error"]
    assert env.n.run_once() == 0 and not env.sent


def test_recovers_on_a_later_attempt(env):
    env.fail = OSError("down")
    env.n.on_event_created(event())
    env.n.run_once()
    env.fail = None
    env.clock.advance(61)
    env.n.run_once()
    row = env.rows()[0]
    assert row["status"] == "sent" and row["attempts"] == 2


def test_error_text_never_contains_the_password(env):
    env.settings = {**CFG, "username": "u", "password_enc": crypto.encrypt("hunter2-secret", crypto.SMTP)}
    env.fail = RuntimeError("login failed for hunter2-secret")
    env.n.on_event_created(event())
    env.n.run_once()
    assert "hunter2-secret" not in env.rows()[0]["last_error"]


def test_restart_keeps_pending_rows(env):
    env.n.on_event_created(event())
    env.n.on_event_created(event(2))
    env.n._db.close()
    again = env.make()
    try:
        assert [r["status"] for r in again.list_outbox()] == ["pending", "pending"]
        assert again.run_once() == 2 and len(env.sent) == 2
    finally:
        again.stop()


def test_retention_deletes_rows_older_than_30_days(env):
    env.n.on_event_created(event())
    env.clock.advance(31 * 86400)
    env.n.on_event_created(event(2, ))
    env.n.run_once()                                                       # purge runs inside the sender iteration
    assert [r["event_id"] for r in env.rows()] == ["EVT-000002"]


# ------------------------------------------------------------------ flood control
def test_flood_becomes_one_digest_at_the_end_of_the_window(env):
    for i in range(1, 11):                                                 # 10 individual mails
        env.n.on_event_created(event(i))
        env.clock.advance(10)
    for i in range(11, 24):                                                # 13 more inside the 10-minute window
        env.n.on_event_created(event(i, type="fire_detected", severity="critical"))
        env.clock.advance(5)
    kinds = [r["kind"] for r in env.rows()]
    assert kinds.count("single") == 10 and kinds.count("digest") == 1
    env.n.run_once()                                                       # singles go out, the digest is not due yet
    assert len(env.sent) == 10
    env.clock.t = T0 + notify.FLOOD_WINDOW_S
    env.n.run_once()
    assert len(env.sent) == 11
    digest = env.sent[-1][0]
    assert digest["Subject"] == "[Visio-IT VMS] 13 more events · Plant head"
    text = digest.get_body(("plain",)).get_content()
    assert "13 more events" in text and text.count("EVT-0000") == 13 and "Fire detected" in text
    assert "<table" in digest.get_body(("html",)).get_content()
    assert [r["status"] for r in env.rows()].count("sent") == 11


def test_flood_is_per_department(env):
    env.depts = [DEPT, {**DEPT, "id": "other", "name": "Other"}]
    for i in range(1, 12):
        env.n.on_event_created(event(i))
    by = {}
    for r in env.rows():
        by.setdefault(r["department_id"], []).append(r["kind"])
    assert by["plant-head"].count("digest") == 1 and by["other"].count("digest") == 1


def test_after_the_window_individual_mails_resume(env):
    for i in range(1, 13):
        env.n.on_event_created(event(i))
    env.clock.advance(notify.FLOOD_WINDOW_S + 1)
    env.n.on_event_created(event(99))
    assert env.rows()[0]["kind"] == "single" and env.rows()[0]["event_id"] == "EVT-000099"


# ------------------------------------------------------------------ header injection
def test_crlf_in_camera_name_and_zone_adds_no_headers(tmp_path):
    e = Env(tmp_path)
    try:
        e.n.camera_name = lambda cid: "Gate\r\nBcc: evil@example.com"
        e.depts = [{**DEPT, "name": "Plant\r\nX-Evil: 1"}]
        e.n.on_event_created(event(payload={"zone_name": "Z\r\nBcc: evil@example.com"}, zone_id="z\nq"))
        e.n.run_once()
        msg, _ = e.sent[0]
        raw = msg.as_bytes(policy=email.policy.SMTP).decode("utf-8", "replace")
        header_block = raw.split("\r\n\r\n", 1)[0]
        assert "evil@example.com" not in (msg["Bcc"] or "") and msg["Bcc"] is None and msg["X-Evil"] is None
        assert "\r\nBcc:" not in header_block and "\r\nX-Evil" not in header_block
        assert "\n" not in msg["Subject"] and "\r" not in msg["Subject"]
    finally:
        e.n.stop()


def test_subject_is_one_line_and_capped():
    s = notify.event_summary(event(), "X" * 500 + "\r\nBcc: a@example.com")
    subject = notify.event_subject(s)
    assert len(subject) <= notify.SUBJECT_MAX and "\r" not in subject and "\n" not in subject
    msg = notify.new_message(CFG, ["a@example.com"], "Hi\r\nBcc: z@example.com", "t")
    assert msg["Bcc"] is None and "\n" not in msg["Subject"]


# ------------------------------------------------------------------ real thread + real SMTP
def test_sender_thread_delivers_and_stops_cleanly(tmp_path):
    with fake_smtp.FakeSMTP() as server:
        settings = {**CFG, "host": "127.0.0.1", "port": server.port}
        n = Notifier(tmp_path / "notify.db", lambda: settings, lambda: [DEPT], lambda cid: "Gate", lambda eid: None, poll_s=0.05)
        n.start()
        n.on_event_created(event())
        deadline = time.time() + 5
        while time.time() < deadline and not server.messages:
            time.sleep(0.02)
        t0 = time.time()
        n.stop(timeout=3)
    assert time.time() - t0 < 3 and len(server.messages) == 1
    assert server.messages[0]["to"] == ["ops@example.com", "lead@example.com"]
    assert n._thread is not None and not n._thread.is_alive()


# ------------------------------------------------------------------ wired into the app (event store → outbox → admin API)
def test_event_store_hook_queues_rows_and_outbox_endpoint(secured_app):
    app, client = secured_app
    client.put("/api/v1/settings/notifications", json={**{"enabled": True, "host": "smtp.example.com", "port": 25, "security": "none",
                                                          "from_address": "vms@example.com"}})
    client.post("/api/v1/departments", json={"name": "Dept Q", "event_types": ["fire_detected"], "emails": ["ops@example.com"], "email_enabled": True})
    for key, type_ in (("k1", "fire_detected"), ("k2", "talking")):
        app.state.events.process({"kind": "created", "type": type_, "severity": "critical", "key": key, "camera_id": "CAM-1", "track_id": 1,
                                  "bbox": [0, 0, 1, 1], "confidence": 0.9, "ts": time.time()}, "ses_1", "test", None)
    items = client.get("/api/v1/notifications/outbox").json()["items"]
    mine = [r for r in items if r["department_id"] == "dept-q"]
    assert len(mine) == 1 and mine[0]["status"] == "pending" and mine[0]["recipients"] == ["ops@example.com"] and "Fire detected" in mine[0]["subject"]
    assert client.get("/api/v1/notifications/outbox?status=sent").json()["items"] == []
    assert client.get("/api/v1/notifications/outbox?status=bogus").status_code == 422
    assert client.get("/api/v1/notifications/outbox?limit=0").status_code == 422
    assert "password" not in client.get("/api/v1/notifications/outbox").text.lower()
