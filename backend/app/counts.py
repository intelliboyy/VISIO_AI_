"""Per-minute counting aggregates (architecture §4: "Aggregate per minute and persist counters"). No DB: one JSON file.

The counting plugin reports every crossing (and every class re-attribution) in `metrics["crossings"]`; `add()` folds them
into minute buckets keyed (session, camera, line). Buckets are written at most every SAVE_EVERY_S and on shutdown, kept for
RETENTION_S. `totals()` restores a session's live counters after a backend restart (plugin `restore` hook).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from .settings_store import DATA_DIR

SAVE_EVERY_S = 5.0
RETENTION_S = 8 * 86400


def _empty() -> dict[str, Any]:
    return {"in": 0, "out": 0, "by_class": {}}


def _apply(bucket: dict[str, Any], rec: dict[str, Any]) -> None:
    d, n = rec["direction"], int(rec.get("n", 1))
    if rec.get("total", True):
        bucket[d] += n
    row = bucket["by_class"].setdefault(rec["class"], {"in": 0, "out": 0})
    row[d] += n


def _merge(into: dict[str, Any], b: dict[str, Any]) -> None:
    into["in"] += b["in"]
    into["out"] += b["out"]
    for cls, row in b["by_class"].items():
        r = into["by_class"].setdefault(cls, {"in": 0, "out": 0})
        r["in"] += row["in"]
        r["out"] += row["out"]


class CountStore:
    def __init__(self, root: Path | None = None) -> None:
        self.path = (root or DATA_DIR) / "counts.json"
        # "session|camera|line" → {minute_start_ts(str): bucket}
        self.series: dict[str, dict[str, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._dirty = False
        self._saved_at = 0.0

    def load(self) -> None:
        try:
            self.series = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.series = {}

    def save(self, force: bool = False) -> None:
        now = time.time()
        if not self._dirty or (not force and now - self._saved_at < SAVE_EVERY_S):
            return
        with self._lock:
            cutoff = now - RETENTION_S
            for key in list(self.series):
                self.series[key] = {m: b for m, b in self.series[key].items() if float(m) >= cutoff}
                if not self.series[key]:
                    del self.series[key]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.series))
            tmp.replace(self.path)
            self._dirty, self._saved_at = False, now

    def add(self, session_id: str, camera_id: str, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self._lock:
            for rec in records:
                minute = str(int(rec["ts"] // 60 * 60))
                bucket = self.series.setdefault(f"{session_id}|{camera_id}|{rec['line_id']}", {}).setdefault(minute, _empty())
                _apply(bucket, rec)
            self._dirty = True
        self.save()

    def totals(self, session_id: str, camera_id: str, since_ts: float) -> dict[str, dict[str, Any]]:
        """{line_id: {in, out, by_class}} summed over buckets at/after since_ts (the current daily period)."""
        out: dict[str, dict[str, Any]] = {}
        prefix = f"{session_id}|{camera_id}|"
        with self._lock:
            for key, buckets in self.series.items():
                if not key.startswith(prefix):
                    continue
                acc = out.setdefault(key[len(prefix):], _empty())
                for minute, b in buckets.items():
                    if float(minute) + 60 > since_ts:          # bucket overlaps the period
                        _merge(acc, b)
        return out

    def query(self, session_id: str | None = None, camera_ids: list[str] | None = None, since_ts: float = 0.0,
              bucket_s: int = 60) -> list[dict[str, Any]]:
        """Per line: totals over the range and a time series re-bucketed to `bucket_s` (60 = per minute, 3600 = hourly)."""
        items = []
        with self._lock:
            for key, buckets in sorted(self.series.items()):
                sid, cam, line = key.split("|", 2)
                if (session_id and sid != session_id) or (camera_ids and cam not in camera_ids):
                    continue
                total, series = _empty(), {}
                for minute, b in buckets.items():
                    m = float(minute)
                    if m + 60 <= since_ts:
                        continue
                    _merge(total, b)
                    slot = series.setdefault(int(m // bucket_s * bucket_s), _empty())
                    _merge(slot, b)
                items.append({"session_id": sid, "camera_id": cam, "line_id": line, **total,
                              "series": [{"t": t, "in": v["in"], "out": v["out"]} for t, v in sorted(series.items())]})
        return items
