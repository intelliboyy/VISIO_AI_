"""Ingest: unit tests for sizing/argv + integration against the running simulator (auto-skip)."""
import asyncio
import time

import httpx
import numpy as np
import pytest

from app.analytics.ingest import IngestManager, IngestPipeline, ffmpeg_argv, output_size

RTSP = "rtsp://127.0.0.1:8554"


def test_output_size_keeps_aspect_and_never_upscales() -> None:
    assert output_size(1920, 1080) == (640, 360)
    assert output_size(1280, 720) == (640, 360)
    assert output_size(640, 480) == (640, 480)
    assert output_size(320, 240) == (320, 240)          # no upscale
    assert output_size(1080, 1920) == (640, 1138)      # portrait
    w, h = output_size(1366, 768)
    assert w % 2 == 0 and h % 2 == 0


def test_hw_argv_downloads_nv12_before_cpu_scaling() -> None:
    argv = ffmpeg_argv("rtsp://x/y", 5, 640, 360, hw=True)
    assert argv[argv.index("-hwaccel") + 1] == "vaapi"
    assert argv[argv.index("-vf") + 1] == "fps=5,hwdownload,format=nv12,scale=640:360:flags=fast_bilinear"   # drop frames on the GPU
    assert "-hwaccel" not in ffmpeg_argv("rtsp://x/y", 5, 640, 360, keyframe_only=True, hw=True)   # software for keyframe-only


def test_argv_is_a_list_and_has_low_delay_flags() -> None:
    argv = ffmpeg_argv("rtsp://x/y", 5, 640, 360)
    assert argv[0] == "ffmpeg" and "-skip_frame" not in argv
    assert "nobuffer+discardcorrupt" in argv and "low_delay" in argv and "fps=5,scale=640:360:flags=fast_bilinear" in argv
    assert argv[argv.index("-fps_mode") + 1] == "passthrough"
    assert "-skip_frame" in ffmpeg_argv("rtsp://x/y", 5, 640, 360, keyframe_only=True)


def _sim_running() -> bool:
    try:
        items = httpx.get("http://127.0.0.1:9997/v3/paths/list", timeout=1).json()["items"]
        return any(p["name"] == "sim-001-sub" and p["ready"] for p in items)
    except (httpx.HTTPError, ValueError, KeyError):
        return False


needs_sim = pytest.mark.skipif(not _sim_running(), reason="MediaMTX + simulator not running")


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@needs_sim
def test_ingest_delivers_frames_at_target_fps() -> None:
    async def scenario():
        pipe = IngestPipeline("t1", f"{RTSP}/sim-001-sub", (640, 360), fps=5)
        pipe.start()
        t0 = time.monotonic()
        while pipe.slot.frame is None and time.monotonic() - t0 < 8:
            await asyncio.sleep(0.05)
        first_frame_s = time.monotonic() - t0
        seqs, frames = [], []
        for _ in range(6):
            await asyncio.sleep(0.5)
            seqs.append(pipe.slot.seq)
            frames.append(pipe.slot.frame.copy())
        fps = pipe.decode_fps()
        await pipe.stop()
        return first_frame_s, seqs, frames, fps, pipe
    first, seqs, frames, fps, pipe = run(scenario())
    assert first < 4.0, f"first frame took {first:.1f}s"
    assert frames[0].shape == (360, 640, 3) and frames[0].dtype == np.uint8
    assert seqs == sorted(seqs) and seqs[-1] > seqs[0]
    assert fps == pytest.approx(5, abs=0.6)
    assert frames[0].std() > 20                                         # real picture, not a blank frame
    assert any(not np.array_equal(frames[0], f) for f in frames[1:])     # content moves (clock / pattern)
    assert pipe._proc is not None and pipe._proc.returncode is not None  # ffmpeg killed on stop


@needs_sim
def test_keyframe_only_mode_decodes_about_one_frame_per_gop() -> None:
    async def scenario():
        pipe = IngestPipeline("t2", f"{RTSP}/sim-001-sub", (640, 360), fps=5, keyframe_only=True)
        pipe.start()
        await asyncio.sleep(6)
        fps = pipe.decode_fps()
        await pipe.stop()
        return fps
    fps = run(scenario())
    assert 0.5 <= fps <= 1.6, fps                                        # sub GOP = 1 s


@needs_sim
def test_latest_frame_wins_and_drop_accounting() -> None:
    async def scenario():
        pipe = IngestPipeline("t3", f"{RTSP}/sim-002-sub", (640, 360), fps=10)
        pipe.start()
        await asyncio.sleep(4)
        pipe.take()
        await asyncio.sleep(1)
        received, consumed = pipe.received, pipe.consumed
        dropped = pipe.dropped_pct()
        await pipe.stop()
        return received, consumed, dropped
    received, consumed, dropped = run(scenario())
    assert received >= 20 and consumed == 1 and dropped > 90


def test_bad_path_reports_error_and_retries_without_crashing() -> None:
    if not _sim_running():
        pytest.skip("MediaMTX not running")

    async def scenario():
        mgr = IngestManager()
        pipe = await mgr.ensure("bad", f"{RTSP}/no-such-path", (640, 360), 5)
        await asyncio.sleep(3.5)
        state = (pipe.slot.frame, pipe.error, pipe.restarts)
        await mgr.close()
        return state, mgr.pipelines
    (frame, error, restarts), remaining = run(scenario())
    assert frame is None and error and restarts >= 1 and remaining == {}


@needs_sim
def test_manager_reuses_identical_pipeline_and_replaces_changed() -> None:
    async def scenario():
        mgr = IngestManager()
        a = await mgr.ensure("c", f"{RTSP}/sim-001-sub", (640, 360), 5)
        b = await mgr.ensure("c", f"{RTSP}/sim-001-sub", (640, 360), 5)
        c = await mgr.ensure("c", f"{RTSP}/sim-001-sub", (640, 360), 2)
        same, replaced = a is b, c is not a
        deadline = time.monotonic() + 8                 # wait for ≥ 2 frames at 2 fps (slow under full-suite load)
        while c.decode_fps() == 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        stats = mgr.stats()
        await mgr.close()
        return same, replaced, stats, (a._proc is None or a._proc.returncode is not None)  # stopped before/after spawn
    same, replaced, stats, old_killed = run(scenario())
    assert same and replaced and old_killed
    assert stats["cameras_decoding"] == 1 and 1 <= stats["decode_fps_total"] <= 3
