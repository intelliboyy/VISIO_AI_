"""Background check of a freshly saved RTSP source: which transport works, which codec, and what is wrong if it fails.

Uses the in-process RTSP client (rtsp_describe): credentials never appear on a command line, and the answer comes in one
round trip. DESCRIBE proves path and login; SETUP over TCP decides whether UDP is needed (461). Auth (401), wrong path
(404) and certificate errors are final: another transport cannot fix them. When the host does not answer at all, a plain
TCP connect explains why (DNS, refused, no route, firewalled)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .probe import BROWSER_CODECS, rtsp_host_port, tcp_reachability
from .rtsp_describe import Described, describe

NETWORK_CODES = {"UNREACHABLE", "TIMEOUT"}


@dataclass
class RtspCheck:
    ok: bool
    transport: str = "tcp"
    main: Described | None = None
    sub: Described | None = None
    error_code: str | None = None
    error: str | None = None
    fingerprint: str | None = None             # rtsps: certificate fingerprint seen (for pinning)

    @property
    def transcode_main(self) -> bool:
        return bool(self.main and self.main.ok and (self.main.codec or "").lower() not in BROWSER_CODECS)

    @property
    def transcode_sub(self) -> bool:
        return bool(self.sub and self.sub.ok and (self.sub.codec or "").lower() not in BROWSER_CODECS)


async def _explain_network(uri: str, result: Described) -> Described:
    target = rtsp_host_port(uri)
    if target is None or result.error_code not in NETWORK_CODES:
        return result
    reachable, code, reason = await tcp_reachability(*target)
    if not reachable:
        return Described(ok=False, error_code=code, error=reason, elapsed_ms=result.elapsed_ms)
    return result


async def check_rtsp(main_uri: str, sub_uri: str | None, first_transport: str = "tcp", accept_self_signed: bool = False,
                     pinned_fingerprint: str | None = None) -> RtspCheck:
    kw = {"verify_tls": not accept_self_signed, "pinned_fingerprint": pinned_fingerprint if accept_self_signed else None}
    main, sub = await asyncio.gather(describe(main_uri, **kw), describe(sub_uri, **kw) if sub_uri else _none())
    if not main.ok:
        main = await _explain_network(main_uri, main)
        return RtspCheck(ok=False, transport=first_transport, main=main, error_code=main.error_code, error=main.error, fingerprint=main.fingerprint)
    if sub is not None and not sub.ok:
        sub = None                              # a broken sub-stream is handled by the registry's fallback to main
    return RtspCheck(ok=True, transport=main.transport, main=main, sub=sub, fingerprint=main.fingerprint)


async def _none() -> None:
    return None
