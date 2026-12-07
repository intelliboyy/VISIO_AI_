"""Inactivity / sleeping (contract §E). Inactivity is NOT proof of sleeping: events are for review (default severity medium).

No pose model is installed, so the signals are (each calibrated on the user's clips):
* motion energy — `infer_with_state()` attaches a 24×24 grey patch of every person; `process()` compares it with the same
  track's previous patch (mean |Δ| grey levels), smoothed (EMA). Measured medians: a perfectly still person 4.2 (box
  jitter only), a seated person using a phone 7.8, people in a meeting 15.5. "Still" = EMA < 9 − 6 × motion_sensitivity
  (6 at the default 0.5);
* posture — a lying person's box is wider than tall (box width/height in pixels ≥ LYING_RATIO);
* presence — post areas with `expect_presence`: nobody's feet inside.
Events (one key per episode, `ended` when it stops; all gated by `shift_schedule`):
* `inactivity_detected`  — a person in a post area (or anywhere, if no post area is drawn) still for `inactivity_threshold_s`;
* `posture_suspect_sleeping` — lying posture for `grace_s` (when `posture_check`);
* `post_unattended` — a post area that expects presence is empty for `inactivity_threshold_s`.
Moving = at least MOVING_SHARE of the raw energy samples in the last `grace_s` are above the threshold (a twitch is a
minority of the window; sustained activity, even a phone user's small movements, is a majority) — the smoothed energy is
only used to START the stillness clock (its decay tail would otherwise turn a 2-s twitch into ~9 s of "movement").
A person missing for longer than `grace_s` ends their episodes.
`require_prior_motion` (default on): only someone whose BOX has travelled ≥ MOVED_HEIGHTS × its height can become
"inactive" (a guard who walked to the post) — person-shaped objects that never move (a post the detector sees as a person
at conf ≈ 0.5 on the office and plaza clips) never alert, even when passers-by occlude them (that changes their image
patch, not their position). Cost: a person already motionless when monitoring starts is caught only after they first move.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from ..tracking.bytetrack import ByteTracker
from .algorithm_base import AlgoOutput, Algorithm, SCHEDULE_SCHEMA, SEVERITY_LABELS, ValidationIssue, frame_wh, ui
from .geometry import point_in_polygon, polygon_issues

SEVERITIES = ("info", "low", "medium", "high", "critical")
PATCH = 24
LYING_RATIO = 1.25
EMA = 0.3
MOVING_SHARE = 0.6
MOVED_HEIGHTS = 0.3


def inactivity_defaults() -> dict[str, Any]:
    return {
        "post_areas": [],                # [{"zone_id", "name", "polygon", "expect_presence"}]; none = whole frame
        "inactivity_threshold_s": 300.0,
        "motion_sensitivity": 0.5,
        "posture_check": True,
        "grace_s": 15.0,
        "shift_schedule": {"always": True, "windows": []},
        "severity": "medium",
        "min_confidence": 0.4,
        "require_prior_motion": True,
    }


def still_threshold(sensitivity: float) -> float:
    return 9.0 - 6.0 * sensitivity


@dataclass
class _Person:
    patch: np.ndarray | None = None
    energy: float | None = None         # EMA of patch motion energy
    samples: list[tuple[float, float]] = field(default_factory=list)   # (ts, raw energy) within the grace window
    has_moved: bool = False
    origin: tuple[float, float] | None = None     # first foot point
    still_since: float | None = None
    lying_since: float | None = None
    last_seen: float = 0.0
    inactive_key: str | None = None
    lying_key: str | None = None
    bbox: list[float] = field(default_factory=list)


@dataclass
class _Post:
    empty_since: float | None = None
    key: str | None = None


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    tracker: ByteTracker
    people: dict[int, _Person] = field(default_factory=dict)
    posts: dict[str, _Post] = field(default_factory=dict)
    frames: int = 0


class InactivityAlgorithm(Algorithm):
    id = "inactivity"
    name = "Inactivity / Sleeping"
    editor = "inactivity"
    description = "A person motionless (or lying) at a post for a long time, or a post left unattended."
    required_classes = ["person"]
    required_models = ["yolox"]
    typical_fps = 1.0
    needs_spatial_config = False
    overlay_kinds = ["objects", "zones"]
    caveats = ["Inactivity is not proof of sleeping: events are for review.",
               "No pose model: stillness comes from image motion inside the person's box, posture from its shape.",
               "Someone reading or watching a screen can be very still; use a long threshold (default 5 min)."]
    CameraState = CameraState

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, **inactivity_defaults()}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            "inactivity_threshold_s": {"type": "number", "minimum": 5, "maximum": 86400,
                                       **ui("Alert after motionless for", essential=True, unit="s", order=1)},
            "shift_schedule": {**SCHEDULE_SCHEMA, **ui("Active hours", essential=True, order=2, widget="schedule")},
            "motion_sensitivity": {"type": "number", "minimum": 0, "maximum": 1,
                                   **ui("Motion sensitivity", order=10, help="Higher = smaller movements count as awake (fewer alerts).")},
            "posture_check": {"type": "boolean", **ui("Also alert on a lying posture", order=11)},
            "require_prior_motion": {"type": "boolean", **ui("Only people seen moving before", order=14,
                                                             help="Ignores person-like objects that never move (posts, statues).")},
            "grace_s": {"type": "number", "minimum": 0, "maximum": 600, **ui("Grace time", unit="s", order=12,
                                                                             help="Brief movements or short absences shorter than this are ignored.")},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Minimum confidence", order=13)},
            "post_areas": {"type": "array", "items": {"type": "object", "required": ["zone_id", "polygon"], "properties": {
                "zone_id": {"type": "string"}, "name": {"type": "string"}, "polygon": {"type": "array", "items": point, "minItems": 3},
                "expect_presence": {"type": "boolean"}}}},
            "severity": {"enum": list(SEVERITIES), **ui("Severity", order=60, labels=SEVERITY_LABELS)}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        d = inactivity_defaults()
        out = {**d, **cfg}
        out["shift_schedule"] = {**d["shift_schedule"], **(cfg.get("shift_schedule") or {})}
        out["post_areas"] = [{"name": "", "expect_presence": True, **z} for z in out.get("post_areas") or [] if isinstance(z, dict)]
        return out

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        for key, lo, hi in (("inactivity_threshold_s", 5, 86400), ("motion_sensitivity", 0, 1), ("grace_s", 0, 600), ("min_confidence", 0.05, 0.99)):
            if not num(cfg[key]) or not lo <= cfg[key] <= hi:
                issues.append(ValidationIssue(f"config.{key}", f"must be {lo}..{hi}"))
        if not isinstance(cfg["require_prior_motion"], bool):
            issues.append(ValidationIssue("config.require_prior_motion", "must be true or false"))
        if not isinstance(cfg["posture_check"], bool):
            issues.append(ValidationIssue("config.posture_check", "must be true or false"))
        if cfg["severity"] not in SEVERITIES:
            issues.append(ValidationIssue("config.severity", f"must be one of {', '.join(SEVERITIES)}"))
        ids: set[str] = set()
        for i, z in enumerate(cfg["post_areas"]):
            zid = z.get("zone_id")
            if not isinstance(zid, str) or not zid.strip() or zid in ids:
                issues.append(ValidationIssue(f"config.post_areas[{i}].zone_id", "required and unique"))
            ids.add(str(zid))
            issues += [ValidationIssue(f"config.post_areas[{i}].{p}", m) for p, m in polygon_issues(z.get("polygon"), "polygon")]
        return issues

    # --- inference: persons + a small grey patch each (motion energy is computed in process) ---
    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        dets = get_detector().detect(frame, class_ids={0}, score_thr=0.1)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        H, W = gray.shape
        for d in dets:
            x1, y1, x2, y2 = d["bbox"]
            crop = gray[max(0, int(y1 * H)):int(y2 * H), max(0, int(x1 * W)):int(x2 * W)]
            if crop.size:
                d["feat"] = {"patch": cv2.resize(crop, (PATCH, PATCH), interpolation=cv2.INTER_AREA)}
        return dets

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        return max(0.005, (detector_warm_ms() or 100.0) / 1000.0)

    # --- state ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        cfg = self.resolved(cfg)
        conf = float(cfg["min_confidence"])
        return CameraState(camera_id, cfg, ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=max(conf, 0.5), lost_s=10.0))

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        state.cfg = self.resolved(cfg)

    def summary(self, state: CameraState) -> dict[str, Any]:
        return {"people": sum(1 for p in state.people.values() if p.last_seen and p.bbox),
                "inactive": sum(1 for p in state.people.values() if p.inactive_key),
                "lying": sum(1 for p in state.people.values() if p.lying_key),
                "unattended": sum(1 for p in state.posts.values() if p.key)}

    # --- per frame ---
    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        from .algorithms_intrusion import schedule_active
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        w, h = frame_wh(frame_meta)
        state.frames += 1
        active = schedule_active(cfg["shift_schedule"], ts)
        thr, grace, limit = still_threshold(float(cfg["motion_sensitivity"])), float(cfg["grace_s"]), float(cfg["inactivity_threshold_s"])
        tracks = state.tracker.update([d for d in detections if d.get("class") == "person"], ts)
        # tracker outputs carry the detector box of this frame; find each track's patch by box identity
        patch_of = {tuple(d["bbox"]): (d.get("feat") or {}).get("patch") for d in detections if d.get("class") == "person"}
        posts = cfg["post_areas"]

        def foot(b: list[float]) -> tuple[float, float]:
            return ((b[0] + b[2]) / 2, b[3])

        events: list[dict[str, Any]] = []
        seen: set[int] = set()
        objects = []
        for t in tracks:
            b = t["bbox"]
            in_post = next((z for z in posts if point_in_polygon(foot(b), z["polygon"])), None)
            if posts and in_post is None:
                continue                                          # only people at a post are watched
            tid = t["track_id"]
            seen.add(tid)
            p = state.people.setdefault(tid, _Person())
            p.last_seen, p.bbox = ts, b
            fx, fy = foot(b)
            p.origin = p.origin or (fx, fy)
            if ((fx - p.origin[0]) ** 2 + (fy - p.origin[1]) ** 2) ** 0.5 >= MOVED_HEIGHTS * (b[3] - b[1]):
                p.has_moved = True
            patch = patch_of.get(tuple(b))
            if patch is not None:
                patch = np.asarray(patch, np.float32)
                if p.patch is not None and p.patch.shape == patch.shape:
                    e = float(np.abs(patch - p.patch).mean())
                    p.energy = e if p.energy is None else EMA * e + (1 - EMA) * p.energy
                    p.samples = [x for x in p.samples if ts - x[0] <= grace] + [(ts, e)]
                p.patch = patch
            recent = [e for t0, e in p.samples if ts - t0 <= grace]
            moving = len(recent) >= 2 and sum(e >= thr for e in recent) >= MOVING_SHARE * len(recent)
            if moving:
                p.still_since = None                              # sustained movement: the stillness clock restarts
            elif p.energy is not None and p.energy < thr and p.still_since is None:
                p.still_since = ts
            # inactivity episode
            eligible = p.has_moved or not cfg["require_prior_motion"]
            if active and eligible and p.still_since is not None and ts - p.still_since >= limit and p.inactive_key is None:
                p.inactive_key = f"{state.camera_id}:inactive:{tid}:{ts}"
                events.append(self._created(state, "inactivity_detected", p.inactive_key, tid, b, in_post, ts, p.still_since,
                                            f"person #{tid} motionless {int(ts - p.still_since)} s", {"motion_energy": round(p.energy or 0, 2)}))
            elif p.inactive_key and (p.still_since is None or not active):
                events.append(self._ended(state, p.inactive_key, ts))
                p.inactive_key = None
            # lying posture
            lying = cfg["posture_check"] and ((b[2] - b[0]) * w) >= LYING_RATIO * ((b[3] - b[1]) * h)
            if lying:
                p.lying_since = p.lying_since if p.lying_since is not None else ts
                if active and p.lying_key is None and ts - p.lying_since >= grace:
                    p.lying_key = f"{state.camera_id}:lying:{tid}:{ts}"
                    events.append(self._created(state, "posture_suspect_sleeping", p.lying_key, tid, b, in_post, ts, p.lying_since,
                                                f"person #{tid} lying down", {}))
            else:
                p.lying_since = None
                if p.lying_key:
                    events.append(self._ended(state, p.lying_key, ts))
                    p.lying_key = None
            objects.append({"track_id": tid, "class": "person", "conf": round(t["conf"], 3), "bbox": b,
                            "state": {"still_s": round(ts - p.still_since, 1) if p.still_since is not None else 0.0,
                                      "inactive": p.inactive_key is not None, "lying": lying,
                                      "motion": round(p.energy, 2) if p.energy is not None else None}})
        # people gone for longer than the grace end their episodes
        for tid, p in list(state.people.items()):
            if tid in seen or ts - p.last_seen <= grace:
                continue
            for attr in ("inactive_key", "lying_key"):
                if getattr(p, attr):
                    events.append(self._ended(state, getattr(p, attr), ts))
            del state.people[tid]
        # post unattended
        zone_states = []
        for z in posts:
            post = state.posts.setdefault(z["zone_id"], _Post())
            occupied = any(point_in_polygon(foot(t["bbox"]), z["polygon"]) for t in tracks)
            if occupied or not z.get("expect_presence", True):
                post.empty_since = None
                if post.key:
                    events.append(self._ended(state, post.key, ts))
                    post.key = None
            else:
                post.empty_since = post.empty_since if post.empty_since is not None else ts
                if active and post.key is None and ts - post.empty_since >= limit:
                    post.key = f"{state.camera_id}:unattended:{z['zone_id']}:{ts}"
                    events.append({"kind": "created", "type": "post_unattended", "key": post.key, "camera_id": state.camera_id,
                                   "track_id": None, "zone_id": z["zone_id"], "zone_name": z.get("name") or z["zone_id"],
                                   "class": "person", "severity": cfg["severity"], "confidence": None, "bbox": None, "ts": ts,
                                   "dwell_s": round(ts - post.empty_since, 1), "entered_at": post.empty_since, "polygon": z["polygon"],
                                   "label": f"{z.get('name') or z['zone_id']} unattended", "extra": {"empty_s": round(ts - post.empty_since, 1)}})
            zone_states.append({"zone_id": z["zone_id"], "state": "violation" if post.key else "occupied" if occupied else "idle"})
        return AlgoOutput(tracked_objects=objects, overlay={"zones": zone_states}, candidate_events=events,
                          metrics={"frames": state.frames, **self.summary(state)})

    def _created(self, state: CameraState, typ: str, key: str, tid: int, b: list[float], post: dict[str, Any] | None, ts: float,
                 since: float, label: str, extra: dict[str, Any]) -> dict[str, Any]:
        return {"kind": "created", "type": typ, "key": key, "camera_id": state.camera_id, "track_id": tid,
                "zone_id": post["zone_id"] if post else None, "zone_name": (post.get("name") or post["zone_id"]) if post else None,
                "class": "person", "severity": state.cfg["severity"], "confidence": None, "bbox": [round(v, 4) for v in b],
                "ts": ts, "dwell_s": round(ts - since, 1), "entered_at": since, "label": label,
                "polygon": post["polygon"] if post else None, "extra": {**extra, "duration_s": round(ts - since, 1)}}

    @staticmethod
    def _ended(state: CameraState, key: str, ts: float) -> dict[str, Any]:
        return {"kind": "ended", "key": key, "camera_id": state.camera_id, "ts": ts, "ended_at": ts}
