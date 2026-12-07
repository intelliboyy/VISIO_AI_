"""Vehicle & person counting (contract §B, architecture §4): detector → ByteTrack → line-crossing state machine → aggregator.

Geometry (all normalised to the full frame, y pointing DOWN as on screen):
* signed distance d(p) = cross(p2 − p1, p − p1) / |p2 − p1|.  d < 0 ⇔ p is on the LEFT of the vector p1→p2 as seen on
  screen (for p1→p2 pointing right, "left" is up), d > 0 ⇔ RIGHT.
* `in_direction: left_to_right` ⇒ moving from the left side to the right side is IN (the editor draws that arrow).
Crossing state machine per (track, line) — spec: "use direction from the track's previous positions, not a single frame":
* the presence point is the foot point (bottom-centre of the box: ground contact);
* side = −1 / +1 only when |d| > max(debounce_px_norm, 0.2 × box height) (hysteresis band, scales with the object's
  size like detector jitter does); inside the band the previous side is kept — swaying on the line or touching it and
  turning back is not a crossing;
* a crossing happens when the side flips AND the movement from the last point held on the old side (the anchor) to the
  current point intersects the line SEGMENT (walking round the end of a line is not a crossing);
* a new track replays its tracker history first, so a crossing made before the track was confirmed still counts.
Counting rules:
* `count_once_per_track` (default FALSE — deviation from contract §B, see CONTRACT_ISSUES.md): every crossing counts
  (a vehicle that crosses and reverses ⇒ IN 1 + OUT 1, net 0); jitter on the line is already stopped by the hysteresis
  band and the segment rule. true: a track is counted at most once per line (one-way gates). Measured on vtest.avi
  (27 hand-verified crossings, people walking back and forth): true → recall 52 %, false → recall 96 %, precision 93 %,
  because "once" drops every repeat crossing and every person who inherits an already-counted ID in a group.
* `count_mode` in | out | both filters directions; a filtered crossing does not use up the track's single count.
* class = majority vote over the track's life (tracker). If the vote changes after the count (car ↔ truck flips) the
  per-class counter is moved to the new class; IN/OUT totals never change.
* counters reset at `daily_reset` (local time HH:MM, null = never).
Events: `count_increment` (severity info), batched per line: the first crossing of a window creates the event (snapshot of
that crossing), later crossings update it (at most every FLUSH_S), the window closes after BATCH_S. Per-crossing records go
out in `metrics["crossings"]` for the per-minute aggregate store (app/counts.py).
All timing uses frame timestamps → deterministic replays.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from ..tracking.bytetrack import ByteTracker
from .algorithm_base import AlgoOutput, Algorithm, VEHICLES, ValidationIssue, ui

DIRECTIONS = ("left_to_right", "right_to_left")
COUNT_MODES = ("in", "out", "both")
VEHICLE_CLASSES = ["car", "truck", "bus", "motorcycle"]
BATCH_S = 60.0          # one event per line per minute at most ("count_increment batched; aggregate every 60 s")
FLUSH_S = 10.0          # how often an open batch event is updated with new crossings
FORGET_S = 30.0         # per-track line state is dropped after this long unseen
MIN_LINE_LEN = 0.02
# Hysteresis band = max(debounce_px_norm, BAND_OF_HEIGHT × box height): foot-point jitter of a real detector scales
# with the object's size on screen (a standing person's box bottom moves ~5–10 % of its height between frames).
BAND_OF_HEIGHT = 0.2


def line_defaults() -> dict[str, Any]:
    return {"name": "", "in_direction": "left_to_right", "classes": ["person", *VEHICLE_CLASSES],
            "count_mode": "both", "count_once_per_track": False}


DEFAULT_LINE = {"line_id": "MID-LINE", "name": "Middle of frame", "p1": [0.0, 0.5], "p2": [1.0, 0.5], "default": True}


# ------------------------------------------------------------------ geometry (pure)
def signed_distance(p: tuple[float, float], p1: list[float], p2: list[float]) -> float:
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    length = (dx * dx + dy * dy) ** 0.5
    return (dx * (p[1] - p1[1]) - dy * (p[0] - p1[0])) / max(length, 1e-12)


def crossing_param(a: tuple[float, float], b: tuple[float, float], p1: list[float], p2: list[float]) -> float:
    """a and b lie on opposite sides of the infinite line: where along p1→p2 (0..1 = on the segment) does a→b cross it?"""
    da, db = signed_distance(a, p1, p2), signed_distance(b, p1, p2)
    f = da / (da - db)
    ix, iy = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    return ((ix - p1[0]) * dx + (iy - p1[1]) * dy) / max(dx * dx + dy * dy, 1e-12)


def foot(bbox: list[float]) -> tuple[float, float]:
    return ((bbox[0] + bbox[2]) / 2, bbox[3])


def period_start(ts: float, reset: str | None) -> float:
    """Most recent local time HH:MM at or before ts (daily counter reset); 0 when resets are disabled."""
    if not reset:
        return 0.0
    h, m = (int(v) for v in reset.split(":"))
    now = dt.datetime.fromtimestamp(ts)
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if start > now:
        start -= dt.timedelta(days=1)
    return start.timestamp()


def _hhmm_ok(value: Any) -> bool:
    try:
        h, m = str(value).split(":")
        return 0 <= int(h) <= 23 and 0 <= int(m) <= 59 and len(m) == 2
    except ValueError:
        return False


# ------------------------------------------------------------------ state
@dataclass
class LineTrack:
    side: int = 0                                   # last definite side (−1 left, +1 right, 0 unknown)
    anchor: tuple[float, float] | None = None       # last point held on that side
    counted: list[list[str]] = field(default_factory=list)   # [[direction, class], …]
    last_ts: float = 0.0


@dataclass
class Batch:
    key: str
    start: float
    last_flush: float
    in_: int = 0
    out: int = 0
    by_class: dict[str, dict[str, int]] = field(default_factory=dict)
    crossings: list[dict[str, Any]] = field(default_factory=list)
    dirty: bool = False


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    tracker: ByteTracker
    lt: dict[tuple[int, str], LineTrack] = field(default_factory=dict)
    counts: dict[str, dict[str, Any]] = field(default_factory=dict)
    batches: dict[str, Batch] = field(default_factory=dict)
    period: float | None = None
    frames: int = 0
    seeded: bool = False


def empty_counts() -> dict[str, Any]:
    return {"in": 0, "out": 0, "by_class": {}}


def bump(counts: dict[str, Any], direction: str, cls: str, n: int, total: bool = True) -> None:
    if total:
        counts[direction] += n
    row = counts["by_class"].setdefault(cls, {"in": 0, "out": 0})
    row[direction] += n
    if row["in"] == 0 and row["out"] == 0:
        del counts["by_class"][cls]


class LineCountingAlgorithm(Algorithm):
    id = "line_counting"
    name = "Vehicle & Person Counting"
    editor = "counting_line"
    description = "Counts people and vehicles crossing a directional line, per class (IN / OUT)."
    required_classes = ["person", *VEHICLE_CLASSES]
    required_models = ["yolox"]
    typical_fps = 8.0
    needs_spatial_config = True
    overlay_kinds = ["lines", "objects"]
    caveats = ["Needs ≥ 5 analysed fps for vehicles at gate speed; people at walking pace count reliably from ~2 fps.",
               "A track is counted when its foot point crosses the line segment; objects that only touch the line are not counted.",
               "Very long occlusions (> 3 s) can split a track; a split never double-counts but the hidden crossing may be missed."]
    # set by the app (main.py): (session_id, camera_id, since_ts) → {line_id: counts} — restores counters after a restart
    restore: Callable[[str, str, float], dict[str, dict[str, Any]]] | None = None

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, "lines": [], "min_confidence": 0.4, "daily_reset": "00:00", "debounce_px_norm": 0.01,
                **{k: v for k, v in line_defaults().items() if k != "name"}}     # shared line settings shown in the UI

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            # shared line settings (applied to every line that does not set them; no line = middle of the frame)
            "classes": {"type": "array", "items": {"type": "string"}, "minItems": 1, **ui("Count", essential=True, order=1, presets=[{"label": "People", "value": ["person"]}, {"label": "People + vehicles", "value": ["person", *VEHICLES]}, {"label": "Vehicles", "value": list(VEHICLES)}])},
            "in_direction": {"enum": list(DIRECTIONS), **ui("IN means", essential=True, order=2,
                                                            labels={"left_to_right": "Moving down", "right_to_left": "Moving up"},
                                                            help="For the middle-of-frame line. A drawn line has its own direction (flip it in the line editor).")},
            "count_mode": {"enum": list(COUNT_MODES), **ui("Count", order=10, labels={"both": "IN and OUT", "in": "IN only", "out": "OUT only"})},
            "count_once_per_track": {"type": "boolean", **ui("Count each person/vehicle only once", order=11, help="For one-way gates: ignores people walking back.")},
            "daily_reset": {"type": ["string", "null"], "pattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$", **ui("Reset counters daily at", order=12, widget="time")},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Minimum confidence", order=13)},
            "debounce_px_norm": {"type": "number", "minimum": 0, "maximum": 0.1},
            "lines": {"type": "array", "items": {"type": "object", "required": ["line_id", "p1", "p2"], "properties": {
                "line_id": {"type": "string"}, "name": {"type": "string"}, "p1": point, "p2": point,
                "in_direction": {"enum": list(DIRECTIONS)}, "classes": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "count_mode": {"enum": list(COUNT_MODES)}, "count_once_per_track": {"type": "boolean"}}}}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        """Fill defaults. No line drawn ⇒ a horizontal line across the middle of the frame (IN = moving down the
        picture). Top-level line settings (classes, in_direction, count_mode, count_once_per_track) apply to every line
        that does not set them — "same for all cameras until changed"."""
        shared = {k: cfg[k] for k in line_defaults() if k in cfg and k != "name"}
        lines = [ln for ln in cfg.get("lines") or [] if isinstance(ln, dict)] or [dict(DEFAULT_LINE)]
        base = {"min_confidence": 0.4, "daily_reset": "00:00", "debounce_px_norm": 0.01}
        return {**base, **cfg, "lines": [{**line_defaults(), **shared, **ln} for ln in lines]}

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        from ..inference.yolox import COCO_CLASSES
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        if not num(cfg["min_confidence"]) or not 0.05 <= cfg["min_confidence"] <= 0.99:
            issues.append(ValidationIssue("config.min_confidence", "must be between 0.05 and 0.99"))
        if not num(cfg["debounce_px_norm"]) or not 0 <= cfg["debounce_px_norm"] <= 0.1:
            issues.append(ValidationIssue("config.debounce_px_norm", "must be 0..0.1"))
        if cfg["daily_reset"] is not None and not _hhmm_ok(cfg["daily_reset"]):
            issues.append(ValidationIssue("config.daily_reset", "must be HH:MM or null"))
        seen: set[str] = set()
        for i, ln in enumerate(cfg["lines"]):
            p = f"config.lines[{i}]"
            lid = ln.get("line_id")
            if not isinstance(lid, str) or not lid.strip():
                issues.append(ValidationIssue(f"{p}.line_id", "required"))
            elif lid in seen:
                issues.append(ValidationIssue(f"{p}.line_id", f"duplicate line id {lid}"))
            seen.add(str(lid))
            pts_ok = True
            for key in ("p1", "p2"):
                pt = ln.get(key)
                if not (isinstance(pt, (list, tuple)) and len(pt) == 2 and all(num(v) and 0 <= v <= 1 for v in pt)):
                    issues.append(ValidationIssue(f"{p}.{key}", "must be [x, y] with 0 ≤ x, y ≤ 1"))
                    pts_ok = False
            if pts_ok and ((ln["p2"][0] - ln["p1"][0]) ** 2 + (ln["p2"][1] - ln["p1"][1]) ** 2) ** 0.5 < MIN_LINE_LEN:
                issues.append(ValidationIssue(f"{p}.p2", "line is too short"))
            if ln.get("in_direction") not in DIRECTIONS:
                issues.append(ValidationIssue(f"{p}.in_direction", f"must be one of {', '.join(DIRECTIONS)}"))
            if ln.get("count_mode") not in COUNT_MODES:
                issues.append(ValidationIssue(f"{p}.count_mode", f"must be one of {', '.join(COUNT_MODES)}"))
            if not isinstance(ln.get("count_once_per_track"), bool):
                issues.append(ValidationIssue(f"{p}.count_once_per_track", "must be true or false"))
            classes = ln.get("classes")
            if not isinstance(classes, list) or not classes:
                issues.append(ValidationIssue(f"{p}.classes", "select at least one class"))
            else:
                unknown = [c for c in classes if c not in COCO_CLASSES]
                if unknown:
                    hint = " (forklift needs a custom-trained detector)" if "forklift" in unknown else ""
                    issues.append(ValidationIssue(f"{p}.classes", f"not detectable by the current model: {', '.join(map(str, unknown))}{hint}"))
        return issues

    # --- inference ---
    def target_class_ids(self, cfg: dict[str, Any]) -> set[int]:
        from ..inference.yolox import class_ids_for
        return class_ids_for(sorted({c for ln in self.resolved(cfg)["lines"] for c in ln["classes"]}))

    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        return get_detector().detect(frame, class_ids=self.target_class_ids(cfg), score_thr=0.1)   # low boxes feed ByteTrack stage 3

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        return max(0.005, (detector_warm_ms() or 100.0) / 1000.0)

    # --- state ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        cfg = self.resolved(cfg)
        conf = float(cfg["min_confidence"])
        tracker = ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=max(conf, 0.5), lost_s=3.0)
        return CameraState(camera_id, cfg, tracker, counts={ln["line_id"]: empty_counts() for ln in cfg["lines"]})

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        """Hot-apply. Lines whose geometry/direction changed restart (their sides and counts are no longer
        comparable); unchanged lines keep counts and per-track state."""
        old = {ln["line_id"]: ln for ln in state.cfg["lines"]}
        state.cfg = self.resolved(cfg)
        geom = lambda ln: (tuple(ln["p1"]), tuple(ln["p2"]), ln["in_direction"])  # noqa: E731
        counts = {}
        for ln in state.cfg["lines"]:
            lid = ln["line_id"]
            same = lid in old and geom(old[lid]) == geom(ln)
            counts[lid] = state.counts.get(lid, empty_counts()) if same else empty_counts()
            if not same:
                state.lt = {k: v for k, v in state.lt.items() if k[1] != lid}
                state.batches.pop(lid, None)
        state.counts = counts
        state.lt = {k: v for k, v in state.lt.items() if k[1] in counts}

    def summary(self, state: CameraState) -> dict[str, Any]:
        return {"in": sum(c["in"] for c in state.counts.values()), "out": sum(c["out"] for c in state.counts.values()),
                "lines": {lid: {"in": c["in"], "out": c["out"]} for lid, c in state.counts.items()}}

    # --- per frame ---
    def _step(self, lt: LineTrack, p: tuple[float, float], ln: dict[str, Any], deb: float) -> str | None:
        """Advance one observation; return 'left_to_right' / 'right_to_left' when a crossing happened."""
        d = signed_distance(p, ln["p1"], ln["p2"])
        side = -1 if d < -deb else 1 if d > deb else 0
        if side == 0:
            return None                                   # inside the hysteresis band: keep the previous side
        if lt.side == 0 or side == lt.side or lt.anchor is None:
            lt.side, lt.anchor = side, p
            return None
        u = crossing_param(lt.anchor, p, ln["p1"], ln["p2"])
        lt.side, lt.anchor = side, p
        if not 0.0 <= u <= 1.0:
            return None                                   # went round the end of the line
        return "left_to_right" if side == 1 else "right_to_left"

    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        state.frames += 1
        period = period_start(ts, cfg["daily_reset"])
        if state.period is None or period > state.period:
            if state.period is not None:                  # daily reset
                state.counts = {lid: empty_counts() for lid in state.counts}
                for lid in list(state.batches):
                    state.batches.pop(lid)
            state.period = period
        if not state.seeded:
            state.seeded = True
            if self.restore and frame_meta.get("session_id"):
                for lid, c in (self.restore(frame_meta["session_id"], state.camera_id, period) or {}).items():
                    if lid in state.counts:
                        state.counts[lid] = {"in": c["in"], "out": c["out"], "by_class": {k: dict(v) for k, v in c["by_class"].items()}}
        tracks = state.tracker.update(detections, ts)
        deb = float(cfg["debounce_px_norm"])
        events: list[dict[str, Any]] = []
        crossings: list[dict[str, Any]] = []
        objects = {t["track_id"]: {"track_id": t["track_id"], "class": t["class"], "conf": round(t["conf"], 3), "bbox": t["bbox"],
                                   "state": {"counted": False}} for t in tracks}
        for ln in cfg["lines"]:
            lid, classes = ln["line_id"], set(ln["classes"])
            counts = state.counts.setdefault(lid, empty_counts())
            for t in tracks:
                key = (t["track_id"], lid)
                lt = state.lt.get(key)
                observations = [(ts, t["bbox"])]
                if lt is None:                            # first sighting: replay what the tracker saw before confirmation
                    lt = state.lt[key] = LineTrack()
                    observations = list(t.get("history") or [(ts, t["bbox"])])
                for o_ts, o_bbox in observations:
                    raw = self._step(lt, foot(o_bbox), ln, max(deb, BAND_OF_HEIGHT * (o_bbox[3] - o_bbox[1])))
                    if raw is None:
                        continue
                    direction = "in" if raw == ln["in_direction"] else "out"
                    if ln["count_mode"] != "both" and direction != ln["count_mode"]:
                        continue
                    if t["class"] not in classes or (ln["count_once_per_track"] and lt.counted):
                        continue
                    lt.counted.append([direction, t["class"]])
                    bump(counts, direction, t["class"], 1)
                    rec = {"line_id": lid, "direction": direction, "class": t["class"], "track_id": t["track_id"], "ts": o_ts, "n": 1, "total": True}
                    crossings.append(rec)
                    events += self._batch(state, ln, t, rec, counts, ts)
                lt.last_ts = ts
                # majority vote moved after the count (car ↔ truck): move the per-class count, totals unchanged
                if lt.counted and t["class"] in classes:
                    for entry in lt.counted:
                        if entry[1] != t["class"] and counts["by_class"].get(entry[1], {}).get(entry[0], 0) > 0:
                            bump(counts, entry[0], entry[1], -1, total=False)
                            bump(counts, entry[0], t["class"], 1, total=False)
                            crossings += [{"line_id": lid, "direction": entry[0], "class": entry[1], "ts": ts, "n": -1, "total": False},
                                          {"line_id": lid, "direction": entry[0], "class": t["class"], "ts": ts, "n": 1, "total": False}]
                            entry[1] = t["class"]
                if lt.counted:
                    objects[t["track_id"]]["state"] = {"counted": True, "line_id": lid, "direction": lt.counted[-1][0]}
            events += self._flush(state, ln, counts, ts)
        if state.frames % 50 == 0:
            state.lt = {k: v for k, v in state.lt.items() if ts - v.last_ts <= FORGET_S}
        overlay = {"lines": [{"line_id": ln["line_id"], "name": ln.get("name") or ln["line_id"], "p1": ln["p1"], "p2": ln["p2"],
                              "in_direction": ln["in_direction"], "in": state.counts[ln["line_id"]]["in"],
                              "out": state.counts[ln["line_id"]]["out"], "by_class": state.counts[ln["line_id"]]["by_class"]}
                             for ln in cfg["lines"]]}
        return AlgoOutput(tracked_objects=list(objects.values()), overlay=overlay, candidate_events=events,
                          metrics={"tracks": len(tracks), "frames": state.frames, "crossings": crossings})

    # --- events (batched) ---
    def _payload(self, b: Batch, counts: dict[str, Any], ongoing: bool) -> dict[str, Any]:
        return {"in": b.in_, "out": b.out, "by_class": {k: dict(v) for k, v in b.by_class.items()}, "crossings": b.crossings[-50:],
                "crossings_total": len(b.crossings), "totals": {"in": counts["in"], "out": counts["out"]}, "window_s": BATCH_S, "ongoing": ongoing}

    def _batch(self, state: CameraState, ln: dict[str, Any], t: dict[str, Any], rec: dict[str, Any], counts: dict[str, Any], ts: float) -> list[dict[str, Any]]:
        lid = ln["line_id"]
        b = state.batches.get(lid)
        out: list[dict[str, Any]] = []
        if b is not None and ts - b.start >= BATCH_S:
            out += self._close(state, ln, counts)
            b = None
        new = b is None
        if new:
            b = state.batches[lid] = Batch(key=f"{state.camera_id}:{lid}:{ts}", start=ts, last_flush=ts)
        if rec["direction"] == "in":
            b.in_ += 1
        else:
            b.out += 1
        row = b.by_class.setdefault(rec["class"], {"in": 0, "out": 0})
        row[rec["direction"]] += 1
        b.crossings.append({"track_id": rec["track_id"], "class": rec["class"], "direction": rec["direction"], "ts": round(rec["ts"], 3)})
        if new:
            arrow = "IN" if rec["direction"] == "in" else "OUT"
            out.append({
                "kind": "created", "type": "count_increment", "key": b.key, "camera_id": state.camera_id, "track_id": t["track_id"],
                "zone_id": lid, "zone_name": ln.get("name") or lid, "severity": "info", "confidence": round(float(t["conf"]), 3),
                "class": t["class"], "bbox": [round(v, 4) for v in t["bbox"]], "ts": ts, "dwell_s": None, "entered_at": None,
                "line": {"p1": ln["p1"], "p2": ln["p2"], "in_direction": ln["in_direction"]},
                "label": f"{t['class']} #{t['track_id']} {arrow} - {ln.get('name') or lid}",   # ASCII: OpenCV fonts
                "extra": {"line_id": lid, **self._payload(b, counts, True)},
            })
        else:
            b.dirty = True
        return out

    def _flush(self, state: CameraState, ln: dict[str, Any], counts: dict[str, Any], ts: float) -> list[dict[str, Any]]:
        b = state.batches.get(ln["line_id"])
        if b is None:
            return []
        if ts - b.start >= BATCH_S:
            return self._close(state, ln, counts)
        if b.dirty and ts - b.last_flush >= FLUSH_S:
            b.dirty, b.last_flush = False, ts
            return [{"kind": "updated", "key": b.key, "ts": ts, "camera_id": state.camera_id, "extra": self._payload(b, counts, True)}]
        return []

    def _close(self, state: CameraState, ln: dict[str, Any], counts: dict[str, Any]) -> list[dict[str, Any]]:
        b = state.batches.pop(ln["line_id"])
        return [{"kind": "updated", "key": b.key, "ts": b.start + BATCH_S, "camera_id": state.camera_id, "final": True,
                 "extra": self._payload(b, counts, False)}]
