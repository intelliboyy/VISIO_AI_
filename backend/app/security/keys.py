"""Secret material. One master secret → separate keys per purpose (HMAC-SHA256 derivation).

The master secret is `VMS_SECRET_KEY` (any string ≥ 32 characters, e.g. from a secret manager) or, when unset, 32 random
bytes generated once into `<data>/secret.key` (owner-only). Changing it signs everyone out and makes stored camera
passwords unreadable (re-enter them), so back the file up together with the data folder.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
from pathlib import Path

_lock = threading.Lock()
_cache: dict[str, bytes] = {}


def _data_dir() -> Path:
    from .. import settings_store
    return Path(os.environ.get("VMS_DATA_DIR") or settings_store.DATA_DIR)


def master_secret() -> bytes:
    env = os.environ.get("VMS_SECRET_KEY", "")
    if env:
        if len(env) < 32:
            raise RuntimeError("VMS_SECRET_KEY must be at least 32 characters")
        return env.encode()
    path = _data_dir() / "secret.key"
    with _lock:
        cached = _cache.get(str(path))
        if cached:
            return cached
        if path.is_file():
            key = base64.urlsafe_b64decode(path.read_text().strip())
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            key = secrets.token_bytes(32)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(base64.urlsafe_b64encode(key).decode())
            os.chmod(tmp, 0o600)
            tmp.replace(path)
        _cache[str(path)] = key
        return key


def derive(purpose: str) -> bytes:
    return hmac.new(master_secret(), f"visio-it-vms/{purpose}".encode(), hashlib.sha256).digest()


def reset_cache() -> None:
    """Tests: forget the cached master secret (a new data dir gets its own)."""
    _cache.clear()
