"""Evaluate the `ppe_safety` plugin on clips against labelled violations.

usage: python3 tools/eval_ppe.py --model models/ppe.onnx --fps 2 --labels labels.json clip1.mp4 clip2.mp4 ...
       (or set VMS_PPE_MODEL; the model needs its <model>.classes.json next to it)

labels.json: {"clip1.mp4": {"negative": false, "violations": [{"from_s": 10, "to_s": 25, "items": ["vest"]}]},
              "clip2.mp4": {"negative": true, "violations": []}}      (keys: clip file name or stem)
`negative` clips are known to be compliant (or free of the relevant people): every event on them is a false alert.

Per item it reports event precision (predicted episodes overlapping a labelled violation of that item) and recall
(labelled violations overlapped by a predicted episode of that item), and false alerts per hour on negative clips.
Contact sheets of the flagged moments go to data/eval/ppe/<clip>.jpg for visual review. Exit code 2 (and a message)
when no PPE model is available.

`--demo-clip DIR` writes a synthetic clip pair + labels.json for a smoke test of the tool itself and exits;
use it with VMS_PPE_MODEL=synthetic and `--persons synthetic` (green blobs are the "people"). Demo only: it proves the
plumbing (crop → items → compliance → events → scoring), not any model's accuracy.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if "--model" in sys.argv:                                  # must be set before the model module is used
    os.environ["VMS_PPE_MODEL"] = sys.argv[sys.argv.index("--model") + 1]

Interval = tuple[str, float, float]                         # (item, from_s, to_s)


# ------------------------------------------------------------------ scoring (pure, unit-tested)
def overlaps(a: Interval, b: Interval) -> bool:
    return a[0] == b[0] and a[1] <= b[2] and b[1] <= a[2]


def score(pred: list[Interval], truth: list[Interval]) -> dict[str, dict[str, Any]]:
    """Per item: predicted episodes (tp/fp) and labelled violations (hit/miss) → precision, recall (None when undefined)."""
    out: dict[str, dict[str, Any]] = {}
    for item in sorted({i[0] for i in pred} | {i[0] for i in truth}):
        p, t = [i for i in pred if i[0] == item], [i for i in truth if i[0] == item]
        tp = sum(1 for x in p if any(overlaps(x, y) for y in t))
        hit = sum(1 for y in t if any(overlaps(x, y) for x in p))
        out[item] = {"predicted": len(p), "tp": tp, "fp": len(p) - tp, "labelled": len(t), "found": hit, "missed": len(t) - hit,
                     "precision": round(tp / len(p), 3) if p else None, "recall": round(hit / len(t), 3) if t else None}
    return out


def merge_scores(parts: list[dict[str, dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    total: dict[str, dict[str, Any]] = {}
    for part in parts:
        for item, s in part.items():
            t = total.setdefault(item, {"predicted": 0, "tp": 0, "fp": 0, "labelled": 0, "found": 0, "missed": 0})
            for k in t:
                t[k] += s[k]
    for t in total.values():
        t["precision"] = round(t["tp"] / t["predicted"], 3) if t["predicted"] else None
        t["recall"] = round(t["found"] / t["labelled"], 3) if t["labelled"] else None
    return total


def false_alerts_per_hour(negative_events: int, negative_seconds: float) -> float | None:
    return round(negative_events / (negative_seconds / 3600.0), 2) if negative_seconds > 0 else None


def episodes(events: list[dict[str, Any]], end_s: float) -> list[Interval]:
    """Candidate events of one clip → per-item (item, from_s, to_s). An item counts from the event that reported it (created, or
    updated when it went missing later) until the last moment the episode was violating (`ended_at`; the clip end if still open). Times are video seconds."""
    open_: dict[str, dict[str, float]] = {}
    out: list[Interval] = []
    for e in events:
        extra, key = e.get("extra") or {}, e.get("key")
        if e["kind"] in ("created", "updated") and extra.get("rule") == "ppe":
            cur = open_.setdefault(key, {})
            for item in extra.get("missing_items", []):
                cur.setdefault(item, float(e["ts"]))
        elif e["kind"] == "ended" and key in open_:
            out += [(item, t0, float(e.get("ended_at", e["ts"]))) for item, t0 in open_.pop(key).items()]
    for cur in open_.values():
        out += [(item, t0, end_s) for item, t0 in cur.items()]
    return out


def truth_intervals(entry: dict[str, Any]) -> list[Interval]:
    return [(item, float(v["from_s"]), float(v["to_s"])) for v in entry.get("violations", []) for item in v.get("items", [])]


# ------------------------------------------------------------------ demo clips (synthetic, tool plumbing only)
PERSON_BGR = (0, 255, 0)


def synthetic_persons(frame: np.ndarray) -> list[dict[str, Any]]:
    """Pure-green blobs are the people (demo only; used with --persons synthetic)."""
    h, w = frame.shape[:2]
    mask = cv2.inRange(frame, np.array([0, 243, 0], np.uint8), np.array([12, 255, 12], np.uint8))      # tolerance for video compression
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in contours:
        x, y, bw, bh = cv2.boundingRect(c)
        if bw * bh >= 400:
            out.append({"class": "person", "conf": 0.9, "bbox": [x / w, y / h, (x + bw) / w, (y + bh) / h]})
    return out


def write_demo(dir_: Path) -> tuple[list[Path], Path]:
    dir_.mkdir(parents=True, exist_ok=True)
    fps, size = 10, (640, 360)

    def scene(t: float, vest_off: tuple[float, float] | None) -> np.ndarray:
        img = np.full((size[1], size[0], 3), 70, np.uint8)
        cv2.rectangle(img, (300, 40), (360, 300), PERSON_BGR, -1)                        # person 60×260 px
        cv2.rectangle(img, (310, 46), (350, 70), (0, 255, 255), -1)                      # hardhat on the head
        if not (vest_off and vest_off[0] <= t < vest_off[1]):
            cv2.rectangle(img, (306, 100), (354, 180), (0, 128, 255), -1)                # safety vest on the chest
        return img
    clips = []
    for name, secs, off in (("demo_violation.mp4", 40, (10.0, 25.0)), ("demo_negative.mp4", 30, None)):
        path = dir_ / name
        vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
        for k in range(secs * fps):
            vw.write(scene(k / fps, off))
        vw.release()
        clips.append(path)
    labels = {"demo_violation.mp4": {"negative": False, "violations": [{"from_s": 10, "to_s": 25, "items": ["vest"]}]},
              "demo_negative.mp4": {"negative": True, "violations": []}}
    lp = dir_ / "labels.json"
    lp.write_text(json.dumps(labels, indent=1))
    return clips, lp


# ------------------------------------------------------------------ run
def run_clip(clip: Path, fps: float, width: int, cfg_over: dict[str, Any], persons_synthetic: bool, sheet: Path | None) -> tuple[list[dict[str, Any]], float]:
    from app.analytics.algorithms_ppe import ITEM_TITLES, PpeSafetyAlgorithm
    algo = PpeSafetyAlgorithm()
    cfg = {**algo.defaults(), **cfg_over}
    problems = algo.validate_config(cfg)
    if problems:
        raise SystemExit(f"invalid config: {[(p.path, p.message) for p in problems]}")
    state = algo.create_state("EVAL", cfg)
    cap = cv2.VideoCapture(str(clip))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 25
    step = max(1, round(src_fps / fps))
    events: list[dict[str, Any]] = []
    cells: list[np.ndarray] = []
    k, last_t = 0, 0.0
    while cap.grab():
        if k % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            h, w = frame.shape[:2]
            frame = cv2.resize(frame, (width, round(h * width / w)))
            t = k / src_fps
            last_t = t
            state.last_check.clear()                                   # offline: every analysed frame checks everyone
            dets = algo.infer_with_state(frame, cfg, state)
            out = algo.process(state, {"wall_ts": 1e6 + t, "frame_size": [frame.shape[1], frame.shape[0]]}, dets)
            new = [{**e, "ts": e["ts"] - 1e6, **({"ended_at": e["ended_at"] - 1e6} if "ended_at" in e else {})} for e in out.candidate_events]
            events += new
            if sheet and (any(e["kind"] == "created" for e in new) or (k // step) % max(1, int(20 * fps)) == 0) and len(cells) < 12:
                img = frame.copy()
                H, W = img.shape[:2]
                for o in out.tracked_objects:
                    x1, y1, x2, y2 = o["bbox"]
                    st = o["state"]
                    col = (0, 0, 255) if st["violation"] else (0, 200, 0)
                    cv2.rectangle(img, (int(x1 * W), int(y1 * H)), (int(x2 * W), int(y2 * H)), col, 2)
                    for n, (item, s) in enumerate(st["ppe"].items()):
                        c = {"ok": (0, 200, 0), "missing": (0, 0, 255), "unknown": (160, 160, 160)}[s]
                        cv2.putText(img, f"{ITEM_TITLES[item]}: {s}", (int(x1 * W), min(H - 4, int(y2 * H) + 14 + 14 * n)), 0, 0.42, c, 1)
                cv2.putText(img, f"t={t:.1f}s", (6, 18), 0, 0.5, (255, 255, 255), 2)
                cells.append(cv2.resize(img, (320, round(320 * H / W))))
        k += 1
    if sheet and cells:
        hmax = max(c.shape[0] for c in cells)
        cells = [np.pad(c, ((0, hmax - c.shape[0]), (0, 0), (0, 0))) for c in cells]
        while len(cells) % 4:
            cells.append(np.zeros_like(cells[0]))
        sheet.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(sheet), np.vstack([np.hstack(cells[i:i + 4]) for i in range(0, len(cells), 4)]))
    return events, last_t


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("clips", nargs="*")
    ap.add_argument("--fps", type=float, default=2.0, help="analysis rate (frames per video second)")
    ap.add_argument("--width", type=int, default=640, help="ingest width (the live pipeline analyses 640-px frames)")
    ap.add_argument("--labels", default=None, help="labels.json (see the module docstring)")
    ap.add_argument("--model", default=None, help="PPE .onnx file or directory (needs <model>.classes.json)")
    ap.add_argument("--out", default="data/eval/ppe")
    ap.add_argument("--persons", choices=["yolox", "synthetic"], default="yolox")
    ap.add_argument("--config", default=None, help='JSON object merged into the plugin config, e.g. \'{"required_items": ["helmet"]}\'')
    ap.add_argument("--demo-clip", default=None, metavar="DIR", help="write a synthetic demo clip pair + labels.json to DIR and exit")
    args = ap.parse_args(argv)
    if args.demo_clip:
        clips, labels = write_demo(Path(args.demo_clip))
        print("wrote", *[str(c) for c in clips], str(labels))
        return 0
    from app.inference.ppe_model import SYNTHETIC, model_available
    ok, reason = model_available()
    if not ok:
        print(f"eval_ppe: no PPE model available — {reason}\n"
              "  pass --model models/ppe.onnx (with models/ppe.classes.json next to it) or set VMS_PPE_MODEL", file=sys.stderr)
        return 2
    if not args.clips:
        print("eval_ppe: no clips given", file=sys.stderr)
        return 2
    if args.persons == "synthetic":
        if reason != SYNTHETIC:
            print("eval_ppe: --persons synthetic is only for the synthetic demo (VMS_PPE_MODEL=synthetic)", file=sys.stderr)
            return 2
        from app.analytics.algorithms_ppe import PpeSafetyAlgorithm
        PpeSafetyAlgorithm.infer = lambda self, frame, cfg: synthetic_persons(frame)         # type: ignore[method-assign]
    labels = json.loads(Path(args.labels).read_text()) if args.labels else {}
    cfg_over = json.loads(args.config) if args.config else {}
    parts, neg_events, neg_seconds = [], 0, 0.0
    for clip in map(Path, args.clips):
        events, secs = run_clip(clip, args.fps, args.width, cfg_over, args.persons == "synthetic", Path(args.out) / f"{clip.stem}.jpg")
        pred = episodes(events, secs)
        entry = labels.get(clip.name) or labels.get(clip.stem)
        print(f"{clip.name:32} {secs:6.1f}s  episodes: " + (", ".join(f"{i} {a:.1f}-{b:.1f}s" for i, a, b in pred) or "none"))
        if entry is None:
            continue
        if entry.get("negative"):
            neg_events += len({e["key"] for e in events if e["kind"] == "created"})
            neg_seconds += secs
        parts.append(score(pred, truth_intervals(entry)))
    if labels:
        print("\nper item (event level):")
        for item, s in merge_scores(parts).items():
            print(f"  {item:8} precision {s['precision']}  recall {s['recall']}   (predicted {s['predicted']}, tp {s['tp']}, fp {s['fp']}; "
                  f"labelled {s['labelled']}, found {s['found']}, missed {s['missed']})")
        fa = false_alerts_per_hour(neg_events, neg_seconds)
        print(f"false alerts on negative clips: {neg_events} in {neg_seconds / 3600:.3f} h" + (f" = {fa}/hour" if fa is not None else ""))
    print(f"contact sheets: {args.out}/<clip>.jpg")
    return 0


if __name__ == "__main__":
    sys.exit(main())
