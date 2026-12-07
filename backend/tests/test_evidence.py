"""Evidence clips + retention (app/evidence.py): pending/unavailable decision, clip assembly from the playback server
(faked), track_path, failure reasons, retention, the clip endpoint and the settings API."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import evidence as ev_mod
from app.events import EventStore, iso
from app.evidence import EvidenceService, settings_of


class FakeSettings:
    def __init__(self, data=None):
        self.data = data or {}

    def load(self):
        return self.data

    def update(self, **kw):
        self.data.update(kw)
        return self.data


def make_app(tmp_path, recording=True):
    store = EventStore(tmp_path)
    cam = SimpleNamespace(id="CAM-001", tile_path="cam-001", enabled=True)
    app = SimpleNamespace(state=SimpleNamespace(events=store, cameras=SimpleNamespace(cameras={"CAM-001": cam}),
                                                metrics=SimpleNamespace(settings=FakeSettings()), loop=None))
    svc = EvidenceService(app)
    app.state.evidence = svc
    store.before_announce = svc.on_event_created
    if recording:
        svc.recording.add("cam-001")
    return app, store, svc


def cand(ts, track_id=7):
    return {"kind": "created", "camera_id": "CAM-001", "ts": ts, "type": "intrusion", "severity": "high", "track_id": track_id,
            "bbox": [0.1, 0.1, 0.2, 0.4], "key": f"k{ts}"}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("VMS_DATA_DIR", str(tmp_path))


def test_settings_defaults_and_limits():
    assert settings_of(None) == {"clip_s": 10, "clips_days": 7, "events_days": 183, "min_free_gb": 2.0}
    assert settings_of({"clip_s": 5, "clips_days": 0, "events_days": "x"})["clip_s"] == 5
    assert settings_of({"clip_s": 500})["clip_s"] == 10                     # out of range → default


def test_pending_only_for_recorded_cameras(tmp_path):
    async def run():
        app, store, svc = make_app(tmp_path)
        svc._spawn = lambda eid, path: None                                  # no clip task in this test
        e = store.process(cand(time.time()), "ses_1", "restricted_zone_intrusion", None)
        assert e["clip_status"] == "pending"
        svc.recording.clear()
        e2 = store.process(cand(time.time() + 1), "ses_1", "restricted_zone_intrusion", None)
        assert e2["clip_status"] == "unavailable" and "not being recorded" in e2["clip_reason"]
        svc.disk_low = True
        svc.recording.add("cam-001")
        e3 = store.process(cand(time.time() + 2), "ses_1", "restricted_zone_intrusion", None)
        assert e3["clip_status"] == "failed" and "disk" in e3["clip_reason"]
    asyncio.run(run())


class FakeResponse:
    def __init__(self, status, content=b"", text=""):
        self.status_code, self.content, self.text = status, content, text


def fake_normalise(first, dur):
    def run(raw, out):
        Path(out).write_bytes(Path(raw).read_bytes())
        Path(raw).unlink()
        return first, dur
    return run


def test_clip_assembled_with_track_path(tmp_path, monkeypatch):
    monkeypatch.setattr(ev_mod, "FLUSH_MARGIN_S", 0.0)
    monkeypatch.setattr(ev_mod, "normalise_clip", fake_normalise(0.0, 6.0))
    calls = []

    async def run():
        app, store, svc = make_app(tmp_path)
        app.state.metrics.settings.data["evidence"] = {"clip_s": 3}
        t = time.time() - 10                                                 # window already in the past
        for k in range(-5, 6):                                               # box history around the event
            svc.note_objects("CAM-001", t + k * 0.5, [{"track_id": 7, "bbox": [0.1 + k * 0.01, 0.1, 0.2, 0.4]}, {"track_id": 9, "bbox": [0, 0, 1, 1]}])

        async def fake_get(url, params):
            calls.append((url, params))
            return FakeResponse(200, b"\x00" * 5000)
        svc.client.get = fake_get
        updates = []
        store.on_updated = updates.append
        e = store.process(cand(t), "ses_1", "restricted_zone_intrusion", None)
        await asyncio.sleep(0.2)
        got = store.get(e["id"])
        assert got["clip_status"] == "ready" and got["clip_url"] == f"/api/v1/events/{e['id']}/clip" and updates
        assert (tmp_path / "evidence" / "clips" / f"{e['id']}.mp4").stat().st_size == 5000
        assert calls[0][1]["path"] == "cam-001" and calls[0][1]["format"] == "mp4" and float(calls[0][1]["duration"]) == pytest.approx(6.0)
        tp = got["payload"]["track_path"]
        assert len(tp) == 11 and tp[0][0] == pytest.approx(0.5, abs=0.01) and all(len(p[1]) == 4 for p in tp)   # only track 7
        assert got["payload"]["clip"]["event_offset_s"] == pytest.approx(3.0)
        await svc.client.aclose()
    asyncio.run(run())


def test_clip_failure_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(ev_mod, "FLUSH_MARGIN_S", 0.0)

    async def run():
        app, store, svc = make_app(tmp_path)
        app.state.metrics.settings.data["evidence"] = {"clip_s": 3}

        async def fake_get(url, params):
            return FakeResponse(404, b"", "no recordings found")
        svc.client.get = fake_get
        e = store.process(cand(time.time() - 10), "ses_1", "restricted_zone_intrusion", None)
        await asyncio.sleep(0.2)
        got = store.get(e["id"])
        assert got["clip_status"] == "failed" and "recording not available" in got["clip_reason"]
        await svc.client.aclose()
    asyncio.run(run())


def test_retention_removes_old_clips_and_events(tmp_path):
    async def run():
        app, store, svc = make_app(tmp_path, recording=False)
        app.state.metrics.settings.data["evidence"] = {"clips_days": 7, "events_days": 30}
        now = time.time()
        old_event = store.process(cand(now - 40 * 86400), "s", "a", None)
        mid_event = store.process(cand(now - 10 * 86400), "s", "a", None)
        new_event = store.process(cand(now - 3600), "s", "a", None)
        svc.clips_dir.mkdir(parents=True, exist_ok=True)
        for e in (old_event, mid_event, new_event):
            (svc.clips_dir / f"{e['id']}.mp4").write_bytes(b"x")
            store.set_clip(e["id"], "ready", f"/api/v1/events/{e['id']}/clip", None, announce=False)
        r = svc.retention(now)
        assert r["events_removed"] == 1 and r["clips_removed"] == 1
        assert store.get(old_event["id"]) is None and not (svc.clips_dir / f"{old_event['id']}.mp4").exists()
        assert store.get(mid_event["id"])["clip_status"] == "expired" and not (svc.clips_dir / f"{mid_event['id']}.mp4").exists()
        assert store.get(new_event["id"])["clip_status"] == "ready" and (svc.clips_dir / f"{new_event['id']}.mp4").exists()
        reopened = EventStore(tmp_path)                                      # the deletion is persisted in events.db
        assert reopened.get(old_event["id"]) is None and reopened.get(new_event["id"]) is not None
        reopened.close()
        await svc.client.aclose()
    asyncio.run(run())


def test_clip_endpoint_and_settings_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import settings_store
    monkeypatch.setattr(settings_store, "DATA_DIR", tmp_path)
    from app.main import app
    from app.settings_store import SettingsStore
    with TestClient(app) as client:
        app.state.metrics.settings = SettingsStore(tmp_path / "settings.json")
        store = app.state.events
        e = store.process(cand(time.time() - 100), "ses_x", "restricted_zone_intrusion", None)
        r = client.get(f"/api/v1/events/{e['id']}/clip")
        assert r.status_code == 404 and r.json()["error"]["code"] == "CLIP_NOT_READY"
        clips = app.state.evidence.clips_dir
        clips.mkdir(parents=True, exist_ok=True)
        (clips / f"{e['id']}.mp4").write_bytes(b"0123456789" * 100)
        full = client.get(f"/api/v1/events/{e['id']}/clip")
        assert full.status_code == 200 and full.headers["content-type"] == "video/mp4"
        part = client.get(f"/api/v1/events/{e['id']}/clip", headers={"Range": "bytes=10-19"})
        assert part.status_code == 206 and part.content == b"0123456789"                 # seeking works
        assert client.get("/api/v1/events/..%2Fsecret/clip").status_code == 404
        assert client.get("/api/v1/settings/evidence").json()["settings"]["clip_s"] == 10
        bad = client.put("/api/v1/settings/evidence", json={"clip_s": 500})
        assert bad.status_code == 422 and "clip_s" in bad.json()["error"]["details"]["fields"]
        ok = client.put("/api/v1/settings/evidence", json={"clip_s": 15, "clips_days": 14})
        assert ok.json()["settings"] == {"clip_s": 15, "clips_days": 14, "events_days": 183, "min_free_gb": 2.0}
        assert client.get("/api/v1/system/health").json()["evidence"]["clip_s"] == 15


def test_offsets_use_the_first_recorded_frame(tmp_path, monkeypatch):
    """Recording began 6 s into the requested window (session just started): video time 0 = that moment."""
    monkeypatch.setattr(ev_mod, "FLUSH_MARGIN_S", 0.0)
    monkeypatch.setattr(ev_mod, "normalise_clip", fake_normalise(6.0, 14.0))

    async def run():
        app, store, svc = make_app(tmp_path)
        app.state.metrics.settings.data["evidence"] = {"clip_s": 10}
        t = time.time() - 30
        svc.note_objects("CAM-001", t - 6, [{"track_id": 7, "bbox": [0, 0, 0.1, 0.1]}])      # before recording: excluded
        svc.note_objects("CAM-001", t, [{"track_id": 7, "bbox": [0.5, 0.5, 0.6, 0.6]}])

        async def fake_get(url, params):
            return FakeResponse(200, b"\x00" * 5000)
        svc.client.get = fake_get
        e = store.process(cand(t), "ses_1", "restricted_zone_intrusion", None)
        await asyncio.sleep(0.2)
        clip = store.get(e["id"])["payload"]["clip"]
        assert clip["event_offset_s"] == pytest.approx(4.0, abs=0.01) and clip["duration_s"] == pytest.approx(14.0)
        assert store.get(e["id"])["payload"]["track_path"] == [[pytest.approx(4.0, abs=0.01), [0.5, 0.5, 0.6, 0.6]]]
        await svc.client.aclose()
    asyncio.run(run())


def test_normalise_clip_reads_first_frame_and_rebases(tmp_path):
    import subprocess
    raw = tmp_path / "raw.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10", "-t", "4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-output_ts_offset", "3", str(raw)], check=True)
    out = tmp_path / "clip.mp4"
    first, dur = ev_mod.normalise_clip(raw, out)
    assert first == pytest.approx(3.0, abs=0.05) and dur == pytest.approx(4.0, abs=0.15) and not raw.exists()
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=start_time", "-of", "csv=p=0", str(out)],
                           capture_output=True, text=True).stdout.strip()
    assert float(probe) == pytest.approx(0.0, abs=0.05)
