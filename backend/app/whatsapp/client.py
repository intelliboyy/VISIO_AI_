"""Whatomate REST client: X-API-Key auth, the {status, data | message} envelope, a 200 req / 60 s limiter and retries.

Retries: 429 and 5xx, up to `max_attempts` in total (Retry-After honoured, otherwise exponential backoff with jitter).
Connection failures before the request left are retried too. A timeout AFTER a POST was sent is not retried: the platform
may have accepted it, and a second try would deliver the alert twice. Any other 4xx is raised at once.
Redirects are not followed, so the API key is never sent to another host.
"""
from __future__ import annotations

import email.utils
import json
import logging
import random
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx

from .config import Settings
from .phone import install_log_redaction, redact_phones

log = logging.getLogger("whatsapp.client")

RE_ENGAGEMENT = 131047                       # Meta: free-form message outside the 24 h service window
RATE_LIMIT, RATE_WINDOW_S = 200, 60.0
BACKOFF_BASE_S, BACKOFF_CAP_S, RETRY_AFTER_CAP_S = 1.0, 30.0, 60.0
ERROR_TEXT_MAX = 300
USER_AGENT = "vms-whatsapp-alerts/1.0"
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_META_CODE_IN_TEXT = re.compile(r"(?<!\d)(1\d{5})(?!\d)")
_CODE_KEYS = ("meta_error_code", "whatsapp_error_code", "error_code")
_TEXT_KEYS = ("message", "error", "error_message", "detail", "details", "reason", "title")


class WhatomateError(Exception):
    """`transient`: the same request may be tried again later (not reached, rate limited, server error) without a risk
    of delivering twice."""

    def __init__(self, message: str, *, status: int | None = None, meta_code: int | None = None,
                 transient: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.meta_code = meta_code
        self.transient = transient


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def extract_meta_code(obj: Any, _depth: int = 0) -> int | None:
    """The Meta/WhatsApp error code in an API or webhook body: an explicit *_error_code field, error.code, or a six-digit
    1xxxxx code inside an error text such as '(#131047) Re-engagement message'."""
    if _depth > 4:
        return None
    if isinstance(obj, list):
        return next((c for c in (extract_meta_code(i, _depth + 1) for i in obj[:10]) if c is not None), None)
    if not isinstance(obj, Mapping):
        return None
    for key in _CODE_KEYS:
        if (code := _as_int(obj.get(key))) is not None:
            return code
    if isinstance(obj.get("error"), Mapping) and (code := _as_int(obj["error"].get("code"))) is not None:
        return code
    for key, value in obj.items():
        if isinstance(value, str) and key in _TEXT_KEYS and (m := _META_CODE_IN_TEXT.search(value)):
            return int(m.group(1))
        if isinstance(value, (Mapping, list)) and (code := extract_meta_code(value, _depth + 1)) is not None:
            return code
    return None


def safe_id(value: str) -> str:
    """Contact ids go into URL paths; anything but a plain id is refused."""
    if not _SAFE_ID.fullmatch(str(value)):
        raise WhatomateError("invalid contact id")
    return str(value)


def _body(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return None


def _error_from(resp: httpx.Response) -> WhatomateError:
    body = _body(resp)
    message = body.get("message") if isinstance(body, Mapping) else None
    text = str(message) if message else ("unexpected response" if resp.is_success else resp.reason_phrase or "error")
    text = redact_phones(" ".join(text.split()))[:ERROR_TEXT_MAX]
    return WhatomateError(f"HTTP {resp.status_code}: {text}", status=resp.status_code, meta_code=extract_meta_code(body),
                          transient=resp.status_code == 429 or resp.status_code >= 500)


def _unwrap(resp: httpx.Response) -> Any:
    body = _body(resp)
    if resp.is_success and isinstance(body, Mapping) and body.get("status") == "success":
        return body.get("data")
    raise _error_from(resp)


def _retry_after(resp: httpx.Response) -> float | None:
    raw = (resp.headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return min(float(raw), RETRY_AFTER_CAP_S)
    try:
        when = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    return min(max(when.timestamp() - time.time(), 0.0), RETRY_AFTER_CAP_S)


def _mapping(data: Any) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise WhatomateError("unexpected response from Whatomate")
    return data


class RateLimiter:
    """Sliding window: at most `limit` requests in any `window_s` (Whatomate: 200 per 60 s per key)."""

    def __init__(self, limit: int, window_s: float, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self._limit, self._window, self._clock, self._sleep = limit, window_s, clock, sleep
        self._stamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._clock()
                while self._stamps and now - self._stamps[0] >= self._window:
                    self._stamps.popleft()
                if len(self._stamps) < self._limit:
                    self._stamps.append(now)
                    return
                wait = self._window - (now - self._stamps[0])
            self._sleep(max(wait, 0.01))


class WhatomateClient:
    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 rng: Callable[[], float] = random.random) -> None:
        install_log_redaction()
        self._max_attempts = settings.max_attempts
        self._sleep, self._rng = sleep, rng
        self._limiter = RateLimiter(RATE_LIMIT, RATE_WINDOW_S, clock, sleep)
        self._http = httpx.Client(
            base_url=settings.base_url, transport=transport, timeout=settings.timeout_s, follow_redirects=False,
            headers={"X-API-Key": settings.api_key, "Accept": "application/json", "User-Agent": USER_AGENT})

    def close(self) -> None:
        self._http.close()

    def _backoff(self, attempt: int) -> float:
        return min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** (attempt - 1)) * (0.5 + self._rng() / 2)

    def _request(self, method: str, path: str, *, idempotent: bool, **kwargs: Any) -> Any:
        for attempt in range(1, self._max_attempts + 1):
            self._limiter.acquire()
            try:
                resp = self._http.request(method, path, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                error = WhatomateError(f"could not reach Whatomate ({type(exc).__name__})", transient=True)
                delay = self._backoff(attempt)
            except httpx.TransportError as exc:
                error = WhatomateError(f"Whatomate request failed ({type(exc).__name__})", transient=idempotent)
                if not idempotent:
                    raise error from exc
                delay = self._backoff(attempt)
            else:
                if resp.status_code != 429 and resp.status_code < 500:
                    return _unwrap(resp)
                error = _error_from(resp)
                wait = _retry_after(resp) if resp.status_code == 429 else None
                delay = wait + self._rng() / 4 if wait is not None else self._backoff(attempt)
            if attempt == self._max_attempts:
                raise error
            log.warning("Whatomate %s %s: %s; retry %d of %d in %.1f s", method, path, error, attempt,
                        self._max_attempts - 1, delay)
            self._sleep(delay)
        raise AssertionError("unreachable")

    # ------------------------------------------------------------------ endpoints
    def search_contacts(self, phone: str) -> list[Mapping[str, Any]]:
        data = self._request("GET", "/api/contacts", idempotent=True, params={"search": phone})
        items = data.get("contacts") if isinstance(data, Mapping) else data      # data.contacts[] or data[]
        return [c for c in items if isinstance(c, Mapping)] if isinstance(items, list) else []

    def create_contact(self, phone: str, name: str) -> str:
        data = _mapping(self._request("POST", "/api/contacts", idempotent=False, json={"phone_number": phone, "name": name}))
        if not data.get("id"):
            raise WhatomateError("contact created but no id returned")
        return safe_id(str(data["id"]))

    def get_contact(self, contact_id: str) -> Mapping[str, Any]:
        return _mapping(self._request("GET", f"/api/contacts/{safe_id(contact_id)}", idempotent=True))

    def send_media(self, contact_id: str, content: bytes, mime: str, filename: str, caption: str,
                   account: str | None = None) -> Mapping[str, Any]:
        form = {"contact_id": safe_id(contact_id), "type": "image", "caption": caption}
        if account:
            form["whatsapp_account"] = account
        return _mapping(self._request("POST", "/api/messages/media", idempotent=False, data=form,
                                      files={"file": (filename, content, mime)}))

    def send_text(self, contact_id: str, body: str) -> Mapping[str, Any]:
        return _mapping(self._request("POST", f"/api/contacts/{safe_id(contact_id)}/messages", idempotent=False,
                                      json={"type": "text", "content": {"body": body}}))

    def send_template(self, phone: str, template_name: str, *, params: Mapping[str, str],
                      header_media_url: str | None = None, button_params: Mapping[str, str] | None = None,
                      account: str | None = None) -> Mapping[str, Any]:
        body: dict[str, Any] = {"phone_number": phone, "template_name": template_name, "template_params": dict(params)}
        if header_media_url:
            body["header_media_url"] = header_media_url
        if button_params:
            body["button_params"] = dict(button_params)
        if account:
            body["account_name"] = account
        return _mapping(self._request("POST", "/api/messages/template", idempotent=False, json=body))

    def send_template_upload(self, phone: str, template_name: str, *, params: Mapping[str, str], content: bytes,
                             mime: str, filename: str, button_params: Mapping[str, str] | None = None,
                             account: str | None = None) -> Mapping[str, Any]:
        """The template with its IMAGE header uploaded in the request (multipart `header_file`): no public URL needed.
        The params travel as JSON strings, as Whatomate's multipart handler expects them."""
        form = {"phone_number": phone, "template_name": template_name, "template_params": json.dumps(dict(params)),
                "header_media_filename": filename}
        if button_params:
            form["button_params"] = json.dumps(dict(button_params))
        if account:
            form["account_name"] = account
        return _mapping(self._request("POST", "/api/messages/template", idempotent=False, data=form,
                                      files={"header_file": (filename, content, mime)}))

    def register_webhook(self, name: str, url: str, events: Sequence[str], secret: str,
                         headers: Mapping[str, str] | None = None) -> Mapping[str, Any]:
        body = {"name": name, "url": url, "events": list(events), "headers": dict(headers or {}), "secret": secret}
        return _mapping(self._request("POST", "/api/webhooks", idempotent=False, json=body))
