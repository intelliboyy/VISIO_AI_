"""Analytics engine: the single inference worker loop (CPU box: batch = 1).

loop: scheduler.pick(latest frames) → take frame → algorithm.infer (worker thread, keeps the
API responsive) → algorithm.process (per-camera state) → scheduler.complete(cost).
Per-frame outputs are kept in memory only (latest per camera) — never in React, never in a DB.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from .algorithms import AlgoOutput, Algorithm
from .ingest import IngestManager
from .scheduler import Scheduler

log = logging.getLogger("analytics.engine")


@dataclass
class CameraTask:
    camera_id: str
    session_id: str
    algorithm: Algorithm
    config: dict[str, Any]
    state: Any
    frames_analysed: int = 0
    errors: int = 0
    last_error: str | None = None
    last_output: AlgoOutput | None = None
    last_output_at: float | None = None       # time.time()
    events: int = 0


@dataclass
class AnalyticsEngine:
    scheduler: Scheduler = field(default_factory=Scheduler)
    ingest: IngestManager = field(default_factory=IngestManager)
    tasks: dict[str, CameraTask] = field(default_factory=dict)
    on_output: Callable[[CameraTask, AlgoOutput, dict[str, Any]], None] | None = None
    _loop_task: asyncio.Task[None] | None = None
    _wake: asyncio.Event = field(default_factory=asyncio.Event)
    _busy: deque[tuple[float, float]] = field(default_factory=deque)   # (end time, cost) over the last 10 s

    def start(self) -> None:
        self._loop_task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except (asyncio.CancelledError, Exception):
                pass
        for task in list(self.tasks.values()):
            task.algorithm.teardown(task.state)
        self.tasks.clear()
        await self.ingest.close()

    def wake(self) -> None:
        self._wake.set()

    # ---------------- membership ----------------
    def attach(self, task: CameraTask, priority: int, target_fps: float, displayed: bool) -> None:
        self.tasks[task.camera_id] = task
        self.scheduler.register(task.camera_id, time.monotonic(), priority, target_fps, displayed)
        self.wake()

    async def detach(self, camera_id: str) -> None:
        task = self.tasks.pop(camera_id, None)
        self.scheduler.unregister(camera_id)
        if task:
            task.algorithm.teardown(task.state)
        await self.ingest.release(camera_id)

    # ---------------- worker loop ----------------
    async def _run(self) -> None:
        while True:
            now = time.monotonic()
            choice = self.scheduler.pick(now, self.ingest.frames())
            if choice is None:
                self._wake.clear()
                timeout = min(0.2, max(0.002, self.scheduler.next_due_in(now)))
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout)
                except asyncio.TimeoutError:
                    pass
                continue
            camera_id, meta = choice
            task = self.tasks.get(camera_id)
            pipe = self.ingest.pipelines.get(camera_id)
            if task is None or pipe is None:
                continue
            frame = pipe.take()
            if frame is None:
                continue
            started = time.perf_counter()
            try:
                detections = await asyncio.to_thread(task.algorithm.infer_with_state, frame, task.config, task.state)
                wall_ts = time.time() - (time.monotonic() - meta.ts)       # capture time of this frame (wall clock)
                output = task.algorithm.process(task.state, {"seq": meta.seq, "ts": meta.ts, "wall_ts": wall_ts, "session_id": task.session_id,
                                                             "frame_size": [frame.shape[1], frame.shape[0]]}, detections)
            except Exception as exc:   # one camera's failure never stops the worker
                task.errors += 1
                task.last_error = f"{type(exc).__name__}: {exc}"[:200]
                log.exception("analysis failed for %s", camera_id)
                output = None
            cost = time.perf_counter() - started
            end = time.monotonic()
            self._busy.append((end, cost))
            while self._busy and end - self._busy[0][0] > 10.0:
                self._busy.popleft()
            self.scheduler.complete(camera_id, time.monotonic(), meta, cost)
            if output is not None and camera_id in self.tasks:
                task.frames_analysed += 1
                task.last_output, task.last_output_at = output, time.time()
                task.events += sum(1 for e in output.candidate_events if e.get("kind", "created") == "created")
                if self.on_output:
                    self.on_output(task, output, {"seq": meta.seq, "frame_wall_ts": time.time() - (time.monotonic() - meta.ts),
                                                  "frame_size": {"w": int(frame.shape[1]), "h": int(frame.shape[0])}, "cost_s": cost,
                                                  "frame": frame})   # used only for event snapshots

    def utilisation_pct(self) -> float:
        """Share of the last 10 s the inference worker was busy."""
        now = time.monotonic()
        busy = sum(cost for end, cost in self._busy if now - end <= 10.0)
        return round(min(100.0, 10.0 * busy), 1)
