"""JWT (HS256) tokens. access: 15 min, sent as HttpOnly cookie on every request; refresh: 30 days, HttpOnly cookie
limited to /api/v1/auth, revoked by bumping the user's token_version (logout everywhere, role change, password reset,
disable); stream: 10 min, readable by the page, sent to MediaMTX for WHEP playback from other computers."""
from __future__ import annotations

import time
import uuid
from typing import Any

import jwt

from .keys import derive

ISSUER = "visio-it-vms"
ACCESS_S = 15 * 60
REFRESH_S = 30 * 24 * 3600
STREAM_S = 10 * 60


def _key() -> bytes:
    return derive("jwt")


def issue(kind: str, username: str, role: str, version: int, ttl_s: int | None = None) -> str:
    now = int(time.time())
    ttl = ttl_s or {"access": ACCESS_S, "refresh": REFRESH_S, "stream": STREAM_S}[kind]
    claims = {"iss": ISSUER, "sub": username, "role": role, "ver": version, "typ": kind, "iat": now, "exp": now + ttl,
              "jti": uuid.uuid4().hex}
    return jwt.encode(claims, _key(), algorithm="HS256")


def verify(token: str, kind: str) -> dict[str, Any] | None:
    """Claims when valid, unexpired and of the expected kind; None otherwise."""
    try:
        claims = jwt.decode(token, _key(), algorithms=["HS256"], issuer=ISSUER, options={"require": ["exp", "sub", "typ"]})
    except jwt.PyJWTError:
        return None
    return claims if claims.get("typ") == kind else None
