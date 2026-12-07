"""Inbound webhook primitives: HMAC-SHA256 signature check on the RAW body and opt-out / opt-in keywords."""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from typing import Any, Mapping

MAX_WEBHOOK_BYTES = 256 * 1024
SIGNATURE_HEADER = "X-Webhook-Signature"
SIGNATURE_PREFIX = "sha256="
OPT_OUT_KEYWORDS = frozenset({"STOP", "STOP ALL", "STOPALL", "UNSUBSCRIBE", "OPT OUT", "OPTOUT", "CANCEL"})
OPT_IN_KEYWORDS = frozenset({"START", "SUBSCRIBE", "UNSTOP"})
_KEYWORD_MAX = 40
_PUNCT = re.compile(r"[^\w\s]")


@dataclass(frozen=True)
class WebhookResult:
    http_status: int
    action: str


def sign(raw_body: bytes, secret: str) -> str:
    """The header value the platform sends: 'sha256=<hex HMAC-SHA256 of the raw body>'."""
    return SIGNATURE_PREFIX + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()


def verify_signature(raw_body: bytes, header: str | None, secret: str) -> bool:
    """Constant-time check of X-Webhook-Signature against the raw bytes, before any JSON parsing."""
    if not header or not secret:
        return False
    value = header.strip()
    if not value.lower().startswith(SIGNATURE_PREFIX):
        return False
    given = value[len(SIGNATURE_PREFIX):].strip().lower().encode("ascii", "replace")
    return hmac.compare_digest(given, sign(raw_body, secret)[len(SIGNATURE_PREFIX):].encode())


def parse_keyword(text: Any) -> str | None:
    """'Stop!' -> 'STOP'. Only a short message that is nothing but the keyword counts ('please stop the camera' does not)."""
    if not isinstance(text, str) or len(text) > _KEYWORD_MAX:
        return None
    return " ".join(_PUNCT.sub(" ", text).upper().split()) or None


def text_content(data: Mapping[str, Any]) -> str | None:
    content = data.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, Mapping):
        for key in ("body", "text", "title"):
            if isinstance(content.get(key), str):
                return content[key]
    return None


def is_failed_status(event: str, data: Mapping[str, Any]) -> bool:
    """A delivery-failure notification for one of our outbound messages."""
    if not event.startswith("message.") or event == "message.incoming" or data.get("direction") == "inbound":
        return False
    return event.endswith("failed") or str(data.get("status") or "").lower() == "failed"
