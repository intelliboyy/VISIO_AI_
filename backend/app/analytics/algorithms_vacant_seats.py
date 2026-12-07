"""Vacant seats / people away from their desks (office areas).

Goal: in the selected area, know how many people are sitting and working, who has left their seat and for how long, and
raise an event when **y or more people have been away from their seats for more than x minutes** at the same time.

No seat drawing: seats are LEARNED from where people sit. Components (each unit-tested on its own):
1. Settled person — over the last `seat_learn_s`, at least SETTLE_FRACTION of a person's positions lie within
   SETTLE_RADIUS × box height of their median position. Seated people lean and gesture (box centre jumps up to ~0.4 box
   heights between frames in real meetings): a robust median test, not "never moved", so a gesture never restarts the
   clock — plus no net drift between the first and last quarter of the window, so even a slow walker never settles —
   and a seated posture: median box height/width ≤ SITTING_MAX_ASPECT (people standing and chatting never become seats).
2. Seat learning — a settled person not on a known seat creates a seat at their box. Seats are POSITIONS, not track IDs:
   a tracker ID switch (desk occlusion) does not lose the seat or its occupant.
3. Occupancy — ANY person whose box matches a seat (centre within MATCH_RADIUS × seat height, similar size) occupies it —
   gesturing or leaning does not make someone "away"; someone walking past is too brief to re-occupy (occupied_after_s).
   A seat becomes "away" only after `return_grace_s` without its person (desks and monitors hide people for a while);
   the away time counts from the moment the person was last seen there. Back on the seat for `occupied_after_s` ⇒ occupied
   (missed detections up to RETURN_GAP_S during that confirmation do not restart it).
   A seat counts for alerts only once established (occupied ≥ `establish_min` in total), so a visitor sitting briefly
   never becomes "a person who left". Seats away longer than `forget_after_h` are forgotten (not a desk any more).
4. Group rule — away_long = established seats away ≥ `away_after_min`. When |away_long| ≥ `min_people_away` (within the
   `schedule`), an event is `created` listing every away seat (left_at, away_s); `updated` when more people leave; `ended`
   when fewer than `min_people_away` remain away (or the schedule closes). One key per episode.
Pose (optional, `seatwatch/`): one shared YOLO-pose model labels each person seated / standing / unknown (skeleton ↔
detection by IoU ≥ POSE_MATCH_IOU, one-to-one). It vetoes seat learning for standing people, and someone STANDING at an
away seat never counts as its person returning (nor drags the seat box). metrics.pose = on | off | unavailable.
Stream outages (no frames > max(OUTAGE_MIN_S, return_grace_s)) are "unknown", not "everyone left": occupied seats get a
fresh grace period on resume. Changing `area` drops seats outside the new area.
Fixed cameras are assumed. Camera-motion compensation was tried and removed: on a fixed camera the median jitter of a few
people occasionally exceeds any small dead band, and those nudges random-walk the seats off their desks within half an
hour (duplicate seats, phantom "away"); on a panning clip the robust learning above already gives the same seat count.
Optional `area` polygon (person foot point inside); none = whole frame. Deterministic: timing only from frame_meta.
"""
from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..tracking.bytetrack import ByteTracker
from ..seatwatch.posture import PostureCfg, classify_posture
from ..seatwatch.pose import PoseModel, get_pose_model
from .algorithm_base import AlgoOutput, Algorithm, SCHEDULE_SCHEMA, SEVERITY_LABELS, ValidationIssue, frame_wh, ui
from .geometry import point_in_polygon, polygon_issues

SEVERITIES = ("info", "low", "medium", "high", "critical")
SETTLE_RADIUS = 0.5          # × box height: positions this close to the person's median position count as "in place"
SETTLE_FRACTION = 0.75       # share of the learning window that must be "in place"
SITTING_MAX_ASPECT = 2.8     # median box height/width (pixels) of a SEATED person; standing/walking people are taller
                             # (relaxed to 2.8 to support elevated, angled, or portrait cameras)
MATCH_RADIUS = 0.6           # × seat height: a person whose box centre is this close to a seat is on that seat
SIZE_RATIO = (0.5, 2.0)      # person height / seat height (sitting vs standing at the desk both match)
SEAT_EMA = 0.1               # seat box follows its occupant slowly (chair moved a little)
RETURN_GAP_S = 5.0           # a returning person may be missed this long without restarting the return confirmation
POSE_MATCH_IOU = 0.3         # a pose skeleton belongs to a person detection only if their boxes overlap at least this much
DET_MATCH_IOU = 0.5          # a track's posture comes from the detection it was updated with (same box ⇒ IoU ≈ 1)
OUTAGE_MIN_S = 5.0           # no frames for longer than max(this, return_grace_s) = stream outage: nobody "left" during it


def vacant_seats_defaults() -> dict[str, Any]:
    return {
        "area": None,                    # polygon [[x, y], …] or None = whole frame
        "away_after_min": 1.0,           # x: default 1 min
        "min_people_away": 1,            # y: default 1 person away triggers alert
        "seat_learn_s": 15.0,            # learn seat after 15s
        "occupied_after_s": 5.0,
        "return_grace_s": 10.0,          # 10s grace before marked away
        "establish_min": 2.0,            # a seat counts after 2 min of use: visitors / passers-by never become seats
                                         # (0 was measured: 7-11 phantom seats instead of 6 and false alerts in PA_visitor/PA_walkers)
        "forget_after_h": 8.0,
        "min_confidence": 0.35,
        "pose_enabled": True,
        "kp_conf": 0.4,
        "pose_weights": "",
        "pose_imgsz": 960,
        "pose_device": "cpu",
        "pose_half": False,
        "severity": "medium",
        "schedule": {"always": True, "windows": []},
    }


def box_centre(b: list[float]) -> tuple[float, float]:
    return ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)


def box_h(b: list[float]) -> float:
    return max(b[3] - b[1], 1e-6)


def _iou(a: list[float], b: list[float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    intersection = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return intersection / max(area_a + area_b - intersection, 1e-9)


def _detection_of(track_box: list[float], detections: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The person detection a track was updated with this frame (None if no detection overlaps it enough)."""
    best, best_iou = None, DET_MATCH_IOU
    for d in detections:
        if d.get("class") == "person" and (iou := _iou(track_box, d["bbox"])) >= best_iou:
            best, best_iou = d, iou
    return best


def _foot_in_area(box: list[float], area: Any) -> bool:
    return area is None or point_in_polygon(((box[0] + box[2]) / 2, box[3]), area)


def matches_seat(person: list[float], seat: list[float]) -> float | None:
    """Normalised centre distance (÷ seat height) if `person` is on `seat`, else None."""
    (px, py), (sx, sy) = box_centre(person), box_centre(seat)
    d = ((px - sx) ** 2 + (py - sy) ** 2) ** 0.5 / box_h(seat)
    ratio = box_h(person) / box_h(seat)
    return d if d <= MATCH_RADIUS and SIZE_RATIO[0] <= ratio <= SIZE_RATIO[1] else None


@dataclass
class _Track:
    last_c: tuple[float, float]
    last_ts: float
    history: deque = field(default_factory=lambda: deque(maxlen=4000))   # [ts, cx, cy, h, aspect_px]


def settled_since(history: deque, ts: float, learn_s: float) -> float | None:
    """Start of the learning window if the person has been "in place" for it (robust to gestures), else None."""
    if not history or ts - history[0][0] < learn_s:
        return None
    window = [p for p in history if p[0] >= ts - learn_s]
    mx, my = statistics.median(p[1] for p in window), statistics.median(p[2] for p in window)
    if statistics.median(p[4] for p in window) > SITTING_MAX_ASPECT:
        return None                                                   # standing / walking, not sitting
    pose = [p[5] for p in window if len(p) > 5 and p[5] is not None]
    if pose and sum(value is True for value in pose) < 0.6 * len(pose):
        return None                                                   # pose model says the person is standing
    radius = SETTLE_RADIUS * statistics.median(p[3] for p in window)
    inside = sum(1 for p in window if ((p[1] - mx) ** 2 + (p[2] - my) ** 2) ** 0.5 <= radius)
    if inside < SETTLE_FRACTION * len(window):
        return None
    # no net drift: a gesturing person comes back to the same place, a slow walker does not
    q = max(1, len(window) // 4)
    sx, sy = statistics.median(p[1] for p in window[:q]), statistics.median(p[2] for p in window[:q])
    ex, ey = statistics.median(p[1] for p in window[-q:]), statistics.median(p[2] for p in window[-q:])
    return window[0][0] if ((ex - sx) ** 2 + (ey - sy) ** 2) ** 0.5 <= radius else None


@dataclass
class _Seat:
    seat_id: str
    box: list[float]
    state: str = "occupied"              # occupied | away
    since: float = 0.0                   # when the current state began (away: when the person was last seen there)
    last_seen: float = 0.0
    return_since: float | None = None
    return_seen: float = 0.0             # last time the returning person was seen on the seat
    occupied_s: float = 0.0              # total time occupied (establishment)
    track_id: int | None = None

    def established(self, establish_s: float) -> bool:
        return self.occupied_s >= establish_s


@dataclass
class CameraState:
    camera_id: str
    cfg: dict[str, Any]
    tracker: ByteTracker
    tracks: dict[int, _Track] = field(default_factory=dict)
    seats: dict[str, _Seat] = field(default_factory=dict)
    next_seat: int = 1
    episode_key: str | None = None
    episode_seats: set[str] = field(default_factory=set)
    episode_max: int = 0
    last_ts: float | None = None
    frames: int = 0
    pose_model: PoseModel | None = None
    pose_status: str = "off"             # off | on | unavailable (shown in metrics: a silent box-only fallback is visible)


class VacantSeatsAlgorithm(Algorithm):
    id = "vacant_seats"
    name = "People away from desks"
    editor = "polygon_zone"
    description = "Learns where people sit; alerts when y or more people have been away from their seats for more than x minutes."
    required_classes = ["person"]
    required_models = ["yolox", "pose"]
    typical_fps = 1.0
    needs_spatial_config = False
    overlay_kinds = ["seats", "objects"]
    caveats = [
        "Seats are learned from where people sit still: the first minutes after starting are a learning period.",
        "Set working hours (schedule); otherwise everyone going home is reported as people away.",
        "Accuracy depends on camera angle; people fully hidden behind monitors for longer than the grace time count as away.",
    ]
    _Seat = _Seat
    CameraState = CameraState

    def defaults(self) -> dict[str, Any]:
        return {"version": 1, **vacant_seats_defaults()}

    def config_schema(self) -> dict[str, Any]:
        point = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 2, "maxItems": 2}
        return {"type": "object", "required": ["version"], "properties": {
            "version": {"const": 1},
            "away_after_min": {"type": "number", "minimum": 0.1, "maximum": 1440,
                               **ui("Alert when people are away longer than", essential=True, unit="min", order=1)},
            "min_people_away": {"type": "integer", "minimum": 1, "maximum": 500,
                                **ui("…and at least this many people are away", essential=True, unit="people", order=2)},
            "schedule": {**SCHEDULE_SCHEMA, **ui("Working hours", essential=True, order=3, widget="schedule",
                                                 help="Outside working hours nobody is reported (people going home).")},
            "seat_learn_s": {"type": "number", "minimum": 5, "maximum": 3600,
                             **ui("Learn a seat after someone sits still for", unit="s", order=10)},
            "establish_min": {"type": "number", "minimum": 0, "maximum": 600,
                              **ui("A seat counts after it was used for", unit="min", order=11, help="Visitors who sit briefly never count.")},
            "return_grace_s": {"type": "number", "minimum": 0, "maximum": 600,
                               **ui("Hidden behind a monitor up to", unit="s", order=12, help="Longer than this without being seen = left the seat.")},
            "occupied_after_s": {"type": "number", "minimum": 0, "maximum": 600, **ui("Back at the seat after", unit="s", order=13)},
            "forget_after_h": {"type": "number", "minimum": 0.1, "maximum": 168, **ui("Forget seats empty for", unit="h", order=14)},
            "min_confidence": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Minimum confidence", order=15)},
            "pose_enabled": {"type": "boolean", **ui("Use pose-based seated detection", order=16)},
            "kp_conf": {"type": "number", "minimum": 0.05, "maximum": 0.99, **ui("Minimum pose keypoint confidence", order=17)},
            "pose_weights": {"type": "string", **ui("Pose model path or Ultralytics weights name", order=18)},
            "pose_imgsz": {"type": "integer", "minimum": 320, "maximum": 1920, **ui("Pose model input size", unit="px", order=19)},
            "pose_device": {"type": "string", **ui("Pose model device", order=20, help="Examples: 0, cpu, cuda:0")},
            "pose_half": {"type": "boolean", **ui("Use FP16 pose inference", order=21)},
            "area": {"anyOf": [{"type": "null"}, {"type": "array", "items": point, "minItems": 3}]},
            "severity": {"enum": list(SEVERITIES), **ui("Severity", order=60, labels=SEVERITY_LABELS)}}}

    @staticmethod
    def resolved(cfg: dict[str, Any]) -> dict[str, Any]:
        d = vacant_seats_defaults()
        out = {**d, **cfg}
        out["schedule"] = {**d["schedule"], **(cfg.get("schedule") or {})}
        return out

    def validate_config(self, cfg: dict[str, Any]) -> list[ValidationIssue]:
        from .algorithms_intrusion import _hhmm
        issues = super().validate_config(cfg)
        if issues:
            return issues
        cfg = self.resolved(cfg)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        ranges = (("away_after_min", 0.1, 1440), ("seat_learn_s", 5, 3600), ("occupied_after_s", 0, 600), ("return_grace_s", 0, 600),
                  ("establish_min", 0, 600), ("forget_after_h", 0.1, 168), ("min_confidence", 0.05, 0.99))
        for key, lo, hi in ranges:
            if not num(cfg[key]) or not lo <= cfg[key] <= hi:
                issues.append(ValidationIssue(f"config.{key}", f"must be {lo}..{hi}"))
        if not isinstance(cfg["pose_enabled"], bool):
            issues.append(ValidationIssue("config.pose_enabled", "must be true or false"))
        if not num(cfg["kp_conf"]) or not 0.05 <= cfg["kp_conf"] <= 0.99:
            issues.append(ValidationIssue("config.kp_conf", "must be 0.05..0.99"))
        if not isinstance(cfg["pose_weights"], str):
            issues.append(ValidationIssue("config.pose_weights", "must be a string"))
        if not isinstance(cfg["pose_imgsz"], int) or isinstance(cfg["pose_imgsz"], bool) or not 320 <= cfg["pose_imgsz"] <= 1920:
            issues.append(ValidationIssue("config.pose_imgsz", "must be 320..1920"))
        if not isinstance(cfg["pose_device"], str) or not cfg["pose_device"].strip():
            issues.append(ValidationIssue("config.pose_device", "must be a device name"))
        if not isinstance(cfg["pose_half"], bool):
            issues.append(ValidationIssue("config.pose_half", "must be true or false"))
        y = cfg["min_people_away"]
        if not isinstance(y, int) or isinstance(y, bool) or not 1 <= y <= 500:
            issues.append(ValidationIssue("config.min_people_away", "must be a whole number 1..500"))
        if cfg["severity"] not in SEVERITIES:
            issues.append(ValidationIssue("config.severity", f"must be one of {', '.join(SEVERITIES)}"))
        if cfg["area"] is not None:
            issues += [ValidationIssue(f"config.area{p[len('polygon'):]}", m) for p, m in polygon_issues(cfg["area"], "polygon")]
        sched = cfg["schedule"]
        if not sched.get("always", True):
            windows = sched.get("windows") or []
            if not windows:
                issues.append(ValidationIssue("config.schedule.windows", "add at least one working-hours window or set always"))
            for k, w in enumerate(windows):
                if _hhmm(w.get("from", "")) is None or _hhmm(w.get("to", "")) is None:
                    issues.append(ValidationIssue(f"config.schedule.windows[{k}]", "from/to must be HH:MM"))
        return issues

    # --- inference ---
    def infer(self, frame: np.ndarray, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        from ..inference.yolox import get_detector
        return get_detector().detect(frame, class_ids={0}, score_thr=0.1)       # persons; low boxes feed ByteTrack stage 3

    def preload(self, cfg: dict[str, Any]) -> list[str]:
        resolved = self.resolved(cfg)
        if not resolved["pose_enabled"]:
            return []
        model = self._pose_model(resolved)
        if not model.load():
            return ["pose: unavailable"]
        return [Path(model.weights).name]

    @staticmethod
    def _pose_model(cfg: dict[str, Any]) -> PoseModel:
        return get_pose_model(cfg["pose_weights"].strip() or None, int(cfg["pose_imgsz"]), float(cfg["kp_conf"]),
                              cfg["pose_device"].strip(), bool(cfg["pose_half"]))

    def infer_with_state(self, frame: np.ndarray, cfg: dict[str, Any], state: Any) -> list[dict[str, Any]]:
        """Run the shared person detector and optional separate pose-seat classifier."""
        detections = self.infer(frame, cfg)
        cfg = self.resolved(cfg)
        if not cfg["pose_enabled"]:
            state.pose_status = "off"
            return detections
        if state.pose_model is None:
            state.pose_model = self._pose_model(cfg)          # shared by all cameras with the same pose settings

        persons = state.pose_model.infer(frame)
        state.pose_status = "on" if state.pose_model.available else "unavailable"
        if len(persons.boxes) == 0:
            return detections

        h, w = frame.shape[:2]
        posture_cfg = PostureCfg(kp_conf=float(cfg["kp_conf"]))
        pose_boxes = [[float(b[0]) / w, float(b[1]) / h, float(b[2]) / w, float(b[3]) / h] for b in persons.boxes]
        people = [d for d in detections if d.get("class") == "person"]
        # one skeleton per detection, best overlaps first; a neighbour's skeleton never lends its posture
        pairs = sorted(((iou, di, pi) for di, d in enumerate(people) for pi, pb in enumerate(pose_boxes)
                        if (iou := _iou(d["bbox"], pb)) >= POSE_MATCH_IOU), reverse=True)
        used_d: set[int] = set()
        used_p: set[int] = set()
        for _, di, pi in pairs:
            if di in used_d or pi in used_p:
                continue
            used_d.add(di)
            used_p.add(pi)
            detection = people[di]
            posture = classify_posture(persons.kp[pi], persons.kc[pi], (h, w), posture_cfg)
            detection["feat"] = {
                "posture": "seated" if posture is True else "standing" if posture is False else "unknown",
                "seated": posture,
            }
        return detections

    def estimated_cost_s(self, cfg: dict[str, Any]) -> float:
        from ..inference.yolox import detector_warm_ms
        cost = (detector_warm_ms() or 100.0) / 1000.0
        resolved = self.resolved(cfg)
        if resolved["pose_enabled"]:
            pose_ms = self._pose_model(resolved).last_ms
            cost += (pose_ms if pose_ms is not None else 300.0) / 1000.0
        return max(0.005, cost)

    # --- state ---
    def create_state(self, camera_id: str, cfg: dict[str, Any]) -> CameraState:
        cfg = self.resolved(cfg)
        conf = float(cfg["min_confidence"])
        # long lost_s: seated people are often hidden behind monitors for a while
        tracker = ByteTracker(high_thr=conf, low_thr=0.1, new_track_thr=max(conf, 0.4), lost_s=max(5.0, float(cfg["return_grace_s"])))
        return CameraState(camera_id, cfg, tracker)

    def update_config(self, state: CameraState, cfg: dict[str, Any]) -> None:
        previous = state.cfg
        state.cfg = self.resolved(cfg)          # learned seats and away clocks are kept
        pose_keys = ("pose_enabled", "pose_weights", "pose_imgsz", "pose_device", "pose_half", "kp_conf")
        if any(previous.get(key) != state.cfg.get(key) for key in pose_keys):
            state.pose_model = None
        if previous.get("area") != state.cfg["area"]:
            # seats outside the new area would otherwise stay "away" forever and keep raising alerts
            state.seats = {sid: s for sid, s in state.seats.items() if _foot_in_area(s.box, state.cfg["area"])}

    def summary(self, state: CameraState) -> dict[str, Any]:
        return self._summary(state, state.last_ts or 0.0)

    # --- per frame ---
    def process(self, state: CameraState, frame_meta: dict[str, Any], detections: list[dict[str, Any]]) -> AlgoOutput:
        from .algorithms_intrusion import schedule_active
        cfg = state.cfg
        ts = float(frame_meta.get("wall_ts", frame_meta.get("ts", 0.0)))
        w, h = frame_wh(frame_meta)
        prev_ts = state.last_ts
        dt = 0.0 if prev_ts is None else max(0.0, ts - prev_ts)
        state.last_ts = ts
        state.frames += 1
        grace = float(cfg["return_grace_s"])
        if prev_ts is not None and dt > max(OUTAGE_MIN_S, grace):
            # no frames for a while (stream outage, detector error, paused analysis): nothing was observed, so nobody
            # "left" during the gap — occupied seats get a fresh grace period instead of all turning "away" at once
            for seat in state.seats.values():
                if seat.state == "occupied":
                    seat.last_seen = ts
                seat.return_since = None

        tracks = state.tracker.update([d for d in detections if d.get("class") == "person"], ts)
        area = cfg["area"]
        persons = [t for t in tracks if _foot_in_area(t["bbox"], area)]
        det_of = {t["track_id"]: _detection_of(t["bbox"], detections) for t in persons}

        # 1. per-track position history (settledness is judged on it)
        learn_s = float(cfg["seat_learn_s"])
        settled: dict[int, float] = {}
        posture_of: dict[int, bool | None] = {}
        for t in persons:
            c, bh = box_centre(t["bbox"]), box_h(t["bbox"])
            tr = state.tracks.get(t["track_id"])
            if tr is None:
                tr = state.tracks[t["track_id"]] = _Track(last_c=c, last_ts=ts)
            tr.last_c, tr.last_ts = c, ts
            aspect = (bh * h) / max((t["bbox"][2] - t["bbox"][0]) * w, 1e-6)
            matching = det_of[t["track_id"]]
            value = (matching or {}).get("feat", {}).get("seated")
            seated: bool | None = None if value is None else bool(value)
            posture_of[t["track_id"]] = seated
            tr.history.append([ts, c[0], c[1], bh, aspect, seated])
            while tr.history and tr.history[0][0] < ts - learn_s - 5:
                tr.history.popleft()
            since = settled_since(tr.history, ts, learn_s)
            if since is not None:
                settled[t["track_id"]] = since
        if state.frames % 30 == 0:
            state.tracks = {k: v for k, v in state.tracks.items() if ts - v.last_ts <= 60.0}

        # 2. assign people to known seats (greedy by distance) — anyone on the seat, gesturing or not
        by_id = {t["track_id"]: t for t in persons}
        pairs = sorted((d, sid, tid) for tid, t in by_id.items() for sid, seat in state.seats.items()
                       if (d := matches_seat(t["bbox"], seat.box)) is not None)
        seat_person: dict[str, dict[str, Any]] = {}
        used: set[int] = set()
        for _, sid, tid in pairs:
            if sid in seat_person or tid in used:
                continue
            seat_person[sid] = by_id[tid]
            used.add(tid)
        # 3. learn new seats from settled people who are on no known seat
        for tid, since in sorted(settled.items()):
            t = by_id[tid]
            if tid in used or any(matches_seat(t["bbox"], seat.box) is not None for seat in state.seats.values()):
                continue
            sid = f"SEAT-{state.next_seat}"
            state.next_seat += 1
            state.seats[sid] = _Seat(sid, list(t["bbox"]), "occupied", since=since, last_seen=ts, occupied_s=ts - since, track_id=tid)
            seat_person[sid] = t
            used.add(tid)

        for sid, seat in list(state.seats.items()):
            p = seat_person.get(sid)
            standing = p is not None and posture_of.get(p["track_id"]) is False
            if p is not None and seat.state == "away" and standing:
                p = None          # someone STANDING at an empty seat (colleague, cleaner) is not its person coming back
            if p is not None:
                if not standing:  # the seat follows its seated occupant only, never someone standing over it
                    seat.box = [(1 - SEAT_EMA) * a + SEAT_EMA * b for a, b in zip(seat.box, p["bbox"])]
                seat.track_id = p["track_id"]
                if seat.state == "occupied":
                    seat.occupied_s += min(dt, ts - seat.last_seen) if seat.last_seen else dt
                    seat.last_seen = ts
                else:
                    seat.return_since = seat.return_since if seat.return_since is not None else ts
                    seat.return_seen = ts
                    if ts - seat.return_since >= float(cfg["occupied_after_s"]):
                        seat.state, seat.since, seat.last_seen, seat.return_since = "occupied", seat.return_since, ts, None
            else:
                # a missed detection is "unknown", not "left again": only a gap > RETURN_GAP_S restarts the return clock
                if seat.return_since is not None and ts - seat.return_seen > min(RETURN_GAP_S, grace):
                    seat.return_since = None
                if seat.state == "occupied" and ts - seat.last_seen > grace:
                    seat.state, seat.since = "away", seat.last_seen               # away since they were last seen
                elif seat.state == "away" and ts - seat.since > float(cfg["forget_after_h"]) * 3600:
                    del state.seats[sid]                                          # empty all day: not a desk in use

        # 4. group rule
        events = self._group_rule(state, ts, schedule_active(cfg["schedule"], ts))
        seat_of = {p["track_id"]: sid for sid, p in seat_person.items()}
        objects = []
        for t in persons:
            matching = det_of[t["track_id"]]
            pose_value = matching.get("feat", {}).get("posture", "unknown") if matching is not None else "unknown"
            objects.append({"track_id": t["track_id"], "class": "person", "conf": round(t["conf"], 3), "bbox": t["bbox"],
                            "state": {"seat_id": seat_of.get(t["track_id"]), "settled": t["track_id"] in settled,
                                      "posture": pose_value}})
        est_s = float(cfg["establish_min"]) * 60
        overlay = {"seats": [{"seat_id": sid, "bbox": [round(v, 4) for v in s.box], "state": s.state, "since": round(s.since, 3),
                              "away_s": round(ts - s.since, 1) if s.state == "away" else 0.0, "established": s.established(est_s)}
                             for sid, s in state.seats.items()],
                   "area": area}
        return AlgoOutput(tracked_objects=objects, overlay=overlay, candidate_events=events,
                          metrics={"frames": state.frames, "pose": state.pose_status, **self._summary(state, ts)})

    # ------------------------------------------------------------------ helpers
    def _away_long(self, state: CameraState, ts: float) -> list[_Seat]:
        cfg = state.cfg
        x_s, est_s = float(cfg["away_after_min"]) * 60, float(cfg["establish_min"]) * 60
        return sorted((s for s in state.seats.values() if s.state == "away" and s.established(est_s) and ts - s.since >= x_s),
                      key=lambda s: (s.since, s.seat_id))

    def _summary(self, state: CameraState, ts: float) -> dict[str, Any]:
        est_s = float(state.cfg["establish_min"]) * 60
        seats = [s for s in state.seats.values() if s.established(est_s)]
        away = [s for s in seats if s.state == "away"]
        return {"seats": len(seats), "occupied": sum(s.state == "occupied" for s in seats), "away": len(away),
                "away_over_limit": len(self._away_long(state, ts)), "learning": len(state.seats) - len(seats),
                "longest_away_s": round(max((ts - s.since for s in away), default=0.0), 1)}

    def _group_rule(self, state: CameraState, ts: float, active: bool) -> list[dict[str, Any]]:
        cfg = state.cfg
        away = self._away_long(state, ts)
        y = int(cfg["min_people_away"])
        detail = [{"seat_id": s.seat_id, "left_at": round(s.since, 3), "away_s": round(ts - s.since, 1)} for s in away]
        summ = self._summary(state, ts)
        extra = {"people_away": len(away), "min_people_away": y, "away_after_min": cfg["away_after_min"], "away": detail,
                 "seats": summ["seats"], "occupied": summ["occupied"]}
        if active and len(away) >= y:
            ids = {s.seat_id for s in away}
            if state.episode_key is None:
                state.episode_key, state.episode_seats, state.episode_max = f"{state.camera_id}:away:{ts}", ids, len(ids)
                boxes = [{"bbox": [round(v, 4) for v in s.box], "label": f"{s.seat_id} away {int(ts - s.since) // 60}:{int(ts - s.since) % 60:02d}"} for s in away]
                return [{"kind": "created", "type": "people_away", "key": state.episode_key, "camera_id": state.camera_id,
                         "track_id": None, "zone_id": None, "class": "person", "severity": cfg["severity"], "confidence": None,
                         "bbox": None, "ts": ts, "dwell_s": None, "entered_at": min(s.since for s in away), "boxes": boxes,
                         "polygon": cfg["area"], "label": f"{len(away)} people away > {cfg['away_after_min']:g} min", "extra": extra}]
            if not ids <= state.episode_seats:                             # more people left during the episode
                state.episode_seats |= ids
                state.episode_max = max(state.episode_max, len(ids))
                return [{"kind": "updated", "key": state.episode_key, "camera_id": state.camera_id, "ts": ts, "extra": extra}]
            return []
        if state.episode_key is not None:                                  # enough returned, or outside working hours
            key, state.episode_key = state.episode_key, None
            # keep the alert's record of WHO was away (people_away / away are not overwritten by the empty "now")
            out = {"kind": "ended", "key": key, "camera_id": state.camera_id, "ts": ts, "ended_at": ts,
                   "extra": {"max_people_away": state.episode_max, "still_away_at_end": len(away), "seats": extra["seats"],
                             "occupied": extra["occupied"]}}
            state.episode_seats, state.episode_max = set(), 0
            return [out]
        return []
