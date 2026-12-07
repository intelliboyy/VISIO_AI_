"""Snapshot checks for WhatsApp (JPEG/PNG, at most 5 MB) and signed public URLs for template header images.

Meta fetches a template's header image asynchronously, so the URL must stay valid for at least 30 minutes. The URL is
`<PUBLIC_MEDIA_BASE_URL>/events/<event_id>.<ext>?expires=<unix>&signature=<hex>`, with signature = HMAC-SHA256(key,
"<path>\\n<expires>"). Whatever serves PUBLIC_MEDIA_BASE_URL checks it with verify_media_signature().
"""
from __future__ import annotations

import hashlib
import hmac
from urllib.parse import urlencode

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MIN_URL_TTL_S = 30 * 60
_JPEG, _PNG = b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"


class MediaError(ValueError):
    meta_code: int | None = None


def sniff_image(data: bytes) -> tuple[str, str]:
    """(mime type, extension) from the file's magic bytes; raises MediaError for anything WhatsApp would reject."""
    if not data:
        raise MediaError("snapshot is empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise MediaError(f"snapshot is {len(data) / 1048576:.1f} MB; WhatsApp accepts at most 5 MB")
    if data.startswith(_JPEG):
        return "image/jpeg", "jpg"
    if data.startswith(_PNG):
        return "image/png", "png"
    raise MediaError("snapshot must be a JPEG or PNG image")


def _signature(path: str, expires: int, key: str) -> str:
    return hmac.new(key.encode(), f"{path}\n{expires}".encode(), hashlib.sha256).hexdigest()


def sign_media_url(base_url: str, path: str, key: str, *, now: float, ttl_s: int) -> str:
    if ttl_s < MIN_URL_TTL_S:
        raise MediaError("signed media URLs must stay valid for at least 30 minutes")
    if not path.startswith("/"):
        raise MediaError("media path must start with /")
    expires = int(now + ttl_s)
    return f"{base_url.rstrip('/')}{path}?{urlencode({'expires': expires, 'signature': _signature(path, expires, key)})}"


def verify_media_signature(path: str, expires: str, signature: str, key: str, *, now: float) -> bool:
    try:
        exp = int(expires)
    except (TypeError, ValueError):
        return False
    if exp < now:
        return False
    given = str(signature or "").lower().encode("ascii", "replace")
    return hmac.compare_digest(given, _signature(path, exp, key).encode())
