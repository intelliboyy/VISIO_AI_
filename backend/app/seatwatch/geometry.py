"""Pure geometry helpers for COCO-17 pose keypoints."""
from __future__ import annotations

import cv2
import numpy as np

L_SH, R_SH = 5, 6
L_HIP, R_HIP = 11, 12
L_KNEE, R_KNEE = 13, 14
L_ANK, R_ANK = 15, 16


def angle_deg(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> float:
    """Return the angle at b formed by vectors ba and bc."""
    ba, bc = a - b, c - b
    denom = np.linalg.norm(ba) * np.linalg.norm(bc) + 1e-9
    cosine = np.dot(ba, bc) / denom
    return float(np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0))))


def midpoint(kp: np.ndarray, i: int, j: int) -> np.ndarray:
    """Return the midpoint of two keypoints."""
    return (kp[i] + kp[j]) / 2.0


def point_in_polygon(point: np.ndarray, polygon_px: np.ndarray) -> bool:
    """Return whether a pixel point is inside or on a polygon."""
    result = cv2.pointPolygonTest(polygon_px.astype(np.float32), (float(point[0]), float(point[1])), False)
    return result >= 0


def to_pixels(polygon_norm: np.ndarray, width: int, height: int) -> np.ndarray:
    """Convert normalized polygon coordinates to pixel coordinates."""
    return polygon_norm * np.array([width, height], dtype=np.float32)
