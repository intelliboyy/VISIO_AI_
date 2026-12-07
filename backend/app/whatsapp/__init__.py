"""WhatsApp camera alerts through a self-hosted Whatomate instance. See README.md in this folder.

    service = AlertService.from_env()
    service.record_consent("+919812345678", "signup-form", datetime.now(timezone.utc))
    service.send_alert(CameraEvent(...))                    # free-form image in the 24 h window, else the template
    app.include_router(build_webhook_router(service))       # STOP / START replies, 131047 delivery failures
"""
from .client import RE_ENGAGEMENT, WhatomateClient, WhatomateError
from .config import ConfigError, Settings
from .media import MediaError, sign_media_url, verify_media_signature
from .phone import PhoneError, mask_phone, normalize_phone
from .router import build_webhook_router
from .service import AlertError, AlertReport, AlertService, CameraEvent, RecipientResult
from .store import AlertStore
from .webhook import WebhookResult, sign, verify_signature

__all__ = [
    "RE_ENGAGEMENT", "AlertError", "AlertReport", "AlertService", "AlertStore", "CameraEvent", "ConfigError", "MediaError",
    "PhoneError", "RecipientResult", "Settings", "WebhookResult", "WhatomateClient", "WhatomateError",
    "build_webhook_router", "mask_phone", "normalize_phone", "sign", "sign_media_url", "verify_media_signature",
    "verify_signature",
]
