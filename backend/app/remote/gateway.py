"""The only part of the backend a tunnel may reach: what the phone app needs, nothing else.

It listens on its own loopback port (tunnel.py) and wraps the main app. Every request is checked against ALLOWED and
rewritten before it is passed on, because through a tunnel the TCP peer is always 127.0.0.1 and the headers are the
caller's own:
* the client address becomes Cloudflare's CF-Connecting-IP and is never loopback, so nobody outside counts as "this
  computer" (first-run setup, MediaMTX authentication, the internal credential);
* forwarding headers, the internal credential header and cookies are removed (the app signs in with Bearer tokens, so a
  web page cannot ride on a browser session);
* nothing is served while sign-in is switched off, request bodies are capped and each address is rate limited.
"""
from __future__ import annotations

import ipaddress
import re
from typing import Any, Awaitable, Callable

from ..security.access import INTERNAL_HEADER, auth_enabled, error
from ..security.ratelimit import RateLimiter

_EVENT = r"/api/v1/events/EVT-\d{6,}"
ALLOWED: list[tuple[str, re.Pattern[str]]] = [(method, re.compile(path)) for method, path in (
    ("GET", r"/api/v1/auth/(status|me)"),
    ("POST", r"/api/v1/auth/(mobile-login|mobile-refresh)"),
    ("GET", r"/api/v1/cameras"),
    ("GET", r"/api/v1/events(/stats)?"),
    ("POST", r"/api/v1/events"),                                  # field report from the app (operator and above)
    ("GET", _EVENT + r"(/snapshot|/clip)?"),
    ("PATCH", _EVENT),                                            # acknowledge (operator and above)
    ("POST", r"/api/v1/push/devices(/remove)?"),
)]
MAX_BODY = 13 * 1024 * 1024                                       # a field-report photo is at most 12 MB
UNKNOWN_CLIENT = "192.0.2.1"                                      # documentation address: remote, identity unknown
DROPPED = {b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto", b"forwarded", b"x-real-ip", b"cookie",
           INTERNAL_HEADER.encode()}

REMOTE_SCOPE = "vms.remote"              # set on every request that came through this gateway
# A camera as seen from outside: its state, never where it is on the site's network (addresses, devices, file names).
REMOTE_CAMERA_FIELDS = ("id", "name", "source_type", "group", "area", "enabled", "status", "status_reason",
                        "resolution", "fps", "last_seen")
_ADDRESS = re.compile(r"\b[a-z]+://\S+|\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b", re.I)

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


def allowed(method: str, path: str) -> bool:
    return any(method == m and pattern.fullmatch(path) for m, pattern in ALLOWED)


def remote_address(raw: str) -> str:
    try:
        ip = ipaddress.ip_address(raw.strip())
    except ValueError:
        return UNKNOWN_CLIENT
    return UNKNOWN_CLIENT if ip.is_loopback or ip.is_unspecified else str(ip)


def remote_camera(camera: dict[str, Any]) -> dict[str, Any]:
    out = {k: camera.get(k) for k in REMOTE_CAMERA_FIELDS}
    if out["status_reason"]:
        out["status_reason"] = _ADDRESS.sub("the camera", str(out["status_reason"]))
    return out


class _TooLarge(Exception):
    pass


class RemoteGateway:
    def __init__(self, app: Any, per_minute: int = 600) -> None:
        self.app = app
        self.limit = RateLimiter(per_minute, 60.0)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":                          # no live channel from outside
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return

        async def refuse(status: int, code: str, message: str) -> None:
            await error(status, code, message)(scope, receive, send)

        headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or [])
        values = {k.lower(): v.decode("latin-1") for k, v in headers}
        ip = remote_address(values.get(b"cf-connecting-ip", ""))
        if not allowed(scope["method"], scope["path"]):
            await refuse(404, "NOT_FOUND", "not available remotely")
            return
        if not auth_enabled(self.app):
            await refuse(503, "REMOTE_UNAVAILABLE", "remote access needs sign-in to be switched on")
            return
        if self.limit.check(ip):
            await refuse(429, "RATE_LIMITED", "too many requests; try again shortly")
            return
        declared = values.get(b"content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY:
            await refuse(413, "PAYLOAD_TOO_LARGE", "request is too large")
            return
        received, started = 0, False

        async def capped_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            received += len(message.get("body") or b"")
            if received > MAX_BODY:
                raise _TooLarge
            return message

        async def tracking_send(message: dict[str, Any]) -> None:
            nonlocal started
            started = True
            await send(message)

        inner = {**scope, "app": self.app, "client": (ip, 0), REMOTE_SCOPE: True,
                 "headers": [(k, v) for k, v in headers if k.lower() not in DROPPED]}
        try:
            await self.app(inner, capped_receive, tracking_send)
        except _TooLarge:
            if not started:
                await refuse(413, "PAYLOAD_TOO_LARGE", "request is too large")
