"""Password hashing: PBKDF2-HMAC-SHA256, 600 000 iterations (OWASP 2023 recommendation), 16-byte salt, constant-time
comparison. Format: pbkdf2_sha256$<iterations>$<salt b64>$<hash b64>."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

ITERATIONS = 600_000
MIN_LENGTH = 8


def hash_password(password: str, iterations: int | None = None) -> str:
    iterations = iterations or ITERATIONS
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iterations))
        return hmac.compare_digest(dk, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def password_problem(password: str, username: str = "") -> str | None:
    """None when acceptable. Length over complexity rules (NIST SP 800-63B)."""
    if len(password) < MIN_LENGTH:
        return f"at least {MIN_LENGTH} characters"
    if len(password) > 256:
        return "at most 256 characters"
    if username and password.lower() == username.lower():
        return "must differ from the username"
    if password.lower() in {"password", "12345678", "123456789", "qwertyui", "admin123", "administrator"}:
        return "too common"
    return None
