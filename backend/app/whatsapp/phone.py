"""Phone numbers: E.164 digits without '+' (the form Whatomate uses), masking for logs, and a log filter that masks
numbers in third-party log lines (httpx logs request URLs, and the contact search puts the number in the query)."""
from __future__ import annotations

import logging
import re

_SEPARATORS = re.compile(r"[\s\-().]")
_PHONE_IN_TEXT = re.compile(r"(?<!\d)\+?\d{8,15}(?!\d)")
MIN_DIGITS, MAX_DIGITS = 8, 15


class PhoneError(ValueError):
    pass


def normalize_phone(raw: str) -> str:
    """'+91 98123-45678' / '0091…' / '919812345678' -> '919812345678'. The country code is required."""
    text = _SEPARATORS.sub("", str(raw or "").strip())
    if text.startswith("+"):
        text = text[1:]
    elif text.startswith("00"):
        text = text[2:]
    if not text.isdigit() or not MIN_DIGITS <= len(text) <= MAX_DIGITS or text[0] == "0":
        raise PhoneError("phone number must be in international format, e.g. +919812345678")
    return text


def mask_phone(phone: str) -> str:
    """'919812345678' -> '+91******5678'. Safe to log."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if len(digits) < 7:
        return "+" + "*" * len(digits)
    return f"+{digits[:2]}{'*' * (len(digits) - 6)}{digits[-4:]}"


def redact_phones(text: str) -> str:
    return _PHONE_IN_TEXT.sub(lambda m: mask_phone(m.group()), text)


class RedactPhones(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 — a malformed record is left to the logging module
            return True
        redacted = redact_phones(message)
        if redacted != message:
            record.msg, record.args = redacted, None
        return True


_FILTER = RedactPhones()


def install_log_redaction(*logger_names: str) -> None:
    """Idempotent: attaches the masking filter to the named loggers (default: httpx, which logs every request URL)."""
    for name in logger_names or ("httpx",):
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
