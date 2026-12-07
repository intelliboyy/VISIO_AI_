"""Camera registry: pure-logic unit tests + API tests against an in-memory fake MediaMTX."""
import os
import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import usb_dshow
from app import cameras as cam_mod
from app.cameras import CameraRecord, CameraRegistry, path_configs, validate_source, CameraError, webrtc_base
from app.mediamtx import MediaMTXError
from app.probe import classify_error, mask_uri, with_credentials


# ------------------------------------------------------------------ pure helpers
@pytest.mark.parametrize("uri,masked", [
    ("rtsp://user:secret@10.0.0.1/s", "rtsp://user:****@10.0.0.1/s"),
    ("rtsp://user@10.0.0.1/s", "rtsp://user@10.0.0.1/s"),
    ("rtsp://10.0.0.1:554/s", "rtsp://10.0.0.1:554/s"),
    ("rtsps://a:b@h/x", "rtsps://a:****@h/x"),
    ("rtsp://user:p%40ss@h/x", "rtsp://user:****@h/x"),
])
def test_mask_uri(uri: str, masked: str) -> None:
    assert mask_uri(uri) == masked


def test_with_credentials_encodes_and_never_overrides() -> None:
    assert with_credentials("rtsp://h/x", "op", "p@ss:1/") == "rtsp://op:p%40ss%3A1%2F@h/x"
    assert with_credentials("rtsp://a:b@h/x", "op", "new") == "rtsp://a:b@h/x"
    assert with_credentials("rtsp://h/x", None, None) == "rtsp://h/x"


@pytest.mark.parametrize("stderr,code", [
    ("method DESCRIBE failed: 401 Unauthorized", "AUTH_FAILED"),
    ("method DESCRIBE failed: 404 Not Found", "STREAM_NOT_FOUND"),
    ("Server returned 400 Bad Request", "STREAM_NOT_FOUND"),
    ("Connection refused", "UNREACHABLE"),
    ("Connection timed out", "TIMEOUT"),
    ("Name or service not known", "DNS_FAILED"),
    ("/dev/video1: Inappropriate ioctl for device", "NOT_CAPTURE_DEVICE"),
    ("something odd", "PROBE_FAILED"),
])
def test_classify_error(stderr: str, code: str) -> None:
    assert classify_error(stderr)[0] == code


def test_path_configs_rtsp_with_sub_main_on_demand_sub_always_on() -> None:
    cam = CameraRecord(id="CAM-001", name="x", source_type="rtsp", source_uri="rtsp://h/main", sub_uri="rtsp://h/sub")
    conf = path_configs(cam)
    assert conf["cam-001"]["sourceOnDemand"] is True
    assert conf["cam-001-sub"]["sourceOnDemand"] is False
    assert all(c["rtspTransport"] == "tcp" for c in conf.values())
    assert cam.tile_path == "cam-001-sub" and cam.has_substream


def test_identical_sub_url_is_treated_as_no_substream() -> None:
    src = validate_source("rtsp", "rtsp://192.168.1.41:8554", "rtsp://192.168.1.41:8554/", None, None)
    assert src["sub_uri"] is None                       # would otherwise pull the same stream twice


def test_path_configs_rtsp_without_sub_is_always_on() -> None:
    cam = CameraRecord(id="CAM_7", name="x", source_type="rtsp", source_uri="rtsp://h/main")
    assert path_configs(cam) == {"cam-7": {"source": "rtsp://h/main", "rtspTransport": "tcp", "sourceOnDemand": False}}
    assert cam.tile_path == "cam-7" and not cam.has_substream


def test_path_configs_usb_on_demand_publisher(monkeypatch) -> None:
    monkeypatch.setattr(usb_dshow, "is_windows", lambda: False)   # tests the Linux (v4l2) path on every OS
    monkeypatch.setattr(cam_mod, "usb_input_format", lambda *a: "mjpeg")
    cam = CameraRecord(id="CAM-4", name="x", source_type="usb", usb={"device": "/dev/video0", "width": 1280, "height": 720, "fps": 30})
    conf = path_configs(cam)["cam-4"]
    assert conf["source"] == "publisher" and conf["runOnDemandRestart"] is True
    cmd = conf["runOnDemand"]
    assert "-input_format mjpeg" in cmd and "-video_size 1280x720" in cmd and "-i /dev/video0" in cmd
    assert ("-profile:v baseline" in cmd or "-profile:v constrained_baseline" in cmd) and "-bf 0" in cmd   # sw or VAAPI


def test_publisher_encoder_choice(monkeypatch) -> None:
    monkeypatch.setattr(cam_mod, "usb_input_format", lambda *a: "mjpeg")
    usb = CameraRecord(id="U", name="x", source_type="usb", usb={"device": "/dev/video0", "width": 1280, "height": 720, "fps": 30})
    monkeypatch.setattr(cam_mod, "_hw_encode", False)
    sw = path_configs(usb)["u"]["runOnDemand"]
    assert "libx264" in sw and "h264_vaapi" not in sw
    monkeypatch.setattr(cam_mod, "_hw_encode", True)
    hw = path_configs(usb)["u"]["runOnDemand"]
    assert "-c:v h264_vaapi" in hw and "hwupload" in hw and "-vaapi_device" in hw.split("-i /dev/video0")[0]   # device before input
    assert "-profile:v constrained_baseline" in hw and "-bf 0" in hw and "-g 30" in hw


def test_validate_source_rejects_bad_input(tmp_path: Path, monkeypatch) -> None:
    with pytest.raises(CameraError):
        validate_source("rtsp", "http://h/x", None, None, None)
    with pytest.raises(CameraError, match="port"):
        validate_source("rtsp", "rtsp://10.0.0.5:99999/x", None, None, None)
    with pytest.raises(CameraError, match="port"):
        validate_source("rtsp", "rtsp://10.0.0.5/x", "rtsp://10.0.0.5:0/y", None, None)
    with pytest.raises(CameraError):
        validate_source("usb", None, None, {"device": "/dev/sda"}, None)
    with pytest.raises(CameraError):
        validate_source("usb", None, None, {"device": "/dev/video0; rm -rf /"}, None)
    monkeypatch.setattr(cam_mod, "MEDIA_DIR", tmp_path)
    (tmp_path / "ok.mp4").write_bytes(b"x")
    (tmp_path.parent / "outside.mp4").write_bytes(b"x")
    assert validate_source("file", None, None, None, {"path": "ok.mp4"})["file"]["path"] == str(tmp_path / "ok.mp4")
    for bad in ("../outside.mp4", str(tmp_path.parent / "outside.mp4"), "/etc/passwd", "ok.txt"):
        with pytest.raises(CameraError):
            validate_source("file", None, None, None, {"path": bad})


def test_webrtc_base_follows_ui_host(monkeypatch) -> None:
    monkeypatch.delenv("MEDIAMTX_PUBLIC_URL", raising=False)
    assert webrtc_base("192.168.1.20:3000") == "http://192.168.1.20:8889"
    assert webrtc_base(None) == "http://localhost:8889"
    monkeypatch.setenv("MEDIAMTX_PUBLIC_URL", "https://media.example/")
    assert webrtc_base("x") == "https://media.example"


# ------------------------------------------------------------------ status logic
class FakeMtx:
    def __init__(self) -> None:
        self.conf: dict[str, dict[str, Any]] = {}
        self.runtime: dict[str, dict[str, Any]] = {}
        self.reachable = True
        self.down = False

    async def put_path(self, name: str, conf: dict[str, Any]) -> None:
        if self.down:
            raise MediaMTXError("down")
        self.conf[name] = conf

    async def delete_path(self, name: str) -> None:
        if self.down:
            raise MediaMTXError("down")
        self.conf.pop(name, None)

    async def configured_paths(self) -> dict[str, dict[str, Any]]:
        if self.down:
            raise MediaMTXError("down")
        return dict(self.conf)

    async def refresh_runtime(self) -> dict[str, dict[str, Any]]:
        if self.down:
            raise MediaMTXError("down")
        return self.runtime

    def stats(self) -> dict[str, Any]:
        return {"reachable": not self.down}

    async def close(self) -> None:
        pass


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_status_transitions(tmp_path: Path, monkeypatch) -> None:
    async def scenario() -> None:
        mtx = FakeMtx()
        reg = CameraRegistry(mtx, store_path=tmp_path / "cams.json")  # type: ignore[arg-type]
        monkeypatch.setattr(reg, "refresh_probe", lambda cam, delay=0: asyncio.sleep(0))
        cam = await reg.create({"id": "CAM-1", "name": "Cam", "source_type": "rtsp", "source_uri": "rtsp://h/m", "sub_uri": "rtsp://h/s"})
        assert set(mtx.conf) == {"cam-1", "cam-1-sub"}

        await reg.tick()
        assert cam.status == "connecting"                       # not ready yet, inside grace period
        mtx.runtime["cam-1-sub"] = {"ready": True, "inboundBytes": 1000, "inboundFramesInError": 0}
        await reg.tick()
        assert cam.status == "online" and cam.last_seen
        await reg.tick()                                         # bytes unchanged for one tick → still online
        assert cam.status == "online"
        await reg.tick()                                         # unchanged for two ticks (~4 s) → stalled
        assert cam.status == "degraded"
        mtx.runtime["cam-1-sub"]["inboundBytes"] = 5000
        await reg.tick()
        assert cam.status == "online"
        mtx.runtime["cam-1-sub"] = {"ready": True, "inboundBytes": 200, "inboundFramesInError": 0}  # counter reset (reconnect)
        await reg.tick()
        assert cam.status == "online"
        mtx.runtime["cam-1-sub"]["inboundBytes"] = 300
        mtx.runtime["cam-1-sub"]["inboundFramesInError"] = 4
        await reg.tick()
        assert cam.status == "degraded" and "errors" in cam.status_reason

        mtx.runtime.clear()                                      # stream dropped after having been up:
        await reg.tick()                                         # offline at once, no grace period
        assert cam.status == "offline"

        mtx.down = True                                          # media server gone
        await reg.tick()
        assert cam.status == "offline" and "media server" in cam.status_reason
        mtx.down, mtx.conf = False, {}                           # restarted with no paths
        await reg.tick()
        assert set(mtx.conf) == {"cam-1", "cam-1-sub"}           # re-provisioned

        await reg.update("CAM-1", {"enabled": False})
        assert mtx.conf == {} and cam.status == "offline"
        await reg.update("CAM-1", {"enabled": True, "new_id": "Gate_2"})
        assert set(mtx.conf) == {"gate-2", "gate-2-sub"} and "CAM-1" not in reg.cameras

        # persisted, secrets kept, statuses not persisted
        reg2 = CameraRegistry(mtx, store_path=tmp_path / "cams.json")  # type: ignore[arg-type]
        reg2.load()
        assert reg2.cameras["Gate_2"].source_uri == "rtsp://h:554/m" and reg2.cameras["Gate_2"].status == "connecting"
        if os.name == "posix":                    # Windows: no owner-only mode bits (%LOCALAPPDATA% is per-user anyway)
            assert oct((tmp_path / "cams.json").stat().st_mode & 0o777) == "0o600"

        await reg.delete("Gate_2")
        assert mtx.conf == {} and reg.cameras == {}
    run(scenario())


def test_usb_idle_on_demand_is_online_when_device_exists(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(usb_dshow, "is_windows", lambda: False)   # tests the Linux (v4l2) path on every OS
    async def scenario() -> None:
        mtx = FakeMtx()
        reg = CameraRegistry(mtx, store_path=tmp_path / "c.json")  # type: ignore[arg-type]
        monkeypatch.setattr(reg, "refresh_probe", lambda cam, delay=0: asyncio.sleep(0))
        monkeypatch.setattr(cam_mod, "usb_input_format", lambda *a: None)
        cam = await reg.create({"id": "U1", "name": "Usb", "source_type": "usb", "usb": {"device": "/dev/video77", "width": 640, "height": 480, "fps": 15}})
        await reg.tick()
        assert cam.status == "offline" and cam.status_reason == "source missing"   # no such device node
    run(scenario())


# ------------------------------------------------------------------ API
@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    fake = FakeMtx()
    monkeypatch.setattr("app.main.MediaMTX", lambda: fake)
    monkeypatch.setattr("app.main.CameraRegistry", lambda mtx: CameraRegistry(mtx, store_path=tmp_path / "cams.json"))
    monkeypatch.setattr(CameraRegistry, "refresh_probe", lambda self, cam, delay=0: asyncio.sleep(0))
    from app.main import app
    with TestClient(app) as c:
        c.fake = fake  # type: ignore[attr-defined]
        yield c


def test_api_crud_masks_credentials(client) -> None:
    r = client.post("/api/v1/cameras", json={"id": "CAM-010", "name": "Gate", "source_type": "rtsp",
                                              "source_uri": "rtsp://10.0.0.5/main", "username": "admin", "password": "Sup3r$ecret"})
    assert r.status_code == 201
    body = r.json()
    assert body["source_uri"] == "rtsp://admin:****@10.0.0.5:554/main"
    assert body["stream"]["whep_url_sub"].endswith("/cam-010/whep") and body["stream"]["tile_snapshot_url"] == "/api/v1/cameras/CAM-010/tile"
    assert "Sup3r" not in client.get("/api/v1/cameras").text
    assert client.fake.conf["cam-010"]["source"] == "rtsp://admin:Sup3r%24ecret@10.0.0.5:554/main"

    assert client.post("/api/v1/cameras", json={"id": "cam-010", "name": "Dup", "source_type": "rtsp", "source_uri": "rtsp://h/x"}).json()["error"]["code"] == "CAMERA_ID_CONFLICT"
    assert client.post("/api/v1/cameras", json={"name": "x", "source_type": "rtsp", "source_uri": "rtsp://h/x"}).status_code == 422  # name too short
    assert client.get("/api/v1/cameras/NOPE").status_code == 404

    r = client.patch("/api/v1/cameras/CAM-010", json={"name": "Gate renamed", "source_uri": body["source_uri"]})
    assert r.status_code == 200 and r.json()["name"] == "Gate renamed"
    assert "Sup3r%24ecret" in client.fake.conf["cam-010"]["source"]          # masked value did not overwrite the secret

    assert client.delete("/api/v1/cameras/CAM-010").status_code == 204
    assert client.get("/api/v1/cameras").json()["total"] == 0 and client.fake.conf == {}


def test_api_bulk_reports_per_row(client) -> None:
    r = client.post("/api/v1/cameras/bulk", json={"rows": [
        {"id": "B-1", "name": "One", "source_type": "rtsp", "source_uri": "rtsp://h/1"},
        {"id": "B-1", "name": "Dup", "source_type": "rtsp", "source_uri": "rtsp://h/2"},
        {"id": "B-3", "name": "Bad", "source_type": "rtsp", "source_uri": "ftp://h/3"},
        {"id": "B-4", "name": "", "source_type": "rtsp", "source_uri": "rtsp://h/4"},
    ]}).json()
    assert [c["id"] for c in r["created"]] == ["B-1"]
    assert [(f["row"], f["error"]["code"]) for f in r["failed"]] == [(1, "CAMERA_ID_CONFLICT"), (2, "VALIDATION_ERROR"), (3, "VALIDATION_ERROR")]


def test_api_test_connection_validation_errors_are_results_not_exceptions(client) -> None:
    r = client.post("/api/v1/cameras/test-connection", json={"source_type": "rtsp", "source_uri": "http://nope"}).json()
    assert r["ok"] is False and r["error_code"] == "VALIDATION_ERROR"
