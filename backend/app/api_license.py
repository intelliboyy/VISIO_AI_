"""Licence status and activation (Demo edition). Both are public: they must work before anyone can sign in, and after a lock."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .licensing import LicenseError
from .security.access import client_ip, error, is_loopback
from .security.ratelimit import RateLimiter

router = APIRouter(prefix="/api/v1", tags=["license"])
activate_limit = RateLimiter(8, 300.0)          # key guesses per address per 5 minutes


class ActivateIn(BaseModel):
    key: str


@router.get("/license/status")
def license_status(request: Request) -> dict[str, Any]:
    return request.app.state.license.status()


@router.post("/license/activate")
async def license_activate(body: ActivateIn, request: Request) -> Any:
    ip = client_ip(request)
    if not is_loopback(ip):
        return error(403, "ACTIVATE_LOCAL_ONLY", "Enter the licence key on the computer that runs Visio-IT VMS.")
    if wait := activate_limit.check(ip):
        return error(429, "RATE_LIMITED", "Too many attempts. Wait a few minutes and try again.", headers={"Retry-After": str(int(wait) + 1)})
    try:
        status = request.app.state.license.activate(body.key)
    except LicenseError as exc:
        return error(422 if exc.code.startswith("KEY_") else 409, exc.code, exc.message)
    if start := getattr(request.app.state, "start_services", None):
        await start()                                   # answer only once cameras, analytics, ... are up
    return status
