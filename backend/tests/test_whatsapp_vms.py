"""VMS ↔ WhatsApp: owner numbers in settings (consent required), event queueing, delivery through the fake Whatomate,
test message / window status, and the admin API."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.whatsapp import PhoneError, WhatomateClient, sign
from app.whatsapp.vms import WhatsAppNotifier, WhatsAppSettingsError, config, load_credentials, parse_phone, validate_settings
from tests.test_security import fast_hashes, secured, setup_admin  # noqa: F401  (fixtures)
from tests.whatsapp_fakes import JPEG, NOW, PHONE, Clock, FakeWhatomate

CREDS = {"WHATOMATE_API_KEY": "whm_test_key_123", "WHATOMATE_BASE_URL": "https://wa.test",
         "WHATSAPP_BUSINESS_NUMBER": "919800000001", "WHATOMATE_ACCOUNT": "Ritam Bharat Technologies"}
MEDIA, TEXT = r"/api/messages/media", r"/api/contacts/[^/]+/messages"


def owner(phone: str = PHONE, **extra: Any) -> dict[str, Any]:
    return {"phone": phone, "name": "Owner", "consent_at": "2026-11-25T07:00:00Z", "consent_by": "admin", **extra}


def event(n: int = 1, **over: Any) -> dict[str, Any]:
    return {"id": f"EVT-{n:06d}", "camera_id": "CAM-001", "type": "restricted_zone_intrusion", "severity": "high",
            "ts": "2026-11-25T18:12:00.000Z", **over}


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.fake, self.clock = FakeWhatomate(), Clock()
        self.settings: dict[str, Any] = {"site_timezone": "Asia/Kolkata",
                                         "whatsapp": {"enabled": True, "recipients": [owner()], "event_types": ["restricted_zone_intrusion"]}}
        self.creds: dict[str, str] = dict(CREDS)
        self.snapshots = {"EVT-000001": tmp_path / "EVT-000001.jpg"}
        self.snapshots["EVT-000001"].write_bytes(JPEG)
        self.wa = WhatsAppNotifier(
            tmp_path / "wa.db", get_settings=lambda: self.settings, camera_name=lambda cid: "Main Gate",
            snapshot_path=self.snapshots.get, credentials=lambda: self.creds, clock=self.clock,
            client_factory=lambda s: WhatomateClient(s, transport=httpx.MockTransport(self.fake.handler),
                                                     sleep=lambda _: None, clock=self.clock, rng=lambda: 0.0))


@pytest.fixture()
def env(tmp_path: Path):
    e = Env(tmp_path)
    yield e
    e.wa.stop()


# ------------------------------------------------------------------ settings
@pytest.mark.parametrize("raw", ["9811122233", "09811122233", "+91 98111 22233", "919811122233", "0091-9811122233"])
def test_indian_numbers_get_the_country_code(raw: str) -> None:
    assert parse_phone(raw) == "919811122233"


def test_foreign_numbers_keep_theirs_and_junk_is_rejected() -> None:
    assert parse_phone("+44 7911 123456") == "447911123456"
    for bad in ("12345", "abc", ""):
        with pytest.raises(PhoneError):
            parse_phone(bad)


def test_new_number_needs_consent_which_is_then_recorded() -> None:
    with pytest.raises(WhatsAppSettingsError) as exc:
        validate_settings({"enabled": True, "recipients": [{"phone": "9811122233"}]}, None, by="admin", now=NOW)
    assert "recipients.0.consent" in exc.value.fields
    new = validate_settings({"enabled": True, "recipients": [{"phone": "9811122233", "name": " Owner ", "consent": True}]},
                            None, by="gaurav", now=NOW)
    assert new["recipients"] == [{"phone": "919811122233", "name": "Owner", "consent_at": "2026-11-25T12:00:00Z", "consent_by": "gaurav"}]
    again = validate_settings({"recipients": [{"phone": "+919811122233", "name": "Owner"}]}, new, by="other", now=NOW + 99)
    assert again["recipients"][0]["consent_by"] == "gaurav"                  # existing consent kept, not re-asked


@pytest.mark.parametrize("body, field", [
    ({"recipients": [{"phone": "9811122233", "consent": True}, {"phone": "+91 98111 22233", "consent": True}]}, "recipients.1.phone"),
    ({"recipients": [{"phone": f"98111222{i:02d}", "consent": True} for i in range(6)]}, "recipients"),
    ({"enabled": True, "recipients": []}, "recipients"),
    ({"event_types": ["motion"]}, "event_types"),
    ({"enabled": "yes"}, "enabled"),
])
def test_invalid_settings(body: dict, field: str) -> None:
    with pytest.raises(WhatsAppSettingsError) as exc:
        validate_settings(body, None, by="admin", now=NOW)
    assert field in exc.value.fields


def test_credentials_come_from_file_then_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "wa.env"
    f.write_text("# comment\nWHATOMATE_API_KEY=whm_file_key\nWHATSAPP_BUSINESS_NUMBER=919800000001\nUNRELATED=x\n")
    monkeypatch.setenv("VMS_WHATSAPP_ENV", str(f))
    assert load_credentials(tmp_path) == {"WHATOMATE_API_KEY": "whm_file_key", "WHATSAPP_BUSINESS_NUMBER": "919800000001"}
    monkeypatch.setenv("WHATOMATE_API_KEY", "whm_env_key")
    assert load_credentials(tmp_path)["WHATOMATE_API_KEY"] == "whm_env_key"
    monkeypatch.setenv("VMS_WHATSAPP_ENV", "off")
    monkeypatch.delenv("WHATOMATE_API_KEY")
    assert load_credentials(tmp_path) == {}


# ------------------------------------------------------------------ events
def test_only_enabled_chosen_types_are_queued(env: Env) -> None:
    env.wa.on_event_created(event(type="posture_suspect_sleeping"))
    assert env.wa._queue.qsize() == 0
    env.wa.on_event_created(event())
    assert env.wa._queue.qsize() == 1
    env.settings["whatsapp"]["enabled"] = False
    env.wa.on_event_created(event(2))
    assert env.wa._queue.qsize() == 1


def test_event_is_sent_with_its_snapshot_from_the_business_account(env: Env) -> None:
    env.fake.add(window=True)
    report = env.wa.process(event())
    (res,) = report.recipients
    assert (res.status, res.route) == ("sent", "media")
    body = env.fake.calls("POST", MEDIA)[0].content
    assert JPEG in body and b"Restricted zone intrusion: Main Gate\n11:42 PM, 25 Nov (Asia/Kolkata)\nEvent EVT-000001" in body
    (row,) = env.wa.deliveries()
    assert row["event_id"] == "EVT-000001" and row["phone"] == "+91******5678" and row["status"] == "sent"


def test_event_without_snapshot_goes_as_text_and_worker_thread_delivers(env: Env) -> None:
    import time
    env.fake.add(window=True)
    env.wa.start()
    env.wa.on_event_created(event(7))
    deadline = time.monotonic() + 5
    while not env.fake.calls("POST", TEXT) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(env.fake.calls("POST", TEXT)) == 1


def test_not_configured_sends_nothing(env: Env) -> None:
    env.creds = {}
    assert env.wa.process(event()) is None and env.fake.requests == []
    public = env.wa.public(env.wa.cfg())
    assert public["configured"] is False and "API key" in public["problem"]


def test_stop_reply_still_wins_over_the_saved_consent(env: Env) -> None:
    env.fake.add(window=True)
    env.wa.store.opt_out(PHONE, "whatsapp:STOP", NOW)
    (res,) = env.wa.process(event()).recipients
    assert (res.status, res.reason) == ("skipped", "opted_out") and env.fake.calls("POST", MEDIA) == []


# ------------------------------------------------------------------ admin actions
def test_test_message_only_to_saved_numbers_and_only_inside_the_window(env: Env) -> None:
    with pytest.raises(WhatsAppSettingsError):
        env.wa.send_test("9876543210")
    cid = env.fake.add(window=False)
    closed = env.wa.send_test(PHONE)
    assert closed["ok"] is False and closed["window_open"] is False and "+919800000001" in closed["error"]
    env.fake.contacts[cid]["service_window_open"] = True
    sent = env.wa.send_test(PHONE)
    assert sent["ok"] is True and len(env.fake.calls("POST", TEXT)) == 1


def test_status_reports_the_window_per_number(env: Env) -> None:
    env.fake.add(window=True, last_inbound_at="2026-11-25T11:00:00Z")
    (item,) = env.wa.status()
    assert item == {"phone": PHONE, "window_open": True, "last_inbound_at": "2026-11-25T11:00:00Z", "consent": "no_consent",
                    "error": None}
    env.settings["whatsapp"]["recipients"].append(owner("447911123456"))
    assert env.wa.status()[1]["window_open"] is False                        # never wrote: closed, no contact created
    assert env.fake.calls("POST", r"/api/contacts") == []


def test_config_drops_entries_without_consent() -> None:
    cfg = config({"enabled": True, "recipients": [{"phone": PHONE}, owner()], "event_types": ["fire_detected", "x"]})
    assert [r["phone"] for r in cfg["recipients"]] == [PHONE] and cfg["event_types"] == ["fire_detected"]


# ------------------------------------------------------------------ API
def test_admin_api_round_trip(secured, fast_hashes) -> None:  # noqa: F811
    app, client = secured
    setup_admin(client)
    r = client.get("/api/v1/settings/whatsapp")
    assert r.status_code == 200 and r.json()["configured"] is False and r.json()["recipients"] == []
    assert "WHATOMATE_API_KEY" not in r.text and "whm_" not in r.text
    bad = client.put("/api/v1/settings/whatsapp", json={"enabled": True, "recipients": [{"phone": "9811122233"}]})
    assert bad.status_code == 422 and "recipients.0.consent" in bad.json()["error"]["details"]["fields"]
    ok = client.put("/api/v1/settings/whatsapp", json={"enabled": True, "event_types": ["restricted_zone_intrusion"],
                                                      "recipients": [{"phone": "9811122233", "name": "Owner", "consent": True}]})
    assert ok.status_code == 200, ok.text
    rec = ok.json()["recipients"][0]
    assert rec["phone"] == "919811122233" and rec["consent_by"] and rec["consent_at"]
    assert client.get("/api/v1/settings/whatsapp").json()["enabled"] is True
    assert client.post("/api/v1/settings/whatsapp/test", json={"phone": "9811122233"}).json()["ok"] is False   # no key
    assert client.get("/api/v1/settings/whatsapp/status").json()["items"][0]["phone"] == "919811122233"
    assert client.get("/api/v1/notifications/whatsapp").json() == {"items": []}
    client.cookies.clear()
    assert client.get("/api/v1/settings/whatsapp").status_code == 401


# ------------------------------------------------------------------ connection entered in the app (installed .exe)
def test_api_key_entered_in_settings_is_encrypted_validated_and_never_returned(secured, fast_hashes) -> None:  # noqa: F811
    app, client = secured
    setup_admin(client)
    bad = client.put("/api/v1/settings/whatsapp", json={"api_key": "sk_wrong"})
    assert bad.status_code == 422 and "api_key" in bad.json()["error"]["details"]["fields"]
    r = client.put("/api/v1/settings/whatsapp", json={"api_key": "whm_entered_in_app_123", "business_number": "9800000001",
                                                     "base_url": "https://wa.example.com/"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["configured"] is True and body["api_key_set"] is True and body["key_source"] == "settings"
    assert body["business_number"] == "919800000001" and body["base_url"] == "https://wa.example.com"
    assert "whm_" not in r.text and "api_key_enc" not in body
    stored = app.state.metrics.settings.load()["whatsapp"]
    assert stored["api_key_enc"].startswith("enc:v1:") and "whm_entered_in_app_123" not in str(stored)
    assert app.state.whatsapp._credentials()["WHATOMATE_API_KEY"] == "whm_entered_in_app_123"
    kept = client.put("/api/v1/settings/whatsapp", json={"enabled": False})            # no api_key: keep it
    assert kept.json()["api_key_set"] is True
    cleared = client.put("/api/v1/settings/whatsapp", json={"api_key": ""})
    assert cleared.json()["api_key_set"] is False and cleared.json()["configured"] is False


@pytest.mark.parametrize("body, field", [({"business_number": "123"}, "business_number"),
                                         ({"base_url": "http://wa.example.com"}, "base_url"),
                                         ({"base_url": "https://wa.example.com/api?x=1"}, "base_url")])
def test_invalid_connection_fields(body: dict, field: str) -> None:
    with pytest.raises(WhatsAppSettingsError) as exc:
        validate_settings(body, None, by="admin", now=NOW)
    assert field in exc.value.fields


def test_key_saved_in_the_app_wins_over_the_server_file(env: Env) -> None:
    from app.security import crypto
    env.settings["whatsapp"]["api_key_enc"] = crypto.encrypt("whm_from_settings_1", crypto.WHATSAPP)
    env.settings["whatsapp"]["business_number"] = "919800000002"
    creds = env.wa._credentials()
    assert creds["WHATOMATE_API_KEY"] == "whm_from_settings_1" and creds["WHATSAPP_BUSINESS_NUMBER"] == "919800000002"
    public = env.wa.public(env.wa.cfg())
    assert public["key_source"] == "settings" and "api_key_enc" not in public


# ------------------------------------------------------------------ inbound webhook in the app
def test_stop_reply_reaches_the_app_without_a_sign_in_and_stops_alerts(secured) -> None:
    app, client = secured
    wa, fake = app.state.whatsapp, FakeWhatomate()
    secret = "webhook-secret-0123456789"
    body = json.dumps({"event": "message.incoming", "timestamp": "2026-11-25T12:00:00Z",
                       "data": {"message_id": "in-1", "contact_phone": PHONE, "content": "STOP", "direction": "inbound"}}).encode()

    def post(signature: str) -> httpx.Response:
        return client.post("/hooks/whatsapp", content=body, headers={"X-Webhook-Signature": signature})

    wa.credentials = lambda: {}                                        # nothing configured yet
    assert post(sign(body, secret)).status_code == 503
    wa.client_factory = lambda s: WhatomateClient(s, transport=httpx.MockTransport(fake.handler), sleep=lambda _: None)
    wa.credentials = lambda: dict(CREDS)                               # API key but no WEBHOOK_SECRET: refused
    assert post(sign(body, secret)).status_code == 401
    wa.credentials = lambda: {**CREDS, "WEBHOOK_SECRET": secret}
    assert post("sha256=" + "0" * 64).status_code == 401
    assert wa.store.consent_state(PHONE) != "opted_out"
    accepted = post(sign(body, secret))                                # no cookie, no token
    assert accepted.status_code == 200 and accepted.json()["data"]["action"] == "opted_out"
    wa.store.record_consent(PHONE, "settings:admin", NOW)              # what sending does: never lifts a STOP
    assert wa.store.consent_state(PHONE) == "opted_out"
