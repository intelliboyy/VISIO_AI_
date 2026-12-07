"""Evaluate the built-in fire/smoke detector on clips at a given analysis rate (frames per second of video time).

usage: python3 tools/eval_fire_smoke.py --fps 2 media/fire-test-25fps.mp4 media/vtest.avi ... [--model models/fire_smoke.onnx]
Prints, per clip, the share of analysed frames with a fire / smoke detection and their times; writes contact sheets of
the detections to data/eval/fire_smoke/<clip>.jpg for visual review (ground truth is checked by eye on those).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

import os  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if "--model" in sys.argv:                                   # must be set before the model module is imported
    os.environ["VMS_FIRE_SMOKE_MODEL"] = sys.argv[sys.argv.index("--model") + 1]
from app.analytics.algorithms_fire_smoke import FireSmokeAlgorithm  # noqa: E402
from app.inference.fire_smoke_classic import ClassicFireSmoke  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("clips", nargs="+")
    ap.add_argument("--fps", type=float, default=2.0)
    ap.add_argument("--width", type=int, default=640, help="ingest width (the live pipeline analyses 640-px frames)")
    ap.add_argument("--out", default="data/eval/fire_smoke")
    ap.add_argument("--model", default=None, help="trained ONNX model instead of the built-in detector")
    args = ap.parse_args()
    Path(args.out).mkdir(parents=True, exist_ok=True)
    for clip in args.clips:
        cap = cv2.VideoCapture(clip)
        src_fps = cap.get(cv2.CAP_PROP_FPS) or 25
        step = max(1, round(src_fps / args.fps))
        if args.model:
            from app.inference.fire_smoke_model import get_fire_smoke_detector
            model = get_fire_smoke_detector()
            det = type("M", (), {"detect": staticmethod(lambda f: model.detect(f, score_thr=0.1))})()
        else:
            det = ClassicFireSmoke()
        algo = FireSmokeAlgorithm()
        state = algo.create_state("EVAL", algo.defaults())
        alerts = []
        k, n, hits, cells = 0, 0, {"fire": [], "smoke": []}, []
        while True:
            ok = cap.grab()
            if not ok:
                break
            if k % step == 0:
                ok, frame = cap.retrieve()
                if not ok:
                    break
                h, w = frame.shape[:2]
                frame = cv2.resize(frame, (args.width, round(h * args.width / w)))
                dets = det.detect(frame)
                n += 1
                t = k / src_fps
                out = algo.process(state, {"wall_ts": 1e6 + t, "frame_size": [frame.shape[1], frame.shape[0]]}, dets)
                alerts += [(c["class"], round(t, 1)) for c in out.candidate_events if c["kind"] == "created"]
                for kind in ("fire", "smoke"):
                    if any(d["class"] == kind for d in dets):
                        hits[kind].append(round(t, 1))
                if dets and len(cells) < 12:
                    img = frame.copy()
                    H, W = img.shape[:2]
                    for d in dets:
                        x1, y1, x2, y2 = d["bbox"]
                        c = (0, 0, 255) if d["class"] == "fire" else (255, 255, 0)
                        cv2.rectangle(img, (int(x1 * W), int(y1 * H)), (int(x2 * W), int(y2 * H)), c, 2)
                        cv2.putText(img, f"{d['class']} {d['conf']:.2f}", (int(x1 * W), max(12, int(y1 * H) - 4)), 0, 0.45, c, 1)
                    cv2.putText(img, f"t={t:.1f}s", (6, 18), 0, 0.5, (255, 255, 255), 2)
                    cells.append(cv2.resize(img, (320, round(320 * H / W))))
            k += 1
        name = Path(clip).stem
        print(f"{name:36} frames {n:4}  fire {len(hits['fire']):3} ({100 * len(hits['fire']) / max(n, 1):3.0f}%) at {hits['fire'][:14]}"
              f"\n{'':36}              smoke {len(hits['smoke']):3} ({100 * len(hits['smoke']) / max(n, 1):3.0f}%) at {hits['smoke'][:14]}"
              f"\n{'':36}              ALERTS (after persistence): {alerts}")
        if cells:
            hmax = max(c.shape[0] for c in cells)
            cells = [np.pad(c, ((0, hmax - c.shape[0]), (0, 0), (0, 0))) for c in cells]
            while len(cells) % 4:
                cells.append(np.zeros_like(cells[0]))
            cv2.imwrite(f"{args.out}/{name}.jpg", np.vstack([np.hstack(cells[i:i + 4]) for i in range(0, len(cells), 4)]))


if __name__ == "__main__":
    main()
