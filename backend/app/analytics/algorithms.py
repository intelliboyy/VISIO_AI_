"""Algorithm plugin interface (BACKEND HANDOFF §4) + registry + the NoOp algorithm.

Rules from the spec:
* Plugins never open RTSP and never call a model directly: they receive the frame meta and
  the detections produced by the shared inference stage.
* `process()` must be deterministic given its inputs (replay-testable).
* Plugins return *candidate* events; the event engine (later task) applies cooldown/persistence.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np


from .algorithm_base import AlgoOutput, Algorithm, ValidationIssue, ui  # noqa: E402,F401  (re-exported)


class NoOpAlgorithm(Algorithm):
    """Proves ingest + scheduling + sessions without a model (instructions: build order step 5).

    `simulated_infer_ms` occupies the inference worker for that long per frame, so capacity
    behaviour (effective fps, degraded sessions) can be demonstrated and tested exactly.
    """
    id = "noop"
    name = "No-op (pipeline test)"
    editor = "none"
    description = "Runs the full analytics pipeline (ingest, scheduler, session) without a model. For capacity tests."
    typical_fps = 5.0
    caveats = ["Produces no detections or events.", "Inference cost is simulated by `simulated_infer_ms`."]

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, "simulated_infer_ms": 50}

    def config_schema(self) -> dict[str, Any]:
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1}, "simulated_infer_ms": {"type": "number", "minimum": 0, "maximum": 2000}}}

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        issues = super().validate_config(cfg)
        ms = cfg.get("simulated_infer_ms", 50) if isinstance(cfg, dict) else None
        if not isinstance(ms, (int, float)) or isinstance(ms, bool) or not 0 <= ms <= 2000:
            issues.append(ValidationIssue("config.simulated_infer_ms", "must be a number between 0 and 2000"))
        return issues

    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        time.sleep(float(cfg.get("simulated_infer_ms", 50)) / 1000.0)   # runs in the worker thread
        return []

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        return max(0.001, float(cfg.get("simulated_infer_ms", 50)) / 1000.0)

    def process(self, state: Any, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        state["frames"] += 1
        return AlgoOutput(metrics={"frames": state["frames"]})


class ObjectDetectionAlgorithm(Algorithm):
    """Real detector, no tracking/rules/events: proves the model in the full pipeline (Task 8).

    Output objects have no track_id yet (the tracker arrives with the intrusion algorithm).
    """
    id = "object_detection"
    name = "Object detection (preview)"
    editor = "none"
    description = "Runs the YOLOX detector and streams boxes for displayed cameras. No tracking, no events."
    required_classes = ["person", "car", "truck", "bus", "motorcycle", "bicycle"]
    required_models = ["yolox"]
    typical_fps = 2.0
    overlay_kinds = ["objects"]
    caveats = ["Preview only: produces no events.", "Accuracy depends on the detector chosen automatically for this hardware (System → Detector)."]

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, "classes": ["person", "car", "truck", "bus", "motorcycle", "bicycle"], "min_confidence": 0.4}

    def config_schema(self) -> dict[str, Any]:
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            "classes": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                        **ui("Detect", essential=True, order=1, presets=[
                            {"label": "People", "value": ["person"]},
                            {"label": "People + vehicles", "value": ["person", "car", "truck", "bus", "motorcycle", "bicycle"]},
                            {"label": "Vehicles", "value": ["car", "truck", "bus", "motorcycle", "bicycle"]}])},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Minimum confidence", order=10)}}}

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        from ..inference.yolox import class_ids_for
        issues = super().validate_config(cfg)
        classes = cfg.get("classes")
        if not isinstance(classes, list) or not classes or not all(isinstance(c, str) for c in classes):
            issues.append(ValidationIssue("config.classes", "must be a non-empty list of class names"))
        else:
            try:
                class_ids_for(classes)
            except ValueError as exc:
                issues.append(ValidationIssue("config.classes", str(exc)))
        conf = cfg.get("min_confidence")
        if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0.05 <= conf <= 0.99:
            issues.append(ValidationIssue("config.min_confidence", "must be between 0.05 and 0.99"))
        return issues

    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import class_ids_for, get_detector
        return get_detector().detect(frame, class_ids=class_ids_for(cfg["classes"]), score_thr=float(cfg["min_confidence"]))

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        warm = detector_warm_ms()
        return max(0.005, (warm or 100.0) / 1000.0)

    def process(self, state: Any, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        state["frames"] += 1
        counts: dict[str, int] = {}
        for d in detections:
            counts[d["class"]] = counts.get(d["class"], 0) + 1
        objects = [{"class": d["class"], "conf": d["conf"], "bbox": d["bbox"]} for d in detections]
        return AlgoOutput(tracked_objects=objects, metrics={"objects": len(objects), "by_class": counts})


class PlannedAlgorithm(Algorithm):
    """Descriptor for an algorithm specified but not implemented yet (served so the UI can show it)."""
    available = False

    def __init__(self, **attrs: Any) -> None:
        for key, value in attrs.items():
            setattr(self, key, value)

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        return [ValidationIssue("algorithm_id", f"{self.name} is not implemented yet")]


PLANNED = [
    PlannedAlgorithm(id="restricted_zone_intrusion", name="Restricted Zone Intrusion", editor="polygon_zone", required_classes=["person"],
                     description="Tracked person/vehicle stays inside a drawn region for at least the dwell time.", typical_fps=5,
                     needs_spatial_config=True, overlay_kinds=["zones", "objects"],
                     caveats=["Uses the foot point by default; people on the boundary are judged by where they stand."]),
    PlannedAlgorithm(id="line_counting", name="Vehicle & Person Counting", editor="counting_line", typical_fps=8,
                     required_classes=["person", "car", "truck", "bus", "motorcycle"], needs_spatial_config=True, overlay_kinds=["lines"],
                     description="Counts tracks crossing a directional line, per class.", caveats=["Needs ≥ 5 fps for vehicles at gate speed."]),
]

REGISTRY: dict[str, Algorithm] = {a.id: a for a in [NoOpAlgorithm(), ObjectDetectionAlgorithm(), *PLANNED]}


def get_algorithm(algorithm_id: str) -> Algorithm | None:
    return REGISTRY.get(algorithm_id)


# Implemented algorithms replace their planned descriptors.
from .algorithms_counting import LineCountingAlgorithm  # noqa: E402
from .algorithms_intrusion import IntrusionAlgorithm  # noqa: E402
from .algorithms_proximity import ProximityAlgorithm  # noqa: E402
from .algorithms_animals import AnimalsAlgorithm  # noqa: E402
from .algorithms_vacant_seats import VacantSeatsAlgorithm  # noqa: E402
from .algorithms_fire_smoke import FireSmokeAlgorithm  # noqa: E402
from .algorithms_inactivity import InactivityAlgorithm  # noqa: E402
from .algorithms_phone import PhoneUsageAlgorithm  # noqa: E402
from .algorithms_ppe import PpeSafetyAlgorithm  # noqa: E402

REGISTRY[IntrusionAlgorithm.id] = IntrusionAlgorithm()
REGISTRY[LineCountingAlgorithm.id] = LineCountingAlgorithm()
REGISTRY[ProximityAlgorithm.id] = ProximityAlgorithm()
REGISTRY[AnimalsAlgorithm.id] = AnimalsAlgorithm()
REGISTRY[VacantSeatsAlgorithm.id] = VacantSeatsAlgorithm()
REGISTRY[FireSmokeAlgorithm.id] = FireSmokeAlgorithm()
REGISTRY[PhoneUsageAlgorithm.id] = PhoneUsageAlgorithm()
REGISTRY[InactivityAlgorithm.id] = InactivityAlgorithm()
REGISTRY[PpeSafetyAlgorithm.id] = PpeSafetyAlgorithm()
