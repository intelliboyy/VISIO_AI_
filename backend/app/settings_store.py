"""Tiny JSON settings store (demo: no database). Location: $VMS_DATA_DIR or backend/data."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

DATA_DIR = Path(os.environ.get("VMS_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DATA_DIR / "settings.json"
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def update(self, **values: Any) -> dict[str, Any]:
        with self._lock:
            data = {**self.load(), **values}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2))
            tmp.replace(self.path)  # atomic
            return data
