"""Notification settings (SMTP), test mail and outbox listing. Admin only (see security/access.py)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from . import notify
from .security.mailaddr import normalize_email

router = APIRouter(prefix="/api/v1")


def _invalid(message: str, fields: dict[str, str]) -> HTTPException:
    return HTTPException(422, detail={"error": {"code": "VALIDATION_ERROR", "message": message, "details": {"fields": fields}}})


def _settings(request: Request):
    return request.app.state.metrics.settings


@router.get("/settings/notifications")
def get_notifications(request: Request) -> dict[str, Any]:
    return notify.public(notify.config(_settings(request).load().get("notifications")))


@router.put("/settings/notifications")
def put_notifications(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    store = _settings(request)
    current = store.load().get("notifications")
    try:
        new = notify.validate_settings(body, current or {})
    except notify.NotifyError as exc:
        raise _invalid("invalid notification settings", exc.fields) from None
    store.update(notifications=new)
    request.state.audit_details = {"enabled": new["enabled"], "host": new["host"], "port": new["port"], "security": new["security"],
                                   "password_changed": body.get("password") is not None}
    return notify.public(new)


@router.post("/settings/notifications/test")
def test_notifications(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    to = normalize_email(body.get("to"))
    if to is None:
        raise _invalid("invalid recipient", {"to": "not a valid e-mail address"})
    cfg = notify.config(_settings(request).load().get("notifications"))
    result = notify.send_test(cfg, to)
    audit = getattr(request.app.state, "audit", None)
    if audit is not None:
        from .security.access import client_ip
        user = getattr(request.state, "user", None)
        audit.record("notify.test", getattr(user, "username", None), role=getattr(user, "role", None), ip=client_ip(request),
                     target=None, outcome="ok" if result["ok"] else "failed", details={"recipient_domain": to.rsplit("@", 1)[1]})
    return result


@router.get("/notifications/outbox")
def get_outbox(request: Request, status: str | None = None, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    if status is not None and status not in notify.STATUSES:
        raise _invalid("invalid status", {"status": f"expected one of {', '.join(notify.STATUSES)}"})
    notifier = getattr(request.app.state, "notifier", None)
    return {"items": notifier.list_outbox(status, limit) if notifier else []}
