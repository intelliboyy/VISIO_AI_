"""Append-only audit log (`<data>/audit.log`, JSON lines): who changed what, when, from where — logins, users,
cameras, analysis sessions, settings, event acknowledgements. Never contains passwords or camera URLs. The file is
rotated at 5 MB (one previous file kept as audit.log.1)."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

MAX_BYTES = 5 * 1024 * 1024


class AuditLog:
    def __init__(self, path: Path | None = None) -> None:
        from .. import settings_store
        self.path = path or Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR) / "audit.log"
        self._lock = threading.Lock()

    def record(self, action: str, actor: str | None, *, target: str | None = None, outcome: str = "ok", ip: str | None = None,
               role: str | None = None, details: dict[str, Any] | None = None) -> dict[str, Any]:
        entry = {"ts": round(time.time(), 3), "action": action, "actor": actor or "anonymous", "role": role, "target": target,
                 "outcome": outcome, "ip": ip, "details": details or {}}
        line = json.dumps(entry, separators=(",", ":"))
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                self.path.replace(self.path.with_suffix(".log.1"))
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return entry

    def list(self, limit: int = 200, actor: str | None = None, action: str | None = None, since: float | None = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for p in (self.path.with_suffix(".log.1"), self.path):
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
        rows = [r for r in rows if (not actor or r.get("actor") == actor) and (not action or str(r.get("action", "")).startswith(action))
                and (since is None or r.get("ts", 0) >= since)]
        return rows[::-1][:max(1, min(limit, 5000))]
