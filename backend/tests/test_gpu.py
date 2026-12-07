"""GPU discovery/sampling against fake sysfs trees for each vendor."""
from pathlib import Path

from fastapi.testclient import TestClient

from app.gpu import GpuMonitor, normalize_slot, parse_nvidia_smi


def make_card(root: Path, n: int, slot: str, vendor: str, driver: str, files: dict[str, str]) -> Path:
    card = root / f"card{n}"
    dev = card / "device"
    dev.mkdir(parents=True)
    (dev / "uevent").write_text(f"DRIVER={driver}\nPCI_SLOT_NAME={slot}\n")
    (dev / "vendor").write_text(vendor)
    (dev / "device").write_text("0x1234")
    drv = root / "drivers" / driver
    drv.mkdir(parents=True, exist_ok=True)
    (dev / "driver").symlink_to(drv)
    for rel, content in files.items():
        target = card / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    (root / f"card{n}-HDMI-A-1").mkdir()  # connector entry must be ignored
    return card


def no_lspci(argv):
    raise OSError("no lspci in tests")


def test_amd_discovery_and_sample(tmp_path: Path) -> None:
    make_card(tmp_path, 0, "0000:03:00.0", "0x1002", "amdgpu", {
        "device/product_name": "Radeon Test",
        "device/gpu_busy_percent": "42",
        "device/mem_info_vram_used": str(512 * 1024**2),
        "device/mem_info_vram_total": str(2 * 1024**3),
        "device/hwmon/hwmon3/temp1_input": "61000",
        "device/pp_dpm_sclk": "0: 200Mhz\n1: 800Mhz *\n2: 1400Mhz\n",
    })
    mon = GpuMonitor(drm_root=tmp_path, runner=no_lspci, nvidia_smi="")
    devices = mon.discover()
    assert [(d.id, d.vendor, d.name, d.driver) for d in devices] == [("0000:03:00.0", "amd", "Radeon Test", "amdgpu")]
    s = mon.sample()[0]
    assert s["util_pct"] == 42 and s["util_source"] == "sysfs"
    assert s["mem_pct"] == 25.0 and s["mem_total_gb"] == 2.0
    assert s["temp_c"] == 61.0
    assert (s["freq_mhz"], s["freq_max_mhz"]) == (800, 1400)


def test_intel_rc6_utilisation(tmp_path: Path, monkeypatch) -> None:
    card = make_card(tmp_path, 0, "0000:00:02.0", "0x8086", "i915", {
        "gt/gt0/rc6_residency_ms": "1000", "gt_act_freq_mhz": "300", "gt_max_freq_mhz": "1100",
    })
    clock = iter([10.0, 11.0])  # 1000 ms elapsed between samples
    monkeypatch.setattr("app.gpu.time.monotonic", lambda: next(clock))
    mon = GpuMonitor(drm_root=tmp_path, runner=no_lspci, nvidia_smi="")
    mon.discover()
    first = mon.sample()[0]
    assert first["vendor"] == "intel" and first["util_pct"] is None  # needs two samples
    (card / "gt/gt0/rc6_residency_ms").write_text("1250")  # idle 250 of 1000 ms → 75 % busy
    second = mon.sample()[0]
    assert second["util_pct"] == 75.0 and second["util_source"] == "rc6"
    assert (second["freq_mhz"], second["freq_max_mhz"]) == (300, 1100)


NVIDIA_OUT = "00000000:01:00.0, 0, NVIDIA GeForce RTX 3060, 37, 2048, 12288, 55\n00000000:02:00.0, 1, Tesla T4, [N/A], 100, 15360, [N/A]\n"


def test_parse_nvidia_smi() -> None:
    rows = parse_nvidia_smi(NVIDIA_OUT)
    a = rows["0000:01:00.0"]
    assert a["name"] == "NVIDIA GeForce RTX 3060" and a["util_pct"] == 37 and a["mem_pct"] == 16.7 and a["temp_c"] == 55
    b = rows["0000:02:00.0"]
    assert b["util_pct"] is None and b["temp_c"] is None


def test_mixed_amd_and_nvidia_with_and_without_drm(tmp_path: Path) -> None:
    make_card(tmp_path, 0, "0000:03:00.0", "0x1002", "amdgpu", {"device/gpu_busy_percent": "5"})
    make_card(tmp_path, 1, "0000:01:00.0", "0x10de", "nvidia", {})
    runner = lambda argv: NVIDIA_OUT if "nvidia-smi" in argv[0] else no_lspci(argv)
    mon = GpuMonitor(drm_root=tmp_path, runner=runner, nvidia_smi="/usr/bin/nvidia-smi")
    ids = {d.id: d for d in mon.discover()}
    assert set(ids) == {"0000:03:00.0", "0000:01:00.0", "0000:02:00.0"}  # T4 has no DRM node
    assert ids["0000:01:00.0"].name == "NVIDIA GeForce RTX 3060"
    by_id = {s["id"]: s for s in mon.sample()}
    assert by_id["0000:01:00.0"]["util_pct"] == 37 and by_id["0000:01:00.0"]["util_source"] == "nvidia-smi"
    assert by_id["0000:03:00.0"]["util_pct"] == 5


def test_unknown_vendor_listed_with_null_metrics(tmp_path: Path) -> None:
    make_card(tmp_path, 0, "0000:05:00.0", "0x1a03", "ast", {})
    mon = GpuMonitor(drm_root=tmp_path, runner=no_lspci, nvidia_smi="")
    mon.discover()
    s = mon.sample()[0]
    assert s["vendor"] == "other" and s["util_pct"] is None and s["mem_pct"] is None


def test_normalize_slot() -> None:
    assert normalize_slot("00000000:01:00.0") == "0000:01:00.0"
    assert normalize_slot("0000:03:00.0") == "0000:03:00.0"
    assert normalize_slot("01:00.0") == "0000:01:00.0"


def test_gpu_picker_api(tmp_path: Path, monkeypatch) -> None:
    make_card(tmp_path, 0, "0000:03:00.0", "0x1002", "amdgpu", {"device/gpu_busy_percent": "10"})
    make_card(tmp_path, 1, "0000:00:02.0", "0x8086", "i915", {})
    from app import metrics
    monkeypatch.setattr(metrics, "GpuMonitor", lambda: GpuMonitor(drm_root=tmp_path, runner=no_lspci, nvidia_smi=""))
    from app.settings_store import SettingsStore
    monkeypatch.setattr(metrics, "SettingsStore", lambda: SettingsStore(tmp_path / "settings.json"))
    from app.main import app
    with TestClient(app) as client:
        listing = client.get("/api/v1/system/gpus").json()
        assert len(listing["items"]) == 2
        assert listing["selected_id"] == "0000:03:00.0"  # first with readable utilisation
        r = client.put("/api/v1/system/gpus/selected", json={"device_id": "0000:00:02.0"})
        assert r.status_code == 200 and r.json()["gpu"]["vendor"] == "intel"
        assert client.get("/api/v1/system/health").json()["gpu"]["id"] == "0000:00:02.0"
        bad = client.put("/api/v1/system/gpus/selected", json={"device_id": "nope"})
        assert bad.status_code == 404 and bad.json()["error"]["code"] == "NOT_FOUND"
    # choice persisted and restored on restart
    with TestClient(app) as client:
        assert client.get("/api/v1/system/gpus").json()["selected_id"] == "0000:00:02.0"
