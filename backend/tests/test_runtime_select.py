"""Execution-provider discovery, accuracy gate and the startup model choice (fakes: no GPU needed)."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from app.inference import autoselect, runtime, yolox
from app.inference.autoselect import RuntimeSelector
from app.inference.runtime import Device, candidate_devices, compare_detections

MODELS = ("yolox_nano", "yolox_tiny", "yolox_s", "yolox_m", "yolox_l")
GOLD = runtime.golden()
CPU = Device("CPUExecutionProvider", 0, "Test CPU")
GPU = Device("DmlExecutionProvider", 1, "Test GPU")
IGPU = Device("DmlExecutionProvider", 0, "Test iGPU")


# ------------------------------------------------------------------ discovery
def test_priority_and_dml_adapters():
    provs = ["DmlExecutionProvider", "CPUExecutionProvider"]
    ads = [{"index": 0, "name": "iGPU", "vram_mb": 512}, {"index": 1, "name": "dGPU", "vram_mb": 8192},
           {"index": 2, "name": "Microsoft Basic Render Driver", "vram_mb": 0, "software": True}]
    devs = candidate_devices(provs, ads, "auto")
    assert [d.key for d in devs] == ["dml:1", "dml:0", "dml:2", "cpu"]          # dGPU first, software adapter last, CPU
    assert devs[0].providers() == [("DmlExecutionProvider", {"device_id": 1})]


def test_cpu_only_install_and_override():
    assert [d.key for d in candidate_devices(["CPUExecutionProvider"], [], "auto")] == ["cpu"]
    provs = ["CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"]
    assert [d.key for d in candidate_devices(provs, [], "cpu")] == ["cpu"]
    assert [d.key for d in candidate_devices(provs, [], "cuda")] == ["cuda:0", "cpu"]   # CPU kept as fallback
    assert [d.key for d in candidate_devices(provs, [], "dml:0")] == ["dml:0", "cpu"]


def test_openvino_device_types_and_tensorrt_falls_back_to_cuda_kernels():
    devs = candidate_devices(["OpenVINOExecutionProvider", "CPUExecutionProvider"], [], "auto")
    assert [d.key for d in devs] == ["openvino:NPU", "openvino:GPU", "openvino:CPU", "cpu"]
    trt = Device("TensorrtExecutionProvider", 0, "T")
    assert [p[0] for p in trt.providers(Path("/x"))] == ["TensorrtExecutionProvider", "CUDAExecutionProvider"]


def test_make_session_refuses_silent_cpu_fallback(monkeypatch):
    import onnxruntime as ort

    class FakeSession:
        def __init__(self, *a, **k):
            pass

        def get_providers(self):
            return ["CPUExecutionProvider"]                  # what ORT does when the GPU provider fails to load
    monkeypatch.setattr(ort, "InferenceSession", FakeSession)
    with pytest.raises(RuntimeError, match="not used"):
        runtime.make_session("x.onnx", GPU)


# ------------------------------------------------------------------ accuracy gate
def test_gate_accepts_identical_and_tiny_drift():
    g = GOLD["yolox_s"]
    assert compare_detections(g, g) is None
    drift = [{**d, "conf": d["conf"] + 0.01, "bbox": [v + 0.002 for v in d["bbox"]]} for d in g]
    assert compare_detections(g, drift) is None


@pytest.mark.parametrize("mutate,reason", [
    (lambda g: [d for d in g if d["class"] != "dog"], "dog"),                                          # missed object
    (lambda g: [{**d, "conf": d["conf"] - 0.2} if d["class"] == "bicycle" else d for d in g], "confidence"),
    (lambda g: [{**d, "bbox": [d["bbox"][0] + 0.1, *d["bbox"][1:]]} if d["class"] == "bicycle" else d for d in g], "bicycle"),
    (lambda g: g + [{"class": "person", "class_id": 0, "conf": 0.9, "bbox": [0, 0, 0.1, 0.1]}], "unexpected"),
])
def test_gate_rejects_wrong_results(mutate, reason):
    assert reason in (compare_detections(GOLD["yolox_s"], mutate(GOLD["yolox_s"])) or "")


def test_golden_file_covers_the_ladder():
    assert set(GOLD) == set(MODELS)
    assert all(any(d["conf"] >= runtime.GATE_MIN_CONF for d in dets) for dets in GOLD.values())


# ------------------------------------------------------------------ choice
class FakeDet:
    def __init__(self, model, device, dets):
        self.model, self.device, self._dets, self.warm_ms = model, device, dets, None

    def detect(self, frame, *a, **k):
        return self._dets

    def warmup(self, runs=3):
        self.warm_ms = self.warm_ms or 1.0
        return self.warm_ms


def selector(tmp_path, latency, devices=(GPU, CPU), broken=(), wrong=(), monkeypatch=None):
    """latency[(model, device_key)] → ms; `broken` devices cannot load; `wrong` devices compute bad boxes."""
    made = []

    def factory(model, device):
        if device.key in broken:
            raise RuntimeError("driver error")
        dets = GOLD[model] if device.key not in wrong else [{**d, "conf": d["conf"] / 2} for d in GOLD[model]]
        det = FakeDet(model, device, dets)
        made.append((model, device.key))
        return det
    monkeypatch.setattr(autoselect, "_time", lambda det, frame: (latency[(det.model, det.device.key)],) * 2 + (10,))
    sel = RuntimeSelector(tmp_path, factory=factory, devices=lambda: list(devices))
    sel.made = made
    return sel


def lat(gpu, cpu):
    return {**{(m, "dml:1"): v for m, v in zip(MODELS, gpu)}, **{(m, "cpu"): v for m, v in zip(MODELS, cpu)}}


@pytest.fixture(autouse=True)
def _restore_selection():
    before, loaded = dict(yolox._selection), dict(yolox._shared)
    yield
    yolox.set_selection(before["model"], before["device"])
    yolox._shared.clear()                    # a failed test must not leave its fake detectors for later test files
    yolox._shared.update(loaded)


def test_largest_model_meeting_target_on_fastest_device(tmp_path, monkeypatch):
    sel = selector(tmp_path, lat(gpu=(5, 8, 15, 30, 70), cpu=(60, 250, 1100, 2500, 5000)), monkeypatch=monkeypatch)
    r = sel.select(target=20)                                       # budget 40 ms
    assert (r["model"], r["device_key"], r["meets_target"]) == ("yolox_m", "dml:1", True)
    assert yolox.selection()[0] == "yolox_m" and yolox.selection()[1].key == "dml:1"
    assert ("yolox_l", "dml:1") in sel.made and [m for m, d in sel.made if d == "cpu"] == ["yolox_nano"]   # stops at first miss


def test_none_meets_target_uses_fastest_nano(tmp_path, monkeypatch):
    sel = selector(tmp_path, lat(gpu=(90, 120, 200, 400, 900), cpu=(60, 250, 1100, 2500, 5000)), monkeypatch=monkeypatch)
    r = sel.select(target=20)
    assert (r["model"], r["device_key"], r["meets_target"]) == ("yolox_nano", "cpu", False)


def test_broken_or_inaccurate_gpu_falls_back_to_cpu(tmp_path, monkeypatch):
    for kind in ("broken", "wrong"):
        sel = selector(tmp_path / kind, lat(gpu=(1, 1, 1, 1, 1), cpu=(30, 70, 300, 900, 2000)),
                       **{kind: ("dml:1",)}, monkeypatch=monkeypatch)
        r = sel.select(target=10)                                   # budget 80 ms
        assert (r["model"], r["device_key"]) == ("yolox_tiny", "cpu")
        assert r["fallbacks"] and r["fallbacks"][0]["device_key"] == "dml:1"
        assert ("cannot load" if kind == "broken" else "accuracy check failed") in r["fallbacks"][0]["reason"]


def test_hybrid_laptop_prefers_faster_adapter(tmp_path, monkeypatch):
    latency = {**lat(gpu=(4, 6, 12, 25, 60), cpu=(60,) * 5), **{(m, "dml:0"): v for m, v in zip(MODELS, (20, 35, 90, 200, 500))}}
    sel = selector(tmp_path, latency, devices=(GPU, IGPU, CPU), monkeypatch=monkeypatch)
    r = sel.select(target=15)                                       # budget 53 ms
    assert (r["model"], r["device_key"]) == ("yolox_m", "dml:1")


def test_cache_skips_benchmark_until_fingerprint_changes(tmp_path, monkeypatch):
    sel = selector(tmp_path, lat(gpu=(5, 8, 15, 30, 70), cpu=(60,) * 5), monkeypatch=monkeypatch)
    sel.select(target=20)
    n = len(sel.made)
    r = sel.select(target=20)
    assert r["source"] == "cache" and r["model"] == "yolox_m" and len(sel.made) == n + 1      # loads only the choice
    r = sel.select(target=5)                                        # different target → new fingerprint
    assert r["source"] == "benchmark" and r["model"] == "yolox_l"
    assert json.loads((tmp_path / "runtime.json").read_text())["model"] == "yolox_l"


def test_fixed_model_env_skips_ladder(tmp_path, monkeypatch):
    monkeypatch.setenv("VMS_DETECTOR_MODEL", "yolox_s")
    sel = selector(tmp_path, lat(gpu=(5, 8, 15, 30, 70), cpu=(60,) * 5), monkeypatch=monkeypatch)
    r = sel.select(target=50)                                       # budget 16 ms: s meets it on the GPU
    assert r["model"] == "yolox_s" and {m for m, _ in sel.made} == {"yolox_s"}


def test_failure_leaves_a_working_cpu_detector(tmp_path, monkeypatch):
    sel = selector(tmp_path, lat(gpu=(1,) * 5, cpu=(1,) * 5), broken=("dml:1", "cpu"), monkeypatch=monkeypatch)
    sel.start()
    sel.wait(10)
    assert sel.state == "error" and "no device" in sel.error
    assert yolox.selection()[0] == "yolox_nano" and yolox.selection()[1].short == "cpu"
    assert yolox._selection_ready.is_set()                          # get_detector() never blocks forever


def test_detector_is_available_while_startup_benchmark_runs(monkeypatch):
    class Detector:
        def warmup(self):
            pass

    detector = Detector()
    pending = threading.Event()
    monkeypatch.setattr(yolox, "_selection_ready", pending)
    monkeypatch.setattr(yolox, "_selection", {"model": "yolox_nano", "device": None})
    monkeypatch.setattr(yolox, "_shared", {})
    monkeypatch.setattr(yolox, "YoloxDetector", lambda **_: detector)
    assert yolox.get_detector() is detector
    assert not pending.is_set()


def test_target_from_settings_and_clamped(tmp_path):
    class S:
        def __init__(self, v):
            self.v = v

        def load(self):
            return {"detector_target_fps": self.v}
    assert RuntimeSelector(tmp_path, S(25)).target_fps() == 25
    assert RuntimeSelector(tmp_path, S(10_000)).target_fps() == autoselect.MAX_TARGET
    assert RuntimeSelector(tmp_path, S("x")).target_fps() == autoselect.DEFAULT_TARGET_FPS
    assert RuntimeSelector(tmp_path).target_fps() == autoselect.DEFAULT_TARGET_FPS


# ------------------------------------------------------------------ API
def test_runtime_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.settings_store import SettingsStore
    with TestClient(app) as client:
        app.state.metrics.settings = app.state.runtime.settings = SettingsStore(tmp_path / "settings.json")
        st = client.get("/api/v1/system/runtime").json()
        assert st["state"] == "ready" and st["source"] == "disabled" and st["model"] == "yolox_nano" and st["ep"] == "cpu"
        assert "CPUExecutionProvider" in st["providers"] and st["configured_target_fps"] == autoselect.DEFAULT_TARGET_FPS
        assert client.get("/api/v1/system/health").json()["inference"]["runtime"]["model"] == "yolox_nano"
        bad = client.post("/api/v1/system/runtime/benchmark", json={"target_fps": 0})
        assert bad.status_code == 422 and "target_fps" in bad.json()["error"]["details"]["fields"]
        calls = []
        monkeypatch.setattr(app.state.runtime, "start", lambda force=False, target=None: calls.append((force, target)) or True)
        ok = client.post("/api/v1/system/runtime/benchmark", json={"target_fps": 25})
        assert ok.status_code == 202 and calls == [(True, 25.0)] and ok.json()["configured_target_fps"] == 25
        monkeypatch.setattr(app.state.runtime, "start", lambda force=False, target=None: False)
        assert client.post("/api/v1/system/runtime/benchmark", json={}).status_code == 409


# ------------------------------------------------------------------ every algorithm loads its models (startup self-test)
def test_self_test_runs_every_algorithm_on_the_chosen_detector():
    import cv2

    from app.analytics.algorithms import REGISTRY
    from app.analytics.selftest import run_self_test
    img = cv2.imread(str(yolox.MODELS_DIR / "dog.jpg"))
    if img is None:
        pytest.skip("models/dog.jpg not downloaded")
    report = run_self_test(cv2.resize(img, (640, 360)))
    tested = {r["algorithm"] for r in report}
    assert tested == {a.id for a in REGISTRY.values() if a.available and a.id != "noop"}
    assert all(r["ok"] for r in report), [r for r in report if not r["ok"]]
    by = {r["algorithm"]: r for r in report}
    assert by["line_counting"]["models"] == ["yolox_nano"] and by["phone_usage"]["models"] == ["yolox_nano", "yolox_tiny"]
    assert by["object_detection"]["detections"] > 0                              # the dog image is really detected


def test_phone_stage2_auto_follows_the_chosen_detector():
    from app.analytics.algorithms_phone import stage2_model
    yolox.set_selection("yolox_nano", None)
    assert stage2_model("auto") == "yolox_tiny"                                    # never below tiny (11/32 vs 31/32)
    yolox.set_selection("yolox_m", None)
    assert stage2_model("auto") == "yolox_m" and stage2_model("yolox_s") == "yolox_s"


def test_selector_attaches_self_test(tmp_path, monkeypatch):
    sel = selector(tmp_path, lat(gpu=(5, 8, 15, 30, 70), cpu=(60,) * 5), monkeypatch=monkeypatch)
    sel.after_select = lambda frame: [{"algorithm": "x", "ok": True, "shape": list(frame.shape)}]
    sel.start(target=20)
    sel.wait(10)
    assert sel.state == "ready" and sel.status()["self_test"] == [{"algorithm": "x", "ok": True, "shape": [360, 640, 3]}]
