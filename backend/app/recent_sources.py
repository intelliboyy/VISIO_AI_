"""Remembered camera sources for the "Recent" drop-down: last 10 RTSP links and last 5 USB devices.

Stored in `<data>/recent_sources.json` (owner-only). RTSP links carry passwords, so they are encrypted with the
`recent-sources` key; the API only ever shows masked links. The store is independent of the camera list, so an entry
survives deleting the camera it came from. An entry is identified by a hash of its (normalised) main link."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .probe import mask_uri
from .security import crypto
from .security.keys import derive
from .settings_store import DATA_DIR

ENTRY_ID_PURPOSE = "recent-source-ids"     # its own derived key (never the encryption key)
MAX_RTSP = 10
MAX_USB = 5


def _entry_id(kind: str, key: str) -> str:
    """Stable id per link, keyed with the server secret: the link holds the camera password and the id is shown to
    admins and audited, so a plain hash would let anyone who knows the masked link test password guesses offline."""
    return hmac.new(derive(ENTRY_ID_PURPOSE), f"{kind}:{key}".encode(), hashlib.sha256).hexdigest()[:16]


def _label(uri: str) -> str:
    """'192.168.1.20 · /Streaming/Channels/101' (no credentials, no port noise)."""
    parts = urlsplit(uri)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    return f"{parts.hostname or uri}" + (f" · {path}" if path and path != "/" else "")


class RecentSources:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DATA_DIR / "recent_sources.json"
        self._lock = threading.Lock()

    # ---------- storage ----------
    def _load(self) -> dict[str, list[dict[str, Any]]]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        return {"rtsp": list(data.get("rtsp", [])), "usb": list(data.get("usb", []))}

    def _save(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def _put(self, kind: str, entry: dict[str, Any], limit: int) -> None:
        with self._lock:
            data = self._load()
            rows = [e for e in data[kind] if e["id"] != entry["id"]]
            data[kind] = [entry, *rows][:limit]                       # newest first
            self._save(data)

    # ---------- writes ----------
    def record_rtsp(self, main_uri: str, sub_uri: str | None, transport: str, codec: str | None,
                    resolution: dict[str, int] | None, camera_name: str, connected_at: str) -> None:
        self._put("rtsp", {
            "id": _entry_id("rtsp", main_uri), "main_uri": crypto.encrypt(main_uri, crypto.RECENT),
            "sub_uri": crypto.encrypt(sub_uri, crypto.RECENT), "transport": transport, "codec": codec,
            "resolution": resolution, "camera_name": camera_name, "last_connected_at": connected_at,
        }, MAX_RTSP)

    def record_usb(self, device: str, mode: dict[str, int], name: str, connected_at: str) -> None:
        self._put("usb", {"id": _entry_id("usb", device), "device": device, "mode": mode,
                          "camera_name": name, "last_connected_at": connected_at}, MAX_USB)

    def remove(self, entry_id: str) -> bool:
        with self._lock:
            data = self._load()
            kept = {k: [e for e in rows if e["id"] != entry_id] for k, rows in data.items()}
            if kept == data:
                return False
            self._save(kept)
            return True

    # ---------- reads ----------
    def list_masked(self) -> dict[str, list[dict[str, Any]]]:
        """What the API returns: ids, masked links and labels only (never the stored secret)."""
        data = self._load()
        rtsp = []
        for e in data["rtsp"]:
            try:
                main = crypto.decrypt(e["main_uri"], crypto.RECENT) or ""
                sub = crypto.decrypt(e.get("sub_uri"), crypto.RECENT)
            except ValueError:
                continue                                              # key changed: entry unusable, skip it
            rtsp.append({"id": e["id"], "label": _label(main), "source_uri": mask_uri(main), "sub_uri": mask_uri(sub),
                         "transport": e.get("transport"), "codec": e.get("codec"), "resolution": e.get("resolution"),
                         "camera_name": e.get("camera_name"), "last_connected_at": e["last_connected_at"]})
        usb = [{"id": e["id"], "label": e["device"], "device": e["device"], "mode": e.get("mode"),
                "camera_name": e.get("camera_name"), "last_connected_at": e["last_connected_at"]} for e in data["usb"]]
        return {"rtsp": rtsp, "usb": usb}

    def resolve(self, entry_id: str) -> dict[str, Any] | None:
        """Full entry with the real links (server-side use only: filling in a new camera)."""
        data = self._load()
        for e in data["rtsp"]:
            if e["id"] == entry_id:
                try:
                    return {"kind": "rtsp", "source_uri": crypto.decrypt(e["main_uri"], crypto.RECENT),
                            "sub_uri": crypto.decrypt(e.get("sub_uri"), crypto.RECENT), "transport": e.get("transport") or "tcp"}
                except ValueError:
                    return None
        for e in data["usb"]:
            if e["id"] == entry_id:
                return {"kind": "usb", "usb": {"device": e["device"], **(e.get("mode") or {})}}
        return None
