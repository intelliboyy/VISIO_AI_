"""Licence keys: an Ed25519-signed token that the vendor issues per site.

key = base64url(payload JSON) "." base64url(signature over those payload bytes)
payload = {"v": 1, "kid": unique id, "site": text, "edition": "demo", "duration_s": run time from activation,
           "valid_until": epoch seconds after which the key is dead (caps any reset trick)}

Only the PUBLIC key is in the product (pubkey.py); the private key never leaves the vendor (tools/license_issue.py).
Pure functions: no I/O, no clock reads (the caller passes `now`), so they are unit-testable.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_KEY_CHARS = 2000


class LicenseError(Exception):
    """A key or state problem. `code` is stable for the API/UI, `message` is for people."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class LicenseKey:
    kid: str
    site: str
    edition: str
    duration_s: int
    valid_until: float


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def parse_key(token: str, public_key_b64: str, edition: str, now: float) -> LicenseKey:
    """Check signature, edition and validity window. Raises LicenseError with a specific code."""
    token = "".join((token or "").split())            # pasted keys often carry line breaks / spaces
    if not token or len(token) > MAX_KEY_CHARS or token.count(".") != 1:
        raise LicenseError("KEY_MALFORMED", "That is not a Visio-IT licence key.")
    body, sig = token.split(".")
    try:
        payload_bytes, signature = b64u_decode(body), b64u_decode(sig)
    except Exception:  # noqa: BLE001 — any decoding problem is just "malformed"
        raise LicenseError("KEY_MALFORMED", "That is not a Visio-IT licence key.") from None
    try:
        Ed25519PublicKey.from_public_bytes(b64u_decode(public_key_b64)).verify(signature, payload_bytes)
    except (InvalidSignature, ValueError):
        raise LicenseError("KEY_INVALID", "This licence key is not valid.") from None
    try:
        data = json.loads(payload_bytes)
        key = LicenseKey(kid=str(data["kid"]), site=str(data.get("site", ""))[:80], edition=str(data["edition"]),
                         duration_s=int(data["duration_s"]), valid_until=float(data["valid_until"]))
    except (ValueError, KeyError, TypeError):
        raise LicenseError("KEY_MALFORMED", "That is not a Visio-IT licence key.") from None
    if key.edition != edition:
        raise LicenseError("KEY_EDITION", f"This key is for the '{key.edition}' edition, not '{edition}'.")
    if key.duration_s <= 0 or not key.kid:
        raise LicenseError("KEY_MALFORMED", "That is not a Visio-IT licence key.")
    if now >= key.valid_until:
        raise LicenseError("KEY_EXPIRED", "This licence key can no longer be used. Ask Visio-IT for a new one.")
    return key
