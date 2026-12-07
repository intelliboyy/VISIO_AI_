"""Camera event -> WhatsApp alert through Whatomate, plus inbound webhook handling.

Per event (once): high-signal filter -> dedupe (camera_id + event_id, 10 min) -> cooldown (camera_id + event_type, 5 min).
Per recipient: delivered already? -> consent recorded and not opted out -> per-contact cap (overflow goes to a digest) ->
resolve contact -> 24 h service window open?
  open:   free-form image with caption (POST /api/messages/media), or text when there is no usable snapshot. Free of cost.
  closed: the approved UTILITY template with the snapshot as IMAGE header (POST /api/messages/template): a public URL
          when one is configured, otherwise the snapshot is uploaded with the request.
A send that fails because Whatomate cannot be reached (or answers 429 / 5xx) is queued and retried by run_pending() for
up to RETRY_MAX_AGE_S. A free-form send rejected with Meta 131047 is re-sent as the template at once; a 131047 that arrives later as a webhook
delivery failure queues the same fallback for run_pending(). Results are stored per (event_id, phone) with the message id,
status and Meta error code; the caller's event_id is the idempotency key in the database and in every log line.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .client import RE_ENGAGEMENT, WhatomateClient, WhatomateError, extract_meta_code, safe_id
from .config import Settings
from .media import MediaError, sign_media_url, sniff_image
from .phone import PhoneError, mask_phone, normalize_phone, redact_phones
from .store import AlertStore
from .webhook import (MAX_WEBHOOK_BYTES, OPT_IN_KEYWORDS, OPT_OUT_KEYWORDS, WebhookResult, is_failed_status,
                      parse_keyword, text_content, verify_signature)

log = logging.getLogger("whatsapp.alerts")

EVENT_LABELS: dict[str, str] = {
    "intrusion": "Intrusion", "restricted_zone_intrusion": "Restricted zone intrusion",
    "person_detected": "Person detected", "vehicle_detected": "Vehicle detected",
    "after_hours_motion": "After-hours motion", "motion": "After-hours motion",
    "camera_offline": "Camera offline", "camera_online": "Camera back online",
    "fire_detected": "Fire detected", "smoke_detected": "Smoke detected",
}
CAPTION_MAX, TEXT_MAX, TEMPLATE_PARAM_MAX = 1024, 4096, 200
SERVICE_WINDOW_S, WINDOW_MARGIN_S = 24 * 3600, 60
CONTACT_CACHE_S = 7 * 86400
JOB_MAX_ATTEMPTS, JOB_RETRY_BASE_S = 5, 60
RETRY_MAX_DELAY_S, RETRY_MAX_AGE_S = 15 * 60, 6 * 3600      # alerts that could not be sent (internet / platform down)
DIGEST_MAX_AGE_S, DIGEST_LINES = 86400, 10
WEBHOOK_EVENTS = ("message.incoming", "message.sent")
OPT_OUT_REPLY = "You will no longer receive camera alerts on WhatsApp. Reply START to receive them again."
_SAFE_REF = re.compile(r"[A-Za-z0-9._:-]{1,128}")

Route = Literal["media", "text", "template", "template_fallback"]


class AlertError(Exception):
    """A delivery problem that is not an API error (for example: no public image for the template header)."""
    meta_code: int | None = None


def event_label(event_type: str) -> str:
    return EVENT_LABELS.get(event_type, event_type.replace("_", " ").capitalize())


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _param(text: str) -> str:
    """Template parameters may not contain new lines, tabs or runs of spaces."""
    return _clip(" ".join(str(text).split()), TEMPLATE_PARAM_MAX)


def _message_id(data: Mapping[str, Any]) -> str | None:
    for key in ("message_id", "id", "wamid"):
        if data.get(key):
            return str(data[key])
    nested = data.get("message")
    return str(nested["id"]) if isinstance(nested, Mapping) and nested.get("id") else None


@dataclass(frozen=True)
class CameraEvent:
    event_id: str
    camera_id: str
    camera_name: str
    event_type: str
    occurred_at: datetime
    recipients: tuple[str, ...]
    snapshot: bytes | None = field(default=None, repr=False)
    snapshot_url: str | None = None       # optional pre-signed public HTTPS URL for the template header

    def __post_init__(self) -> None:
        for name in ("event_id", "camera_id", "event_type"):
            if not isinstance(getattr(self, name), str) or not _SAFE_REF.fullmatch(getattr(self, name)):
                raise ValueError(f"{name} must be 1-128 letters, digits or . _ : -")
        if not str(self.camera_name).strip():
            raise ValueError("camera_name is required")
        if self.occurred_at.tzinfo is None:
            raise ValueError("occurred_at must be timezone-aware")
        if isinstance(self.recipients, str):
            raise ValueError("recipients must be a sequence of phone numbers")
        object.__setattr__(self, "recipients", tuple(self.recipients))
        if self.snapshot_url is not None and not self.snapshot_url.startswith("https://"):
            raise ValueError("snapshot_url must be an https:// URL")


@dataclass(frozen=True)
class RecipientResult:
    phone: str                                   # masked, safe to log or return
    status: Literal["sent", "queued", "digested", "skipped", "failed"]
    route: Route | None = None
    message_id: str | None = None
    meta_error_code: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class AlertReport:
    event_id: str
    status: Literal["processed", "ignored", "duplicate", "cooldown"]
    reason: str | None = None
    recipients: tuple[RecipientResult, ...] = ()


class AlertService:
    def __init__(self, settings: Settings, *, client: WhatomateClient | None = None, store: AlertStore | None = None,
                 clock: Callable[[], float] = time.time,
                 snapshot_loader: Callable[[str], bytes | None] | None = None) -> None:
        self.snapshot_loader = snapshot_loader          # event_id -> image, for sends made later from the job queue
        self.settings = settings
        self.client = client or WhatomateClient(settings)
        self.store = store or AlertStore(settings.db_path)
        self.clock = clock
        self._tz = ZoneInfo(settings.timezone)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AlertService":
        return cls(Settings.from_env(env))

    def close(self) -> None:
        self.client.close()
        self.store.close()

    # ------------------------------------------------------------------ consent
    def record_consent(self, phone: str, source: str, consent_at: datetime) -> None:
        """Record WhatsApp opt-in (when and where it was given). Required before any alert goes to the number."""
        if consent_at.tzinfo is None:
            raise ValueError("consent_at must be timezone-aware")
        self.store.record_consent(normalize_phone(phone), source, consent_at.timestamp())

    # ------------------------------------------------------------------ contacts and window
    def resolve_contact(self, phone: str, name: str | None = None) -> str:
        """Whatomate contact id for the number, created when missing. Only an exact number match counts: the search is
        fuzzy, and taking the first fuzzy hit could send a camera alert to the wrong person."""
        phone = normalize_phone(phone)
        if cached := self.store.cached_contact(phone, self.clock() - CONTACT_CACHE_S):
            return cached
        contact_id = self._find_contact(phone)
        if contact_id is None:
            try:
                contact_id = self.client.create_contact(phone, name or f"+{phone}")
            except WhatomateError as exc:
                if exc.status != 409 or (contact_id := self._find_contact(phone)) is None:
                    raise
        self.store.cache_contact(phone, contact_id, self.clock())
        return contact_id

    def _find_contact(self, phone: str) -> str | None:
        for contact in self.client.search_contacts(phone):
            try:
                if normalize_phone(str(contact.get("phone_number") or "")) == phone and contact.get("id"):
                    return safe_id(str(contact["id"]))
            except (PhoneError, WhatomateError):
                continue
        return None

    def window_open(self, contact_id: str, phone: str | None = None) -> bool:
        """Is the 24 h customer service window open?

        Read from the contact SEARCH row when the number is known: on the live platform (checked 2026-11-25)
        GET /api/contacts/{id} omits last_inbound_at and reports service_window_open=false right after an inbound
        message, while the search row carries both correctly. GET /api/contacts/{id} is only the fallback."""
        if phone is not None:
            for row in self.client.search_contacts(normalize_phone(phone)):
                if str(row.get("id")) == contact_id:
                    return self._window_from(row)
        return self._window_from(self.client.get_contact(contact_id))

    def _window_from(self, contact: Mapping[str, Any]) -> bool:
        """Open when service_window_open is true or last_inbound_at is within 24 h (minus a 60 s margin). A wrongly
        'open' answer costs nothing: Meta answers 131047 and the alert goes out as the template."""
        if contact.get("service_window_open") is True:
            return True
        raw = contact.get("last_inbound_at")
        try:
            last = datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
        except ValueError:
            last = None
        if last is None or last.tzinfo is None:
            return False
        return self.clock() - last.timestamp() < SERVICE_WINDOW_S - WINDOW_MARGIN_S

    def window_info(self, phone: str) -> tuple[bool, str | None]:
        """(window open, last_inbound_at) for a number, without creating a contact. Unknown number: (False, None)."""
        phone = normalize_phone(phone)
        for row in self.client.search_contacts(phone):
            try:
                if normalize_phone(str(row.get("phone_number") or "")) == phone:
                    return self._window_from(row), (str(row["last_inbound_at"]) if row.get("last_inbound_at") else None)
            except PhoneError:
                continue
        return False, None

    def contact_and_window(self, phone: str) -> tuple[str, bool]:
        """Contact id (created when missing) and whether the 24 h window is open."""
        return self._contact_and_window(normalize_phone(phone))

    def _contact_and_window(self, phone: str) -> tuple[str, bool]:
        contact_id = self.resolve_contact(phone)
        try:
            return contact_id, self.window_open(contact_id, phone)
        except WhatomateError as exc:
            if exc.status != 404:
                raise
        self.store.forget_contact(phone)                 # contact deleted on the platform: look it up again once
        contact_id = self.resolve_contact(phone)
        return contact_id, self.window_open(contact_id, phone)

    # ------------------------------------------------------------------ the two send paths
    def send_event_image(self, contact_id: str, file: bytes, caption: str) -> str | None:
        """Free-form image inside the 24 h window (multipart). Returns the platform message id."""
        mime, ext = sniff_image(file)
        data = self.client.send_media(contact_id, file, mime, f"snapshot.{ext}", _clip(caption, CAPTION_MAX),
                                      self.settings.account)
        return _message_id(data)

    def upload_event_template(self, phone: str, file: bytes, params: Mapping[str, str],
                              button_params: Mapping[str, str] | None = None) -> str | None:
        """The same template with the snapshot uploaded as its IMAGE header (no public URL needed)."""
        mime, ext = sniff_image(file)
        data = self.client.send_template_upload(
            normalize_phone(phone), self.settings.template_name, params={k: _param(v) for k, v in params.items()},
            content=file, mime=mime, filename=f"snapshot.{ext}", button_params=button_params, account=self.settings.account)
        return _message_id(data)

    def send_event_template(self, phone: str, snapshot_url: str, params: Mapping[str, str],
                            button_params: Mapping[str, str] | None = None) -> str | None:
        """The approved UTILITY template (CAMERA_ALERT_TEMPLATE) with the snapshot as IMAGE header; works outside the window."""
        if not snapshot_url.startswith("https://"):
            raise AlertError("template header image must be a public https:// URL")
        data = self.client.send_template(normalize_phone(phone), self.settings.template_name,
                                         params={k: _param(v) for k, v in params.items()}, header_media_url=snapshot_url,
                                         button_params=button_params, account=self.settings.account)
        return _message_id(data)

    # ------------------------------------------------------------------ camera events
    def send_alert(self, event: CameraEvent) -> AlertReport:
        if not self._high_signal(event):
            return AlertReport(event.event_id, "ignored", "low_signal_event")
        snapshot, ext = self._usable_snapshot(event)
        now = self.clock()
        if not self.store.claim(f"evt:{event.camera_id}|{event.event_id}", now, self.settings.dedupe_s):
            log.info("event %s ignored: duplicate", event.event_id)
            return AlertReport(event.event_id, "duplicate", "same camera_id + event_id inside the dedupe window")
        if not self.store.claim(f"cd:{event.camera_id}|{event.event_type}", now, self.settings.cooldown_s):
            log.info("event %s ignored: cooldown for %s on %s", event.event_id, event.event_type, event.camera_id)
            return AlertReport(event.event_id, "cooldown", "same camera_id + event_type inside the cooldown")
        payload = self._payload(event, ext)
        results = tuple(self._deliver(event, phone, snapshot, payload) for phone in dict.fromkeys(event.recipients))
        return AlertReport(event.event_id, "processed", recipients=results)

    def _high_signal(self, event: CameraEvent) -> bool:
        if event.event_type in self.settings.event_types:
            return True
        return event.event_type == "motion" and "after_hours_motion" in self.settings.event_types \
            and self._after_hours(event.occurred_at)

    def _after_hours(self, when: datetime) -> bool:
        if self.settings.after_hours is None:
            return False
        start, end = self.settings.after_hours
        local = when.astimezone(self._tz)
        minute = local.hour * 60 + local.minute
        return start <= minute < end if start < end else minute >= start or minute < end

    def _usable_snapshot(self, event: CameraEvent) -> tuple[bytes | None, str | None]:
        if event.snapshot is None:
            return None, None
        try:
            return event.snapshot, sniff_image(event.snapshot)[1]
        except MediaError as exc:
            log.warning("event %s: snapshot not attached: %s", event.event_id, exc)
            return None, None

    def _when(self, moment: datetime) -> str:
        """'11:42 PM, 25 Nov' in ALERT_TIMEZONE."""
        local = moment.astimezone(self._tz)
        return f"{local.strftime('%I:%M %p').lstrip('0')}, {local.day} {local.strftime('%b')}"

    def _payload(self, event: CameraEvent, ext: str | None) -> dict[str, Any]:
        label = event_label(event.event_type)
        when = self._when(event.occurred_at)
        base = self.settings.public_app_base_url
        link = f"{base}/events/{quote(event.event_id, safe='')}" if base else None
        lines = [f"{label}: {event.camera_name}", f"{when} ({self.settings.timezone})", f"Event {event.event_id}"]
        return {
            "event_id": event.event_id, "caption": _clip("\n".join(lines + ([link] if link else [])), CAPTION_MAX),
            "template_params": {"1": _param(event.camera_name), "2": _param(when), "3": _param(label)},
            "button_params": {"0": link} if link else None,
            "snapshot_url": event.snapshot_url, "snapshot_ext": ext,
        }

    def _deliver(self, event: CameraEvent, raw_phone: str, snapshot: bytes | None, payload: dict[str, Any]) -> RecipientResult:
        try:
            phone = normalize_phone(raw_phone)
        except PhoneError:
            return RecipientResult(mask_phone(str(raw_phone)), "failed", reason="invalid_phone")
        masked = mask_phone(phone)
        prior = self.store.get_alert(event.event_id, phone)
        if prior is not None and prior["status"] == "sent":
            return RecipientResult(masked, "skipped", prior["route"], prior["message_id"], reason="already_sent")
        consent = self.store.consent_state(phone)
        if consent != "ok":
            log.info("alert %s to %s skipped: %s", event.event_id, masked, consent)
            return RecipientResult(masked, "skipped", reason=consent)
        now = self.clock()
        slot = self.store.reserve_send(phone, now, self.settings.cap_per_hour, self.settings.cap_per_day)
        if slot is None:
            p = payload["template_params"]
            self.store.add_digest(phone, event.event_id, f"{p['2']}: {p['3']} at {p['1']}", now)
            log.info("alert %s to %s held for the digest (contact cap reached)", event.event_id, masked)
            return RecipientResult(masked, "digested", reason="contact_cap_reached")
        self.store.begin_alert(event.event_id, phone, event.camera_id, event.event_type, payload, now)
        try:
            route, message_id, code = self._send(phone, snapshot, payload)
        except (WhatomateError, AlertError, MediaError) as exc:
            self.store.release_send(slot)
            code, error = getattr(exc, "meta_code", None), redact_phones(str(exc))
            if getattr(exc, "transient", False):
                now = self.clock()
                self.store.finish_alert(event.event_id, phone, status="retry_queued", now=now, meta_error_code=code, error=error)
                self.store.enqueue_job("retry_send", phone, event.event_id, now + JOB_RETRY_BASE_S)
                log.warning("alert %s to %s not sent yet, queued for retry: %s", event.event_id, masked, error)
                return RecipientResult(masked, "queued", meta_error_code=code, reason=error)
            self.store.finish_alert(event.event_id, phone, status="failed", now=self.clock(), meta_error_code=code, error=error)
            log.warning("alert %s to %s failed: %s", event.event_id, masked, error)
            return RecipientResult(masked, "failed", meta_error_code=code, reason=error)
        self.store.finish_alert(event.event_id, phone, status="sent", now=self.clock(), route=route,
                                message_id=message_id, meta_error_code=code)
        log.info("alert %s to %s sent via %s (message %s)", event.event_id, masked, route, message_id)
        return RecipientResult(masked, "sent", route, message_id, code)

    def _send(self, phone: str, snapshot: bytes | None, payload: Mapping[str, Any]) -> tuple[Route, str | None, int | None]:
        contact_id, window_open = self._contact_and_window(phone)
        if not window_open:
            return "template", self._send_template_for(phone, payload, snapshot), None
        try:
            if snapshot is not None:
                return "media", self.send_event_image(contact_id, snapshot, payload["caption"]), None
            return "text", _message_id(self.client.send_text(contact_id, payload["caption"])), None
        except WhatomateError as exc:
            if exc.meta_code != RE_ENGAGEMENT:
                raise
        log.info("event %s: service window closed for %s (131047); re-sending as template",
                 payload["event_id"], mask_phone(phone))
        return "template_fallback", self._send_template_for(phone, payload, snapshot), RE_ENGAGEMENT

    def _send_template_for(self, phone: str, payload: Mapping[str, Any], snapshot: bytes | None) -> str | None:
        """Header image, first that applies: the event's own URL, a signed URL (when configured), the snapshot uploaded
        with the request, the fallback URL."""
        params, buttons = payload["template_params"], payload.get("button_params")
        url = payload.get("snapshot_url")
        key, ext = self.settings.media_signing_key, payload.get("snapshot_ext")
        if not url and key and ext:
            path = f"/events/{quote(str(payload['event_id']), safe='')}.{ext}"
            url = sign_media_url(self.settings.public_media_base_url, path, key, now=self.clock(),
                                 ttl_s=self.settings.media_url_ttl_s)
        if not url and snapshot is not None:
            return self.upload_event_template(phone, snapshot, params, buttons)
        url = url or self.settings.fallback_image_url
        if not url:
            raise AlertError("no image for the template header: the event has no snapshot and ALERT_FALLBACK_IMAGE_URL "
                             "is not set")
        return self.send_event_template(phone, str(url), params, buttons)

    def _stored_snapshot(self, event_id: str) -> bytes | None:
        data = self.snapshot_loader(event_id) if self.snapshot_loader else None
        if data is None:
            return None
        try:
            sniff_image(data)
        except MediaError as exc:
            log.warning("event %s: snapshot not attached: %s", event_id, exc)
            return None
        return data

    # ------------------------------------------------------------------ inbound webhook
    def register_webhook(self, url: str, *, name: str = "Camera Alerts", events: tuple[str, ...] = WEBHOOK_EVENTS,
                         headers: Mapping[str, str] | None = None) -> Mapping[str, Any]:
        if not url.startswith("https://"):
            raise AlertError("webhook URL must be https://")
        return self.client.register_webhook(name, url, events, self.settings.webhook_secret, headers)

    def handle_inbound_webhook(self, raw_body: bytes, signature_header: str | None) -> WebhookResult:
        """Verify, then act. Only local SQLite work happens here (well inside the 2 s budget); sends are queued for
        run_pending(). Every action is idempotent, so the platform's retries are harmless."""
        if len(raw_body) > MAX_WEBHOOK_BYTES:
            return WebhookResult(413, "payload_too_large")
        if not verify_signature(raw_body, signature_header, self.settings.webhook_secret):
            log.warning("webhook rejected: missing or invalid X-Webhook-Signature")
            return WebhookResult(401, "invalid_signature")
        try:
            payload = json.loads(raw_body)
        except ValueError:
            return WebhookResult(400, "invalid_json")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return WebhookResult(400, "invalid_payload")
        event = str(payload.get("event") or "")
        if event == "message.incoming" and data.get("direction", "inbound") == "inbound":
            return self._on_incoming(data)
        if is_failed_status(event, data) and extract_meta_code(data) == RE_ENGAGEMENT:
            return self._on_reengagement_failure(data)
        return WebhookResult(200, "ignored")

    def _on_incoming(self, data: Mapping[str, Any]) -> WebhookResult:
        try:
            phone = normalize_phone(str(data.get("contact_phone") or ""))
        except PhoneError:
            return WebhookResult(200, "ignored")
        now = self.clock()
        contact_id = data.get("contact_id")
        if isinstance(contact_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", contact_id):
            self.store.cache_contact(phone, contact_id, now)
        keyword = parse_keyword(text_content(data))
        if keyword in OPT_OUT_KEYWORDS:
            if self.store.opt_out(phone, f"whatsapp:{keyword}", now):
                ref = str(data.get("message_id") or f"t{int(now)}")[:128]
                self.store.enqueue_job("optout_confirm", phone, ref, now)
                log.info("%s opted out of WhatsApp alerts (%s)", mask_phone(phone), keyword)
            return WebhookResult(200, "opted_out")
        if keyword in OPT_IN_KEYWORDS:
            self.store.record_consent(phone, f"whatsapp:{keyword}", now, clears_opt_out=True)
            log.info("%s opted in to WhatsApp alerts (%s)", mask_phone(phone), keyword)
            return WebhookResult(200, "opted_in")
        return WebhookResult(200, "inbound")

    def _on_reengagement_failure(self, data: Mapping[str, Any]) -> WebhookResult:
        alert = self.store.alert_by_message_id(str(data.get("message_id") or ""))
        if alert is None or alert["route"] not in ("media", "text"):
            return WebhookResult(200, "ignored")
        now = self.clock()
        self.store.finish_alert(alert["event_id"], alert["phone"], status="fallback_queued", now=now,
                                meta_error_code=RE_ENGAGEMENT, error="131047 re-engagement; template queued")
        self.store.enqueue_job("template_fallback", alert["phone"], alert["event_id"], now)
        log.info("event %s: 131047 for %s; template fallback queued", alert["event_id"], mask_phone(alert["phone"]))
        return WebhookResult(200, "fallback_queued")

    # ------------------------------------------------------------------ background work
    def run_pending(self) -> int:
        """Queued template fallbacks and opt-out confirmations, digests whose contact has room again, and purging.
        Call it every ~30 s from a worker (see run_forever). Returns the number of messages sent."""
        sent = sum(self._run_job(job) for job in self.store.due_jobs(self.clock()))
        sent += self.flush_digests()
        self.store.purge(self.clock())
        return sent

    def run_forever(self, stop: threading.Event, interval_s: float = 30.0) -> None:
        while not stop.wait(interval_s):
            try:
                self.run_pending()
            except Exception:  # noqa: BLE001 — the worker must survive one bad round
                log.exception("WhatsApp alert worker round failed")

    def _run_job(self, job: Mapping[str, Any]) -> int:
        run = {"template_fallback": self._job_fallback, "retry_send": self._job_retry,
               "optout_confirm": self._job_optout_confirm}[job["kind"]]
        try:
            done = run(job)
        except (WhatomateError, AlertError, MediaError) as exc:
            attempts, status = job["attempts"] + 1, getattr(exc, "status", None)
            delay = JOB_RETRY_BASE_S * 2 ** attempts
            if job["kind"] == "retry_send":              # bounded by age (_job_retry), not by a number of attempts
                give_up, delay = not getattr(exc, "transient", False), min(delay, RETRY_MAX_DELAY_S)
            else:
                permanent = status is not None and 400 <= status < 500 and status != 429
                give_up = permanent or attempts >= JOB_MAX_ATTEMPTS or isinstance(exc, AlertError)
            if give_up:
                self.store.finish_job(job["id"], self.clock())
                if job["kind"] in ("template_fallback", "retry_send"):
                    self.store.finish_alert(job["ref"], job["phone"], status="failed", now=self.clock(),
                                            meta_error_code=getattr(exc, "meta_code", None), error=redact_phones(str(exc)))
                log.warning("%s job for %s gave up: %s", job["kind"], mask_phone(job["phone"]), redact_phones(str(exc)))
            else:
                self.store.defer_job(job["id"], self.clock() + delay)
            return 0
        self.store.finish_job(job["id"], self.clock())
        return int(done)

    def _job_fallback(self, job: Mapping[str, Any]) -> bool:
        alert = self.store.get_alert(job["ref"], job["phone"])
        if alert is None or alert["status"] != "fallback_queued":
            return False
        if self.store.consent_state(job["phone"]) != "ok":
            self.store.finish_alert(job["ref"], job["phone"], status="skipped", now=self.clock(), error="opted out")
            return False
        message_id = self._send_template_for(job["phone"], alert["payload"], self._stored_snapshot(job["ref"]))
        self.store.finish_alert(job["ref"], job["phone"], status="sent", now=self.clock(), route="template_fallback",
                                message_id=message_id, meta_error_code=RE_ENGAGEMENT)
        return True

    def _job_retry(self, job: Mapping[str, Any]) -> bool:
        event_id, phone = job["ref"], job["phone"]
        alert = self.store.get_alert(event_id, phone)
        if alert is None or alert["status"] != "retry_queued":
            return False
        now = self.clock()
        if self.store.consent_state(phone) != "ok":
            self.store.finish_alert(event_id, phone, status="skipped", now=now, error="opted out")
            return False
        if now - alert["created_at"] > RETRY_MAX_AGE_S:
            self.store.finish_alert(event_id, phone, status="failed", now=now,
                                    error=f"not delivered within {RETRY_MAX_AGE_S // 3600} hours: {alert['error']}")
            return False
        slot = self.store.reserve_send(phone, now, self.settings.cap_per_hour, self.settings.cap_per_day)
        if slot is None:
            p = alert["payload"]["template_params"]
            self.store.add_digest(phone, event_id, f"{p['2']}: {p['3']} at {p['1']}", now)
            self.store.finish_alert(event_id, phone, status="skipped", now=now, error="contact cap reached; in the digest")
            return False
        try:
            route, message_id, code = self._send(phone, self._stored_snapshot(event_id), alert["payload"])
        except (WhatomateError, AlertError, MediaError):
            self.store.release_send(slot)
            raise
        self.store.finish_alert(event_id, phone, status="sent", now=self.clock(), route=route, message_id=message_id,
                                meta_error_code=code)
        log.info("alert %s to %s sent on retry via %s", event_id, mask_phone(phone), route)
        return True

    def _job_optout_confirm(self, job: Mapping[str, Any]) -> bool:
        if self.store.consent_state(job["phone"]) != "opted_out":
            return False                                  # opted in again before the confirmation went out
        self.client.send_text(self.resolve_contact(job["phone"]), OPT_OUT_REPLY)
        return True

    def flush_digests(self) -> int:
        sent, now = 0, self.clock()
        for phone in self.store.digest_phones():
            rows = self.store.digest_rows(phone)
            if self.store.consent_state(phone) != "ok":
                self.store.delete_digest([r["id"] for r in rows])
                continue
            stale = [r["id"] for r in rows if now - r["at"] > DIGEST_MAX_AGE_S]
            self.store.delete_digest(stale)
            fresh = [r for r in rows if r["id"] not in stale]
            if fresh and self._send_digest(phone, fresh):
                self.store.delete_digest([r["id"] for r in fresh])
                sent += 1
        return sent

    def _send_digest(self, phone: str, rows: list[dict[str, Any]]) -> bool:
        slot = self.store.reserve_send(phone, self.clock(), self.settings.cap_per_hour, self.settings.cap_per_day)
        if slot is None:
            return False
        try:
            contact_id, window_open = self._contact_and_window(phone)
            if window_open:
                self.client.send_text(contact_id, _digest_text(rows))
            elif self.settings.digest_template:
                first, last = (self._when(datetime.fromtimestamp(r["at"], self._tz)) for r in (rows[0], rows[-1]))
                span = first if first == last else f"{first} - {last}"
                self.client.send_template(phone, self.settings.digest_template, account=self.settings.account,
                                          params={"1": str(len(rows)), "2": _param(span)})
            else:
                self.store.release_send(slot)            # wait for the window to open (or the rows to go stale)
                return False
        except WhatomateError as exc:
            self.store.release_send(slot)
            log.warning("digest to %s failed: %s", mask_phone(phone), redact_phones(str(exc)))
            return False
        log.info("digest of %d alerts sent to %s", len(rows), mask_phone(phone))
        return True


def _digest_text(rows: list[dict[str, Any]]) -> str:
    n = len(rows)
    lines = [f"{n} more camera alert{'s' if n != 1 else ''} held back to avoid flooding this chat:"]
    lines += [f"- {r['line']}" for r in rows[:DIGEST_LINES]]
    if n > DIGEST_LINES:
        lines.append(f"…and {n - DIGEST_LINES} more. Open the VMS for the full list.")
    return _clip("\n".join(lines), TEXT_MAX)
