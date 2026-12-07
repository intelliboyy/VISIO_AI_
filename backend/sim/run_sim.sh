#!/usr/bin/env bash
# RTSP camera simulator: publishes N synthetic cameras into MediaMTX.
#
#   sim/run_sim.sh [N]            (default 4; Ctrl+C stops all)
#
# Each camera = ONE ffmpeg process that renders a test pattern + live clock once and
# encodes two renditions (like a real IP camera's main + sub stream):
#   rtsp://HOST:8554/sim-00N      main  (SIM_MAIN_SIZE @ SIM_FPS)
#   rtsp://HOST:8554/sim-00N-sub  sub   (SIM_SUB_SIZE  @ SIM_SUB_FPS)   only if SIM_SUB=1
# H.264 baseline, no B-frames, short GOP → browser/WebRTC compatible, low latency.
# A publisher that dies (e.g. MediaMTX restart) is restarted after 1 s.
set -euo pipefail

N="${1:-4}"
HOST="${SIM_RTSP_HOST:-127.0.0.1:8554}"
FPS="${SIM_FPS:-15}"
MAIN_SIZE="${SIM_MAIN_SIZE:-1280x720}"
MAIN_KBPS="${SIM_MAIN_KBPS:-1500}"
SUB="${SIM_SUB:-1}"
SUB_SIZE="${SIM_SUB_SIZE:-640x360}"
SUB_FPS="${SIM_SUB_FPS:-10}"
SUB_KBPS="${SIM_SUB_KBPS:-400}"
FONT="${SIM_FONT:-/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf}"
[[ -f "$FONT" || -n "${SIM_FONT:-}" ]] || FONT=/System/Library/Fonts/Menlo.ttc          # macOS

# The on-picture label needs ffmpeg's drawtext filter and a font; some builds (e.g. Homebrew's) ship without it.
LABEL=1
if ! [[ -f "$FONT" ]] || ! ffmpeg -hide_banner -filters 2>/dev/null | grep -qw drawtext; then
  LABEL=0
  echo "[sim] no drawtext filter or font: streams are published without the on-picture label" >&2
fi

x264=(-c:v libx264 -preset ultrafast -tune zerolatency -profile:v baseline -bf 0 -pix_fmt yuv420p
      -x264-params "repeat-headers=1")

publish() {
  local idx="$1" name
  name=$(printf 'sim-%03d' "$idx")
  local hue=$(( (idx * 47) % 360 ))
  local label
  label=$(printf '%s' "$name" | tr '[:lower:]' '[:upper:]')              # not ${name^^}: macOS ships bash 3.2
  local draw="drawtext=fontfile=${FONT}:text='${label}  %{localtime\\:%H\\\\\\:%M\\\\\\:%S}  #%{n}':x=16:y=16:fontsize=h/18:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=6"
  local look="hue=h=${hue}"
  [[ "$LABEL" == "1" ]] && look+=",${draw}"
  local args=(-hide_banner -loglevel error -re
              -f lavfi -i "testsrc2=size=${MAIN_SIZE}:rate=${FPS}")
  if [[ "$SUB" == "1" ]]; then
    args+=(-filter_complex "[0:v]${look},split=2[m][s0];[s0]scale=${SUB_SIZE},fps=${SUB_FPS}[s]"
           -map "[m]" "${x264[@]}" -b:v "${MAIN_KBPS}k" -maxrate "${MAIN_KBPS}k" -bufsize "$((MAIN_KBPS / 2))k" -g "$FPS"
           -f rtsp -rtsp_transport tcp "rtsp://${HOST}/${name}"
           -map "[s]" "${x264[@]}" -b:v "${SUB_KBPS}k" -maxrate "${SUB_KBPS}k" -bufsize "$((SUB_KBPS / 2))k" -g "$SUB_FPS"
           -f rtsp -rtsp_transport tcp "rtsp://${HOST}/${name}-sub")
  else
    args+=(-vf "${look}"
           "${x264[@]}" -b:v "${MAIN_KBPS}k" -maxrate "${MAIN_KBPS}k" -bufsize "$((MAIN_KBPS / 2))k" -g "$FPS"
           -f rtsp -rtsp_transport tcp "rtsp://${HOST}/${name}")
  fi
  while true; do
    ffmpeg "${args[@]}" || true
    echo "[sim] ${name} publisher exited; restarting in 1 s" >&2
    sleep 1
  done
}

trap 'echo "[sim] stopping"; kill 0' INT TERM EXIT
for ((i = 1; i <= N; i++)); do
  publish "$i" &
  echo "[sim] sim-$(printf '%03d' "$i") → rtsp://${HOST}/sim-$(printf '%03d' "$i")$([[ "$SUB" == "1" ]] && echo " (+ -sub)")"
done
wait
