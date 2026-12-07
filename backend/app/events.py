"""Event engine (handoff §6 "Event", contract §4). SQLite (`data/events.db`, stdlib) + JPEG snapshots in `data/events/`.

Plugins return CANDIDATES (`kind: created | ended`); this engine
* assigns an id (EVT-000001…), stores the event, saves an annotated snapshot SYNCHRONOUSLY (spec: before
  the event is announced), then calls `on_created` (→ WebSocket `event_created`);
* applies `ended` candidates to every event of the same stay (`key`) → `on_updated` (→ `event_updated`);
* serves list/filter/get/patch/stats/count/iterate for the REST API. Evidence clips: app/evidence.py (clip_status pending → ready).

Time stamps: `ts` stays UTC ISO-8601 (ms, "Z"). Every event also carries the SITE's local `local_date` (YYYY-MM-DD),
`local_time` (HH:MM:SS), `tz` (IANA name, or "UTC+hh:mm" when the PC has no named zone), `tz_abbr` (strftime %Z) and
`utc_offset` ("+05:30"), computed once from `ts` when the event is created. Site zone resolution: setting
`site_timezone` → `TZ` env → /etc/localtime symlink → the PC's current fixed offset. Changing the zone later does NOT
rewrite stored stamps (they say where/when the event happened); `load()` only backfills events that have none, using
the zone in force at load time.

Storage (6 months, 200k+ events): table `events(seq, id, ts, camera_id, algorithm_id, type, severity, status, key, data)`;
`data` is the full event JSON, the other columns are copies for filtering (indexes on ts, (camera_id, ts), (type, ts), key).
`seq` is the numeric part of the id (EVT-000042 → 42) and `meta.next_seq` keeps ids unique after retention empties the
table. One connection guarded by one lock (inference threads write, API threads read, retention runs in a thread);
WAL + synchronous=NORMAL; every change is one INSERT/UPDATE, nothing is rewritten. A legacy `events.json` is imported once
by `load()` (marker in `meta`) and renamed `events.json.migrated`.

`visible` (department routing): a callable `dict -> bool` applied to EVERY event before paging / counting / exporting.
It may carry `types` (frozenset | None) and `min_severity` (str | None) attributes, pushed into SQL as an optimisation
only; the callable is still called for every candidate row.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

import cv2
import numpy as np

from .settings_store import DATA_DIR

log = logging.getLogger("vms.events")
SEVERITY_ORDER = ("info", "low", "medium", "high", "critical")
CSV_COLUMNS = ["id", "ts", "local_date", "local_time", "tz", "camera_id", "algorithm_id", "type", "severity", "status", "track_id",
               "zone_id", "confidence", "dwell_s", "note"]
_ID_NUM = re.compile(r"^EVT-(\d+)$")
BATCH = 500


# ---------------------------------------------------------------- timeline buckets
BUCKETS = ("hour", "day", "week")
MAX_BUCKETS = 5000


def auto_bucket(days: int) -> str:
    """hour for ranges of up to 2 days, day up to 62 days, week beyond."""
    return "hour" if days <= 2 else "day" if days <= 62 else "week"


def bucket_starts(start: datetime, end: datetime, zone: tzinfo, bucket: str) -> list[datetime]:
    """UTC instants at which each bucket of [start, end) begins, cut at LOCAL hour / midnight / Monday (DST-correct: a day may be
    23 or 25 hours). The first bucket begins at `start` and the last ends at `end`, so every bucket lies inside the range."""
    out: list[datetime] = []
    if bucket == "hour":
        t = start
        while t < end:
            out.append(t)
            t += timedelta(hours=1)
        return out
    step = 1 if bucket == "day" else 7
    day = start.astimezone(zone).date()
    if bucket == "week":
        day -= timedelta(days=day.weekday())
    first = True
    while True:
        t = start if first else datetime.combine(day, datetime.min.time(), tzinfo=zone).astimezone(timezone.utc)
        if t >= end:
            return out
        out.append(t)
        first = False
        day += timedelta(days=step)


def csv_cell(v: Any) -> Any:
    """CSV-injection guard: a string a spreadsheet could run as a formula gets a leading apostrophe."""
    return "'" + v if isinstance(v, str) and v and v[0] in "=+-@\t\r" else v


def _json_default(o: Any) -> Any:
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"{type(o).__name__} is not JSON serialisable")


def _dumps(e: dict[str, Any]) -> str:
    return json.dumps(e, default=_json_default)
STATUSES = ("new", "acknowledged", "resolved", "false_positive")
SEVERITY_BGR = {"critical": (60, 60, 240), "high": (40, 140, 255), "medium": (40, 200, 240), "low": (120, 200, 90), "info": (200, 200, 200)}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _fixed_zone() -> tuple[tzinfo, str]:
    off = datetime.now().astimezone().utcoffset() or timedelta(0)
    m = int(off.total_seconds() // 60)
    name = f"UTC{'+' if m >= 0 else '-'}{abs(m) // 60:02d}:{abs(m) % 60:02d}"
    return timezone(off, name), name


def _try_zone(name: str | None) -> tuple[tzinfo, str] | None:
    try:
        return (ZoneInfo(name), name) if name else None
    except Exception:  # noqa: BLE001 — unknown key / bad value / no tz database
        return None


def system_zone() -> tuple[tzinfo, str]:
    """The PC's zone: TZ env → /etc/localtime symlink name → fixed offset 'UTC+hh:mm'."""
    got = _try_zone((os.environ.get("TZ") or "").lstrip(":"))
    if not got:
        try:
            target = os.path.realpath("/etc/localtime")
            got = _try_zone(target.split("zoneinfo/", 1)[1]) if "zoneinfo/" in target else None
        except OSError:
            got = None
    return got or _fixed_zone()


def site_zone(name: str | None = None) -> tuple[tzinfo, str]:
    """(tzinfo, name) for the site: a valid `name` (the site_timezone setting) wins, else the PC's zone."""
    return _try_zone(name) or system_zone()


def local_stamp(ts: float, zone: tzinfo, name: str) -> dict[str, str]:
    d = datetime.fromtimestamp(ts, zone)
    off = d.strftime("%z")
    return {"local_date": d.strftime("%Y-%m-%d"), "local_time": d.strftime("%H:%M:%S"), "tz": name,
            "tz_abbr": d.strftime("%Z") or name, "utc_offset": f"{off[:3]}:{off[3:]}"}


def stamp_text(ts: float, zone: tzinfo | None = None) -> str:
    """Snapshot burn-in: 'YYYY-MM-DD HH:MM:SS ABBR' in the site zone (default: the PC's zone)."""
    z = zone or system_zone()[0]
    d = datetime.fromtimestamp(ts, z)
    return f"{d.strftime('%Y-%m-%d %H:%M:%S')} {d.strftime('%Z')}".rstrip()


def annotate(frame: np.ndarray, cand: dict[str, Any], zone: tzinfo | None = None) -> np.ndarray:
    """Snapshot overlay: zone (filled + outline), exclusions (hatched grey), the object's box and a label."""
    img = frame.copy()
    h, w = img.shape[:2]
    px = lambda poly: np.array([[int(x * w), int(y * h)] for x, y in poly], np.int32)  # noqa: E731
    color = SEVERITY_BGR.get(cand.get("severity", "high"), (40, 140, 255))
    if cand.get("polygon"):
        layer = img.copy()
        cv2.fillPoly(layer, [px(cand["polygon"])], color)
        img = cv2.addWeighted(layer, 0.22, img, 0.78, 0)
        cv2.polylines(img, [px(cand["polygon"])], True, color, 2, cv2.LINE_AA)
    for ex in cand.get("exclusions") or []:
        cv2.polylines(img, [px(ex)], True, (160, 160, 160), 1, cv2.LINE_AA)
    if cand.get("line"):                       # counting line + arrow towards the IN side
        ln = cand["line"]
        a, b = np.array([ln["p1"][0] * w, ln["p1"][1] * h]), np.array([ln["p2"][0] * w, ln["p2"][1] * h])
        lc = (0, 215, 255)                       # yellow: readable on asphalt/grass whatever the severity colour
        cv2.line(img, tuple(int(v) for v in a), tuple(int(v) for v in b), (0, 0, 0), 5, cv2.LINE_AA)
        cv2.line(img, tuple(int(v) for v in a), tuple(int(v) for v in b), lc, 3, cv2.LINE_AA)
        d = b - a
        normal = np.array([-d[1], d[0]]) / max(float(np.hypot(*d)), 1e-9)       # points to the RIGHT side (y down)
        if ln.get("in_direction") == "right_to_left":
            normal = -normal
        mid = (a + b) / 2
        tail, tip = tuple(int(v) for v in mid - normal * 30), tuple(int(v) for v in mid + normal * 30)
        cv2.arrowedLine(img, tail, tip, (0, 0, 0), 5, cv2.LINE_AA, tipLength=0.4)
        cv2.arrowedLine(img, tail, tip, lc, 3, cv2.LINE_AA, tipLength=0.4)
        org = tuple(int(v) for v in mid + normal * 40 + np.array([6, 6]))
        cv2.putText(img, "IN", org, cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(img, "IN", org, cv2.FONT_HERSHEY_SIMPLEX, 0.6, lc, 2, cv2.LINE_AA)
    for bx in cand.get("boxes") or []:          # several labelled boxes (e.g. the empty seats of a people-away event)
        bx1, by1, bx2, by2 = bx["bbox"]
        q1, q2 = (int(bx1 * w), int(by1 * h)), (int(bx2 * w), int(by2 * h))
        cv2.rectangle(img, q1, q2, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.rectangle(img, q1, q2, (0, 200, 255), 2, cv2.LINE_AA)
        if bx.get("label"):
            cv2.putText(img, bx["label"], (q1[0], max(12, q1[1] - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(img, bx["label"], (q1[0], max(12, q1[1] - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 200, 255), 1, cv2.LINE_AA)
    if cand.get("link"):                       # proximity: hazard box + segment from the person's feet to its footprint
        lk = cand["link"]
        hx1, hy1, hx2, hy2 = lk["b_bbox"]
        cv2.rectangle(img, (int(hx1 * w), int(hy1 * h)), (int(hx2 * w), int(hy2 * h)), (0, 140, 255), 2, cv2.LINE_AA)
        ax, ay = (lk["a_bbox"][0] + lk["a_bbox"][2]) / 2, lk["a_bbox"][3]
        fy1 = hy2 - 0.25 * (hy2 - hy1)                                       # footprint strip (same rule as the plugin)
        nx, ny = min(max(ax, hx1), hx2), min(max(ay, fy1), hy2)
        lc = (0, 0, 255) if lk.get("level") == "danger" else (0, 200, 255)
        cv2.line(img, (int(ax * w), int(ay * h)), (int(nx * w), int(ny * h)), (0, 0, 0), 4, cv2.LINE_AA)
        cv2.line(img, (int(ax * w), int(ay * h)), (int(nx * w), int(ny * h)), lc, 2, cv2.LINE_AA)
    if cand.get("bbox"):
        x1, y1, x2, y2 = cand["bbox"]
        p1, p2 = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
        cv2.rectangle(img, p1, p2, (0, 0, 255), 2, cv2.LINE_AA)
        cv2.circle(img, (int((x1 + x2) / 2 * w), int(y2 * h)), 4, (0, 0, 255), -1, cv2.LINE_AA)   # foot point
        label = cand.get("label") or f"{cand.get('class', 'object')} #{cand.get('track_id', '?')} {cand.get('dwell_s') or 0:.1f}s in {cand.get('zone_name', cand.get('zone_id', ''))}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        ty = max(th + 6, p1[1] - 4)
        lx = max(0, min(p1[0], w - tw - 8))                  # keep the label inside the picture
        cv2.rectangle(img, (lx, ty - th - 6), (lx + tw + 6, ty + 2), (0, 0, 255), -1)
        cv2.putText(img, label, (lx + 3, ty - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
    stamp = stamp_text(cand.get("ts", time.time()), zone)
    cv2.putText(img, f"{cand.get('camera_id', '')}  {stamp}", (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2, cv2.LINE_AA)
    cv2.putText(img, f"{cand.get('camera_id', '')}  {stamp}", (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (20, 20, 20), 1, cv2.LINE_AA)
    return img


SCHEMA = """
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, ts TEXT, camera_id TEXT, algorithm_id TEXT,
                                  type TEXT, severity TEXT, status TEXT, key TEXT, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_events_camera_ts ON events(camera_id, ts);
CREATE INDEX IF NOT EXISTS ix_events_type_ts ON events(type, ts);
CREATE INDEX IF NOT EXISTS ix_events_key ON events(key);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v INTEGER);
"""
INSERT_SQL = "INSERT INTO events(seq,id,ts,camera_id,algorithm_id,type,severity,status,key,data) VALUES(?,?,?,?,?,?,?,?,?,?)"


def _s(v: Any) -> str | None:
    return v if isinstance(v, str) else None


def _row(seq: int, e: dict[str, Any]) -> tuple[Any, ...]:
    return (seq, e["id"], _s(e.get("ts")), _s(e.get("camera_id")), _s(e.get("algorithm_id")), _s(e.get("type")), _s(e.get("severity")),
            _s(e.get("status")), _s(e.get("key")), _dumps(e))


def seq_of(eid: Any) -> int | None:
    m = _ID_NUM.match(eid) if isinstance(eid, str) else None
    return int(m.group(1)) if m else None


def _unique(path: Path, suffix: str) -> Path:
    target = path.with_name(path.name + suffix)
    return target if not target.exists() else path.with_name(f"{path.name}{suffix}.{int(time.time())}")


class EventStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or DATA_DIR
        self.path = self.root / "events.json"            # legacy file, imported once by load()
        self.db_path = self.root / "events.db"
        self.snap_dir = self.root / "events"
        self._lock = threading.RLock()
        self._next_seq = 1
        self.on_created: Callable[[dict[str, Any]], None] = lambda e: None
        self.on_updated: Callable[[dict[str, Any]], None] = lambda e: None
        self.zone_name: Callable[[], str | None] = lambda: None     # site_timezone setting (main.py); None → the PC's zone
        self._zone_cache: tuple[float, tzinfo, str] | None = None
        self.before_announce: Callable[[dict[str, Any]], None] = lambda e: None    # evidence: clip pending/unavailable
        self._db = self._open()

    def zone(self) -> tuple[tzinfo, str]:
        """Site zone, re-resolved at most every 5 s (the setting lives in settings.json)."""
        now = time.monotonic()
        if not self._zone_cache or now - self._zone_cache[0] > 5:
            try:
                z, n = site_zone(self.zone_name())
            except Exception:  # noqa: BLE001
                z, n = system_zone()
            self._zone_cache = (now, z, n)
        return self._zone_cache[1], self._zone_cache[2]

    # ---------- persistence ----------
    def _connect(self) -> sqlite3.Connection:
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None, timeout=30)   # autocommit; BEGIN is explicit
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(SCHEMA)
        except BaseException:
            db.close()
            raise
        return db

    def _open(self) -> sqlite3.Connection:
        try:
            db = self._connect()
        except sqlite3.DatabaseError:                    # not a database / corrupt: keep the file aside, start a fresh one
            log.exception("events.db unreadable; moved aside and recreated")
            for suffix in ("", "-wal", "-shm"):
                p = self.db_path.with_name(self.db_path.name + suffix)
                if p.exists():
                    p.replace(_unique(p, ".corrupt"))
            db = self._connect()
        top = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
        saved = db.execute("SELECT v FROM meta WHERE k='next_seq'").fetchone()
        self._next_seq = max(top + 1, int(saved[0]) if saved else 1)
        return db

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _transaction(self, fn: Callable[[], Any]) -> Any:
        """Run `fn` (DB statements) in one transaction. Caller holds the lock."""
        self._db.execute("BEGIN")
        try:
            out = fn()
            self._db.execute("COMMIT")
            return out
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def load(self) -> None:
        """Startup: import a legacy events.json once (idempotent), never crash on a bad file."""
        if not self.path.is_file():
            return
        try:
            self._migrate_json()
        except Exception:  # noqa: BLE001 — a bad legacy file must not stop the server
            log.exception("events.json migration failed; file left in place")

    def _migrate_json(self) -> None:
        with self._lock:
            if self._db.execute("SELECT 1 FROM meta WHERE k='json_migrated'").fetchone():
                self.path.replace(_unique(self.path, ".migrated"))        # imported earlier, the rename was interrupted
                return
            try:
                rows = json.loads(self.path.read_text())
                if not isinstance(rows, list):
                    raise ValueError("not a list")
            except (OSError, ValueError) as exc:
                log.warning("events.json unreadable (%s); moved to events.json.corrupt", exc)
                self.path.replace(_unique(self.path, ".corrupt"))
                return
            zone, zname = self.zone()
            batch, top = [], 0
            for e in rows:
                seq = seq_of(e.get("id")) if isinstance(e, dict) else None
                if seq is None:
                    continue
                if "local_date" not in e:                  # older event: stamp from ts in the current zone
                    try:
                        e.update(local_stamp(datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp(), zone, zname))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        pass
                batch.append(_row(seq, e))
                top = max(top, seq)

            def run() -> None:
                self._db.executemany("INSERT OR IGNORE" + INSERT_SQL[6:], batch)
                self._bump_seq(top + 1)
                self._db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('json_migrated',1)")
            self._transaction(run)
            self._next_seq = max(self._next_seq, top + 1)
            log.info("events.json: %s events imported into events.db", len(batch))
            self.path.replace(_unique(self.path, ".migrated"))

    def _bump_seq(self, nxt: int) -> None:
        self._db.execute("INSERT INTO meta(k,v) VALUES('next_seq',?) ON CONFLICT(k) DO UPDATE SET v=max(v, excluded.v)", (nxt,))

    # ---------- ingestion from plugins ----------
    def process(self, cand: dict[str, Any], session_id: str, algorithm_id: str, frame: np.ndarray | None) -> dict[str, Any] | None:
        if cand.get("kind", "created") == "ended":
            return self._end(cand)
        if cand.get("kind") == "updated":
            return self._update(cand)
        return self._create(cand, session_id, algorithm_id, frame)

    def _create(self, cand: dict[str, Any], session_id: str, algorithm_id: str, frame: np.ndarray | None,
                note: str | None = None) -> dict[str, Any]:
        with self._lock:
            seq = self._next_seq
            self._next_seq += 1
        eid = f"EVT-{seq:06d}"
        snapshot = None
        zone, zname = self.zone()
        if frame is not None:
            self.snap_dir.mkdir(parents=True, exist_ok=True)
            ok, buf = cv2.imencode(".jpg", annotate(frame, cand, zone), [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ok:
                (self.snap_dir / f"{eid}.jpg").write_bytes(buf.tobytes())   # saved BEFORE the event is announced
                snapshot = f"/api/v1/events/{eid}/snapshot"
        event = {
            "id": eid, "session_id": session_id, "camera_id": cand["camera_id"], "algorithm_id": algorithm_id,
            "type": cand.get("type", algorithm_id), "severity": cand.get("severity", "medium"), "status": "new",
            "ts": iso(cand["ts"]), **local_stamp(cand["ts"], zone, zname), "track_id": cand.get("track_id"), "zone_id": cand.get("zone_id"),
            "confidence": cand.get("confidence"), "dwell_s": cand.get("dwell_s"),
            "payload": {"bbox": cand.get("bbox"), "class": cand.get("class"), "zone_name": cand.get("zone_name"),
                        "entered_at": iso(cand["entered_at"]) if cand.get("entered_at") else None, "ended_at": None, "ongoing": True,
                        **(cand.get("extra") or {})},
            "snapshot_url": snapshot, "clip_url": None, "clip_status": "unavailable",
            "note": note, "acknowledged_at": None, "updated_at": iso(time.time()), "key": cand.get("key"),
        }
        try:
            self.before_announce(event)
        except Exception:  # noqa: BLE001 — evidence problems never block the event
            event["clip_status"] = "failed"
        row = _row(seq, event)
        with self._lock:
            def run() -> None:
                self._db.execute(INSERT_SQL, row)
                self._bump_seq(seq + 1)
            self._transaction(run)
        self.on_created(event)
        return event

    def create_upload(self, jpeg: bytes, *, camera_id: str, event_type: str, severity: str, note: str | None,
                      captured_at: float, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """A manual event uploaded by the mobile app: the photo becomes the event snapshot (stamped with camera id
        and site time by `_create`), so it flows through the normal list, WebSocket, e-mail and export paths."""
        frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError("not a decodable image")
        h, w = frame.shape[:2]
        if w > 1920:                                        # field photos are often 12 MP; keep the evidence readable
            frame = cv2.resize(frame, (1920, max(1, round(h * 1920 / w))), interpolation=cv2.INTER_AREA)
        payload = {"source": "mobile", "ongoing": False, "ended_at": iso(captured_at),
                   "uploaded_at": iso(time.time()), **(extra or {})}
        cand = {"kind": "created", "camera_id": camera_id, "type": event_type, "severity": severity,
                "ts": captured_at, "extra": payload}
        return self._create(cand, "mobile", "manual_upload", frame, note=note)

    def _modify(self, rows: list[tuple[str]], fn: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        """Apply `fn` to the events behind `rows` ((data,) tuples); persist those it accepted (returned True). Caller holds the lock."""
        changed = []
        for (data,) in rows:
            e = json.loads(data)
            if fn(e):
                self._db.execute("UPDATE events SET data=?, status=?, severity=? WHERE id=?", (_dumps(e), _s(e.get("status")), _s(e.get("severity")), e["id"]))
                changed.append(e)
        return changed

    def _modify_by_key(self, key: Any, fn: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
        if not key:
            return None
        with self._lock:
            changed = self._transaction(lambda: self._modify(self._db.execute("SELECT data FROM events WHERE key=? ORDER BY seq", (key,)).fetchall(), fn))
        for e in changed:
            self.on_updated(e)
        return changed[-1] if changed else None

    def _update(self, cand: dict[str, Any]) -> dict[str, Any] | None:
        """Batched events (counting): merge new payload fields into the event(s) of this batch `key`."""
        def apply(e: dict[str, Any]) -> bool:
            e["payload"].update(cand.get("extra") or {})
            if cand.get("final"):
                e["payload"]["ongoing"] = False
                e["payload"]["ended_at"] = iso(cand["ts"])
            e["updated_at"] = iso(time.time())
            return True
        return self._modify_by_key(cand.get("key"), apply)

    def _end(self, cand: dict[str, Any]) -> dict[str, Any] | None:
        def apply(e: dict[str, Any]) -> bool:
            if not e["payload"].get("ongoing"):
                return False
            e["payload"]["ended_at"] = iso(cand["ended_at"]) if cand.get("ended_at") else iso(cand["ts"])
            e["payload"]["ongoing"] = False
            e["payload"]["total_dwell_s"] = cand.get("dwell_s")
            e["payload"].update(cand.get("extra") or {})          # plugin summary of the episode (e.g. min distance)
            e["updated_at"] = iso(time.time())
            return True
        return self._modify_by_key(cand.get("key"), apply)

    # ---------- queries ----------
    def get(self, eid: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._db.execute("SELECT data FROM events WHERE id=?", (eid,)).fetchone()
        return json.loads(r[0]) if r else None

    @staticmethod
    def _where(f: dict[str, Any], visible: Callable[[dict[str, Any]], bool] | None) -> tuple[list[str], list[Any]]:
        cl: list[str] = []
        args: list[Any] = []

        def one_of(col: str, vals: Any) -> None:
            vals = list(vals)
            cl.append(f"{col} IN ({','.join('?' * len(vals))})" if vals else "0")
            args.extend(vals)

        if f.get("camera_ids"):
            one_of("camera_id", f["camera_ids"])
        if f.get("severities"):
            one_of("severity", f["severities"])
        if f.get("statuses"):
            one_of("status", f["statuses"])
        if f.get("types"):
            one_of("type", f["types"])
        if f.get("algorithm_id"):
            cl.append("algorithm_id=?")
            args.append(f["algorithm_id"])
        for key, op in (("since", ">="), ("until", "<="), ("before", "<")):       # `before` = exclusive end (local-date ranges)
            if f.get(key):
                cl.append(f"ts {op} ?")
                args.append(f[key])
        if f.get("q"):
            cl.append("instr(lower(data), ?) > 0")
            args.append(f["q"].lower())
        if visible is not None:                           # optional push-down of what the predicate is known to allow
            vt = getattr(visible, "types", None)
            if vt is not None:
                one_of("type", sorted(vt))
            ms = getattr(visible, "min_severity", None)
            if ms in SEVERITY_ORDER:
                one_of("severity", SEVERITY_ORDER[SEVERITY_ORDER.index(ms):])
        return cl, args

    def _scan(self, filters: dict[str, Any], visible: Callable[[dict[str, Any]], bool] | None, *, newest_first: bool,
              after_seq: int | None = None, batch: int = BATCH) -> Iterator[dict[str, Any]]:
        """Keyset scan on seq. Two steps per batch so the sort only touches integers (index-only on ts / camera / type):
        the matching seqs first, then the JSON of exactly those rows. `visible` is called outside the lock."""
        cl, args = self._where(filters, visible)
        order, cmp = ("DESC", "<") if newest_first else ("ASC", ">")
        last = after_seq
        while True:
            conds = cl + ([f"seq {cmp} ?"] if last is not None else [])
            sql = f"SELECT seq FROM events {'WHERE ' + ' AND '.join(conds) if conds else ''} ORDER BY seq {order} LIMIT ?"
            with self._lock:
                seqs = [r[0] for r in self._db.execute(sql, args + ([last] if last is not None else []) + [batch]).fetchall()]
                data: dict[int, str] = {}
                if seqs:
                    data = dict(self._db.execute(f"SELECT seq, data FROM events WHERE seq IN ({','.join('?' * len(seqs))})", seqs).fetchall())
            for s in seqs:
                try:
                    e = json.loads(data[s])
                except (KeyError, ValueError):
                    continue
                if visible is None or visible(e):
                    yield e
            if len(seqs) < batch:
                return
            last = seqs[-1]

    @staticmethod
    def _filters(camera_ids: Any = None, severities: Any = None, statuses: Any = None, algorithm_id: Any = None, since: Any = None,
                 until: Any = None, q: Any = None, types: Any = None, before: Any = None) -> dict[str, Any]:
        return {"camera_ids": camera_ids, "severities": severities, "statuses": statuses, "algorithm_id": algorithm_id, "since": since,
                "until": until, "q": q, "types": types, "before": before}

    def query(self, camera_ids: list[str] | None = None, severities: list[str] | None = None, statuses: list[str] | None = None,
              algorithm_id: str | None = None, since: str | None = None, until: str | None = None, q: str | None = None,
              cursor: str | None = None, limit: int = 50, types: list[str] | None = None,
              visible: Callable[[dict[str, Any]], bool] | None = None, before: str | None = None) -> dict[str, Any]:
        """Newest first. `cursor` = id of the last item of the previous page (keyset on seq: stable while events arrive)."""
        f = self._filters(camera_ids, severities, statuses, algorithm_id, since, until, q, types, before)
        batch = limit + 1 if visible is None else max(200, 2 * limit)
        items = []
        for e in self._scan(f, visible, newest_first=True, after_seq=seq_of(cursor), batch=batch):
            items.append(e)
            if len(items) > limit:
                break
        return {"items": items[:limit], "next_cursor": items[limit - 1]["id"] if len(items) > limit else None}

    def count(self, filters: dict[str, Any] | None = None, visible: Callable[[dict[str, Any]], bool] | None = None,
              stop_at: int | None = None) -> int:
        """Matching events. Without `visible`: one indexed COUNT. With it every candidate is checked (stops at `stop_at`)."""
        f = self._filters(**(filters or {}))
        if visible is None:
            cl, args = self._where(f, None)
            with self._lock:
                return self._db.execute(f"SELECT COUNT(*) FROM events {'WHERE ' + ' AND '.join(cl) if cl else ''}", args).fetchone()[0]
        n = 0
        for _ in self._scan(f, visible, newest_first=False):
            n += 1
            if stop_at is not None and n >= stop_at:
                break
        return n

    def iter_events(self, filters: dict[str, Any] | None = None, visible: Callable[[dict[str, Any]], bool] | None = None,
                    newest_first: bool = False) -> Iterator[dict[str, Any]]:
        """Oldest first (or newest first), in batches of ~500 (bounded memory); no lock is held between batches."""
        return self._scan(self._filters(**(filters or {})), visible, newest_first=newest_first)

    def timeline(self, start: datetime, end: datetime, zone: tzinfo, bucket: str, filters: dict[str, Any] | None = None,
                 visible: Callable[[dict[str, Any]], bool] | None = None) -> list[dict[str, Any]]:
        """Counts per bucket over [start, end) (UTC datetimes), every bucket present (zeros included). One indexed pass over `ts`;
        without `visible` only (ts, severity, type) are read in SQL, with it every event is loaded and checked."""
        starts = bucket_starts(start, end, zone, bucket)
        keys = [iso(t.timestamp()) for t in starts]               # ISO-8601 'Z' strings sort like instants
        out = [{"start_local": t.astimezone(zone).isoformat(timespec="seconds"), "start_utc": k, "count": 0,
                "by_severity": dict.fromkeys(SEVERITY_ORDER, 0), "by_type": {}} for t, k in zip(starts, keys)]

        def add(ts: Any, sev: Any, typ: Any) -> None:
            if not isinstance(ts, str):
                return
            i = bisect_right(keys, ts) - 1
            if i < 0:
                return
            b = out[i]
            b["count"] += 1
            if sev in b["by_severity"]:
                b["by_severity"][sev] += 1
            t = typ if isinstance(typ, str) else "unknown"
            b["by_type"][t] = b["by_type"].get(t, 0) + 1

        f = {**(filters or {}), "since": iso(start.timestamp()), "before": iso(end.timestamp())}
        if visible is not None:
            for e in self.iter_events(f, visible):
                add(e.get("ts"), e.get("severity"), e.get("type"))
            return out
        cl, args = self._where(self._filters(**f), None)
        with self._lock:
            cur = self._db.execute(f"SELECT ts, severity, type FROM events {'WHERE ' + ' AND '.join(cl) if cl else ''}", args)
            while rows := cur.fetchmany(20_000):
                for ts, sev, typ in rows:
                    add(ts, sev, typ)
        return out

    def patch(self, eid: str, status: str | None, note: str | None) -> dict[str, Any] | None:
        def apply(e: dict[str, Any]) -> bool:
            if status is not None:
                e["status"] = status
                if status != "new" and not e["acknowledged_at"]:
                    e["acknowledged_at"] = iso(time.time())
            if note is not None:
                e["note"] = note[:2000]
            e["updated_at"] = iso(time.time())
            return True
        with self._lock:
            row = self._db.execute("SELECT data FROM events WHERE id=?", (eid,)).fetchone()
            if not row:
                return None
            if status is not None and status not in STATUSES:
                raise ValueError(f"status must be one of {', '.join(STATUSES)}")
            changed = self._modify([row], apply)
        self.on_updated(changed[0])
        return changed[0]

    def stats(self, range_s: float = 86400, visible: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any]:
        cutoff = iso(time.time() - range_s)
        if visible is None:
            def grouped(expr: str) -> dict[str, int]:
                with self._lock:
                    return dict(self._db.execute(f"SELECT {expr}, COUNT(*) FROM events WHERE ts >= ? GROUP BY 1", (cutoff,)).fetchall())
            sev, st, alg, cam, hours = (grouped(c) for c in ("severity", "status", "algorithm_id", "camera_id", "substr(ts,1,13)"))
            return {"range_s": range_s, "total": sum(sev.values()), "by_severity": sev, "by_status": st, "by_algorithm": alg,
                    "by_camera": cam, "per_hour": dict(sorted(hours.items()))}
        recent = list(self._scan({"since": cutoff}, visible, newest_first=False))
        hrs = Counter(e["ts"][:13] for e in recent)
        return {"range_s": range_s, "total": len(recent), "by_severity": dict(Counter(e["severity"] for e in recent)),
                "by_status": dict(Counter(e["status"] for e in recent)), "by_algorithm": dict(Counter(e["algorithm_id"] for e in recent)),
                "by_camera": dict(Counter(e["camera_id"] for e in recent)), "per_hour": dict(sorted(hrs.items()))}

    def export_csv(self, visible: Callable[[dict[str, Any]], bool] | None = None, **filters: Any) -> str:
        """Plain CSV (newest first) of the matching events; the date-range / ZIP export with more columns: app/event_export.py."""
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(CSV_COLUMNS)
        for e in self._scan(self._filters(**filters), visible, newest_first=True):
            writer.writerow([csv_cell(e.get(c)) for c in CSV_COLUMNS])
        return out.getvalue()

    def set_clip(self, eid: str, status: str, url: str | None, reason: str | None, clip: dict[str, Any] | None = None,
                 track_path: list[Any] | None = None, announce: bool = True) -> dict[str, Any] | None:
        """Evidence clip result → event (clip_status pending → ready | failed | expired) + event_updated."""
        def apply(e: dict[str, Any]) -> bool:
            e["clip_status"], e["clip_url"], e["clip_reason"] = status, url, reason
            if clip is not None:
                e["payload"]["clip"] = clip
            if track_path:
                e["payload"]["track_path"] = track_path
            e["updated_at"] = iso(time.time())
            return True
        with self._lock:
            row = self._db.execute("SELECT data FROM events WHERE id=?", (eid,)).fetchone()
            changed = self._modify([row], apply) if row else []
        if not changed:
            return None
        if announce:
            self.on_updated(changed[0])
        return changed[0]

    def remove_older_than(self, cutoff_ts: float, clip_dir: Path | None = None, batch: int = 1000) -> int:
        """Retention: delete events (and their snapshot / clip files) older than cutoff_ts, `batch` rows per transaction."""
        cutoff, removed = iso(cutoff_ts), 0
        while True:
            with self._lock:
                rows = self._db.execute("SELECT seq, id FROM events WHERE ts < ? ORDER BY ts LIMIT ?", (cutoff, batch)).fetchall()
                if not rows:
                    break
                self._db.execute(f"DELETE FROM events WHERE seq IN ({','.join('?' * len(rows))})", [s for s, _ in rows])
            for _, eid in rows:                                 # file unlinks outside the lock: inference threads keep creating events
                for p in (self.snap_dir / f"{eid}.jpg", (clip_dir / f"{eid}.mp4") if clip_dir else None):
                    if p:
                        try:
                            p.unlink()
                        except OSError:
                            pass
            removed += len(rows)
        if removed:
            with self._lock:
                try:
                    self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
        return removed

    def snapshot_path(self, eid: str) -> Path | None:
        p = self.snap_dir / f"{eid}.jpg"
        with self._lock:
            known = self._db.execute("SELECT 1 FROM events WHERE id=?", (eid,)).fetchone()
        return p if known and p.is_file() else None
