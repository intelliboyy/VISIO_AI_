"""Offline evaluation of detector → ByteTrack → line counting on a video file, against SLIT-SCAN ground truth.

usage: python3 tools/count_clip.py media/vtest.avi --fps 5 --model yolox_nano --out data/eval/count

Slit-scan: the pixel column under a vertical counting line, taken from EVERY source frame and stacked left→right in time.
Anything that crosses the line leaves one figure in that image, independently of the detector. The tool marks every
counted crossing on it (green = IN, red = OUT, at the crossing time and foot height), so a reviewer checks: each crossing
figure whose foot lies within the line segment has exactly one mark; nothing else has one.
Writes: slit_<n>.png (20 s per strip), crossings.json, crops/<k>.jpg (frame at each counted crossing), stats.json.
The same plugin code runs live (app/analytics/algorithms_counting.py).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.analytics.algorithms_counting import LineCountingAlgorithm  # noqa: E402
from app.events import annotate  # noqa: E402
from app.inference.yolox import YoloxDetector  # noqa: E402

# vtest.avi (PETS2009 view): vertical line across the main walkway, left of the lamp post (checked on the frame)
DEMO_LINE = {"line_id": "WALK", "name": "Walkway", "p1": [0.45, 0.27], "p2": [0.45, 0.80], "in_direction": "left_to_right",
             "classes": ["person"]}
SLIT_TOP, SLIT_BOTTOM = 0.15, 0.85       # rows of the slit-scan (fraction of frame height)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--fps", type=float, default=5.0)
    ap.add_argument("--model", default="yolox_nano")
    ap.add_argument("--out", default="data/eval/count")
    args = ap.parse_args()
    out_dir = Path(args.out)
    (out_dir / "crops").mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(args.video)
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 10.0
    step = max(1, round(src_fps / args.fps))
    detector = YoloxDetector(model=args.model, threads=2)
    detector.warmup()
    algo = LineCountingAlgorithm()
    cfg = {"version": 1, "lines": [DEMO_LINE]}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("VTEST", cfg)
    slit, crossings, times = [], [], []
    k = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        slit.append(frame[int(SLIT_TOP * h):int(SLIT_BOTTOM * h), int(DEMO_LINE["p1"][0] * w)].copy())
        if k % step == 0:
            t = k / src_fps
            small = cv2.resize(frame, (640, round(h * 640 / w / 2) * 2))          # = live ingest size
            t0 = time.perf_counter()
            dets = detector.detect(small, class_ids={0}, score_thr=0.1)
            out = algo.process(state, {"wall_ts": t}, dets)
            times.append((time.perf_counter() - t0) * 1000)
            boxes = {o["track_id"]: o["bbox"] for o in out.tracked_objects}
            for rec in out.metrics["crossings"]:
                if not rec["total"]:
                    continue
                bbox = boxes.get(rec["track_id"])
                c = {**rec, "t": round(t, 2), "t_cross": round(rec["ts"], 2), "bbox": [round(v, 3) for v in bbox] if bbox else None}
                crossings.append(c)
                if bbox:
                    snap = annotate(small, {"camera_id": "vtest.avi", "ts": 0, "bbox": bbox, "severity": "info",
                                            "label": f"#{rec['track_id']} {rec['direction'].upper()} t={t:.1f}", "line": DEMO_LINE})
                    cv2.imwrite(str(out_dir / "crops" / f"{len(crossings):02d}.jpg"), snap)
        k += 1
    # slit-scan with marks
    img = np.stack(slit, axis=1)                                                    # H x T x 3
    rows = img.shape[0]
    for c in crossings:
        foot_y = c["bbox"][3] if c["bbox"] else 0.5
        r = int((foot_y - SLIT_TOP) / (SLIT_BOTTOM - SLIT_TOP) * rows)
        col = int(round(c["t_cross"] * src_fps))
        color = (0, 200, 0) if c["direction"] == "in" else (0, 0, 255)
        cv2.circle(img, (col, max(0, min(rows - 1, r))), 3, color, -1)
    for a in range(0, img.shape[1], 200):
        part = cv2.resize(img[:, a:a + 200], (img[:, a:a + 200].shape[1] * 3, rows), interpolation=cv2.INTER_NEAREST)
        for y in (DEMO_LINE["p1"][1], DEMO_LINE["p2"][1]):                          # segment ends
            r = int((y - SLIT_TOP) / (SLIT_BOTTOM - SLIT_TOP) * rows)
            cv2.line(part, (0, r), (part.shape[1], r), (255, 255, 0), 1)
        bar = np.full((18, part.shape[1], 3), 255, np.uint8)
        for j in range(0, 200, 10):
            cv2.putText(bar, f"{(a + j) / src_fps:.0f}", (j * 3, 13), 0, 0.35, (0, 0, 0), 1)
        cv2.imwrite(str(out_dir / f"slit_{a // 200}.png"), np.vstack([part, bar]))
    stats = {"video": args.video, "model": args.model, "analysis_fps": args.fps, "line": DEMO_LINE,
             "in": state.counts["WALK"]["in"], "out": state.counts["WALK"]["out"],
             "ms_per_frame_p50": round(statistics.median(times), 1), "crossings": crossings}
    (out_dir / "stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps({k2: v for k2, v in stats.items() if k2 != "crossings"}))
    for c in crossings:
        print(f"  t={c['t_cross']:5.1f}  #{c['track_id']:<3} {c['direction']:3}  foot=({(c['bbox'][0] + c['bbox'][2]) / 2:.2f},{c['bbox'][3]:.2f})")


if __name__ == "__main__":
    main()
