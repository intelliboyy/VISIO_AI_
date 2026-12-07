"""Departments (JSON file `<data>/departments.json`, owner-only): who receives which events.

Each: {id (stable slug), name (1-40 chars, unique case-insensitive), event_types, severity_floor | null, created_at,
emails (0-20 lowercase, de-duplicated), email_enabled (default false)}; files from before the e-mail fields load fine.
Seeded on first load only (file absent); the seeds are ordinary, editable and deletable departments."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from .mailaddr import clean_email_list
from .routing import EVENT_TYPE_IDS, SEVERITIES

log = logging.getLogger("departments")
MAX_EMAILS = 20


def _with_defaults(d: dict[str, Any]) -> dict[str, Any]:
    emails = d.get("emails")
    return {**d, "emails": [e for e in emails if isinstance(e, str)] if isinstance(emails, list) else [],
            "email_enabled": d.get("email_enabled") is True}

SEEDS = [
    ("Plant head", ["restricted_zone_intrusion", "people_away", "post_unattended", "fire_detected", "smoke_detected",
                    "proximity_danger", "ppe_missing"], "high"),
    ("Maintenance head", ["fire_detected", "smoke_detected", "proximity_danger", "animal_detected"], None),
    ("Safety manager", ["ppe_missing", "sleeping", "posture_suspect_sleeping", "inactivity_detected"], None),
]


class DepartmentError(Exception):
    def __init__(self, status: int, code: str, message: str, field_name: str | None = None, **details: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.field, self.details = status, code, message, field_name, details


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "dept"


def _copy(d: dict[str, Any]) -> dict[str, Any]:
    """A copy callers may mutate freely (list values are copied too)."""
    return {k: list(v) if isinstance(v, list) else v for k, v in d.items()}


class DepartmentStore:
    def __init__(self, path: Path | None = None) -> None:
        from .. import settings_store
        self.path = path or Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR) / "departments.json"
        self._lock = threading.RLock()
        self.items: list[dict[str, Any]] = []
        self._readonly = False          # an unreadable file was moved aside: never overwrite what we could not parse
        self.load()

    def _move_aside(self) -> None:
        base = self.path.with_name(self.path.name + ".corrupt")
        target = base if not base.exists() else base.with_name(f"{base.name}.{int(time.time())}")
        n = 0
        while target.exists():
            n += 1
            target = base.with_name(f"{base.name}.{int(time.time())}.{n}")
        try:
            self.path.replace(target)
            log.error("departments.json is unreadable; kept as %s and starting with no departments", target)
        except OSError:
            self._readonly = True
            log.exception("departments.json is unreadable and could not be moved aside; not saving over it")

    def load(self) -> None:
        try:
            rows = json.loads(self.path.read_text())
            if not isinstance(rows, list):
                raise ValueError("departments.json must hold a list")
            self.items = [_with_defaults(r) for r in rows if isinstance(r, dict) and r.get("id")]
        except FileNotFoundError:
            self.items = []
            now = time.time()
            for name, types, floor in SEEDS:
                self.items.append({"id": _slug(name), "name": name, "event_types": types, "severity_floor": floor, "created_at": now,
                                   "emails": [], "email_enabled": False})
            self.save()
        except (OSError, ValueError, TypeError, AttributeError):
            self.items = []
            self._move_aside()

    def save(self) -> None:
        if self._readonly:
            raise OSError(f"{self.path} could not be read and was not moved aside; refusing to overwrite it")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    # ---------- queries
    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [_copy(d) for d in self.items]

    def by_id(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {d["id"]: _copy(d) for d in self.items}

    def get(self, dept_id: str) -> dict[str, Any] | None:
        return self.by_id().get(dept_id)

    # ---------- validation
    def _name(self, name: Any, ignore: str | None = None) -> str:
        clean = " ".join(str(name).split())
        if not 1 <= len(clean) <= 40:
            raise DepartmentError(422, "VALIDATION_ERROR", "name must be 1-40 characters", "name")
        if any(d["name"].lower() == clean.lower() and d["id"] != ignore for d in self.items):
            raise DepartmentError(409, "DEPARTMENT_NAME_TAKEN", f"a department named {clean} already exists", "name")
        return clean

    @staticmethod
    def _types(types: Any) -> list[str]:
        if not isinstance(types, list) or not all(isinstance(t, str) for t in types):
            raise DepartmentError(422, "VALIDATION_ERROR", "event_types must be a list of event type ids", "event_types")
        unknown = sorted(set(types) - EVENT_TYPE_IDS)
        if unknown:
            raise DepartmentError(422, "VALIDATION_ERROR", f"unknown event types: {', '.join(unknown)}", "event_types")
        return list(dict.fromkeys(types))

    @staticmethod
    def _floor(floor: Any) -> str | None:
        if floor is not None and floor not in SEVERITIES:
            raise DepartmentError(422, "VALIDATION_ERROR", f"severity_floor must be null or one of {', '.join(SEVERITIES)}", "severity_floor")
        return floor

    @staticmethod
    def _emails(emails: Any) -> list[str]:
        try:
            return clean_email_list(emails, MAX_EMAILS)
        except ValueError as exc:
            raise DepartmentError(422, "VALIDATION_ERROR", f"emails: {exc}", "emails") from None

    @staticmethod
    def _enabled(value: Any) -> bool:
        if not isinstance(value, bool):
            raise DepartmentError(422, "VALIDATION_ERROR", "email_enabled must be true or false", "email_enabled")
        return value

    # ---------- changes
    def create(self, name: str, event_types: list[str], severity_floor: str | None = None,
               emails: list[str] | None = None, email_enabled: bool = False) -> dict[str, Any]:
        with self._lock:
            clean = self._name(name)
            types, floor = self._types(event_types), self._floor(severity_floor)
            addresses, enabled = self._emails(emails or []), self._enabled(email_enabled)
            base, dept_id, n = _slug(clean), _slug(clean), 2
            while any(d["id"] == dept_id for d in self.items):
                dept_id, n = f"{base}-{n}", n + 1
            dept = {"id": dept_id, "name": clean, "event_types": types, "severity_floor": floor, "created_at": time.time(),
                    "emails": addresses, "email_enabled": enabled}
            self.items.append(dept)
            self.save()
            return _copy(dept)

    def update(self, dept_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """`changes` holds only the fields to change (name, event_types, severity_floor, emails, email_enabled)."""
        with self._lock:
            dept = self.by_id().get(dept_id)          # a copy: the stored dict is only replaced after validation
            if not dept:
                raise DepartmentError(404, "NOT_FOUND", f"department {dept_id} not found")
            new = _copy(dept)
            if "name" in changes:
                new["name"] = self._name(changes["name"], ignore=dept_id)
            if "event_types" in changes:
                new["event_types"] = self._types(changes["event_types"])
            if "severity_floor" in changes:
                new["severity_floor"] = self._floor(changes["severity_floor"])
            if "emails" in changes:
                new["emails"] = self._emails(changes["emails"])
            if "email_enabled" in changes:
                new["email_enabled"] = self._enabled(changes["email_enabled"])
            old_items = self.items
            self.items = [new if d["id"] == dept_id else d for d in old_items]
            try:
                self.save()
            except BaseException:
                self.items = old_items
                raise
            return _copy(new)

    def delete(self, dept_id: str, users_assigned: int = 0) -> None:
        with self._lock:
            if not self.by_id().get(dept_id):
                raise DepartmentError(404, "NOT_FOUND", f"department {dept_id} not found")
            if users_assigned:
                raise DepartmentError(409, "DEPARTMENT_IN_USE", f"{users_assigned} user(s) still belong to this department",
                                      users=users_assigned)
            self.items = [d for d in self.items if d["id"] != dept_id]
            self.save()
