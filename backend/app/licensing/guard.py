"""The licence guard: one object per backend process that knows whether this copy may run.

States (demo edition): `unactivated` (no key yet) → `active` (counting down) → `locked` (final, never cleared).
The standard edition has `enabled == False`: always allowed, no state is read or written.

It is consulted in three independent places: at start-up (desktop.py), on every request / WebSocket / webhook
(security/access.py, via `check()`, which also locks lazily at expiry), and by a watchdog thread that re-reads every stored
copy, locks at expiry and runs the lock hooks (stop analytics, MediaMTX, ...).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .state import Store, default_stores, load_merged, machine_hash, machine_id, save_all
from .verify import LicenseError, parse_key

log = logging.getLogger("visio.license")
ROLLBACK_TOLERANCE_S = 300          # the clock may jump back this far (NTP corrections) before it counts as tampering
PERSIST_EVERY_S = 30                # `last_seen` is written at most this often
DEFAULT_TICK_S = 10.0


def _edition_settings() -> tuple[str, str]:
    from .. import _edition
    from .pubkey import PUBLIC_KEY_B64
    edition = "demo" if (_edition.EDITION == "demo" or os.environ.get("VMS_EDITION") == "demo") else "standard"   # env can only tighten
    return edition, PUBLIC_KEY_B64


class LicenseGuard:
    def __init__(self, edition: str, public_key_b64: str, stores: list[Store], clock: Callable[[], float] = time.time,
                 mid: str | None = None) -> None:
        self.edition, self.public_key, self.stores, self.clock = edition, public_key_b64, stores, clock
        self.mid = mid or machine_id()
        self.enabled = edition == "demo"
        self._lock = threading.RLock()
        self._record: dict[str, Any] | None = None
        self._seen = 0.0                     # highest clock value seen in this process
        self._last_persist = 0.0
        self._hooks: list[Callable[[], None]] = []
        self._hooks_done = False
        self._start_hooks: list[Callable[[], None]] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        if self.enabled:
            self._reload()

    # ------------------------------------------------------------------ construction
    @classmethod
    def create(cls, data_dir: Path) -> "LicenseGuard":
        edition, pub = _edition_settings()
        return cls(edition, pub, default_stores(edition, data_dir) if edition == "demo" else [])

    # ------------------------------------------------------------------ state
    def _reload(self) -> None:
        rec, tampered = load_merged(self.stores, self.mid)
        if rec is None and self._record is not None:       # every copy deleted while running: memory still knows
            save_all(self.stores, self._record, self.mid)
            return
        if rec and tampered and not rec.get("locked_at"):
            rec["locked_at"] = self.clock()
        self._record = rec
        if rec and rec.get("locked"):
            save_all(self.stores, rec, self.mid)           # make every copy say locked (restores deleted ones too)
        elif rec:
            missing = any(s.read() is None for s in self.stores)
            if missing:
                save_all(self.stores, rec, self.mid)

    @property
    def is_locked(self) -> bool:
        return self.enabled and bool(self._record and self._record.get("locked"))

    def _lock_now(self, reason: str) -> None:
        with self._lock:
            rec = dict(self._record or {"kids": []})
            if rec.get("locked"):
                return
            rec.update(locked=True, locked_at=self.clock(), reason=reason, machine=machine_hash(self.mid))
            self._record = rec
            save_all(self.stores, rec, self.mid)
            log.warning("licence locked (%s)", reason)

    def check(self) -> str:
        """Cheap, called on every request: applies expiry and clock rollback, returns the state."""
        if not self.enabled:
            return "standard"
        with self._lock:
            rec = self._record
            if rec and not rec.get("locked"):
                now = self.clock()
                if now < max(self._seen, rec.get("last_seen") or 0) - ROLLBACK_TOLERANCE_S:
                    self._lock_now("clock")
                elif now >= (rec.get("expires_at") or 0):
                    self._lock_now("expired")
                else:
                    self._seen = max(self._seen, now)
        return self.state

    @property
    def state(self) -> str:
        if not self.enabled:
            return "standard"
        rec = self._record
        if rec is None:
            return "unactivated"
        return "locked" if rec.get("locked") else "active"

    def status(self) -> dict[str, Any]:
        st = self.check()
        rec = self._record or {}
        left = max(0, int((rec.get("expires_at") or 0) - self.clock())) if st == "active" else 0
        return {"enabled": self.enabled, "edition": self.edition, "state": st, "site": rec.get("site") or None,
                "expires_at": rec.get("expires_at") if st == "active" else None, "seconds_left": left,
                "reason": rec.get("reason") if st == "locked" else None}

    # ------------------------------------------------------------------ activation
    def activate(self, token: str) -> dict[str, Any]:
        if not self.enabled:
            raise LicenseError("NOT_REQUIRED", "This edition does not need a licence key.")
        with self._lock:
            self._reload()
            st = self.check()
            if st == "locked":
                raise LicenseError("LOCKED", "This copy is permanently locked and cannot be activated again.")
            if st == "active":
                raise LicenseError("ALREADY_ACTIVE", "A licence key is already active on this PC.")
            now = self.clock()
            key = parse_key(token, self.public_key, self.edition, now)
            rec = {"kid": key.kid, "site": key.site, "machine": machine_hash(self.mid), "activated_at": now,
                   "expires_at": min(now + key.duration_s, key.valid_until), "last_seen": now, "locked": False,
                   "locked_at": None, "reason": None, "kids": [key.kid]}
            self._record, self._seen = rec, now
            save_all(self.stores, rec, self.mid)
            log.info("licence activated for %s, valid until %s", key.site, rec["expires_at"])
        for fn in self._start_hooks:
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("licence start hook failed")
        return self.status()

    # ------------------------------------------------------------------ hooks and watchdog
    def add_lock_hook(self, fn: Callable[[], None]) -> None:
        """Run once, in the watchdog thread, when the copy becomes locked (also at start-up if it already is)."""
        self._hooks.append(fn)

    def add_start_hook(self, fn: Callable[[], None]) -> None:
        """Run when a key is accepted (starts what was held back while there was no licence)."""
        self._start_hooks.append(fn)

    def _run_hooks(self) -> None:
        if self._hooks_done:
            return
        self._hooks_done = True
        for fn in self._hooks:
            try:
                fn()
            except Exception:  # noqa: BLE001 — a failing hook must not stop the others
                log.exception("licence lock hook failed")

    def tick(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._reload()                                     # sees edited / deleted copies
            self.check()
            rec = self._record
            now = self.clock()
            if rec and not rec.get("locked") and now - self._last_persist >= PERSIST_EVERY_S:
                rec["last_seen"] = max(rec.get("last_seen") or 0, now)
                save_all(self.stores, rec, self.mid)
                self._last_persist = now
        if self.is_locked:
            self._run_hooks()

    def start(self, interval_s: float | None = None) -> None:
        if not self.enabled or self._thread:
            return
        every = interval_s or DEFAULT_TICK_S                # deliberately not configurable from outside

        def loop() -> None:
            while not self._stop.wait(every):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001
                    log.exception("licence watchdog tick failed")

        self._thread = threading.Thread(target=loop, name="licence-watchdog", daemon=True)
        self._thread.start()
        if self.is_locked:
            self._run_hooks()

    def stop(self) -> None:
        self._stop.set()


_shared: LicenseGuard | None = None
_shared_lock = threading.Lock()


def get_guard(data_dir: Path | None = None) -> LicenseGuard:
    """The process-wide guard (desktop.py and app.main share it)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            if data_dir is None:
                from ..settings_store import DATA_DIR
                data_dir = DATA_DIR
            _shared = LicenseGuard.create(data_dir)
        return _shared
