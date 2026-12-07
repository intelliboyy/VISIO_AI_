"""WhatsApp alert settings, read from the environment (fill it from a secret manager in production).

The API key, webhook secret and media signing key are excluded from repr() and never logged; ConfigError messages name the
variable, never its value.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_EVENT_TYPES = frozenset({"intrusion", "restricted_zone_intrusion", "person_detected", "vehicle_detected",
                                 "after_hours_motion", "camera_offline", "camera_online"})
REQUIRED_ENV = ("WHATOMATE_BASE_URL", "WHATOMATE_API_KEY", "CAMERA_ALERT_TEMPLATE", "PUBLIC_MEDIA_BASE_URL", "WEBHOOK_SECRET")
DEFAULT_AFTER_HOURS = "22:00-06:00"
MIN_SECRET_LEN = 16
MIN_MEDIA_TTL_S = 1800
DAY_S = 86400
_TEMPLATE_NAME = re.compile(r"[a-z0-9_]{1,512}")
_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class ConfigError(ValueError):
    pass


def _https(name: str, url: str, *, base: bool = True, allow_local_http: bool = False) -> str:
    parts = urlsplit(url.strip())
    local_http = allow_local_http and parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS
    if (parts.scheme != "https" and not local_http) or not parts.hostname or parts.username or parts.password \
            or parts.fragment or (base and parts.query):
        raise ConfigError(f"{name} must be an https:// address without credentials{', query' if base else ''} or fragment")
    return url.strip().rstrip("/") if base else url.strip()


def parse_after_hours(text: str) -> tuple[int, int] | None:
    """'22:00-06:00' -> (1320, 360) minutes after local midnight; '' or 'off' -> None (no after-hours motion alerts)."""
    text = (text or "").strip()
    if not text or text.lower() == "off":
        return None
    start, sep, end = text.partition("-")
    m1, m2 = _HHMM.fullmatch(start.strip()), _HHMM.fullmatch(end.strip())
    if not sep or not m1 or not m2 or start.strip() == end.strip():
        raise ConfigError("ALERT_AFTER_HOURS must look like 22:00-06:00 (or off)")
    return int(m1[1]) * 60 + int(m1[2]), int(m2[1]) * 60 + int(m2[2])


def _check_range(name: str, value: float, lo: float, hi: float) -> None:
    if isinstance(value, bool) or not lo <= value <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}")


@dataclass(frozen=True)
class Settings:
    base_url: str
    api_key: str = field(repr=False)
    webhook_secret: str = field(repr=False)
    template_name: str
    public_media_base_url: str
    account: str | None = None
    media_signing_key: str | None = field(default=None, repr=False)
    media_url_ttl_s: int = 3600
    public_app_base_url: str | None = None
    digest_template: str | None = None
    fallback_image_url: str | None = None
    timezone: str = "UTC"
    after_hours: tuple[int, int] | None = (22 * 60, 6 * 60)
    event_types: frozenset[str] = DEFAULT_EVENT_TYPES
    dedupe_s: int = 600
    cooldown_s: int = 300
    cap_per_hour: int = 10
    cap_per_day: int = 40
    timeout_s: float = 15.0
    max_attempts: int = 3
    db_path: str = "data/whatsapp_alerts.db"

    def __post_init__(self) -> None:
        set_ = lambda k, v: object.__setattr__(self, k, v)  # noqa: E731 — frozen dataclass normalisation
        set_("base_url", _https("WHATOMATE_BASE_URL", self.base_url, allow_local_http=True))
        if not self.api_key.startswith("whm_") or len(self.api_key) < 8 or any(c.isspace() for c in self.api_key):
            raise ConfigError("WHATOMATE_API_KEY must be a whm_... key")
        if len(self.webhook_secret) < MIN_SECRET_LEN:
            raise ConfigError(f"WEBHOOK_SECRET must be at least {MIN_SECRET_LEN} characters")
        if self.media_signing_key is not None and len(self.media_signing_key) < MIN_SECRET_LEN:
            raise ConfigError(f"MEDIA_URL_SIGNING_KEY must be at least {MIN_SECRET_LEN} characters")
        for name, value in (("CAMERA_ALERT_TEMPLATE", self.template_name), ("CAMERA_DIGEST_TEMPLATE", self.digest_template)):
            if value is not None and not _TEMPLATE_NAME.fullmatch(value):
                raise ConfigError(f"{name} must be a WhatsApp template name (a-z, 0-9, _)")
        set_("public_media_base_url", _https("PUBLIC_MEDIA_BASE_URL", self.public_media_base_url))
        if self.public_app_base_url:
            set_("public_app_base_url", _https("PUBLIC_APP_BASE_URL", self.public_app_base_url))
        if self.fallback_image_url:
            set_("fallback_image_url", _https("ALERT_FALLBACK_IMAGE_URL", self.fallback_image_url, base=False))
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigError("ALERT_TIMEZONE must be an IANA zone such as Asia/Kolkata") from exc
        if not self.event_types:
            raise ConfigError("ALERT_EVENT_TYPES must name at least one event type")
        _check_range("MEDIA_URL_TTL_S", self.media_url_ttl_s, MIN_MEDIA_TTL_S, 7 * DAY_S)
        _check_range("ALERT_DEDUPE_S", self.dedupe_s, 1, DAY_S)
        _check_range("ALERT_COOLDOWN_S", self.cooldown_s, 0, DAY_S)
        _check_range("ALERT_CAP_PER_HOUR", self.cap_per_hour, 1, 1000)
        _check_range("ALERT_CAP_PER_DAY", self.cap_per_day, self.cap_per_hour, 10000)
        _check_range("timeout_s", self.timeout_s, 1, 120)
        _check_range("max_attempts", self.max_attempts, 1, 10)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        def get(name: str) -> str:
            return (env.get(name) or "").strip()

        def num(name: str, default: int) -> int:
            raw = get(name)
            try:
                return int(raw) if raw else default
            except ValueError:
                raise ConfigError(f"{name} must be a whole number") from None

        missing = [name for name in REQUIRED_ENV if not get(name)]
        if missing:
            raise ConfigError("missing settings: " + ", ".join(missing))
        types = frozenset(t.strip() for t in get("ALERT_EVENT_TYPES").split(",") if t.strip())
        return cls(
            base_url=get("WHATOMATE_BASE_URL"), api_key=get("WHATOMATE_API_KEY"), webhook_secret=get("WEBHOOK_SECRET"),
            template_name=get("CAMERA_ALERT_TEMPLATE"), public_media_base_url=get("PUBLIC_MEDIA_BASE_URL"),
            account=get("WHATOMATE_ACCOUNT") or None, media_signing_key=get("MEDIA_URL_SIGNING_KEY") or None,
            media_url_ttl_s=num("MEDIA_URL_TTL_S", 3600), public_app_base_url=get("PUBLIC_APP_BASE_URL") or None,
            digest_template=get("CAMERA_DIGEST_TEMPLATE") or None, fallback_image_url=get("ALERT_FALLBACK_IMAGE_URL") or None,
            timezone=get("ALERT_TIMEZONE") or "UTC",
            after_hours=parse_after_hours(env.get("ALERT_AFTER_HOURS", DEFAULT_AFTER_HOURS)),
            event_types=types or DEFAULT_EVENT_TYPES, dedupe_s=num("ALERT_DEDUPE_S", 600),
            cooldown_s=num("ALERT_COOLDOWN_S", 300), cap_per_hour=num("ALERT_CAP_PER_HOUR", 10),
            cap_per_day=num("ALERT_CAP_PER_DAY", 40), db_path=get("WHATSAPP_ALERTS_DB") or "data/whatsapp_alerts.db",
        )
