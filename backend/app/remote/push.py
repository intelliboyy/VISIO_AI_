"""Push notifications to the phone app through Expo's push service (no server of ours; Expo hands them to Google).

A phone registers its Expo push token after signing in. A new event is pushed to every phone whose user is still signed
in (same token_version) and may see it (department routing). What leaves the PC: event type, camera name, time and the
event id — no pictures. Undelivered notifications are retried for a few minutes and then dropped: the app lists every
event when it connects.
"""
from __future__ import annotations

import heapq
import json
import logging
import queue
import re
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

from ..security.routing import EVENT_TYPES, SEV_RANK, event_visible

log = logging.getLogger("remote.push")

EXPO_URL = "https://exp.host/--/api/v2/push/send"
TOKEN_RE = re.compile(r"Expo(nent)?PushToken\[[A-Za-z0-9_-]{10,200}\]")
MAX_DEVICES_PER_USER, BATCH = 10, 100
COOLDOWN_S = 300.0
RETRY_DELAYS_S = (10.0, 30.0, 120.0, 300.0)
MIN_SEVERITY = "medium"
ALWAYS = frozenset({"camera_offline", "camera_online"})
NEVER = frozenset({"count_increment"})
LABELS = {t["id"]: t["label"] for t in EVENT_TYPES}


class PushDevices:
    """data/push_devices.json: {expo token: {username, token_version, device, registered_at}}."""

    def __init__(self, path: Path) -> None:
        self.path, self._lock = path, threading.Lock()
        try:
            raw = json.loads(path.read_text())
            self._items: dict[str, dict[str, Any]] = {k: v for k, v in raw.items() if isinstance(v, dict)}
        except FileNotFoundError:
            self._items = {}
        except (OSError, ValueError, AttributeError):
            log.warning("%s unreadable; phones register again when the app is opened", path.name)
            self._items = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items))
        tmp.replace(self.path)

    def add(self, token: str, username: str, token_version: int, device: str, now: float) -> None:
        with self._lock:
            self._items[token] = {"username": username, "token_version": token_version, "device": device[:80],
                                  "registered_at": now}
            mine = sorted((v["registered_at"], k) for k, v in self._items.items() if v["username"] == username)
            for _, old in mine[:-MAX_DEVICES_PER_USER]:
                del self._items[old]
            self._save()

    def remove(self, token: str, username: str | None = None) -> bool:
        with self._lock:
            item = self._items.get(token)
            if item is None or (username is not None and item["username"] != username):
                return False
            del self._items[token]
            self._save()
            return True

    def all(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return [(k, dict(v)) for k, v in self._items.items()]


class PushNotifier:
    def __init__(self, devices: PushDevices, *, users: Callable[[], Any], departments: Callable[[], Mapping[str, Any]],
                 camera_name: Callable[[str], str], transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.devices, self.users, self.departments, self.camera_name = devices, users, departments, camera_name
        self.clock = clock
        self._http = httpx.Client(timeout=15.0, transport=transport)
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(500)
        self._retries: list[tuple[float, int, int, list[dict[str, Any]]]] = []     # (due, order, attempt, messages)
        self._order = 0
        self._last: dict[tuple[str, str], float] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def wanted(event: Mapping[str, Any]) -> bool:
        kind = str(event.get("type"))
        if kind in NEVER:
            return False
        return kind in ALWAYS or SEV_RANK.get(str(event.get("severity")), 0) >= SEV_RANK[MIN_SEVERITY]

    def on_event_created(self, event: Mapping[str, Any]) -> None:
        """Never blocks, never raises."""
        try:
            if self.wanted(event) and self.devices.all():
                self._queue.put_nowait(dict(event))
        except queue.Full:
            log.warning("push queue full: event %s not pushed", event.get("id"))
        except Exception:  # noqa: BLE001 — a notification problem must never reach the event store
            log.exception("could not queue a push notification")

    def messages(self, event: Mapping[str, Any]) -> list[dict[str, Any]]:
        users, departments = self.users(), self.departments()
        camera = str(event.get("camera_id"))
        name = self.camera_name(camera) or camera
        when = " ".join(str(event.get(k) or "") for k in ("local_date", "local_time")).strip()
        out = []
        for token, item in self.devices.all():
            user = users.get(item["username"])
            if not user or not user.enabled or user.token_version != item.get("token_version"):
                continue                                          # signed out everywhere / password changed / disabled
            if not event_visible(user, event, departments):
                continue
            out.append({"to": token, "title": f"{LABELS.get(str(event.get('type')), event.get('type'))}: {name}",
                        "body": when or "Open the app for details", "sound": "default", "priority": "high",
                        "channelId": "alerts", "data": {"event_id": event.get("id"), "camera_id": camera,
                                                        "type": event.get("type")}})
        return out

    def process(self, event: Mapping[str, Any]) -> None:
        key, now = (str(event.get("camera_id")), str(event.get("type"))), self.clock()
        if now - self._last.get(key, -COOLDOWN_S) < COOLDOWN_S:
            return
        messages = self.messages(event)
        if messages:
            self._last[key] = now
            for i in range(0, len(messages), BATCH):
                self.deliver(messages[i:i + BATCH], 0)

    def deliver(self, messages: list[dict[str, Any]], attempt: int) -> None:
        try:
            response = self._http.post(EXPO_URL, json=messages)
        except httpx.HTTPError as exc:
            self._later(messages, attempt, type(exc).__name__)
            return
        if response.status_code == 429 or response.status_code >= 500:
            self._later(messages, attempt, f"HTTP {response.status_code}")
            return
        try:
            tickets = response.json()["data"]
        except (ValueError, KeyError, TypeError):
            log.warning("push refused by Expo: HTTP %d", response.status_code)
            return
        for message, ticket in zip(messages, tickets):
            if isinstance(ticket, Mapping) and ticket.get("status") == "error":
                reason = (ticket.get("details") or {}).get("error")
                if reason == "DeviceNotRegistered":               # app removed from the phone
                    self.devices.remove(message["to"])
                log.warning("push not accepted: %s", reason or ticket.get("message"))

    def _later(self, messages: list[dict[str, Any]], attempt: int, why: str) -> None:
        if attempt >= len(RETRY_DELAYS_S):
            log.warning("push dropped after %d tries: %s", attempt + 1, why)
            return
        self._order += 1
        heapq.heappush(self._retries, (self.clock() + RETRY_DELAYS_S[attempt], self._order, attempt + 1, messages))

    def run_due(self) -> None:
        while self._retries and self._retries[0][0] <= self.clock():
            _, _, attempt, messages = heapq.heappop(self._retries)
            self.deliver(messages, attempt)

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="push-notifications", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=20)
            self._thread = None
        self._http.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                event = self._queue.get(timeout=1.0)
            except queue.Empty:
                event = None
            try:
                if event is not None:
                    self.process(event)
                self.run_due()
            except Exception:  # noqa: BLE001
                log.exception("push notification failed")
