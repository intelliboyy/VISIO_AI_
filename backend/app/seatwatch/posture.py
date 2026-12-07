"""Pure rule-based seated/standing posture classification."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

import numpy as np

from .geometry import L_ANK, L_HIP, L_KNEE, L_SH, R_ANK, R_HIP, R_KNEE, R_SH, angle_deg, midpoint


@dataclass
class PostureCfg:
    kp_conf: float = 0.4
    stand_knee_angle: float = 150.0
    sit_knee_angle: float = 125.0
    stand_gap: float = 0.9
    sit_gap: float = 0.6
    min_torso_px: float = 8.0


def classify_posture(
    kp: np.ndarray,
    kc: np.ndarray,
    frame_hw: tuple[int, int],
    cfg: PostureCfg,
    shoulder_y_range: Optional[Sequence[float]] = None,
) -> Optional[bool]:
    """Return True=sitting, False=standing, or None for unknown posture."""
    threshold = cfg.kp_conf
    if min(kc[L_SH], kc[R_SH]) < threshold:
        return None
    shoulder = midpoint(kp, L_SH, R_SH)

    # at a desk one hip is often hidden: shoulders + ONE confident hip are enough for the torso length
    hips_ok = [i for i in (L_HIP, R_HIP) if kc[i] >= threshold]
    if not hips_ok:
        return _shoulder_fallback(shoulder, frame_hw, shoulder_y_range)
    hip = midpoint(kp, L_HIP, R_HIP) if len(hips_ok) == 2 else kp[hips_ok[0]]
    torso = float(np.linalg.norm(shoulder - hip))
    if torso < cfg.min_torso_px:
        return None

    sides = [side for side in ((L_HIP, L_KNEE, L_ANK), (R_HIP, R_KNEE, R_ANK)) if side[0] in hips_ok]
    hip_i, knee_i, ankle_i = max(sides, key=lambda side: min(kc[side[0]], kc[side[1]], kc[side[2]]))

    if min(kc[hip_i], kc[knee_i], kc[ankle_i]) >= threshold:
        knee_angle = angle_deg(kp[hip_i], kp[knee_i], kp[ankle_i])
        gap = (kp[knee_i][1] - kp[hip_i][1]) / torso
        if knee_angle >= cfg.stand_knee_angle and gap >= cfg.stand_gap:
            return False
        if knee_angle <= cfg.sit_knee_angle and gap <= cfg.sit_gap:
            return True
        return None

    if min(kc[hip_i], kc[knee_i]) >= threshold:
        gap = (kp[knee_i][1] - kp[hip_i][1]) / torso
        if gap <= cfg.sit_gap:
            return True
        if gap >= 1.0:
            return False
        return None

    return _shoulder_fallback(shoulder, frame_hw, shoulder_y_range)


def _shoulder_fallback(
    shoulder: np.ndarray, frame_hw: tuple[int, int], shoulder_y_range: Optional[Sequence[float]]
) -> Optional[bool]:
    """Legs hidden by the desk: compare the shoulder height with the seat's calibrated seated range, if known."""
    if shoulder_y_range is not None:
        low, high = float(shoulder_y_range[0]), float(shoulder_y_range[1])
        shoulder_y = float(shoulder[1]) / frame_hw[0]
        margin = 0.03
        if low - margin <= shoulder_y <= high + margin:
            return True
        if shoulder_y < low - margin:
            return False
    return None
