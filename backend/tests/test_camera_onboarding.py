"""Camera onboarding without a "Test connection" step: background source check, TCP→UDP fallback, error reasons,
H.264 transcoding paths, recent sources (API + registry hook)."""
import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cameras as cam_mod
from app import source_check
from app.cameras import CameraRecord, CameraRegistry, path_configs
from app.rtsp_describe import Described
from app.recent_sources import RecentSources
from tests.test_cameras import FakeMtx

OK_H264 = Described(ok=True, codec="h264")
OK_HEVC = Described(ok=True, codec="hevc")
REACHABLE = (True, "REACHABLE", "ok")


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture()
def net(monkeypatch):
    """Scripted describe() results per uri-suffix and reachability."""
    state = {"reach": REACHABLE, "answers": {}, "calls": []}

    async def fake_reach(host, port, timeout_s=2.0):
        return state["reach"]

    async def fake_describe(uri, verify_tls=True, pinned_fingerprint=None, timeout_s=5.0):
        state["calls"].append((uri, verify_tls, pinned_fingerprint))
        return state["answers"].get(uri.rsplit("/", 1)[-1], state["answers"].get("*", Described(ok=False, error_code="TIMEOUT", error="slow")))

    monkeypatch.setattr(source_check, "tcp_reachability", fake_reach)
    monkeypatch.setattr(source_check, "describe", fake_describe)
    return state


# ------------------------------------------------------------------ transport / codec / errors
def test_udp_only_camera_is_remembered_as_udp(net) -> None:
    net["answers"] = {"*": Described(ok=True, codec="h264", transport="udp")}
    res = run(source_check.check_rtsp("rtsp://10.0.0.5:554/x", None))
    assert res.ok and res.transport == "udp" and not res.transcode_main


@pytest.mark.parametrize("code", ["AUTH_FAILED", "STREAM_NOT_FOUND", "TLS_UNTRUSTED"])
def test_final_errors_are_reported_as_is(net, code) -> None:
    net["answers"] = {"*": Described(ok=False, error_code=code, error="boom")}
    res = run(source_check.check_rtsp("rtsp://10.0.0.5:554/x", None))
    assert not res.ok and res.error_code == code and res.error == "boom"


def test_silent_host_gets_the_network_reason(net) -> None:
    net["reach"] = (False, "HOST_UNREACHABLE", "no device answers at 10.0.0.5")
    res = run(source_check.check_rtsp("rtsp://10.0.0.5:554/x", None))
    assert not res.ok and res.error_code == "HOST_UNREACHABLE"


def test_codec_decides_transcoding_and_broken_substream_is_ignored(net) -> None:
    net["answers"] = {"main": Described(ok=True, codec="hevc"), "sub": Described(ok=False, error_code="STREAM_NOT_FOUND", error="x")}
    res = run(source_check.check_rtsp("rtsp://10.0.0.5:554/main", "rtsp://10.0.0.5:554/sub"))
    assert res.ok and res.transcode_main and res.sub is None and not res.transcode_sub


def test_self_signed_option_disables_verification_and_pins(net) -> None:
    net["answers"] = {"*": Described(ok=True, codec="h264", fingerprint="AB" * 32)}
    res = run(source_check.check_rtsp("rtsps://10.0.0.5/x", None, accept_self_signed=True, pinned_fingerprint="CD" * 32))
    assert res.fingerprint == "AB" * 32 and net["calls"][0][1:] == (False, "CD" * 32)
    run(source_check.check_rtsp("rtsps://10.0.0.5/x", None))
    assert net["calls"][-1][1:] == (True, None)                                      # default: certificate verified


# ------------------------------------------------------------------ registry: MediaMTX is the source of truth
class PullMtx(FakeMtx):
    """Fake MediaMTX whose pull paths deliver bytes only for the transports in `flows_on` (rising counter, track codec as set)."""

    def __init__(self) -> None:
        super().__init__()
        self.flows_on = {"tcp"}
        self.codec = "H264"
        self.counter = 0
        self.frozen = False

    async def refresh_runtime(self):
        if self.down:
            raise MediaMTXError("down")
        self.counter += 1000
        rt = {}
        for name, conf in self.conf.items():
            pull = conf.get("source") != "publisher"
            if conf.get("sourceOnDemand"):
                continue                                   # on-demand pull paths are idle until someone watches
            if (pull and conf.get("rtspTransport") in self.flows_on) or (not pull and any(n + "-web" == name for n in self.conf if (n in rt))):
                rt[name] = {"ready": True, "inboundBytes": 5 if self.frozen else self.counter, "inboundFramesInError": 0,
                            "tracks2": [{"codec": "H264" if name.endswith("-web") else self.codec, "codecProps": {"width": 1280, "height": 720}}]}
        self.runtime = rt
        return rt


@pytest.fixture(autouse=True)
def fast_windows(monkeypatch):
    monkeypatch.setattr(cam_mod, "CONNECT_WINDOW_LAN_S", 0.6)
    monkeypatch.setattr(cam_mod, "CONNECT_WINDOW_INTERNET_S", 0.6)
    monkeypatch.setattr(cam_mod, "FAST_WATCH_STEP_S", 0.01)


async def make(tmp_path: Path, monkeypatch, mtx=None, info=False, **cam):
    mtx = mtx or FakeMtx()
    reg = CameraRegistry(mtx, store_path=tmp_path / "c.json")  # type: ignore[arg-type]
    if not info:                                              # no real ffprobe against a MediaMTX that is not there
        reg.refresh_probe = lambda c, delay=0: asyncio.sleep(0)  # type: ignore[assignment]
        reg._refresh_info = lambda c, g, delay: asyncio.sleep(0)  # type: ignore[assignment]
    monkeypatch.setattr(cam_mod, "tcp_reachability", lambda *a, **k: asyncio.sleep(0, REACHABLE))
    c = await reg.create({"id": "CAM-1", "name": "Cam", "source_type": "rtsp", **cam})
    return reg, mtx, c


def test_wrong_password_shows_offline_with_reason_at_once(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": Described(ok=False, error_code="AUTH_FAILED", error="Wrong username or password (401).")}
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, source_uri="rtsp://admin:bad@10.0.0.5/x")
        await reg.tick()
        assert cam.status == "connecting" and cam.status_reason                    # check not finished yet: waits
        t0 = time.monotonic()
        await reg.check_source(cam)
        assert time.monotonic() - t0 < 0.3                                          # failed check ends the wait early (not the full window)
        await reg.tick()
        assert cam.status == "offline" and "username or password" in cam.status_reason
        mtx.runtime["cam-1"] = {"ready": True, "inboundBytes": 10, "inboundFramesInError": 0}   # fixed on the camera side
        await reg.tick()
        assert cam.status == "online" and cam.status_reason is None and cam.source_error is None
    run(scenario())


def test_tcp_fails_udp_works_in_mediamtx_persists_udp_after_bytes_flow(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": Described(ok=True, codec="h264", transport="tcp")}      # the check cannot tell: it says tcp
    async def scenario():
        mtx = PullMtx()
        mtx.flows_on = {"udp"}
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        assert cam.transport == "udp" and mtx.conf["cam-1"]["rtspTransport"] == "udp" and cam.source_error is None
        reg2 = CameraRegistry(mtx, store_path=tmp_path / "c.json")  # type: ignore[arg-type]
        reg2.load()
        assert reg2.cameras["CAM-1"].transport == "udp"
    run(scenario())


def test_check_ok_but_mediamtx_cannot_pull_is_offline_with_scrubbed_log_line(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": Described(ok=True, codec="h264", transport="tcp")}
    log_file = tmp_path / "mediamtx.log"
    log_file.write_text("2026/11/22 10:00:00 INF other\n2026/11/22 10:00:01 ERR [path cam-1] [RTSP source] "
                        "bad status code: 400 (rtsp://admin:hunter2@10.0.0.5/x)\n")
    monkeypatch.setenv("VMS_MEDIAMTX_LOG", str(log_file))
    async def scenario():
        mtx = PullMtx()
        mtx.flows_on = set()                                     # MediaMTX gets nothing on either transport
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://admin:hunter2@10.0.0.5/x")
        await reg.check_source(cam)
        await reg.tick()
        assert cam.status == "offline" and cam.source_error_code == "PULL_FAILED"
        assert "camera answers, but the media server cannot pull the stream" in cam.status_reason
        assert "bad status code: 400" in cam.status_reason and "hunter2" not in cam.status_reason
        assert cam.transport == "tcp" and mtx.conf["cam-1"]["rtspTransport"] == "tcp"     # trial UDP reverted, nothing persisted as udp
    run(scenario())


def test_udp_ok_in_check_but_blocked_for_mediamtx_never_persists_udp(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": Described(ok=True, codec="h264", transport="udp")}
    async def scenario():
        mtx = PullMtx()
        mtx.flows_on = {"nothing"}
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        assert cam.transport == "tcp" and cam.source_error_code == "PULL_FAILED"
        assert '"transport"' not in (tmp_path / "c.json").read_text() or '"transport": "tcp"' in (tmp_path / "c.json").read_text()
    run(scenario())


def test_mediamtx_wins_over_a_failing_check(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": Described(ok=False, error_code="AUTH_FAILED", error="Wrong username or password (401).")}   # digest quirk
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, mtx=PullMtx(), source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        await reg.tick()
        assert cam.status == "online" and cam.source_error is None
    run(scenario())


def test_ready_but_constant_bytes_is_not_flowing(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": Described(ok=True, codec="h264")}
    async def scenario():
        mtx = PullMtx()
        mtx.frozen = True
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        assert cam.source_error_code == "PULL_FAILED"
    run(scenario())


def test_codec_and_web_copy_come_from_mediamtx_tracks_not_the_probe(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_H264}                                  # the probe says H.264 ...
    async def scenario():
        mtx = PullMtx()
        mtx.codec = "H265"                                           # ... MediaMTX's tracks say H.265: tracks win
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        await reg.tick()
        assert cam.codec == "hevc" and cam.transcode_main and "cam-1-web" in mtx.conf
        assert '"transcode_main": true' in (tmp_path / "c.json").read_text()
    run(scenario())


def test_probe_hint_for_an_unpulled_main_is_provisional_and_not_persisted(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_HEVC}
    async def scenario():
        mtx = PullMtx()
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/main", sub_uri="rtsp://10.0.0.5/sub")
        await reg.check_source(cam)                                  # sub flows (H.264 by tracks); main is on demand, never pulled
        assert cam.transcode_main and not cam.main_confirmed
        assert '"transcode_main": false' in (tmp_path / "c.json").read_text()
    run(scenario())


def test_h265_camera_gets_h264_web_path_while_analytics_keeps_original(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_HEVC}
    async def scenario():
        mtx = PullMtx()
        mtx.codec = "H265"
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        await reg.tick()
        assert set(mtx.conf) == {"cam-1", "cam-1-web"}
        web = mtx.conf["cam-1-web"]
        assert web["source"] == "publisher" and "-i rtsp://127.0.0.1:$RTSP_PORT/cam-1?src=web " in web["runOnDemand"]
        assert "libx264" in web["runOnDemand"] or "h264_vaapi" in web["runOnDemand"]
        assert cam.tile_path == "cam-1"                                           # analytics / snapshots: original
        api = reg.to_api(cam, "http://h:8889")
        assert api["stream"]["whep_url_sub"].endswith("/cam-1-web/whep") and api["stream"]["whep_url_main"].endswith("/cam-1-web/whep")
        assert api["transcoding"] and api["transcoding_note"] == "transcoding (H.265 camera)"
        mtx.codec = "H264"                                                        # camera switched back to H.264: the copy goes away
        await reg.tick()
        await reg.tick()
        assert set(mtx.conf) == {"cam-1"} and not reg.to_api(cam, "h")["transcoding"]
    run(scenario())


def test_h265_substream_copy_is_named_after_the_sub_path() -> None:
    cam = CameraRecord(id="CAM-2", name="x", source_type="rtsp", source_uri="rtsp://h/m", sub_uri="rtsp://h/s", transcode_sub=True)
    conf = path_configs(cam)
    assert set(conf) == {"cam-2", "cam-2-sub", "cam-2-sub-web"} and cam.web_tile_path == "cam-2-sub-web" and cam.web_main_path == "cam-2"


def test_wide_main_stream_is_scaled_in_software_only(monkeypatch) -> None:
    monkeypatch.setattr(cam_mod, "_hw_encode", False)
    cam = CameraRecord(id="C", name="x", source_type="rtsp", source_uri="rtsp://h/m", transcode_main=True, resolution={"w": 3840, "h": 2160})
    assert "-vf scale=1280:-2" in path_configs(cam)["c-web"]["runOnDemand"]
    monkeypatch.setattr(cam_mod, "_hw_encode", True)
    assert "scale=1280" not in path_configs(cam)["c-web"]["runOnDemand"]


def test_deleting_a_transcoded_camera_removes_the_web_path(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_HEVC}
    async def scenario():
        mtx = PullMtx()
        mtx.codec = "H265"
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        await reg.delete("CAM-1")
        assert mtx.conf == {}
    run(scenario())


def test_recent_source_recorded_once_when_first_online_and_survives_delete(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_H264}
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, source_uri="rtsp://u:pw@10.0.0.5/Streaming/Channels/101")
        reg.recent = RecentSources(tmp_path / "recent.json")
        await reg.tick()
        assert reg.recent.list_masked()["rtsp"] == []                             # not online yet
        mtx.runtime["cam-1"] = {"ready": True, "inboundBytes": 5, "inboundFramesInError": 0}
        await reg.tick()
        rows = reg.recent.list_masked()["rtsp"]
        assert len(rows) == 1 and rows[0]["source_uri"].startswith("rtsp://u:****@10.0.0.5:554/Streaming") and rows[0]["camera_name"] == "Cam"
        await reg.delete("CAM-1")
        assert len(reg.recent.list_masked()["rtsp"]) == 1
    run(scenario())


# ------------------------------------------------------------------ API
@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    fake = FakeMtx()
    monkeypatch.setattr("app.main.MediaMTX", lambda: fake)
    monkeypatch.setattr("app.main.CameraRegistry", lambda mtx: CameraRegistry(mtx, store_path=tmp_path / "cams.json"))
    monkeypatch.setattr(CameraRegistry, "refresh_probe", lambda self, cam, delay=0: asyncio.sleep(0))
    monkeypatch.setenv("VMS_DATA_DIR", str(tmp_path))
    from app.main import app
    with TestClient(app) as c:
        c.fake = fake  # type: ignore[attr-defined]
        c.recent = app.state.recent_sources  # type: ignore[attr-defined]
        yield c


def test_api_add_without_any_test_step_and_messy_link(client) -> None:
    r = client.post("/api/v1/cameras", json={"name": "Dock", "source_type": "rtsp", "source_uri": "192.168.1.108/cam/realmonitor?channel=1&subtype=0",
                                             "username": "admin", "password": "p@ss#1"})
    assert r.status_code == 201
    body = r.json()
    assert body["status"] in ("connecting", "offline") and body["source_uri"] == "rtsp://admin:****@192.168.1.108:554/cam/realmonitor?channel=1&subtype=0"
    assert client.fake.conf[body["id"].lower()]["source"] == "rtsp://admin:p%40ss%231@192.168.1.108:554/cam/realmonitor?channel=1&subtype=0"


def test_api_recent_sources_flow(client) -> None:
    client.recent.record_rtsp("rtsp://admin:Secr3t@192.168.1.20:554/Streaming/Channels/101", "rtsp://admin:Secr3t@192.168.1.20:554/Streaming/Channels/102",
                              "udp", "hevc", None, "Old gate", "2026-01-01T00:00:00Z")
    client.recent.record_usb("/dev/video0", {"width": 640, "height": 480, "fps": 30}, "Desk", "2026-01-02T00:00:00Z")
    listed = client.get("/api/v1/cameras/recent-sources")
    assert listed.status_code == 200 and "Secr3t" not in listed.text
    rtsp, usb = listed.json()["rtsp"][0], listed.json()["usb"][0]
    assert rtsp["label"] == "192.168.1.20 · /Streaming/Channels/101" and rtsp["source_uri"].count("****") == 1
    r = client.post("/api/v1/cameras", json={"name": "Gate again", "source_type": "rtsp", "recent_id": rtsp["id"]})
    assert r.status_code == 201 and r.json()["has_substream"] is True and r.json()["transport"] == "udp"
    assert client.fake.conf["cam-001"]["source"].startswith("rtsp://admin:Secr3t@") and client.fake.conf["cam-001"]["rtspTransport"] == "udp"
    assert client.post("/api/v1/cameras", json={"name": "Nope", "source_type": "rtsp", "recent_id": "zzz"}).status_code == 404
    assert client.post("/api/v1/cameras", json={"name": "Wrong kind", "source_type": "usb", "recent_id": rtsp["id"]}).status_code == 404
    assert client.delete(f"/api/v1/cameras/recent-sources/{rtsp['id']}").status_code == 204
    assert client.delete(f"/api/v1/cameras/recent-sources/{rtsp['id']}").status_code == 404
    assert client.get("/api/v1/cameras/recent-sources").json()["rtsp"] == [] and len(client.get("/api/v1/cameras/recent-sources").json()["usb"]) == 1


def test_api_rtsp_help_lists_vendor_paths(client) -> None:
    vendors = client.get("/api/v1/cameras/rtsp-help").json()["vendors"]
    assert {"Hikvision", "Dahua / CP Plus", "TP-Link Tapo"} <= {v["vendor"] for v in vendors}


# ------------------------------------------------------------------ 24/7 supervision
def test_hung_path_is_reset_but_not_more_often_than_the_minimum_interval(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_H264}
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, source_uri="rtsp://10.0.0.5/x")
        deleted = []
        orig = mtx.delete_path
        async def spy(name):
            if name in mtx.conf:                       # deleting a path that does not exist is a no-op, not a reset
                deleted.append(name)
            await orig(name)
        mtx.delete_path = spy
        mtx.runtime["cam-1"] = {"ready": True, "inboundBytes": 100, "inboundFramesInError": 0}      # frozen: never changes
        for _ in range(cam_mod.STALL_RESET_TICKS + 2):
            await reg.tick()
        assert deleted == ["cam-1"] and cam.path_resets == 1 and "cam-1" in mtx.conf                 # reset once, re-created
        for _ in range(cam_mod.STALL_RESET_TICKS + 2):
            await reg.tick()
        assert cam.path_resets == 1                                                                   # rate limited
        mtx.runtime["cam-1"]["inboundBytes"] = 200                                                    # data flows again
        await reg.tick()
        assert reg._stall["cam-1"][1] == 0
    run(scenario())


def test_offline_camera_is_rechecked_with_growing_jittered_delays(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": Described(ok=False, error_code="UNREACHABLE", error="down")}
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, source_uri="rtsp://10.0.0.5/x")
        reg._start_reconcile = lambda *a, **k: None          # count schedule decisions, do not run the checks
        t = [1000.0]
        monkeypatch.setattr(cam_mod.time, "monotonic", lambda: t[0])
        cam.source_error, cam.status = "down", "offline"
        delays = []
        for _ in range(9):
            cam.status = "offline"
            before = cam.recheck_failures
            await reg._recheck_if_offline(cam)               # arms the schedule
            t[0] = cam.next_recheck_at + 0.01
            await reg._recheck_if_offline(cam)
            if cam.recheck_failures > before:
                delays.append(cam.next_recheck_at - t[0])
        assert all(a < b * 1.6 or b >= 0.8 * cam_mod.RECHECK_MAX_S for a, b in zip(delays, delays[1:]))
        assert delays[0] < 0.8 * 5 * 2 * 1.5 and max(delays) <= cam_mod.RECHECK_MAX_S * 1.2 + 1 and max(delays) > 100
        cam.status = "online"
        await reg._recheck_if_offline(cam)
        assert cam.recheck_failures == 0
    run(scenario())


def test_transcoder_that_falls_behind_is_restarted(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_HEVC}
    async def scenario():
        mtx = PullMtx()
        mtx.codec = "H265"
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        dropped, analytics_dropped = [0], [0]
        async def sessions():
            return [{"id": "s1", "state": "read", "path": "cam-1", "query": "src=web", "outboundRTPPacketsDiscarded": dropped[0]},
                    # analytics / snapshots read the same raw path: their backlog must never restart the wall's transcoder
                    {"id": "s2", "state": "read", "path": "cam-1", "query": "", "outboundRTPPacketsDiscarded": analytics_dropped[0]}]
        mtx.rtsp_sessions = sessions
        deleted = []
        orig = mtx.delete_path
        async def spy(name):
            if name in mtx.conf:                       # deleting a path that does not exist is a no-op, not a reset
                deleted.append(name)
            await orig(name)
        mtx.delete_path = spy
        for _ in range(6):                                    # healthy transcoder, but a slow analytics reader
            analytics_dropped[0] += cam_mod.DRIFT_DISCARDED_PER_TICK * 4
            await reg.tick()
        assert deleted == []
        for _ in range(cam_mod.DRIFT_TICKS + 1):              # falling behind
            dropped[0] += cam_mod.DRIFT_DISCARDED_PER_TICK + 10
            await reg.tick()
        assert deleted == ["cam-1-web"] and "cam-1-web" in mtx.conf
        assert "/cam-1?src=web " in mtx.conf["cam-1-web"]["runOnDemand"]   # the transcoder tags its own read session
    run(scenario())


def test_camera_that_switches_to_h265_gets_a_web_copy_without_user_action(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_H264}
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        mtx.runtime["cam-1"] = {"ready": True, "inboundBytes": 1, "tracks2": [{"codec": "H265", "codecProps": {"width": 3840, "height": 2160}}]}
        await reg.tick()
        await reg.tick()
        assert cam.transcode_main and "cam-1-web" in mtx.conf and cam.resolution == {"w": 3840, "h": 2160}
        mtx.runtime["cam-1"] = {"ready": True, "inboundBytes": 9, "tracks2": [{"codec": "H264", "codecProps": {"width": 1280, "height": 720}}]}
        await reg.tick()
        await reg.tick()
        assert not cam.transcode_main and "cam-1-web" not in mtx.conf and cam.resolution == {"w": 1280, "h": 720}
    run(scenario())


def test_fast_watch_marks_online_without_waiting_for_the_monitor_tick(tmp_path, monkeypatch, net) -> None:
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, source_uri="rtsp://10.0.0.5/x")
        events = []
        reg.on_status_change = lambda c: events.append(c.status)
        monkeypatch.setattr(cam_mod, "FAST_WATCH_STEP_S", 0.01)
        task = asyncio.create_task(reg._fast_watch(cam))
        await asyncio.sleep(0.05)
        assert cam.status == "connecting"
        mtx.runtime["cam-1"] = {"ready": True, "inboundBytes": 1}
        await asyncio.wait_for(task, 1)
        assert cam.status == "online" and events == ["online"]
    run(scenario())


def test_no_credentials_in_status_reasons_or_logs(tmp_path, monkeypatch, net) -> None:
    from app.probe import scrub
    assert scrub("bad url rtsp://admin:p%40ss@10.0.0.5:554/x failed") == "bad url rtsp://***@10.0.0.5:554/x failed"
    async def scenario():
        reg, mtx, cam = await make(tmp_path, monkeypatch, source_uri="rtsp://admin:hunter2@10.0.0.5/x")
        async def boom(name, conf):
            from app.mediamtx import MediaMTXError
            raise MediaMTXError("invalid source rtsp://admin:hunter2@10.0.0.5/x")
        mtx.put_path = boom
        await reg.provision(cam)
        assert "hunter2" not in cam.status_reason
    run(scenario())


def test_api_normalize_url_preview_masks_and_flags(client) -> None:
    r = client.post("/api/v1/cameras/normalize-url", json={"uri": "mycam.dyndns.org:8554/ch1", "username": "admin", "password": "p@ss#1"}).json()
    assert r == {"uri": "rtsp://admin:****@mycam.dyndns.org:8554/ch1", "valid": True, "public_internet": True, "secure": False}
    r = client.post("/api/v1/cameras/normalize-url", json={"uri": "rtsps://192.168.1.5/x"}).json()
    assert r["valid"] and not r["public_internet"] and r["secure"]
    assert client.post("/api/v1/cameras/normalize-url", json={"uri": "http://x"}).json()["valid"] is False


# ------------------------------------------------------------------ F2: generations, one task, one lock (deterministic)
class GatedCheck:
    """Replaces source_check.check_rtsp: waits on an Event so a test controls exactly when the result lands."""

    def __init__(self) -> None:
        self.started, self.release, self.calls = asyncio.Event(), asyncio.Event(), 0

    async def __call__(self, *a, **k):
        from app.source_check import RtspCheck
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return RtspCheck(ok=True, transport="udp", main=Described(ok=True, codec="hevc", transport="udp"))


def test_stale_generation_result_is_discarded(tmp_path, monkeypatch, net) -> None:
    gate = GatedCheck()
    monkeypatch.setattr("app.source_check.check_rtsp", gate)
    async def scenario():
        mtx = PullMtx()
        mtx.codec = "H265"
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        task = asyncio.create_task(reg.check_source(cam))
        await gate.started.wait()
        cam.gen += 1                                        # the camera is edited while the old check is in flight
        gate.release.set()
        await task
        assert cam.transport == "tcp" and not cam.transcode_main and cam.source_codec is None        # nothing of the old result landed
        assert "udp" not in (tmp_path / "c.json").read_text()
    run(scenario())


def test_new_save_cancels_the_previous_reconcile_and_only_one_runs(tmp_path, monkeypatch, net) -> None:
    gate = GatedCheck()
    monkeypatch.setattr("app.source_check.check_rtsp", gate)
    monkeypatch.setenv("VMS_SOURCE_CHECK", "on")
    async def scenario():
        mtx = PullMtx()
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        first = cam.task
        await gate.started.wait()
        await reg.update("CAM-1", {"source_uri": "rtsp://10.0.0.6/x"})
        second = cam.task
        await asyncio.sleep(0)
        assert second is not first
        gate.release.set()
        await asyncio.wait_for(second, 5)
        assert first.cancelled() and not cam.lock.locked() and cam.gen == 2
    run(scenario())


def test_writers_never_interleave_under_the_camera_lock(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_H264}
    async def scenario():
        mtx = PullMtx()
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        active, peak, order = [0], [0], []
        real = reg._check_locked

        async def slow_check(c, g):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            order.append("check-start")
            await asyncio.sleep(0.05)
            await real(c, g)
            order.append("check-end")
            active[0] -= 1

        async def slow_info(c, g, delay):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            order.append("info-start")
            await asyncio.sleep(0.02)
            order.append("info-end")
            active[0] -= 1
        reg._check_locked, reg._refresh_info = slow_check, slow_info          # type: ignore[assignment]
        await asyncio.gather(reg.check_source(cam), reg.refresh_probe(cam, delay=0), reg.check_source(cam))
        assert peak[0] == 1                                                                 # never two writers at once
        assert all(order[i].split("-")[1] != order[i + 1].split("-")[1] or order[i].split("-")[0] != order[i + 1].split("-")[0] for i in range(len(order) - 1))
    run(scenario())


def test_h265_stays_hevc_while_transcoded_even_if_a_probe_reads_the_copy(tmp_path, monkeypatch, net) -> None:
    net["answers"] = {"*": OK_HEVC}
    from app.probe import ProbeResult
    seen = []
    async def probe_copy(uri, timeout_s=8.0, transport="tcp"):
        seen.append(uri)
        return ProbeResult(ok=True, resolution={"w": 1280, "h": 720}, fps=25.0, codec="h264")     # what the transcoded copy would say
    monkeypatch.setattr(cam_mod, "probe_rtsp", probe_copy)
    async def scenario():
        mtx = PullMtx()
        mtx.codec = "H265"
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, info=True, source_uri="rtsp://10.0.0.5/x")
        await reg.check_source(cam)
        await reg.refresh_probe(cam, delay=0)
        await reg.tick()
        assert cam.source_codec == "hevc" and cam.transcode_main and cam.stream_codec == "h264"
        api = reg.to_api(cam, "http://h")
        assert api["codec"] == "hevc" and api["stream_codec"] == "h264" and cam.resolution == {"w": 1280, "h": 720}
        assert not any(u.endswith("-web") for u in seen)                                    # the copy is never probed as the source
    run(scenario())


def test_delete_during_reconcile_drops_the_result(tmp_path, monkeypatch, net) -> None:
    gate = GatedCheck()
    monkeypatch.setattr("app.source_check.check_rtsp", gate)
    monkeypatch.setenv("VMS_SOURCE_CHECK", "on")
    async def scenario():
        mtx = PullMtx()
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        reg.recent = RecentSources(tmp_path / "recent.json")
        await gate.started.wait()
        await reg.delete("CAM-1")
        gate.release.set()
        await asyncio.sleep(0.1)
        assert mtx.conf == {} and cam.task.done() and reg.recent.list_masked()["rtsp"] == []
    run(scenario())


def test_offline_recheck_does_not_start_while_a_reconcile_runs(tmp_path, monkeypatch, net) -> None:
    gate = GatedCheck()
    monkeypatch.setattr("app.source_check.check_rtsp", gate)
    monkeypatch.setenv("VMS_SOURCE_CHECK", "on")
    async def scenario():
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=PullMtx(), source_uri="rtsp://10.0.0.5/x")
        await gate.started.wait()
        running = cam.task
        cam.status, cam.next_recheck_at = "offline", 1.0
        await reg._recheck_if_offline(cam)
        assert cam.task is running and gate.calls == 1                                       # no second concurrent check
        gate.release.set()
        await asyncio.wait_for(running, 5)
    run(scenario())


STORED_MAIN = "rtsp://admin:Secr3t@192.168.1.20:554/Streaming/Channels/101"
STORED_SUB = "rtsp://admin:Secr3t@192.168.1.20:554/Streaming/Channels/102"
MASKED_HOST = "rtsp://admin:****@192.168.1.20:554"


def _recalled(client) -> str:
    client.recent.record_rtsp(STORED_MAIN, STORED_SUB, "tcp", "h264", None, "NVR ch1", "2026-01-01T00:00:00Z")
    return client.get("/api/v1/cameras/recent-sources").json()["rtsp"][0]["id"]


def _sources(client, cam_id: str) -> tuple[str | None, str | None]:
    conf = client.fake.conf
    return (conf.get(cam_id, {}).get("source"), conf.get(f"{cam_id}-sub", {}).get("source"))


def test_recent_link_edited_keeps_the_stored_password(client) -> None:
    """Typical: recall NVR channel 1, change 101 -> 201 for channel 2; the masked **** must become the stored password."""
    rid = _recalled(client)
    r = client.post("/api/v1/cameras", json={"name": "NVR ch2", "source_type": "rtsp", "recent_id": rid,
                                             "source_uri": f"{MASKED_HOST}/Streaming/Channels/201", "sub_uri": f"{MASKED_HOST}/Streaming/Channels/202"})
    assert r.status_code == 201, r.text
    assert _sources(client, "cam-001") == ("rtsp://admin:Secr3t@192.168.1.20:554/Streaming/Channels/201",
                                           "rtsp://admin:Secr3t@192.168.1.20:554/Streaming/Channels/202")


def test_recent_link_with_a_new_login_uses_it_for_main_and_sub(client) -> None:
    rid = _recalled(client)
    r = client.post("/api/v1/cameras", json={"name": "NVR ch1", "source_type": "rtsp", "recent_id": rid, "username": "viewer", "password": "n3w@pw",
                                             "source_uri": f"{MASKED_HOST}/Streaming/Channels/101", "sub_uri": f"{MASKED_HOST}/Streaming/Channels/102"})
    assert r.status_code == 201, r.text
    main, sub = _sources(client, "cam-001")
    assert main == "rtsp://viewer:n3w%40pw@192.168.1.20:554/Streaming/Channels/101" and sub.startswith("rtsp://viewer:n3w%40pw@")


def test_recent_password_is_never_sent_to_another_host(client) -> None:
    rid = _recalled(client)
    r = client.post("/api/v1/cameras", json={"name": "Elsewhere", "source_type": "rtsp", "recent_id": rid,
                                             "source_uri": "rtsp://admin:****@203.0.113.9:554/Streaming/Channels/101"})
    assert r.status_code == 422 and "password" in r.text.lower()
    assert "Secr3t" not in str(client.fake.conf)


def test_recent_link_replaced_by_another_camera_without_login(client) -> None:
    rid = _recalled(client)
    r = client.post("/api/v1/cameras", json={"name": "Other", "source_type": "rtsp", "recent_id": rid,
                                             "source_uri": "192.168.1.99/live", "sub_uri": None})
    assert r.status_code == 201, r.text
    assert _sources(client, "cam-001") == ("rtsp://192.168.1.99:554/live", None)


def test_background_provision_waits_for_edits_and_drops_stale_work(tmp_path, monkeypatch, net) -> None:
    """A background re-provision (UDP fallback, certificate pin) must not interleave with an edit: it runs under the
    registry lock and is dropped when the camera was edited meanwhile, so it can never push the old settings back."""
    net["answers"] = {"*": OK_H264}
    async def scenario():
        mtx = PullMtx()
        reg, _, cam = await make(tmp_path, monkeypatch, mtx=mtx, source_uri="rtsp://10.0.0.5/x")
        gen, puts = cam.gen, []
        orig_put = mtx.put_path
        async def spy(name, conf):
            puts.append((name, conf.get("rtspTransport")))
            await orig_put(name, conf)
        mtx.put_path = spy
        await reg._lock.acquire()                              # an edit is in progress
        task = asyncio.ensure_future(reg._provision_current(cam, gen, transport="udp"))
        await asyncio.sleep(0.05)
        assert not task.done() and puts == []                 # waits for the edit instead of interleaving with it
        cam.gen += 1                                          # ... which changed the camera
        reg._lock.release()
        assert await task is False and cam.transport == "tcp" and puts == []
        assert await reg._provision_current(cam, cam.gen, transport="udp") is True
        assert cam.transport == "udp" and ("cam-1", "udp") in puts
    run(scenario())
