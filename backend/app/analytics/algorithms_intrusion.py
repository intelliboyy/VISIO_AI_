"""Restricted-zone intrusion (contract §A, architecture §3): detector → ByteTrack → zone membership → dwell state machine.

Per (track, zone):
  outside ──(inside for MIN_INSIDE_FRAMES consecutive frames)──▶ in zone, dwell clock = first inside frame
  in zone ──(dwell ≥ dwell_time_s, zone cooldown free)──▶ VIOLATION: one `created` candidate event
  violation ──(still inside, realert_cooldown_s since last alert)──▶ re-alert (new event)
  any ──(not inside for > track_lost_grace_s)──▶ exit; `ended` candidate updates the event (ended_at, dwell)
Absences/outside readings shorter than the grace keep the clock (detector flicker, occlusion, boundary jitter).
All timing uses frame timestamps (`wall_ts`) → deterministic replays (scripted scenarios).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..tracking.bytetrack import ByteTracker
from .algorithm_base import AlgoOutput, Algorithm, SCHEDULE_SCHEMA, SEVERITY_LABELS, VEHICLES, ValidationIssue, ui
from .geometry import in_zone, polygon_issues

MIN_INSIDE_FRAMES = 2
PRESENCE_RULES = ("bottom_center", "bbox_center", "bbox_overlap")
SEVERITIES = ("info", "low", "medium", "high", "critical")
VEHICLE_CLASSES = ["car", "truck", "bus", "motorcycle"]


# ------------------------------------------------------------------ config
def zone_defaults() -> dict[str, Any]:
    return {"exclusions": [], "target_classes": ["person"], "dwell_time_s": 5, "presence_rule": "bottom_center",
            "min_overlap_pct": 30, "realert_cooldown_s": 60, "severity": "high", "schedule": {"always": True, "windows": []},
            # Opt-in false-positive control: count a track only after its foot point moved ≥ 0.5 box heights since it
            # appeared. Suppresses static objects mistaken for people (e.g. a signpost in vtest.avi at conf 0.53), but a
            # person already standing still in the zone when monitoring starts is only counted once they move.
            "require_motion": False}


def normalise_frontend_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Accept the current frontend shape (lib/schemas/restricted-zone-intrusion.ts) — see CONTRACT_ISSUES.md.
    Contract-shaped configs pass through unchanged."""
    zones = cfg.get("zones")
    if not isinstance(zones, list) or not zones or not isinstance(zones[0], dict) or "points" not in zones[0]:
        return cfg
    rule = {"foot-point": "bottom_center", "bbox-center": "bbox_center", "bbox-overlap": "bbox_overlap"}
    pts = lambda poly: [[p["x"], p["y"]] for p in poly]  # noqa: E731
    out_zones = []
    for z in zones:
        classes: list[str] = []
        for c in z.get("classes", ["person"]):
            classes += VEHICLE_CLASSES if c == "vehicle" else [c]
        schedule = {"always": True, "windows": []}
        if z.get("schedule") == "weekdays":
            schedule = {"always": False, "windows": [{"days": [1, 2, 3, 4, 5], "from": "00:00", "to": "24:00"}]}
        out_zones.append({
            "zone_id": z.get("id") or f"ZONE-{len(out_zones) + 1}", "name": z.get("name", ""), "polygon": pts(z.get("points", [])),
            "exclusions": [pts(h) for h in z.get("holes", [])], "target_classes": classes,
            "dwell_time_s": cfg.get("dwellSeconds", 5), "presence_rule": rule.get(cfg.get("presenceRule", "foot-point"), "bottom_center"),
            "min_overlap_pct": cfg.get("overlapPercent", 30), "realert_cooldown_s": cfg.get("cooldownSeconds", 60),
            "severity": cfg.get("severity", "high"), "schedule": schedule, "color": z.get("color"),
        })
    return {"version": 1, "zones": out_zones, "min_confidence": cfg.get("min_confidence", 0.4), "track_lost_grace_s": cfg.get("track_lost_grace_s", 2.0)}


def _hhmm(value: str) -> int | None:
    try:
        h, m = value.split(":")
        minutes = int(h) * 60 + int(m)
        return minutes if 0 <= minutes <= 24 * 60 and 0 <= int(m) < 60 else None
    except (ValueError, AttributeError):
        return None


def schedule_active(schedule: dict[str, Any] | None, wall_ts: float) -> bool:
    """days use the frontend convention 0 = Sunday … 6 = Saturday; 'to' ≤ 'from' = overnight window."""
    if not schedule or schedule.get("always", True):
        return True
    t = dt.datetime.fromtimestamp(wall_ts)
    day = (t.weekday() + 1) % 7
    prev_day = (day - 1) % 7
    minute = t.hour * 60 + t.minute
    for w in schedule.get("windows", []):
        start, end, days = _hhmm(w.get("from", "")), _hhmm(w.get("to", "")), set(w.get("days", range(7)))
        if start is None or end is None:
            continue
        if start < end:
            if day in days and start <= minute < end:
                return True
        elif (day in days and minute >= start) or (prev_day in days and minute < end):
            return True
    return False


# ------------------------------------------------------------------ state
@dataclass
class ZoneTrack:
    streak: int = 0
    first_inside_ts: float | None = None
    entered_at: float | None = None
    last_inside_ts: float = 0.0
    last_alert_ts: float | None = None
    alerts: int = 0
    last_bbox: list[float] = field(default_factory=list)
    last_conf: float = 0.0
    cls: str = "person"


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    tracker: ByteTracker
    zt: dict[tuple[int, str], ZoneTrack] = field(default_factory=dict)
    zone_last_alert: dict[str, float] = field(default_factory=dict)
    frames: int = 0
    motion: dict[int, list] = field(default_factory=dict)   # track → [origin foot (x, y), moved?, last seen ts]


class IntrusionAlgorithm(Algorithm):
    id = "restricted_zone_intrusion"
    name = "Restricted Zone Intrusion"
    editor = "polygon_zone"
    description = "A tracked person/vehicle stays inside a drawn zone for at least the dwell time."
    required_classes = ["person"]
    required_models = ["yolox"]
    typical_fps = 5.0
    needs_spatial_config = True
    overlay_kinds = ["zones", "objects"]
    caveats = ["The foot point (bottom-centre of the box) decides presence by default; a person standing on the boundary counts as outside.",
               "Tracking IDs can switch in dense crowds or long occlusions; a switch restarts that person's dwell clock.",
               "Accuracy depends on the detector chosen automatically for this hardware (System → Detector)."]

    def defaults(self) -> dict[str, Any]:
        # no zones = whole frame; the zone_defaults() keys at top level are the shared settings shown in the UI
        return {"version": 1, "zones": [], "min_confidence": 0.4, "track_lost_grace_s": 2.0,
                **{k: v for k, v in zone_defaults().items() if k != "exclusions"}}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        polygon = {"type": "array", "items": point, "minItems": 3}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            # shared settings (applied to every zone that does not set them; no zone = whole frame)
            "dwell_time_s": {"type": "number", "minimum": 0, "maximum": 3600, **ui("Alert after someone stays", essential=True, unit="s", order=1)},
            "target_classes": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                               **ui("Detect", essential=True, order=2, presets=[{"label": "People", "value": ["person"]}, {"label": "People + vehicles", "value": ["person", *VEHICLES]}, {"label": "Vehicles", "value": list(VEHICLES)}])},
            "realert_cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400, **ui("Re-alert cooldown", unit="s", order=10)},
            "presence_rule": {"enum": list(PRESENCE_RULES), **ui("Inside means", order=11, labels={"bottom_center": "Feet inside the area",
                                                                                                  "bbox_center": "Body centre inside", "bbox_overlap": "Box overlaps the area"})},
            "min_overlap_pct": {"type": "number", "minimum": 0, "maximum": 100, **ui("Minimum overlap (box overlap rule)", unit="%", order=12)},
            "require_motion": {"type": "boolean", **ui("Ignore objects that never move", order=13, help="Suppresses static false detections (posters, statues); a person already standing still when monitoring starts is counted once they move.")},
            "track_lost_grace_s": {"type": "number", "minimum": 0, "maximum": 30, **ui("Keep the timer through gaps up to", unit="s", order=14)},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Minimum confidence", order=15)},
            "severity": {"enum": list(SEVERITIES), **ui("Severity", order=60, labels=SEVERITY_LABELS)},
            "schedule": {**SCHEDULE_SCHEMA, **ui("Active hours", order=61, widget="schedule")},
            "zones": {"type": "array", "items": {"type": "object", "required": ["zone_id", "polygon"], "properties": {
                "zone_id": {"type": "string"}, "name": {"type": "string"}, "polygon": polygon, "exclusions": {"type": "array", "items": polygon},
                "target_classes": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "dwell_time_s": {"type": "number", "minimum": 0, "maximum": 3600}, "presence_rule": {"enum": list(PRESENCE_RULES)},
                "min_overlap_pct": {"type": "number", "minimum": 0, "maximum": 100}, "realert_cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400},
                "severity": {"enum": list(SEVERITIES)}, "schedule": {"type": "object"}}}}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        """Fill defaults. No zones = watch the WHOLE FRAME (the user chose: start without drawing anything).
        `zone_defaults` keys in the top-level config (dwell_time_s, target_classes, …) apply to every zone that
        does not set them — "same for all cameras/zones until changed"."""
        cfg = normalise_frontend_config(cfg)
        shared = {k: cfg[k] for k in zone_defaults() if k in cfg}
        zones = [z for z in cfg.get("zones") or [] if isinstance(z, dict)]
        if not zones:
            zones = [{"zone_id": "FULL-FRAME", "name": "Whole frame", "whole_frame": True,
                      "polygon": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]}]
        return {**cfg, "zones": [{**zone_defaults(), **shared, **z} for z in zones]}

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        from ..inference.yolox import COCO_CLASSES
        cfg = self.resolved(cfg) if isinstance(cfg, dict) else cfg
        issues = super().validate_config(cfg)
        if issues:
            return issues
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        if not num(cfg.get("min_confidence", 0.4)) or not 0.05 <= cfg.get("min_confidence", 0.4) <= 0.99:
            issues.append(ValidationIssue("config.min_confidence", "must be between 0.05 and 0.99"))
        if not num(cfg.get("track_lost_grace_s", 2.0)) or not 0 <= cfg.get("track_lost_grace_s", 2.0) <= 30:
            issues.append(ValidationIssue("config.track_lost_grace_s", "must be between 0 and 30 s"))
        zones = cfg.get("zones")
        seen: set[str] = set()
        for i, z in enumerate(zones):
            p = f"config.zones[{i}]"
            zid = z.get("zone_id")
            if not isinstance(zid, str) or not zid.strip():
                issues.append(ValidationIssue(f"{p}.zone_id", "required"))
            elif zid in seen:
                issues.append(ValidationIssue(f"{p}.zone_id", f"duplicate zone id {zid}"))
            seen.add(str(zid))
            if not z.get("whole_frame"):
                issues += [ValidationIssue(f"{p}.{path}", msg) for path, msg in polygon_issues(z.get("polygon"), "polygon")]
            for k, ex in enumerate(z.get("exclusions") or []):
                issues += [ValidationIssue(f"{p}.exclusions[{k}]{path[len('polygon'):]}", msg) for path, msg in polygon_issues(ex, "polygon")]
            classes = z.get("target_classes")
            if not isinstance(classes, list) or not classes:
                issues.append(ValidationIssue(f"{p}.target_classes", "select at least one class"))
            else:
                unknown = [c for c in classes if c not in COCO_CLASSES]
                if unknown:
                    hint = " (forklift needs a custom-trained detector)" if "forklift" in unknown else ""
                    issues.append(ValidationIssue(f"{p}.target_classes", f"not detectable by the current model: {', '.join(unknown)}{hint}"))
            if not num(z.get("dwell_time_s")) or not 0 <= z["dwell_time_s"] <= 3600:
                issues.append(ValidationIssue(f"{p}.dwell_time_s", "must be 0..3600 s"))
            if z.get("presence_rule") not in PRESENCE_RULES:
                issues.append(ValidationIssue(f"{p}.presence_rule", f"must be one of {', '.join(PRESENCE_RULES)}"))
            if not num(z.get("min_overlap_pct")) or not 0 <= z["min_overlap_pct"] <= 100:
                issues.append(ValidationIssue(f"{p}.min_overlap_pct", "must be 0..100"))
            if not num(z.get("realert_cooldown_s")) or not 0 <= z["realert_cooldown_s"] <= 86400:
                issues.append(ValidationIssue(f"{p}.realert_cooldown_s", "must be 0..86400 s"))
            if z.get("severity") not in SEVERITIES:
                issues.append(ValidationIssue(f"{p}.severity", f"must be one of {', '.join(SEVERITIES)}"))
            if not isinstance(z.get("require_motion", False), bool):
                issues.append(ValidationIssue(f"{p}.require_motion", "must be true or false"))
            sched = z.get("schedule") or {}
            if not sched.get("always", True):
                windows = sched.get("windows") or []
                if not windows:
                    issues.append(ValidationIssue(f"{p}.schedule.windows", "add at least one active window or set always"))
                for k, w in enumerate(windows):
                    if _hhmm(w.get("from", "")) is None or _hhmm(w.get("to", "")) is None:
                        issues.append(ValidationIssue(f"{p}.schedule.windows[{k}]", "from/to must be HH:MM"))
                    if not set(w.get("days", [])) <= set(range(7)) or not w.get("days"):
                        issues.append(ValidationIssue(f"{p}.schedule.windows[{k}].days", "days are 0 (Sun) … 6 (Sat)"))
        return issues

    # --- inference ---
    def target_class_ids(self, cfg: dict[str, Any]) -> set[int]:
        from ..inference.yolox import class_ids_for
        return class_ids_for(sorted({c for z in self.resolved(cfg)["zones"] for c in z["target_classes"]}))

    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        # low threshold on purpose: ByteTrack's second stage uses 0.1..min_confidence boxes to keep tracks alive
        return get_detector().detect(frame, class_ids=self.target_class_ids(cfg), score_thr=0.1)

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        return max(0.005, (detector_warm_ms() or 100.0) / 1000.0)

    # --- state ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        cfg = self.resolved(cfg)
        conf = float(cfg.get("min_confidence", 0.4))
        grace = float(cfg.get("track_lost_grace_s", 2.0))
        tracker = ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=max(conf, 0.5), lost_s=max(3.0, grace + 1.0))
        return CameraState(camera_id, cfg, tracker)

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        state.cfg = self.resolved(cfg)        # hot-apply: tracker and dwell clocks are kept
        valid = {z["zone_id"] for z in state.cfg["zones"]}
        state.zt = {k: v for k, v in state.zt.items() if k[1] in valid}

    # --- per frame ---
    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        grace = float(cfg.get("track_lost_grace_s", 2.0))
        state.frames += 1
        tracks = state.tracker.update(detections, ts)
        events: list[dict[str, Any]] = []
        for t in tracks:                                   # motion evidence per track (for require_motion zones)
            x1, y1, x2, y2 = t["bbox"]
            foot = ((x1 + x2) / 2, y2)
            m = state.motion.setdefault(t["track_id"], [foot, False, ts])
            if not m[1] and ((foot[0] - m[0][0]) ** 2 + (foot[1] - m[0][1]) ** 2) ** 0.5 >= 0.5 * (y2 - y1):
                m[1] = True
            m[2] = ts
        if state.frames % 50 == 0:                          # forget tracks unseen for 30 s
            state.motion = {k: v for k, v in state.motion.items() if ts - v[2] <= 30}
        objects = {t["track_id"]: {"track_id": t["track_id"], "class": t["class"], "conf": round(t["conf"], 3), "bbox": t["bbox"],
                                   "state": {"zone_id": None, "in_zone": False, "dwell_s": 0.0, "violation": False}} for t in tracks}
        zone_states = []
        for z in cfg["zones"]:
            zid = z["zone_id"]
            if not schedule_active(z.get("schedule"), ts):
                for key in [k for k in state.zt if k[1] == zid]:          # inactive: forget clocks, no events
                    del state.zt[key]
                zone_states.append({"zone_id": zid, "state": "inactive"})
                continue
            classes = set(z["target_classes"])
            for t in tracks:
                if t["class"] not in classes:
                    continue
                if z.get("require_motion") and not state.motion[t["track_id"]][1]:
                    continue                                       # never moved yet: possibly a static false positive
                key = (t["track_id"], zid)
                zt = state.zt.get(key)
                if z.get("whole_frame"):
                    inside = lambda b: True  # noqa: E731  — every tracked target in view is "in the zone"
                else:
                    inside = lambda b: in_zone(b, z["polygon"], z.get("exclusions") or [], z["presence_rule"], z["min_overlap_pct"] / 100.0)  # noqa: E731
                if inside(t["bbox"]):
                    if zt is None:
                        zt = state.zt.setdefault(key, ZoneTrack())
                        # Backdate: the tracker kept this person's boxes since the FIRST detection (including the
                        # frames before the track was confirmed). Start the clock at the earliest moment of the
                        # continuous inside run, not at confirmation (≈ 1–3 frames late at low fps).
                        run_start, run_len = ts, 0
                        for h_ts, h_bbox in reversed(t.get("history", [])):
                            if not inside(h_bbox):
                                break
                            run_start, run_len = h_ts, run_len + 1
                        zt.first_inside_ts = run_start
                        zt.streak = max(0, run_len - 1)       # +1 below for this frame
                    zt.streak += 1
                    if zt.streak == 1 and zt.entered_at is None:
                        zt.first_inside_ts = ts
                    if zt.entered_at is None and zt.streak >= MIN_INSIDE_FRAMES:
                        zt.entered_at = zt.first_inside_ts
                    zt.last_inside_ts, zt.last_bbox, zt.last_conf, zt.cls = ts, t["bbox"], t["conf"], t["class"]
                elif zt is not None:
                    zt.streak = 0                                          # seen outside; grace decides the exit
                    if zt.entered_at is None:
                        del state.zt[key]                                  # never really entered
            # exits, dwell, alerts
            occupied = violation = False
            for key in [k for k in state.zt if k[1] == zid]:
                zt = state.zt[key]
                if ts - zt.last_inside_ts > grace:
                    if zt.alerts:
                        events.append(self._event(state, z, key[0], zt, "ended", ts))
                    del state.zt[key]
                    continue
                if zt.entered_at is None:
                    continue
                dwell = zt.last_inside_ts - zt.entered_at if zt.last_inside_ts < ts else ts - zt.entered_at
                is_violation = dwell >= z["dwell_time_s"]
                occupied = True
                violation = violation or is_violation
                if key[0] in objects:
                    objects[key[0]]["state"] = {"zone_id": zid, "in_zone": zt.last_inside_ts == ts, "dwell_s": round(dwell, 2), "violation": is_violation}
                if is_violation and zt.last_inside_ts == ts:
                    cooldown = z["realert_cooldown_s"]
                    zone_free = zid not in state.zone_last_alert or ts - state.zone_last_alert[zid] >= cooldown
                    # one event per stay; while the same stay continues, re-alert only every `cooldown` s
                    # (cooldown 0 = never re-alert the same stay, it only disables suppression across people)
                    track_free = zt.last_alert_ts is None or (cooldown > 0 and ts - zt.last_alert_ts >= cooldown)
                    if zone_free and track_free:
                        zt.alerts += 1
                        zt.last_alert_ts = state.zone_last_alert[zid] = ts
                        events.append(self._event(state, z, key[0], zt, "created", ts, dwell))
            zone_states.append({"zone_id": zid, "state": "violation" if violation else "occupied" if occupied else "idle"})
        return AlgoOutput(tracked_objects=list(objects.values()), overlay={"zones": zone_states}, candidate_events=events,
                          metrics={"tracks": len(tracks), "frames": state.frames})

    @staticmethod
    def _event(state: CameraState, z: dict[str, Any], track_id: int, zt: ZoneTrack, kind: str, ts: float, dwell: float | None = None) -> dict[str, Any]:
        total = (zt.last_inside_ts - zt.entered_at) if zt.entered_at is not None else 0.0
        return {
            # one key per stay in the zone (all re-alerts of that stay share it, so `ended` closes all of them)
            "kind": kind, "type": "restricted_zone_intrusion", "key": f"{state.camera_id}:{track_id}:{z['zone_id']}:{zt.entered_at}",
            "camera_id": state.camera_id, "track_id": track_id, "zone_id": z["zone_id"], "zone_name": z.get("name") or z["zone_id"],
            "severity": z["severity"], "confidence": round(float(zt.last_conf), 3), "class": zt.cls,
            "dwell_s": round(dwell if dwell is not None else total, 2), "bbox": [round(v, 4) for v in zt.last_bbox],
            "ts": ts, "entered_at": zt.entered_at, "ended_at": zt.last_inside_ts if kind == "ended" else None,
            "polygon": z["polygon"], "exclusions": z.get("exclusions") or [],
        }
