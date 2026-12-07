"""Who may call what: authentication, roles, CSRF origin check, rate limits and the audit trail for every /api request.

One table (RULES) decides the minimum role per method + path; the first match wins and anything not listed needs
`viewer` to read and `admin` to change (secure default for new endpoints). Sessions are JWTs in HttpOnly SameSite=Strict
cookies (`vms_access` on every request, `vms_refresh` only for /api/v1/auth); API clients may send
`Authorization: Bearer <access token>` instead. VMS_AUTH=off disables all of it (tests of unrelated features only).
"""
from __future__ import annotations

import hmac
import ipaddress
import os
import re
from typing import Any

from fastapi import Request, WebSocket
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from . import tokens
from .ratelimit import RateLimiter
from .users import RANK, User

INTERNAL_HEADER = "x-visio-internal"        # in-process callers (desktop first-run setup): random per-process secret
SYSTEM_USER = User(username="system", name="System", role="admin", password_hash="", token_version=0)
ACCESS_COOKIE = "vms_access"
REFRESH_COOKIE = "vms_refresh"
_ID = r"[^/]+"

PUBLIC = [
    ("*", re.compile(r"^/api/v1/auth/(status|login|refresh|logout|setup|mobile-login|mobile-refresh)$")),
    ("*", re.compile(r"^/api/v1/license/(status|activate)$")),           # Demo edition: needed before anyone can sign in
    ("POST", re.compile(r"^/api/v1/internal/mediamtx-auth$")),          # checks itself: loopback (MediaMTX) only
]
RULES: list[tuple[set[str], re.Pattern[str], str]] = [
    ({"GET"}, re.compile(r"^/api/v1/(users|audit|departments)(/.*)?$"), "admin"),
    ({"GET", "PUT", "POST"}, re.compile(r"^/api/v1/(settings/notifications(/test)?|notifications/outbox|settings/whatsapp(/test|/status)?|notifications/whatsapp|settings/remote-access|remote/pairing)$"), "admin"),
    ({"POST"}, re.compile(r"^/api/v1/push/devices(/remove)?$"), "viewer"),         # a user's own phones
    ({"GET"}, re.compile(r"^/api/v1/events/export(\.zip|\.csv|/preview)$"), "operator"),
    ({"GET"}, re.compile(r"^/api/v1/(usb-devices|media-files|cameras/recent-sources)$"), "admin"),
    ({"GET"}, re.compile(r"^/api/v1/.*$"), "viewer"),
    ({"POST"}, re.compile(r"^/api/v1/auth/stream-token$"), "viewer"),
    ({"PUT"}, re.compile(r"^/api/v1/auth/me$"), "viewer"),
    ({"POST"}, re.compile(r"^/api/v1/analytics/(validate|sessions)$"), "operator"),
    ({"POST"}, re.compile(rf"^/api/v1/analytics/sessions/{_ID}/(pause|resume|stop)$"), "operator"),
    ({"PUT"}, re.compile(rf"^/api/v1/analytics/sessions/{_ID}/(display-set|cameras/{_ID}/(priority|config))$"), "operator"),
    ({"PATCH"}, re.compile(rf"^/api/v1/analytics/sessions/{_ID}/cameras$"), "operator"),
    ({"POST"}, re.compile(r"^/api/v1/events$"), "operator"),
    ({"PATCH"}, re.compile(rf"^/api/v1/events/{_ID}$"), "operator"),
    ({"PUT"}, re.compile(r"^/api/v1/system/gpus/selected$"), "operator"),
]
NOT_AUDITED = re.compile(r"^/api/v1/(auth/|internal/|analytics/validate$|settings/notifications/test$|cameras/normalize-url$)")   # auth + notify.test audit themselves; validate / normalize-url change nothing

SNAPSHOT_RE = re.compile(rf"^/api/v1/cameras/{_ID}/snapshot$")
TEST_CONN_RE = re.compile(r"^/api/v1/cameras/test-connection$")
snapshot_limit = RateLimiter(60, 60.0)              # full-resolution snapshots per user per minute
test_conn_limit = RateLimiter(10, 60.0)             # connection tests (network probes) per user per minute
NOTIFY_TEST_RE = re.compile(r"^/api/v1/settings/notifications/test$")
notify_test_limit = RateLimiter(5, 60.0)            # SMTP test mails per user per minute
WHATSAPP_TEST_RE = re.compile(r"^/api/v1/settings/whatsapp/test$")
whatsapp_test_limit = RateLimiter(5, 60.0)          # WhatsApp test messages per user per minute


def auth_enabled(app: Any) -> bool:
    flag = getattr(app.state, "auth_enabled", None)
    return (os.environ.get("VMS_AUTH", "on") != "off") if flag is None else bool(flag)


def error(status: int, code: str, message: str, headers: dict[str, str] | None = None, **details: Any) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "details": details}}, status_code=status, headers=headers)


def required_role(method: str, path: str) -> str:
    for methods, pattern, role in RULES:
        if method in methods and pattern.match(path):
            return role
    return "viewer" if method in ("GET", "HEAD", "OPTIONS") else "admin"


def is_public(method: str, path: str) -> bool:
    return any((m == "*" or m == method) and p.match(path) for m, p in PUBLIC)


def client_ip(request: Request | WebSocket) -> str:
    """The caller's address. Behind the local Next.js dev proxy (a loopback peer) the first X-Forwarded-For is used."""
    peer = request.client.host if request.client else ""
    xff = request.headers.get("x-forwarded-for", "")
    if xff and is_loopback(peer):
        return xff.split(",")[0].strip()
    return peer


def is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return ip in ("localhost", "testclient")          # Starlette's TestClient peer name


def user_from_token(app: Any, token: str | None, kind: str = "access") -> User | None:
    claims = tokens.verify(token, kind) if token else None
    if not claims:
        return None
    user = app.state.users.get(claims["sub"])
    if not user or not user.enabled or user.token_version != claims.get("ver"):
        return None
    return user


def token_from(request: Request | WebSocket) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(ACCESS_COOKIE)


def same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True                                      # non-browser client, or same-origin GET-like navigation
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return re.sub(r"^https?://", "", origin).rstrip("/").lower() == host.lower()


def audit_action(method: str, path: str) -> tuple[str, str | None]:
    """('camera.update', 'CAM-001') style name + target from the request."""
    parts = path.removeprefix("/api/v1/").split("/")
    noun = {"cameras": "camera", "analytics": "session", "events": "event", "users": "user", "departments": "department", "profile": "profile",
            "system": "system", "media-files": "media"}.get(parts[0], parts[0])
    verb = {"POST": "create", "PUT": "update", "PATCH": "update", "DELETE": "delete"}.get(method, method.lower())
    target = None
    if parts[0] == "analytics" and len(parts) >= 3:
        target = parts[2]
        if len(parts) == 4 and parts[3] in ("pause", "resume", "stop"):
            verb = parts[3]
        elif len(parts) > 3:
            verb = "update"
    elif parts[0] == "analytics" and len(parts) == 2 and parts[1] == "sessions":
        verb = "start"
    elif parts[0] == "cameras" and len(parts) >= 2:
        if parts[1] in ("bulk", "test-connection"):
            verb = parts[1].replace("-", "_")
        else:
            target = parts[1]
    elif parts[0] == "events" and len(parts) >= 2:
        target, verb = parts[1], ("acknowledge" if method == "PATCH" else verb)
    elif parts[0] == "system":
        noun, verb = f"system.{parts[1]}" if len(parts) > 1 else "system", verb
    elif len(parts) >= 2:
        target = parts[1]
    return f"{noun}.{verb}", target


LICENSE_EXEMPT = re.compile(r"^/api/v1/(auth/status|license/(status|activate))$")


def license_block(app: Any, path: str) -> JSONResponse | None:
    """Demo edition: nothing works without an active licence. Checked before sign-in, on every /api call."""
    lic = getattr(app.state, "license", None)
    if lic is None or not lic.enabled:
        return None
    state = lic.check()                                  # also locks at expiry, even if the watchdog is late
    if LICENSE_EXEMPT.match(path):
        return None
    if state == "active":
        if getattr(app.state, "services_ready", None) is False:      # key just accepted, services still starting
            return error(503, "STARTING", "The software is starting. Try again in a few seconds.")
        return None
    if state == "locked":
        return error(403, "LICENSE_LOCKED", "The trial has ended and this copy is permanently locked.")
    return error(403, "LICENSE_REQUIRED", "Enter a licence key to use this copy.")


def license_blocks_socket(app: Any) -> bool:
    lic = getattr(app.state, "license", None)
    return bool(lic and lic.enabled and lic.check() != "active")


class AccessMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        path, method = request.url.path, request.method
        if path.startswith("/api/") and (blocked := license_block(request.app, path)):
            return blocked
        if not path.startswith("/api/") or not auth_enabled(request.app):
            return await call_next(request)
        app = request.app
        request.state.user = user_from_token(app, token_from(request))
        internal = request.headers.get(INTERNAL_HEADER)
        expected = getattr(app.state, "internal_token", None)
        if internal and expected and hmac.compare_digest(internal, expected) and is_loopback(client_ip(request)):
            request.state.user = SYSTEM_USER                # same process only; audited as "system"
        elif internal:
            return error(403, "FORBIDDEN", "invalid internal credential")
        if method not in ("GET", "HEAD", "OPTIONS") and not same_origin(request):
            return error(403, "CSRF_ORIGIN", "request from another site refused")
        if is_public(method, path):
            return await call_next(request)
        user = request.state.user
        if user is not SYSTEM_USER and app.state.users.needs_setup():
            return error(401, "SETUP_REQUIRED", "create the administrator account first")
        if user is None:
            return error(401, "UNAUTHENTICATED", "sign in required")
        need = required_role(method, path)
        if RANK[user.role] < RANK[need]:
            return error(403, "FORBIDDEN", f"requires the {need} role", required_role=need, role=user.role)
        for pattern, limiter in ((SNAPSHOT_RE, snapshot_limit), (TEST_CONN_RE, test_conn_limit), (NOTIFY_TEST_RE, notify_test_limit),
                                 (WHATSAPP_TEST_RE, whatsapp_test_limit)):
            if pattern.match(path) and (wait := limiter.check(f"{user.username}:{pattern.pattern}")):
                return error(429, "RATE_LIMITED", "too many requests; try again shortly", headers={"Retry-After": str(int(wait) + 1)},
                             retry_after_s=round(wait, 1))
        response = await call_next(request)
        if method not in ("GET", "HEAD", "OPTIONS") and not NOT_AUDITED.match(path):
            action, target = audit_action(method, path)
            target = getattr(request.state, "audit_target", None) or target     # handlers name what they created
            app.state.audit.record(action, user.username, role=user.role, target=target, ip=client_ip(request),
                                   details=getattr(request.state, "audit_details", None),
                                   outcome="ok" if response.status_code < 400 else f"failed ({response.status_code})")
        return response


def websocket_user(ws: WebSocket) -> tuple[User | None, str | None]:
    """(user, None) when the handshake may proceed; (None, reason) otherwise. Token: cookie, Bearer or ?token=."""
    app = ws.app
    if license_blocks_socket(app):
        return None, "licence required or expired"
    if not auth_enabled(app):
        return None, None
    if app.state.users.needs_setup():
        return None, "setup required"
    user = user_from_token(app, token_from(ws) or ws.query_params.get("token"))
    return (user, None) if user else (None, "sign in required")
