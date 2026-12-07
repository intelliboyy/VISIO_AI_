"""Camera credentials at rest: Fernet (AES-128-CBC + HMAC-SHA256) with a key derived from the master secret.
Encrypted values are stored as "enc:v1:<token>"; plain values (files from older versions) are read as-is and encrypted
on the next save."""
from __future__ import annotations

import base64

from cryptography.fernet import Fernet, InvalidToken

from .keys import derive

PREFIX = "enc:v1:"
CAMERA = "camera-credentials"
RECENT = "recent-sources"          # remembered camera links (they carry passwords); also its own key
SMTP = "smtp-credentials"          # separate key: a camera-credential token never opens an SMTP password and vice versa
WHATSAPP = "whatsapp-credentials"  # Whatomate API key (Settings → WhatsApp)
TUNNEL = "tunnel-token"            # Cloudflare Tunnel token (Settings → Remote access)
_LABEL = {SMTP: "SMTP password", WHATSAPP: "WhatsApp API key", TUNNEL: "tunnel token", RECENT: "remembered camera link"}


def _fernet(purpose: str = CAMERA) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(derive(purpose)))


def encrypt(value: str | None, purpose: str = CAMERA) -> str | None:
    if value is None or value == "" or value.startswith(PREFIX):
        return value
    return PREFIX + _fernet(purpose).encrypt(value.encode()).decode()


def decrypt(value: str | None, purpose: str = CAMERA) -> str | None:
    if not value or not value.startswith(PREFIX):
        return value
    try:
        return _fernet(purpose).decrypt(value[len(PREFIX):].encode()).decode()
    except InvalidToken as exc:
        label = _LABEL.get(purpose, "camera credentials")
        raise ValueError(f"{label} cannot be decrypted (secret key changed?)") from exc


def is_encrypted(value: str | None) -> bool:
    return bool(value) and value.startswith(PREFIX)  # type: ignore[union-attr]
