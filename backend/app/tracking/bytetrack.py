"""ByteTrack multi-object tracker (Zhang et al., 2022), adapted to a variable analysis frame rate.

Why adapted: the scheduler gives each camera anything from ~0.5 to 10 analyses/s, so
* the Kalman filter is continuous-time (velocities per second, F and Q built from the real dt),
* lost tracks are kept for `lost_s` SECONDS (not frames),
* a third association stage matches by normalised centre distance, so a walker sampled at 2 fps
  (whose consecutive boxes may not overlap at all) keeps its ID.

Association order per update (ByteTrack's "BYTE" idea: low-score boxes are kept for a second pass):
  1. high-score dets  ↔ confirmed + lost tracks       (IoU of Kalman-predicted boxes, Hungarian)
  2. remaining high   ↔ remaining confirmed + lost      (centre distance / box height, size-ratio gate)
  3. low-score dets   ↔ remaining confirmed (active)    (IoU, stricter gate)
  4. remaining high   ↔ tentative tracks                (IoU, then centre distance)
  5. new tentative tracks from unmatched high dets ≥ new_track_thr; confirmed after `min_hits` hits.
Class gating: a person is never matched with a vehicle; car/truck/bus/motorcycle form one group (detectors
flip between them); the reported class is the majority vote over the track's life.
Output boxes are the DETECTOR boxes of this frame (the filter is used for association only).
Deterministic: same inputs → same IDs.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np
from scipy.optimize import linear_sum_assignment

VEHICLES = {"car", "truck", "bus", "motorcycle"}
INF = 1e6


def class_group(cls: str) -> str:
    return "vehicle" if cls in VEHICLES else cls


def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """a: (N,4), b: (M,4) xyxy → (N,M)."""
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(area_a[:, None] + area_b[None, :] - inter, 1e-12)


def xyxy_to_xyah(b: Sequence[float]) -> np.ndarray:
    w, h = b[2] - b[0], b[3] - b[1]
    return np.array([b[0] + w / 2, b[1] + h / 2, w / max(h, 1e-9), h], dtype=float)


def xyah_to_xyxy(m: np.ndarray) -> np.ndarray:
    cx, cy, a, h = m[:4]
    w = a * h
    return np.array([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2])


class KalmanXYAH:
    """Constant-velocity Kalman filter on (cx, cy, aspect, height), continuous time (units/second).
    Noise scales with the box height, as in DeepSORT/ByteTrack."""
    pos_std = 1 / 20          # measurement / position noise, fraction of height
    vel_std = 1.0             # velocity random walk, heights per second per √s (people accelerate)
    H = np.hstack([np.eye(4), np.zeros((4, 4))])
    HT = H.T.copy()
    I8 = np.eye(8)

    def initiate(self, z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        mean = np.concatenate([z, np.zeros(4)])
        h = z[3]
        std = [2 * self.pos_std * h, 2 * self.pos_std * h, 1e-2, 2 * self.pos_std * h,
               2.0 * h, 2.0 * h, 1e-4, 1.0 * h]               # unknown initial velocity: wide
        return mean, np.diag(np.square(std))

    def predict(self, mean: np.ndarray, cov: np.ndarray, dt: float) -> tuple[np.ndarray, np.ndarray]:
        dt = max(dt, 1e-3)
        F = self.I8.copy()
        F[0, 4] = F[1, 5] = F[2, 6] = F[3, 7] = dt         # = eye(4) * dt in the upper-right block
        h = mean[3]
        q_pos = (self.pos_std * h) ** 2 * dt
        q_vel = (self.vel_std * h) ** 2 * dt
        cov = F @ cov @ F.T
        cov[np.diag_indices(8)] += (q_pos, q_pos, 1e-4 * dt, q_pos, q_vel, q_vel, 1e-6 * dt, q_vel * 0.25)   # + diag(Q)
        return F @ mean, cov

    def update(self, mean: np.ndarray, cov: np.ndarray, z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        h = mean[3]
        R = np.diag(np.square([self.pos_std * h, self.pos_std * h, 1e-1, self.pos_std * h]))
        S = self.H @ cov @ self.HT + R
        K = cov @ self.HT @ np.linalg.inv(S)
        mean = mean + K @ (z - self.H @ mean)
        cov = (self.I8 - K @ self.H) @ cov
        return mean, cov


@dataclass
class Track:
    track_id: int
    mean: np.ndarray
    cov: np.ndarray
    state: str = "tentative"                 # tentative | confirmed | lost
    hits: int = 1
    score: float = 0.0
    bbox: list[float] = field(default_factory=list)
    classes: Counter = field(default_factory=Counter)
    last_ts: float = 0.0
    start_ts: float = 0.0
    group: str = ""
    trail: deque = field(default_factory=lambda: deque(maxlen=32))       # foot points (overlay trails)
    history: deque = field(default_factory=lambda: deque(maxlen=64))     # (ts, bbox) since the first detection

    @property
    def cls(self) -> str:
        return self.classes.most_common(1)[0][0]

    def predicted_bbox(self) -> np.ndarray:
        return xyah_to_xyxy(self.mean)


@dataclass
class ByteTracker:
    high_thr: float = 0.5
    low_thr: float = 0.1
    new_track_thr: float = 0.6
    iou_gate: float = 0.2            # stage 1: IoU ≥ 0.2
    low_iou_gate: float = 0.5        # stage 3: stricter for low-score boxes
    tentative_iou_gate: float = 0.3
    center_gate: float = 1.0         # stage 2: centre distance ≤ 1 × box height
    lost_s: float = 3.0
    min_hits: int = 2
    tentative_keep_s: float = 1.0   # a new track may miss one frame (≤ 1 s) before it is dropped
    tracks: list[Track] = field(default_factory=list)
    next_id: int = 1
    last_ts: float | None = None
    kf: KalmanXYAH = field(default_factory=KalmanXYAH)

    # ------------------------------------------------------------------ public
    def update(self, detections: list[dict[str, Any]], ts: float) -> list[dict[str, Any]]:
        """detections: [{"class", "conf", "bbox": [x1,y1,x2,y2] normalised}] at time ts (seconds).
        Returns the confirmed tracks updated in this frame: [{"track_id","class","conf","bbox","age_s","trail"}]."""
        dt = 0.0 if self.last_ts is None else max(0.0, ts - self.last_ts)
        self.last_ts = ts
        for t in self.tracks:
            t.mean, t.cov = self.kf.predict(t.mean, t.cov, dt)

        dets = [d for d in detections if d["conf"] >= self.low_thr]
        high = [i for i, d in enumerate(dets) if d["conf"] >= self.high_thr]
        low = [i for i, d in enumerate(dets) if d["conf"] < self.high_thr]
        pool = [t for t in self.tracks if t.state in ("confirmed", "lost")]
        matched_tracks: set[int] = set()

        # 1. high ↔ confirmed/lost by IoU
        pairs, high, rest = self._match_iou(pool, high, dets, self.iou_gate)
        self._apply(pairs, dets, ts, matched_tracks)
        # 2. remaining high ↔ remaining confirmed/lost by centre distance (low-fps fallback)
        pairs, high, rest = self._match_center(rest, high, dets)
        self._apply(pairs, dets, ts, matched_tracks)
        # 3. low ↔ remaining ACTIVE confirmed by IoU (BYTE: keep tracks alive through low-score frames)
        active = [t for t in rest if t.state == "confirmed"]
        pairs, _, _ = self._match_iou(active, low, dets, self.low_iou_gate)
        self._apply(pairs, dets, ts, matched_tracks)
        # 4. remaining high ↔ tentative tracks
        tentative = [t for t in self.tracks if t.state == "tentative"]
        pairs, high, unmatched_tentative = self._match_iou(tentative, high, dets, self.tentative_iou_gate)
        self._apply(pairs, dets, ts, matched_tracks)
        # a new track has no velocity yet: at low fps its 2nd box may not overlap the 1st → centre distance too
        pairs, high, unmatched_tentative = self._match_center(unmatched_tentative, high, dets)
        self._apply(pairs, dets, ts, matched_tracks)
        # tentative tracks must be confirmed soon: drop the unmatched ones older than tentative_keep_s
        dropped = {t.track_id for t in unmatched_tentative if ts - t.last_ts > self.tentative_keep_s}
        # 5. new tentative tracks
        for i in high:
            if dets[i]["conf"] >= self.new_track_thr:
                self._new_track(dets[i], ts)
        # lost bookkeeping
        survivors = []
        for t in self.tracks:
            if t.track_id in dropped:
                continue
            if t.track_id not in matched_tracks and t.state == "confirmed" and t.last_ts < ts:
                t.state = "lost"
            if t.state == "lost" and ts - t.last_ts > self.lost_s:
                continue
            survivors.append(t)
        self.tracks = survivors
        return [self._out(t, ts) for t in self.tracks if t.state == "confirmed" and t.last_ts == ts]

    def active_ids(self) -> set[int]:
        return {t.track_id for t in self.tracks if t.state in ("confirmed", "lost")}

    # ------------------------------------------------------------------ internals
    def _cost_mask(self, tracks: list[Track], idx: list[int], dets: list[dict[str, Any]]) -> np.ndarray:
        return np.array([[0.0 if t.group == class_group(dets[i]["class"]) else INF for i in idx] for t in tracks]).reshape(len(tracks), len(idx))

    def _hungarian(self, cost: np.ndarray, limit: float) -> list[tuple[int, int]]:
        if cost.size == 0:
            return []
        rows, cols = linear_sum_assignment(cost)
        return [(int(r), int(c)) for r, c in zip(rows, cols) if cost[r, c] <= limit]

    def _match_iou(self, tracks: list[Track], idx: list[int], dets: list[dict[str, Any]], gate: float):
        if not tracks or not idx:
            return [], idx, tracks
        boxes_t = np.array([t.predicted_bbox() for t in tracks])
        boxes_d = np.array([dets[i]["bbox"] for i in idx], dtype=float)
        iou = iou_matrix(boxes_t, boxes_d)
        # Observation-centric recovery (OC-SORT idea): a LOST track is also compared with its last OBSERVED box.
        # The Kalman prediction keeps extrapolating motion during an occlusion; a person who stopped while
        # unseen reappears where they were last seen, not where the filter thinks they walked to.
        lost = [k for k, t in enumerate(tracks) if t.state == "lost"]
        if lost:
            last = np.array([tracks[k].bbox for k in lost], dtype=float)
            iou[lost] = np.maximum(iou[lost], iou_matrix(last, boxes_d))
        cost = 1.0 - iou + self._cost_mask(tracks, idx, dets)
        pairs = self._hungarian(cost, 1.0 - gate)
        used_t, used_d = {r for r, _ in pairs}, {c for _, c in pairs}
        return ([(tracks[r], idx[c]) for r, c in pairs], [i for k, i in enumerate(idx) if k not in used_d],
                [t for k, t in enumerate(tracks) if k not in used_t])

    def _match_center(self, tracks: list[Track], idx: list[int], dets: list[dict[str, Any]]):
        if not tracks or not idx:
            return [], idx, tracks
        cost = np.full((len(tracks), len(idx)), INF)
        for r, t in enumerate(tracks):
            p = t.mean
            for c, i in enumerate(idx):
                z = xyxy_to_xyah(dets[i]["bbox"])
                ratio = z[3] / max(p[3], 1e-9)
                if not 0.6 <= ratio <= 1.67 or t.group != class_group(dets[i]["class"]):
                    continue
                dist = float(np.hypot(z[0] - p[0], z[1] - p[1])) / max(p[3], z[3])
                if t.state == "lost":                                  # observation-centric: last seen position too
                    o = xyxy_to_xyah(t.bbox)
                    dist = min(dist, float(np.hypot(z[0] - o[0], z[1] - o[1])) / max(o[3], z[3]))
                if dist <= self.center_gate:
                    cost[r, c] = dist
        pairs = self._hungarian(cost, self.center_gate)
        used_t, used_d = {r for r, _ in pairs}, {c for _, c in pairs}
        return ([(tracks[r], idx[c]) for r, c in pairs], [i for k, i in enumerate(idx) if k not in used_d],
                [t for k, t in enumerate(tracks) if k not in used_t])

    def _apply(self, pairs: list[tuple[Track, int]], dets: list[dict[str, Any]], ts: float, matched: set[int]) -> None:
        for t, i in pairs:
            d = dets[i]
            t.mean, t.cov = self.kf.update(t.mean, t.cov, xyxy_to_xyah(d["bbox"]))
            t.hits += 1
            t.score, t.bbox, t.last_ts = d["conf"], list(d["bbox"]), ts
            t.classes[d["class"]] += 1
            t.trail.append(((d["bbox"][0] + d["bbox"][2]) / 2, d["bbox"][3]))
            t.history.append((ts, list(d["bbox"])))
            if t.state == "lost" or (t.state == "tentative" and t.hits >= self.min_hits):
                t.state = "confirmed"
            matched.add(t.track_id)

    def _new_track(self, d: dict[str, Any], ts: float) -> None:
        mean, cov = self.kf.initiate(xyxy_to_xyah(d["bbox"]))
        t = Track(self.next_id, mean, cov, score=d["conf"], bbox=list(d["bbox"]), last_ts=ts, start_ts=ts,
                  group=class_group(d["class"]))
        t.classes[d["class"]] += 1
        t.trail.append(((d["bbox"][0] + d["bbox"][2]) / 2, d["bbox"][3]))
        t.history.append((ts, list(d["bbox"])))
        if self.min_hits <= 1:
            t.state = "confirmed"
        self.next_id += 1
        self.tracks.append(t)

    @staticmethod
    def _out(t: Track, ts: float) -> dict[str, Any]:
        return {"track_id": t.track_id, "class": t.cls, "conf": t.score, "bbox": t.bbox,
                "age_s": round(ts - t.start_ts, 3), "trail": [list(p) for p in t.trail],
                "history": list(t.history)}
