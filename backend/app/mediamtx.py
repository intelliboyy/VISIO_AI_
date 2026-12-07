"""MediaMTX Control API client (v3) + aggregated stream stats for /system/health."""
from __future__ import annotations

import os
import time
from typing import Any

import httpx

API_URL = os.environ.get("MEDIAMTX_API", "http://127.0.0.1:9997/v3")
RTSP_URL = os.environ.get("MEDIAMTX_RTSP", "rtsp://127.0.0.1:8554")
WEBRTC_PORT = int(os.environ.get("MEDIAMTX_WEBRTC_PORT", "8889"))


class MediaMTXError(Exception):
    pass


class MediaMTX:
    def __init__(self, api_url: str = API_URL) -> None:
        self.client = httpx.AsyncClient(base_url=api_url, timeout=3.0)
        self.reachable = False
        self.runtime: dict[str, dict[str, Any]] = {}
        self._last_bytes: tuple[float, int] | None = None
        self.bitrate_mbps = 0.0
        self.webrtc_sessions = 0

    async def close(self) -> None:
        await self.client.aclose()

    async def _call(self, method: str, url: str, json: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            r = await self.client.request(method, url, json=json)
        except httpx.HTTPError as exc:
            self.reachable = False
            raise MediaMTXError(f"MediaMTX API unreachable: {exc}") from exc
        self.reachable = True
        try:
            body = r.json() if r.content else {}
        except ValueError as exc:                      # e.g. an HTML/plain 404 from a disabled listener
            raise MediaMTXError(f"MediaMTX API {r.status_code}: unreadable reply") from exc
        if r.status_code >= 400:
            raise MediaMTXError(body.get("error") or f"MediaMTX API {r.status_code}")
        return body

    # ---------- path configuration ----------
    async def configured_paths(self) -> dict[str, dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        page = 0
        while True:
            body = await self._call("GET", f"/config/paths/list?itemsPerPage=500&page={page}")
            items.update({item["name"]: item for item in body.get("items", [])})
            page += 1
            if page >= body.get("pageCount", 1):
                return items

    async def put_path(self, name: str, conf: dict[str, Any]) -> None:
        """Create or fully replace a path configuration."""
        try:
            await self._call("POST", f"/config/paths/replace/{name}", conf)
        except MediaMTXError as exc:
            if "not found" not in str(exc).lower():
                raise
            await self._call("POST", f"/config/paths/add/{name}", conf)

    async def patch_path(self, name: str, conf: dict[str, Any]) -> None:
        """Change some fields of a path (hot: e.g. switching recording on/off does not restart the source)."""
        await self._call("PATCH", f"/config/paths/patch/{name}", conf)

    async def get_path_conf(self, name: str) -> dict[str, Any]:
        return await self._call("GET", f"/config/paths/get/{name}")

    async def delete_path(self, name: str) -> None:
        try:
            await self._call("DELETE", f"/config/paths/delete/{name}")
        except MediaMTXError as exc:
            if "not found" not in str(exc).lower():
                raise

    # ---------- runtime ----------
    async def refresh_runtime(self) -> dict[str, dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        page = 0
        while True:
            body = await self._call("GET", f"/paths/list?itemsPerPage=500&page={page}")
            items.update({item["name"]: item for item in body.get("items", [])})
            page += 1
            if page >= body.get("pageCount", 1):
                break
        self.runtime = items
        try:  # browser viewers (WHEP sessions)
            self.webrtc_sessions = int((await self._call("GET", "/webrtcsessions/list?itemsPerPage=1")).get("itemCount", 0))
        except MediaMTXError:
            self.webrtc_sessions = 0
        total = sum(int(p.get("inboundBytes", p.get("bytesReceived", 0)) or 0) for p in items.values())
        now = time.monotonic()
        if self._last_bytes and now > self._last_bytes[0] and total >= self._last_bytes[1]:
            self.bitrate_mbps = round((total - self._last_bytes[1]) * 8 / (now - self._last_bytes[0]) / 1e6, 2)
        self._last_bytes = (now, total)
        return items

    async def rtsp_sessions(self) -> list[dict[str, Any]]:
        """RTSP sessions (publishers and readers, e.g. the transcoders) with their discarded-packet counters."""
        body = await self._call("GET", "/rtspsessions/list?itemsPerPage=500")
        return list(body.get("items", []))

    def stats(self) -> dict[str, Any]:
        if not self.reachable:
            return {"reachable": False, "paths_ready": 0, "paths_total": 0, "readers": 0, "webrtc_sessions": 0, "bitrate_mbps": 0.0}
        return {
            "reachable": True,
            "paths_ready": sum(1 for p in self.runtime.values() if p.get("ready")),
            "paths_total": len(self.runtime),
            "readers": sum(len(p.get("readers") or []) for p in self.runtime.values()),
            "webrtc_sessions": self.webrtc_sessions,
            "bitrate_mbps": self.bitrate_mbps,
        }
