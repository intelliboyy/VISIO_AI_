"""Sign-in, users, audit log and the MediaMTX playback check (security baseline).

First start: no administrator exists → every protected call answers 401 SETUP_REQUIRED and the UI shows "create the
administrator account"; that request is accepted only from this computer (loopback), so a stranger on the network
cannot claim a fresh server.
"""
from __future__ import annotations

import csv
import io
import time
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from .security import tokens
from .security.access import ACCESS_COOKIE, REFRESH_COOKIE, client_ip, error, is_loopback, user_from_token
from .security.departments import DepartmentError
from .security.ratelimit import RateLimiter
from .security.routing import EVENT_TYPES, access_summary
from .security.users import _UNSET, User, UserError

router = APIRouter(prefix="/api/v1")

login_ip_limit = RateLimiter(20, 300.0)            # attempts per address per 5 min
login_fail_limit = RateLimiter(5, 900.0)           # failed attempts per username per 15 min → locked for the rest


def _users(request: Request):
    return request.app.state.users


def _audit(request: Request):
    return request.app.state.audit


def _secure(request: Request) -> bool:
    return (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"


def _set_session(request: Request, response: Response, user: User) -> None:
    secure = _secure(request)
    response.set_cookie(ACCESS_COOKIE, tokens.issue("access", user.username, user.role, user.token_version),
                        max_age=tokens.ACCESS_S, httponly=True, samesite="strict", secure=secure, path="/")
    response.set_cookie(REFRESH_COOKIE, tokens.issue("refresh", user.username, user.role, user.token_version),
                        max_age=tokens.REFRESH_S, httponly=True, samesite="strict", secure=secure, path="/api/v1/auth")


def _clear_session(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/api/v1/auth")


def _me(user: User, request: Request) -> dict[str, Any]:
    return {**user.public(), **access_summary(user, request.app.state.departments.by_id()), "access_expires_in": tokens.ACCESS_S}


def _user_error(exc: UserError) -> JSONResponse:
    details = {"fields": {exc.field: exc.message}} if exc.field else {}
    return error(exc.status, exc.code, exc.message, **details)


# ------------------------------------------------------------------ session
@router.get("/auth/status")
def auth_status(request: Request) -> dict[str, Any]:
    from .security.access import auth_enabled
    user = getattr(request.state, "user", None)
    return {"auth_enabled": auth_enabled(request.app), "setup_required": _users(request).needs_setup(),
            "setup_allowed_here": is_loopback(client_ip(request)), "user": _me(user, request) if user else None,
            "license": request.app.state.license.status()}


class SetupIn(BaseModel):
    username: str
    password: str
    name: str = ""
    organization: str = ""


@router.post("/auth/setup")
def setup(body: SetupIn, request: Request, response: Response) -> Any:
    users = _users(request)
    if not users.needs_setup():
        return error(409, "ALREADY_SET_UP", "an administrator already exists; sign in instead")
    if not is_loopback(client_ip(request)):
        return error(403, "SETUP_LOCAL_ONLY", "create the first administrator on the computer running Visio-IT VMS")
    org = " ".join(body.organization.split())
    if not 1 <= len(org) <= 60:
        return error(422, "VALIDATION_ERROR", "invalid setup", fields={"organization": "1–60 characters"})
    try:
        user = users.create(body.username, body.name, "admin", body.password)
    except UserError as exc:
        return _user_error(exc)
    request.app.state.metrics.settings.update(profile={"admin_name": user.name, "organization": org})
    _audit(request).record("auth.setup", user.username, role="admin", ip=client_ip(request), target=user.username)
    users.touch_login(user)
    _set_session(request, response, user)
    return _me(user, request)


class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response) -> Any:
    ip = client_ip(request)
    name = body.username.strip().lower()
    wait = max(login_ip_limit.check(ip), login_fail_limit.check(name, record=False))
    if wait:
        _audit(request).record("auth.login", name, outcome="blocked (rate limit)", ip=ip)
        return error(429, "RATE_LIMITED", "too many sign-in attempts; try again later", headers={"Retry-After": str(int(wait) + 1)},
                     retry_after_s=round(wait))
    user = _users(request).authenticate(name, body.password)
    if not user:
        login_fail_limit.record(name)
        _audit(request).record("auth.login", name, outcome="failed", ip=ip)
        return error(401, "INVALID_CREDENTIALS", "wrong username or password")
    login_fail_limit.reset(name)
    _users(request).touch_login(user)
    _audit(request).record("auth.login", user.username, role=user.role, ip=ip)
    _set_session(request, response, user)
    return _me(user, request)


class MobileLoginIn(BaseModel):
    username: str
    password: str
    device_name: str = ""


def _mobile_tokens(user: User, request: Request) -> dict[str, Any]:
    """Bearer tokens for the Android app (native clients cannot rely on HttpOnly cookies surviving restarts)."""
    return {"access_token": tokens.issue("access", user.username, user.role, user.token_version),
            "refresh_token": tokens.issue("refresh", user.username, user.role, user.token_version),
            "token_type": "Bearer", "expires_in": tokens.ACCESS_S, "refresh_expires_in": tokens.REFRESH_S,
            "user": _me(user, request)}


@router.post("/auth/mobile-login")
def mobile_login(body: MobileLoginIn, request: Request) -> Any:
    """Same checks and rate limits as `/auth/login`, but the tokens are returned in the body for a mobile client."""
    ip = client_ip(request)
    name = body.username.strip().lower()
    wait = max(login_ip_limit.check(ip), login_fail_limit.check(name, record=False))
    if wait:
        _audit(request).record("auth.mobile_login", name, outcome="blocked (rate limit)", ip=ip)
        return error(429, "RATE_LIMITED", "too many sign-in attempts; try again later", headers={"Retry-After": str(int(wait) + 1)},
                     retry_after_s=round(wait))
    user = _users(request).authenticate(name, body.password)
    if not user:
        login_fail_limit.record(name)
        _audit(request).record("auth.mobile_login", name, outcome="failed", ip=ip,
                               details={"device": " ".join(body.device_name.split())[:80]})
        return error(401, "INVALID_CREDENTIALS", "wrong username or password")
    login_fail_limit.reset(name)
    _users(request).touch_login(user)
    _audit(request).record("auth.mobile_login", user.username, role=user.role, ip=ip,
                           details={"device": " ".join(body.device_name.split())[:80]})
    return _mobile_tokens(user, request)


class MobileRefreshIn(BaseModel):
    refresh_token: str


@router.post("/auth/mobile-refresh")
def mobile_refresh(body: MobileRefreshIn, request: Request) -> Any:
    user = user_from_token(request.app, body.refresh_token, "refresh")
    if not user:
        return error(401, "UNAUTHENTICATED", "session expired; sign in again")
    return _mobile_tokens(user, request)


@router.post("/auth/refresh")
def refresh(request: Request, response: Response) -> Any:
    user = user_from_token(request.app, request.cookies.get(REFRESH_COOKIE), "refresh")
    if not user:
        resp = error(401, "UNAUTHENTICATED", "session expired; sign in again")
        _clear_session(resp)
        return resp
    _set_session(request, response, user)                # rotates both cookies
    return _me(user, request)


class LogoutIn(BaseModel):
    everywhere: bool = False


@router.post("/auth/logout")
def logout(request: Request, response: Response, body: LogoutIn | None = None) -> dict[str, Any]:
    user = getattr(request.state, "user", None) or user_from_token(request.app, request.cookies.get(REFRESH_COOKIE), "refresh")
    if user and body and body.everywhere:
        _users(request).revoke(user.username)
    if user:
        _audit(request).record("auth.logout", user.username, role=user.role, ip=client_ip(request),
                               details={"everywhere": bool(body and body.everywhere)})
    _clear_session(response)
    return {"ok": True}


@router.get("/auth/me")
def me(request: Request) -> dict[str, Any]:
    return _me(request.state.user, request)


class MeIn(BaseModel):
    name: str | None = None
    current_password: str | None = None
    new_password: str | None = None


@router.put("/auth/me")
def update_me(body: MeIn, request: Request, response: Response) -> Any:
    user: User = request.state.user
    users = _users(request)
    if body.new_password is not None:
        if not body.current_password or not users.authenticate(user.username, body.current_password):
            return error(422, "VALIDATION_ERROR", "current password is wrong", fields={"current_password": "wrong password"})
    try:
        updated = users.update(user.username, name=body.name, password=body.new_password)
    except UserError as exc:
        return _user_error(exc)
    _audit(request).record("user.update_self", user.username, role=user.role, ip=client_ip(request), target=user.username,
                           details={"name": body.name is not None, "password": body.new_password is not None})
    if body.new_password is not None:
        _set_session(request, response, updated)          # password change signs out other sessions, keeps this one
    return _me(updated, request)


@router.post("/auth/stream-token")
def stream_token(request: Request) -> dict[str, Any]:
    """Short-lived token the player sends to MediaMTX (WHEP) when watching from another computer."""
    user: User = request.state.user
    return {"token": tokens.issue("stream", user.username, user.role, user.token_version), "expires_in": tokens.STREAM_S}


# ------------------------------------------------------------------ users (admin)
class UserIn(BaseModel):
    username: str
    name: str = ""
    role: str = "viewer"
    password: str
    department: str | None = None


class UserPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    enabled: bool | None = None
    password: str | None = None
    department: str | None = None          # only applied when present in the body (null = no department)


def _check_department(request: Request, dept_id: str | None) -> JSONResponse | None:
    if dept_id is not None and dept_id not in request.app.state.departments.by_id():
        return error(422, "VALIDATION_ERROR", "unknown department", fields={"department": f"unknown department {dept_id}"})
    return None


@router.get("/users")
def list_users(request: Request) -> dict[str, Any]:
    return {"items": [u.public() for u in sorted(_users(request).users.values(), key=lambda u: u.created_at)]}


@router.post("/users", status_code=201)
def create_user(body: UserIn, request: Request) -> Any:
    if bad := _check_department(request, body.department):
        return bad
    try:
        user = _users(request).create(body.username, body.name, body.role, body.password, department=body.department)
    except UserError as exc:
        return _user_error(exc)
    request.state.audit_target = user.username
    if body.department:
        request.state.audit_details = {"department": {"from": None, "to": body.department}}
    return JSONResponse(user.public(), status_code=201)


@router.patch("/users/{username}")
def patch_user(username: str, body: UserPatch, request: Request) -> Any:
    set_dept = "department" in body.model_fields_set
    if set_dept and (bad := _check_department(request, body.department)):
        return bad
    existing = _users(request).get(username)
    old_dept = existing.department if existing else None
    try:
        user = _users(request).update(username, name=body.name, role=body.role, enabled=body.enabled, password=body.password,
                                      department=body.department if set_dept else _UNSET)
    except UserError as exc:
        return _user_error(exc)
    request.state.audit_target = user.username
    if set_dept and old_dept != user.department:
        request.state.audit_details = {"department": {"from": old_dept, "to": user.department}}
    return user.public()


@router.delete("/users/{username}", status_code=204)
def delete_user(username: str, request: Request) -> Response:
    try:
        _users(request).delete(username)
    except UserError as exc:
        return _user_error(exc)
    return Response(status_code=204)


# ------------------------------------------------------------------ departments (admin)
class DepartmentIn(BaseModel):
    name: str
    event_types: list[str] = []
    severity_floor: str | None = None
    emails: list[str] = []
    email_enabled: bool = False


class DepartmentPatch(BaseModel):
    name: str | None = None
    event_types: list[str] | None = None
    severity_floor: str | None = None      # only applied when present (null = every severity)
    emails: list[str] | None = None
    email_enabled: bool | None = None


def _dept_error(exc: DepartmentError) -> JSONResponse:
    details: dict[str, Any] = dict(exc.details)
    if exc.field:
        details["fields"] = {exc.field: exc.message}
    return error(exc.status, exc.code, exc.message, **details)


@router.get("/departments")
def list_departments(request: Request) -> dict[str, Any]:
    return {"items": request.app.state.departments.list(), "event_types": EVENT_TYPES}


@router.post("/departments", status_code=201)
def create_department(body: DepartmentIn, request: Request) -> Any:
    try:
        dept = request.app.state.departments.create(body.name, body.event_types, body.severity_floor, body.emails, body.email_enabled)
    except DepartmentError as exc:
        return _dept_error(exc)
    request.state.audit_target = dept["id"]
    request.state.audit_details = {"name": dept["name"], "event_types": dept["event_types"], "severity_floor": dept["severity_floor"],
                                    "email_enabled": dept["email_enabled"], "email_count": len(dept["emails"])}
    return JSONResponse(dept, status_code=201)


@router.patch("/departments/{dept_id}")
def patch_department(dept_id: str, body: DepartmentPatch, request: Request) -> Any:
    store = request.app.state.departments
    changes = {k: getattr(body, k) for k in body.model_fields_set}
    for k in ("name", "event_types", "emails", "email_enabled"):
        if k in changes and changes[k] is None:
            changes.pop(k)
    before = store.get(dept_id)
    before = dict(before) if before else None
    try:
        dept = store.update(dept_id, changes)
    except DepartmentError as exc:
        return _dept_error(exc)
    request.state.audit_target = dept_id
    request.state.audit_details = {k: {"from": before[k], "to": dept[k]} for k in changes if before and before.get(k) != dept.get(k)}
    return dept


@router.delete("/departments/{dept_id}", status_code=204)
def delete_department(dept_id: str, request: Request) -> Response:
    try:
        request.app.state.departments.delete(dept_id, _users(request).count_in_department(dept_id))
    except DepartmentError as exc:
        return _dept_error(exc)
    request.state.audit_target = dept_id
    return Response(status_code=204)


# ------------------------------------------------------------------ audit (admin)
@router.get("/audit")
def audit(request: Request, limit: int = 200, actor: str | None = None, action: str | None = None, since: float | None = None) -> dict[str, Any]:
    return {"items": _audit(request).list(limit=limit, actor=actor, action=action, since=since)}


@router.get("/audit/export.csv")
def audit_csv(request: Request, actor: str | None = None, action: str | None = None) -> StreamingResponse:
    rows = _audit(request).list(limit=5000, actor=actor, action=action)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time (UTC)", "actor", "role", "action", "target", "outcome", "ip"])
    for r in rows:
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r.get("ts", 0))), r.get("actor"), r.get("role"),
                    r.get("action"), r.get("target"), r.get("outcome"), r.get("ip")])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="visio-it-audit-log.csv"'})


# ------------------------------------------------------------------ MediaMTX (authMethod: http)
@router.post("/internal/mediamtx-auth")
async def mediamtx_auth(request: Request) -> Response:
    """MediaMTX asks before every publish/read/API call. Allowed: anything from this computer (our ffmpeg publishers,
    ingest, snapshots, the desktop app's own player); playback from other computers with a valid stream or access
    token of an enabled user (WHEP `Authorization: Bearer`, or `?token=`). Only MediaMTX (loopback) may ask."""
    if not is_loopback(request.client.host if request.client else ""):
        return Response(status_code=403)
    try:
        req = await request.json()
    except ValueError:
        return Response(status_code=400)
    ip, action = str(req.get("ip", "")), str(req.get("action", ""))
    from .security.access import auth_enabled
    if is_loopback(ip) or not auth_enabled(request.app):          # sign-in disabled (development): no stream checks
        return Response(status_code=200)
    if action in ("read", "playback"):
        query = dict(p.split("=", 1) for p in str(req.get("query", "")).split("&") if "=" in p)
        for candidate in (req.get("token"), req.get("password"), query.get("token")):
            if candidate and (user_from_token(request.app, candidate, "stream") or user_from_token(request.app, candidate, "access")):
                return Response(status_code=200)
    return Response(status_code=401)
