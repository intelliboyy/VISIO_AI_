"""Animals (cat/dog/bird in the industrial area) (contract §4).

Detector → per-class filtering → person-overlap suppression → static-FP suppression
→ presence state per (camera, class) → `animal_detected` events.

Logic:
1. Filter detections by class, per-class confidence/min-area, zone / ignore-zone
   (bbox centre inside).
2. Person-overlap suppression: drop cat/dog candidates whose bbox overlap with a
   person bbox exceeds suppress_person_overlap (bags/backpacks misread as pets).
3. Static false-positive suppression: a track whose centre moves < 0.5 % of frame
   diagonal for static_suppress_s is muted (statues, posters).
4. Presence state per (camera, class): present once ≥ hits qualifying detections
   fall within window_s; absent after clear_s with none. Survives fragmented tracks
   and ID switches.
5. Events (one key per presence EPISODE, so `updated`/`ended` reach the created event): animal_detected `created` at
   presence start, `updated` when more animals of the class are seen at once, `ended` at absent; cooldown_s before the
   same class can re-alert (a muted episode sends no updated/ended).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..tracking.bytetrack import ByteTracker
from .algorithm_base import AlgoOutput, Algorithm, SEVERITY_LABELS, ValidationIssue, frame_wh, ui
from .geometry import point_in_polygon

ANIMAL_CLASSES = ["cat", "dog", "bird"]
OPTIONAL_ANIMAL_CLASSES = ["horse", "cow", "sheep"]
PERSON_CLASS = "person"

SEVERITIES = ("info", "low", "medium", "high", "critical")


# ------------------------------------------------------------------ config


def animals_defaults() -> dict[str, Any]:
    return {
        "target_classes": list(ANIMAL_CLASSES),
        "class_params": {
            "cat": {"conf": 0.45, "min_area": 0.0008},
            "dog": {"conf": 0.45, "min_area": 0.0010},
            "bird": {"conf": 0.30, "min_area": 0.0001},
        },
        "presence": {"hits": 3, "window_s": 3.0, "clear_s": 10.0},
        "cooldown_s": 60.0,
        "ignore_zones": [],
        "zones": [],
        "suppress_person_overlap": 0.7,
        "static_suppress_s": 600.0,
        "severity": {"cat": "low", "dog": "medium", "bird": "low"},
    }


class AnimalsAlgorithm(Algorithm):
    id = "animals"
    name = "Animals (cat / dog / bird)"
    editor = "none"
    description = "Detects cats, dogs and birds in the industrial area."
    required_classes = ["person", *ANIMAL_CLASSES]
    required_models = ["yolox"]
    typical_fps = 5.0
    needs_spatial_config = False
    overlay_kinds = ["objects"]
    caveats = [
        "Small/fast animals (birds) may be missed; night IR lowers accuracy.",
        "Occlusion and distance reduce recall; a visible animal is not proof of behaviour.",
    ]

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, **animals_defaults()}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            "target_classes": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                               **ui("Animals", essential=True, order=1, presets=[{"label": "Cats, dogs, birds", "value": ["cat", "dog", "bird"]},
                                                                                {"label": "Cats + dogs", "value": ["cat", "dog"]},
                                                                                {"label": "Birds", "value": ["bird"]}])},
            "presence": {"type": "object", "properties": {
                "hits": {"type": "integer", "minimum": 1, "maximum": 100, **ui("Seen at least", unit="times", order=10)},
                "window_s": {"type": "number", "minimum": 0.1, "maximum": 300, **ui("…within", unit="s", order=11)},
                "clear_s": {"type": "number", "minimum": 0.1, "maximum": 3600, **ui("Gone after not seen for", unit="s", order=12)}}},
            "cooldown_s": {"type": "number", "minimum": 0, "maximum": 86400, **ui("Re-alert cooldown", unit="s", order=13)},
            "suppress_person_overlap": {"type": "number", "minimum": 0, "maximum": 1,
                                        **ui("Ignore pets mostly inside a person box", order=14, help="Bags and backpacks are often misread as pets.")},
            "static_suppress_s": {"type": "number", "minimum": 0, "maximum": 86400, **ui("Mute animals that never move after", unit="s", order=15)},
            "class_params": {"type": "object", "additionalProperties": {"type": "object", "properties": {
                "conf": {"type": "number", "minimum": 0.05, "maximum": 0.99}, "min_area": {"type": "number", "minimum": 0, "maximum": 1.0}}}},
            "zones": {"type": "array", "items": {"type": "array", "items": point, "minItems": 3}},
            "ignore_zones": {"type": "array", "items": {"type": "array", "items": point, "minItems": 3}},
            "severity": {"type": "object", "properties": {
                "dog": {"enum": list(SEVERITIES), **ui("Dog severity", order=60, labels=SEVERITY_LABELS)},
                "cat": {"enum": list(SEVERITIES), **ui("Cat severity", order=61, labels=SEVERITY_LABELS)},
                "bird": {"enum": list(SEVERITIES), **ui("Bird severity", order=62, labels=SEVERITY_LABELS)}}}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        d = animals_defaults()
        out = {**d, **cfg}
        out["class_params"] = {**d["class_params"], **cfg.get("class_params", {})}
        out["presence"] = {**d["presence"], **cfg.get("presence", {})}
        out["severity"] = {**d["severity"], **cfg.get("severity", {})}
        return out

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        from ..inference.yolox import COCO_CLASSES
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)

        for cls_name in cfg["target_classes"]:
            if cls_name not in COCO_CLASSES:
                hint = " (needs a custom-trained detector)" if cls_name in OPTIONAL_ANIMAL_CLASSES else ""
                issues.append(ValidationIssue(f"config.target_classes",
                                              f"not detectable by the current model: {cls_name}{hint}"))

        for cls_name, params in cfg["class_params"].items():
            p = f"config.class_params.{cls_name}"
            if not isinstance(params, dict):
                issues.append(ValidationIssue(p, "must be an object"))
                continue
            if not num(params.get("conf")) or not 0.05 <= params["conf"] <= 0.99:
                issues.append(ValidationIssue(f"{p}.conf", "must be between 0.05 and 0.99"))
            if not num(params.get("min_area")) or not 0 <= params["min_area"] <= 1:
                issues.append(ValidationIssue(f"{p}.min_area", "must be between 0 and 1"))

        pres = cfg["presence"]
        p = "config.presence"
        if not isinstance(pres.get("hits"), int) or not 1 <= pres["hits"] <= 100:
            issues.append(ValidationIssue(f"{p}.hits", "must be 1..100"))
        if not num(pres.get("window_s")) or not 0.1 <= pres["window_s"] <= 300:
            issues.append(ValidationIssue(f"{p}.window_s", "must be 0.1..300 s"))
        if not num(pres.get("clear_s")) or not 0.1 <= pres["clear_s"] <= 3600:
            issues.append(ValidationIssue(f"{p}.clear_s", "must be 0.1..3600 s"))

        if not num(cfg["cooldown_s"]) or not 0 <= cfg["cooldown_s"] <= 86400:
            issues.append(ValidationIssue("config.cooldown_s", "must be 0..86400 s"))
        if not num(cfg["suppress_person_overlap"]) or not 0 <= cfg["suppress_person_overlap"] <= 1:
            issues.append(ValidationIssue("config.suppress_person_overlap", "must be 0..1"))
        if not num(cfg["static_suppress_s"]) or not 0 <= cfg["static_suppress_s"] <= 86400:
            issues.append(ValidationIssue("config.static_suppress_s", "must be 0..86400 s"))

        for cls_name, sev in cfg["severity"].items():
            if sev not in SEVERITIES:
                issues.append(ValidationIssue(f"config.severity.{cls_name}", "invalid severity"))

        for k, zone in enumerate(cfg.get("zones", [])):
            issues += [ValidationIssue(f"config.zones[{k}]{path}", msg)
                       for path, msg in _polygon_issues(zone, "polygon")]
        for k, zone in enumerate(cfg.get("ignore_zones", [])):
            issues += [ValidationIssue(f"config.ignore_zones[{k}]{path}", msg)
                       for path, msg in _polygon_issues(zone, "polygon")]

        return issues

    # --- inference ---

    def target_class_ids(self, cfg: dict[str, Any]) -> set[int]:
        from ..inference.yolox import class_ids_for
        names = sorted(set(cfg["target_classes"]) | {PERSON_CLASS})
        return class_ids_for(names)

    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        return get_detector().detect(frame, class_ids=self.target_class_ids(cfg), score_thr=0.1)

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        return max(0.005, (detector_warm_ms() or 100.0) / 1000.0)

    # --- state ---

    @dataclass
    class _ClassPresence:
        """Per-class presence state (not per-track)."""
        present: bool = False
        hit_ts: deque = field(default_factory=deque)   # timestamps of qualifying hits
        count: int = 0                                 # max simultaneous seen
        last_seen_ts: float | None = None
        clear_start_ts: float | None = None
        last_alert_ts: float | None = None
        best_bbox: list[float] = field(default_factory=list)
        best_conf: float = 0.0
        episode_key: str | None = None             # set when the episode's created event was emitted

    @dataclass
    class _Track:
        track_id: int
        cls: str
        centre: tuple[float, float] = (0.0, 0.0)
        last_ts: float = 0.0
        static_start_ts: float | None = None
        muted: bool = False

    @dataclass
    class CameraState:
        camera_id: str
        cfg: dict[str, Any]
        tracker: ByteTracker
        presences: dict[str, "AnimalsAlgorithm._ClassPresence"] = field(default_factory=dict)
        tracks: dict[int, "AnimalsAlgorithm._Track"] = field(default_factory=dict)
        frames: int = 0

    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        cfg = self.resolved(cfg)
        conf = min(float(p["conf"]) for p in cfg["class_params"].values())
        tracker = ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=conf, lost_s=10.0)
        presences = {cls: self._ClassPresence() for cls in cfg["target_classes"]}
        return self.CameraState(camera_id, cfg, tracker, presences)

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        state.cfg = self.resolved(cfg)

    # --- per frame ---

    def process(self, state: CameraState, frame_meta: dict[str, Any],
                detections: list[dict[str, Any]]) -> AlgoOutput:
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        w, h = frame_wh(frame_meta)
        state.frames += 1

        diag = (w * w + h * h) ** 0.5
        static_move_threshold = 0.005 * diag   # 0.5 % of frame diagonal

        conf_keep_map = {c: float(cfg["class_params"][c]["conf"]) * 0.7
                         for c in cfg["target_classes"]}
        min_area_map = {c: float(cfg["class_params"][c]["min_area"])
                        for c in cfg["target_classes"]}
        enter_conf_map = {c: float(cfg["class_params"][c]["conf"])
                          for c in cfg["target_classes"]}

        zones = [z for z in cfg.get("zones", []) if isinstance(z, list)]
        ignore_zones = [z for z in cfg.get("ignore_zones", []) if isinstance(z, list)]
        suppress_overlap = float(cfg["suppress_person_overlap"])
        static_suppress_s = float(cfg["static_suppress_s"])
        presence = cfg["presence"]
        hits = int(presence["hits"])
        window_s = float(presence["window_s"])
        clear_s = float(presence["clear_s"])
        cooldown_s = float(cfg["cooldown_s"])

        tracks = state.tracker.update(detections, ts)

        # Separate persons and animals.
        persons = [t for t in tracks if t["class"] == PERSON_CLASS]
        animal_tracks = [t for t in tracks if t["class"] in cfg["target_classes"]]

        # ---- person bboxes for overlap suppression ----
        person_bboxes = [t["bbox"] for t in persons]

        # ---- update per-track state (static suppression) ----
        active_track_ids: set[int] = set()
        for t in animal_tracks:
            tid = t["track_id"]
            active_track_ids.add(tid)
            cx = (t["bbox"][0] + t["bbox"][2]) / 2.0
            cy = (t["bbox"][1] + t["bbox"][3]) / 2.0
            tr = state.tracks.get(tid)
            if tr is None:
                tr = state.tracks.setdefault(tid, self._Track(track_id=tid, cls=t["class"],
                                                               centre=(cx, cy), last_ts=ts))
            else:
                dx = abs(cx - tr.centre[0]) * w
                dy = abs(cy - tr.centre[1]) * h
                moved = (dx * dx + dy * dy) ** 0.5 > static_move_threshold
                if moved:
                    tr.static_start_ts = None
                    tr.muted = False
                tr.centre = (cx, cy)
                tr.last_ts = ts
                if static_suppress_s > 0 and tr.static_start_ts is None and not moved:
                    tr.static_start_ts = ts
                if static_suppress_s > 0 and tr.static_start_ts is not None:
                    if ts - tr.static_start_ts >= static_suppress_s:
                        tr.muted = True

        # Drop tracks no longer seen (bound state).
        ttl = 10.0
        state.tracks = {tid: tr for tid, tr in state.tracks.items()
                        if tr.last_ts is None or ts - tr.last_ts <= ttl}

        # ---- filter detections ----
        qualifying: dict[str, list[dict[str, Any]]] = {c: [] for c in cfg["target_classes"]}

        for t in animal_tracks:
            cls = t["class"]
            if cls not in cfg["target_classes"]:
                continue
            tid = t["track_id"]
            tr = state.tracks.get(tid)
            if tr is None or tr.muted:
                continue
            conf = t["conf"]
            if conf < enter_conf_map[cls]:
                continue
            bbox = t["bbox"]
            area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
            if area < min_area_map[cls]:
                continue
            # zone / ignore-zone: bbox centre inside
            cx = (bbox[0] + bbox[2]) / 2.0
            cy = (bbox[1] + bbox[3]) / 2.0
            if zones and not any(point_in_polygon((cx, cy), z) for z in zones):
                continue
            if ignore_zones and any(point_in_polygon((cx, cy), z) for z in ignore_zones):
                continue
            # person-overlap suppression (cat/dog only; birds can be on people)
            if cls in ("cat", "dog") and suppress_overlap < 1.0:
                if self._bbox_overlap_person(bbox, person_bboxes) > suppress_overlap:
                    continue
            qualifying[cls].append({"bbox": bbox, "conf": conf, "track_id": tid})

        # ---- presence state per class ----
        events: list[dict[str, Any]] = []
        for cls in cfg["target_classes"]:
            pres = state.presences.setdefault(cls, self._ClassPresence())   # classes added by a hot config update
            dets = qualifying[cls]
            now = len(dets) > 0

            if now:
                # track max simultaneous count (per episode); report increases of an alerted episode
                if len(dets) > pres.count:
                    pres.count = len(dets)
                    if pres.present and pres.episode_key:
                        events.append({"kind": "updated", "key": pres.episode_key, "camera_id": state.camera_id, "class": cls,
                                       "ts": ts, "extra": {"count": pres.count}})
                # best detection = highest conf
                best = max(dets, key=lambda d: d["conf"])
                pres.best_bbox = best["bbox"]
                pres.best_conf = best["conf"]
                pres.last_seen_ts = ts
                pres.hit_ts.append(ts)
                # drop hits outside the window
                while pres.hit_ts and ts - pres.hit_ts[0] > window_s:
                    pres.hit_ts.popleft()
                pres.clear_start_ts = None

                if not pres.present:
                    if len(pres.hit_ts) >= hits:
                        pres.present = True
                        pres.clear_start_ts = None
                        if self._cooldown_free(pres, cooldown_s, ts):
                            pres.episode_key = f"{state.camera_id}:animal:{cls}:{ts}"
                            events.append(self._event(state, cls, "created", ts,
                                                      pres.count, pres.best_bbox, pres.best_conf, pres.episode_key))
                            pres.last_alert_ts = ts
            else:
                # no qualifying detection this frame
                if pres.present:
                    if pres.clear_start_ts is None:
                        pres.clear_start_ts = ts
                    elif ts - pres.clear_start_ts >= clear_s:
                        pres.present = False
                        pres.clear_start_ts = None
                        if pres.episode_key:                   # only an alerted episode has an event to close
                            events.append({"kind": "ended", "key": pres.episode_key, "camera_id": state.camera_id,
                                           "class": cls, "ts": ts, "ended_at": pres.last_seen_ts, "extra": {"count": pres.count}})
                        pres.episode_key, pres.count = None, 0
                # hits expire naturally via the popleft above when next detection arrives

        # ---- overlay objects ----
        objects = []
        for t in animal_tracks:
            cls = t["class"]
            if cls not in cfg["target_classes"]:
                continue
            tid = t["track_id"]
            tr = state.tracks.get(tid)
            muted = tr is not None and tr.muted
            objects.append({
                "track_id": tid,
                "class": cls,
                "conf": round(t["conf"], 3),
                "bbox": [round(v, 4) for v in t["bbox"]],
                "muted": muted,
            })

        overlay = {}
        if zones:
            overlay["zones"] = [{"polygon": z} for z in zones]

        return AlgoOutput(
            tracked_objects=objects,
            overlay=overlay,
            candidate_events=events,
            metrics={"tracks": len(state.tracks), "frames": state.frames,
                     "animals": sum(len(v) for v in qualifying.values())},
        )

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _bbox_overlap_person(bbox: list[float], person_bboxes: list[list[float]]) -> float:
        """Fraction of `bbox` covered by the union of person bboxes (0..1)."""
        x1, y1, x2, y2 = bbox
        area = (x2 - x1) * (y2 - y1)
        if area <= 1e-12:
            return 0.0
        # Simple approach: check if centre is inside any person bbox (conservative).
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        for pb in person_bboxes:
            if pb[0] <= cx <= pb[2] and pb[1] <= cy <= pb[3]:
                # Centre inside person: estimate overlap as fraction of bbox
                # covered by person box (clipped to candidate bbox)
                ix1, iy1 = max(x1, pb[0]), max(y1, pb[1])
                ix2, iy2 = min(x2, pb[2]), min(y2, pb[3])
                inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
                return min(1.0, inter / area)
        return 0.0

    @staticmethod
    def _cooldown_free(pres: "_ClassPresence", cooldown: float, ts: float) -> bool:
        if cooldown <= 0:
            return True
        return pres.last_alert_ts is None or (ts - pres.last_alert_ts) >= cooldown

    @staticmethod
    def _event(state: CameraState, animal_cls: str, kind: str, ts: float,
               count: int, bbox: list[float], conf: float, key: str) -> dict[str, Any]:
        return {
            "kind": kind,
            "type": "animal_detected",
            "key": key,
            "camera_id": state.camera_id,
            "track_id": None,
            "zone_id": None,
            "class": animal_cls,
            "severity": state.cfg["severity"].get(animal_cls, "low"),
            "confidence": round(float(conf), 3),
            "bbox": [round(v, 4) for v in bbox],
            "label": f"{animal_cls} x{count}",
            "ts": ts,
            "extra": {"count": count},
        }


def _polygon_issues(poly: object, path: str = "polygon") -> list[tuple[str, str]]:
    from .geometry import polygon_issues
    return polygon_issues(poly, path)