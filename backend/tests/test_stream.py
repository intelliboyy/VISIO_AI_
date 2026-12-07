"""Stream-layer checks against a running MediaMTX + simulator (skipped when they are not running).

Start first:  bin/mediamtx mediamtx.yml   and   sim/run_sim.sh 4
"""
import json
import subprocess

import httpx
import pytest

API = "http://127.0.0.1:9997/v3"
RTSP = "rtsp://127.0.0.1:8554"


def _paths() -> dict:
    try:
        return {p["name"]: p for p in httpx.get(f"{API}/paths/list", timeout=1).json()["items"]}
    except (httpx.HTTPError, ValueError, KeyError):
        pytest.skip("MediaMTX not running")


def _probe(path: str) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-select_streams", "v:0",
                          "-show_entries", "stream=codec_name,profile,width,height,avg_frame_rate,has_b_frames",
                          "-of", "json", f"{RTSP}/{path}"], capture_output=True, text=True, timeout=15, check=True)
    return json.loads(out.stdout)["streams"][0]


def test_sim_paths_ready() -> None:
    paths = _paths()
    sims = [name for name in paths if name.startswith("sim-")]
    if not sims:
        pytest.skip("simulator not running")
    assert all(paths[name]["ready"] for name in sims), {n: paths[n]["ready"] for n in sims}
    assert all(paths[name]["tracks"] == ["H264"] for name in sims)


@pytest.mark.parametrize("path,size,fps", [("sim-001", (1280, 720), "15/1"), ("sim-001-sub", (640, 360), "10/1")])
def test_stream_is_webrtc_compatible_h264(path: str, size: tuple[int, int], fps: str) -> None:
    if path not in _paths():
        pytest.skip(f"{path} not published")
    s = _probe(path)
    assert s["codec_name"] == "h264"
    assert s["profile"] in ("Constrained Baseline", "Baseline")  # browser-safe, no B-frames
    assert s.get("has_b_frames", 0) == 0
    assert (s["width"], s["height"]) == size and s["avg_frame_rate"] == fps


def test_rtsp_rejects_unknown_path() -> None:
    _paths()
    result = subprocess.run(["ffprobe", "-v", "error", "-rtsp_transport", "tcp", f"{RTSP}/does-not-exist"],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode != 0


def test_whep_endpoint_rejects_bad_offer() -> None:
    if "sim-001" not in _paths():
        pytest.skip("simulator not running")
    # A real offer is exercised by the browser test; here we check the endpoint exists and validates input.
    r = httpx.post("http://127.0.0.1:8889/sim-001/whep", content="not sdp", headers={"Content-Type": "application/sdp"}, timeout=5)
    assert r.status_code == 400
