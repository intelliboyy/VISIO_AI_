"""Built-in fire / smoke detector (no trained model): colour + shape + temporal change. Used when no fire/smoke ONNX
model is installed (`fire_smoke_model.get_fire_smoke_detector`). Lower accuracy than a trained model — labelled so.

Calibrated on the user's clips (match flames among skin and orange cardboard; a grey-scale drone shot of a chimney
plume) and checked against clips with no fire (plaza with cones/tape/yellow cloth, dog, meeting, office):

Fire = all three of
  * colour: an over-exposed white-yellow CORE (R ≥ 245, G ≥ 225, R−B ≥ 35 — skin and cardboard rarely saturate green)
    with an orange RIM around it (YCbCr: Y ≥ 140, Cr−Cb ≥ 60). Plain "bright orange" floods skin and cardboard;
  * shape: a compact blob (short side ≥ 0.3 × long side) — a lit-up thin matchstick is not a flame;
  * LOCAL flicker: the flame box changed since the previous analysed frame (mean |Δ| ≥ FIRE_FLICKER) and clearly more
    than the ring around it (≥ FIRE_LOCAL_RATIO ×) — static cones/tape never flicker, and objects carried through the
    picture (or a camera move) change their surroundings as much as themselves; a flame flickers more than its scene;
  * non-rigid: no small shift of the previous frame reproduces the box (residual ≥ FIRE_NONRIGID) — match heads, wood
    and fingertips carried by a hand only MOVE, a flame changes shape;
  * continuity: it was already a candidate near the same place in the previous frame — a static orange object that is
    hidden and revealed by people walking past (plaza cone) changes only because of the occlusion, never both times.
Smoke = bright, low-saturation, smooth (low local contrast) pixels that KEEP changing at the same place: a per-pixel
running rate of change (EMA over ~5 analysed frames, aligned with phase correlation for small camera shake) must stay
≥ SMOKE_PERSIST — a churning plume does, the trail of a person walking past does not (it changes once); cleaned
regions of sufficient size that do not touch the top edge (sky).
Limits (measured, see backend/README): a moving camera with parallax (drone footage) or a colourless plume that changes
little between frames is NOT reliably detected — that needs a trained model.
One instance per camera (keeps the previous frame); frames are analysed at ANALYSIS_WIDTH.
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

ANALYSIS_WIDTH = 320
MAX_CONF = 0.8               # heuristic evidence never claims trained-model confidence: no "fast path" alert, the full
                             # persistence rule (min_persistence_s, hit ratio) always applies
FIRE_FLICKER = 6.0           # mean absolute grey change inside the flame box between analysed frames
FIRE_LOCAL_RATIO = 1.5       # …and at least this × the change in the ring around the box
FIRE_NONRIGID = 0.008        # best rigid-shift match residual (SQDIFF_NORMED) — a flame changes SHAPE, a carried object
                             # only moves (measured on the match clip: false candidates median 0.002, flame frames 0.009)
FIRE_SEARCH = 24             # px search window for the rigid match (at ANALYSIS_WIDTH)
FIRE_MIN_AREA = 4            # px at ANALYSIS_WIDTH
SMOKE_MIN_AREA = 0.002       # fraction of the frame
SMOKE_CHANGE = 10            # grey levels (after alignment)
SMOKE_MIN_V = 150
SMOKE_MAX_S = 45
SMOKE_MAX_TEXTURE = 18.0     # local std-dev (7×7) of a smooth plume
SMOKE_PERSIST = 0.5          # per-pixel share of recent frames that changed (EMA, alpha SMOKE_EMA)
SMOKE_EMA = 0.25


def fire_candidates(bgr: np.ndarray) -> np.ndarray:
    """Core pixels with an orange rim nearby (uint8 mask)."""
    b, g, r = (c.astype(np.int16) for c in cv2.split(bgr))
    core = ((r >= 245) & (g >= 225) & ((r - b) >= 35)).astype(np.uint8)
    if not core.any():
        return core
    y, cr, cb = (c.astype(np.int16) for c in cv2.split(cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)))
    rim = ((y >= 140) & ((cr - cb) >= 60)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(core)
    out = np.zeros_like(core)
    kernel = np.ones((9, 9), np.uint8)
    for i in range(1, n):
        x, yy, w, h, area = st[i]
        pad = 6
        ys, xs = slice(max(0, yy - pad), yy + h + pad), slice(max(0, x - pad), x + w + pad)
        comp = (lab[ys, xs] == i).astype(np.uint8)
        ring = cv2.dilate(comp, kernel) & (1 - comp)
        if ring.sum() and (rim[ys, xs] & ring).sum() >= max(3, 0.15 * ring.sum()):
            out[ys, xs] |= comp
    return out


class ClassicFireSmoke:
    """Stateful per camera (previous frame for flicker / smoke change)."""

    name = "classic-colour-motion"

    def __init__(self) -> None:
        self.prev: np.ndarray | None = None          # previous grey frame at ANALYSIS_WIDTH
        self.persist: np.ndarray | None = None       # per-pixel running rate of "smoke-like change"
        self.prev_cand: np.ndarray | None = None     # fire candidates of the previous frame (dilated)

    def detect(self, frame: np.ndarray, score_thr: float = 0.1) -> list[dict[str, Any]]:
        h0, w0 = frame.shape[:2]
        scale = ANALYSIS_WIDTH / w0
        small = cv2.resize(frame, (ANALYSIS_WIDTH, max(1, round(h0 * scale))), interpolation=cv2.INTER_AREA)
        H, W = small.shape[:2]
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        prev, self.prev = self.prev, gray
        if prev is None or prev.shape != gray.shape:
            return []                                  # need two frames: flicker and change are temporal
        # align previous → current (camera pan / drone motion), then the change image
        (dx, dy), _ = cv2.phaseCorrelate(prev.astype(np.float32), gray.astype(np.float32))
        aligned = cv2.warpAffine(prev, np.float32([[1, 0, dx], [0, 1, dy]]), (W, H), borderMode=cv2.BORDER_REPLICATE)
        change = cv2.absdiff(cv2.GaussianBlur(gray, (3, 3), 0), cv2.GaussianBlur(aligned, (3, 3), 0))
        dets: list[dict[str, Any]] = []

        # ---- fire
        cand = fire_candidates(small)
        prev_cand = self.prev_cand
        self.prev_cand = cv2.dilate(cand, np.ones((2 * FIRE_SEARCH // 3 + 1,) * 2, np.uint8)) if cand.any() else None
        if cand.any() and prev_cand is not None and prev_cand.shape == cand.shape:
            cand = cv2.dilate(cand, np.ones((3, 3), np.uint8))
            n, lab, st, _ = cv2.connectedComponentsWithStats(cand)
            for i in range(1, n):
                x, y, w, h, area = st[i]
                if area < FIRE_MIN_AREA or min(w, h) < 0.3 * max(w, h):
                    continue
                pad = max(2, int(0.5 * max(w, h)))
                x1, y1, x2, y2 = max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad)
                flicker = float(change[y1:y2, x1:x2].mean())
                rx1, ry1, rx2, ry2 = max(0, x1 - 2 * pad), max(0, y1 - 2 * pad), min(W, x2 + 2 * pad), min(H, y2 + 2 * pad)
                outer = change[ry1:ry2, rx1:rx2].astype(np.float64)
                ring = (outer.sum() - change[y1:y2, x1:x2].sum()) / max(outer.size - (y2 - y1) * (x2 - x1), 1)
                if flicker < FIRE_FLICKER or flicker < FIRE_LOCAL_RATIO * ring:
                    continue
                sx1, sy1 = max(0, x1 - FIRE_SEARCH), max(0, y1 - FIRE_SEARCH)
                sx2, sy2 = min(W, x2 + FIRE_SEARCH), min(H, y2 + FIRE_SEARCH)
                rigid = float(cv2.matchTemplate(prev[sy1:sy2, sx1:sx2], gray[y1:y2, x1:x2], cv2.TM_SQDIFF_NORMED).min())
                if rigid < FIRE_NONRIGID:
                    continue
                if not prev_cand[y:y + h, x:x + w].any():
                    continue                           # was not a flame candidate here one frame ago
                conf = min(MAX_CONF, 0.5 + 0.02 * flicker + 0.01 * area)
                if conf >= score_thr:
                    dets.append({"class": "fire", "class_id": 0, "conf": round(conf, 3),
                                 "bbox": [round(x1 / W, 4), round(y1 / H, 4), round(x2 / W, 4), round(y2 / H, 4)],
                                 "feat": {"color_ratio": 1.0, "flicker": round(flicker, 1), "nonrigid": round(rigid, 4)}})

        # ---- smoke
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        f = gray.astype(np.float32)
        texture = np.sqrt(np.maximum(cv2.blur(f * f, (7, 7)) - cv2.blur(f, (7, 7)) ** 2, 0))
        looks = (hsv[..., 2] >= SMOKE_MIN_V) & (hsv[..., 1] <= SMOKE_MAX_S) & (texture <= SMOKE_MAX_TEXTURE)
        hit = (looks & (change >= SMOKE_CHANGE)).astype(np.float32)
        persist = self.persist if self.persist is not None and self.persist.shape == hit.shape else np.zeros_like(hit)
        persist = cv2.warpAffine(persist, np.float32([[1, 0, dx], [0, 1, dy]]), (W, H))     # follow small camera shake
        self.persist = (1 - SMOKE_EMA) * persist + SMOKE_EMA * hit
        mask = (looks & (self.persist >= SMOKE_PERSIST)).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(mask)
        for i in range(1, n):
            x, y, w, h, area = st[i]
            if area < SMOKE_MIN_AREA * W * H or y <= 1 or w > 0.6 * W:
                continue                               # too small / touches the top edge (sky) / frame-wide (light change)
            comp = lab[y:y + h, x:x + w] == i
            strength = float(change[y:y + h, x:x + w][comp].mean())
            conf = min(MAX_CONF, 0.4 + 0.015 * strength + 0.5 * area / (W * H))
            if conf >= score_thr:
                dets.append({"class": "smoke", "class_id": 1, "conf": round(conf, 3),
                             "bbox": [round(x / W, 4), round(y / H, 4), round((x + w) / W, 4), round((y + h) / H, 4)],
                             "feat": {"change": round(strength, 1)}})
        dets.sort(key=lambda d: d["conf"], reverse=True)
        return dets
