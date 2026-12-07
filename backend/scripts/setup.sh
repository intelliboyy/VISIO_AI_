#!/usr/bin/env bash
# One-time setup for the demo backend: MediaMTX binary (checksum-verified) + a demo video for file cameras.
# Usage: backend/scripts/setup.sh        (run from anywhere)
set -euo pipefail
cd "$(dirname "$0")/.."

MEDIAMTX_VERSION="${MEDIAMTX_VERSION:-v1.21.3}"
case "$(uname -s)" in
  Linux) OS=linux ;; Darwin) OS=darwin ;; *) echo "unsupported system $(uname -s)"; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64) ARCH=amd64 ;; aarch64|arm64) ARCH=arm64 ;; armv7l) ARCH=armv7 ;; *) echo "unsupported arch $(uname -m)"; exit 1 ;;
esac
ASSET="mediamtx_${MEDIAMTX_VERSION}_${OS}_${ARCH}.tar.gz"
BASE="https://github.com/bluenviron/mediamtx/releases/download/${MEDIAMTX_VERSION}"

# `sha256sum -c -` on Linux; macOS may only have shasum (same input format)
sha256_check() { if command -v sha256sum >/dev/null; then sha256sum -c -; else shasum -a 256 -c -; fi; }

if [[ ! -x bin/mediamtx ]]; then
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  echo "Downloading MediaMTX ${MEDIAMTX_VERSION} (${ARCH})…"
  curl -fsSL -o "$tmp/$ASSET" "$BASE/$ASSET"
  curl -fsSL -o "$tmp/checksums.sha256" "$BASE/checksums.sha256"
  (cd "$tmp" && grep -E " \*?${ASSET}\$" checksums.sha256 | sha256_check)   # lines are "<hash> *<file>"
  tar -xzf "$tmp/$ASSET" -C "$tmp"
  mkdir -p bin
  mv "$tmp/mediamtx" bin/mediamtx
  mv "$tmp/mediamtx.yml" bin/mediamtx.default.yml   # upstream reference config
  echo "Installed bin/mediamtx"
else
  echo "bin/mediamtx already present ($(bin/mediamtx --version 2>/dev/null | head -1))"
fi

# YOLOX ONNX models (Apache-2.0, Megvii official release 0.1.1rc0). SHA-256 pinned when first downloaded.
YOLOX_BASE="https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0"
yolox_sha() {   # a function, not `declare -A`: macOS ships bash 3.2
  case "$1" in
    yolox_nano) echo c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d ;;
    yolox_tiny) echo 427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7 ;;
    yolox_s) echo c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063 ;;
    yolox_m) echo 21ff6cfdeb53b013bac2249599e55f00bff3cfdfdab37ed7a4620818c1d15b3f ;;
    yolox_l) echo 7860ae79de6c89a3c1eb72ae9a2756c0ccfbe04b7791bb5880afabd97855a411 ;;
    *) echo "unknown model $1" >&2; return 1 ;;
  esac
}
mkdir -p models
# m / l (101 / 217 MB) are only chosen on machines fast enough for them (startup benchmark); YOLOX_MODELS limits the set.
for model in ${YOLOX_MODELS:-yolox_nano yolox_tiny yolox_s yolox_m yolox_l}; do
  if [[ ! -f "models/$model.onnx" ]]; then
    echo "Downloading $model.onnx…"
    sha="$(yolox_sha "$model")"
    curl -fsSL -o "models/$model.onnx.part" "$YOLOX_BASE/$model.onnx"
    echo "$sha  models/$model.onnx.part" | sha256_check && mv "models/$model.onnx.part" "models/$model.onnx"
  fi
done
# Reference image of the accuracy gate (app/inference/golden_dog.json was computed from exactly this file)
if [[ ! -f models/dog.jpg ]]; then
  curl -fsSL -o models/dog.jpg.part https://raw.githubusercontent.com/Megvii-BaseDetection/YOLOX/main/assets/dog.jpg
  echo "5a9522051c3cec2bbd2f6323fccba32e8fbf3ddcc2b3e2fd46b04c720bc6f866  models/dog.jpg.part" | sha256_check && mv models/dog.jpg.part models/dog.jpg
fi

mkdir -p media
if [[ ! -f media/demo-pattern.mp4 ]]; then
  echo "Generating media/demo-pattern.mp4…"
  ffmpeg -v error -y -f lavfi -i "smptehdbars=size=1280x720:rate=25" -t 10 -c:v libx264 -preset veryfast -pix_fmt yuv420p media/demo-pattern.mp4
fi

# Public pedestrian clip for the intrusion demo (OpenCV samples, PETS2009 S2.L1 view), sha256 pinned.
if [[ ! -f media/vtest.avi ]]; then
  curl -fsSL -o media/vtest.avi.part https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/vtest.avi
  echo "45cddc9490be69345cbdab64ca583be65987e864ca408038e648db99e10516cf  media/vtest.avi.part" | sha256_check && mv media/vtest.avi.part media/vtest.avi
fi
[[ -f media/dog-loop.mp4 ]] || ffmpeg -v error -y -loop 1 -i models/dog.jpg -t 10 -r 10 -c:v libx264 -preset veryfast -pix_fmt yuv420p media/dog-loop.mp4

# Into the active virtual environment when there is one, else the user site (some systems refuse that: PEP 668)
if [[ -n "${VIRTUAL_ENV:-}" ]]; then
  "$VIRTUAL_ENV/bin/python" -m pip install -q -r requirements.txt
elif ! python3 -m pip install --user -q -r requirements.txt; then
  echo "Python packages were not installed. Create a virtual environment and run this script again:"
  echo "  python3 -m venv .venv && source .venv/bin/activate && scripts/setup.sh"
  exit 1
fi
echo "Done. Start: bin/mediamtx mediamtx.yml  |  sim/run_sim.sh 4  |  python3 -m uvicorn app.main:app --port 8000"
