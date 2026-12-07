"""Synthetic "leave the seat" clip for end-to-end tests of people-away on the REAL pipeline (no human needed).

usage: python3 tools/make_office_clip.py media/vtest.avi --person-source media/Test-video-Vacant-Seat-30fps.mp4 \
           --out media/office_sim.mp4 --present 90 --absent 90
* background = per-pixel temporal median of the source clip (moving people vanish → an empty scene);
* the person = a real SEATED person (box height/width ≤ --max-aspect, highest confidence) cut out of --person-source
  (default: the source), scaled to --person-height of the frame, pasted at a fixed "desk" position, present for
  `--present` s, then absent for `--absent` s (one cycle; the file camera loops it). Real detector → tracker → plugin then run on it exactly as on a live camera.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.inference.yolox import YoloxDetector  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("--out", default="media/office_sim.mp4")
    ap.add_argument("--present", type=float, default=90.0)
    ap.add_argument("--absent", type=float, default=90.0)
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--person-source", default=None, help="video to cut the seated person from (default: source)")
    ap.add_argument("--max-aspect", type=float, default=1.6, help="seated: box height/width in pixels at most this")
    ap.add_argument("--person-height", type=float, default=0.22, help="pasted person height as a fraction of the frame")
    ap.add_argument("--walk-in", type=float, default=0.0, help="seconds the person takes to move in from the left to the desk")
    args = ap.parse_args()
    cap = cv2.VideoCapture(args.source)
    frames = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
    if not frames:
        raise SystemExit(f"cannot read {args.source}")
    background = np.median(np.stack(frames[::4]), axis=0).astype(np.uint8)
    h, w = background.shape[:2]
    det = YoloxDetector(model="yolox_nano", threads=2)
    src = cv2.VideoCapture(args.person_source) if args.person_source else None
    pframes = frames
    if src is not None:
        pframes = []
        while True:
            ok, f = src.read()
            if not ok:
                break
            pframes.append(f)
    best = None                                            # (conf, frame index, pixel box)
    for k in range(0, len(pframes), 15):
        ph, pw = pframes[k].shape[:2]
        for d in det.detect(pframes[k], class_ids={0}, score_thr=0.5):
            x1, y1, x2, y2 = d["bbox"]
            aspect = (y2 - y1) * ph / max((x2 - x1) * pw, 1e-6)
            if aspect <= args.max_aspect and (best is None or d["conf"] > best[0]):
                best = (d["conf"], k, [int(x1 * pw), int(y1 * ph), int(x2 * pw), int(y2 * ph)])
    if best is None:
        raise SystemExit("no seated person (box height/width ≤ --max-aspect) found")
    conf, k, (x1, y1, x2, y2) = best
    crop = pframes[k][max(0, y1):y2, max(0, x1):x2]
    scale = args.person_height * h / crop.shape[0]
    crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    ch, cw = crop.shape[:2]
    px, py = int(0.40 * w), int(0.82 * h) - ch
    print(f"person cut from frame {k} (conf {conf:.2f}), pasted {cw}×{ch} px at ({px}, {py})")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(out), cv2.VideoWriter_fourcc(*"mp4v"), args.fps, (w, h))
    rng = np.random.default_rng(0)
    for i in range(int((args.present + args.absent) * args.fps)):
        frame = background.copy()
        if i < args.present * args.fps:
            t = i / args.fps
            x = px if t >= args.walk_in else int(0.05 * w + (px - 0.05 * w) * t / args.walk_in)
            frame[py:py + ch, x:x + cw] = crop
        noise = rng.normal(0, 2.0, frame.shape)          # sensor noise so frames are not bit-identical
        writer.write(np.clip(frame.astype(np.float32) + noise, 0, 255).astype(np.uint8))
    writer.release()
    print(f"wrote {out} ({args.present:.0f} s present, {args.absent:.0f} s absent, {w}×{h} @ {args.fps:g} fps)")


if __name__ == "__main__":
    main()
