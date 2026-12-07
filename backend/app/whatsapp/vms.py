"""VMS integration: owner WhatsApp numbers from Settings → WhatsApp, and every new event sent through AlertService.

settings.json "whatsapp": {"enabled", "recipients": [{"phone", "name", "consent_at", "consent_by"}], "event_types"}.
A number is only saved with the admin's confirmation that the owner agreed (consent_at / consent_by are recorded then).

Credentials stay on the server: environment variables, else the file named by VMS_WHATSAPP_ENV, else
<data>/whatsapp.env, else backend/.env.whatsapp (VMS_WHATSAPP_ENV=off: environment only). They are never returned by the API.

Inbound replies arrive at POST /hooks/whatsapp (main.py); see README.md for what has to be set up for that.

on_event_created() only filters and queues (it never blocks or raises); one worker thread sends, and every 30 s runs the
service housekeeping (queued template fallbacks, digests, purge).
"""
from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..security import crypto, keys
from ..security.mailaddr import has_control_chars
from ..security.routing import EVENT_TYPE_IDS, EVENT_TYPES
from .client import WhatomateClient, WhatomateError
from .config import ConfigError, Settings
from .media import MAX_IMAGE_BYTES
from .phone import PhoneError, mask_phone, normalize_phone, redact_phones
from .service import AlertReport, AlertService, CameraEvent
from .store import AlertStore
from .webhook import WebhookResult

log = logging.getLogger("whatsapp.vms")

MAX_RECIPIENTS = 5
NAME_MAX = 60
DEFAULT_COUNTRY = "91"
DEFAULT_EVENT_TYPES = ("restricted_zone_intrusion", "fire_detected", "smoke_detected", "proximity_danger",
                       "camera_offline", "camera_online")
QUEUE_MAX = 500
HOUSEKEEPING_S = 30.0
BACKEND_DIR = Path(__file__).resolve().parents[2]
CREDENTIAL_KEYS = ("WHATOMATE_BASE_URL", "WHATOMATE_API_KEY", "WHATOMATE_ACCOUNT", "WHATSAPP_BUSINESS_NUMBER",
                   "CAMERA_ALERT_TEMPLATE", "PUBLIC_MEDIA_BASE_URL", "MEDIA_URL_SIGNING_KEY", "MEDIA_URL_TTL_S",
                   "PUBLIC_APP_BASE_URL", "CAMERA_DIGEST_TEMPLATE", "ALERT_FALLBACK_IMAGE_URL", "WEBHOOK_SECRET",
                   "ALERT_COOLDOWN_S", "ALERT_DEDUPE_S", "ALERT_CAP_PER_HOUR", "ALERT_CAP_PER_DAY", "ALERT_TIMEZONE")
DEFAULT_BASE_URL = "https://whatsapp.oppertunity.xyz"
_API_KEY = re.compile(r"whm_[A-Za-z0-9_-]{8,200}")
TEST_TEXT = "Test message from Visio-IT VMS: WhatsApp alerts are working for this number."


class WhatsAppSettingsError(ValueError):
    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("invalid WhatsApp settings")
        self.fields = fields


# ------------------------------------------------------------------ settings
def parse_phone(raw: Any) -> str:
    """'9811122233' / '09811122233' (India, no country code) -> '919811122233'; '+44 7911 123456' -> '447911123456'."""
    text = re.sub(r"[\s\-().]", "", str(raw or ""))
    if re.fullmatch(r"[6-9]\d{9}", text):
        text = DEFAULT_COUNTRY + text
    elif re.fullmatch(r"0[6-9]\d{9}", text):
        text = DEFAULT_COUNTRY + text[1:]
    return normalize_phone(text)


def config(raw: Any) -> dict[str, Any]:
    """Stored settings merged over the defaults; malformed entries dropped."""
    cfg: dict[str, Any] = {"enabled": False, "recipients": [], "event_types": list(DEFAULT_EVENT_TYPES),
                           "api_key_enc": "", "business_number": "", "base_url": ""}
    if not isinstance(raw, Mapping):
        return cfg
    cfg["enabled"] = raw.get("enabled") is True
    for key in ("api_key_enc", "business_number", "base_url"):
        if isinstance(raw.get(key), str):
            cfg[key] = raw[key]
    if isinstance(raw.get("recipients"), list):
        cfg["recipients"] = [dict(r) for r in raw["recipients"] if isinstance(r, Mapping) and r.get("phone") and r.get("consent_at")]
    if isinstance(raw.get("event_types"), list):
        cfg["event_types"] = [t for t in raw["event_types"] if t in EVENT_TYPE_IDS]
    return cfg


def validate_settings(body: Mapping[str, Any], current: Any, *, by: str, now: float) -> dict[str, Any]:
    """New stored settings from a PUT body. A number not saved before needs `"consent": true` (the owner agreed); its
    consent time and the admin who confirmed it are recorded. Raises WhatsAppSettingsError(fields)."""
    errors: dict[str, str] = {}
    cur = config(current)
    enabled = body.get("enabled", cur["enabled"])
    if not isinstance(enabled, bool):
        errors["enabled"] = "must be true or false"
    known = {r["phone"]: r for r in cur["recipients"]}
    items = body.get("recipients", cur["recipients"])
    recipients: list[dict[str, Any]] = []
    if not isinstance(items, list):
        errors["recipients"] = "must be a list"
        items = []
    elif len(items) > MAX_RECIPIENTS:
        errors["recipients"] = f"at most {MAX_RECIPIENTS} numbers"
    for i, item in enumerate(items[:MAX_RECIPIENTS]):
        if not isinstance(item, Mapping):
            errors[f"recipients.{i}"] = "invalid entry"
            continue
        try:
            phone = parse_phone(item.get("phone"))
        except PhoneError:
            errors[f"recipients.{i}.phone"] = "enter a mobile number such as 9811122233 or +44 7911 123456"
            continue
        if any(r["phone"] == phone for r in recipients):
            errors[f"recipients.{i}.phone"] = "this number is listed twice"
            continue
        name = item.get("name") or ""
        if not isinstance(name, str) or has_control_chars(name) or len(name.strip()) > NAME_MAX:
            errors[f"recipients.{i}.name"] = f"text of at most {NAME_MAX} characters"
            continue
        entry = {"phone": phone, "name": name.strip()}
        if phone in known:
            entry.update(consent_at=known[phone]["consent_at"], consent_by=known[phone].get("consent_by"))
        elif item.get("consent") is True:
            entry.update(consent_at=datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), consent_by=by)
        else:
            errors[f"recipients.{i}.consent"] = "confirm that the owner of this number agreed to receive WhatsApp alerts"
            continue
        recipients.append(entry)
    types = body.get("event_types", cur["event_types"])
    if not isinstance(types, list) or any(t not in EVENT_TYPE_IDS for t in types):
        errors["event_types"] = "unknown event type"
        types = []
    if enabled is True and not recipients and not any(k.startswith("recipients") for k in errors):
        errors["recipients"] = "add at least one number to switch WhatsApp alerts on"
    if enabled is True and not types and "event_types" not in errors:
        errors["event_types"] = "choose at least one event type"
    connection = _validate_connection(body, cur, errors)
    if errors:
        raise WhatsAppSettingsError(errors)
    return {"enabled": enabled, "recipients": recipients, "event_types": list(dict.fromkeys(types)), **connection}


def _validate_connection(body: Mapping[str, Any], cur: Mapping[str, Any], errors: dict[str, str]) -> dict[str, str]:
    """API key (`api_key`: absent/null = keep, "" = remove, else replace; stored encrypted, never returned), business
    number and server address. Entered in the app, so an installed copy needs no file editing."""
    key_enc = cur["api_key_enc"]
    api_key = body.get("api_key")
    if api_key is not None:
        api_key = api_key.strip() if isinstance(api_key, str) else None
        if api_key == "":
            key_enc = ""
        elif api_key is None or not _API_KEY.fullmatch(api_key):
            errors["api_key"] = "paste the whole Whatomate API key (it starts with whm_)"
        else:
            key_enc = crypto.encrypt(api_key, crypto.WHATSAPP) or ""
    business = body.get("business_number", cur["business_number"]) or ""
    if business:
        try:
            business = parse_phone(business)
        except PhoneError:
            errors["business_number"] = "enter the business WhatsApp number, e.g. 9800000001"
    base_url = str(body.get("base_url", cur["base_url"]) or "").strip().rstrip("/")
    if base_url:
        parts = urlsplit(base_url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.query or parts.fragment \
                or parts.path not in ("", "/"):
            errors["base_url"] = "must be an https:// address such as https://whatsapp.example.com"
    return {"api_key_enc": key_enc, "business_number": business, "base_url": base_url}


# ------------------------------------------------------------------ credentials
def _read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def load_credentials(data_dir: Path) -> dict[str, str]:
    """Server-side WhatsApp settings: file values overlaid by environment variables (CREDENTIAL_KEYS only)."""
    choice = os.environ.get("VMS_WHATSAPP_ENV", "")
    if choice == "off":
        candidates: list[Path] = []
    elif choice:
        candidates = [Path(choice)]
    else:
        candidates = [data_dir / "whatsapp.env", BACKEND_DIR / ".env.whatsapp"]
    values: dict[str, str] = {}
    for path in candidates:
        try:
            if path.is_file():
                values = _read_env_file(path)
                break
        except OSError:
            log.warning("could not read WhatsApp settings file %s", path)
    values.update({k: os.environ[k] for k in CREDENTIAL_KEYS if os.environ.get(k)})
    return {k: v for k, v in values.items() if k in CREDENTIAL_KEYS and v}


def _parse_ts(value: Any) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else None


# ------------------------------------------------------------------ notifier
class WhatsAppNotifier:
    def __init__(self, db_path: Path, *, get_settings: Callable[[], Mapping[str, Any]], camera_name: Callable[[str], str],
                 snapshot_path: Callable[[str], Path | None], credentials: Callable[[], Mapping[str, str]],
                 client_factory: Callable[[Settings], WhatomateClient] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.store = AlertStore(db_path)
        self.get_settings, self.camera_name, self.snapshot_path = get_settings, camera_name, snapshot_path
        self.credentials, self.client_factory, self.clock = credentials, client_factory, clock
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(QUEUE_MAX)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._svc: AlertService | None = None
        self._svc_key: Any = None
        self._svc_error: str | None = None
        self._svc_lock = threading.Lock()

    # -------------------------------------------------------------- settings / service
    def cfg(self) -> dict[str, Any]:
        return config((self.get_settings() or {}).get("whatsapp"))

    def service(self) -> AlertService | None:
        """The AlertService for the current credentials and site time zone (rebuilt when either changes)."""
        creds = self._credentials()
        tz = (self.get_settings() or {}).get("site_timezone") or creds.get("ALERT_TIMEZONE") or "UTC"
        key = (tuple(sorted(creds.items())), tz)
        with self._svc_lock:
            if key == self._svc_key:
                return self._svc
            old, self._svc, self._svc_key, self._svc_error = self._svc, None, key, None
            if old is not None:
                old.client.close()
            if not creds.get("WHATOMATE_API_KEY"):
                self._svc_error = "no WhatsApp API key: enter it under Connection"
                return None
            env = {"WHATOMATE_BASE_URL": DEFAULT_BASE_URL, "CAMERA_ALERT_TEMPLATE": "camera_alert",
                   "PUBLIC_MEDIA_BASE_URL": "https://media.invalid", **creds,
                   "ALERT_TIMEZONE": tz, "ALERT_EVENT_TYPES": ",".join(sorted(EVENT_TYPE_IDS)), "ALERT_AFTER_HOURS": "off"}
            env.setdefault("WEBHOOK_SECRET", keys.derive("whatsapp-webhook").hex())
            try:
                settings = Settings.from_env(env)
            except ConfigError as exc:
                self._svc_error = str(exc)
                log.error("WhatsApp alerts disabled: %s", exc)
                return None
            client = self.client_factory(settings) if self.client_factory else WhatomateClient(settings)
            self._svc = AlertService(settings, client=client, store=self.store, clock=self.clock,
                                     snapshot_loader=self._snapshot)
            return self._svc

    def _credentials(self, cfg: Mapping[str, Any] | None = None) -> dict[str, str]:
        """Server file / environment values, overridden by what the admin entered in Settings → WhatsApp."""
        cfg = self.cfg() if cfg is None else cfg
        creds = dict(self.credentials())
        if cfg.get("api_key_enc"):
            try:
                creds["WHATOMATE_API_KEY"] = crypto.decrypt(cfg["api_key_enc"], crypto.WHATSAPP) or ""
            except ValueError as exc:
                log.error("%s", exc)
                creds.pop("WHATOMATE_API_KEY", None)
        if cfg.get("business_number"):
            creds["WHATSAPP_BUSINESS_NUMBER"] = cfg["business_number"]
        if cfg.get("base_url"):
            creds["WHATOMATE_BASE_URL"] = cfg["base_url"]
        return creds

    def handle_inbound_webhook(self, raw_body: bytes, signature_header: str | None) -> WebhookResult:
        """A Whatomate delivery (STOP / START replies, 131047 failures), checked against the current WEBHOOK_SECRET.
        Without one in the server credentials a random-looking derived secret is in force, so everything is refused."""
        svc = self.service()
        if svc is None:
            return WebhookResult(503, "not_configured")
        return svc.handle_inbound_webhook(raw_body, signature_header)

    def business_number(self) -> str | None:
        raw = self._credentials().get("WHATSAPP_BUSINESS_NUMBER")
        try:
            return normalize_phone(raw) if raw else None
        except PhoneError:
            return None

    def public(self, cfg: Mapping[str, Any]) -> dict[str, Any]:
        """What GET returns: never the API key itself, only whether one is set and where it comes from."""
        file_key = bool(self.credentials().get("WHATOMATE_API_KEY"))
        creds = self._credentials(cfg)
        svc = self.service()
        business = creds.get("WHATSAPP_BUSINESS_NUMBER")
        try:
            business = normalize_phone(business) if business else None
        except PhoneError:
            business = None
        out = {k: v for k, v in cfg.items() if k != "api_key_enc"}
        return {**out, "configured": svc is not None, "problem": None if svc else self._svc_error,
                "api_key_set": bool(cfg.get("api_key_enc")) or file_key,
                "key_source": "settings" if cfg.get("api_key_enc") else ("server" if file_key else None),
                "business_number": business, "base_url": creds.get("WHATOMATE_BASE_URL") or DEFAULT_BASE_URL,
                "account": creds.get("WHATOMATE_ACCOUNT") or None,
                "available_types": [{"id": t["id"], "label": t["label"], "group": t["group"]} for t in EVENT_TYPES]}

    # -------------------------------------------------------------- events
    def on_event_created(self, event: Mapping[str, Any]) -> None:
        """Queue the event when WhatsApp is on and its type is chosen. Never blocks, never raises."""
        try:
            cfg = self.cfg()
            if cfg["enabled"] and cfg["recipients"] and event.get("type") in cfg["event_types"]:
                self._queue.put_nowait(dict(event))
        except queue.Full:
            log.warning("WhatsApp queue full: event %s not sent", event.get("id"))
        except Exception:  # noqa: BLE001 — a notification problem must never reach the event store
            log.exception("could not queue WhatsApp alert")

    def _snapshot(self, event_id: str) -> bytes | None:
        path = self.snapshot_path(event_id)
        try:
            if path is not None and path.is_file() and path.stat().st_size <= MAX_IMAGE_BYTES:
                return path.read_bytes()
        except OSError:
            log.warning("could not read the snapshot of %s", event_id)
        return None

    def process(self, event: Mapping[str, Any]) -> AlertReport | None:
        svc = self.service()
        if svc is None:
            log.warning("WhatsApp alert for %s not sent: %s", event.get("id"), self._svc_error)
            return None
        cfg = self.cfg()
        phones = []
        for r in cfg["recipients"]:
            consent_at = _parse_ts(r.get("consent_at"))
            if consent_at is not None:          # STOP replies stay in force: this never lifts an opt-out
                self.store.record_consent(r["phone"], f"settings:{r.get('consent_by') or 'admin'}", consent_at.timestamp())
                phones.append(r["phone"])
        if not phones:
            return None
        eid, cid = str(event.get("id")), str(event.get("camera_id"))
        snapshot = self._snapshot(eid)
        report = svc.send_alert(CameraEvent(
            event_id=eid, camera_id=cid, camera_name=self.camera_name(cid) or cid, event_type=str(event.get("type")),
            occurred_at=_parse_ts(event.get("ts")) or datetime.now(timezone.utc), recipients=tuple(phones),
            snapshot=snapshot))
        log.info("WhatsApp %s %s: %s %s", eid, event.get("type"), report.status,
                 ", ".join(f"{r.phone} {r.status}{f' via {r.route}' if r.route else ''}{f' ({r.reason})' if r.reason else ''}"
                           for r in report.recipients))
        return report

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="whatsapp-alerts", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=20)
            self._thread = None
        with self._svc_lock:
            if self._svc is not None:
                self._svc.client.close()
        self.store.close()

    def _run(self) -> None:
        next_housekeeping = time.monotonic() + HOUSEKEEPING_S
        while not self._stop.is_set():
            try:
                event = self._queue.get(timeout=1.0)
            except queue.Empty:
                event = None
            if event is not None:
                try:
                    self.process(event)
                except Exception:  # noqa: BLE001 — one bad event must not stop the worker
                    log.exception("WhatsApp alert for %s failed", event.get("id"))
            if time.monotonic() >= next_housekeeping:
                next_housekeeping = time.monotonic() + HOUSEKEEPING_S
                try:
                    if (svc := self.service()) is not None:
                        svc.run_pending()
                except Exception:  # noqa: BLE001
                    log.exception("WhatsApp housekeeping failed")

    # -------------------------------------------------------------- admin actions
    def _saved(self, raw_phone: Any) -> str:
        phone = parse_phone(raw_phone)
        if phone not in {r["phone"] for r in self.cfg()["recipients"]}:
            raise WhatsAppSettingsError({"phone": "save this number in the WhatsApp settings first"})
        return phone

    def send_test(self, raw_phone: Any) -> dict[str, Any]:
        """One free text message to a saved number. Only works inside the 24 h window (no template cost)."""
        phone = self._saved(raw_phone)
        svc = self.service()
        if svc is None:
            return {"ok": False, "window_open": None, "message_id": None, "error": self._svc_error}
        digits = self.business_number()
        business = f"+{digits}" if digits else "your business WhatsApp number"
        try:
            contact_id, window_open = svc.contact_and_window(phone)
            if not window_open:
                return {"ok": False, "window_open": False, "message_id": None,
                        "error": f"WhatsApp only allows free messages within 24 hours after this number last wrote to "
                                 f"{business}. Send \"Hi\" from {mask_phone(phone)} to {business}, then test again."}
            data = svc.client.send_text(contact_id, TEST_TEXT)
        except WhatomateError as exc:
            return {"ok": False, "window_open": None, "message_id": None, "error": redact_phones(str(exc))}
        message_id = data.get("message_id") or data.get("id")
        log.info("WhatsApp test message to %s sent (%s)", mask_phone(phone), message_id)
        return {"ok": True, "window_open": True, "message_id": str(message_id) if message_id else None, "error": None}

    def status(self) -> list[dict[str, Any]]:
        """Per saved number: is the free 24 h window open, when did the owner last write, opt-out state."""
        svc = self.service()
        out = []
        for r in self.cfg()["recipients"]:
            item: dict[str, Any] = {"phone": r["phone"], "window_open": None, "last_inbound_at": None,
                                    "consent": self.store.consent_state(r["phone"]), "error": None}
            if svc is None:
                item["error"] = self._svc_error
            else:
                try:
                    item["window_open"], item["last_inbound_at"] = svc.window_info(r["phone"])
                except WhatomateError as exc:
                    item["error"] = redact_phones(str(exc))
            out.append(item)
        return out

    def deliveries(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.store.list_alerts(limit)
        for row in rows:
            row["phone"] = mask_phone(row["phone"])
            for k in ("created_at", "updated_at"):
                row[k] = datetime.fromtimestamp(row[k], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return rows
