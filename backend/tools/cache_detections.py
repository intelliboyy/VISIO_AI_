"""Cache detector output for every frame of a clip, so tracking/counting regressions can be replayed in seconds.

usage: python3 tools/cache_detections.py media/vtest.avi --model yolox_nano --out data/eval/dets_nano_10fps.json
Frames are resized exactly like the live ingest (640 px wide); detections are person-only at score ≥ 0.1 (ByteTrack's
low-score stage needs the weak boxes). Used by tests/test_counting_real.py (skipped when the cache is absent).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.inference.yolox import YoloxDetector  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--model", default="yolox_nano")
    ap.add_argument("--out", default="data/eval/dets_nano_10fps.json")
    args = ap.parse_args()
    detector = YoloxDetector(model=args.model, threads=2)
    detector.warmup()
    cap = cv2.VideoCapture(args.video)
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        frames.append(detector.detect(cv2.resize(frame, (640, round(h * 640 / w / 2) * 2)), class_ids={0}, score_thr=0.1))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(frames))
    print(f"{len(frames)} frames → {args.out}")


if __name__ == "__main__":
    main()
