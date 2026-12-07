"""Remote access: serves the gateway on 127.0.0.1:<port> and keeps `cloudflared` connected to it.

Two modes (settings.json "remote_access": {"enabled", "mode", "token_enc", "public_url", "key_enc"}):
* "auto" (default): a Cloudflare quick tunnel. No account, domain or setup; the address (…trycloudflare.com) changes at
  every start and is passed to paired phones through rendezvous.py. Cloudflare offers quick tunnels without any uptime
  guarantee and describes them as meant for testing.
* "token": the site's own tunnel and hostname, created once in the Cloudflare dashboard, pointing at
  http://localhost:<port> (VMS_REMOTE_PORT, default 8766). The token reaches cloudflared through the environment.
cloudflared only makes outbound connections. Cameras are never exposed: they talk to this PC on the local network.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import shutil
import secrets
import socket
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx
import uvicorn

from ..desktop import Supervised
from ..security import crypto
from . import rendezvous
from .gateway import RemoteGateway

log = logging.getLogger("remote.access")

DEFAULT_PORT = 8766
MODES = ("auto", "token")
WATCH_FAST_S, WATCH_S = 2.0, 10.0                # looking for the address / keeping an eye on it
REPUBLISH_S, REPUBLISH_FAILED_S = 3 * 3600, 30   # ntfy.sh keeps a message for 12 hours
_QUICK_HOST = re.compile(r"[a-z0-9-]+\.trycloudflare\.com")
_TOKEN = re.compile(r"[A-Za-z0-9+/_=-]{40,4096}")


class RemoteSettingsError(ValueError):
    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("invalid remote access settings")
        self.fields = fields


def gateway_port() -> int:
    try:
        return int(os.environ.get("VMS_REMOTE_PORT") or DEFAULT_PORT)
    except ValueError:
        log.warning("VMS_REMOTE_PORT is not a number; using %d", DEFAULT_PORT)
        return DEFAULT_PORT


def config(raw: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {"enabled": False, "mode": "auto", "token_enc": "", "public_url": "", "key_enc": ""}
    if isinstance(raw, Mapping):
        cfg["enabled"] = raw.get("enabled") is True
        for key in ("token_enc", "public_url", "key_enc"):
            if isinstance(raw.get(key), str):
                cfg[key] = raw[key]
        mode = raw.get("mode")
        cfg["mode"] = mode if mode in MODES else ("token" if cfg["token_enc"] else "auto")
    return cfg


def pairing_key(raw: Any) -> bytes | None:
    stored = config(raw)["key_enc"]
    if not stored:
        return None
    try:
        return base64.b64decode(crypto.decrypt(stored, crypto.TUNNEL) or "")
    except ValueError as exc:
        log.warning("%s", exc)
        return None


def new_pairing_key() -> str:
    """A fresh pairing key, encrypted for storage."""
    return crypto.encrypt(base64.b64encode(secrets.token_bytes(rendezvous.KEY_BYTES)).decode(), crypto.TUNNEL) or ""


def validate_settings(body: Mapping[str, Any], current: Any) -> dict[str, Any]:
    """New stored settings from a PUT body. `token`: absent/null = keep, "" = remove, else replace. The whole install
    command shown by Cloudflare may be pasted; its last word is the token."""
    cur, errors = config(current), {}
    enabled = body.get("enabled", cur["enabled"])
    if not isinstance(enabled, bool):
        errors["enabled"] = "must be true or false"
    token_enc, token = cur["token_enc"], body.get("token")
    if token is not None:
        words = token.split() if isinstance(token, str) else None
        if words == []:
            token_enc = ""
        elif words and _TOKEN.fullmatch(words[-1]):
            token_enc = crypto.encrypt(words[-1], crypto.TUNNEL) or ""
        else:
            errors["token"] = "paste the tunnel token (or the whole install command) from the Cloudflare dashboard"
    url = body.get("public_url", cur["public_url"])
    url = url.strip().rstrip("/") if isinstance(url, str) else ""
    if url:
        if "://" not in url:
            url = f"https://{url}"
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or "." not in parts.hostname or parts.username or parts.path \
                or parts.query or parts.fragment or any(c.isspace() for c in url):
            errors["public_url"] = "must be the tunnel's address, e.g. https://client1.example.com"
    mode = body.get("mode")
    if mode is None:                                             # pasting a token chooses it, removing it goes back
        mode = cur["mode"] if token is None else ("token" if token_enc else "auto")
    if mode not in MODES:
        errors["mode"] = "must be auto or token"
    if enabled is True and mode == "token":
        if not token_enc and "token" not in errors:
            errors["token"] = "a tunnel token is needed to switch remote access on"
        if not url and "public_url" not in errors:
            errors["public_url"] = "enter the tunnel's public address"
    if errors:
        raise RemoteSettingsError(errors)
    return {"enabled": enabled, "mode": mode, "token_enc": token_enc, "public_url": url, "key_enc": cur["key_enc"]}


# What cloudflared logs when it cannot work, and what to tell the person (newest matching line wins).
_LOG_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"failed to request quick Tunnel", re.I),
     "Cloudflare could not be reached to create the quick tunnel (api.trycloudflare.com). This network or a firewall "
     "is probably blocking it: try another network, or use your own Cloudflare tunnel"),
    (re.compile(r"(Unauthorized|invalid token|Provided Tunnel token is not valid)", re.I),
     "Cloudflare refused the tunnel token: copy it again from the Cloudflare dashboard"),
    (re.compile(r"(failed to (dial|connect) to (the )?edge|Unable to establish connection with Cloudflare edge|"
                r"Failed to serve tunnel connection)", re.I),
     "cloudflared cannot connect to Cloudflare: check that this computer is online and that outbound port 7844 "
     "(or HTTPS) is not blocked"),
]
_LOG_TAIL_BYTES = 16_384


def diagnose(log_text: str) -> str | None:
    """A plain explanation for the most recent known cloudflared failure in its log, else None."""
    found: tuple[int, str] | None = None
    for pattern, hint in _LOG_HINTS:
        for match in pattern.finditer(log_text):
            if found is None or match.start() > found[0]:
                found = (match.start(), hint)
    return found[1] if found else None


def find_cloudflared() -> str | None:
    return os.environ.get("VMS_CLOUDFLARED") or shutil.which("cloudflared")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Server(uvicorn.Server):
    """A second server inside the running one: the main server keeps the signal handlers."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def cloudflared_command(exe: str, metrics_port: int, quick_port: int | None = None) -> list[str]:
    """`quick_port`: a quick tunnel to that local port; None: the tunnel named by TUNNEL_TOKEN."""
    base = [exe, "tunnel", "--no-autoupdate", "--metrics", f"127.0.0.1:{metrics_port}"]
    return base + (["--url", f"http://127.0.0.1:{quick_port}"] if quick_port else ["run"])


class RemoteAccess:
    def __init__(self, app: Any, get_settings: Callable[[], Mapping[str, Any]], log_path: Path, *, port: int | None = None,
                 command: Callable[[str, int, int | None], list[str]] = cloudflared_command,
                 executable: Callable[[], str | None] = find_cloudflared,
                 publish: Callable[[bytes, str, float], Any] = rendezvous.publish) -> None:
        self.app, self.get_settings, self.log_path = app, get_settings, log_path
        self.port = gateway_port() if port is None else port
        self.command, self.executable = command, executable
        self._lock = asyncio.Lock()
        self._server: _Server | None = None
        self._serving: asyncio.Task[None] | None = None
        self._tunnel: Supervised | None = None
        self._metrics_port = 0
        self._problem: str | None = None
        self.publish = publish
        self.public_url = ""                  # where phones reach this PC right now ('' while unknown)
        self._watcher: asyncio.Task[None] | None = None
        self.watch_fast_s, self.watch_s = WATCH_FAST_S, WATCH_S

    def cfg(self) -> dict[str, Any]:
        return config((self.get_settings() or {}).get("remote_access"))

    async def apply(self) -> None:
        """Bring the gateway and the tunnel in line with the settings (restarting both when called again)."""
        async with self._lock:
            await self._shutdown()
            self._problem = None
            cfg = self.cfg()
            if not cfg["enabled"]:
                return
            quick = cfg["mode"] == "auto"
            token = None
            if not quick:
                try:
                    token = crypto.decrypt(cfg["token_enc"], crypto.TUNNEL)
                except ValueError as exc:
                    self._problem = str(exc)
                    return
            exe = self.executable()
            if not exe or (not quick and not token):
                self._problem = "cloudflared is not installed on this computer" if not exe else "no tunnel token"
                return
            sock = self._bind(self.port)
            if sock is None and quick:                    # the quick tunnel can point anywhere: take any free port
                sock = self._bind(0)
            if sock is None:
                self._problem = f"port {self.port} is used by another program"
                return
            port = sock.getsockname()[1]
            self._server = _Server(uvicorn.Config(RemoteGateway(self.app), lifespan="off", log_level="warning",
                                                  access_log=False, proxy_headers=False, timeout_keep_alive=30))
            self._serving = asyncio.create_task(self._server.serve(sockets=[sock]))
            self._metrics_port = _free_port()
            env = {**os.environ}
            env.pop("TUNNEL_TOKEN", None)
            if token:
                env["TUNNEL_TOKEN"] = token
            self._tunnel = Supervised("cloudflared", self.command(exe, self._metrics_port, port if quick else None),
                                      self.log_path, env=env).start()
            self.public_url = "" if quick else cfg["public_url"]
            self._watcher = asyncio.create_task(self._watch(quick, pairing_key(cfg)))

    @staticmethod
    def _bind(port: int) -> socket.socket | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            sock.close()
            return None
        return sock

    async def _quick_url(self) -> str:
        """The address cloudflared was given for its quick tunnel ('' until it has one)."""
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                host = (await client.get(f"http://127.0.0.1:{self._metrics_port}/quicktunnel")).json().get("hostname")
        except (httpx.HTTPError, ValueError, AttributeError):
            return ""
        return f"https://{host}" if isinstance(host, str) and _QUICK_HOST.fullmatch(host) else ""

    async def _watch(self, quick: bool, key: bytes | None) -> None:
        """Follow the quick tunnel's address and keep paired phones' copy of it fresh."""
        sent, next_send = "", 0.0
        while True:
            try:
                if quick:
                    self.public_url = await self._quick_url()
                now = time.monotonic()
                if key and self.public_url and (self.public_url != sent or now >= next_send):
                    url = self.public_url
                    ok = await self.publish(key, url, time.time())
                    sent, next_send = url, now + (REPUBLISH_S if ok else REPUBLISH_FAILED_S)
            except Exception:  # noqa: BLE001 — keep watching
                log.exception("remote address check failed")
            await asyncio.sleep(self.watch_s if self.public_url else self.watch_fast_s)

    async def status(self) -> dict[str, Any]:
        """{"state": off | error | connecting | connected, "problem": str | None}"""
        if self._problem:
            return {"state": "error", "problem": self._problem}
        if self._tunnel is None:
            return {"state": "off", "problem": None}
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                ready = (await client.get(f"http://127.0.0.1:{self._metrics_port}/ready")).status_code == 200
        except httpx.HTTPError:
            ready = False
        if ready:
            return {"state": "connected", "problem": None}
        if self._tunnel.restarts < 1:
            return {"state": "connecting", "problem": None}
        problem = diagnose(self._log_tail())
        if problem is None and self._tunnel.restarts >= 3:
            problem = f"cloudflared keeps stopping; see {self.log_path.name}"
        return {"state": "error" if problem else "connecting", "problem": problem}

    def _log_tail(self) -> str:
        """The end of cloudflared's log (it only grows on problems; rotation keeps it small)."""
        try:
            with self.log_path.open("rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - _LOG_TAIL_BYTES))
                return f.read().decode("utf-8", "replace")
        except OSError:
            return ""

    async def stop(self) -> None:
        async with self._lock:
            await self._shutdown()

    async def _shutdown(self) -> None:
        if self._watcher is not None:
            watcher, self._watcher = self._watcher, None
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
        self.public_url = ""
        if self._tunnel is not None:
            tunnel, self._tunnel = self._tunnel, None
            await asyncio.to_thread(tunnel.stop)
        if self._server is not None and self._serving is not None:
            self._server.should_exit = True
            try:
                await asyncio.wait_for(asyncio.shield(self._serving), 5)
            except asyncio.TimeoutError:
                self._server.force_exit = True
                await self._serving
            self._server = self._serving = None
