"""Session manager + engine with a fake ingest (synthetic frames) and fake MediaMTX.

Real asyncio timing, short runs. Each test checks one rule of the contract / spec.
"""
import asyncio
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.analytics import sessions as sess_mod
from app.analytics.engine import AnalyticsEngine
from app.analytics.ingest import FrameSlot
from app.analytics.scheduler import FrameMeta, Scheduler
from app.analytics.sessions import SessionError, SessionManager
from app.cameras import CameraError, CameraRegistry
from tests.test_cameras import FakeMtx


class FakePipe:
    def __init__(self, camera_id: str, fps: float) -> None:
        self.camera_id, self.fps = camera_id, fps
        self.slot = FrameSlot()
        self.received = self.consumed = 0
        self.task = asyncio.create_task(self._run())
        self.paused = False

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(1.0 / self.fps)
            if not self.paused:
                self.slot = FrameSlot(np.zeros((36, 64, 3), np.uint8), self.slot.seq + 1, time.monotonic(), 64, 36)
                self.received += 1

    def take(self):
        self.consumed += 1
        return self.slot.frame

    def decode_fps(self) -> float:
        return self.fps


class FakeIngest:
    def __init__(self) -> None:
        self.pipelines: dict[str, FakePipe] = {}
        self.ensure_calls = 0

    async def ensure(self, camera_id, rtsp_url, src_size, fps, keyframe_only=False):
        self.ensure_calls += 1
        if camera_id not in self.pipelines:
            self.pipelines[camera_id] = FakePipe(camera_id, max(fps, 10))
        return self.pipelines[camera_id]

    async def release(self, camera_id):
        pipe = self.pipelines.pop(camera_id, None)
        if pipe:
            pipe.task.cancel()

    async def close(self):
        for cid in list(self.pipelines):
            await self.release(cid)

    def frames(self):
        return {cid: p.slot.meta() for cid, p in self.pipelines.items()}

    def stats(self):
        return {"cameras_decoding": len(self.pipelines), "decode_fps_total": 0, "dropped_pct": 0}


async def make_env(tmp_path: Path, n_cams: int = 6, monkeypatch=None):
    if monkeypatch:
        monkeypatch.setattr(sess_mod, "WARMUP_S", 1.0)
    mtx = FakeMtx()
    reg = CameraRegistry(mtx, store_path=tmp_path / "cams.json")  # type: ignore[arg-type]
    reg.refresh_probe = lambda cam, delay=0: asyncio.sleep(0)  # type: ignore[assignment]
    for i in range(1, n_cams + 1):
        cam = await reg.create({"id": f"CAM-{i:03d}", "name": f"Cam {i}", "source_type": "rtsp", "source_uri": f"rtsp://h/{i}"})
        cam.status = "online"
    engine = AnalyticsEngine(scheduler=Scheduler(initial_throughput=10), ingest=FakeIngest())  # type: ignore[arg-type]
    mgr = SessionManager(reg, engine, store_path=tmp_path / "sessions.json")
    reg.session_of_camera = lambda cid: (s.id if (s := mgr.session_of(cid)) else None)
    reg.analytics_of_camera = mgr.camera_analytics
    engine.start()
    return reg, engine, mgr


def dto(cams, ms=20, target=5, displayed=(), algorithm="noop"):
    return {"algorithm_id": algorithm, "cameras": [
        {"camera_id": c, "config": {"simulated_infer_ms": ms}, "target_fps": target, "mode": "displayed" if c in displayed else "headless"} for c in cams]}


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def stats_of(mgr, sid):
    return {c["camera_id"]: c for c in mgr.to_api(mgr.get(sid))["cameras"]}


# ------------------------------------------------------------------ capacity behaviour (real timing)
def test_under_capacity_each_camera_gets_its_target(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 3, monkeypatch)
        s = await mgr.create(dto(["CAM-001", "CAM-002", "CAM-003"], ms=20, target=4))   # 50 fps capacity ≫ 12 requested
        await asyncio.sleep(6.5)
        await mgr.tick()
        out = (mgr.get(s.id).status, stats_of(mgr, s.id), mgr.capacity())
        await engine.stop()
        return out
    status, cams, cap = run(scenario())
    assert status == "running"
    for c in cams.values():
        assert c["effective_fps"] == pytest.approx(4, abs=0.6), c
        assert c["health"] == "ok" and c["lag_ms"] is not None and c["lag_ms"] < 300
    assert cap["max_sustainable_analysis_fps"] == pytest.approx(50, rel=0.25)


def test_over_capacity_shares_fairly_and_reports_degraded(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 6, monkeypatch)
        cams = [f"CAM-{i:03d}" for i in range(1, 7)]
        prediction = mgr.validate(dto(cams, ms=100, target=5))                   # 10 fps capacity, 30 requested
        s = await mgr.create(dto(cams, ms=100, target=5))
        await asyncio.sleep(7)
        await mgr.tick()
        out = (prediction, mgr.get(s.id).status, stats_of(mgr, s.id))
        await engine.stop()
        return out
    prediction, status, cams = run(scenario())
    assert prediction["valid"] and any(w["code"] == "OVER_CAPACITY" for w in prediction["warnings"])
    assert prediction["capacity"]["predicted_effective_fps_per_camera"] == pytest.approx(10 / 6, abs=0.05)
    assert status == "degraded"                                                   # honest, not "running"
    fps = [c["effective_fps"] for c in cams.values()]
    assert sum(fps) == pytest.approx(9.5, abs=1.2)                               # worker ≈ saturated (thread overhead)
    assert max(fps) - min(fps) <= 0.6                                            # fair


def test_displayed_camera_gets_more_than_headless(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 3, monkeypatch)
        s = await mgr.create(dto(["CAM-001", "CAM-002", "CAM-003"], ms=100, target=10, displayed=["CAM-001"]))
        await asyncio.sleep(7)
        out = stats_of(mgr, s.id)
        await engine.stop()
        return out
    cams = run(scenario())
    assert cams["CAM-001"]["effective_fps"] > 1.6 * cams["CAM-002"]["effective_fps"]   # weight 2 vs 1 → 5 : 2.5 : 2.5


# ------------------------------------------------------------------ rules
def test_camera_conflict_and_release_on_stop(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 2, monkeypatch)
        a = await mgr.create(dto(["CAM-001"]))
        with pytest.raises(SessionError) as exc:
            await mgr.create(dto(["CAM-001", "CAM-002"]))
        assert exc.value.status == 409 and exc.value.code == "CAMERA_CONFLICT"
        assert mgr.camera_analytics("CAM-001") == {"session_id": a.id, "algorithm_id": "noop", "mode": "headless"}
        await mgr.stop(a.id)
        await mgr.stop(a.id)                                                     # idempotent
        assert engine.scheduler.cams == {} and engine.ingest.pipelines == {}
        b = await mgr.create(dto(["CAM-001", "CAM-002"]))
        assert b.status in ("starting", "running")
        await engine.stop()
    run(scenario())


def test_display_limit_20_across_sessions(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 25, monkeypatch)
        ids = [f"CAM-{i:03d}" for i in range(1, 26)]
        with pytest.raises(SessionError) as exc:
            await mgr.create(dto(ids[:21], displayed=ids[:21]))
        assert exc.value.code == "DISPLAY_LIMIT_EXCEEDED" and exc.value.status == 409
        a = await mgr.create(dto(ids[:15], displayed=ids[:15]))
        b = await mgr.create(dto(ids[15:25], displayed=ids[15:20]))           # 15 + 5 = 20 ok
        with pytest.raises(SessionError) as exc2:
            await mgr.set_display_set(b.id, ids[15:21])                         # 15 + 6 = 21
        assert exc2.value.code == "DISPLAY_LIMIT_EXCEEDED"
        await mgr.set_display_set(a.id, ids[:10])                               # free 5
        await mgr.set_display_set(b.id, ids[15:25])                             # now 10 + 10 = 20 ok
        assert mgr.displayed_count() == 20
        assert engine.scheduler.cams["CAM-016"].displayed and not engine.scheduler.cams["CAM-011"].displayed
        await engine.stop()
    run(scenario())


@pytest.mark.parametrize("case,code", [
    ({"algorithm_id": "nope"}, "UNKNOWN_ALGORITHM"),
    ({"algorithm_id": "planned_example"}, "NOT_AVAILABLE"),                     # a planned (unimplemented) algorithm
    ({"algorithm_id": "restricted_zone_intrusion", "cameras": [{"camera_id": "CAM-001", "config": {"zones": [{"zone_id": "Z", "polygon": [[0, 0], [1, 1], [1, 0], [0, 1]]}]}}]}, "INVALID_CONFIG"),  # self-intersecting
    ({"cameras": [{"camera_id": "CAM-404"}]}, "NOT_FOUND"),
    ({"cameras": [{"camera_id": "CAM-001", "config": {"simulated_infer_ms": -5}}]}, "INVALID_CONFIG"),
    ({"cameras": [{"camera_id": "CAM-001", "priority": 9}]}, "VALIDATION_ERROR"),
    ({"cameras": [{"camera_id": "CAM-001"}, {"camera_id": "CAM-001"}]}, "DUPLICATE"),
    ({"cameras": []}, "NO_CAMERAS"),
])
def test_validation_errors(tmp_path, monkeypatch, case, code) -> None:
    from app.analytics.algorithms import REGISTRY, PlannedAlgorithm
    monkeypatch.setitem(REGISTRY, "planned_example", PlannedAlgorithm(id="planned_example", name="Planned example"))
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 2, monkeypatch)
        body = {"algorithm_id": "noop", "cameras": [{"camera_id": "CAM-001"}], **case}
        result = mgr.validate(body)
        with pytest.raises(SessionError):
            await mgr.create(body)
        await engine.stop()
        return result
    result = run(scenario())
    assert not result["valid"] and code in [e["code"] for e in result["errors"]], result["errors"]


def test_disabled_is_error_offline_is_warning(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 2, monkeypatch)
        reg.cameras["CAM-001"].enabled = False
        reg.cameras["CAM-002"].status = "offline"
        out = mgr.validate(dto(["CAM-001", "CAM-002"]))
        await engine.stop()
        return out
    out = run(scenario())
    assert [e["code"] for e in out["errors"]] == ["CAMERA_DISABLED"]
    assert [w["code"] for w in out["warnings"]] == ["CAMERA_OFFLINE"]


def test_pause_stops_analysis_and_resume_continues(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 1, monkeypatch)
        s = await mgr.create(dto(["CAM-001"], target=5))
        await asyncio.sleep(1.5)
        await mgr.pause(s.id)
        before = engine.tasks["CAM-001"].frames_analysed
        await asyncio.sleep(1.5)
        during = engine.tasks["CAM-001"].frames_analysed
        await mgr.resume(s.id)
        await asyncio.sleep(1.5)
        after = engine.tasks["CAM-001"].frames_analysed
        await engine.stop()
        return before, during, after
    before, during, after = run(scenario())
    assert before >= 5 and during == before and after >= during + 5


def test_hot_config_update_does_not_restart_ingest(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 1, monkeypatch)
        s = await mgr.create(dto(["CAM-001"], ms=20, target=30))
        await asyncio.sleep(2)
        pipe_before = engine.ingest.pipelines["CAM-001"]
        fast = engine.scheduler.throughput
        assert (await mgr.update_camera_config(s.id, "CAM-001", {"simulated_infer_ms": 100})) == {"status": "applied"}
        await asyncio.sleep(3)
        slow = engine.scheduler.throughput
        with pytest.raises(SessionError):
            await mgr.update_camera_config(s.id, "CAM-001", {"simulated_infer_ms": "x"})
        same_pipe = engine.ingest.pipelines["CAM-001"] is pipe_before
        await engine.stop()
        return fast, slow, same_pipe
    fast, slow, same_pipe = run(scenario())
    assert same_pipe
    assert fast > 30 and slow == pytest.approx(10, rel=0.3)


def test_camera_offline_marks_health_and_frees_capacity(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 2, monkeypatch)
        s = await mgr.create(dto(["CAM-001", "CAM-002"], ms=100, target=10))
        await asyncio.sleep(2)
        reg.cameras["CAM-002"].status = "offline"
        await mgr.tick()
        await asyncio.sleep(4)
        await mgr.tick()
        out = (stats_of(mgr, s.id), engine.scheduler.cams["CAM-001"].budget)
        await engine.stop()
        return out
    cams, budget = run(scenario())
    assert cams["CAM-002"]["health"] == "offline"
    assert budget == pytest.approx(engine_capacity := budget) and budget > 8              # CAM-001 gets the whole worker


def test_camera_cannot_be_deleted_or_renamed_while_in_session(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 1, monkeypatch)
        s = await mgr.create(dto(["CAM-001"]))
        with pytest.raises(CameraError) as d:
            await reg.delete("CAM-001")
        with pytest.raises(CameraError) as r:
            await reg.update("CAM-001", {"new_id": "CAM-777"})
        await mgr.stop(s.id)
        await reg.delete("CAM-001")                                             # fine after stop
        await engine.stop()
        return d.value.code, r.value.code
    assert run(scenario()) == ("CAMERA_IN_SESSION", "CAMERA_IN_SESSION")


def test_sessions_are_restored_after_restart(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 3, monkeypatch)
        a = await mgr.create(dto(["CAM-001"]))
        b = await mgr.create(dto(["CAM-002"]))
        c = await mgr.create(dto(["CAM-003"]))
        await mgr.pause(b.id)
        await mgr.stop(c.id)
        await engine.stop()
        # "restart": new engine + manager on the same files
        engine2 = AnalyticsEngine(scheduler=Scheduler(), ingest=FakeIngest())  # type: ignore[arg-type]
        mgr2 = SessionManager(reg, engine2, store_path=tmp_path / "sessions.json")
        engine2.start()
        await mgr2.startup()
        await asyncio.sleep(1.5)
        out = ({sid: s.status for sid, s in mgr2.sessions.items()}, set(engine2.scheduler.cams),
               engine2.scheduler.cams["CAM-002"].paused, engine2.tasks["CAM-001"].frames_analysed)
        await mgr2.shutdown()
        await engine2.stop()
        return a.id, b.id, c.id, out
    a, b, c, (statuses, scheduled, b_paused, analysed) = run(scenario())
    assert statuses[a] == "starting" and statuses[b] == "paused" and statuses[c] == "stopped"
    assert scheduled == {"CAM-001", "CAM-002"} and b_paused and analysed > 0


def test_one_camera_crash_does_not_stop_others(tmp_path, monkeypatch) -> None:
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 2, monkeypatch)
        s = await mgr.create(dto(["CAM-001", "CAM-002"], target=5))
        original = engine.tasks["CAM-001"].algorithm

        class Boom(type(original)):  # type: ignore[misc]
            def process(self, state, meta, detections):
                raise RuntimeError("boom")
        engine.tasks["CAM-001"].algorithm = Boom()
        await asyncio.sleep(2)
        out = (engine.tasks["CAM-001"].errors, engine.tasks["CAM-001"].last_error, engine.tasks["CAM-002"].frames_analysed)
        await engine.stop()
        return out
    errors, last_error, other = run(scenario())
    assert errors >= 5 and "boom" in last_error and other >= 8


def test_stopped_session_keeps_last_camera_stats(tmp_path, monkeypatch) -> None:
    """After stop, the API still answers "did it run?" (frames analysed etc.) instead of reporting zeros."""
    async def scenario():
        reg, engine, mgr = await make_env(tmp_path, 1, monkeypatch)
        s = await mgr.create(dto(["CAM-001"], ms=20, target=4))
        await asyncio.sleep(3)
        running = stats_of(mgr, s.id)["CAM-001"]["frames_analysed"]
        await mgr.stop(s.id)
        stopped = mgr.to_api(mgr.get(s.id))["cameras"][0]
        await engine.stop()
        return running, stopped
    running, stopped = run(scenario())
    assert running > 0
    assert stopped["frames_analysed"] >= running and stopped["effective_fps"] == 0.0
