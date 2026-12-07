"""E-mail address checks shared by departments and the SMTP settings. Pure functions, no I/O."""
from __future__ import annotations

import re
from email.utils import parseaddr
from typing import Any

MAX_ADDRESS = 254
STRICT = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def has_control_chars(value: str) -> bool:
    """CR, LF or any other control character (header-injection material)."""
    return bool(CONTROL.search(value))


def normalize_email(value: Any) -> str | None:
    """The lowercase address when `value` is a plain, valid address; else None (display names are not accepted)."""
    if not isinstance(value, str):
        return None
    addr = value.strip()
    if not addr or len(addr) > MAX_ADDRESS or has_control_chars(addr) or not STRICT.match(addr):
        return None
    name, parsed = parseaddr(addr)
    if name or parsed != addr or any(c in addr for c in '<>,;"()[]\\'):
        return None
    return addr.lower()


def clean_email_list(values: Any, limit: int = 20) -> list[str]:
    """Validated, lowercase, de-duplicated (order kept) addresses; ValueError with a user-facing message otherwise."""
    if not isinstance(values, list):
        raise ValueError("must be a list of e-mail addresses")
    out: list[str] = []
    for raw in values:
        addr = normalize_email(raw)
        if addr is None:
            raise ValueError(f"not a valid e-mail address: {str(raw)[:60]!r}")
        if addr not in out:
            out.append(addr)
    if len(out) > limit:
        raise ValueError(f"at most {limit} addresses")
    return out
