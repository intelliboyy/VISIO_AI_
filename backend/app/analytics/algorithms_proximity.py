"""Forklift/vehicle ↔ pedestrian proximity (contract §C, architecture §5).

Detector → ByteTrack → per (person, hazard) pair distance → warning/danger state machine → `links` overlay + events.

Geometry (inputs normalised to the frame; distances computed in PIXELS so the aspect ratio is respected):
* person point   = foot point (bottom-centre of the person box: ground contact);
* hazard footprint = bottom 25 % strip of the hazard box (its ground contact; a long vehicle's centre would understate
  how close someone is to its end);
* d = distance from the person point to that strip (0 inside it), expressed in `distance_mode` units:
  - `relative` (default): ÷ hazard box width — scale-free, so the same threshold works near and far from the camera;
  - `pixels_norm` (contract): ÷ the longer frame side;
  - `metres` (contract): needs a ground-plane calibration — rejected by validation until the calibration tool exists.
Per pair, per level (warning ⊃ danger), entering needs `persistence_frames` consecutive OBSERVATIONS within the
threshold AND `persistence_s` (a frame where either object is undetected does not break the run; one observed beyond the
threshold, or a gap longer than `clear_s`, does):
  none ──warning persisted──▶ warning ──danger persisted──▶ danger
  danger ──(d > danger × clear_margin for clear_s)──▶ warning
  any ──(d > warning × clear_margin, or pair unseen, for clear_s)──▶ none  (episode ends)
Events: per EPISODE one `warning` and one `danger` candidate at most (spec C_approach), sharing the episode key, so the
`ended` candidate (min distance, duration, worst level) closes both. `cooldown_s` suppresses a new episode's alert of the
same level for the same pair, and for a new pair whose person stands where an alerted person of the same hazard stood
(tracker ID switch ⇒ no duplicate alert). A person inside a `pedestrian_walkway` risk zone raises the severity one step.
Deterministic: timing only from frame_meta.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..tracking.bytetrack import ByteTracker
from .algorithm_base import AlgoOutput, Algorithm, SEVERITY_LABELS, ValidationIssue, frame_wh, ui
from .geometry import point_in_polygon, polygon_issues

HAZARD_CLASSES = ["truck", "bus", "car"]   # COCO stand-ins; "forklift" needs a forklift-trained detector
PROTECTED_CLASSES = ["person"]
LEVELS = ("warning", "danger")
DISTANCE_MODES = ("relative", "pixels_norm", "metres")
SEVERITIES = ("info", "low", "medium", "high", "critical")
RISK_ZONE_TYPES = ("pedestrian_walkway",)


# ------------------------------------------------------------------ geometry (pure)
def footprint(bbox: list[float]) -> list[float]:
    """Hazard footprint = bottom 25 % strip of the bbox (ground contact), xyxy."""
    x1, y1, x2, y2 = bbox
    return [x1, y2 - 0.25 * (y2 - y1), x2, y2]


def foot_point(bbox: list[float]) -> tuple[float, float]:
    """Person foot point = bottom-centre of the bbox."""
    return ((bbox[0] + bbox[2]) / 2.0, bbox[3])


def point_to_rect_px(p: tuple[float, float], rect: list[float]) -> float:
    """Distance from point p to axis-aligned rect [x1,y1,x2,y2] in the same units (0 inside)."""
    px, py = p
    dx = max(rect[0] - px, 0.0, px - rect[2])
    dy = max(rect[1] - py, 0.0, py - rect[3])
    return (dx * dx + dy * dy) ** 0.5


def aspect_scale(frame_meta: dict[str, Any]) -> tuple[float, float]:
    """Frame (w, h) in pixels; (1, 1) when unknown. Accepts the engine's [w, h] and {"w", "h"}."""
    return frame_wh(frame_meta)


def to_px(bbox: list[float], w: float, h: float) -> list[float]:
    return [bbox[0] * w, bbox[1] * h, bbox[2] * w, bbox[3] * h]


def distance_between(foot: tuple[float, float], haz_footprint: list[float], mode: str, w: float, h: float) -> float:
    """Aspect-corrected distance from a person foot point to a hazard footprint, in `mode` units."""
    hr = to_px(haz_footprint, w, h)
    d = point_to_rect_px((foot[0] * w, foot[1] * h), hr)
    if mode == "relative":
        return d / max(hr[2] - hr[0], 1e-6)
    return d / max(w, h)                       # pixels_norm (metres is rejected by validation)


def raise_severity(sev: str) -> str:
    return SEVERITIES[min(len(SEVERITIES) - 1, SEVERITIES.index(sev) + 1)] if sev in SEVERITIES else sev


# ------------------------------------------------------------------ config
def proximity_defaults() -> dict[str, Any]:
    return {
        "classes": {"hazard": list(HAZARD_CLASSES), "protected": list(PROTECTED_CLASSES)},
        "distance_mode": "relative",
        "thresholds": {"warning": 2.0, "danger": 1.0},        # relative: hazard widths
        "persistence_s": 0.6,
        "persistence_frames": 2,
        "clear_s": 1.0,
        "clear_margin": 1.15,
        "min_confidence": 0.4,
        "cooldown_s": 10.0,
        "risk_zones": [],
        "calibration": None,
        "severity_map": {"warning": "medium", "danger": "critical"},
    }


@dataclass
class _Pair:
    level: str = "none"                        # none | warning | danger
    run: dict[str, list[float]] = field(default_factory=lambda: {"warning": [0, 0.0], "danger": [0, 0.0]})  # [frames, since]
    clear_since: float | None = None           # leaving the current level (or the episode) since
    episode_key: str | None = None
    episode_start: float = 0.0
    min_d: float = float("inf")
    max_level: str = "none"
    alerted: set[str] = field(default_factory=set)
    last_alert: dict[str, float] = field(default_factory=dict)
    last_seen: float = 0.0
    last_person: dict[str, Any] = field(default_factory=dict)
    last_hazard: dict[str, Any] = field(default_factory=dict)
    last_d: float = 0.0


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    tracker: ByteTracker
    pairs: dict[tuple[int, int], _Pair] = field(default_factory=dict)
    # hazard track → [(level, ts, foot_x, foot_y, person_h, person_track)] recent alerts (ID-switch suppression)
    recent: dict[int, list[tuple[str, float, float, float, float, int]]] = field(default_factory=dict)
    visible: set[int] = field(default_factory=set)            # person tracks seen in the current frame
    frames: int = 0


class ProximityAlgorithm(Algorithm):
    id = "forklift_proximity"
    name = "Forklift–Pedestrian Proximity"
    editor = "proximity"
    description = "Warns when a person is too close to a forklift / vehicle (warning, then danger)."
    required_classes = ["person", *HAZARD_CLASSES]
    required_models = ["yolox"]
    typical_fps = 8.0
    needs_spatial_config = False
    overlay_kinds = ["links", "objects"]
    caveats = [
        "COCO has no forklift class: trucks, buses and cars stand in as hazards until a forklift-trained detector is installed.",
        "Distance is measured in the image (approximate, not metres) until a ground-plane calibration exists.",
        "Both objects move: ≥ 8 analysed fps is recommended (spec); below that alerts arrive later.",
    ]
    _Pair = _Pair                              # re-exported for tests/introspection
    CameraState = CameraState

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, **proximity_defaults()}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        unit = "× vehicle width"
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            "classes": {"type": "object", "properties": {
                "hazard": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                           **ui("Hazards", essential=True, order=1, presets=[{"label": "Trucks + buses", "value": ["truck", "bus"]},
                                                                            {"label": "All vehicles", "value": ["truck", "bus", "car"]}])},
                "protected": {"type": "array", "items": {"type": "string"}, "minItems": 1}}},
            "thresholds": {"type": "object", "properties": {
                "warning": {"type": "number", "exclusiveMinimum": 0, "maximum": 50, **ui("Warning distance", essential=True, unit=unit, order=2)},
                "danger": {"type": "number", "exclusiveMinimum": 0, "maximum": 50, **ui("Danger distance", essential=True, unit=unit, order=3)}}},
            "distance_mode": {"enum": list(DISTANCE_MODES), **ui("Distance measured in", order=10, labels={"relative": "Vehicle widths (approximate)",
                                                                                                          "pixels_norm": "Fraction of the picture", "metres": "Metres (needs calibration)"})},
            "persistence_s": {"type": "number", "minimum": 0, "maximum": 60, **ui("Must last at least", unit="s", order=11)},
            "persistence_frames": {"type": "integer", "minimum": 1, "maximum": 100, **ui("…and at least", unit="frames", order=12)},
            "clear_s": {"type": "number", "minimum": 0, "maximum": 300, **ui("Clear after", unit="s", order=13)},
            "clear_margin": {"type": "number", "minimum": 1.0, "maximum": 5.0},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Minimum confidence", order=14)},
            "cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400, **ui("Re-alert cooldown", unit="s", order=15)},
            "risk_zones": {"type": "array", "items": {"type": "object", "required": ["zone_id", "polygon"], "properties": {
                "zone_id": {"type": "string"}, "type": {"enum": list(RISK_ZONE_TYPES)},
                "polygon": {"type": "array", "items": point, "minItems": 3}}}},
            "calibration": {"type": ["object", "null"]},
            "severity_map": {"type": "object", "properties": {
                "warning": {"enum": list(SEVERITIES), **ui("Warning severity", order=60, labels=SEVERITY_LABELS)},
                "danger": {"enum": list(SEVERITIES), **ui("Danger severity", order=61, labels=SEVERITY_LABELS)}}}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        d = proximity_defaults()
        out = {**d, **cfg}
        out["classes"] = {**d["classes"], **(cfg.get("classes") or {})}
        out["thresholds"] = {**d["thresholds"], **(cfg.get("thresholds") or {})}
        out["severity_map"] = {**d["severity_map"], **(cfg.get("severity_map") or {})}
        out["risk_zones"] = [z for z in out.get("risk_zones") or [] if isinstance(z, dict)]
        return out

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        from ..inference.yolox import COCO_CLASSES
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        warn, danger = cfg["thresholds"].get("warning"), cfg["thresholds"].get("danger")
        if not num(warn) or warn <= 0:
            issues.append(ValidationIssue("config.thresholds.warning", "must be > 0"))
        if not num(danger) or danger <= 0:
            issues.append(ValidationIssue("config.thresholds.danger", "must be > 0"))
        elif num(warn) and danger >= warn:
            issues.append(ValidationIssue("config.thresholds.danger", "must be below the warning threshold"))
        if cfg["distance_mode"] not in DISTANCE_MODES:
            issues.append(ValidationIssue("config.distance_mode", f"must be one of {', '.join(DISTANCE_MODES)}"))
        elif cfg["distance_mode"] == "metres":
            issues.append(ValidationIssue("config.distance_mode", "metres needs a ground-plane calibration, which is not available yet; "
                                                                  "use relative or pixels_norm"))
        checks = (("persistence_s", 0, 60), ("clear_s", 0, 300), ("clear_margin", 1.0, 5.0), ("min_confidence", 0.05, 0.99),
                  ("cooldown_s", 0, 86400))
        for key, lo, hi in checks:
            if not num(cfg[key]) or not lo <= cfg[key] <= hi:
                issues.append(ValidationIssue(f"config.{key}", f"must be {lo}..{hi}"))
        pf = cfg["persistence_frames"]
        if not isinstance(pf, int) or isinstance(pf, bool) or not 1 <= pf <= 100:
            issues.append(ValidationIssue("config.persistence_frames", "must be an integer 1..100"))
        for level in LEVELS:
            if cfg["severity_map"].get(level) not in SEVERITIES:
                issues.append(ValidationIssue(f"config.severity_map.{level}", f"must be one of {', '.join(SEVERITIES)}"))
        for side in ("hazard", "protected"):
            names = cfg["classes"].get(side)
            if not isinstance(names, list) or not names:
                issues.append(ValidationIssue(f"config.classes.{side}", "select at least one class"))
                continue
            unknown = [c for c in names if c not in COCO_CLASSES]
            if unknown:
                hint = " (forklift needs a forklift-trained detector)" if "forklift" in unknown else ""
                issues.append(ValidationIssue(f"config.classes.{side}", f"not detectable by the current model: {', '.join(map(str, unknown))}{hint}"))
        if isinstance(cfg["classes"].get("hazard"), list) and isinstance(cfg["classes"].get("protected"), list) \
                and set(cfg["classes"]["hazard"]) & set(cfg["classes"]["protected"]):
            issues.append(ValidationIssue("config.classes", "a class cannot be both hazard and protected"))
        for i, z in enumerate(cfg["risk_zones"]):
            if not isinstance(z.get("zone_id"), str) or not z["zone_id"].strip():
                issues.append(ValidationIssue(f"config.risk_zones[{i}].zone_id", "required"))
            if z.get("type", "pedestrian_walkway") not in RISK_ZONE_TYPES:
                issues.append(ValidationIssue(f"config.risk_zones[{i}].type", f"must be one of {', '.join(RISK_ZONE_TYPES)}"))
            issues += [ValidationIssue(f"config.risk_zones[{i}].{p}", m) for p, m in polygon_issues(z.get("polygon"), "polygon")]
        return issues

    # --- inference ---
    def target_class_ids(self, cfg: dict[str, Any]) -> set[int]:
        from ..inference.yolox import class_ids_for
        cfg = self.resolved(cfg)
        return class_ids_for(sorted(set(cfg["classes"]["hazard"]) | set(cfg["classes"]["protected"])))

    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        return get_detector().detect(frame, class_ids=self.target_class_ids(cfg), score_thr=0.1)   # low boxes: ByteTrack stage 3

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        return max(0.005, (detector_warm_ms() or 100.0) / 1000.0)

    # --- state ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        cfg = self.resolved(cfg)
        conf = float(cfg["min_confidence"])
        tracker = ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=conf, lost_s=3.0)
        return CameraState(camera_id, cfg, tracker)

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        state.cfg = self.resolved(cfg)          # hot-apply: tracks and episodes are kept

    def summary(self, state: CameraState) -> dict[str, Any]:
        levels = {lv: sum(1 for p in state.pairs.values() if p.level == lv) for lv in LEVELS}
        return {"active_pairs": levels["warning"] + levels["danger"], "levels": levels}

    # --- per frame ---
    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        w, h = frame_wh(frame_meta)
        state.frames += 1
        thr = {"warning": float(cfg["thresholds"]["warning"]), "danger": float(cfg["thresholds"]["danger"])}
        pers_f, pers_s = int(cfg["persistence_frames"]), float(cfg["persistence_s"])
        clear_s, margin, mode = float(cfg["clear_s"]), float(cfg["clear_margin"]), cfg["distance_mode"]

        tracks = state.tracker.update(detections, ts)
        protected, hazard = set(cfg["classes"]["protected"]), set(cfg["classes"]["hazard"])
        persons = [t for t in tracks if t["class"] in protected]
        hazards = [t for t in tracks if t["class"] in hazard]
        hazard_fp = [(z, footprint(z["bbox"])) for z in hazards]
        state.visible = {p["track_id"] for p in persons}

        events: list[dict[str, Any]] = []
        links: list[dict[str, Any]] = []
        seen: set[tuple[int, int]] = set()
        for p in persons:
            foot = foot_point(p["bbox"])
            for z, fp in hazard_fp:
                key = (p["track_id"], z["track_id"])
                seen.add(key)
                pair = state.pairs.setdefault(key, _Pair())
                d = distance_between(foot, fp, mode, w, h)
                pair.last_seen, pair.last_person, pair.last_hazard, pair.last_d = ts, p, z, d
                for level in LEVELS:                                   # consecutive-frame runs, per level
                    run = pair.run[level]
                    if d <= thr[level]:
                        run[0], run[1] = run[0] + 1, run[1] if run[0] else ts
                    else:
                        run[0] = 0
                held = {lv: pair.run[lv][0] >= pers_f and ts - pair.run[lv][1] >= pers_s for lv in LEVELS}
                # escalate (warning first, then danger — both can happen in one frame)
                for level in LEVELS:
                    if held[level] and LEVELS.index(level) >= LEVELS.index(pair.level) if pair.level != "none" else held[level]:
                        if pair.level == "none":
                            pair.episode_key = f"{state.camera_id}:{p['track_id']}:{z['track_id']}:{ts}"
                            pair.episode_start, pair.min_d, pair.max_level, pair.alerted = ts, d, "none", set()
                        if pair.level != "danger":
                            pair.level = level
                        pair.clear_since = None
                        if level not in pair.alerted and self._may_alert(state, pair, level, ts, p, z):
                            pair.alerted.add(level)
                            events.append(self._created(state, pair, level, p, z, d, ts))
                if pair.level != "none":
                    pair.min_d = min(pair.min_d, d)
                    if LEVELS.index(pair.level) > LEVELS.index(pair.max_level) if pair.max_level != "none" else True:
                        pair.max_level = pair.level
                    # de-escalate / end with hysteresis
                    if pair.level == "danger" and d > thr["danger"] * margin:
                        pair.clear_since = pair.clear_since if pair.clear_since is not None else ts
                        if ts - pair.clear_since >= clear_s:
                            pair.level, pair.clear_since = "warning", None
                    elif pair.level == "warning" and d > thr["warning"] * margin:
                        pair.clear_since = pair.clear_since if pair.clear_since is not None else ts
                        if ts - pair.clear_since >= clear_s:
                            events += self._end(state, key, pair, ts)
                    elif d <= thr[pair.level] * margin:
                        pair.clear_since = None
                    if pair.level != "none":
                        links.append(self._link(pair, p, z, d, w, h))
        # pairs not seen this frame (gap, track lost, ID switch): end the episode after clear_s
        for key, pair in list(state.pairs.items()):
            if key in seen:
                continue
            if pair.level != "none":
                pair.clear_since = pair.clear_since if pair.clear_since is not None else ts
                if ts - pair.clear_since >= clear_s:
                    events += self._end(state, key, pair, ts)
            if ts - pair.last_seen > clear_s:                          # a short detection gap is "unknown", not "far":
                for run in pair.run.values():                           # only a gap longer than clear_s breaks a run
                    run[0] = 0
            if pair.level == "none" and ts - pair.last_seen > 30.0:
                del state.pairs[key]
        if state.frames % 50 == 0:
            state.recent = {hz: [r for r in rs if ts - r[1] <= max(float(cfg["cooldown_s"]), 1.0)] for hz, rs in state.recent.items()}
            state.recent = {hz: rs for hz, rs in state.recent.items() if rs}
        active = {k[0]: p.level for k, p in state.pairs.items() if p.level != "none"}
        objects = [{"track_id": t["track_id"], "class": t["class"], "conf": round(t["conf"], 3), "bbox": t["bbox"],
                    "state": {"role": "hazard" if t["class"] in hazard else "protected", "risk": active.get(t["track_id"], "none")}}
                   for t in tracks if t["class"] in hazard or t["class"] in protected]
        return AlgoOutput(tracked_objects=objects, overlay={"links": links}, candidate_events=events,
                          metrics={"tracks": len(tracks), "frames": state.frames, "links": len(links)})

    # ------------------------------------------------------------------ helpers
    def _may_alert(self, state: CameraState, pair: _Pair, level: str, ts: float, p: dict[str, Any], z: dict[str, Any]) -> bool:
        cooldown = float(state.cfg["cooldown_s"])
        if cooldown > 0 and ts - pair.last_alert.get(level, -1e18) < cooldown:
            return False
        fx, fy = foot_point(p["bbox"])
        ph = max(p["bbox"][3] - p["bbox"][1], 1e-6)
        # ID switch: the person alerted for this hazard has VANISHED and a "new" person appears where they were.
        # If the earlier person is still visible, this is a second person — alert normally.
        for lv, t0, x, y, h0, tid in state.recent.get(z["track_id"], []):
            if lv == level and tid not in state.visible and ts - t0 < max(cooldown, 1e-9) \
                    and ((fx - x) ** 2 + (fy - y) ** 2) ** 0.5 <= max(ph, h0):
                return False
        return True

    def _created(self, state: CameraState, pair: _Pair, level: str, p: dict[str, Any], z: dict[str, Any], d: float, ts: float) -> dict[str, Any]:
        pair.last_alert[level] = ts
        fx, fy = foot_point(p["bbox"])
        state.recent.setdefault(z["track_id"], []).append((level, ts, fx, fy, p["bbox"][3] - p["bbox"][1], p["track_id"]))
        severity = state.cfg["severity_map"][level]
        walkway = next((zn for zn in state.cfg["risk_zones"] if zn.get("type", "pedestrian_walkway") == "pedestrian_walkway"
                        and point_in_polygon((fx, fy), zn["polygon"])), None)
        if walkway:
            severity = raise_severity(severity)
        unit = state.cfg["distance_mode"]
        return {
            "kind": "created", "type": f"proximity_{level}", "key": pair.episode_key, "camera_id": state.camera_id,
            "track_id": p["track_id"], "zone_id": walkway["zone_id"] if walkway else None,
            "zone_name": (walkway.get("name") or walkway["zone_id"]) if walkway else None,
            "severity": severity, "confidence": round(float(min(p["conf"], z["conf"])), 3), "class": p["class"],
            "bbox": [round(v, 4) for v in p["bbox"]], "ts": ts, "dwell_s": None, "entered_at": pair.episode_start,
            "link": {"a_bbox": [round(v, 4) for v in p["bbox"]], "b_bbox": [round(v, 4) for v in z["bbox"]], "level": level},
            "label": f"{p['class']} #{p['track_id']} {level.upper()} {d:.2f} {'w' if unit == 'relative' else ''} from {z['class']} #{z['track_id']}",
            "extra": {"level": level, "distance": round(d, 4), "distance_unit": unit, "hazard_track_id": z["track_id"],
                      "hazard_class": z["class"], "hazard_bbox": [round(v, 4) for v in z["bbox"]], "walkway": bool(walkway)},
        }

    def _end(self, state: CameraState, key: tuple[int, int], pair: _Pair, ts: float) -> list[dict[str, Any]]:
        out = []
        if pair.alerted:                                                # only episodes that alerted have an event to close
            out.append({"kind": "ended", "key": pair.episode_key, "camera_id": state.camera_id, "ts": ts, "ended_at": ts,
                        "dwell_s": round(ts - pair.episode_start, 2),
                        "extra": {"min_distance": round(pair.min_d, 4), "max_level": pair.max_level,
                                  "duration_s": round(ts - pair.episode_start, 2)}})
        pair.level, pair.clear_since, pair.episode_key, pair.alerted = "none", None, None, set()
        pair.min_d, pair.max_level = float("inf"), "none"
        return out

    @staticmethod
    def _link(pair: _Pair, p: dict[str, Any], z: dict[str, Any], d: float, w: float, h: float) -> dict[str, Any]:
        foot = foot_point(p["bbox"])
        return {"a": p["track_id"], "b": z["track_id"], "a_class": p["class"], "b_class": z["class"], "risk": pair.level,
                "distance": round(d, 4), "distance_norm": round(distance_between(foot, footprint(z["bbox"]), "pixels_norm", w, h), 4)}
