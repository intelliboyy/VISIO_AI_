"""Users and roles (JSON file `<data>/users.json`, owner-only). Roles: viewer < operator < admin.

viewer: monitor only (cameras, wall, events, analytics read); operator: + run analysis sessions and acknowledge events;
admin: everything (cameras, users, settings). The last enabled admin can never be removed, demoted or disabled."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .passwords import hash_password, password_problem, verify_password

ROLES = ("viewer", "operator", "admin")
RANK = {r: i for i, r in enumerate(ROLES)}
USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{1,31}$")


_UNSET: Any = object()


class UserError(Exception):
    def __init__(self, status: int, code: str, message: str, field_name: str | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.field = status, code, message, field_name


@dataclass
class User:
    username: str
    name: str
    role: str
    password_hash: str
    enabled: bool = True
    token_version: int = 1                 # bump → every refresh/access token of this user stops working
    created_at: float = field(default_factory=time.time)
    last_login_at: float | None = None
    department: str | None = None          # department id (security/departments.py); decides which events a non-admin sees

    def public(self) -> dict[str, Any]:
        return {"username": self.username, "name": self.name, "role": self.role, "enabled": self.enabled,
                "created_at": self.created_at, "last_login_at": self.last_login_at, "department": self.department}


class UserStore:
    def __init__(self, path: Path | None = None) -> None:
        from .. import settings_store
        self.path = path or Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR) / "users.json"
        self._lock = threading.RLock()
        self.users: dict[str, User] = {}
        self.load()

    def load(self) -> None:
        try:
            rows = json.loads(self.path.read_text())
        except (OSError, ValueError):
            rows = []
        fields = set(User.__dataclass_fields__)
        self.users = {r["username"].lower(): User(**{k: v for k, v in r.items() if k in fields}) for r in rows}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(u) for u in self.users.values()], indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    # ---------- queries
    def needs_setup(self) -> bool:
        return not any(u.enabled and u.role == "admin" for u in self.users.values())

    def get(self, username: str) -> User | None:
        return self.users.get(username.lower())

    def authenticate(self, username: str, password: str) -> User | None:
        user = self.get(username)
        if not user:
            verify_password(password, _DUMMY_HASH)          # same cost as a real check: no username probing by timing
            return None
        if not user.enabled or not verify_password(password, user.password_hash):
            return None
        return user

    def _admins(self) -> list[User]:
        return [u for u in self.users.values() if u.enabled and u.role == "admin"]

    # ---------- changes
    def create(self, username: str, name: str, role: str, password: str, department: str | None = None) -> User:
        username = username.strip()
        if not USERNAME_RE.match(username):
            raise UserError(422, "VALIDATION_ERROR", "2–32 letters, digits, '.', '_' or '-'", "username")
        if role not in ROLES:
            raise UserError(422, "VALIDATION_ERROR", f"role must be one of {', '.join(ROLES)}", "role")
        if problem := password_problem(password, username):
            raise UserError(422, "VALIDATION_ERROR", f"password: {problem}", "password")
        name = " ".join(name.split())[:60] or username
        with self._lock:
            if self.get(username):
                raise UserError(409, "USERNAME_TAKEN", f"user {username} already exists", "username")
            user = User(username=username, name=name, role=role, password_hash=hash_password(password), department=department)
            self.users[username.lower()] = user
            self.save()
            return user

    def update(self, username: str, *, name: str | None = None, role: str | None = None, enabled: bool | None = None,
               password: str | None = None, department: str | None = _UNSET) -> User:
        with self._lock:
            user = self.get(username)
            if not user:
                raise UserError(404, "NOT_FOUND", f"user {username} not found")
            if role is not None and role not in ROLES:
                raise UserError(422, "VALIDATION_ERROR", f"role must be one of {', '.join(ROLES)}", "role")
            losing_admin = user.role == "admin" and user.enabled and ((role is not None and role != "admin") or enabled is False)
            if losing_admin and len(self._admins()) <= 1:
                raise UserError(409, "LAST_ADMIN", "the last administrator cannot be demoted or disabled")
            if password is not None:
                if problem := password_problem(password, user.username):
                    raise UserError(422, "VALIDATION_ERROR", f"password: {problem}", "password")
                user.password_hash = hash_password(password)
            if name is not None:
                user.name = " ".join(name.split())[:60] or user.username
            revoke = password is not None or (role is not None and role != user.role) or enabled is False
            if role is not None:
                user.role = role
            if enabled is not None:
                user.enabled = enabled
            if department is not _UNSET:
                user.department = department               # no token revocation: visibility is evaluated per request
            if revoke:
                user.token_version += 1                      # signed-in sessions of this user end
            self.save()
            return user

    def delete(self, username: str) -> None:
        with self._lock:
            user = self.get(username)
            if not user:
                raise UserError(404, "NOT_FOUND", f"user {username} not found")
            if user.role == "admin" and user.enabled and len(self._admins()) <= 1:
                raise UserError(409, "LAST_ADMIN", "the last administrator cannot be deleted")
            del self.users[username.lower()]
            self.save()

    def count_in_department(self, dept_id: str) -> int:
        return sum(1 for u in self.users.values() if u.department == dept_id)

    def revoke(self, username: str) -> None:
        with self._lock:
            if user := self.get(username):
                user.token_version += 1
                self.save()

    def touch_login(self, user: User) -> None:
        with self._lock:
            user.last_login_at = time.time()
            self.save()


_DUMMY_HASH = hash_password("not-a-real-password-for-timing", iterations=600_000)
