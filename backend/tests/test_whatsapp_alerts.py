"""send_alert decisions (window open/closed, 131047 fallback), dedupe/cooldown, caps + digest, consent/opt-out and the
inbound webhook route."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.whatsapp import build_webhook_router, sign, verify_media_signature
from app.whatsapp.service import OPT_OUT_REPLY
from tests.whatsapp_fakes import JPEG, NOW, PHONE, SECRET, SIGNING_KEY, camera_event, err, rig

MEDIA, TEMPLATE, TEXT = r"/api/messages/media", r"/api/messages/template", r"/api/contacts/[^/]+/messages"
RE_ENGAGE = err(400, "(#131047) Re-engagement message: more than 24 hours since the customer last replied")


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ window decision
def test_window_open_sends_free_form_image_with_caption() -> None:
    r = rig()
    cid = r.fake.add(window=True)
    r.consent()
    report = r.service.send_alert(camera_event())
    assert report.status == "processed"
    (res,) = report.recipients
    assert (res.status, res.route, res.phone) == ("sent", "media", "+91******5678")
    (media,) = r.fake.calls("POST", MEDIA)
    body = media.content
    assert b'name="contact_id"' in body and cid.encode() in body and b'name="type"\r\n\r\nimage' in body
    assert b"Intrusion: Main Gate\n11:42 PM, 25 Nov (Asia/Kolkata)\nEvent evt-123\nhttps://app.test/events/evt-123" in body
    assert b'name="whatsapp_account"\r\n\r\nritam-bharat' in body and b"image/jpeg" in body
    assert r.fake.calls("POST", TEMPLATE) == []
    stored = r.service.store.get_alert("evt-123", PHONE)
    assert (stored["status"], stored["route"], stored["message_id"]) == ("sent", "media", res.message_id)


def test_window_closed_sends_the_utility_template_with_a_signed_snapshot_url() -> None:
    r = rig()
    r.fake.add(window=False)
    r.consent()
    (res,) = r.service.send_alert(camera_event()).recipients
    assert (res.status, res.route) == ("sent", "template")
    assert r.fake.calls("POST", MEDIA) == []
    body = r.fake.json_of(r.fake.calls("POST", TEMPLATE)[0])
    assert body["phone_number"] == PHONE and body["template_name"] == "camera_alert" and body["account_name"] == "ritam-bharat"
    assert body["template_params"] == {"1": "Main Gate", "2": "11:42 PM, 25 Nov", "3": "Intrusion"}
    assert body["button_params"] == {"0": "https://app.test/events/evt-123"}
    path, query = body["header_media_url"].removeprefix("https://cdn.test").split("?")
    q = dict(p.split("=") for p in query.split("&"))
    assert path == "/events/evt-123.jpg" and int(q["expires"]) >= NOW + 1800
    assert verify_media_signature(path, q["expires"], q["signature"], SIGNING_KEY, now=NOW + 1799)


def test_last_inbound_at_decides_when_the_flag_is_missing() -> None:
    r = rig(cooldown_s=0)
    cid = r.fake.add(window=None, last_inbound_at=iso(NOW - 2 * 3600))
    r.consent()
    assert r.service.send_alert(camera_event(event_id="e1")).recipients[0].route == "media"
    r.fake.contacts[cid]["last_inbound_at"] = iso(NOW - 25 * 3600)
    assert r.service.send_alert(camera_event(event_id="e2")).recipients[0].route == "template"


def test_window_comes_from_the_search_row_because_the_detail_endpoint_reports_it_closed() -> None:
    r = rig()
    r.fake.live_detail = True
    r.fake.add(window=True, last_inbound_at=iso(NOW - 120))
    r.consent()
    assert r.service.send_alert(camera_event()).recipients[0].route == "media"
    assert r.fake.calls("POST", TEMPLATE) == []


def test_unknown_number_is_created_and_fuzzy_search_hits_are_not_used() -> None:
    r = rig()
    r.fake.add(PHONE + "0", window=True)                  # contains the number but is someone else
    r.consent()
    (res,) = r.service.send_alert(camera_event()).recipients
    created = r.fake.calls("POST", r"/api/contacts")
    assert len(created) == 1 and r.fake.json_of(created[0])["phone_number"] == PHONE
    assert res.route == "template"                         # the new contact has no inbound message yet


def test_no_snapshot_in_window_sends_text_and_without_any_image_the_template_fails_cleanly() -> None:
    r = rig(media_signing_key=None, cooldown_s=0)
    cid = r.fake.add(window=True)
    r.consent()
    res = r.service.send_alert(camera_event(event_type="camera_offline", snapshot=None)).recipients[0]
    assert res.route == "text" and len(r.fake.calls("POST", TEXT)) == 1
    r.fake.contacts[cid]["service_window_open"] = False
    res = r.service.send_alert(camera_event(event_id="e2", snapshot=None)).recipients[0]
    assert res.status == "failed" and "no image" in res.reason and r.fake.calls("POST", TEMPLATE) == []


def test_closed_window_without_a_public_url_uploads_the_snapshot_with_the_template() -> None:
    r = rig(media_signing_key=None)
    r.fake.add(window=False)
    r.consent()
    (res,) = r.service.send_alert(camera_event()).recipients
    assert (res.status, res.route) == ("sent", "template")
    (request,) = r.fake.calls("POST", TEMPLATE)
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content
    assert b'name="header_file"; filename="snapshot.jpg"' in body and b"Content-Type: image/jpeg" in body and JPEG in body

    def field(name: str) -> bytes:
        return body.split(f'name="{name}"\r\n\r\n'.encode())[1].split(b"\r\n--")[0]

    assert field("phone_number") == PHONE.encode() and field("template_name") == b"camera_alert"
    assert json.loads(field("template_params"))["1"] == "Main Gate" and json.loads(field("button_params"))["0"]
    assert b"header_media_url" not in body


# ------------------------------------------------------------------ retry while Whatomate cannot be reached
def offline(r, n: int = 3) -> None:
    r.fake.script += [httpx.ConnectError("no route")] * n


def test_alert_is_queued_while_offline_and_delivered_later_with_its_snapshot() -> None:
    r = rig(media_signing_key=None)
    r.fake.add(window=False)
    r.consent()
    r.service.snapshot_loader = {"evt-123": JPEG}.get
    offline(r)
    (res,) = r.service.send_alert(camera_event()).recipients
    assert res.status == "queued" and r.service.store.get_alert("evt-123", PHONE)["status"] == "retry_queued"
    r.clock.advance(61)
    offline(r)
    assert r.service.run_pending() == 0                                          # still offline: kept
    assert r.service.store.get_alert("evt-123", PHONE)["status"] == "retry_queued"
    r.clock.advance(3600)
    assert r.service.run_pending() == 1
    assert r.service.store.get_alert("evt-123", PHONE)["status"] == "sent"
    assert JPEG in r.fake.calls("POST", TEMPLATE)[-1].content
    assert r.service.run_pending() == 0                                          # once


def test_queued_alert_gives_up_after_six_hours_and_respects_stop() -> None:
    r = rig(cooldown_s=0)
    r.fake.add(window=True)
    r.consent()
    offline(r)
    r.service.send_alert(camera_event(event_id="old"))
    r.clock.advance(6 * 3600 + 1)
    assert r.service.run_pending() == 0
    old = r.service.store.get_alert("old", PHONE)
    assert old["status"] == "failed" and "not delivered within 6 hours" in old["error"]
    offline(r)
    r.service.send_alert(camera_event(event_id="new"))
    r.webhook("message.incoming", {"message_id": "in-1", "contact_phone": PHONE, "content": "STOP"})
    r.clock.advance(61)
    r.service.run_pending()
    assert r.service.store.get_alert("new", PHONE)["status"] == "skipped" and r.fake.calls("POST", MEDIA) == []


def test_timeout_after_a_send_left_is_not_retried() -> None:
    r = rig()
    r.fake.add(window=True)
    r.consent()
    r.service.send_alert(camera_event(event_id="warm"))                          # contact now cached
    ok_search = httpx.Response(200, json={"status": "success", "data": {"contacts": list(r.fake.contacts.values())}})
    r.clock.advance(400)
    r.fake.script += [ok_search, httpx.ReadTimeout("slow")]
    (res,) = r.service.send_alert(camera_event(event_id="e2")).recipients
    assert res.status == "failed"                                                # it may have arrived: never send twice


def test_invalid_snapshot_is_dropped_and_the_alert_still_goes_out() -> None:
    r = rig()
    r.fake.add(window=True)
    r.consent()
    assert r.service.send_alert(camera_event(snapshot=b"GIF89a....")).recipients[0].route == "text"


def test_caption_is_clipped_to_1024_characters() -> None:
    r = rig()
    r.fake.add(window=True)
    r.consent()
    r.service.send_alert(camera_event(camera_name="X" * 2000))
    caption = r.fake.calls("POST", MEDIA)[0].content.split(b'name="caption"\r\n\r\n')[1].split(b"\r\n--")[0]
    assert len(caption.decode()) == 1024


# ------------------------------------------------------------------ 131047 fallback
def test_re_engagement_error_on_free_form_is_resent_as_template() -> None:
    r = rig()
    r.fake.add(window=True)                                # platform thinks the window is open, Meta disagrees
    r.fake.media_error = RE_ENGAGE
    r.consent()
    (res,) = r.service.send_alert(camera_event()).recipients
    assert (res.status, res.route, res.meta_error_code) == ("sent", "template_fallback", 131047)
    assert len(r.fake.calls("POST", MEDIA)) == 1 and len(r.fake.calls("POST", TEMPLATE)) == 1
    assert r.service.store.get_alert("evt-123", PHONE)["meta_error_code"] == 131047


def test_other_free_form_errors_fail_without_template_and_free_the_cap_slot() -> None:
    r = rig(cap_per_hour=1, cooldown_s=0)
    r.fake.add(window=True)
    r.fake.media_error = err(400, "unsupported file")
    r.consent()
    res = r.service.send_alert(camera_event(event_id="e1")).recipients[0]
    assert res.status == "failed" and r.fake.calls("POST", TEMPLATE) == []
    r.fake.media_error = None
    assert r.service.send_alert(camera_event(event_id="e2")).recipients[0].status == "sent"


def test_asynchronous_131047_from_the_webhook_queues_the_template() -> None:
    r = rig()
    r.fake.add(window=True)
    r.consent()
    (res,) = r.service.send_alert(camera_event()).recipients
    result = r.webhook("message.failed", {"message_id": res.message_id, "status": "failed", "error_code": 131047,
                                          "contact_phone": PHONE, "direction": "outbound"})
    assert result.action == "fallback_queued"
    assert r.service.run_pending() == 1
    assert len(r.fake.calls("POST", TEMPLATE)) == 1
    stored = r.service.store.get_alert("evt-123", PHONE)
    assert (stored["status"], stored["route"], stored["meta_error_code"]) == ("sent", "template_fallback", 131047)
    assert r.service.run_pending() == 0                    # the job runs once


# ------------------------------------------------------------------ dedupe / cooldown / signal
def test_duplicate_event_is_ignored_for_ten_minutes_and_never_sent_twice() -> None:
    r = rig()
    r.fake.add(window=True)
    r.consent()
    assert r.service.send_alert(camera_event()).status == "processed"
    r.clock.advance(599)
    assert r.service.send_alert(camera_event()).status == "duplicate"
    r.clock.advance(2)
    report = r.service.send_alert(camera_event())          # dedupe expired: still idempotent per (event_id, phone)
    assert report.status == "processed" and report.recipients[0].reason == "already_sent"
    assert len(r.fake.calls("POST", MEDIA)) == 1


def test_cooldown_per_camera_and_event_type() -> None:
    r = rig()
    r.fake.add(window=True)
    r.consent()
    assert r.service.send_alert(camera_event(event_id="e1")).status == "processed"
    r.clock.advance(60)
    assert r.service.send_alert(camera_event(event_id="e2")).status == "cooldown"
    assert r.service.send_alert(camera_event(event_id="e3", camera_id="cam-2")).status == "processed"
    assert r.service.send_alert(camera_event(event_id="e4", event_type="camera_offline")).status == "processed"
    r.clock.advance(241)
    assert r.service.send_alert(camera_event(event_id="e5")).status == "processed"


def test_only_high_signal_events_and_motion_only_after_hours() -> None:
    r = rig(cooldown_s=0)
    r.fake.add(window=True)
    r.consent()
    noon_ist = datetime(2026, 11, 25, 6, 30, tzinfo=timezone.utc)
    late_ist = datetime(2026, 11, 25, 17, 30, tzinfo=timezone.utc)   # 23:00 IST
    assert r.service.send_alert(camera_event(event_id="m1", event_type="motion", occurred_at=noon_ist)).status == "ignored"
    assert r.service.send_alert(camera_event(event_id="m2", event_type="count_increment")).status == "ignored"
    assert r.service.send_alert(camera_event(event_id="m3", event_type="motion", occurred_at=late_ist)).status == "processed"
    assert len(r.fake.requests) > 0 and len(r.fake.calls("POST", MEDIA)) == 1


# ------------------------------------------------------------------ caps and digest
def test_contact_cap_overflow_goes_to_one_digest() -> None:
    r = rig(cap_per_hour=2, cooldown_s=0)
    r.fake.add(window=True)
    r.consent()
    statuses = [r.service.send_alert(camera_event(event_id=f"e{i}")).recipients[0].status for i in range(4)]
    assert statuses == ["sent", "sent", "digested", "digested"]
    assert r.service.run_pending() == 0                    # cap still full
    r.clock.advance(3601)
    assert r.service.run_pending() == 1
    (digest,) = r.fake.calls("POST", TEXT)
    text = r.fake.json_of(digest)["content"]["body"]
    assert text.startswith("2 more camera alerts held back") and "Intrusion at Main Gate" in text
    assert r.service.run_pending() == 0


# ------------------------------------------------------------------ consent / opt-out
def test_no_consent_means_no_api_call_at_all() -> None:
    r = rig()
    r.fake.add(window=True)
    (res,) = r.service.send_alert(camera_event()).recipients
    assert (res.status, res.reason) == ("skipped", "no_consent") and r.fake.requests == []


def test_stop_opts_out_confirms_once_and_start_opts_back_in() -> None:
    r = rig(cooldown_s=0)
    cid = r.fake.add(window=True)
    r.consent()
    inbound = {"message_id": "in-1", "contact_id": cid, "contact_phone": PHONE, "message_type": "text",
               "content": "Stop", "direction": "inbound"}
    assert r.webhook("message.incoming", inbound).action == "opted_out"
    assert r.webhook("message.incoming", inbound).action == "opted_out"          # platform retry: no second job
    assert r.service.send_alert(camera_event(event_id="e1")).recipients[0].reason == "opted_out"
    assert r.service.run_pending() == 1
    (confirm,) = r.fake.calls("POST", TEXT)
    assert r.fake.json_of(confirm)["content"]["body"] == OPT_OUT_REPLY and cid in confirm.url.path
    assert r.webhook("message.incoming", {**inbound, "message_id": "in-2", "content": "START"}).action == "opted_in"
    assert r.service.send_alert(camera_event(event_id="e2")).recipients[0].status == "sent"


def test_admin_consent_import_never_overrides_a_stop() -> None:
    r = rig()
    r.webhook("message.incoming", {"message_id": "in-1", "contact_phone": PHONE, "content": "UNSUBSCRIBE"})
    r.consent()
    assert r.service.store.consent_state(PHONE) == "opted_out"


# ------------------------------------------------------------------ webhook handling
def test_webhook_rejects_bad_signatures_and_bodies() -> None:
    r = rig()
    raw = json.dumps({"event": "message.incoming", "data": {"contact_phone": PHONE, "content": "STOP"}}).encode()
    assert r.service.handle_inbound_webhook(raw, None).http_status == 401
    assert r.service.handle_inbound_webhook(raw, sign(raw, "another-secret-0123456789")).http_status == 401
    assert r.service.handle_inbound_webhook(raw + b" ", sign(raw, SECRET)).http_status == 401
    assert r.service.store.consent_state(PHONE) == "no_consent"            # nothing acted on
    assert r.service.handle_inbound_webhook(b"{nope", sign(b"{nope", SECRET)).http_status == 400
    assert r.service.handle_inbound_webhook(b"[]", sign(b"[]", SECRET)).http_status == 400
    big = b" " * (256 * 1024 + 1)
    assert r.service.handle_inbound_webhook(big, sign(big, SECRET)).http_status == 413
    assert r.webhook("message.sent", {"message_id": "x", "status": "sent"}).action == "ignored"


def test_fastapi_route_checks_the_raw_body() -> None:
    r = rig()
    app = FastAPI()
    app.include_router(build_webhook_router(r.service))
    http = TestClient(app)
    raw = json.dumps({"event": "message.incoming", "data": {"contact_phone": PHONE, "content": "stop"}}).encode()
    good = http.post("/hooks/whatsapp", content=raw, headers={"X-Webhook-Signature": sign(raw, SECRET)})
    assert good.status_code == 200 and good.json() == {"status": "success", "data": {"action": "opted_out"}}
    bad = http.post("/hooks/whatsapp", content=raw, headers={"X-Webhook-Signature": "sha256=" + "0" * 64})
    assert bad.status_code == 401 and bad.json()["status"] == "error"


def test_register_webhook_sends_the_secret_from_settings() -> None:
    r = rig()
    r.service.register_webhook("https://camera.example.com/hooks/whatsapp", headers={"X-Tenant": "ritam"})
    body = r.fake.json_of(r.fake.calls("POST", r"/api/webhooks")[0])
    assert body == {"name": "Camera Alerts", "url": "https://camera.example.com/hooks/whatsapp",
                    "events": ["message.incoming", "message.sent"], "headers": {"X-Tenant": "ritam"}, "secret": SECRET}
