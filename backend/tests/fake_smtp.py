"""A tiny threaded SMTP server for tests (EHLO/STARTTLS/AUTH/MAIL/RCPT/DATA/QUIT) — no `smtpd` (gone in Python 3.12)."""
from __future__ import annotations

import base64
import datetime
import email
import email.policy
import ipaddress
import socketserver
import ssl
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def make_cert(directory: Path) -> tuple[Path, Path]:
    """Self-signed certificate for 127.0.0.1 / localhost → (cert.pem, key.pem)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    return cert_path, key_path


class _Handler(socketserver.StreamRequestHandler):
    def reply(self, text: str) -> None:
        self.wfile.write(text.encode() + b"\r\n")
        self.wfile.flush()

    def line(self) -> str | None:
        raw = self.rfile.readline()
        return raw.decode().rstrip("\r\n") if raw else None

    def handle(self) -> None:
        srv: FakeSMTP = self.server  # type: ignore[assignment]
        tls, sender, rcpts = srv.implicit_tls, "", []
        self.reply("220 fake ESMTP ready")
        while (cmd := self.line()) is not None:
            up = cmd.upper()
            srv.commands.append(up.split(" ")[0])
            if up.startswith("EHLO"):
                caps = ["fake"] + (["STARTTLS"] if srv.ssl_context and not tls else []) + (["AUTH PLAIN LOGIN"] if srv.credentials else []) + ["8BITMIME"]
                for i, c in enumerate(caps):
                    self.reply(f"250{'-' if i < len(caps) - 1 else ' '}{c}")
            elif up == "STARTTLS":
                self.reply("220 go ahead")
                try:
                    secure = srv.ssl_context.wrap_socket(self.request, server_side=True)
                except (ssl.SSLError, OSError):
                    return
                self.connection, self.rfile, self.wfile, tls = secure, secure.makefile("rb"), secure.makefile("wb"), True
            elif up.startswith("AUTH PLAIN"):
                _, user, pw = base64.b64decode(cmd.split(" ", 2)[2]).decode().split("\0")
                self._auth(user, pw)
            elif up.startswith("AUTH LOGIN"):
                self.reply("334 VXNlcm5hbWU6")
                user = base64.b64decode(self.line() or "").decode()
                self.reply("334 UGFzc3dvcmQ6")
                self._auth(user, base64.b64decode(self.line() or "").decode())
            elif up.startswith("MAIL FROM"):
                sender, rcpts = cmd[10:].strip(), []
                self.reply("250 ok")
            elif up.startswith("RCPT TO"):
                rcpts.append(cmd[8:].strip().strip("<>"))
                self.reply("250 ok")
            elif up == "DATA":
                self.reply("354 end with .")
                lines = []
                while (ln := self.line()) is not None and ln != ".":
                    lines.append(ln[1:] if ln.startswith("..") else ln)
                raw = ("\r\n".join(lines) + "\r\n").encode()
                srv.messages.append({"from": sender.strip("<>"), "to": rcpts, "raw": raw, "tls": tls,
                                     "msg": email.message_from_bytes(raw, policy=email.policy.default)})
                self.reply("250 queued")
            elif up == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")

    def _auth(self, user: str, pw: str) -> None:
        srv: FakeSMTP = self.server  # type: ignore[assignment]
        ok = srv.credentials == (user, pw)
        self.reply("235 authenticated" if ok else "535 5.7.8 authentication failed")


class FakeSMTP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, credentials: tuple[str, str] | None = None, ssl_context: ssl.SSLContext | None = None, implicit_tls: bool = False) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.credentials, self.ssl_context, self.implicit_tls = credentials, ssl_context, implicit_tls
        self.messages: list[dict] = []
        self.commands: list[str] = []
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def get_request(self):
        sock, addr = super().get_request()
        if self.implicit_tls and self.ssl_context:
            sock = self.ssl_context.wrap_socket(sock, server_side=True)
        return sock, addr

    def __enter__(self) -> "FakeSMTP":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.shutdown()
        self.server_close()


def server_context(cert: Path, key: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    return ctx


def trusting_context(cert: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)          # verification + hostname check ON, trusting only the test certificate
    ctx.load_verify_locations(cafile=str(cert))
    return ctx
