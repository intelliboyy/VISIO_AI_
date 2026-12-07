"""Write app/inference/golden_dog.json: CPU detections of every ladder model on models/dog.jpg.

The accuracy gate (app/inference/runtime.py) requires a GPU/NPU to reproduce these before it is used.
usage: python3 tools/make_golden.py   (re-run only when a model file changes)
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.inference.runtime import GOLDEN_PATH  # noqa: E402
from app.inference.yolox import MODEL_NAMES, MODELS_DIR, YoloxDetector  # noqa: E402


def main() -> None:
    img_path = MODELS_DIR / "dog.jpg"
    img = cv2.imread(str(img_path))
    out = {"image": "dog.jpg", "image_sha256": hashlib.sha256(img_path.read_bytes()).hexdigest(), "score_thr": 0.3, "models": {}}
    for name in MODEL_NAMES:
        path = MODELS_DIR / f"{name}.onnx"
        if not path.is_file():
            print(f"skip {name}: not downloaded")
            continue
        det = YoloxDetector(model=name)
        out["models"][name] = det.detect(img)
        print(name, [(d["class"], d["conf"]) for d in out["models"][name]])
    GOLDEN_PATH.write_text(json.dumps(out, indent=1) + "\n")
    print("wrote", GOLDEN_PATH)


if __name__ == "__main__":
    main()
