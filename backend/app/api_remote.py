"""Settings → Remote access and phone pairing (admin), and push registration (any signed-in user, own phones)."""
from __future__ import annotations

import base64
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from .remote import pairing
from .remote.push import TOKEN_RE
from .remote.tunnel import RemoteAccess, RemoteSettingsError, config, new_pairing_key, pairing_key, validate_settings
from .security.access import auth_enabled

router = APIRouter(prefix="/api/v1")


def _fail(status: int, code: str, message: str, **details: Any) -> HTTPException:
    return HTTPException(status, detail={"error": {"code": code, "message": message, "details": details}})


def _remote(request: Request) -> RemoteAccess:
    remote = getattr(request.app.state, "remote", None)
    if remote is None:
        raise _fail(503, "UNAVAILABLE", "remote access is not running")
    return remote


async def _public(remote: RemoteAccess) -> dict[str, Any]:
    cfg = remote.cfg()
    return {"enabled": cfg["enabled"], "mode": cfg["mode"], "public_url": cfg["public_url"],
            "current_url": remote.public_url, "token_set": bool(cfg["token_enc"]),
            "local_service": f"http://localhost:{remote.port}", **await remote.status()}


@router.get("/settings/remote-access")
async def get_remote_access(request: Request) -> dict[str, Any]:
    return await _public(_remote(request))


@router.put("/settings/remote-access")
async def put_remote_access(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    remote = _remote(request)
    store = request.app.state.metrics.settings
    try:
        new = validate_settings(body, store.load().get("remote_access"))
    except RemoteSettingsError as exc:
        raise _fail(422, "VALIDATION_ERROR", "invalid remote access settings", fields=exc.fields) from None
    store.update(remote_access=new)
    request.state.audit_details = {"enabled": new["enabled"], "public_url": new["public_url"]}
    await remote.apply()
    return await _public(remote)


async def _pairing(remote: RemoteAccess) -> dict[str, Any]:
    """The QR code once there is an address to put in it."""
    key = pairing_key(remote.get_settings().get("remote_access"))
    status = await remote.status()
    out: dict[str, Any] = {"ready": False, "code": None, "qr": None, "url": remote.public_url, **status}
    if key and remote.public_url and status["state"] == "connected":
        code = pairing.payload(remote.public_url, key)
        image = base64.b64encode(pairing.qr_png(code)).decode()
        out.update(ready=True, code=code, qr=f"data:image/png;base64,{image}")
    return out


@router.get("/remote/pairing")
async def get_pairing(request: Request) -> dict[str, Any]:
    return await _pairing(_remote(request))


@router.post("/remote/pairing")
async def start_pairing(request: Request) -> dict[str, Any]:
    """"Connect a phone": switches remote access on (a quick tunnel unless a token is set up) and creates the pairing
    key the first time. Nothing else has to be configured."""
    remote = _remote(request)
    if not auth_enabled(request.app):
        raise _fail(409, "SIGN_IN_REQUIRED", "phones can connect only while sign-in is switched on")
    store = request.app.state.metrics.settings
    cfg = config(store.load().get("remote_access"))
    changed = not cfg["enabled"] or pairing_key(cfg) is None
    if changed:
        cfg.update(enabled=True, key_enc=cfg["key_enc"] if pairing_key(cfg) else new_pairing_key())
        store.update(remote_access=cfg)
    if changed or (await remote.status())["state"] in ("off", "error"):
        await remote.apply()
    return await _pairing(remote)


def _push_token(body: dict[str, Any]) -> str:
    token = body.get("token")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise _fail(422, "VALIDATION_ERROR", "not an Expo push token", fields={"token": "ExponentPushToken[…]"})
    return token


def _signed_in(request: Request) -> Any:
    user = getattr(request.state, "user", None)
    if user is None:                      # sign-in switched off: there is no user to route events to
        raise _fail(409, "SIGN_IN_REQUIRED", "push notifications need sign-in")
    return user


@router.post("/push/devices", status_code=201)
def register_device(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _signed_in(request)
    device = " ".join(str(body.get("device_name") or "").split())
    request.app.state.push.devices.add(_push_token(body), user.username, user.token_version, device, time.time())
    request.state.audit_details = {"device": device[:80]}
    return {"registered": True}


@router.post("/push/devices/remove")
def remove_device(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = _signed_in(request)
    return {"removed": request.app.state.push.devices.remove(_push_token(body), user.username)}
