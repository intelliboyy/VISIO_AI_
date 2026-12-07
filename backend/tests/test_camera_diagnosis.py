"""Sub-stream fallback + precise failure reasons (fake MediaMTX, fake network)."""
import asyncio
from pathlib import Path

import pytest

from app import cameras as cam_mod
from app.cameras import CameraRegistry, path_configs
from tests.test_cameras import FakeMtx

UNREACHABLE = (False, "HOST_UNREACHABLE", "no device answers at 192.168.1.39 (IP address changed? device asleep? Wi-Fi client isolation?)")
REFUSED = (False, "CONNECTION_REFUSED", "192.168.1.41 is up but nothing listens on port 8554 (stream app stopped or wrong port)")
OK = (True, "REACHABLE", "ok")


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def env(tmp_path: Path, network: dict[str, tuple], **cam):
    mtx = FakeMtx()
    reg = CameraRegistry(mtx, store_path=tmp_path / "c.json")  # type: ignore[arg-type]
    reg.refresh_probe = lambda c, delay=0: asyncio.sleep(0)  # type: ignore[assignment]
    calls = []

    async def fake_reach(host, port, timeout_s=2.0):
        calls.append((host, port))
        return network[host]
    cam_mod.tcp_reachability = fake_reach  # patched module function used by the registry
    c = await reg.create({"id": "CAM-3", "name": "Phone", "source_type": "rtsp", **cam})
    events = []
    reg.on_status_change = lambda x: events.append(x.status)
    return reg, mtx, c, calls, events


@pytest.fixture(autouse=True)
def restore_reach():
    original = cam_mod.tcp_reachability
    yield
    cam_mod.tcp_reachability = original


def test_broken_substream_falls_back_to_main_and_recovers(tmp_path) -> None:
    async def scenario():
        reg, mtx, c, calls, events = await env(tmp_path, {"192.168.1.41": OK, "192.168.1.39": UNREACHABLE},
                                              source_uri="rtsp://192.168.1.41:8554", sub_uri="rtsp://192.168.1.39:8554")
        assert c.tile_path == "cam-3-sub" and mtx.conf["cam-3"]["sourceOnDemand"] is True
        await reg.tick()
        assert c.status == "connecting" and not c.sub_fallback          # grace period: give the sub-stream time
        c.provisioned_at -= 60
        await reg.tick()
        assert c.sub_fallback and c.tile_path == "cam-3"                 # tiles/analytics now use the main stream
        assert mtx.conf["cam-3"]["sourceOnDemand"] is False              # main became the always-on stream
        assert "cam-3-sub" in mtx.conf                                   # sub still provisioned → recovery noticed
        mtx.runtime["cam-3"] = {"ready": True, "inboundBytes": 100}
        await reg.tick()
        assert c.status == "degraded" and "192.168.1.39" in c.status_reason and "main stream" in c.status_reason
        mtx.runtime["cam-3-sub"] = {"ready": True, "inboundBytes": 100}   # sub-stream fixed
        await reg.tick()
        assert not c.sub_fallback and c.tile_path == "cam-3-sub" and mtx.conf["cam-3"]["sourceOnDemand"] is True
        return events
    events = run(scenario())
    assert "degraded" in events


def test_both_streams_down_reports_the_network_reason(tmp_path) -> None:
    async def scenario():
        reg, mtx, c, calls, events = await env(tmp_path, {"192.168.1.39": UNREACHABLE}, source_uri="rtsp://192.168.1.39:8554")
        c.provisioned_at -= 60
        await reg.tick()
        return c
    c = run(scenario())
    assert c.status == "offline" and "no device answers at 192.168.1.39" in c.status_reason


def test_refused_and_reachable_but_no_stream_reasons(tmp_path) -> None:
    async def scenario():
        reg, mtx, c, calls, events = await env(tmp_path, {"192.168.1.41": REFUSED}, source_uri="rtsp://192.168.1.41:8554")
        c.provisioned_at -= 60
        await reg.tick()
        refused = c.status_reason
        reg._reach_cache.clear()

        async def reachable(host, port, timeout_s=2.0):
            return OK
        cam_mod.tcp_reachability = reachable
        await reg.tick()
        return refused, c.status_reason
    refused, no_stream = run(scenario())
    assert "nothing listens on port 8554" in refused
    assert "does not start" in no_stream


def test_reachability_is_cached(tmp_path) -> None:
    async def scenario():
        reg, mtx, c, calls, events = await env(tmp_path, {"192.168.1.39": UNREACHABLE}, source_uri="rtsp://192.168.1.39:8554")
        c.provisioned_at -= 60
        for _ in range(5):
            await reg.tick()
        return calls
    assert len(run(scenario())) == 1                                     # 5 ticks within 10 s → one network probe


def test_editing_the_source_clears_fallback(tmp_path) -> None:
    async def scenario():
        reg, mtx, c, calls, events = await env(tmp_path, {"192.168.1.41": OK, "192.168.1.39": UNREACHABLE},
                                              source_uri="rtsp://192.168.1.41:8554", sub_uri="rtsp://192.168.1.39:8554")
        c.provisioned_at -= 60
        await reg.tick()
        assert c.sub_fallback
        await reg.update("CAM-3", {"sub_uri": "rtsp://192.168.1.41:8554/sub"})
        return c, path_configs(c)
    c, conf = run(scenario())
    assert not c.sub_fallback and conf["cam-3"]["sourceOnDemand"] is True and conf["cam-3-sub"]["source"].endswith("/sub")
