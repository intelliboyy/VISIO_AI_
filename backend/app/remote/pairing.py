"""The QR code a phone scans: the current address and the pairing key. No password: the user still signs in."""
from __future__ import annotations

import base64
import json

import cv2
import numpy as np

PREFIX = "visiovms:"


def payload(url: str, key: bytes) -> str:
    data = {"v": 1, "u": url, "k": base64.urlsafe_b64encode(key).decode()}
    return PREFIX + base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()


def qr_png(text: str, module_px: int = 6) -> bytes:
    code = cv2.QRCodeEncoder.create().encode(text)
    code = cv2.copyMakeBorder(code, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)        # the quiet zone scanners need
    image = np.repeat(np.repeat(code, module_px, axis=0), module_px, axis=1)
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise ValueError("could not draw the QR code")
    return buf.tobytes()
