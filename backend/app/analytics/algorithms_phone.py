"""Mobile phone usage (contract §D, architecture: "person → upper-body crop → phone detector → association → persistence").

Stage 1 — persons from the shared YOLOX detector (every analysed frame) → ByteTrack.
Stage 2 — for people (inside the optional `roi`), the upper body is cropped from the frame, upscaled to the stage-2 input
and searched for a COCO `cell phone` with a larger model (`stage2_model`, default "auto": the larger of yolox_tiny and
the detector chosen for the hardware). Measured on the user's
phone clip: on the 640-px frame no model sees the phone (0/16); on the crop yolox_nano finds it in 11/32 checks, yolox_tiny
in 31/32 (≈ 0.2 s per crop on the dev laptop), yolox_s 32/32 at 4× the cost. Stage 2 is rate-limited: each person at
most every `stage2_interval_s`, at most `max_crops_per_frame` crops per frame (round-robin) — cost grows with people, not
cameras.
Association — a phone counts for a person when its centre lies inside that person's upper-body region (hand/head
proximity approximated by the region: no pose model).
Persistence — over the last `min_persistence_s` (at least 3 checks' worth), ≥ 2 positive checks and ≥ 50 % of checks
positive ⇒ `phone_usage` created (one key per episode); `ended` after `clear_s` without a positive check; a person is
re-alerted only after `realert_cooldown_s`.
A visible phone is not proof of use (spec): persistence and association reduce, not remove, false positives.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from ..tracking.bytetrack import ByteTracker, iou_matrix
from .algorithm_base import AlgoOutput, Algorithm, SCHEDULE_SCHEMA, SEVERITY_LABELS, ValidationIssue, ui
from .geometry import point_in_polygon, polygon_issues

SEVERITIES = ("info", "low", "medium", "high", "critical")
PHONE_CLASS = 67                 # COCO "cell phone"
UPPER = (0.15, 0.05, 0.70)       # crop: ±15 % box width, from 5 % above the head to 70 % of the body height
STAGE2_SIZE = 416
STAGE2_MODELS = ("auto", "yolox_nano", "yolox_tiny", "yolox_s", "yolox_m", "yolox_l")
STAGE2_MIN = "yolox_tiny"        # measured: nano finds the phone in 11/32 crops, tiny in 31/32


def stage2_model(name: str) -> str:
    """'auto' → the larger of yolox_tiny and the automatically chosen detector (a GPU that runs yolox_m for the
    persons also checks phones with yolox_m)."""
    if name != "auto":
        return name
    from ..inference.yolox import MODEL_NAMES, selection
    chosen = selection()[0]
    if chosen not in MODEL_NAMES:
        return STAGE2_MIN
    return max(chosen, STAGE2_MIN, key=MODEL_NAMES.index)


def phone_defaults() -> dict[str, Any]:
    return {
        "min_confidence": 0.4,          # person (stage 1)
        "phone_confidence": 0.3,        # phone (stage 2)
        "min_persistence_s": 2.0,
        "clear_s": 10.0,
        "realert_cooldown_s": 120.0,
        "severity": "medium",
        "roi": [],                      # optional polygons where phone use is not allowed; none = whole frame
        "schedule": {"always": True, "windows": []},
        "stage2_model": "auto",         # the larger of yolox_tiny and the detector chosen for this hardware
        "stage2_interval_s": 1.0,
        "max_crops_per_frame": 2,
    }


def upper_region(b: list[float]) -> list[float]:
    """Upper-body crop region of a person box (normalised, clamped)."""
    w, h = b[2] - b[0], b[3] - b[1]
    return [max(0.0, b[0] - UPPER[0] * w), max(0.0, b[1] - UPPER[1] * h), min(1.0, b[2] + UPPER[0] * w), min(1.0, b[1] + UPPER[2] * h)]


@dataclass
class _Track:
    checks: list[tuple[float, bool, list[float] | None, float]] = field(default_factory=list)   # (ts, found, phone box, conf)
    in_use: bool = False
    key: str | None = None
    since: float = 0.0
    last_hit: float = 0.0
    last_alert: float = -1e18


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    tracker: ByteTracker
    tracks: dict[int, _Track] = field(default_factory=dict)
    last_check: dict[tuple[int, int], float] = field(default_factory=dict)   # coarse person position → last stage-2 time
    rr: int = 0
    frames: int = 0


class PhoneUsageAlgorithm(Algorithm):
    id = "phone_usage"
    name = "Mobile Phone Usage"
    editor = "phone"
    description = "Detects a person holding/using a mobile phone for a sustained time (two-stage: person → phone)."
    required_classes = ["person", "cell phone"]
    required_models = ["yolox"]                 # + stage 2 (stage2_model, preloaded at startup)
    typical_fps = 2.0
    needs_spatial_config = False
    overlay_kinds = ["objects", "alerts"]
    caveats = ["A visible phone is not proof of use; persistence and hand/upper-body association reduce false alerts.",
               "Phones are small: accuracy drops with camera distance (the person should be at least ~150 px tall).",
               "Stage 2 runs a larger model on person crops (~0.2 s each on a laptop CPU): many people ⇒ slower checks."]
    CameraState = CameraState

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, **phone_defaults()}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            "min_persistence_s": {"type": "number", "minimum": 0.5, "maximum": 600, **ui("Alert when a phone is used for", essential=True, unit="s", order=1)},
            "schedule": {**SCHEDULE_SCHEMA, **ui("Active hours", essential=True, order=2, widget="schedule")},
            "phone_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Phone confidence", order=10)},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Person confidence", order=11)},
            "clear_s": {"type": "number", "minimum": 1, "maximum": 3600, **ui("Ended after no phone for", unit="s", order=12)},
            "realert_cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400, **ui("Re-alert cooldown (same person)", unit="s", order=13)},
            "stage2_interval_s": {"type": "number", "minimum": 0.2, "maximum": 30, **ui("Check each person every", unit="s", order=14)},
            "max_crops_per_frame": {"type": "integer", "minimum": 1, "maximum": 10, **ui("Phone checks per frame (max)", order=15)},
            "stage2_model": {"enum": list(STAGE2_MODELS), **ui("Phone detector", order=16, labels={
                "auto": "Automatic (recommended)", "yolox_nano": "Fast (misses many phones)", "yolox_tiny": "Balanced", "yolox_s": "Accurate (slow)",
                "yolox_m": "More accurate (GPU)", "yolox_l": "Most accurate (GPU)"})},
            "roi": {"type": "array", "items": {"anyOf": [       # contract §D [{zone_id, polygon}]; plain polygons accepted too
                {"type": "object", "required": ["polygon"], "properties": {
                    "zone_id": {"type": "string"}, "polygon": {"type": "array", "items": point, "minItems": 3}}},
                {"type": "array", "items": point, "minItems": 3}]}},
            "severity": {"enum": list(SEVERITIES), **ui("Severity", order=60, labels=SEVERITY_LABELS)}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        d = phone_defaults()
        out = {**d, **cfg}
        out["schedule"] = {**d["schedule"], **(cfg.get("schedule") or {})}
        roi = out.get("roi") or []
        # contract §D: roi = [{"zone_id", "polygon"}]; plain polygons accepted too
        out["roi"] = [z["polygon"] if isinstance(z, dict) else z for z in roi]
        return out

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        for key, lo, hi in (("min_confidence", 0.05, 0.99), ("phone_confidence", 0.05, 0.99), ("min_persistence_s", 0.5, 600),
                            ("clear_s", 1, 3600), ("realert_cooldown_s", 0, 86400), ("stage2_interval_s", 0.2, 30)):
            if not num(cfg[key]) or not lo <= cfg[key] <= hi:
                issues.append(ValidationIssue(f"config.{key}", f"must be {lo}..{hi}"))
        m = cfg["max_crops_per_frame"]
        if not isinstance(m, int) or isinstance(m, bool) or not 1 <= m <= 10:
            issues.append(ValidationIssue("config.max_crops_per_frame", "must be a whole number 1..10"))
        if cfg["stage2_model"] not in STAGE2_MODELS:
            issues.append(ValidationIssue("config.stage2_model", "must be one of " + ", ".join(STAGE2_MODELS)))
        if cfg["severity"] not in SEVERITIES:
            issues.append(ValidationIssue("config.severity", f"must be one of {', '.join(SEVERITIES)}"))
        for k, poly in enumerate(cfg["roi"]):
            issues += [ValidationIssue(f"config.roi[{k}]{p[len('polygon'):]}", msg) for p, msg in polygon_issues(poly, "polygon")]
        return issues

    # --- inference (inference thread) ---
    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        return get_detector().detect(frame, class_ids={0}, score_thr=0.1)

    def preload(self, cfg: dict[str, Any]) -> list[str]:
        from ..inference.yolox import get_detector
        name = stage2_model(self.resolved(cfg)["stage2_model"])
        get_detector(name)
        return [name]

    def infer_with_state(self, frame: np.ndarray, cfg: dict[str, Any], state: CameraState) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        cfg = self.resolved(cfg)
        persons = self.infer(frame, cfg)
        now = time.monotonic()
        H, W = frame.shape[:2]
        due = []
        for p in persons:
            if p["conf"] < cfg["min_confidence"]:
                continue
            foot = ((p["bbox"][0] + p["bbox"][2]) / 2, p["bbox"][3])
            if cfg["roi"] and not any(point_in_polygon(foot, poly) for poly in cfg["roi"]):
                continue
            pos = (int(foot[0] * 20), int(foot[1] * 20))              # coarse position: rate limit per person place
            if now - state.last_check.get(pos, -1e9) >= cfg["stage2_interval_s"]:
                due.append((pos, p))
        out = list(persons)
        if due:
            k = int(cfg["max_crops_per_frame"])
            start = state.rr % len(due)
            pick = (due[start:] + due[:start])[:k]
            state.rr += k
            stage2 = get_detector(stage2_model(cfg["stage2_model"]))
            for pos, p in pick:
                state.last_check[pos] = now
                r = upper_region(p["bbox"])
                x1, y1, x2, y2 = int(r[0] * W), int(r[1] * H), int(r[2] * W), int(r[3] * H)
                crop = frame[y1:y2, x1:x2]
                if crop.size == 0:
                    continue
                scale = STAGE2_SIZE / max(crop.shape[:2])
                up = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                out.append({"class": "__checked", "conf": 1.0, "bbox": list(p["bbox"])})
                for q in stage2.detect(up, class_ids={PHONE_CLASS}, score_thr=float(cfg["phone_confidence"])):
                    qx1, qy1, qx2, qy2 = q["bbox"]
                    out.append({"class": "cell phone", "conf": q["conf"], "bbox": [
                        round(r[0] + qx1 * (r[2] - r[0]), 4), round(r[1] + qy1 * (r[3] - r[1]), 4),
                        round(r[0] + qx2 * (r[2] - r[0]), 4), round(r[1] + qy2 * (r[3] - r[1]), 4)]})
            if len(state.last_check) > 500:
                state.last_check = {k2: v for k2, v in state.last_check.items() if now - v < 60}
        return out

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        return max(0.005, (detector_warm_ms() or 100.0) / 1000.0) + 0.1      # + share of stage-2 checks

    # --- state ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        cfg = self.resolved(cfg)
        conf = float(cfg["min_confidence"])
        return CameraState(camera_id, cfg, ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=max(conf, 0.5), lost_s=5.0))

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        state.cfg = self.resolved(cfg)

    def summary(self, state: CameraState) -> dict[str, Any]:
        return {"phone_in_use": sum(1 for t in state.tracks.values() if t.in_use)}

    # --- per frame (deterministic, timing from frame_meta) ---
    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        from .algorithms_intrusion import schedule_active
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        state.frames += 1
        tracks = state.tracker.update([d for d in detections if d.get("class") == "person"], ts)
        checked = [d["bbox"] for d in detections if d.get("class") == "__checked"]
        phones = [d for d in detections if d.get("class") == "cell phone"]
        # attribute each stage-2 check to the track with the best-overlapping box
        if checked and tracks:
            ious = iou_matrix(np.array(checked, float), np.array([t["bbox"] for t in tracks], float))
            for i, box in enumerate(checked):
                j = int(ious[i].argmax())
                if ious[i, j] < 0.3:
                    continue
                region = upper_region(box)
                hits = [p for p in phones if region[0] <= (p["bbox"][0] + p["bbox"][2]) / 2 <= region[2]
                        and region[1] <= (p["bbox"][1] + p["bbox"][3]) / 2 <= region[3]]
                best = max(hits, key=lambda p: p["conf"], default=None)
                tr = state.tracks.setdefault(tracks[j]["track_id"], _Track())
                tr.checks.append((ts, best is not None, best["bbox"] if best else None, best["conf"] if best else 0.0))
        events: list[dict[str, Any]] = []
        active = schedule_active(cfg["schedule"], ts)
        window = max(float(cfg["min_persistence_s"]), 3 * float(cfg["stage2_interval_s"]))
        by_id = {t["track_id"]: t for t in tracks}
        for tid, tr in list(state.tracks.items()):
            tr.checks = [c for c in tr.checks if ts - c[0] <= max(window, float(cfg["clear_s"])) + 1]
            recent = [c for c in tr.checks if ts - c[0] <= window]
            pos = [c for c in recent if c[1]]
            if pos:
                tr.last_hit = max(c[0] for c in pos)
            sustained = len(pos) >= 2 and len(pos) >= 0.5 * len(recent) and pos[-1][0] - pos[0][0] >= 0.5 * float(cfg["min_persistence_s"])
            if not tr.in_use and sustained and active:
                tr.in_use, tr.since = True, pos[0][0]
                if ts - tr.last_alert >= float(cfg["realert_cooldown_s"]):
                    tr.last_alert, tr.key = ts, f"{state.camera_id}:phone:{tid}:{ts}"
                    t = by_id.get(tid)
                    person = t["bbox"] if t else None
                    best = max(pos, key=lambda c: c[3])
                    events.append({"kind": "created", "type": "phone_usage", "key": tr.key, "camera_id": state.camera_id,
                                   "track_id": tid, "zone_id": None, "class": "person", "severity": cfg["severity"],
                                   "confidence": round(best[3], 3), "bbox": [round(v, 4) for v in person] if person else best[2],
                                   "ts": ts, "dwell_s": None, "entered_at": tr.since, "label": f"person #{tid} using a phone",
                                   "boxes": [{"bbox": best[2], "label": f"phone {best[3]:.2f}"}],
                                   "extra": {"phone_bbox": best[2], "phone_confidence": round(best[3], 3),
                                             "positive_checks": len(pos), "checks": len(recent)}})
            elif tr.in_use and (ts - tr.last_hit > float(cfg["clear_s"]) or not active):
                tr.in_use = False
                if tr.key:
                    events.append({"kind": "ended", "key": tr.key, "camera_id": state.camera_id, "ts": ts, "ended_at": tr.last_hit,
                                   "dwell_s": round(tr.last_hit - tr.since, 2), "extra": {"duration_s": round(tr.last_hit - tr.since, 2)}})
                    tr.key = None
            if tid not in by_id and not tr.in_use and ts - (tr.checks[-1][0] if tr.checks else 0) > 60:
                del state.tracks[tid]
        alerts = []
        objects = []
        for t in tracks:
            tr = state.tracks.get(t["track_id"])
            in_use = bool(tr and tr.in_use)
            objects.append({"track_id": t["track_id"], "class": "person", "conf": round(t["conf"], 3), "bbox": t["bbox"],
                            "state": {"phone_in_use": in_use}})
            if in_use and tr and tr.checks:
                last = next((c for c in reversed(tr.checks) if c[1]), None)
                if last:
                    alerts.append({"kind": "phone", "bbox": last[2], "conf": round(last[3], 3)})
        return AlgoOutput(tracked_objects=objects, overlay={"alerts": alerts}, candidate_events=events,
                          metrics={"frames": state.frames, "phone_in_use": sum(1 for t in state.tracks.values() if t.in_use)})
