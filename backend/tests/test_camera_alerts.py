"""camera_offline / camera_online events: debounce, flapping, restarts and the generated snapshot."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import cv2
import pytest

from app.camera_alerts import CameraHealthAlerts
from app.events import EventStore
from app.security.routing import EVENT_TYPE_IDS


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.now = 1_800_000_000.0
        self.cam = SimpleNamespace(id="CAM-001", name="Main Gate", enabled=True, status="online", status_reason=None)
        self.cams = [self.cam]
        self.root = tmp_path
        self.store = EventStore(tmp_path)
        self.created: list[dict] = []
        self.store.on_created = self.created.append
        self.monitor = self.new_monitor()

    def new_monitor(self) -> CameraHealthAlerts:
        return CameraHealthAlerts(self.store, self.root / "camera_alerts.json", lambda: self.cams, offline_after_s=120,
                                  recovered_after_s=30, clock=lambda: self.now)

    def run(self, status: str, seconds: int) -> list[str]:
        """Hold `status` for `seconds`, checking every 5 s; the event types raised meanwhile."""
        first = len(self.created)
        self.cam.status = status
        for _ in range(seconds // 5 + 1):
            self.monitor.check()
            self.now += 5
        return [e["type"] for e in self.created[first:]]


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_short_drops_raise_nothing(env: Env) -> None:
    assert env.run("offline", 100) == [] and env.run("online", 60) == [] and env.run("offline", 100) == []


def test_one_offline_event_then_one_online_event_with_snapshots(env: Env) -> None:
    assert env.run("offline", 600) == ["camera_offline"]
    assert env.run("online", 20) == []                                      # not yet stable
    assert env.run("online", 60) == ["camera_online"]
    assert env.run("online", 300) == []
    down, up = env.created
    assert (down["severity"], up["severity"], down["algorithm_id"]) == ("high", "info", "camera_health")
    assert down["camera_id"] == "CAM-001" and down["payload"]["ongoing"] is False and up["payload"]["down_since"]
    image = cv2.imread(str(env.store.snapshot_path(down["id"])))
    assert image is not None and image.shape == (360, 640, 3)
    assert {"camera_offline", "camera_online"} <= EVENT_TYPE_IDS


def test_flapping_and_connecting_do_not_repeat_or_reset(env: Env) -> None:
    assert env.run("offline", 60) == [] and env.run("connecting", 20) == []
    assert env.run("offline", 60) == ["camera_offline"]                     # "connecting" did not restart the clock
    for _ in range(5):
        assert env.run("online", 10) == [] and env.run("offline", 60) == []


def test_restart_neither_repeats_nor_forgets(env: Env) -> None:
    assert env.run("offline", 200) == ["camera_offline"]
    env.monitor = env.new_monitor()
    assert env.run("offline", 300) == []
    env.monitor = env.new_monitor()
    assert env.run("online", 60) == ["camera_online"]


def test_switched_off_or_deleted_cameras_are_silent(env: Env) -> None:
    env.cam.enabled = False
    assert env.run("offline", 600) == []
    env.cam.enabled = True
    assert env.run("offline", 200) == ["camera_offline"]
    env.cams.clear()
    env.monitor.check()
    env.cams.append(env.cam)
    assert env.run("online", 60) == []


def test_zero_switches_the_events_off(env: Env) -> None:
    env.monitor.offline_after_s = 0
    assert env.run("offline", 600) == []
