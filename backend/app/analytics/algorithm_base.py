"""Algorithm plugin base types (BACKEND HANDOFF §4). Kept separate so algorithm modules can import them
without importing the registry (avoids circular imports)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np


def frame_wh(frame_meta: dict[str, Any]) -> tuple[float, float]:
    """Frame (width, height) in pixels from frame_meta. The engine sends `frame_size` as [w, h]; replays/tests may
    send {"w", "h"}. Unknown or invalid ⇒ (1.0, 1.0), i.e. distances stay in normalised units."""
    fs = frame_meta.get("frame_size")
    w = h = 1.0
    if isinstance(fs, (list, tuple)) and len(fs) == 2:
        w, h = float(fs[0] or 0), float(fs[1] or 0)
    elif isinstance(fs, dict):
        w, h = float(fs.get("w") or 0), float(fs.get("h") or 0)
    return (w, h) if w > 0 and h > 0 else (1.0, 1.0)


def ui(title: str, *, essential: bool = False, unit: str | None = None, order: int = 50, help: str | None = None,  # noqa: A002
       labels: dict[str, str] | None = None, presets: list[dict[str, Any]] | None = None, widget: str | None = None) -> dict[str, Any]:
    """UI annotations for one config_schema field (spec §G: config_schema drives the settings form).
    Only annotated fields are shown; `essential` ones up front, the rest under "Advanced".
    labels: enum value → text; presets: [{"label", "value"}] one-click choices for list fields; widget: "schedule" | "time"."""
    out: dict[str, Any] = {"title": title, "x-order": order}
    if essential:
        out["x-essential"] = True
    if unit:
        out["x-unit"] = unit
    if help:
        out["description"] = help
    if labels:
        out["x-labels"] = labels
    if presets:
        out["x-presets"] = presets
    if widget:
        out["x-widget"] = widget
    return out


SEVERITY_LABELS = {"info": "Info", "low": "Low", "medium": "Medium", "high": "High", "critical": "Critical"}
VEHICLES = ["car", "truck", "bus", "motorcycle"]
SCHEDULE_SCHEMA = {"type": "object", "properties": {"always": {"type": "boolean"}, "windows": {"type": "array"}}}


@dataclass
class ValidationIssue:
    path: str
    message: str


@dataclass
class AlgoOutput:
    tracked_objects: list[dict[str, Any]] = field(default_factory=list)
    overlay: dict[str, Any] = field(default_factory=dict)
    candidate_events: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


class Algorithm:
    id: str = ""
    name: str = ""
    editor: str = ""
    description: str = ""
    required_classes: list[str] = []
    required_models: list[str] = []
    typical_fps: float = 5.0
    needs_spatial_config: bool = False
    caveats: list[str] = []
    overlay_kinds: list[str] = []
    available: bool = True
    unavailable_reason: str = ""            # shown instead of "not implemented yet" when available is False

    def defaults(self) -> dict[str, Any]:
        return {"version": 1}

    def config_schema(self) -> dict[str, Any]:
        return {"type": "object", "properties": {"version": {"const": 1}}, "required": ["version"]}

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        if not isinstance(cfg, dict):
            return [ValidationIssue("config", "must be an object")]
        if cfg.get("version") != 1:
            return [ValidationIssue("config.version", "must be 1")]
        return []

    # --- inference stage (shared worker). Real algorithms will call the detector here. ---
    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        return []

    def infer_with_state(self, frame: np.ndarray, cfg: dict[str, Any], state: Any) -> list[dict[str, Any]]:
        """What the engine calls (inference thread). Plugins whose inference keeps per-camera memory (previous frame,
        round-robin position) override this; it runs sequentially per camera, never concurrently with itself."""
        return self.infer(frame, cfg)

    def preload(self, cfg: dict[str, Any]) -> list[str]:
        """Load models that infer() does not touch on every frame (startup self-test, so no analysis starts with a
        cold or missing model). Returns their names."""
        return []

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        """Expected inference time per frame, for capacity predictions before anything is measured."""
        return 0.1

    # --- per-camera state (pure python, deterministic) ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> Any:
        return {"camera_id": camera_id, "cfg": cfg, "frames": 0}

    def process(self, state: Any, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        return AlgoOutput()

    def update_config(self, state: Any, cfg: dict[str, Any]) -> None:
        state["cfg"] = cfg

    def teardown(self, state: Any) -> None:
        return None

    def summary(self, state: Any) -> dict[str, Any] | None:
        """Small per-camera live summary for the session API (e.g. counting totals); None when not applicable."""
        return None

    def descriptor(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "editor": self.editor, "description": self.description,
            "required_classes": self.required_classes, "typical_fps": self.typical_fps,
            "needs_spatial_config": self.needs_spatial_config, "caveats": self.caveats,
            "config_schema": self.config_schema(), "defaults": self.defaults(), "overlay_kinds": self.overlay_kinds,
            "available": self.available,
            "unavailable_reason": None if self.available else (self.unavailable_reason or "not implemented yet"),
        }
