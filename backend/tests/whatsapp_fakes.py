"""An in-memory Whatomate API (httpx.MockTransport) and helpers for the WhatsApp alert tests."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

from app.whatsapp import AlertService, AlertStore, CameraEvent, Settings, WhatomateClient, sign

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc).timestamp()
PHONE = "919812345678"
SECRET = "webhook-secret-0123456789abcdef"
SIGNING_KEY = "media-signing-key-0123456789"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"status": "success", "data": data})


def err(status: int, message: str, **extra: Any) -> httpx.Response:
    return httpx.Response(status, json={"status": "error", "message": message, **extra})


@dataclass
class FakeWhatomate:
    contacts: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    script: list[Any] = field(default_factory=list)          # forced responses / exceptions, consumed first
    media_error: httpx.Response | None = None
    list_envelope: bool = False                              # contacts search answers data[] instead of data.contacts[]
    live_detail: bool = False                                # GET /api/contacts/{id} as on the live platform (2026-11-25)
    n: int = 0

    def add(self, phone: str = PHONE, *, window: bool | None = True, last_inbound_at: str | None = None) -> str:
        self.n += 1
        cid = f"c{self.n:04d}-0000-4000-8000-000000000000"
        contact: dict[str, Any] = {"id": cid, "phone_number": phone, "last_inbound_at": last_inbound_at}
        if window is not None:
            contact["service_window_open"] = window
        self.contacts[cid] = contact
        return cid

    def calls(self, method: str, path_re: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and re.fullmatch(path_re, r.url.path)]

    def json_of(self, request: httpx.Request) -> Any:
        return json.loads(request.content)

    def handler(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        self.n += 1
        method, path = request.method, request.url.path
        if method == "GET" and path == "/api/contacts":
            q = request.url.params.get("search", "")
            hits = [c for c in self.contacts.values() if q in c["phone_number"]]
            return ok(hits if self.list_envelope else {"contacts": hits})
        if method == "POST" and path == "/api/contacts":
            body = json.loads(request.content)
            return ok({"id": self.add(body["phone_number"], window=False)}, 201)
        if (m := re.fullmatch(r"/api/contacts/([^/]+)", path)) and method == "GET":
            contact = self.contacts.get(m.group(1))
            if contact and self.live_detail:                 # no last_inbound_at, flag always false
                contact = {**{k: v for k, v in contact.items() if k != "last_inbound_at"}, "service_window_open": False}
            return ok(contact) if contact else err(404, "contact not found")
        if re.fullmatch(r"/api/contacts/[^/]+/messages", path) and method == "POST":
            return ok({"message_id": f"txt-{self.n}"})
        if path == "/api/messages/media" and method == "POST":
            return self.media_error or ok({"message_id": f"media-{self.n}"})
        if path == "/api/messages/template" and method == "POST":
            return ok({"message_id": f"tpl-{self.n}"})
        if path == "/api/webhooks" and method == "POST":
            return ok({"id": "wh-1"}, 201)
        return err(404, "no route")


def settings(**over: Any) -> Settings:
    base: dict[str, Any] = dict(
        base_url="https://wa.test", api_key="whm_test_key_123", webhook_secret=SECRET, template_name="camera_alert",
        public_media_base_url="https://cdn.test", account="ritam-bharat", media_signing_key=SIGNING_KEY,
        public_app_base_url="https://app.test", timezone="Asia/Kolkata", db_path=":memory:")
    base.update(over)
    return Settings(**base)


@dataclass
class Rig:
    fake: FakeWhatomate
    clock: Clock
    sleeps: list[float]
    service: AlertService

    def consent(self, phone: str = PHONE) -> None:
        self.service.record_consent(phone, "signup-form", datetime.fromtimestamp(self.clock(), timezone.utc))

    def webhook(self, event: str, data: dict[str, Any], *, secret: str = SECRET):
        raw = json.dumps({"event": event, "timestamp": "2026-11-25T12:00:00Z", "data": data}).encode()
        return self.service.handle_inbound_webhook(raw, sign(raw, secret))


def rig(**over: Any) -> Rig:
    fake, clock, sleeps = FakeWhatomate(), Clock(), []
    cfg = settings(**over)
    client = WhatomateClient(cfg, transport=httpx.MockTransport(fake.handler), sleep=sleeps.append, clock=clock,
                             rng=lambda: 0.0)
    return Rig(fake, clock, sleeps, AlertService(cfg, client=client, store=AlertStore(":memory:"), clock=clock))


def camera_event(**over: Any) -> CameraEvent:
    base: dict[str, Any] = dict(
        event_id="evt-123", camera_id="cam-1", camera_name="Main Gate", event_type="intrusion",
        occurred_at=datetime(2026, 11, 25, 18, 12, tzinfo=timezone.utc),       # 11:42 PM in Asia/Kolkata
        recipients=("+91 98123 45678",), snapshot=JPEG)
    base.update(over)
    return CameraEvent(**base)
