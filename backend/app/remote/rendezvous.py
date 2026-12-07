"""How a paired phone finds this PC again after its tunnel address changed (a free quick tunnel gets a new one at every
start), without a server of ours.

The PC posts the current address to a topic on ntfy.sh (a free public message service; VMS_NTFY_URL). Topic name and
encryption key are both derived from the pairing key, which only this PC and the phones that scanned its QR code have.
The message is AES-256-GCM encrypted and authenticated, so the service sees no address and nobody else can plant one.
The app on the phone (mobile_flutter/lib/rendezvous.dart) implements the same format.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger("remote.rendezvous")

NTFY_URL = "https://ntfy.sh"
KEY_BYTES = 32


def base_url() -> str:
    return (os.environ.get("VMS_NTFY_URL") or NTFY_URL).rstrip("/")


def topic(key: bytes) -> str:
    return "vms" + hashlib.sha256(b"topic" + key).hexdigest()[:32]


def _cipher(key: bytes) -> AESGCM:
    return AESGCM(hashlib.sha256(b"enc" + key).digest())


def seal(key: bytes, url: str, now: float) -> str:
    """base64url(nonce[12] + ciphertext + tag) of {"url", "ts"}; the topic is the associated data."""
    nonce = secrets.token_bytes(12)
    plain = json.dumps({"url": url, "ts": int(now)}).encode()
    return base64.urlsafe_b64encode(nonce + _cipher(key).encrypt(nonce, plain, topic(key).encode())).decode()


def open_message(key: bytes, message: str) -> dict:
    raw = base64.urlsafe_b64decode(message)
    return json.loads(_cipher(key).decrypt(raw[:12], raw[12:], topic(key).encode()))


async def publish(key: bytes, url: str, now: float, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    try:
        async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
            response = await client.post(f"{base_url()}/{topic(key)}", content=seal(key, url, now))
        if response.status_code == 200:
            return True
        log.warning("address not published: HTTP %d", response.status_code)
    except httpx.HTTPError as exc:
        log.warning("address not published: %s", type(exc).__name__)
    return False
