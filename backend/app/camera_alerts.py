"""Camera health events: `camera_offline` once a camera has been down for a while, `camera_online` when it is back.

They are ordinary events (list, WebSocket, phone app, e-mail, WhatsApp, export), with a generated picture as snapshot
because a camera that is down has none. Short drops raise nothing. Which cameras have an open offline alert is kept in
`camera_alerts.json`, so a restart neither repeats the alert nor loses the "back online" message.
VMS_CAMERA_OFFLINE_ALERT_S sets how long a camera must be down (default 120 s; 0 switches these events off).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import unicodedata
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .events import EventStore, iso

log = logging.getLogger("camera.alerts")

ALGORITHM_ID = "camera_health"
OFFLINE_AFTER_S = 120.0
RECOVERED_AFTER_S = 30.0          # it must stay up this long before "back online" (a flapping camera stays "offline")
CHECK_EVERY_S = 5.0
UP = ("online", "degraded")


def offline_after_from_env() -> float:
    try:
        return max(0.0, float(os.environ.get("VMS_CAMERA_OFFLINE_ALERT_S") or OFFLINE_AFTER_S))
    except ValueError:
        log.warning("VMS_CAMERA_OFFLINE_ALERT_S is not a number; using %d", OFFLINE_AFTER_S)
        return OFFLINE_AFTER_S


def duration_text(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def card(title: str, lines: list[str], colour: tuple[int, int, int]) -> np.ndarray:
    """The snapshot of a health event (640x360). OpenCV's font is ASCII only: other characters are dropped."""
    img = np.full((360, 640, 3), 28, np.uint8)
    cv2.rectangle(img, (0, 0), (640, 8), colour, -1)
    for i, text in enumerate([title, *lines]):
        plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()[:48]
        cv2.putText(img, plain, (32, 130 + 52 * i), cv2.FONT_HERSHEY_SIMPLEX, 1.1 if i == 0 else 0.75,
                    colour if i == 0 else (225, 225, 225), 2, cv2.LINE_AA)
    return img


class CameraHealthAlerts:
    def __init__(self, events: EventStore, state_path: Path, cameras: Callable[[], Iterable[Any]],
                 offline_after_s: float = OFFLINE_AFTER_S, recovered_after_s: float = RECOVERED_AFTER_S,
                 clock: Callable[[], float] = time.time) -> None:
        self.events, self.state_path, self.cameras, self.clock = events, state_path, cameras, clock
        self.offline_after_s, self.recovered_after_s = offline_after_s, recovered_after_s
        self._down_since: dict[str, float] = {}
        self._up_since: dict[str, float] = {}
        self._alerted: dict[str, float] = self._load()          # camera id -> when it went down
        self._task: asyncio.Task[None] | None = None

    def _load(self) -> dict[str, float]:
        try:
            data = json.loads(self.state_path.read_text())
            return {str(k): float(v) for k, v in data.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, AttributeError):
            log.warning("%s unreadable; starting without open camera alerts", self.state_path.name)
            return {}

    def _save(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._alerted))
            tmp.replace(self.state_path)
        except OSError:
            log.warning("could not save %s", self.state_path.name)

    def check(self) -> None:
        if self.offline_after_s <= 0:
            return
        now = self.clock()
        before = dict(self._alerted)
        watched = {c.id: c for c in list(self.cameras()) if c.enabled}
        for gone in [k for k in {*self._down_since, *self._alerted} if k not in watched]:    # deleted or switched off
            self._down_since.pop(gone, None)
            self._up_since.pop(gone, None)
            self._alerted.pop(gone, None)
        for cid, cam in watched.items():
            if cam.status == "offline":
                self._up_since.pop(cid, None)
                since = self._down_since.setdefault(cid, now)
                if cid not in self._alerted and now - since >= self.offline_after_s:
                    self._alerted[cid] = since
                    self._emit(cam, "camera_offline", "high", now, since,
                               card("CAMERA OFFLINE", [cam.name or cid, f"No video for {duration_text(now - since)}"],
                                    (60, 60, 230)))
            elif cam.status in UP:                         # "connecting" is neither: the timers keep running
                self._down_since.pop(cid, None)
                if cid not in self._alerted:
                    continue
                if now - self._up_since.setdefault(cid, now) >= self.recovered_after_s:
                    since, up = self._alerted.pop(cid), self._up_since.pop(cid)
                    self._emit(cam, "camera_online", "info", now, since,
                               card("CAMERA BACK ONLINE", [cam.name or cid, f"Was down for {duration_text(up - since)}"],
                                    (80, 190, 80)))
        if self._alerted != before:
            self._save()

    def _emit(self, cam: Any, kind: str, severity: str, now: float, down_since: float, frame: np.ndarray) -> None:
        extra = {"source": "system", "ongoing": False, "ended_at": iso(now), "down_since": iso(down_since),
                 "reason": getattr(cam, "status_reason", None) if kind == "camera_offline" else None}
        try:
            self.events.process({"kind": "created", "camera_id": cam.id, "type": kind, "severity": severity, "ts": now,
                                 "extra": extra}, "system", ALGORITHM_ID, frame)
        except Exception:  # noqa: BLE001 — a storage problem must not stop the monitor
            log.exception("could not record %s for %s", kind, cam.id)

    def start(self) -> None:
        if self._task is None and self.offline_after_s > 0:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY_S)
            try:
                self.check()
            except Exception:  # noqa: BLE001
                log.exception("camera health check failed")
