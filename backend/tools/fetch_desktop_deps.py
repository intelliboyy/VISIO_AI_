"""Download everything the Windows desktop app bundles, each file checked against a pinned SHA-256.

usage: python tools/fetch_desktop_deps.py --out ../dist-desktop/resources [--cache ../dist-desktop/cache]
Writes:  bin/mediamtx.exe  bin/ffmpeg.exe  bin/ffprobe.exe  bin/cloudflared.exe  models/yolox_*.onnx  models/dog.jpg  media/vtest.avi
(The fire/smoke model is exported by the CI job `fire-model` and copied into models/ by the workflow.)
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

YOLOX = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0"
FILES = {
    # name: (url, sha256)
    "mediamtx.zip": ("https://github.com/bluenviron/mediamtx/releases/download/v1.21.3/mediamtx_v1.21.3_windows_amd64.zip",
                     "b2f5246b07cb72961df03b8d5e8cad43dc657bcf3f49a87bb031bdf22721af74"),
    "ffmpeg.zip": ("https://github.com/GyanD/codexffmpeg/releases/download/8.1.2/ffmpeg-8.1.2-essentials_build.zip",
                   "db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec"),
    "cloudflared.exe": ("https://github.com/cloudflare/cloudflared/releases/download/2026.11.2/cloudflared-windows-amd64.exe",
                        "555b46c85582461d189cac30d14ad05480d612613801be9f110b8ce08c5b2113"),
    "yolox_nano.onnx": (f"{YOLOX}/yolox_nano.onnx", "c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d"),
    "yolox_tiny.onnx": (f"{YOLOX}/yolox_tiny.onnx", "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7"),
    "yolox_s.onnx": (f"{YOLOX}/yolox_s.onnx", "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"),
    "yolox_m.onnx": (f"{YOLOX}/yolox_m.onnx", "21ff6cfdeb53b013bac2249599e55f00bff3cfdfdab37ed7a4620818c1d15b3f"),
    "yolox_l.onnx": (f"{YOLOX}/yolox_l.onnx", "7860ae79de6c89a3c1eb72ae9a2756c0ccfbe04b7791bb5880afabd97855a411"),
    "dog.jpg": ("https://raw.githubusercontent.com/Megvii-BaseDetection/YOLOX/main/assets/dog.jpg",
                "5a9522051c3cec2bbd2f6323fccba32e8fbf3ddcc2b3e2fd46b04c720bc6f866"),
    "vtest.avi": ("https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/vtest.avi",
                  "45cddc9490be69345cbdab64ca583be65987e864ca408038e648db99e10516cf"),
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(name: str, cache: Path) -> Path:
    url, want = FILES[name]
    dest = cache / name
    if dest.is_file() and sha256(dest) == want:
        return dest
    print(f"downloading {name} …", flush=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "visio-it-vms-build"})
    with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    got = sha256(tmp)
    if got != want:
        tmp.unlink()
        raise SystemExit(f"checksum mismatch for {name}: got {got}, want {want}")
    tmp.replace(dest)
    return dest


def extract_member(zip_path: Path, suffix: str, dest: Path) -> None:
    """Copy the single archive member whose path ends with `suffix` to dest."""
    with zipfile.ZipFile(zip_path) as z:
        hits = [n for n in z.namelist() if n.replace("\\", "/").endswith(suffix)]
        if len(hits) != 1:
            raise SystemExit(f"{zip_path.name}: expected one '{suffix}', found {hits}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with z.open(hits[0]) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", default=None)
    args = ap.parse_args()
    out = Path(args.out)
    cache = Path(args.cache) if args.cache else out.parent / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    extract_member(fetch("mediamtx.zip", cache), "mediamtx.exe", out / "bin" / "mediamtx.exe")
    ff = fetch("ffmpeg.zip", cache)
    extract_member(ff, "/bin/ffmpeg.exe", out / "bin" / "ffmpeg.exe")
    extract_member(ff, "/bin/ffprobe.exe", out / "bin" / "ffprobe.exe")
    shutil.copy2(fetch("cloudflared.exe", cache), out / "bin" / "cloudflared.exe")      # Settings → Remote access
    for name in ("yolox_nano.onnx", "yolox_tiny.onnx", "yolox_s.onnx", "yolox_m.onnx", "yolox_l.onnx", "dog.jpg"):
        (out / "models").mkdir(parents=True, exist_ok=True)
        shutil.copy2(fetch(name, cache), out / "models" / name)
    (out / "media").mkdir(parents=True, exist_ok=True)
    shutil.copy2(fetch("vtest.avi", cache), out / "media" / "vtest.avi")
    print("resources ready in", out)


if __name__ == "__main__":
    sys.exit(main())
