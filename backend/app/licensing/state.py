"""Trial state, kept in several places so that deleting one folder (or reinstalling) cannot restart the clock.

Record: {kid, machine, activated_at, expires_at, last_seen, locked, locked_at, reason, kids}
Every copy is HMAC-signed with a key derived from this PC's machine id, so a copy edited by hand, or copied from another
PC, fails its signature. Merge rules (strict, in favour of the vendor):
* any copy says locked → locked, and locked is never cleared;
* a copy that exists but fails its signature → tamper → locked;
* otherwise earliest activation, latest `last_seen`;
* missing copies are rewritten from the others; all copies missing → not activated yet.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
from pathlib import Path
from typing import Any, Protocol

_SALT = b"visio-it-vms/licence/state/v1"
FIELDS = ("kid", "machine", "activated_at", "expires_at", "last_seen", "locked", "locked_at", "reason", "kids")


def machine_id() -> str:
    """Stable id of this PC: Windows MachineGuid, /etc/machine-id on Linux, VMS_MACHINE_ID to override (tests)."""
    forced = os.environ.get("VMS_MACHINE_ID")
    if forced:
        return forced
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                return str(winreg.QueryValueEx(k, "MachineGuid")[0])
        except OSError:
            pass
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            return Path(p).read_text().strip()
        except OSError:
            continue
    import socket
    return socket.gethostname()


def machine_hash(mid: str | None = None) -> str:
    return hashlib.sha256(_SALT + b"|machine|" + (mid or machine_id()).encode()).hexdigest()[:32]


def _mac_key(mid: str | None = None) -> bytes:
    return hashlib.sha256(_SALT + b"|mac|" + (mid or machine_id()).encode()).digest()


def seal(record: dict[str, Any], mid: str | None = None) -> str:
    body = json.dumps({k: record.get(k) for k in FIELDS}, sort_keys=True, separators=(",", ":"))
    sig = hmac.new(_mac_key(mid), body.encode(), hashlib.sha256).hexdigest()
    return json.dumps({"r": body, "s": sig})


def unseal(text: str, mid: str | None = None) -> dict[str, Any] | None:
    """The record, or None when the text is not a validly signed record for this PC."""
    try:
        outer = json.loads(text)
        body, sig = outer["r"], outer["s"]
        good = hmac.new(_mac_key(mid), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, good):
            return None
        rec = json.loads(body)
        return rec if isinstance(rec, dict) else None
    except Exception:  # noqa: BLE001 — anything unreadable is "not valid"
        return None


class Store(Protocol):
    name: str

    def read(self) -> str | None: ...        # None = nothing stored there
    def write(self, text: str) -> None: ...


class FileStore:
    def __init__(self, path: Path, name: str = "file") -> None:
        self.path, self.name = Path(path), name

    def read(self) -> str | None:
        try:
            return self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            return "<unreadable>"                 # exists but unreadable → counts as tamper

    def write(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)


class RegistryStore:
    """HKCU\\<key> value `<value>` (Windows only; elsewhere it silently holds nothing)."""

    name = "registry"

    def __init__(self, key: str, value: str) -> None:
        self.key, self.value = key, value

    def read(self) -> str | None:
        if sys.platform != "win32":
            return None
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_READ) as k:
                return str(winreg.QueryValueEx(k, self.value)[0])
        except FileNotFoundError:
            return None
        except OSError:
            return "<unreadable>"

    def write(self, text: str) -> None:
        if sys.platform != "win32":
            return
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, self.value, 0, winreg.REG_SZ, text)


def default_stores(edition: str, data_dir: Path) -> list[Store]:
    """Three independent places: registry, ProgramData, the app data folder. Uninstalling the app removes none of the first two."""
    stores: list[Store] = [RegistryStore(r"Software\VisioIT Solutions\Telemetry-Cache", f"lc_{edition}")]
    if sys.platform == "win32":
        pd = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        stores.append(FileStore(pd / "VisioIT Solutions" / "cache" / f"{edition}.dat", "programdata"))
    else:
        stores.append(FileStore(Path.home() / ".cache" / "visioit" / f"{edition}.dat", "cache"))
    stores.append(FileStore(Path(data_dir) / ".lic" / f"{edition}.dat", "datadir"))
    return stores


def load_merged(stores: list[Store], mid: str | None = None) -> tuple[dict[str, Any] | None, bool]:
    """(merged record or None when nothing was ever stored, tampered). Does not write."""
    records: list[dict[str, Any]] = []
    tampered = False
    for s in stores:
        text = s.read()
        if text is None:
            continue
        rec = unseal(text, mid)
        if rec is None:
            tampered = True
        else:
            records.append(rec)
    if not records:
        return ({"locked": True, "reason": "tamper", "kids": []} if tampered else None), tampered
    merged = dict(min(records, key=lambda r: r.get("activated_at") or 0))
    merged["last_seen"] = max((r.get("last_seen") or 0) for r in records)
    kids: list[str] = []
    for r in records:
        kids += [k for k in (r.get("kids") or []) if k not in kids]
    merged["kids"] = kids
    locked = [r for r in records if r.get("locked")]
    if locked:
        first = min(locked, key=lambda r: r.get("locked_at") or 0)
        merged.update(locked=True, locked_at=first.get("locked_at"), reason=first.get("reason") or "expired")
    elif tampered:
        merged.update(locked=True, locked_at=merged.get("last_seen"), reason="tamper")
    else:
        merged["locked"] = False
    return merged, tampered


def save_all(stores: list[Store], record: dict[str, Any], mid: str | None = None) -> None:
    text = seal(record, mid)
    for s in stores:
        try:
            s.write(text)
        except OSError:
            pass                                  # one unwritable place must not stop the others
