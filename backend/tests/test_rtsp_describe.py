"""RTSP client against an in-process fake camera: Basic and Digest login, wrong path, UDP-only, rtsps certificates, SDP codecs."""
import asyncio
import datetime
import hashlib
import re
import ssl
from pathlib import Path

import pytest

from app.rtsp_describe import describe, parse_sdp_codec

SDP = {
    "h264": "v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=control:trackID=1\r\n",
    "hevc": "v=0\r\nm=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\nm=video 0 RTP/AVP 98\r\na=rtpmap:98 H265/90000\r\na=control:track2\r\n",
    "mjpeg": "v=0\r\nm=video 0 RTP/AVP 26\r\na=control:*\r\n",
    "audio_only": "v=0\r\nm=audio 0 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\n",
}


@pytest.mark.parametrize("name,codec", [("h264", "h264"), ("hevc", "hevc"), ("mjpeg", "mjpeg"), ("audio_only", None)])
def test_sdp_codec(name: str, codec: str | None) -> None:
    assert parse_sdp_codec(SDP[name]) == codec


class FakeCamera:
    """Minimal RTSP server. auth: None | 'basic' | 'digest'; path: the only stream path that exists."""

    def __init__(self, auth=None, path="/live", sdp="h264", udp_only=False, user="admin", password="p@ss#1", ssl_ctx=None):
        self.auth, self.path, self.sdp, self.udp_only, self.user, self.password, self.ssl_ctx = auth, path, sdp, udp_only, user, password, ssl_ctx
        self.requests: list[str] = []
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0, ssl=self.ssl_ctx)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    def _authorized(self, method: str, headers: dict[str, str]) -> bool:
        got = headers.get("authorization", "")
        if self.auth == "basic":
            import base64
            return got == "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        f = dict(re.findall(r'(\w+)="?([^",]*)"?', got[7:])) if got.lower().startswith("digest") else {}
        if not f:
            return False
        h = lambda t: hashlib.md5(t.encode()).hexdigest()  # noqa: E731
        ha1, ha2 = h(f"{self.user}:{f['realm']}:{self.password}"), h(f"{method}:{f['uri']}")
        want = h(f"{ha1}:{f['nonce']}:{f['nc']}:{f['cnonce']}:auth:{ha2}") if f.get("qop") else h(f"{ha1}:{f['nonce']}:{ha2}")
        return f.get("username") == self.user and f.get("response") == want

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
                method, uri, _ = head[0].split()
                headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in head[1:] if line)}
                self.requests.append(f"{method} {uri}")
                assert "@" not in uri, "credentials must never be sent in the request line"
                cseq = f"CSeq: {headers['cseq']}\r\n"
                if self.auth and not self._authorized(method, headers):
                    chal = 'Basic realm="cam"' if self.auth == "basic" else 'Digest realm="cam", nonce="abc123", qop="auth"'
                    writer.write(f"RTSP/1.0 401 Unauthorized\r\n{cseq}WWW-Authenticate: {chal}\r\n\r\n".encode())
                elif not uri.split("?")[0].startswith(f"rtsp://127.0.0.1") and not uri.startswith("rtsps://"):
                    writer.write(f"RTSP/1.0 400 Bad Request\r\n{cseq}\r\n".encode())
                elif method == "DESCRIBE":
                    if self.path not in uri:
                        writer.write(f"RTSP/1.0 404 Not Found\r\n{cseq}\r\n".encode())
                    else:
                        body = SDP[self.sdp]
                        writer.write(f"RTSP/1.0 200 OK\r\n{cseq}Content-Type: application/sdp\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
                elif method == "SETUP":
                    if self.udp_only:
                        writer.write(f"RTSP/1.0 461 Unsupported Transport\r\n{cseq}\r\n".encode())
                    else:
                        writer.write(f"RTSP/1.0 200 OK\r\n{cseq}Session: S1;timeout=60\r\n\r\n".encode())
                else:
                    writer.write(f"RTSP/1.0 200 OK\r\n{cseq}\r\n".encode())
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def with_camera(cam: FakeCamera, uri_tail: str, scheme="rtsp", userinfo="", **kw):
    port = await cam.start()
    try:
        return await describe(f"{scheme}://{userinfo}127.0.0.1:{port}{uri_tail}", **kw)
    finally:
        await cam.stop()


def test_open_camera_reports_codec_and_tcp() -> None:
    cam = FakeCamera()
    r = run(with_camera(cam, "/live"))
    assert r.ok and r.codec == "h264" and r.transport == "tcp" and r.elapsed_ms < 1000
    assert cam.requests[0].startswith("DESCRIBE") and any(x.startswith("TEARDOWN") for x in cam.requests)   # session slot freed


@pytest.mark.parametrize("auth", ["basic", "digest"])
def test_login_with_special_characters(auth: str) -> None:
    r = run(with_camera(FakeCamera(auth=auth), "/live", userinfo="admin:p%40ss%231@"))
    assert r.ok and r.codec == "h264"


@pytest.mark.parametrize("auth", ["basic", "digest"])
def test_wrong_password_is_a_clear_error(auth: str) -> None:
    r = run(with_camera(FakeCamera(auth=auth), "/live", userinfo="admin:wrong@"))
    assert not r.ok and r.error_code == "AUTH_FAILED" and "password" in r.error


def test_missing_login_says_so() -> None:
    r = run(with_camera(FakeCamera(auth="digest"), "/live"))
    assert r.error_code == "AUTH_FAILED" and "asks for a username" in r.error


def test_wrong_path_and_no_video_and_query_kept() -> None:
    assert run(with_camera(FakeCamera(), "/other")).error_code == "STREAM_NOT_FOUND"
    assert run(with_camera(FakeCamera(sdp="audio_only"), "/live")).error_code == "NO_VIDEO"
    cam = FakeCamera(path="/cam/realmonitor")
    assert run(with_camera(cam, "/cam/realmonitor?channel=1&subtype=0")).ok and "channel=1&subtype=0" in cam.requests[0]


def test_udp_only_and_hevc() -> None:
    r = run(with_camera(FakeCamera(udp_only=True, sdp="hevc"), "/live"))
    assert r.ok and r.transport == "udp" and r.codec == "hevc"


def test_not_rtsp_or_closed_port() -> None:
    async def scenario():
        server = await asyncio.start_server(lambda r, w: (w.write(b"HTTP/1.1 200 OK\r\n\r\nhi"), w.close()), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            return await describe(f"rtsp://127.0.0.1:{port}/x")
        finally:
            server.close()
    assert run(scenario()).error_code == "PROBE_FAILED"
    closed = run(describe("rtsp://127.0.0.1:1/x"))
    assert closed.error_code == "UNREACHABLE"


def test_silent_camera_times_out() -> None:
    async def scenario():
        server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            return await describe(f"rtsp://127.0.0.1:{port}/x", timeout_s=0.3)
        finally:
            server.close()
    assert run(scenario()).error_code == "TIMEOUT"


# ------------------------------------------------------------------ rtsps
def _self_signed(tmp: Path) -> tuple[ssl.SSLContext, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256()))
    (tmp / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp / "c.pem", tmp / "k.pem")
    return ctx, hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()


def test_rtsps_self_signed_is_refused_by_default_then_accepted_and_pinned(tmp_path: Path) -> None:
    ctx, fp = _self_signed(tmp_path)
    refused = run(with_camera(FakeCamera(ssl_ctx=ctx), "/live", scheme="rtsps"))
    assert not refused.ok and refused.error_code == "TLS_UNTRUSTED"                       # certificate checking is on by default
    accepted = run(with_camera(FakeCamera(ssl_ctx=ctx), "/live", scheme="rtsps", verify_tls=False))
    assert accepted.ok and accepted.fingerprint == fp
    pinned = run(with_camera(FakeCamera(ssl_ctx=ctx), "/live", scheme="rtsps", verify_tls=False, pinned_fingerprint=fp))
    assert pinned.ok
    swapped = run(with_camera(FakeCamera(ssl_ctx=ctx), "/live", scheme="rtsps", verify_tls=False, pinned_fingerprint="00" * 32))
    assert not swapped.ok and swapped.error_code == "TLS_FINGERPRINT_CHANGED"


def test_bad_port_is_an_error_not_an_exception() -> None:
    r = run(describe("rtsp://127.0.0.1:99999/x"))
    assert not r.ok and r.error_code == "INVALID_URL"


def test_endless_header_is_an_error_not_an_exception() -> None:
    async def scenario():
        async def flood(reader, writer):
            writer.write(b"RTSP/1.0 200 OK\r\nX: " + b"a" * 200_000)        # never ends the header block
            await writer.drain()
        server = await asyncio.start_server(flood, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            return await describe(f"rtsp://127.0.0.1:{port}/x", timeout_s=2)
        finally:
            server.close()
    assert run(scenario()).error_code == "PROBE_FAILED"
