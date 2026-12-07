"""PPE & shop-floor safety (`ppe_safety`): protective equipment, phone in hand, talking, sleeping — per person.

Stage 1 — persons from the shared YOLOX detector (every analysed frame) → ByteTrack, exactly like `phone_usage`.
Stage 2 — in `infer_with_state()` only, rate limited like phone_usage (each person at most every `stage2_interval_s`, at
most `max_crops_per_frame` persons per frame, round-robin): the person's body (box ±10 %) goes to the PPE model
(`inference/ppe_model.py`, YOLOv8-style ONNX + `.classes.json`) and, with `rules.phone_in_hand`, the phone_usage upper-body
crop to the COCO phone detector. Results travel as DETECTIONS in frame coordinates, so `process()` is deterministic and
testable without any model:
  {"class": "__ppe_checked", "bbox": person, "feat": {"items": {item: {positive, negative}}, "model": name}}  one per check
  {"class": "ppe:helmet" | "ppe:!helmet", "conf", "bbox"}   item present / explicitly "NO-…"
  {"class": "__checked", "bbox": person} + {"class": "cell phone", ...}                            phone_usage's format
  person detections carry feat.patch (24×24 grey) when `rules.sleeping` — inactivity's motion signal.
Compliance per person and required item. The item's region is normalised to the person box (±15 % width): helmet, goggles,
mask y 0–0.30, vest 0.15–0.70, gloves the whole box, shoes 0.80–1.05. A check says
  present  — a positive class of the item has its centre in the region;
  missing  — a negative class ("NO-Hardhat") is in the region, or the model HAS the positive class, none was found, the
             person is at least `min_person_px` tall and the region lies inside the frame (a person cut by the frame edge,
             or too small to see, is not "missing");
  unknown  — everything else. Unknown never alerts.
Violation of an item = over the window max(`min_persistence_s`, 3 × interval): ≥ 3 checks and ≥ 60 % of them missing.
Required items come from the zone the person's feet stand in (zone `required_items` overrides the global ones; a zone's
`schedule` the global one); without zones the whole frame applies. With zones, people outside every zone are not checked.
Events: one key per person episode (`ended` after `clear_s` without violation or absence; a person is re-alerted only
after `realert_cooldown_s`); a further item going missing while the episode is open → `updated`. Plugin data lives in `extra`.
  ppe_missing  — PPE as above;   phone_in_hand — ≥ 2 positive checks, ≥ 50 % of the window (phone_usage's rule);
  talking      — two people closer than `talk_distance` person heights (feet), both feet moved < 0.1 × height for
                 `talk_min_s`; low-confidence info event, off by default, no mouth/phone evidence;
  sleeping     — still for `sleep_after_s` (inactivity's patch energy, only people seen moving before) or lying posture
                 (box wider than tall) for 15 s; inactivity is not proof of sleeping, events are for review.
Without a PPE model the plugin is `available = False` (descriptor shows how to install it); process() works regardless.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from ..tracking.bytetrack import ByteTracker, iou_matrix
from .algorithm_base import AlgoOutput, Algorithm, SCHEDULE_SCHEMA, SEVERITY_LABELS, ValidationIssue, frame_wh, ui
from .algorithms_inactivity import EMA, LYING_RATIO, MOVED_HEIGHTS, MOVING_SHARE, PATCH, still_threshold
from .algorithms_phone import PHONE_CLASS, STAGE2_SIZE, stage2_model, upper_region
from .geometry import point_in_polygon, polygon_issues

SEVERITIES = ("info", "low", "medium", "high", "critical")
ITEMS = ("helmet", "vest", "gloves", "shoes", "goggles", "mask")
ITEM_TITLES = {"helmet": "Helmet", "vest": "Safety vest", "gloves": "Gloves", "shoes": "Safety shoes", "goggles": "Goggles", "mask": "Mask"}
REGIONS = {"helmet": (0.0, 0.30), "goggles": (0.0, 0.30), "mask": (0.0, 0.30), "vest": (0.15, 0.70), "gloves": (0.0, 1.0), "shoes": (0.80, 1.05)}
REGION_PAD_X = 0.15
EDGE = 0.005                        # a person box this close to a frame edge is cut by it
BODY_PAD = 0.10
VIOLATION_SHARE = 0.6
MIN_CHECKS = 3
LYING_S = 15.0
SLEEP_GRACE_S = 15.0
STILL_MOVE = 0.1                    # talking: feet moved less than this × person height
RULES = ("ppe", "phone_in_hand", "talking", "sleeping")
INSTALL_HINT = ("PPE model not installed: place the YOLOv8 ONNX as models/ppe.onnx with models/ppe.classes.json "
                "(a JSON list of its class names), or set VMS_PPE_MODEL.")


def ppe_defaults() -> dict[str, Any]:
    return {
        "required_items": ["helmet", "vest"],
        "min_persistence_s": 5.0,
        "schedule": {"always": True, "windows": []},
        "zones": [],                       # [{zone_id, name, polygon, required_items?, schedule?}]; none = whole frame
        "rules": {"ppe": True, "phone_in_hand": False, "talking": False, "sleeping": False},
        "severity": {"ppe_missing": "high", "phone_in_hand": "medium", "talking": "info", "sleeping": "medium"},
        "ppe_confidence": 0.3,
        "min_confidence": 0.3,             # person (stage 1)
        "min_person_px": 120,
        "clear_s": 10.0,
        "realert_cooldown_s": 300.0,
        "stage2_interval_s": 1.0,
        "max_crops_per_frame": 2,
        "sleep_after_s": 300.0,
        "posture_check": True,             # sleeping rule: also a lying posture (as inactivity)
        "talk_distance": 0.8,
        "talk_min_s": 60.0,
    }


def item_region(b: list[float], item: str) -> list[float]:
    """The part of the frame where `item` is expected for a person box (normalised, NOT clamped)."""
    w, h = b[2] - b[0], b[3] - b[1]
    r0, r1 = REGIONS[item]
    return [b[0] - REGION_PAD_X * w, b[1] + r0 * h, b[2] + REGION_PAD_X * w, b[1] + r1 * h]


def body_region(b: list[float]) -> list[float]:
    w, h = b[2] - b[0], b[3] - b[1]
    return [max(0.0, b[0] - BODY_PAD * w), max(0.0, b[1] - BODY_PAD * h), min(1.0, b[2] + BODY_PAD * w), min(1.0, b[3] + BODY_PAD * h)]


def _centre_in(box: list[float], region: list[float]) -> bool:
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return region[0] <= cx <= region[2] and region[1] <= cy <= region[3]


def item_status(item: str, person: list[float], dets: list[dict[str, Any]], caps: dict[str, dict[str, bool]] | None,
                frame_h_px: float, min_person_px: float, min_conf: float = 0.0) -> tuple[str, float, list[float]]:
    """(status, confidence, box) of one item for one person after one check. status ∈ ok | missing | unknown.
    `dets` are the item detections of that check (`ppe:<item>` positive, `ppe:!<item>` negative); `caps` what the model can
    output for the item ({"positive", "negative"}); box = the evidence box, or the expected region when inferred."""
    region = item_region(person, item)
    pos = [d for d in dets if d["class"] == f"ppe:{item}" and d["conf"] >= min_conf and _centre_in(d["bbox"], region)]
    neg = [d for d in dets if d["class"] == f"ppe:!{item}" and d["conf"] >= min_conf and _centre_in(d["bbox"], region)]
    best_pos = max(pos, key=lambda d: d["conf"], default=None)
    best_neg = max(neg, key=lambda d: d["conf"], default=None)
    if best_pos and (not best_neg or best_pos["conf"] >= best_neg["conf"]):
        return "ok", float(best_pos["conf"]), list(best_pos["bbox"])
    if best_neg:
        return "missing", float(best_neg["conf"]), list(best_neg["bbox"])
    tall_enough = (person[3] - person[1]) * frame_h_px >= min_person_px
    inside = region[1] >= -0.002 and region[3] <= 1.002
    # the detector clips boxes to the frame: a person touching an edge is cut there, so what lies beyond it is not "missing"
    side_cut = person[0] <= EDGE or person[2] >= 1.0 - EDGE
    top_cut = person[1] <= EDGE and item in ("helmet", "goggles", "mask")
    if (caps or {}).get(item, {}).get("positive") and tall_enough and inside and not side_cut and not top_cut:
        return "missing", 0.0, [round(min(max(v, 0.0), 1.0), 4) for v in region]
    return "unknown", 0.0, [round(min(max(v, 0.0), 1.0), 4) for v in region]


@dataclass
class _Ep:
    """One episode (per person and rule): open from the first positive sample until `clear_s` without one."""
    open: bool = False
    key: str | None = None
    since: float = 0.0
    last_ok: float = 0.0
    last_alert: float = -1e18
    reported: set[str] = field(default_factory=set)


@dataclass
class _Person:
    last_seen: float = 0.0
    bbox: list[float] = field(default_factory=list)
    ppe_checks: list[tuple[float, dict[str, tuple[str, float, list[float]]]]] = field(default_factory=list)
    phone_checks: list[tuple[float, bool, list[float] | None, float]] = field(default_factory=list)
    eps: dict[str, _Ep] = field(default_factory=dict)
    zone: dict[str, Any] | None = None
    req: list[str] = field(default_factory=list)
    violating: list[str] = field(default_factory=list)
    # sleeping
    patch: np.ndarray | None = None
    energy: float | None = None
    samples: list[tuple[float, float]] = field(default_factory=list)
    origin: tuple[float, float] | None = None
    has_moved: bool = False
    still_since: float | None = None
    lying_since: float | None = None
    # talking
    feet: list[tuple[float, float, float]] = field(default_factory=list)      # (ts, x px, y px)
    height_px: float = 0.0


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    tracker: ByteTracker
    people: dict[int, _Person] = field(default_factory=dict)
    pairs: dict[tuple[int, int], _Ep] = field(default_factory=dict)
    pair_close: dict[tuple[int, int], float] = field(default_factory=dict)
    last_check: dict[tuple[int, int], float] = field(default_factory=dict)
    rr: int = 0
    frames: int = 0
    last_ts: float = 0.0
    model: str = ""
    ppe_ok: bool = True                  # PPE model usable (checked once per state; cleared when it fails to load or run)


class PpeSafetyAlgorithm(Algorithm):
    id = "ppe_safety"
    name = "PPE & shop-floor safety"
    editor = "ppe"
    description = ("Checks each person for required protective equipment (helmet, vest, gloves, safety shoes, goggles, mask), "
                   "and optionally phone use, talking and sleeping.")
    required_classes = ["person"]
    required_models = ["yolox", "ppe"]
    typical_fps = 2.0
    needs_spatial_config = False
    overlay_kinds = ["objects", "alerts"]
    caveats = ["Needs a PPE model (YOLOv8 ONNX + class list) installed on this PC; accuracy depends on that model and has to be checked on your own footage.",
               "People smaller than about 120 px (or cut by the frame edge) are not judged: missing items are only reported when they should be visible.",
               "Talking and sleeping are low-confidence signals for review; no pose or audio model is used.",
               "Each person is checked about once a second: many people ⇒ slower checks. Crowded scenes may never alert: a person needs at least 3 checks "
               "inside the window max(alert time, 3 × check interval), and only 'people checked per frame' × analysis fps checks happen per second. "
               "Rule of thumb: people ≲ (people checked per frame × fps × window) / 3, e.g. 2 × 2 fps × 5 s / 3 ≈ 6 people; raise 'people checked per frame' or the alert time for more."]
    CameraState = CameraState

    # --- availability: depends on the PPE model files only ---
    @property
    def available(self) -> bool:                                      # type: ignore[override]
        from ..inference.ppe_model import model_available
        return model_available()[0]

    @property
    def unavailable_reason(self) -> str:                              # type: ignore[override]
        from ..inference.ppe_model import model_available
        ok, reason = model_available()
        return "" if ok else f"{INSTALL_HINT} ({reason})"

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, **ppe_defaults()}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        sev = lambda title, order: {"enum": list(SEVERITIES), **ui(title, order=order, labels=SEVERITY_LABELS)}  # noqa: E731
        items = {"type": "array", "items": {"enum": list(ITEMS)}}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            "required_items": {**items, "minItems": 1, **ui("Required protective equipment", essential=True, order=1, presets=[
                {"label": "Helmet + vest", "value": ["helmet", "vest"]},
                {"label": "Helmet + vest + gloves", "value": ["helmet", "vest", "gloves"]},
                {"label": "Helmet + vest + safety shoes", "value": ["helmet", "vest", "shoes"]},
                {"label": "Helmet only", "value": ["helmet"]},
                {"label": "Vest only", "value": ["vest"]},
                {"label": "All six items", "value": list(ITEMS)}])},
            "min_persistence_s": {"type": "number", "minimum": 0.5, "maximum": 600, **ui("Alert when missing for", essential=True, unit="s", order=2)},
            "schedule": {**SCHEDULE_SCHEMA, **ui("Active hours", essential=True, order=3, widget="schedule")},
            "rules": {"type": "object", "properties": {
                "ppe": {"type": "boolean", **ui("Check protective equipment", order=10)},
                "phone_in_hand": {"type": "boolean", **ui("Alert on phone in hand", order=11)},
                "talking": {"type": "boolean", **ui("Report people standing and talking (low confidence)", order=12)},
                "sleeping": {"type": "boolean", **ui("Report sleeping / lying people", order=13)}}},
            "ppe_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("PPE confidence", order=20)},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Person confidence", order=21)},
            "min_person_px": {"type": "number", "minimum": 20, "maximum": 2000, **ui("Smallest person judged", unit="px", order=22,
                                                                                      help="Missing items are only reported for people at least this tall.")},
            "clear_s": {"type": "number", "minimum": 1, "maximum": 3600, **ui("Ended after compliant for", unit="s", order=23)},
            "realert_cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400, **ui("Re-alert cooldown (same person)", unit="s", order=24)},
            "stage2_interval_s": {"type": "number", "minimum": 0.2, "maximum": 30, **ui("Check each person every", unit="s", order=25)},
            "max_crops_per_frame": {"type": "integer", "minimum": 1, "maximum": 10, **ui("People checked per frame (max)", order=26)},
            "posture_check": {"type": "boolean", **ui("Sleeping: also alert on a lying posture", order=27.5)},
            "sleep_after_s": {"type": "number", "minimum": 10, "maximum": 86400, **ui("Sleeping after motionless for", unit="s", order=27)},
            "talk_distance": {"type": "number", "minimum": 0.2, "maximum": 3, **ui("Talking: distance", order=28, help="In person heights, measured between the feet.")},
            "talk_min_s": {"type": "number", "minimum": 5, "maximum": 3600, **ui("Talking: standing together for", unit="s", order=29)},
            "severity": {"type": "object", "properties": {
                "ppe_missing": sev("Severity: protective equipment missing", 60),
                "phone_in_hand": sev("Severity: phone in hand", 61),
                "talking": sev("Severity: talking", 62),
                "sleeping": sev("Severity: sleeping", 63)}},
            "zones": {"type": "array", "items": {"type": "object", "required": ["zone_id", "polygon"], "properties": {
                "zone_id": {"type": "string"}, "name": {"type": "string"}, "polygon": {"type": "array", "items": point, "minItems": 3},
                "required_items": items, "schedule": SCHEDULE_SCHEMA}}}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        d = ppe_defaults()
        out = {**d, **cfg}
        out["schedule"] = {**d["schedule"], **(cfg.get("schedule") or {})}
        out["rules"] = {**d["rules"], **(cfg.get("rules") or {})}
        out["severity"] = {**d["severity"], **(cfg.get("severity") or {})}
        out["zones"] = [{"name": z.get("zone_id", ""), **z} for z in out.get("zones") or [] if isinstance(z, dict)]
        return out

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        for key, lo, hi in (("min_confidence", 0.05, 0.99), ("ppe_confidence", 0.05, 0.99), ("min_persistence_s", 0.5, 600),
                            ("min_person_px", 20, 2000), ("clear_s", 1, 3600), ("realert_cooldown_s", 0, 86400),
                            ("stage2_interval_s", 0.2, 30), ("sleep_after_s", 10, 86400), ("talk_distance", 0.2, 3), ("talk_min_s", 5, 3600)):
            if not num(cfg[key]) or not lo <= cfg[key] <= hi:
                issues.append(ValidationIssue(f"config.{key}", f"must be {lo}..{hi}"))
        if not isinstance(cfg["posture_check"], bool):
            issues.append(ValidationIssue("config.posture_check", "must be true or false"))
        m = cfg["max_crops_per_frame"]
        if not isinstance(m, int) or isinstance(m, bool) or not 1 <= m <= 10:
            issues.append(ValidationIssue("config.max_crops_per_frame", "must be a whole number 1..10"))

        def check_items(path: str, items: Any, allow_empty: bool) -> None:
            if not isinstance(items, list) or (not items and not allow_empty) or any(i not in ITEMS for i in items):
                issues.append(ValidationIssue(path, "must be a list of: " + ", ".join(ITEMS)))
        check_items("config.required_items", cfg["required_items"], False)
        for r in RULES:
            if not isinstance(cfg["rules"].get(r), bool):
                issues.append(ValidationIssue(f"config.rules.{r}", "must be true or false"))
            if cfg["severity"].get(r if r != "ppe" else "ppe_missing") not in SEVERITIES:
                issues.append(ValidationIssue(f"config.severity.{r if r != 'ppe' else 'ppe_missing'}", f"must be one of {', '.join(SEVERITIES)}"))
        ids: set[str] = set()
        for i, z in enumerate(cfg["zones"]):
            zid = z.get("zone_id")
            if not isinstance(zid, str) or not zid.strip() or zid in ids:
                issues.append(ValidationIssue(f"config.zones[{i}].zone_id", "required and unique"))
            ids.add(str(zid))
            issues += [ValidationIssue(f"config.zones[{i}].{p}", msg) for p, msg in polygon_issues(z.get("polygon"), "polygon")]
            if "required_items" in z:
                check_items(f"config.zones[{i}].required_items", z["required_items"], False)
            if "schedule" in z and not isinstance(z["schedule"], dict):
                issues.append(ValidationIssue(f"config.zones[{i}].schedule", "must be an object"))
        return issues

    # --- requirements (pure) ---
    @staticmethod
    def requirement(cfg: dict[str, Any], bbox: list[float]) -> tuple[list[str], dict[str, Any] | None, dict[str, Any]] | None:
        """(required items, zone, schedule) for a person, or None when zones exist and the feet stand in none of them."""
        zones = cfg["zones"]
        if not zones:
            return list(cfg["required_items"]), None, cfg["schedule"]
        foot = ((bbox[0] + bbox[2]) / 2, bbox[3])
        for z in zones:
            if point_in_polygon(foot, z["polygon"]):
                return list(z.get("required_items") or cfg["required_items"]), z, z.get("schedule") or cfg["schedule"]
        return None

    # --- inference (inference thread) ---
    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        return get_detector().detect(frame, class_ids={0}, score_thr=0.1)

    def preload(self, cfg: dict[str, Any]) -> list[str]:
        from ..inference.ppe_model import get_ppe_detector
        from ..inference.yolox import get_detector
        cfg = self.resolved(cfg)
        names = []
        if cfg["rules"]["ppe"] and self.available:
            get_ppe_detector()
            names.append("ppe")
        if cfg["rules"]["phone_in_hand"]:
            name = stage2_model("auto")
            get_detector(name)
            names.append(name)
        return names

    def infer_with_state(self, frame: np.ndarray, cfg: dict[str, Any], state: CameraState) -> list[dict[str, Any]]:
        from ..inference.ppe_model import canonical, get_ppe_detector, model_items
        from ..inference.yolox import get_detector
        cfg = self.resolved(cfg)
        persons = self.infer(frame, cfg)
        rules = cfg["rules"]
        H, W = frame.shape[:2]
        if rules["sleeping"]:                                          # inactivity's motion signal
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            for d in persons:
                x1, y1, x2, y2 = d["bbox"]
                crop = gray[max(0, int(y1 * H)):int(y2 * H), max(0, int(x1 * W)):int(x2 * W)]
                if crop.size:
                    d["feat"] = {"patch": cv2.resize(crop, (PATCH, PATCH), interpolation=cv2.INTER_AREA)}
        out = list(persons)
        use_ppe = bool(rules["ppe"]) and state.ppe_ok
        if not (use_ppe or rules["phone_in_hand"]):
            return out
        from .algorithms_intrusion import schedule_active
        now, wall = time.monotonic(), time.time()
        due = []
        for p in persons:
            req = self.requirement(cfg, p["bbox"]) if p["conf"] >= cfg["min_confidence"] else None
            if req is None:
                continue
            want_ppe = use_ppe and schedule_active(req[2], wall)        # no PPE crops outside the zone's shift
            if not (want_ppe or rules["phone_in_hand"]):
                continue
            foot = ((p["bbox"][0] + p["bbox"][2]) / 2, p["bbox"][3])
            pos = (int(foot[0] * 20), int(foot[1] * 20))               # coarse position: rate limit per person place
            if now - state.last_check.get(pos, -1e9) >= cfg["stage2_interval_s"]:
                due.append((pos, p, want_ppe))
        if not due:
            return out
        k = int(cfg["max_crops_per_frame"])
        start = state.rr % len(due)
        pick = (due[start:] + due[:start])[:k]
        state.rr += k
        ppe = None
        if use_ppe:
            try:
                ppe = get_ppe_detector()
            except Exception as exc:  # noqa: BLE001 — a broken model must not stop persons / phone / sleeping
                state.ppe_ok = False
                logging.getLogger("vms.ppe").error("PPE model unusable, PPE checks off for this camera: %s: %s", type(exc).__name__, exc)
        phone = get_detector(stage2_model("auto")) if rules["phone_in_hand"] else None
        for pos, p, want_ppe in pick:
            state.last_check[pos] = now
            if ppe is not None and want_ppe:
                r = body_region(p["bbox"])
                x1, y1, x2, y2 = int(r[0] * W), int(r[1] * H), int(r[2] * W), int(r[3] * H)
                crop = frame[y1:y2, x1:x2]
                if crop.size:
                    caps = getattr(ppe, "items", None) or model_items(tuple(getattr(ppe, "names", ())))
                    out.append({"class": "__ppe_checked", "conf": 1.0, "bbox": list(p["bbox"]),
                                "feat": {"items": caps, "model": str(getattr(ppe, "model", ""))}})
                    cw, ch = x2 - x1, y2 - y1
                    try:
                        found = ppe.detect(crop, float(cfg["ppe_confidence"]))
                    except Exception as exc:  # noqa: BLE001
                        state.ppe_ok = False
                        logging.getLogger("vms.ppe").error("PPE model failed, PPE checks off for this camera: %s: %s", type(exc).__name__, exc)
                        out.pop()                                       # drop the marker: nothing was checked
                        found = []
                    for q in found:
                        c = canonical(q["class"])
                        if c is None:
                            continue
                        qx1, qy1, qx2, qy2 = q["bbox"]
                        out.append({"class": f"ppe:{'' if c[1] else '!'}{c[0]}", "conf": q["conf"], "owner": list(p["bbox"]), "bbox": [
                            round(min(1.0, (x1 + qx1 * cw) / W), 4), round(min(1.0, (y1 + qy1 * ch) / H), 4),
                            round(min(1.0, (x1 + qx2 * cw) / W), 4), round(min(1.0, (y1 + qy2 * ch) / H), 4)]})
            if phone is not None:
                r = upper_region(p["bbox"])
                x1, y1, x2, y2 = int(r[0] * W), int(r[1] * H), int(r[2] * W), int(r[3] * H)
                crop = frame[y1:y2, x1:x2]
                if crop.size == 0:
                    continue
                scale = STAGE2_SIZE / max(crop.shape[:2])
                up = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                out.append({"class": "__checked", "conf": 1.0, "bbox": list(p["bbox"])})
                for q in phone.detect(up, class_ids={PHONE_CLASS}, score_thr=0.3):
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
        return CameraState(camera_id, cfg, ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=conf, lost_s=5.0), ppe_ok=self.available)

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        state.cfg = self.resolved(cfg)

    def summary(self, state: CameraState) -> dict[str, Any]:
        seen = [p for p in state.people.values() if p.req and p.last_seen == state.last_ts]
        by_item: dict[str, int] = {}
        for p in seen:
            for it in p.violating:
                by_item[it] = by_item.get(it, 0) + 1
        return {"people": len(seen), "compliant": sum(1 for p in seen if p.ppe_checks and not p.violating),
                "violations": sum(1 for p in seen if p.violating), "by_item": by_item}

    # --- per frame (deterministic, timing from frame_meta) ---
    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        from .algorithms_intrusion import schedule_active
        cfg = state.cfg
        rules, sev = cfg["rules"], cfg["severity"]
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        fw, fh = frame_wh(frame_meta)
        state.frames += 1
        state.last_ts = ts
        persons = [d for d in detections if d.get("class") == "person"]
        tracks = state.tracker.update(persons, ts)
        by_id = {t["track_id"]: t for t in tracks}
        patch_of = {tuple(d["bbox"]): (d.get("feat") or {}).get("patch") for d in persons}
        interval = float(cfg["stage2_interval_s"])
        window = max(float(cfg["min_persistence_s"]), 3 * interval)
        keep = max(window, float(cfg["clear_s"])) + 1

        def owner_of(box: list[float]) -> int | None:
            if not tracks:
                return None
            ious = iou_matrix(np.array([box], float), np.array([t["bbox"] for t in tracks], float))[0]
            j = int(ious.argmax())
            return tracks[j]["track_id"] if ious[j] >= 0.3 else None

        for t in tracks:
            p = state.people.setdefault(t["track_id"], _Person())
            p.last_seen, p.bbox = ts, t["bbox"]
            p.height_px = (t["bbox"][3] - t["bbox"][1]) * fh
            req = self.requirement(cfg, t["bbox"])
            p.req, p.zone = (req[0], req[1]) if req else ([], None)
        # stage-2 results → per-person checks
        item_dets = [d for d in detections if str(d.get("class", "")).startswith("ppe:")]
        for m in (d for d in detections if d.get("class") == "__ppe_checked"):
            tid = owner_of(m["bbox"])
            if tid is None or not state.people[tid].req:
                continue
            state.model = (m.get("feat") or {}).get("model") or state.model
            caps = (m.get("feat") or {}).get("items")
            mine = [d for d in item_dets if "owner" not in d or d["owner"] == m["bbox"]]
            p = state.people[tid]
            p.ppe_checks.append((ts, {it: item_status(it, m["bbox"], mine, caps, fh, float(cfg["min_person_px"]), float(cfg["ppe_confidence"]))
                                      for it in p.req}))
        phones = [d for d in detections if d.get("class") == "cell phone"]
        for m in (d for d in detections if d.get("class") == "__checked"):
            tid = owner_of(m["bbox"])
            if tid is None:
                continue
            region = upper_region(m["bbox"])
            hits = [q for q in phones if region[0] <= (q["bbox"][0] + q["bbox"][2]) / 2 <= region[2]
                    and region[1] <= (q["bbox"][1] + q["bbox"][3]) / 2 <= region[3]]
            best = max(hits, key=lambda q: q["conf"], default=None)
            state.people[tid].phone_checks.append((ts, best is not None, best["bbox"] if best else None, best["conf"] if best else 0.0))
        # sleeping signals (patch energy, posture)
        if rules["sleeping"]:
            thr = still_threshold(0.5)
            for t in tracks:
                p, b = state.people[t["track_id"]], t["bbox"]
                fx, fy = (b[0] + b[2]) / 2, b[3]
                p.origin = p.origin or (fx, fy)
                if ((fx - p.origin[0]) ** 2 + (fy - p.origin[1]) ** 2) ** 0.5 >= MOVED_HEIGHTS * (b[3] - b[1]):
                    p.has_moved = True
                patch = patch_of.get(tuple(b))
                if patch is not None:
                    patch = np.asarray(patch, np.float32)
                    if p.patch is not None and p.patch.shape == patch.shape:
                        e = float(np.abs(patch - p.patch).mean())
                        p.energy = e if p.energy is None else EMA * e + (1 - EMA) * p.energy
                        p.samples = [x for x in p.samples if ts - x[0] <= SLEEP_GRACE_S] + [(ts, e)]
                    p.patch = patch
                recent = [e for t0, e in p.samples if ts - t0 <= SLEEP_GRACE_S]
                if len(recent) >= 2 and sum(e >= thr for e in recent) >= MOVING_SHARE * len(recent):
                    p.still_since = None
                elif p.energy is not None and p.energy < thr and p.still_since is None:
                    p.still_since = ts
                if (b[2] - b[0]) * fw >= LYING_RATIO * (b[3] - b[1]) * fh:
                    p.lying_since = p.lying_since if p.lying_since is not None else ts
                else:
                    p.lying_since = None
        # talking signals
        for t in tracks:
            p = state.people[t["track_id"]]
            p.feet = [f for f in p.feet if ts - f[0] <= float(cfg["talk_min_s"]) + 1] + [(ts, (t["bbox"][0] + t["bbox"][2]) / 2 * fw, t["bbox"][3] * fh)]

        events: list[dict[str, Any]] = []
        clear_s, cooldown = float(cfg["clear_s"]), float(cfg["realert_cooldown_s"])
        base_active = schedule_active(cfg["schedule"], ts)

        def drive(ep: _Ep, ok: bool, active: bool, tid: int, since: float, build: Any) -> None:
            """Open on the first `ok` (an event only when the cooldown allows), close after clear_s without it."""
            if ok and active:
                ep.last_ok = ts
                if not ep.open:
                    ep.open, ep.since, ep.reported = True, since, set()
                    if ts - ep.last_alert >= cooldown:
                        ep.last_alert = ts
                        ep.key = f"{state.camera_id}:{build.rule}:{tid}:{ts}"
                        events.append(build(ep))
                elif ep.key:
                    upd = getattr(build, "update", None)
                    ev = upd(ep) if upd else None
                    if ev:
                        events.append(ev)
            elif ep.open and (not active or ts - ep.last_ok > clear_s):
                ep.open = False
                if ep.key:
                    dur = round(ep.last_ok - ep.since, 2)
                    events.append({"kind": "ended", "key": ep.key, "camera_id": state.camera_id, "ts": ts, "ended_at": ep.last_ok,
                                   "dwell_s": dur, "extra": {"duration_s": dur}})
                    ep.key = None

        for tid, p in list(state.people.items()):
            here = p.last_seen == ts
            p.ppe_checks = [c for c in p.ppe_checks if ts - c[0] <= keep]
            p.phone_checks = [c for c in p.phone_checks if ts - c[0] <= keep]
            ep = lambda rule: p.eps.setdefault(rule, _Ep())  # noqa: E731
            # --- protective equipment
            recent = [c for c in p.ppe_checks if ts - c[0] <= window]
            viol: list[str] = []
            if here and p.req and len(recent) >= MIN_CHECKS:
                viol = [it for it in ITEMS if it in p.req
                        and sum(1 for c in recent if c[1].get(it, ("",))[0] == "missing") >= VIOLATION_SHARE * len(recent)]
            zone_active = schedule_active(((p.zone or {}).get("schedule") or cfg["schedule"]), ts)
            viol = viol if zone_active else []                         # no violation, red box or chips outside the shift
            p.violating = viol
            if rules["ppe"]:
                drive(ep("ppe"), bool(viol), zone_active, tid, ts, self._ppe_builder(state, tid, p, recent, viol, ts))
            # --- phone in hand
            if rules["phone_in_hand"]:
                pw = [c for c in p.phone_checks if ts - c[0] <= window]
                pos = [c for c in pw if c[1]]
                sustained = (len(pos) >= 2 and len(pos) >= 0.5 * len(pw)
                             and pos[-1][0] - pos[0][0] >= 0.5 * float(cfg["min_persistence_s"]))
                drive(ep("phone"), here and sustained, base_active, tid, pos[0][0] if pos else ts, self._phone_builder(state, tid, p, pos, pw))
            # --- sleeping
            if rules["sleeping"]:
                lying = here and cfg["posture_check"] and p.lying_since is not None and ts - p.lying_since >= LYING_S
                still = (here and p.has_moved and p.still_since is not None and ts - p.still_since >= float(cfg["sleep_after_s"]))
                since = p.lying_since if lying else p.still_since
                drive(ep("sleeping"), bool(lying or still), base_active, tid, since if since is not None else ts,
                      self._sleep_builder(state, tid, p, "lying" if lying else "still", ts, since))
            if not here and not any(e.open for e in p.eps.values()) and ts - p.last_seen > 60:
                del state.people[tid]
        if rules["talking"]:
            events += self._talking(state, tracks, ts, fw, fh, base_active)

        # --- overlay
        alerts, objects = [], []
        for t in tracks:
            p = state.people[t["track_id"]]
            latest = p.ppe_checks[-1][1] if p.ppe_checks else {}
            shown = schedule_active(((p.zone or {}).get("schedule") or cfg["schedule"]), ts)
            ppe_state = {} if not (shown and rules["ppe"]) else {it: ("missing" if it in p.violating else "ok" if latest.get(it, ("",))[0] == "ok" else "unknown") for it in p.req}
            phone_open, sleep_open = bool(p.eps.get("phone") and p.eps["phone"].open), bool(p.eps.get("sleeping") and p.eps["sleeping"].open)
            talking = any(e.open and t["track_id"] in k for k, e in state.pairs.items())
            objects.append({"track_id": t["track_id"], "class": "person", "conf": round(t["conf"], 3), "bbox": t["bbox"],
                            "state": {"violation": bool(p.violating) or phone_open or sleep_open, "ppe": ppe_state,
                                      "phone": phone_open, "sleeping": sleep_open, "talking": talking}})
            if phone_open:
                last = next((c for c in reversed(p.phone_checks) if c[1]), None)
                if last:
                    alerts.append({"kind": "phone", "bbox": last[2], "conf": round(last[3], 3)})
        return AlgoOutput(tracked_objects=objects, overlay={"alerts": alerts}, candidate_events=events,
                          metrics={"frames": state.frames, **self.summary(state)})

    # --- event builders ---
    def _ppe_builder(self, state: CameraState, tid: int, p: _Person, recent: list[Any], viol: list[str], ts: float) -> Any:
        cfg = state.cfg
        latest = recent[-1][1] if recent else {}

        def extra() -> dict[str, Any]:
            return {"rule": "ppe", "missing_items": list(viol),
                    "present_items": [i for i in ITEMS if i in p.req and latest.get(i, ("",))[0] == "ok"],
                    "unknown_items": [i for i in ITEMS if i in p.req and i not in viol and latest.get(i, ("unknown",))[0] == "unknown"],
                    "required_items": [i for i in ITEMS if i in p.req],
                    "item_conf": {i: round(latest[i][1], 3) for i in ITEMS if i in latest and latest[i][1] > 0},
                    "checks": len(recent), "violation_checks": sum(1 for c in recent if any(c[1].get(i, ("",))[0] == "missing" for i in viol)),
                    "model": state.model}

        def build(ep: _Ep) -> dict[str, Any]:
            ep.reported = set(viol)
            boxes = [{"bbox": latest[i][2], "label": f"NO {i}"} for i in viol if i in latest]
            return {"kind": "created", "type": "ppe_missing", "key": ep.key, "camera_id": state.camera_id, "track_id": tid,
                    "zone_id": (p.zone or {}).get("zone_id"), "zone_name": (p.zone or {}).get("name"), "class": "person",
                    "severity": cfg["severity"]["ppe_missing"], "confidence": max((latest[i][1] for i in viol if i in latest and latest[i][1] > 0), default=None),
                    "bbox": [round(v, 4) for v in p.bbox], "ts": ts, "dwell_s": None, "entered_at": ts,
                    "label": f"person #{tid} without " + ", ".join(ITEM_TITLES[i].lower() for i in viol), "boxes": boxes, "extra": extra()}

        def update(ep: _Ep) -> dict[str, Any] | None:
            new = set(viol) - ep.reported
            if not new:
                return None
            ep.reported |= set(viol)
            return {"kind": "updated", "key": ep.key, "camera_id": state.camera_id, "ts": ts, "extra": extra()}
        build.rule, build.update = "ppe", update           # type: ignore[attr-defined]
        return build

    def _phone_builder(self, state: CameraState, tid: int, p: _Person, pos: list[Any], window: list[Any]) -> Any:
        def build(ep: _Ep) -> dict[str, Any]:
            best = max(pos, key=lambda c: c[3])
            return {"kind": "created", "type": "phone_in_hand", "key": ep.key, "camera_id": state.camera_id, "track_id": tid, "zone_id": None,
                    "class": "person", "severity": state.cfg["severity"]["phone_in_hand"], "confidence": round(best[3], 3),
                    "bbox": [round(v, 4) for v in p.bbox], "ts": ep.last_ok, "dwell_s": None, "entered_at": ep.since,
                    "label": f"person #{tid} using a phone", "boxes": [{"bbox": best[2], "label": f"phone {best[3]:.2f}"}],
                    "extra": {"rule": "phone", "phone_bbox": best[2], "phone_confidence": round(best[3], 3),
                              "positive_checks": len(pos), "checks": len(window)}}
        build.rule = "phone"                                # type: ignore[attr-defined]
        return build

    def _sleep_builder(self, state: CameraState, tid: int, p: _Person, posture: str, ts: float, since: float | None) -> Any:
        def build(ep: _Ep) -> dict[str, Any]:
            still_s = round(ts - since, 1) if since is not None else 0.0
            return {"kind": "created", "type": "sleeping", "key": ep.key, "camera_id": state.camera_id, "track_id": tid, "zone_id": None,
                    "class": "person", "severity": state.cfg["severity"]["sleeping"], "confidence": None,
                    "bbox": [round(v, 4) for v in p.bbox], "ts": ts, "dwell_s": still_s, "entered_at": since or ts,
                    "label": f"person #{tid} {'lying down' if posture == 'lying' else f'motionless {int(still_s)} s'}",
                    "extra": {"rule": "sleeping", "posture": posture, "still_s": still_s}}
        build.rule = "sleeping"                             # type: ignore[attr-defined]
        return build

    def _talking(self, state: CameraState, tracks: list[dict[str, Any]], ts: float, fw: float, fh: float, active: bool) -> list[dict[str, Any]]:
        """Two people close together, both standing still, for talk_min_s → one low-confidence info event per pair."""
        cfg = state.cfg
        need = float(cfg["talk_min_s"])
        out: list[dict[str, Any]] = []

        def still(p: _Person) -> bool:
            f = [x for x in p.feet if ts - x[0] <= need]
            if not f or ts - f[0][0] < 0.9 * need:
                return False
            xs, ys = [x[1] for x in f], [x[2] for x in f]
            return ((max(xs) - min(xs)) ** 2 + (max(ys) - min(ys)) ** 2) ** 0.5 < STILL_MOVE * p.height_px

        ids = sorted(t["track_id"] for t in tracks)
        now_pairs: dict[tuple[int, int], float] = {}
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                pa, pb = state.people[a], state.people[b]
                ba, bb = pa.bbox, pb.bbox
                dist = (((ba[0] + ba[2]) / 2 - (bb[0] + bb[2]) / 2) * fw) ** 2 + ((ba[3] - bb[3]) * fh) ** 2
                dist = dist ** 0.5 / max(1e-6, (pa.height_px + pb.height_px) / 2)
                if dist < float(cfg["talk_distance"]):
                    now_pairs[(a, b)] = dist
        state.pair_close = {k: state.pair_close.get(k, ts) for k in now_pairs}
        for key, dist in now_pairs.items():
            e = state.pairs.setdefault(key, _Ep())
            pa, pb = state.people[key[0]], state.people[key[1]]
            ok = active and ts - state.pair_close[key] >= 0.9 * need and still(pa) and still(pb)
            if ok:
                e.last_ok = ts
                if not e.open:
                    e.open, e.since = True, state.pair_close[key]
                    if ts - e.last_alert >= float(cfg["realert_cooldown_s"]):
                        e.last_alert, e.key = ts, f"{state.camera_id}:talking:{key[0]}-{key[1]}:{ts}"
                        out.append({"kind": "created", "type": "talking", "key": e.key, "camera_id": state.camera_id, "track_id": key[0],
                                    "zone_id": None, "class": "person", "severity": cfg["severity"]["talking"], "confidence": 0.4,
                                    "bbox": [round(v, 4) for v in pa.bbox], "ts": ts, "dwell_s": None, "entered_at": e.since,
                                    "label": f"persons #{key[0]} and #{key[1]} talking",
                                    "boxes": [{"bbox": pb.bbox, "label": f"#{key[1]}"}],
                                    "extra": {"rule": "talking", "with_track_id": key[1], "distance": round(dist, 2),
                                              "duration_s": round(ts - e.since, 1)}})
        for key, e in list(state.pairs.items()):
            if e.open and (not active or ts - e.last_ok > float(cfg["clear_s"])):
                e.open = False
                if e.key:
                    dur = round(e.last_ok - e.since, 2)
                    out.append({"kind": "ended", "key": e.key, "camera_id": state.camera_id, "ts": ts, "ended_at": e.last_ok,
                                "dwell_s": dur, "extra": {"duration_s": dur}})
                    e.key = None
            if not e.open and key not in now_pairs and not (key[0] in state.people and key[1] in state.people):
                del state.pairs[key]
        return out
