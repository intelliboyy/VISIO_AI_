"""Tiny RTSP client for onboarding checks: DESCRIBE (+ SETUP over TCP) with Basic/Digest auth and rtsp:// or rtsps://.

Why not ffprobe: ffprobe takes the camera URL, password included, on its command line, which every local user can read
with `ps`. This client keeps credentials in this process only, answers in one round trip (≈100 ms on a LAN instead
of a 3 s analysis window), and tells exactly what is wrong: 401 wrong login, 404 wrong path, 461 needs UDP,
untrusted certificate, no video track, which codec."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import ssl
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from .probe import BROWSER_CODECS  # noqa: F401  (re-export for callers deciding on transcoding)

CODECS = {"H264": "h264", "H265": "hevc", "JPEG": "mjpeg", "MP4V-ES": "mpeg4", "VP8": "vp8", "VP9": "vp9", "AV1": "av1"}
USER_AGENT = "VisioIT-VMS/1"


@dataclass
class Described:
    ok: bool
    codec: str | None = None
    transport: str = "tcp"                    # "udp" when the camera refuses interleaved TCP (461)
    error_code: str | None = None
    error: str | None = None
    fingerprint: str | None = None            # rtsps: SHA-256 of the camera's certificate (hex, upper case)
    elapsed_ms: int = 0


def parse_sdp_codec(sdp: str) -> str | None:
    """Codec of the first video media section; None when the SDP has no video."""
    payloads: list[str] = []
    in_video = False
    names: dict[str, str] = {}
    for raw in sdp.splitlines():
        line = raw.strip()
        if line.startswith("m="):
            in_video = line.startswith("m=video")
            if in_video and not payloads:
                payloads = line.split()[3:]
            elif not in_video and payloads:
                break
        elif in_video and line.startswith("a=rtpmap:"):
            pt, _, rest = line[9:].partition(" ")
            names.setdefault(pt, rest.split("/")[0].upper())
    if not payloads:
        return None
    first = payloads[0]
    if first in names:
        return CODECS.get(names[first], names[first].lower())
    return "mjpeg" if first == "26" else "unknown"


def _video_control(sdp: str, base: str) -> str:
    in_video, control = False, ""
    for raw in sdp.splitlines():
        line = raw.strip()
        if line.startswith("m="):
            in_video = line.startswith("m=video")
        elif in_video and line.startswith("a=control:") and not control:
            control = line[10:]
    if not control or control == "*":
        return base
    return control if re.match(r"^rtsps?://", control, re.I) else base.rstrip("/") + "/" + control.lstrip("/")


def _digest(method: str, uri: str, user: str, password: str, challenge: dict[str, str]) -> str:
    def h(text: str) -> str:
        return hashlib.md5(text.encode()).hexdigest()       # RFC 2617/7616 MD5, what cameras use
    realm, nonce = challenge.get("realm", ""), challenge.get("nonce", "")
    ha1, ha2 = h(f"{user}:{realm}:{password}"), h(f"{method}:{uri}")
    parts = {"username": user, "realm": realm, "nonce": nonce, "uri": uri}
    if "auth" in challenge.get("qop", ""):
        cnonce, nc = os.urandom(8).hex(), "00000001"
        parts |= {"response": h(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}"), "qop": "auth", "nc": nc, "cnonce": cnonce}
    else:
        parts["response"] = h(f"{ha1}:{nonce}:{ha2}")
    if challenge.get("opaque"):
        parts["opaque"] = challenge["opaque"]
    return "Digest " + ", ".join(f'{k}="{v}"' for k, v in parts.items())


def _auth_header(method: str, uri: str, user: str, password: str, www: list[str]) -> str | None:
    digest = next((w for w in www if w.lower().startswith("digest")), None)
    if digest:
        return _digest(method, uri, user, password, dict(re.findall(r'(\w+)="?([^",]*)"?', digest[6:])))
    if any(w.lower().startswith("basic") for w in www):
        import base64
        return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    return None


@dataclass
class _Response:
    status: int
    headers: dict[str, str]
    www: list[str]
    body: str


async def _read_response(reader: asyncio.StreamReader) -> _Response:
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    if not lines[0].startswith("RTSP/"):
        raise ValueError("not an RTSP reply")
    status = int(lines[0].split()[1])
    headers: dict[str, str] = {}
    www: list[str] = []
    for line in lines[1:]:
        key, _, value = line.partition(":")
        if key.lower() == "www-authenticate":
            www.append(value.strip())
        elif key:
            headers[key.strip().lower()] = value.strip()
    length = min(int(headers.get("content-length", "0") or 0), 65536)
    body = (await reader.readexactly(length)).decode("utf-8", "replace") if length else ""
    return _Response(status, headers, www, body)


class _Session:
    def __init__(self, uri: str, verify: bool, pinned: str | None) -> None:
        parts = urlsplit(uri)
        self.secure = parts.scheme.lower() == "rtsps"
        self.host = parts.hostname or ""
        self.port = parts.port or (322 if self.secure else 554)
        self.user, self.password = unquote(parts.username or ""), unquote(parts.password or "")
        netloc = f"[{self.host}]" if ":" in self.host else self.host
        self.base = f"{parts.scheme.lower()}://{netloc}:{self.port}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")
        self.verify, self.pinned = verify, pinned
        self.fingerprint: str | None = None
        self.cseq = 0
        self.www: list[str] = []
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None

    async def open(self) -> None:
        ctx = None
        if self.secure:
            ctx = ssl.create_default_context()
            if not self.verify or self.pinned:               # pinned: trust exactly this certificate, not the CA store
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port, ssl=ctx)
        if self.secure:
            der = self.writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
            self.fingerprint = hashlib.sha256(der).hexdigest().upper()
            if self.pinned and self.fingerprint != self.pinned.replace(":", "").upper():
                raise ssl.SSLError("pinned certificate fingerprint changed")

    async def close(self) -> None:
        if self.writer:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except (OSError, ssl.SSLError):
                pass

    async def request(self, method: str, uri: str, headers: dict[str, str] | None = None) -> _Response:
        """One request; answers 401 once with the stored credentials (connection re-opened: cameras close after 401)."""
        for attempt in range(2):
            if self.reader is None:
                await self.open()
            self.cseq += 1
            lines = [f"{method} {uri} RTSP/1.0", f"CSeq: {self.cseq}", f"User-Agent: {USER_AGENT}", *(f"{k}: {v}" for k, v in (headers or {}).items())]
            if self.www and self.user:
                if auth := _auth_header(method, uri, self.user, self.password, self.www):
                    lines.append(f"Authorization: {auth}")
            assert self.writer and self.reader
            self.writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
            await self.writer.drain()
            resp = await _read_response(self.reader)
            if resp.status == 401 and resp.www and attempt == 0 and not self.www:
                self.www = resp.www
                await self.close()
                self.reader = self.writer = None
                continue
            return resp
        raise AssertionError("unreachable")


def _fail(code: str, message: str, started: float, **kw) -> Described:
    return Described(ok=False, error_code=code, error=message, elapsed_ms=int((time.monotonic() - started) * 1000), **kw)


async def describe(uri: str, verify_tls: bool = True, pinned_fingerprint: str | None = None, timeout_s: float = 10.0) -> Described:
    started = time.monotonic()
    try:
        return await asyncio.wait_for(_describe(uri, verify_tls, pinned_fingerprint, started), timeout_s * 2 + 2)
    except asyncio.TimeoutError:
        return _fail("TIMEOUT", "The camera did not answer the stream request in time.", started)


async def _describe(uri: str, verify: bool, pinned: str | None, started: float) -> Described:
    try:
        s = _Session(uri, verify, pinned)
    except ValueError:                              # e.g. port out of range 0-65535
        return _fail("INVALID_URL", "The camera link is not a valid RTSP address (check the host and port).", started)
    fingerprint = None
    try:
        resp = await asyncio.wait_for(s.request("DESCRIBE", s.base, {"Accept": "application/sdp"}), 10.0)
        fingerprint = s.fingerprint
        if resp.status == 401:
            why = "The camera asks for a username and password." if not s.user else "Wrong username or password (401)."
            return _fail("AUTH_FAILED", why, started, fingerprint=fingerprint)
        if resp.status == 403:
            return _fail("FORBIDDEN", "The camera refused access to this stream (403).", started, fingerprint=fingerprint)
        if resp.status in (404, 400, 454):
            return _fail("STREAM_NOT_FOUND", f"Wrong stream path: the camera is reachable but has no stream at that path ({resp.status}).", started, fingerprint=fingerprint)
        if resp.status != 200:
            return _fail("PROBE_FAILED", f"The camera answered {resp.status} to the stream request.", started, fingerprint=fingerprint)
        codec = parse_sdp_codec(resp.body)
        if codec is None:
            return _fail("NO_VIDEO", "The source has no video stream.", started, fingerprint=fingerprint)
        transport = "tcp"
        try:                                        # does the camera accept interleaved (TCP) media?
            ctl = _video_control(resp.body, resp.headers.get("content-base", s.base))
            setup = await asyncio.wait_for(s.request("SETUP", ctl, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"}), 4.0)
            if setup.status == 461:
                transport = "udp"
            if (sid := setup.headers.get("session", "").split(";")[0]) and setup.status == 200:
                await asyncio.wait_for(s.request("TEARDOWN", s.base, {"Session": sid}), 2.0)    # free the camera's session slot
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, IndexError):
            pass                                    # SETUP is a refinement; DESCRIBE already proved the stream exists
        return Described(ok=True, codec=codec, transport=transport, fingerprint=fingerprint, elapsed_ms=int((time.monotonic() - started) * 1000))
    except ssl.SSLCertVerificationError:
        return _fail("TLS_UNTRUSTED", "The camera's security certificate is not trusted (self-signed?). Enable \"accept self-signed certificate\" if you trust this camera.", started)
    except ssl.SSLError as exc:
        code = "TLS_FINGERPRINT_CHANGED" if "fingerprint" in str(exc) else "TLS_FAILED"
        msg = "The camera's certificate changed since it was trusted. Re-save the camera to trust the new one." if code == "TLS_FINGERPRINT_CHANGED" else "Secure connection (rtsps) failed."
        return _fail(code, msg, started)
    except asyncio.TimeoutError:
        return _fail("TIMEOUT", "The camera did not answer the stream request in time.", started)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionResetError, ValueError, IndexError):
        return _fail("PROBE_FAILED", "The camera closed the connection or sent an unreadable reply (is this an RTSP port?).", started)
    except OSError as exc:
        return _fail("UNREACHABLE", f"Cannot connect to {s.host}:{s.port}: {exc.strerror or exc}", started)
    finally:
        await s.close()
