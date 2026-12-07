"""Settings → WhatsApp: owner numbers, event types, test message, window status, recent deliveries. Admin only
(security/access.py). The API key and other server-side WhatsApp settings are never returned."""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from .whatsapp.phone import PhoneError, mask_phone
from .whatsapp.vms import WhatsAppNotifier, WhatsAppSettingsError, parse_phone, validate_settings

router = APIRouter(prefix="/api/v1")


def _invalid(fields: dict[str, str]) -> HTTPException:
    return HTTPException(422, detail={"error": {"code": "VALIDATION_ERROR", "message": "invalid WhatsApp settings",
                                                "details": {"fields": fields}}})


def _wa(request: Request) -> WhatsAppNotifier:
    wa = getattr(request.app.state, "whatsapp", None)
    if wa is None:
        raise HTTPException(503, detail={"error": {"code": "UNAVAILABLE", "message": "WhatsApp alerts are not running",
                                                   "details": {}}})
    return wa


@router.get("/settings/whatsapp")
def get_whatsapp(request: Request) -> dict[str, Any]:
    wa = _wa(request)
    return wa.public(wa.cfg())


@router.put("/settings/whatsapp")
def put_whatsapp(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    wa = _wa(request)
    store = request.app.state.metrics.settings
    user = getattr(request.state, "user", None)
    try:
        new = validate_settings(body, store.load().get("whatsapp"), by=getattr(user, "username", None) or "admin",
                                now=time.time())
    except WhatsAppSettingsError as exc:
        raise _invalid(exc.fields) from None
    store.update(whatsapp=new)
    request.state.audit_details = {"enabled": new["enabled"], "numbers": [mask_phone(r["phone"]) for r in new["recipients"]],
                                   "event_types": new["event_types"]}
    return wa.public(new)


@router.post("/settings/whatsapp/test")
def test_whatsapp(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    wa = _wa(request)
    try:
        request.state.audit_details = {"number": mask_phone(parse_phone(body.get("phone")))}
        result = wa.send_test(body.get("phone"))
    except PhoneError:
        raise _invalid({"phone": "not a valid mobile number"}) from None
    except WhatsAppSettingsError as exc:
        raise _invalid(exc.fields) from None
    request.state.audit_details["outcome"] = "sent" if result["ok"] else "not sent"
    return result


@router.get("/settings/whatsapp/status")
def whatsapp_status(request: Request) -> dict[str, Any]:
    return {"items": _wa(request).status()}


@router.get("/notifications/whatsapp")
def whatsapp_deliveries(request: Request, limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
    return {"items": _wa(request).deliveries(limit)}
