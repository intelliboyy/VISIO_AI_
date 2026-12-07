"""FastAPI route for Whatomate webhook deliveries: reads the RAW body (capped), hands it to the service unparsed so the
HMAC is checked on the exact bytes, and answers with the platform's envelope well inside the 2 s budget."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .service import AlertService
from .webhook import MAX_WEBHOOK_BYTES, SIGNATURE_HEADER


def _too_large() -> JSONResponse:
    return JSONResponse({"status": "error", "message": "payload_too_large"}, status_code=413)


def build_webhook_router(service: AlertService, path: str = "/hooks/whatsapp") -> APIRouter:
    router = APIRouter()

    @router.post(path, include_in_schema=False)
    async def whatsapp_webhook(request: Request) -> JSONResponse:
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_WEBHOOK_BYTES:
            return _too_large()
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_WEBHOOK_BYTES:
                return _too_large()
        result = await run_in_threadpool(service.handle_inbound_webhook, bytes(raw), request.headers.get(SIGNATURE_HEADER))
        if result.http_status >= 400:
            return JSONResponse({"status": "error", "message": result.action}, status_code=result.http_status)
        return JSONResponse({"status": "success", "data": {"action": result.action}}, status_code=result.http_status)

    return router
