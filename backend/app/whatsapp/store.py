"""SQLite state for WhatsApp camera alerts (default `data/whatsapp_alerts.db`, WAL).

Consent and opt-outs, dedupe/cooldown claims, the per-contact send log behind the hourly/daily caps, alerts held back for a
digest, the delivery result per (event_id, phone) and a small job queue (template fallback after an asynchronous 131047,
opt-out confirmations). Every check-and-claim runs in one IMMEDIATE transaction, so two threads can never both pass the
same dedupe, cooldown or cap check.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

ConsentState = Literal["ok", "no_consent", "opted_out"]
HOUR_S, DAY_S = 3600, 86400
RETENTION_S = 30 * DAY_S

_SCHEMA = """
CREATE TABLE IF NOT EXISTS consent (
  phone TEXT PRIMARY KEY, consent_at TEXT, source TEXT, opted_out_at TEXT, opt_out_source TEXT);
CREATE TABLE IF NOT EXISTS contacts (phone TEXT PRIMARY KEY, contact_id TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS claims (key TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sends (id INTEGER PRIMARY KEY, phone TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sends_phone_at ON sends(phone, at);
CREATE TABLE IF NOT EXISTS alerts (
  event_id TEXT NOT NULL, phone TEXT NOT NULL, camera_id TEXT NOT NULL, event_type TEXT NOT NULL,
  route TEXT, status TEXT NOT NULL, message_id TEXT, meta_error_code INTEGER, error TEXT,
  payload TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (event_id, phone));
CREATE INDEX IF NOT EXISTS alerts_message ON alerts(message_id);
CREATE TABLE IF NOT EXISTS digest (
  id INTEGER PRIMARY KEY, phone TEXT NOT NULL, event_id TEXT NOT NULL, line TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, phone TEXT NOT NULL, ref TEXT NOT NULL, due_at REAL NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, done_at REAL, UNIQUE (kind, phone, ref));
"""


def utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AlertStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _one(self, sql: str, args: Sequence[Any]) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, args).fetchone()

    # ------------------------------------------------------------------ consent
    def record_consent(self, phone: str, source: str, at: float, *, clears_opt_out: bool = False) -> None:
        """Store opt-in (consent_at, source). Only an opt-in by the person themselves (clears_opt_out=True, e.g. a START
        reply) lifts an earlier STOP; an admin import never overrides it."""
        if not source or not source.strip():
            raise ValueError("consent source is required")
        sql = ("INSERT INTO consent(phone, consent_at, source) VALUES (?,?,?) ON CONFLICT(phone) DO UPDATE SET "
               "consent_at=excluded.consent_at, source=excluded.source")
        if clears_opt_out:
            sql += ", opted_out_at=NULL, opt_out_source=NULL"
        with self._tx() as db:
            db.execute(sql, (phone, utc_iso(at), source.strip()[:200]))

    def opt_out(self, phone: str, source: str, at: float) -> bool:
        """True when this call opted the number out, False when it already was. Works for unknown numbers too."""
        with self._tx() as db:
            row = db.execute("SELECT opted_out_at FROM consent WHERE phone=?", (phone,)).fetchone()
            if row is not None and row["opted_out_at"]:
                return False
            db.execute("INSERT INTO consent(phone, opted_out_at, opt_out_source) VALUES (?,?,?) ON CONFLICT(phone) "
                       "DO UPDATE SET opted_out_at=excluded.opted_out_at, opt_out_source=excluded.opt_out_source",
                       (phone, utc_iso(at), source[:200]))
            return True

    def consent_state(self, phone: str) -> ConsentState:
        row = self._one("SELECT consent_at, opted_out_at FROM consent WHERE phone=?", (phone,))
        if row is not None and row["opted_out_at"]:
            return "opted_out"
        return "ok" if row is not None and row["consent_at"] else "no_consent"

    # ------------------------------------------------------------------ contacts
    def cached_contact(self, phone: str, newer_than: float) -> str | None:
        row = self._one("SELECT contact_id FROM contacts WHERE phone=? AND updated_at>?", (phone, newer_than))
        return row["contact_id"] if row else None

    def cache_contact(self, phone: str, contact_id: str, now: float) -> None:
        with self._tx() as db:
            db.execute("INSERT INTO contacts(phone, contact_id, updated_at) VALUES (?,?,?) ON CONFLICT(phone) DO UPDATE "
                       "SET contact_id=excluded.contact_id, updated_at=excluded.updated_at", (phone, contact_id, now))

    def forget_contact(self, phone: str) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM contacts WHERE phone=?", (phone,))

    # ------------------------------------------------------------------ dedupe / cooldown
    def claim(self, key: str, now: float, window_s: float) -> bool:
        """False when `key` was claimed less than window_s ago; otherwise claims it (now) and returns True."""
        with self._tx() as db:
            row = db.execute("SELECT at FROM claims WHERE key=?", (key,)).fetchone()
            if row is not None and row["at"] > now - window_s:
                return False
            db.execute("INSERT INTO claims(key, at) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET at=excluded.at", (key, now))
            return True

    # ------------------------------------------------------------------ per-contact caps
    def reserve_send(self, phone: str, now: float, per_hour: int, per_day: int) -> int | None:
        """A send slot id, or None when the contact reached its hourly or daily cap (rolling windows)."""
        with self._tx() as db:
            hour, day = db.execute("SELECT COALESCE(SUM(at > ?), 0), COUNT(*) FROM sends WHERE phone=? AND at > ?",
                                   (now - HOUR_S, phone, now - DAY_S)).fetchone()
            if hour >= per_hour or day >= per_day:
                return None
            return db.execute("INSERT INTO sends(phone, at) VALUES (?,?)", (phone, now)).lastrowid

    def release_send(self, slot_id: int) -> None:
        """A send that never reached WhatsApp does not count against the cap."""
        with self._tx() as db:
            db.execute("DELETE FROM sends WHERE id=?", (slot_id,))

    # ------------------------------------------------------------------ delivery results
    @staticmethod
    def _alert(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        alert = dict(row)
        alert["payload"] = json.loads(alert["payload"])
        return alert

    def get_alert(self, event_id: str, phone: str) -> dict[str, Any] | None:
        return self._alert(self._one("SELECT * FROM alerts WHERE event_id=? AND phone=?", (event_id, phone)))

    def list_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        """Most recent delivery results first (without the stored payload)."""
        with self._lock:
            return [dict(r) for r in self._db.execute(
                "SELECT event_id, phone, camera_id, event_type, route, status, message_id, meta_error_code, error, "
                "created_at, updated_at FROM alerts ORDER BY updated_at DESC LIMIT ?", (limit,))]

    def alert_by_message_id(self, message_id: str) -> dict[str, Any] | None:
        if not message_id:
            return None
        return self._alert(self._one("SELECT * FROM alerts WHERE message_id=? ORDER BY updated_at DESC", (message_id,)))

    def begin_alert(self, event_id: str, phone: str, camera_id: str, event_type: str, payload: Mapping[str, Any],
                    now: float) -> None:
        with self._tx() as db:
            db.execute("INSERT INTO alerts(event_id, phone, camera_id, event_type, status, payload, created_at, updated_at) "
                       "VALUES (?,?,?,?, 'pending', ?, ?, ?) ON CONFLICT(event_id, phone) DO UPDATE SET status='pending', "
                       "payload=excluded.payload, error=NULL, meta_error_code=NULL, updated_at=excluded.updated_at",
                       (event_id, phone, camera_id, event_type, json.dumps(payload), now, now))

    def finish_alert(self, event_id: str, phone: str, *, status: str, now: float, route: str | None = None,
                     message_id: str | None = None, meta_error_code: int | None = None, error: str | None = None) -> None:
        with self._tx() as db:
            db.execute("UPDATE alerts SET status=?, route=COALESCE(?, route), message_id=COALESCE(?, message_id), "
                       "meta_error_code=?, error=?, updated_at=? WHERE event_id=? AND phone=?",
                       (status, route, message_id, meta_error_code, error, now, event_id, phone))

    # ------------------------------------------------------------------ digest
    def add_digest(self, phone: str, event_id: str, line: str, now: float) -> None:
        with self._tx() as db:
            db.execute("INSERT INTO digest(phone, event_id, line, at) VALUES (?,?,?,?)", (phone, event_id, line, now))

    def digest_phones(self) -> list[str]:
        with self._lock:
            return [r["phone"] for r in self._db.execute("SELECT DISTINCT phone FROM digest ORDER BY phone")]

    def digest_rows(self, phone: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute("SELECT * FROM digest WHERE phone=? ORDER BY at, id", (phone,))]

    def delete_digest(self, ids: Sequence[int]) -> None:
        if ids:
            with self._tx() as db:
                db.executemany("DELETE FROM digest WHERE id=?", [(i,) for i in ids])

    # ------------------------------------------------------------------ jobs
    def enqueue_job(self, kind: str, phone: str, ref: str, due_at: float) -> bool:
        with self._tx() as db:
            cur = db.execute("INSERT OR IGNORE INTO jobs(kind, phone, ref, due_at) VALUES (?,?,?,?)", (kind, phone, ref, due_at))
            return cur.rowcount == 1

    def due_jobs(self, now: float, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(
                "SELECT * FROM jobs WHERE done_at IS NULL AND due_at<=? ORDER BY due_at, id LIMIT ?", (now, limit))]

    def finish_job(self, job_id: int, now: float) -> None:
        with self._tx() as db:
            db.execute("UPDATE jobs SET done_at=? WHERE id=?", (now, job_id))

    def defer_job(self, job_id: int, due_at: float) -> None:
        with self._tx() as db:
            db.execute("UPDATE jobs SET due_at=?, attempts=attempts+1 WHERE id=?", (due_at, job_id))

    # ------------------------------------------------------------------ housekeeping
    def purge(self, now: float) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM claims WHERE at<?", (now - DAY_S,))
            db.execute("DELETE FROM sends WHERE at<?", (now - DAY_S,))
            db.execute("DELETE FROM jobs WHERE done_at IS NOT NULL AND done_at<?", (now - RETENTION_S,))
            db.execute("DELETE FROM alerts WHERE updated_at<?", (now - RETENTION_S,))
            db.execute("DELETE FROM contacts WHERE updated_at<?", (now - RETENTION_S,))
