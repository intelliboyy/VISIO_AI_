#!/usr/bin/env python3
"""Live PPE (helmet / vest / gloves) detection from a webcam, video file or RTSP stream.

Install:   pip install onnxruntime opencv-python numpy      (onnxruntime-gpu for NVIDIA)
Run:       python live_ppe.py --ppe-model ppe.onnx --person-model yolov8n.onnx --source 0
           python live_ppe.py --ppe-model ppe.onnx --person-model yolov8n.onnx --source rtsp://user:pw@host/stream
Keys:      q = quit

Models: YOLOv8-style ONNX (output [1, 4+nc, N]). Class names are read from the ONNX metadata (Ultralytics exports
include them); otherwise pass --names "Gloves,Vest,goggles,helmet,mask,safety_shoe" in class-id order.
A person detector is needed for per-person compliance: use a PPE model that has a "person" class, or pass a COCO
model with --person-model (class 0 = person). Without one, the script only draws the PPE detections.

When a separate person model is supplied, PPE inference runs on padded person crops instead of shrinking the whole
scene to the model input size. Lower default confidence thresholds help retain blurred or partially occluded detections;
use --ppe-conf, --person-conf, or the legacy --conf override to tune them. This is a demo: no tracking or time
smoothing, so status can flicker. Check each model's licence before commercial use.
"""
from __future__ import annotations

import argparse
import ast
import re
import time

import cv2
import numpy as np
import onnxruntime as ort

ALIASES = {
    "helmet": {"helmet", "hardhat", "safetyhelmet"},
    "vest": {"vest", "safetyvest", "reflectivejacket", "reflectivevest", "hivisvest"},
    "gloves": {"gloves", "glove", "safetygloves"},
}
COLORS = {"helmet": (0, 200, 255), "vest": (0, 255, 120), "gloves": (255, 160, 0), "person": (200, 200, 200)}


def norm(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def canonical(name: str) -> str | None:
    n = norm(name)
    for key, names in ALIASES.items():
        if n in names:
            return key
    return "person" if n == "person" else None


class Detector:
    def __init__(self, path: str, names_arg: str | None, conf: float, iou: float = 0.45) -> None:
        avail = ort.get_available_providers()
        providers = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider") if p in avail]
        self.sess = ort.InferenceSession(path, providers=providers)
        self.inp = self.sess.get_inputs()[0]
        shape = self.inp.shape
        self.h = shape[2] if isinstance(shape[2], int) else 640
        self.w = shape[3] if isinstance(shape[3], int) else 640
        self.conf, self.iou = conf, iou
        self.names = self._names(names_arg)
        print(f"{path}: {self.w}x{self.h}, providers {self.sess.get_providers()}, classes {self.names}")

    def _names(self, arg: str | None) -> dict[int, str]:
        if arg:
            return dict(enumerate(s.strip() for s in arg.split(",")))
        meta = self.sess.get_modelmeta().custom_metadata_map.get("names")
        if meta:
            try:
                return {int(k): str(v) for k, v in ast.literal_eval(meta).items()}
            except (ValueError, SyntaxError):
                pass
        raise SystemExit("No class names in the model metadata: pass --names / --person-names in class-id order")

    def __call__(self, frame: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        fh, fw = frame.shape[:2]
        scale = min(self.w / fw, self.h / fh)
        nw, nh = int(round(fw * scale)), int(round(fh * scale))
        padx, pady = (self.w - nw) // 2, (self.h - nh) // 2
        canvas = np.full((self.h, self.w, 3), 114, np.uint8)
        canvas[pady:pady + nh, padx:padx + nw] = cv2.resize(frame, (nw, nh))
        x = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        out = self.sess.run(None, {self.inp.name: np.ascontiguousarray(x)})[0][0]
        if out.shape[0] < out.shape[1]:
            out = out.T                                        # -> [N, 4+nc]
        boxes, scores = out[:, :4], out[:, 4:]
        cls = scores.argmax(1)
        conf = scores[np.arange(len(cls)), cls]
        keep = conf >= self.conf
        boxes, cls, conf = boxes[keep], cls[keep], conf[keep]
        results = []
        for c in np.unique(cls):
            idx = np.where(cls == c)[0]
            b = boxes[idx]
            xyxy = np.stack([(b[:, 0] - b[:, 2] / 2 - padx) / scale, (b[:, 1] - b[:, 3] / 2 - pady) / scale,
                             (b[:, 0] + b[:, 2] / 2 - padx) / scale, (b[:, 1] + b[:, 3] / 2 - pady) / scale], 1)
            xywh = [[float(x1), float(y1), float(x2 - x1), float(y2 - y1)] for x1, y1, x2, y2 in xyxy]
            for i in np.array(cv2.dnn.NMSBoxes(xywh, conf[idx].tolist(), self.conf, self.iou)).reshape(-1):
                x1, y1, x2, y2 = xyxy[i]
                box = (int(max(0, x1)), int(max(0, y1)), int(min(fw - 1, x2)), int(min(fh - 1, y2)))
                results.append((self.names.get(int(c), str(c)), float(conf[idx][i]), box))
        return results


def detect_ppe_for_persons(frame: np.ndarray, detector: Detector, persons: list[tuple[int, int, int, int]]) -> list[tuple[str, float, tuple[int, int, int, int]]]:
    """Run PPE inference on padded person crops and map detections back to frame coordinates."""
    fh, fw = frame.shape[:2]
    results = []
    for px1, py1, px2, py2 in persons:
        pad_x, pad_y = round((px2 - px1) * 0.1), round((py2 - py1) * 0.1)
        x1, y1 = max(0, px1 - pad_x), max(0, py1 - pad_y)
        x2, y2 = min(fw, px2 + pad_x), min(fh, py2 + pad_y)
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            continue
        for name, conf, (bx1, by1, bx2, by2) in detector(crop):
            if canonical(name) not in ("helmet", "vest", "gloves"):
                continue
            box = (x1 + bx1, y1 + by1, x1 + bx2, y1 + by2)
            results.append((name, conf, box))
    return results


def center(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def check_person(p, items):
    """Which required items does this person box have? Items are matched by where their centre falls in the body."""
    x1, y1, x2, y2 = p
    h, w = y2 - y1, x2 - x1
    found = {"helmet": False, "vest": False, "gloves": 0}
    for kind, box in items:
        cx, cy = center(box)
        if not (x1 - 0.1 * w <= cx <= x2 + 0.1 * w):
            continue
        rel = (cy - y1) / max(h, 1)
        if kind == "helmet" and rel < 0.30:
            found["helmet"] = True
        elif kind == "vest" and 0.15 < rel < 0.70:
            found["vest"] = True
        elif kind == "gloves" and 0.25 < rel < 0.90:
            found["gloves"] += 1
    return found


def draw(frame, label, box, color):
    x1, y1, x2, y2 = box
    cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
    cv2.putText(frame, label, (x1, max(15, y1 - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ppe-model", required=True)
    ap.add_argument("--person-model", help="optional COCO-style ONNX (class 'person') when the PPE model has no person class")
    ap.add_argument("--names", help="PPE class names in id order, comma separated (if not in the model metadata)")
    ap.add_argument("--person-names", default="person", help="class names of --person-model; default treats id 0 as person")
    ap.add_argument("--source", default="0", help="webcam index, video file or RTSP/HTTP URL")
    ap.add_argument("--conf", type=float, default=None, help="legacy override for both detector thresholds")
    ap.add_argument("--ppe-conf", type=float, default=0.3, help="PPE model confidence threshold")
    ap.add_argument("--person-conf", type=float, default=0.25, help="person model confidence threshold")
    ap.add_argument("--min-gloves", type=int, default=1, help="gloves needed per person to count as compliant")
    a = ap.parse_args()

    ppe_conf = a.ppe_conf if a.conf is None else a.conf
    person_conf = a.person_conf if a.conf is None else a.conf
    ppe = Detector(a.ppe_model, a.names, ppe_conf)
    person_det = None
    if a.person_model:
        person_det = Detector(a.person_model, None if a.person_names == "person" else a.person_names, person_conf)
    src = int(a.source) if a.source.isdigit() else a.source
    cap = cv2.VideoCapture(src)
    if not cap.isOpened():
        raise SystemExit(f"cannot open source {a.source}")
    last, fps = time.time(), 0.0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        items, persons = [], []
        ppe_detections = [] if person_det else ppe(frame)
        for name, _, box in ppe_detections:
            if canonical(name) == "person":
                persons.append(box)
        if person_det:
            persons = [box for name, _, box in person_det(frame) if norm(name) == "person"]
            ppe_detections = detect_ppe_for_persons(frame, ppe, persons)

        for name, conf, box in ppe_detections:
            kind = canonical(name)
            if kind in ("helmet", "vest", "gloves"):
                items.append((kind, box))
                draw(frame, f"{kind} {conf:.2f}", box, COLORS[kind])

        for p in persons:
            f = check_person(p, items)
            missing = [k for k, ok_ in (("helmet", f["helmet"]), ("vest", f["vest"]), ("gloves", f["gloves"] >= a.min_gloves)) if not ok_]
            color = (0, 200, 0) if not missing else (0, 0, 255)
            draw(frame, "OK" if not missing else "MISSING: " + ", ".join(missing), p, color)

        now = time.time()
        fps = 0.9 * fps + 0.1 / max(now - last, 1e-6)
        last = now
        status = f"FPS {fps:.1f} | persons {len(persons)}" + ("" if persons or person_det else " (no person model: detections only)")
        cv2.putText(frame, status, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.imshow("PPE live", frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break
    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
