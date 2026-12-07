"""Fire & smoke (contract §F, architecture table: "own detector (no tracker dependency) → temporal persistence →
false-positive gates"). Supplementary alert only — never a replacement for certified smoke/heat detectors.

Per frame:
1. Gates: class enabled, area ≥ `min_area`, not mostly inside an `exclusion_masks` polygon (centre inside, or > 50 % of the
   box), fire boxes need `feat.color_ratio ≥ 0.08` when `color_gate` (flame colours; set by the model wrapper).
2. Regions (per kind) are associated by OVERLAP, not by a tracker: flames and smoke change shape every frame, which breaks
   box trackers (ID churn ⇒ a burning region would "end" and the new one be muted by the cooldown). A detection
   ≥ `keep_conf` joins the region it overlaps most (IoU, or ≥ 30 % of the smaller box); one ≥ `enter_conf` that joins
   nothing starts a new region.
3. Confirmation, counted over ANALYSED frames (any rate, 1 fps included): ≥ `min_persistence_s` since the region appeared
   and hit ratio ≥ `min_hit_ratio` — or the fast path: `fast_hits` consecutive hits with conf ≥ `fast_conf`.
   An unconfirmed region with no hit for `min_persistence_s` is dropped.
4. Events: `fire_detected` / `smoke_detected` `created` once per confirmed region; `updated` when the region's area has
   grown ≥ 50 % since the last report (smoke spreading); `ended` after `clear_s` without a matching detection — all with the
   region's key. `cooldown_s`: a region that appears where an alert of the same kind was raised within the cooldown is not
   re-alerted (flicker of the same fire); a separate region elsewhere always alerts.
Contract names are accepted: `fire/smoke.min_confidence` (= enter_conf) and `realert_cooldown_s` (= cooldown_s).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .algorithm_base import AlgoOutput, Algorithm, SEVERITY_LABELS, ValidationIssue, ui
from .geometry import bbox_overlap_ratio, point_in_polygon, polygon_issues

SEVERITIES = ("info", "low", "medium", "high", "critical")
KINDS = ("fire", "smoke")
COLOR_GATE_MIN = 0.08
GROWTH_REPORT = 1.5


def fire_smoke_defaults() -> dict[str, Any]:
    return {
        "fire": {"enabled": True, "enter_conf": 0.5, "keep_conf": 0.3},
        "smoke": {"enabled": True, "enter_conf": 0.45, "keep_conf": 0.3},
        "min_persistence_s": 2.0,
        "min_hit_ratio": 0.6,
        "fast_conf": 0.85,
        "fast_hits": 2,
        "min_area": 0.0005,
        "color_gate": True,
        "exclusion_masks": [],
        "clear_s": 5.0,
        "cooldown_s": 120.0,
        "severity": {"fire": "critical", "smoke": "high"},
    }


def box_iou(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = lambda r: max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])  # noqa: E731
    return inter / max(area(a) + area(b) - inter, 1e-12)


def overlap_score(a: list[float], b: list[float]) -> float:
    """max(IoU, intersection / smaller area): a small flame inside a growing smoke box still matches its region."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return max(box_iou(a, b), inter / max(small, 1e-12))


def area(b: list[float]) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


@dataclass
class _Region:
    kind: str
    region_id: int
    first_ts: float
    box: list[float]
    conf: float = 0.0
    frames: int = 0                    # analysed frames since the region appeared
    hits: int = 0
    fast_run: int = 0
    last_hit_ts: float = 0.0
    confirmed: bool = False
    alerted: bool = False
    key: str = ""
    reported_area: float = 0.0
    first_area: float = 0.0
    drop: bool = False


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    regions: list[_Region] = field(default_factory=list)
    next_id: int = 1
    recent_alerts: list[tuple[str, float, list[float]]] = field(default_factory=list)   # (kind, ts, box)
    frames: int = 0
    classic: Any = None                  # built-in detector instance (only when no trained model is installed)


class FireSmokeAlgorithm(Algorithm):
    id = "fire_smoke"
    name = "Smoke & Fire"
    editor = "fire_smoke"
    description = "Flame / smoke detection with persistence (supplementary alert only)."
    required_classes = ["fire", "smoke"]
    required_models = ["fire_smoke"]
    needs_spatial_config = False
    overlay_kinds = ["alerts"]
    _Region = _Region
    CameraState = CameraState

    @staticmethod
    def _has_model() -> bool:
        from ..inference.fire_smoke_model import model_available
        return model_available()[0]

    @property
    def typical_fps(self) -> float:                           # type: ignore[override]
        # trained model ≈ 60–100 ms/frame → 1 fps; the built-in detector costs a few ms and needs ≥ 4 fps (measured:
        # at 2 fps short flames never persist long enough to alert, at 4 fps they do with 0 false alerts)
        return 1.0 if self._has_model() else 4.0

    @property
    def caveats(self) -> list[str]:                           # type: ignore[override]
        base = ["Supplementary alert only: never a replacement for certified smoke/heat detectors.",
                "Welding, steam and sun glare are look-alikes: draw exclusion masks over known sources."]
        if self._has_model():
            return base
        return ["Built-in colour + motion detector (no trained model installed): lower accuracy. Best on fixed cameras; "
                "moving or colourless (grey-scale) footage and thin smoke are not reliably detected.", *base]

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, **fire_smoke_defaults()}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}

        def kind(label: str, order: int) -> dict[str, Any]:
            return {"type": "object", "properties": {
                "enabled": {"type": "boolean", **ui(f"Detect {label}", essential=True, order=order)},
                "enter_conf": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui(f"{label.capitalize()} confidence to alert", order=order + 10)},
                "keep_conf": {"type": "number", "minimum": 0.05, "maximum": 0.99},
                "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99}}}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1}, "fire": kind("fire", 1), "smoke": kind("smoke", 2),
            "min_persistence_s": {"type": "number", "minimum": 0.1, "maximum": 300, **ui("Must persist for", unit="s", order=20)},
            "min_hit_ratio": {"type": "number", "minimum": 0, "maximum": 1},
            "fast_conf": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Alert at once above confidence", order=21)},
            "fast_hits": {"type": "integer", "minimum": 1, "maximum": 100},
            "min_area": {"type": "number", "minimum": 0, "maximum": 1},
            "color_gate": {"type": "boolean", **ui("Require flame colours for fire", order=22)},
            "exclusion_masks": {"type": "array", "items": {"type": "array", "items": point, "minItems": 3}},
            "clear_s": {"type": "number", "minimum": 0.1, "maximum": 3600, **ui("Ended after nothing seen for", unit="s", order=23)},
            "cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400, **ui("Re-alert cooldown (same place)", unit="s", order=24)},
            "realert_cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400},
            "severity": {"type": "object", "properties": {
                "fire": {"enum": list(SEVERITIES), **ui("Fire severity", order=60, labels=SEVERITY_LABELS)},
                "smoke": {"enum": list(SEVERITIES), **ui("Smoke severity", order=61, labels=SEVERITY_LABELS)}}}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        d = fire_smoke_defaults()
        out = {**d, **cfg}
        for kind in KINDS:
            given = cfg.get(kind) if isinstance(cfg.get(kind), dict) else {}
            merged = {**d[kind], **given}
            if "min_confidence" in given and "enter_conf" not in given:      # contract §F name
                merged["enter_conf"] = given["min_confidence"]
                merged["keep_conf"] = min(merged["keep_conf"], given["min_confidence"]) if isinstance(given["min_confidence"], (int, float)) else merged["keep_conf"]
            merged.pop("min_confidence", None)
            out[kind] = merged
        if "realert_cooldown_s" in cfg and "cooldown_s" not in cfg:            # contract §F name
            out["cooldown_s"] = cfg["realert_cooldown_s"]
        out.pop("realert_cooldown_s", None)
        out["severity"] = {**d["severity"], **(cfg.get("severity") or {})}
        out["exclusion_masks"] = out.get("exclusion_masks") or []
        return out

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        for kind in KINDS:
            kc, p = cfg[kind], f"config.{kind}"
            for key in ("enter_conf", "keep_conf"):
                if not num(kc.get(key)) or not 0.05 <= kc[key] <= 0.99:
                    issues.append(ValidationIssue(f"{p}.{key}", "must be between 0.05 and 0.99"))
            if num(kc.get("enter_conf")) and num(kc.get("keep_conf")) and kc["keep_conf"] > kc["enter_conf"]:
                issues.append(ValidationIssue(f"{p}.keep_conf", "must be ≤ enter_conf"))
            if not isinstance(kc.get("enabled"), bool):
                issues.append(ValidationIssue(f"{p}.enabled", "must be true or false"))
        ranges = (("min_persistence_s", 0.1, 300), ("min_hit_ratio", 0, 1), ("fast_conf", 0.05, 0.99), ("min_area", 0, 1),
                  ("clear_s", 0.1, 3600), ("cooldown_s", 0, 86400))
        for key, lo, hi in ranges:
            if not num(cfg[key]) or not lo <= cfg[key] <= hi:
                issues.append(ValidationIssue(f"config.{key}", f"must be {lo}..{hi}"))
        if not isinstance(cfg["fast_hits"], int) or isinstance(cfg["fast_hits"], bool) or not 1 <= cfg["fast_hits"] <= 100:
            issues.append(ValidationIssue("config.fast_hits", "must be an integer 1..100"))
        if not isinstance(cfg["color_gate"], bool):
            issues.append(ValidationIssue("config.color_gate", "must be true or false"))
        for kind in KINDS:
            if cfg["severity"].get(kind) not in SEVERITIES:
                issues.append(ValidationIssue(f"config.severity.{kind}", f"must be one of {', '.join(SEVERITIES)}"))
        for k, mask in enumerate(cfg["exclusion_masks"]):
            issues += [ValidationIssue(f"config.exclusion_masks[{k}]{path[len('polygon'):]}", msg) for path, msg in polygon_issues(mask, "polygon")]
        return issues

    # --- inference (own model, never the shared person detector) ---
    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.fire_smoke_model import get_fire_smoke_detector
        return get_fire_smoke_detector().detect(frame, score_thr=0.1)

    def preload(self, cfg: dict[str, Any]) -> list[str]:
        if self._has_model():
            from ..inference.fire_smoke_model import get_fire_smoke_detector
            return [get_fire_smoke_detector().info()["name"]]
        return ["built-in colour+motion"]

    def infer_with_state(self, frame: np.ndarray, cfg: dict[str, Any], state: CameraState) -> list[dict[str, Any]]:
        if self._has_model():
            return self.infer(frame, cfg)
        if state.classic is None:                             # built-in detector keeps this camera's previous frame
            from ..inference.fire_smoke_classic import ClassicFireSmoke
            state.classic = ClassicFireSmoke()
        return state.classic.detect(frame, score_thr=0.1)

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.fire_smoke_model import get_fire_smoke_detector, model_available
        if not model_available()[0]:
            return 0.02                                       # built-in detector: measured median 18 ms per 640-px frame
        return max(0.005, (get_fire_smoke_detector().warm_ms or 100.0) / 1000.0)

    # --- state ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        return CameraState(camera_id, self.resolved(cfg))

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        state.cfg = self.resolved(cfg)          # regions and their clocks are kept

    def summary(self, state: CameraState) -> dict[str, Any]:
        return {kind: sum(1 for r in state.regions if r.kind == kind and r.confirmed) for kind in KINDS}

    # --- per frame ---
    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        state.frames += 1
        events: list[dict[str, Any]] = []
        for kind in KINDS:
            kc = cfg[kind]
            dets = [d for d in detections if self._passes_gates(d, kind, cfg)] if kc["enabled"] else []
            regions = [r for r in state.regions if r.kind == kind]
            for r in regions:
                r.frames += 1
            matched: set[int] = set()
            for d in sorted(dets, key=lambda d: -d["conf"]):          # deterministic: strongest first
                best = max(regions, key=lambda r: overlap_score(r.box, d["bbox"]), default=None)
                score = overlap_score(best.box, d["bbox"]) if best else 0.0
                if best is not None and (box_iou(best.box, d["bbox"]) > 0 or score >= 0.3):
                    if best.region_id in matched:                       # second piece of the same region: grow its box
                        b = best.box
                        best.box = [min(b[0], d["bbox"][0]), min(b[1], d["bbox"][1]), max(b[2], d["bbox"][2]), max(b[3], d["bbox"][3])]
                        continue
                    matched.add(best.region_id)
                    best.box, best.conf, best.hits, best.last_hit_ts = list(d["bbox"]), d["conf"], best.hits + 1, ts
                    best.fast_run = best.fast_run + 1 if d["conf"] >= cfg["fast_conf"] else 0
                elif d["conf"] >= kc["enter_conf"]:
                    r = _Region(kind, state.next_id, ts, list(d["bbox"]), d["conf"], frames=1, hits=1,
                                fast_run=1 if d["conf"] >= cfg["fast_conf"] else 0, last_hit_ts=ts, first_area=area(d["bbox"]))
                    state.next_id += 1
                    state.regions.append(r)
                    regions.append(r)
                    matched.add(r.region_id)
            for r in regions:
                if r.region_id not in matched:
                    r.fast_run = 0
                events += self._advance(state, r, ts)
        state.regions = [r for r in state.regions if not r.drop]
        if state.frames % 20 == 0:
            horizon = float(cfg["cooldown_s"])
            state.recent_alerts = [a for a in state.recent_alerts if ts - a[1] <= horizon]
        alerts = [{"kind": r.kind, "bbox": [round(v, 4) for v in r.box], "conf": round(r.conf, 3), "region_id": r.region_id}
                  for r in state.regions if r.confirmed]
        return AlgoOutput(tracked_objects=[], overlay={"alerts": alerts}, candidate_events=events,
                          metrics={"frames": state.frames, "regions": len(alerts)})

    # ------------------------------------------------------------------ helpers
    def _passes_gates(self, d: dict[str, Any], kind: str, cfg: dict[str, Any]) -> bool:
        if str(d.get("class", "")).lower() != kind or len(d.get("bbox") or []) != 4:
            return False
        if float(d.get("conf", 0.0)) < cfg[kind]["keep_conf"] or area(d["bbox"]) < cfg["min_area"]:
            return False
        if self._in_exclusion(d["bbox"], cfg["exclusion_masks"]):
            return False
        if kind == "fire" and cfg["color_gate"] and float((d.get("feat") or {}).get("color_ratio", 0.0)) < COLOR_GATE_MIN:
            return False
        return True

    def _advance(self, state: CameraState, r: _Region, ts: float) -> list[dict[str, Any]]:
        cfg = state.cfg
        out: list[dict[str, Any]] = []
        if not r.confirmed:
            fast = r.fast_run >= int(cfg["fast_hits"])
            slow = ts - r.first_ts >= float(cfg["min_persistence_s"]) and r.hits / max(r.frames, 1) >= float(cfg["min_hit_ratio"])
            if fast or slow:
                r.confirmed = True
                r.key = f"{state.camera_id}:{r.kind}:{r.region_id}:{r.first_ts}"
                if self._may_alert(state, r, ts):
                    r.alerted, r.reported_area = True, area(r.box)
                    state.recent_alerts.append((r.kind, ts, list(r.box)))
                    out.append(self._event(state, r, "created", ts))
            elif ts - r.last_hit_ts > float(cfg["min_persistence_s"]):
                r.drop = True                                           # never confirmed
            return out
        if ts - r.last_hit_ts >= float(cfg["clear_s"]):
            if r.alerted:
                out.append(self._event(state, r, "ended", ts))
            r.drop = True
        elif r.alerted and r.last_hit_ts == ts and area(r.box) >= GROWTH_REPORT * max(r.reported_area, 1e-9):
            r.reported_area = area(r.box)
            out.append(self._event(state, r, "updated", ts))
        return out

    def _may_alert(self, state: CameraState, r: _Region, ts: float) -> bool:
        cooldown = float(state.cfg["cooldown_s"])
        return not any(kind == r.kind and ts - t0 < cooldown and (box_iou(b, r.box) > 0 or overlap_score(b, r.box) >= 0.3)
                       for kind, t0, b in state.recent_alerts)

    def _event(self, state: CameraState, r: _Region, kind: str, ts: float) -> dict[str, Any]:
        growth = round(area(r.box) / max(r.first_area, 1e-9) - 1.0, 4)
        extra = {"region_id": r.region_id, "area": round(area(r.box), 5), "area_growth": growth}
        if kind == "ended":
            return {"kind": "ended", "key": r.key, "camera_id": state.camera_id, "class": r.kind, "ts": ts, "ended_at": r.last_hit_ts,
                    "dwell_s": round(r.last_hit_ts - r.first_ts, 2), "extra": extra}
        if kind == "updated":
            return {"kind": "updated", "key": r.key, "camera_id": state.camera_id, "class": r.kind, "ts": ts, "extra": extra}
        return {"kind": "created", "type": f"{r.kind}_detected", "key": r.key, "camera_id": state.camera_id, "track_id": None,
                "zone_id": None, "class": r.kind, "severity": state.cfg["severity"][r.kind], "confidence": round(float(r.conf), 3),
                "bbox": [round(v, 4) for v in r.box], "ts": ts, "dwell_s": None, "entered_at": r.first_ts,
                "label": f"{r.kind.upper()} {r.conf:.2f}", "extra": extra}

    @staticmethod
    def _in_exclusion(bbox: list[float], masks: list[list[list[float]]]) -> bool:
        cx, cy = (bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0
        return any(point_in_polygon((cx, cy), m) or (area(bbox) > 1e-12 and bbox_overlap_ratio(bbox, m) > 0.5) for m in masks)
