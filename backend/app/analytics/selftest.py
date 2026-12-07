"""Startup self-test: every analytics algorithm loads its models and runs once on the reference frame.

Runs right after the detector choice (autoselect.py), on the chosen device, so that
* every model an algorithm needs is loaded and warm before the first analysis (no cold start, no "model missing" later);
* a broken model / provider shows up on the System page instead of in a running analysis.
Same calls as the engine: infer_with_state() → preload() → process() with the algorithm's default config.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np

SKIP = {"noop"}                      # simulated cost only, no model


def run_self_test(frame: np.ndarray) -> list[dict[str, Any]]:
    from ..inference.yolox import selection
    from .algorithms import REGISTRY
    chosen, device = selection()
    out: list[dict[str, Any]] = []
    h, w = frame.shape[:2]
    for algo in REGISTRY.values():
        if algo.id in SKIP or not algo.available:
            continue
        t0 = time.perf_counter()
        try:
            cfg = algo.defaults()
            state = algo.create_state("SELF-TEST", cfg)
            dets = algo.infer_with_state(frame, cfg, state)
            models = ([chosen] if "yolox" in algo.required_models else []) + [m for m in algo.preload(cfg) if m != chosen]
            algo.process(state, {"seq": 0, "ts": time.monotonic(), "wall_ts": time.time(), "session_id": None, "frame_size": [w, h]}, dets)
            algo.teardown(state)
            out.append({"algorithm": algo.id, "name": algo.name, "ok": True, "models": models, "device": device.label,
                        "detections": len(dets), "ms": round((time.perf_counter() - t0) * 1000, 1)})
        except Exception as exc:  # noqa: BLE001 — reported per algorithm, never stops the others
            out.append({"algorithm": algo.id, "name": algo.name, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300],
                        "device": device.label, "ms": round((time.perf_counter() - t0) * 1000, 1)})
    return out
