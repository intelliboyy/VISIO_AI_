"""Whatomate client, settings, phone masking, media signing and webhook signatures."""
from __future__ import annotations

import logging

import httpx
import pytest

from app.whatsapp import (ConfigError, MediaError, PhoneError, Settings, WhatomateError, mask_phone, normalize_phone,
                          sign, sign_media_url, verify_media_signature, verify_signature)
from app.whatsapp.client import RateLimiter, extract_meta_code
from app.whatsapp.config import parse_after_hours
from app.whatsapp.media import MAX_IMAGE_BYTES, sniff_image
from app.whatsapp.webhook import parse_keyword
from tests.whatsapp_fakes import JPEG, NOW, PHONE, PNG, SECRET, SIGNING_KEY, Clock, err, rig, settings


# ------------------------------------------------------------------ retries
def test_429_honours_retry_after_then_5xx_backs_off_then_succeeds() -> None:
    r = rig()
    r.fake.script = [err(429, "slow down"), err(503, "busy")]
    r.fake.script[0].headers["Retry-After"] = "2"
    assert r.service.client.search_contacts(PHONE) == []
    assert len(r.fake.requests) == 3
    assert r.sleeps == [2.0, 1.0]                    # Retry-After 2 s; then backoff 2 s * jitter(0.5)


def test_5xx_gives_up_after_three_attempts() -> None:
    r = rig()
    r.fake.script = [err(500, "boom"), err(502, "boom"), err(500, "boom")]
    with pytest.raises(WhatomateError) as exc:
        r.service.client.get_contact("abc")
    assert exc.value.status == 500 and len(r.fake.requests) == 3


def test_4xx_is_not_retried() -> None:
    r = rig()
    r.fake.script = [err(400, "invalid phone number")]
    with pytest.raises(WhatomateError) as exc:
        r.service.client.send_text("abc", "hi")
    assert exc.value.status == 400 and "invalid phone number" in str(exc.value)
    assert len(r.fake.requests) == 1 and r.sleeps == []


def test_timeout_after_a_post_was_sent_is_not_retried_but_a_get_is() -> None:
    r = rig()
    r.fake.script = [httpx.ReadTimeout("slow")]
    with pytest.raises(WhatomateError):
        r.service.client.send_text("abc", "hi")
    assert len(r.fake.requests) == 1
    cid = r.fake.add()
    r.fake.script = [httpx.ReadTimeout("slow"), httpx.ConnectError("down")]
    assert r.service.client.get_contact(cid)["id"] == cid
    assert len(r.fake.requests) == 4


def test_contact_search_accepts_both_envelopes() -> None:
    r = rig()
    r.fake.add()
    assert r.service.client.search_contacts(PHONE)[0]["phone_number"] == PHONE
    r.fake.list_envelope = True
    assert r.service.client.search_contacts(PHONE)[0]["phone_number"] == PHONE


def test_api_key_header_and_success_without_envelope_is_an_error() -> None:
    r = rig()
    r.fake.script = [httpx.Response(200, json={"id": "x"})]
    with pytest.raises(WhatomateError, match="unexpected response"):
        r.service.client.get_contact("abc")
    assert r.fake.requests[0].headers["X-API-Key"] == "whm_test_key_123"


def test_contact_ids_cannot_inject_paths() -> None:
    with pytest.raises(WhatomateError):
        rig().service.client.get_contact("../webhooks")


def test_rate_limiter_waits_for_the_window() -> None:
    clock = Clock()
    limiter = RateLimiter(2, 60.0, clock, clock.advance)
    limiter.acquire(), limiter.acquire()
    limiter.acquire()
    assert clock() == pytest.approx(NOW + 60.0)


@pytest.mark.parametrize("body, code", [
    ({"status": "error", "message": "(#131047) Re-engagement message"}, 131047),
    ({"data": {"error": {"code": 131047}}}, 131047),
    ({"error_code": "131026"}, 131026),
    ({"message_id": "123456ab-0000", "contact_phone": "919812345678"}, None),
])
def test_extract_meta_code(body: dict, code: int | None) -> None:
    assert extract_meta_code(body) == code


def test_phone_numbers_are_masked_in_httpx_logs(caplog: pytest.LogCaptureFixture) -> None:
    r = rig()
    with caplog.at_level(logging.INFO, logger="httpx"):
        r.service.client.search_contacts(PHONE)
    assert PHONE not in caplog.text and "+91******5678" in caplog.text


# ------------------------------------------------------------------ settings
def test_settings_from_env_reports_missing_names_and_hides_secrets() -> None:
    with pytest.raises(ConfigError, match="WHATOMATE_API_KEY, CAMERA_ALERT_TEMPLATE"):
        Settings.from_env({"WHATOMATE_BASE_URL": "https://wa.test", "PUBLIC_MEDIA_BASE_URL": "https://cdn.test",
                           "WEBHOOK_SECRET": SECRET})
    cfg = Settings.from_env({"WHATOMATE_BASE_URL": "https://wa.test/", "WHATOMATE_API_KEY": "whm_secret_value",
                             "CAMERA_ALERT_TEMPLATE": "camera_alert", "PUBLIC_MEDIA_BASE_URL": "https://cdn.test",
                             "WEBHOOK_SECRET": SECRET, "ALERT_COOLDOWN_S": "120"})
    assert cfg.base_url == "https://wa.test" and cfg.cooldown_s == 120 and cfg.after_hours == (1320, 360)
    assert "whm_secret_value" not in repr(cfg) and SECRET not in repr(cfg)


@pytest.mark.parametrize("over", [
    {"base_url": "http://wa.example.com"}, {"api_key": "sk_live"}, {"webhook_secret": "short"},
    {"template_name": "Camera Alert"}, {"media_url_ttl_s": 600}, {"timezone": "Mars/Base"},
    {"cap_per_hour": 10, "cap_per_day": 5}, {"public_media_base_url": "https://u:p@cdn.test"},
])
def test_invalid_settings_are_rejected(over: dict) -> None:
    with pytest.raises(ConfigError):
        settings(**over)


def test_after_hours_parsing() -> None:
    assert parse_after_hours("off") is None and parse_after_hours("08:30-17:00") == (510, 1020)
    with pytest.raises(ConfigError):
        parse_after_hours("25:00-06:00")


# ------------------------------------------------------------------ phones
@pytest.mark.parametrize("raw", ["+91 98123 45678", "919812345678", "0091-98123-45678", "+91 (98123) 45678"])
def test_normalize_phone(raw: str) -> None:
    assert normalize_phone(raw) == PHONE


@pytest.mark.parametrize("raw", ["98123", "09812345678", "+91 98123 abcde", ""])
def test_normalize_phone_rejects(raw: str) -> None:
    with pytest.raises(PhoneError):
        normalize_phone(raw)


def test_mask_phone() -> None:
    assert mask_phone(PHONE) == "+91******5678"


# ------------------------------------------------------------------ media
def test_sniff_image() -> None:
    assert sniff_image(JPEG) == ("image/jpeg", "jpg") and sniff_image(PNG) == ("image/png", "png")
    for bad in (b"", b"GIF89a....", JPEG + b"\x00" * MAX_IMAGE_BYTES):
        with pytest.raises(MediaError):
            sniff_image(bad)


def test_signed_media_url_round_trip_expiry_and_tamper() -> None:
    url = sign_media_url("https://cdn.test", "/events/evt-1.jpg", SIGNING_KEY, now=NOW, ttl_s=1800)
    query = dict(p.split("=") for p in url.split("?")[1].split("&"))
    assert url.startswith("https://cdn.test/events/evt-1.jpg?")
    assert verify_media_signature("/events/evt-1.jpg", query["expires"], query["signature"], SIGNING_KEY, now=NOW)
    assert not verify_media_signature("/events/evt-2.jpg", query["expires"], query["signature"], SIGNING_KEY, now=NOW)
    assert not verify_media_signature("/events/evt-1.jpg", query["expires"], query["signature"], SIGNING_KEY, now=NOW + 1801)
    with pytest.raises(MediaError):
        sign_media_url("https://cdn.test", "/events/x.jpg", SIGNING_KEY, now=NOW, ttl_s=60)


# ------------------------------------------------------------------ webhook signature
def test_verify_signature() -> None:
    raw = b'{"event":"message.incoming"}'
    good = sign(raw, SECRET)
    assert verify_signature(raw, good, SECRET)
    assert verify_signature(raw, good.upper().replace("SHA256=", "sha256="), SECRET)
    assert not verify_signature(raw + b" ", good, SECRET)                   # body changed by one byte
    assert not verify_signature(raw, good, SECRET + "x")                    # other secret
    assert not verify_signature(raw, good.replace("sha256=", "sha1="), SECRET)
    assert not verify_signature(raw, None, SECRET) and not verify_signature(raw, "sha256=zzé", SECRET)


@pytest.mark.parametrize("text, keyword", [("Stop", "STOP"), ("stop!", "STOP"), (" Unsubscribe. ", "UNSUBSCRIBE"),
                                           ("please stop the camera", "PLEASE STOP THE CAMERA"), (None, None)])
def test_parse_keyword(text: str | None, keyword: str | None) -> None:
    assert parse_keyword(text) == keyword
