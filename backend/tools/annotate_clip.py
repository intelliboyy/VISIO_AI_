"""Offline evaluation of detector → ByteTrack → intrusion on a video file (same code as the live pipeline).

usage: python3 tools/annotate_clip.py media/vtest.avi --fps 5 --model yolox_nano --out /tmp/out
Writes: annotated.mp4, contact.jpg (6 frames), events/*.jpg (annotated event snapshots), stats.json.
No ground truth is used: results are for visual review (scripted scenarios prove the rules exactly).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.analytics.algorithms_intrusion import IntrusionAlgorithm  # noqa: E402
from app.events import annotate  # noqa: E402
from app.inference.yolox import YoloxDetector  # noqa: E402

# Zones for the PETS2009 S2.L1 view in vtest.avi (normalised to the full frame).
DEMO_ZONES = [
    {"zone_id": "ZONE-A", "name": "Right walkway", "polygon": [[0.60, 0.40], [0.99, 0.33], [0.99, 0.86], [0.70, 0.74]],
     "target_classes": ["person"], "dwell_time_s": 5, "realert_cooldown_s": 30, "severity": "high"},
    # cordoned asphalt between the kerb and the red/white tape with cones (checked visually against the frame)
    {"zone_id": "ZONE-B", "name": "Taped-off area", "polygon": [[0.0, 0.265], [0.33, 0.29], [0.47, 0.27], [0.62, 0.22], [0.77, 0.205],
                                                                [0.78, 0.215], [0.58, 0.325], [0.39, 0.345], [0.22, 0.35], [0.0, 0.30]],
     "target_classes": ["person"], "dwell_time_s": 2, "realert_cooldown_s": 30, "severity": "critical"},
]
STATE_BGR = {"idle": (120, 200, 90), "occupied": (40, 200, 240), "violation": (60, 60, 240), "inactive": (150, 150, 150)}


def palette(i: int) -> tuple[int, int, int]:
    hue = (i * 47) % 180
    c = cv2.cvtColor(np.uint8([[[hue, 200, 255]]]), cv2.COLOR_HSV2BGR)[0, 0]
    return int(c[0]), int(c[1]), int(c[2])


def draw(frame: np.ndarray, cfg: dict, out, trails: dict, t: float, events_so_far: int) -> np.ndarray:
    img = frame.copy()
    h, w = img.shape[:2]
    px = lambda poly: np.array([[int(x * w), int(y * h)] for x, y in poly], np.int32)  # noqa: E731
    states = {z["zone_id"]: z["state"] for z in out.overlay.get("zones", [])}
    layer = img.copy()
    for z in cfg["zones"]:
        cv2.fillPoly(layer, [px(z["polygon"])], STATE_BGR[states.get(z["zone_id"], "idle")])
    img = cv2.addWeighted(layer, 0.2, img, 0.8, 0)
    for z in cfg["zones"]:
        color = STATE_BGR[states.get(z["zone_id"], "idle")]
        cv2.polylines(img, [px(z["polygon"])], True, color, 2, cv2.LINE_AA)
        x0, y0 = px(z["polygon"])[0]
        cv2.putText(img, f"{z['name']}: {states.get(z['zone_id'], 'idle')}", (x0 + 4, y0 + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
    for o in out.tracked_objects:
        tid = o["track_id"]
        color = palette(tid)
        x1, y1, x2, y2 = [int(v * s) for v, s in zip(o["bbox"], (w, h, w, h))]
        trails[tid].append(((x1 + x2) // 2, y2))
        pts = trails[tid][-25:]
        for a, b in zip(pts, pts[1:]):
            cv2.line(img, a, b, color, 2, cv2.LINE_AA)
        st = o["state"]
        thick = 3 if st["violation"] else 2
        cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255) if st["violation"] else color, thick, cv2.LINE_AA)
        label = f"#{tid}" + (f" {st['dwell_s']:.0f}s" if st["zone_id"] else "")
        cv2.putText(img, label, (x1, max(12, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 255) if st["violation"] else color, 2, cv2.LINE_AA)
    cv2.rectangle(img, (0, 0), (300, 22), (0, 0, 0), -1)
    cv2.putText(img, f"t={t:5.1f}s  tracks={len(out.tracked_objects)}  events={events_so_far}", (6, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
    return img


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--fps", type=float, default=5.0, help="analysis rate (frames analysed per second)")
    ap.add_argument("--model", default="yolox_nano")
    ap.add_argument("--out", default="annotate_out")
    args = ap.parse_args()
    out_dir = Path(args.out)
    (out_dir / "events").mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(args.video)
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 10.0
    step = max(1, round(src_fps / args.fps))
    detector = YoloxDetector(model=args.model, threads=2)
    detector.warmup()
    algo = IntrusionAlgorithm()
    cfg = {"version": 1, "zones": DEMO_ZONES, "min_confidence": 0.4, "track_lost_grace_s": 2.0}
    assert algo.validate_config(cfg) == [], algo.validate_config(cfg)
    state = algo.create_state("VTEST", cfg)
    writer = None
    trails: dict[int, list] = defaultdict(list)
    track_span: dict[int, list[float]] = {}
    events, times, dets_per_frame, tracks_per_frame, contact = [], [], [], [], []
    k = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if k % step:
            k += 1
            continue
        t = k / src_fps
        small = cv2.resize(frame, (640, round(frame.shape[0] * 640 / frame.shape[1] / 2) * 2))   # = ingest size
        t0 = time.perf_counter()
        dets = detector.detect(small, class_ids={0}, score_thr=0.1)
        out = algo.process(state, {"wall_ts": t}, dets)
        times.append((time.perf_counter() - t0) * 1000)
        dets_per_frame.append(sum(d["conf"] >= 0.4 for d in dets))
        tracks_per_frame.append(len(out.tracked_objects))
        for o in out.tracked_objects:
            track_span.setdefault(o["track_id"], [t, t])[1] = t
        for e in out.candidate_events:
            e = {**e, "t": round(t, 1)}
            events.append({k2: v for k2, v in e.items() if k2 not in ("polygon", "exclusions")})
            if e["kind"] == "created":
                cv2.imwrite(str(out_dir / "events" / f"{len([x for x in events if x['kind'] == 'created']):02d}_{e['zone_id']}_t{e['t']:.0f}.jpg"),
                            annotate(small, {**e, "camera_id": "vtest.avi"}))
        img = draw(small, cfg, out, trails, t, len([x for x in events if x["kind"] == "created"]))
        if writer is None:
            writer = cv2.VideoWriter(str(out_dir / "annotated.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), args.fps, (img.shape[1], img.shape[0]))
        writer.write(img)
        if any(abs(t - c) < 1e-6 for c in (10, 25, 40, 50, 60, 70)):
            contact.append(img)
        k += 1
    if writer:
        writer.release()
    if contact:
        rows = [np.hstack(contact[i:i + 3]) for i in range(0, len(contact) - len(contact) % 3, 3)]
        cv2.imwrite(str(out_dir / "contact.jpg"), np.vstack(rows))
    lengths = [b - a for a, b in track_span.values()]
    stats = {
        "video": args.video, "model": args.model, "analysis_fps": args.fps, "frames_analysed": len(times),
        "ms_per_frame_p50": round(statistics.median(times), 1), "ms_per_frame_p95": round(sorted(times)[int(0.95 * len(times))], 1),
        "detections_per_frame_mean": round(statistics.mean(dets_per_frame), 2), "tracked_per_frame_mean": round(statistics.mean(tracks_per_frame), 2),
        "unique_tracks": len(track_span), "track_length_s_median": round(statistics.median(lengths), 1),
        "short_tracks_lt_2s": sum(1 for x in lengths if x < 2), "events_created": [e for e in events if e["kind"] == "created"],
        "events_ended": [e for e in events if e["kind"] == "ended"],
    }
    (out_dir / "stats.json").write_text(json.dumps(stats, indent=1, default=str))
    print(json.dumps({k2: v for k2, v in stats.items() if not k2.startswith("events")}, indent=1))
    for e in stats["events_created"]:
        print(f"  EVENT t={e['t']:5.1f}s {e['zone_id']} track #{e['track_id']} dwell {e['dwell_s']}s conf {e['confidence']}")
    print(f"  ended updates: {[(e['t'], e['zone_id'], e['track_id'], e['dwell_s']) for e in stats['events_ended']]}")


if __name__ == "__main__":
    main()
