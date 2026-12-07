"""Run phone_usage / inactivity on clips with the REAL detectors (offline, video time drives every clock).

usage: python3 tools/eval_people_algos.py phone_usage media/Mobile-Phone-usage-test-25fps.mp4 [--fps 2] [--max-s 60] [--cfg '{"...": ...}']
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app.analytics.algorithms_phone as phone_mod  # noqa: E402
from app.analytics.algorithms import REGISTRY  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("algorithm")
    ap.add_argument("clips", nargs="+")
    ap.add_argument("--fps", type=float, default=None)
    ap.add_argument("--max-s", type=float, default=120.0)
    ap.add_argument("--loops", type=int, default=1, help="play the clip this many times (file cameras loop)")
    ap.add_argument("--cfg", default="{}")
    args = ap.parse_args()
    algo = REGISTRY[args.algorithm]
    cfg = {**algo.defaults(), **json.loads(args.cfg)}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    fps = args.fps or algo.typical_fps
    for clip in args.clips:
        state = algo.create_state("EVAL", cfg)
        video_t = [0.0]
        phone_mod.time.monotonic = lambda: video_t[0]          # stage-2 rate limit follows video time  # type: ignore[attr-defined]
        events, t_off = [], 0.0
        for _ in range(args.loops):
            cap = cv2.VideoCapture(clip)
            src = cap.get(cv2.CAP_PROP_FPS) or 25
            step = max(1, round(src / fps))
            k = 0
            while True:
                if not cap.grab():
                    break
                t = t_off + k / src
                if t > args.max_s:
                    break
                if k % step == 0:
                    ok, f = cap.retrieve()
                    h, w = f.shape[:2]
                    f = cv2.resize(f, (640, round(h * 640 / w / 2) * 2))
                    video_t[0] = t
                    dets = algo.infer_with_state(f, cfg, state)
                    out = algo.process(state, {"wall_ts": 1e6 + t, "frame_size": [f.shape[1], f.shape[0]]}, dets)
                    events += [(c["kind"], c.get("type", ""), round(t, 1)) for c in out.candidate_events]
                k += 1
            t_off += k / src
        print(f"{Path(clip).stem:34} {args.algorithm}: {events if events else 'no events'}")


if __name__ == "__main__":
    main()
