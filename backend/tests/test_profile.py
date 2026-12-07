"""First-run profile: GET reports unconfigured until set; PUT validates, trims and persists (server-side)."""
from __future__ import annotations

from fastapi.testclient import TestClient


def test_profile_roundtrip(tmp_path, monkeypatch) -> None:
    from app import settings_store
    monkeypatch.setattr(settings_store, "DATA_DIR", tmp_path)
    from app.main import app
    from app.settings_store import SettingsStore
    with TestClient(app) as client:
        app.state.metrics.settings = SettingsStore(tmp_path / "settings.json")
        assert client.get("/api/v1/profile").json() == {"configured": False, "admin_name": None, "organization": None}
        bad = client.put("/api/v1/profile", json={"admin_name": "   ", "organization": "x" * 61})
        assert bad.status_code == 422 and set(bad.json()["error"]["details"]["fields"]) == {"admin_name", "organization"}
        ok = client.put("/api/v1/profile", json={"admin_name": "  Alex   Morgan ", "organization": "Acme  Steel Works"})
        assert ok.json() == {"configured": True, "admin_name": "Alex Morgan", "organization": "Acme Steel Works"}
        assert client.get("/api/v1/profile").json()["organization"] == "Acme Steel Works"
        assert (tmp_path / "settings.json").is_file()
