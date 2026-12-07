"""Capacity-aware analysis scheduler (instructions: STREAM PROCESSING §5).

Pure logic, no I/O, time is always passed in → deterministic and property-testable.

Model
* The inference worker can do T analyses/s (measured: EWMA of processing time).
* Each camera i has priority p_i (1..5), target_fps_i, and mode (displayed counts double).
  weight w_i = PRIORITY_WEIGHT[p_i] × (2 if displayed else 1)
* Budget b_i = water-filling of T by weight, capped at target_fps_i; leftover from capped
  cameras is redistributed to the others.
* Pacing (earliest deadline): each camera is "due" every 1/b_i seconds. When the worker is
  free it takes, among due cameras that have a FRESH frame not analysed yet
  (age ≤ max_frame_age_s), the MOST OVERDUE one. A camera whose frame is late is therefore
  served the moment the frame arrives. Catch-up is bounded (credit_cap_s) so an idle camera
  cannot burst. Latest-frame-wins, nothing is queued.
* A camera with no frames for 2 × max_frame_age_s is "starved" and excluded from budgeting
  until frames return, so its share goes to cameras that can use it.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Literal, Mapping

PRIORITY_WEIGHT = {1: 0.5, 2: 0.75, 3: 1.0, 4: 1.5, 5: 2.0}
Health = Literal["ok", "starved", "stalled", "offline"]
STATS_WINDOW_S = 5.0
STALL_AFTER_S = 5.0


@dataclass(frozen=True)
class FrameMeta:
    seq: int
    ts: float  # seconds, same clock as `now`


@dataclass
class CameraSched:
    camera_id: str
    priority: int = 3
    target_fps: float = 5.0
    displayed: bool = False
    paused: bool = False
    online: bool = True
    source_ok: bool = True        # frames arriving recently (else excluded from budgeting)
    next_due: float = 0.0
    budget: float = 0.0
    last_seq: int = -1
    registered_at: float = 0.0
    last_done_at: float | None = None
    last_lag_s: float | None = None
    starved: bool = False
    done: deque[float] = field(default_factory=deque)  # completion timestamps within STATS_WINDOW_S

    @property
    def weight(self) -> float:
        return PRIORITY_WEIGHT[self.priority] * (2.0 if self.displayed else 1.0)


def water_fill(capacity: float, cams: list[CameraSched]) -> dict[str, float]:
    """Split `capacity` by weight, never above a camera's target; redistribute leftovers."""
    budgets: dict[str, float] = {}
    active = [c for c in cams if c.target_fps > 0]
    remaining = max(0.0, capacity)
    while active:
        total_w = sum(c.weight for c in active)
        capped = [c for c in active if remaining * c.weight / total_w >= c.target_fps]
        if not capped:
            for c in active:
                budgets[c.camera_id] = remaining * c.weight / total_w
            break
        for c in capped:
            budgets[c.camera_id] = c.target_fps
            remaining -= c.target_fps
        active = [c for c in active if c not in capped]
    for c in cams:
        budgets.setdefault(c.camera_id, 0.0)
    return budgets


class Scheduler:
    def __init__(self, initial_throughput: float = 10.0, max_frame_age_s: float = 1.5, credit_cap_s: float = 1.0,
                 ewma_alpha: float = 0.2) -> None:
        self.cams: dict[str, CameraSched] = {}
        self.throughput = initial_throughput        # analyses / s the worker can sustain
        self.measured = False
        self.max_frame_age_s = max_frame_age_s
        self.credit_cap_s = credit_cap_s
        self.alpha = ewma_alpha
        self._avg_cost_s: float | None = None
        self._last_accrue: float | None = None
        self.durations: deque[float] = deque(maxlen=200)  # recent processing times (s) for p50/p95

    # ---------------- membership ----------------
    def register(self, camera_id: str, now: float, priority: int = 3, target_fps: float = 5.0, displayed: bool = False) -> None:
        if priority not in PRIORITY_WEIGHT:
            raise ValueError("priority must be 1..5")
        if target_fps <= 0:
            raise ValueError("target_fps must be > 0")
        self.cams[camera_id] = CameraSched(camera_id, priority, float(target_fps), displayed, registered_at=now, next_due=now)
        self._rebudget()

    def unregister(self, camera_id: str) -> None:
        self.cams.pop(camera_id, None)
        self._rebudget()

    def update(self, camera_id: str, **changes: object) -> None:
        cam = self.cams[camera_id]
        for key in ("priority", "target_fps", "displayed", "paused", "online"):
            if key in changes and changes[key] is not None:
                setattr(cam, key, changes[key])
        if cam.priority not in PRIORITY_WEIGHT:
            raise ValueError("priority must be 1..5")
        self._rebudget()

    def _schedulable(self) -> list[CameraSched]:
        return [c for c in self.cams.values() if not c.paused and c.online]

    def _rebudget(self) -> None:
        budgets = water_fill(self.throughput, [c for c in self._schedulable() if c.source_ok])
        for cam in self.cams.values():
            cam.budget = budgets.get(cam.camera_id, 0.0)

    # ---------------- capacity measurement ----------------
    def observe_cost(self, duration_s: float) -> None:
        """Processing time of one analysis → EWMA → throughput = 1 / avg cost (single worker)."""
        if duration_s <= 0:
            return
        self.durations.append(duration_s)
        self._avg_cost_s = duration_s if self._avg_cost_s is None else self.alpha * duration_s + (1 - self.alpha) * self._avg_cost_s
        self.throughput = 1.0 / self._avg_cost_s
        self.measured = True
        self._rebudget()

    # ---------------- dispatch ----------------
    def pick(self, now: float, frames: Mapping[str, FrameMeta | None]) -> tuple[str, FrameMeta] | None:
        """Camera to analyse next, or None if nobody is due with a fresh frame."""
        best: CameraSched | None = None
        early: CameraSched | None = None   # work-conserving fallback: fresh frame, due within half a period
        changed = False
        for cam in self._schedulable():
            frame = frames.get(cam.camera_id)
            fresh = frame is not None and frame.seq > cam.last_seq and now - frame.ts <= self.max_frame_age_s
            newest = frame.ts if frame is not None else cam.registered_at
            source_ok = now - newest <= 2 * self.max_frame_age_s
            if source_ok != cam.source_ok:
                cam.source_ok, changed = source_ok, True
                if source_ok:
                    cam.next_due = now          # back: due immediately
            due = cam.budget > 0 and now >= cam.next_due
            # "starved" = the SOURCE stopped delivering (no frame for 2 × max age). Being due a few ms
            # before the next frame arrives is normal phase jitter, not starvation.
            cam.starved = not source_ok
            if due and fresh and (best is None or cam.next_due < best.next_due
                                  or (cam.next_due == best.next_due and cam.weight > best.weight)):
                best = cam
            elif (not due and fresh and cam.budget > 0 and cam.next_due - now <= 0.5 / cam.budget
                  and (early is None or cam.next_due < early.next_due)):
                early = cam
        if changed:
            self._rebudget()
        # Rather than idle a few ms before the next deadline, start the camera due soonest; its next
        # slot is still counted from its own deadline, so its long-run rate stays at its budget.
        best = best or early
        if best is None or best.budget <= 0:
            return None
        best.next_due = max(best.next_due, now - self.credit_cap_s) + 1.0 / best.budget
        frame = frames[best.camera_id]
        assert frame is not None
        best.last_seq = frame.seq
        return best.camera_id, frame

    def next_due_in(self, now: float) -> float:
        """Seconds until some camera is due (for the worker's idle sleep)."""
        dues = [c.next_due - now for c in self._schedulable() if c.budget > 0]
        return max(0.0, min(dues)) if dues else 0.25

    def complete(self, camera_id: str, now: float, frame: FrameMeta, duration_s: float) -> None:
        cam = self.cams.get(camera_id)
        self.observe_cost(duration_s)
        if cam is None:
            return
        cam.done.append(now)
        cam.last_done_at = now
        cam.last_lag_s = max(0.0, now - frame.ts)

    # ---------------- stats ----------------
    def camera_stats(self, now: float) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {}
        for cam in self.cams.values():
            while cam.done and now - cam.done[0] > STATS_WINDOW_S:
                cam.done.popleft()
            window = min(STATS_WINDOW_S, max(1e-6, now - cam.registered_at))
            effective = len(cam.done) / window if now - cam.registered_at >= 1.0 else 0.0
            # A slow camera (e.g. 0.2 fps budget) is not "stalled" just because 5 s passed: allow 3 periods.
            stall_after = max(STALL_AFTER_S, 3.0 / cam.budget) if cam.budget > 0 else math.inf
            if not cam.online:
                health: Health = "offline"
            elif cam.paused:
                health = "ok"
            elif cam.starved:
                health = "starved"      # due for analysis but its frames are missing/stale (source problem)
            elif now - (cam.last_done_at or cam.registered_at) > stall_after:
                health = "stalled"      # frames fine but nothing analysed (worker problem)
            else:
                health = "ok"
            out[cam.camera_id] = {
                "effective_fps": round(effective, 2),
                "budget_fps": round(cam.budget, 2),
                "target_fps": cam.target_fps,
                "health": health,
                "lag_ms": None if cam.last_lag_s is None else int(cam.last_lag_s * 1000),
                "last_analysed_at": cam.last_done_at,
            }
        return out

    def latency_ms(self) -> dict[str, float | None]:
        if not self.durations:
            return {"ms_p50": None, "ms_p95": None}
        ordered = sorted(self.durations)
        pick = lambda q: round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)] * 1000, 1)  # noqa: E731
        return {"ms_p50": pick(0.5), "ms_p95": pick(0.95)}

    def requested_fps(self) -> float:
        return sum(c.target_fps for c in self._schedulable())

    def allocated_fps(self) -> float:
        return sum(c.budget for c in self._schedulable())
