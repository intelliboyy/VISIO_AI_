from fastapi.testclient import TestClient

from app.main import app


def test_health_shape_and_ranges() -> None:
    with TestClient(app) as client:
        response = client.get("/api/v1/system/health")
    assert response.status_code == 200
    body = response.json()
    for key in ("cpu_pct", "ram_pct", "gpu", "inference", "ingest", "mediamtx", "disk", "ws_clients", "capacity", "host"):
        assert key in body, key
    assert 0 <= body["cpu_pct"] <= 100
    assert 0 < body["ram_pct"] <= 100
    assert body["host"]["cpu_threads"] >= 1
    assert body["host"]["ram_total_gb"] > 0
    assert body["disk"]["total_gb"] > 0 and body["disk"]["free_gb"] <= body["disk"]["total_gb"]


def test_gpu_is_null_or_valid() -> None:
    with TestClient(app) as client:
        gpu = client.get("/api/v1/system/health").json()["gpu"]
    if gpu is not None:
        assert gpu["util_pct"] is None or 0 <= gpu["util_pct"] <= 100     # null = not readable on this host (contract)
        assert gpu["mem_pct"] is None or 0 <= gpu["mem_pct"] <= 100


def test_no_gpu_is_null(monkeypatch, tmp_path) -> None:
    from app import metrics
    from app.gpu import GpuMonitor

    monkeypatch.setattr(metrics, "GpuMonitor", lambda: GpuMonitor(drm_root=tmp_path, nvidia_smi=""))
    with TestClient(app) as client:
        body = client.get("/api/v1/system/health").json()
    assert body["gpu"] is None and body["gpus"] == [] and body["gpu_selected_id"] is None
