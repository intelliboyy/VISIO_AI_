# Visio-IT VMS — backend

FastAPI control plane + MediaMTX media server + RTSP camera simulator. No database (JSON files in `data/`).

## Run (4 terminals, from `backend/`)
```bash
bin/mediamtx mediamtx.yml                                   # RTSP :8554, WebRTC/WHEP :8889, API 127.0.0.1:9997
sim/run_sim.sh 4                                            # optional: 4 simulated cameras
python3 -m uvicorn app.main:app --port 8000 --reload --reload-dir app
cd .. && pnpm dev                                           # UI on :3000, proxies /api/v1 and /ws/v1 → :8000
```
`bin/mediamtx` is MediaMTX v1.21.3 (linux amd64, sha256-verified). `bin/mediamtx.default.yml` is the
upstream reference config — check option names there when upgrading.

## Tests
```bash
python3 -m pytest -q        # stream tests auto-skip when MediaMTX/simulator are not running
```

## Simulator
Each camera is one ffmpeg process encoding a main (1280×720@15, 1.5 Mb/s) and sub (640×360@10, 400 kb/s)
rendition, H.264 Constrained Baseline, no B-frames, GOP = 1 s — playable in browsers over WebRTC.
Paths: `sim-001`, `sim-001-sub`, … Cost on a Ryzen 3 3250U: ~25 % of one thread per camera
(main+sub). Tune with env vars: `SIM_MAIN_SIZE`, `SIM_FPS`, `SIM_SUB=0`, `SIM_SUB_SIZE`, `SIM_SUB_FPS`.

## Measured (Task 2, sim cameras, headless Chrome, localhost)
| Stream | First frame | Decoded fps | Packets lost | Jitter buffer |
|---|---|---|---|---|
| sim-001-sub 640×360 | 448 ms | 10 | 0 | 20 ms |
| sim-003 1280×720 | 782 ms | 15 | 0 | 8 ms |

MediaMTX relays without transcoding (~4 % CPU for 8 paths). After WHEP `DELETE`, readers and
WebRTC sessions return to 0. After a MediaMTX restart, simulator paths are ready again within ~1 s.

## Cameras (Task 3)
Registry in `data/cameras.json` (owner-only file; camera passwords encrypted at rest — see Security baseline). API under `/api/v1`:
`GET/POST /cameras`, `POST /cameras/bulk`, `GET/PATCH/DELETE /cameras/{id}` (PATCH `new_id` renames),
`POST /cameras/test-connection`, `GET /cameras/{id}/tile` (≤320 px JPEG), `GET /cameras/{id}/snapshot` (full frame),
`GET /usb-devices`, `GET /media-files` (videos in `media/`). Credentials are always masked (`user:****@`) in responses;
sending a masked URL back in PATCH keeps the stored secret.

How each camera is pulled (once, by MediaMTX — viewers/snapshots/analytics read from MediaMTX):
| Source | MediaMTX paths | When the source is read |
|---|---|---|
| RTSP + sub-stream | `cam-x` (main), `cam-x-sub` | sub always (status + tiles), main only while someone watches focus view |
| RTSP, no sub | `cam-x` | always (it is the only stream) |
| USB `/dev/videoN` | `cam-x` | ffmpeg encoder started on demand, stopped 15 s after the last viewer |
| File in `media/` | `cam-x` | looped ffmpeg publisher, on demand |

Status (every 5 s): `online` (data flowing) → `degraded` (no new data for one tick, or frames with errors) →
`offline` (MediaMTX dropped the source / unreachable). New cameras are `connecting` for up to 20 s.
If MediaMTX restarts, all camera paths are re-provisioned automatically within one tick.

Tiles: one keyframe-only ffmpeg per *requested* camera (≈1 decode per GOP), max 32, stopped after 20 s without
requests. First tile ≈ 2 s (wait for a keyframe), then served from memory (~2 ms).

## Browser video player (Task 4) — `VMS-GUI/lib/video/whepClient.ts`
WHEP client used by `CameraPlayer`: video-only recvonly, ICE gathering ≤ 2 s, `DELETE` of the session on teardown
(keepalive, also on page close), stall detection via `getStats()` (no decoded frames for 5 s → reconnect),
backoff 0.5 → 15 s with jitter (gives up after 12 attempts → "Stream unavailable" + Retry), minimal jitter buffer,
release after 5 s in a hidden tab. `window.__vmsVideo()` returns live peer-connection counts (leak checks).
ICE servers: `NEXT_PUBLIC_ICE_SERVERS` in `VMS-GUI/.env.local` (empty = LAN).

Measured (headless Chrome, 5 live tiles): 170 player mounts/unmounts → never > 5 live connections, 0 after leaving the
wall (browser and MediaMTX within ~1 s); hidden tab → 0 connections after 5 s, all live again ≤ 4 s after return;
MediaMTX restart → all tiles live 9 s after it is back; frozen camera → stall detected in ~6-8 s, live ~10 s after it
resumes; 70 s soak: no reconnects, JS heap flat (~21 MB). A killed browser's sessions expire on MediaMTX in ~26 s.

## Health and status (Task 5)
`GET /api/v1/system/health` also returns `mediamtx` (streams ready/total, live WebRTC viewers, readers, inbound Mb/s),
`cameras` (online/connecting/degraded/offline/disabled counts + `problems` with reasons) and `cpu_avg_pct` (10 s
average, used for alert levels so one busy sample does not flap the status). Network throughput excludes loopback.
UI: one overall level = worst of host resources and services (media server down, cameras offline). Resource-only
pressure is shown as "HIGH LOAD"; service failures as "SYSTEM DEGRADED".
Still demo content (labelled "DEMO DATA"): Audit log, Users.
The mock "Sessions" list page was removed; it returns with the analytics engine.

## Analytics core (Task 6) — `app/analytics/`
No model yet: proves ingest → scheduler → sessions with the `noop` algorithm (simulated inference cost).
* `ingest.py`: one ffmpeg per analysed camera reads its tile path from MediaMTX, low-delay flags, fps filter,
  scaled to 640 px wide, raw BGR into a single latest-frame slot (no queues). Optional keyframe-only decode.
* `scheduler.py`: capacity = 1 / EWMA(inference time). Budgets by water-filling (weight = priority × 2 if displayed,
  capped at target fps, leftovers redistributed); earliest-deadline pacing; stale/no-frame cameras skipped and
  their share given to others; no bursts after idle.
* `engine.py`: single inference worker (batch 1), inference in a thread so the API stays responsive.
* `sessions.py`: contract §3 lifecycle, one active session per camera (409 `CAMERA_CONFLICT`), ≤ 20 displayed
  across sessions (409 `DISPLAY_LIMIT_EXCEEDED`), capacity prediction in `/analytics/validate`, `running` vs honest
  `degraded` (Σ effective < 80 % Σ target), hot config updates, restore after restart (`data/sessions.json`).
  Cameras in an active session cannot be deleted/renamed (409 `CAMERA_IN_SESSION`).
* API: `GET /algorithms`, `POST /analytics/validate`, `/analytics/sessions` CRUD + pause/resume/stop,
  display-set, priority, per-camera config, `PATCH …/cameras`, `GET /system/capacity`; `/system/health` now
  reports real inference/ingest/capacity numbers.

Measured live (4 sim/file cameras, Ryzen 3 3250U): 50 ms cost → capacity 19.5 fps, each camera 4.8–5 fps,
frame→result lag 145–247 ms, worker 97 % busy; 150 ms cost → `degraded`, displayed 2.6 fps vs headless 1.3 fps;
ingest ≈ 3 % of one core per camera at 5 fps; API p95 6 ms while the worker is saturated.

## Realtime WebSocket (Task 7) — `GET /ws/v1` (`app/realtime.py`, `VMS-GUI/lib/realtime/`)
Contract §6. Channels: `detections` (per camera, displayed cameras only, ≤ 20 per connection, ≤ 10 msg/s/camera,
newest frame wins), `camera_stats` (every 2 s per session), `session_status` (current state on subscribe + changes),
`camera_status` (pushed on change), `system_metrics` (every 2 s), `events` (event engine: Task 9). Errors:
`DISPLAY_LIMIT_EXCEEDED`, `CAMERA_NOT_DISPLAYED`, `UNKNOWN_CHANNEL`, `BAD_MESSAGE`. Max 64 KB messages, bounded
outbound queue (slow client → closed 1013), Origin check (UI on port 3000 or `VMS_WS_ALLOWED_ORIGINS`).
The browser connects same-origin to `/ws/v1`; the Next.js dev server proxies the upgrade to :8000.
Browser client: batched + ref-counted subscriptions, Zod-validated messages, out-of-order frames dropped, ping
every 10 s / reconnect after 20 s silence, connect timeout 4 s, backoff 0.5 → 15 s, re-subscribe on reconnect,
detections released after 5 s in a hidden tab, server clock offset from pong. `pnpm test` runs its unit tests.

Measured: displayed camera detections 4.9–5 msg/s (= analysis rate), frame → client p50 42–54 ms (incl. 30 ms
simulated inference); camera drop → `camera_status offline` in the browser 0.4 s after the stream died (spec < 8 s);
backend restart → browser reconnected and re-subscribed in 4–6 s.

## Detector (Task 8) — `app/inference/yolox.py`
YOLOX ONNX (Apache-2.0, Megvii official 0.1.1rc0) via ONNX Runtime on the automatically chosen device (below), loaded
once and warmed up. Pre/post-processing
mirrors the official demo (letterbox pad 114, grid/stride decode, obj × class score, class-aware NMS); boxes are mapped
back to the original frame and normalised. `VMS_DETECTOR_MODEL` = `yolox_nano` (default) | `yolox_tiny` | `yolox_s`,
`VMS_DETECTOR_THREADS` (default 2). Algorithm `object_detection` (preview) streams boxes; no tracking/events yet.

Verified: unit tests on hand-built outputs; ONNX Runtime vs OpenCV-DNN raw outputs equal (max |Δ| ≤ 2.3e-4);
official sample image (dog/bicycle/vehicle, IoU vs visually confirmed boxes: nano 0.85/0.79/0.96, tiny 0.92/0.96/0.87);
no person/vehicle on synthetic scenes; full pipeline (H.264 → MediaMTX → ingest 640 px → detector → WebSocket) gives the
same boxes as direct detection (IoU 0.93–0.99) in every frame.

Benchmark, Ryzen 3 3250U (2 cores / 4 threads), simulator running, 640×360 frame:
| model (input) | 1 thread | 2 threads | 4 threads |
|---|---|---|---|
| yolox_nano (416) | 76 ms | **60 ms (16.6 fps)** | 102 ms |
| yolox_tiny (416) | 258 ms | 258 ms | 424 ms |
| yolox_s (640) | 1474 ms | 1126 ms | 1920 ms |
4 threads is slower everywhere (only 2 physical cores). Under full load (3 analysed cameras + 4 simulated encoders)
nano capacity falls to ~9 fps; with a browser decoding 4 live tiles on the same laptop, to ~3–4 fps — the capacity
meter shows the measured value. nano localises less precisely than tiny/s (accuracy cost of the speed).

### Automatic hardware, runtime and model choice — `app/inference/runtime.py`, `autoselect.py`
At startup (background thread; inference waits, the API answers) the backend:
1. lists the execution providers of the INSTALLED onnxruntime in priority order TensorRT → CUDA → DirectML → OpenVINO →
   Core ML → CPU (DirectML: one device per DXGI adapter, hardware adapters by VRAM first; OpenVINO: NPU / GPU / CPU).
   The Windows build ships `onnxruntime-directml` (any DX12 GPU), an NVIDIA Linux box can use `onnxruntime-gpu`, the
   plain package is CPU only. A session that ORT would quietly run on the CPU instead is rejected (`make_session`).
2. accuracy gate: a GPU/NPU is used only if it reproduces the golden CPU detections on `models/dog.jpg`
   (`app/inference/golden_dog.json`, written by `tools/make_golden.py`): same classes, IoU ≥ 0.9, |Δconf| ≤ 0.05.
3. times the ladder nano (416, mAP 25.8) → tiny (416, 32.8) → s (640, 40.5) → m (640, 46.9) → l (640, 49.7) on each
   passing device (warm-up, then the median of up to 10 full detect() calls on a 640×360 frame) and stops at the first
   model that misses the target;
4. picks the largest model that meets the target, on the device where it is fastest; if none does, nano on the fastest
   device, reported as "below target".
Target = `detector_target_fps` (settings, total analysed frames/s of all cameras, default 10); a model meets it when its
median ≤ 0.8 / target (headroom for ingest, tracking and plugins). The choice is cached in `data/runtime.json` under a
fingerprint (CPU, adapters, ORT version, model files, target) — later starts load only the chosen model. API:
`GET /api/v1/system/runtime`, `POST /api/v1/system/runtime/benchmark {target_fps?}` (System → Detector card).
Overrides: `VMS_DETECTOR_MODEL` (fixed model), `VMS_EP` (`cpu`, `dml`, `dml:1`, `cuda`, …), `VMS_AUTOSELECT=off`.
All ORT models (phone stage 2, fire/smoke model) run on the chosen device, CPU if a model cannot run there.

Measured on the dev laptop (CPU only — no GPU provider exists for its Vega iGPU on Linux), target 10 fps: nano 62 ms
(p90 76) meets it, tiny 228 ms does not → nano, as before. Same laptop while a browser, the webcam publisher and 4
simulated encoders ran: nano 169–298 ms → nano, "below target". Ladder on CPU, unloaded: nano 120, tiny 310, s 1771,
m 4483, l 11886 ms (dog image). GPU paths are verified on Windows (see the desktop build).
Bigger models vs nano on the real clips (same algorithm code, offline): counting on vtest — nano, s and m all 28/28
crossings, 100 % precision at 2/5/10 fps; phone clip — s alerts at 1.9 s (nano 2.9 s), no events on meeting/plaza;
inactivity (office_still) — s also finds a second, genuinely motionless person in the pasted meeting patch that nano
misses, no events on plaza/meeting; people-away — see above. No threshold needed changing.
Startup self-test (`app/analytics/selftest.py`): after the choice, every algorithm loads its models on the chosen device
and runs once on the reference frame (System → Detector lists the result; 9/9 on the dev laptop). Phone stage 2
defaults to `auto` = the larger of yolox_tiny and the chosen detector.

## Tracking, intrusion and events (Task 9)
* `app/analytics/geometry.py` — point-in-polygon (boundary = outside), self-intersection, exact bbox∩polygon overlap.
* `app/tracking/bytetrack.py` — ByteTrack with a continuous-time Kalman filter (variable analysis fps), centre-distance
  fallback for low fps, observation-centric recovery of lost tracks (person stops while occluded), class-group gating.
* `app/analytics/algorithms_intrusion.py` — contract §A dwell state machine: entry after 2 inside frames (clock backdated
  to the first detection), grace for flicker/occlusion, one event per stay, per-zone cooldown, `ended` update, schedules
  (overnight windows), exclusions, optional `require_motion`. Also accepts the current frontend config shape
  (see `../CONTRACT_ISSUES.md`).
* `app/events.py` + `app/api_events.py` — event engine: annotated snapshot saved before `event_created` is pushed,
  `event_updated` on exit / acknowledge, `GET/PATCH /events`, `/events/{id}/snapshot`, `/events/stats`, `/events/export.csv`.
* Scripted scenarios (`tests/scenarios/*.json`, 14 incl. the spec's A_basic…A_schedule) × 2/5/10 fps × clean + 5 noise
  seeds = 237 runs: no false, missed or duplicate events; alert time − (entry + dwell) = +0.04…+0.18 s mean, ≤ 1.0 s max.
* Real footage: `tools/annotate_clip.py media/vtest.avi --fps 5` (PETS2009 plaza, 79.5 s): 21 tracks, median track 21.8 s,
  0 fragments < 2 s; yolox_nano and yolox_tiny give the same 3 events at the same times. Known failure mode found: a static
  signpost detected as a person (→ `require_motion`). Results on real footage are qualitative (no ground truth).

## Optimisation pass (no accuracy/latency loss — every change verified)
| Change | Before → after | Proof that nothing got worse |
|---|---|---|
| YOLOX post-processing: score only requested classes, decode only anchors that can pass, cached grids | 6.2 → 1.6 ms/frame | detections, tracks, zone states and events **identical** on all 398 vtest frames |
| Kalman: constant matrices built once; point-in-polygon bounding-box early exit | tracker+zones 2.8 → 2.0 ms | identical on all 398 frames + 328 geometry/tracker/scenario tests |
| Ingest: VAAPI H.264 decode, frames dropped on the GPU (`fps` before `hwdownload`) | 4 × 720p ingest 20.8 → 14.5 % of a core | frames **bit-identical** (framemd5, 150 + 280 frames); per-frame latency +5 ms median |
| USB/file publishers: VAAPI H.264 encode (`h264_vaapi`, constrained baseline, no B-frames) | webcam 72 → 44 %, file loops 8 → 5 % | vs libx264 ultrafast at 2 Mb/s: PSNR 45.6 vs 43.5 dB, detection recall 0.9940 vs 0.9925, IoU 0.979 vs 0.973; WebRTC playback verified |
Kept as is after measuring: ONNX Runtime thread spinning (turning it off saves ~10–15 % CPU but costs ~8 % peak detection
capacity → opt-in `VMS_ORT_SPINNING=0`); VAAPI MJPEG decode for webcams (4× less CPU but wrong colours with 4:2:2
JPEG on this driver, PSNR 5.7 dB → rejected). Switches: `VMS_HW_DECODE=off`, `VMS_HW_ENCODE=off`.
Note: a browser showing live video on the same 2-core machine competes with the detector (inference 60 → 260 ms at
load 8); the capacity meter reports the measured value.

## Troubleshooting cameras
The camera's `status_reason` says what is wrong (the monitor runs a TCP check when a stream is down):
| Reason | Meaning / fix |
|---|---|
| `no device answers at <ip>` | Nothing at that IP on the LAN: the device's **DHCP address changed** (common for phones), it is asleep, or Wi-Fi client isolation is on. Give the camera a DHCP reservation / static IP in the router. |
| `nothing listens on port N` | Device is up but the stream app/service is stopped or uses another port. |
| `reachable but its RTSP stream does not start` | Wrong stream path or credentials (use *Test connection*). |
| `sub-stream unavailable (…); showing the main stream` | Sub-stream broken, camera kept working on the main stream (degraded). Fix or clear the sub-stream URL. |
Notes: a sub-stream URL identical to the main URL is ignored (it would pull the same stream twice). The connection test
uses a 3 s window because some cameras/phone apps send stream parameters only with keyframes (every 2 s) and measures
fps from packet timestamps when the stream does not advertise it.

## Ports
| Port | Service |
|---|---|
| 8000 | FastAPI (`/api/v1`) |
| 8554/tcp | RTSP (TCP only — the default RTSP-UDP port 8000 would collide with FastAPI) |
| 8889/tcp | WebRTC WHEP signalling |
| 8189/udp+tcp | WebRTC media (ICE) |
| 9997 | MediaMTX Control API (localhost only) |

## Simple analytics UX (Task 9b)
Goal: pick a detection, pick cameras, press Start — nothing else is required.
* `/analytics/new` (`components/analytics/QuickSetup.tsx`) replaces the 5-step wizard: algorithms come from
  `GET /algorithms` (unbuilt ones are shown as "Coming soon"), 2 essential settings (dwell, what to detect) shared by
  all selected cameras, the rest under "Advanced". Drawing an area is optional and per camera.
* **No zone ⇒ whole frame** (`algorithms_intrusion.py`): a `FULL-FRAME` zone with the shared settings; drawn zones
  inherit the shared settings too.
* `GET /cameras/{id}/thumb`: cached 320 px still (≤ 60 s old, persisted in `data/thumbs/`). Captured only when the
  camera's stream is already flowing — a picker never wakes an on-demand USB/file encoder (that was the main cause of
  the lag: each woken webcam encoder costs 40-70 % of a core).
* `/analytics/sessions/{id}` (`SessionView.tsx`): live sub-stream tiles + canvas overlays, per-camera health table
  with Show/Hide (display set, analysis keeps running), events rail (REST + WebSocket, snapshot, acknowledge).
* `DetectionOverlay.tsx`: one shared `requestAnimationFrame` loop for all overlays; a canvas is redrawn only on a new
  detection frame, a resize or a stale flip (> 1.5 s ⇒ "ANALYSIS STALLED"); no React renders per frame.
* Dashboard "EVENTS TODAY" and "Recent events" read `/events/stats` and `/events`, refreshed by the `events` channel.

Measured (2 cameras, whole frame, on the 2-core dev laptop while the 4-camera simulator, Next dev server and two
browsers were running, load average 18): Start → session page → first intrusion event with snapshot in ~6 s;
inference p50 410 ms (≈ 60 ms when the machine is idle) ⇒ 1.4 fps per camera and an honest `degraded` status.
The analysis rate is bounded by free CPU on this host, not by the UI.

## Line counting (Task 10) — `app/analytics/algorithms_counting.py`
Detector → ByteTrack → line-crossing state machine → per-class aggregator (contract §B, architecture §4).
* Side = sign of the cross product with p1→p2 (y down); a crossing needs the foot point to leave a hysteresis band of
  max(`debounce_px_norm`, 0.2 × box height) on the other side AND the movement to pass through the drawn segment.
  Swaying on the line, touching it and turning back, or walking round its end are not crossings.
* New tracks replay their pre-confirmation history (a crossing made before confirmation still counts).
* Class = majority vote over the track's life; later car↔truck flips move the per-class count (totals unchanged).
* Every crossing counts by default (`count_once_per_track: false`, see CONTRACT_ISSUES §3); counters reset daily.
* No line drawn ⇒ a line across the middle of the frame. Events: `count_increment`, one per line per minute, updated
  as crossings arrive. Per-minute aggregates persisted in `data/counts.json` (`app/counts.py`), `GET /api/v1/counts`,
  restored after a backend restart.

Verification:
* `tests/test_counting.py` (20 component tests), `tests/test_counts_store.py` (event batching, line snapshot, store,
  restore).
* `tests/test_counting_scenarios.py` — spec 09 §5 B scenarios (gate mixed 10/7 persons + 5 cars + 3 trucks, jitter on
  the line, reverse ×2 rules, occlusion by a truck, outside the segment, passing, group of 3) at 2/5/10 fps, clean and
  5 noise seeds (jitter, 10 % missed frames, confidence 0.35–0.95, 15 % car↔truck flips): exact counts everywhere at
  ≥ 5 fps; at 2 fps + noise never an overcount, 169/175 crossings (96.6 %).
* `tests/test_counting_real.py` — vtest.avi, ground truth built independently from slit-scans of the line column +
  frame crops (`tests/fixtures/vtest_walkway_gt.json`, 28 crossings): **28/28, 100 % precision and recall at 2, 5 and
  10 fps** with yolox_nano (replays `tools/cache_detections.py` output; skipped when absent).
* Live: Counting → CAM-008 with no line → overlay line, IN/OUT live, `count_increment` event with snapshot;
  `/counts` totals = session summary (25/31). Drawn line via the editor (2 clicks, flip) used as drawn.
* Offline tool: `tools/count_clip.py` (slit-scan with every counted crossing marked, crops, stats).

## People away from desks (`vacant_seats`)
Goal: how many people are sitting and working, who left their seat and for how long; alert when **y or more people have
been away > x minutes**. No drawing: seats are learned from where people sit still (`seat_learn_s`); a seat counts once
it was occupied ≥ `establish_min` (visitors never count); away starts when the person was last seen there, after a
`return_grace_s` tolerance for monitor occlusion; seats empty longer than `forget_after_h` are forgotten. Set working
hours (`schedule`) so people going home is not reported.
Verified: 18 component tests; 7 office scenarios (two leave, one leaves, short breaks, walkers, monitor occlusion, a
third person leaving, a visitor) with standing up / walking out / walking back, 15 % missed detections, jitter and
confidence flicker at 1 and 2 fps — alerts exactly x minutes after the y-th person left; live on the webcam (seat learned,
no false alert).

### Settings per algorithm and per camera
Each algorithm's `config_schema` is annotated for the UI (see CONTRACT_ISSUES §8); New analysis renders those fields:
essentials up front, the rest under Advanced, one set for all selected cameras and per-camera overrides that store only
what differs. `tests/test_algorithm_schemas.py` checks every annotated field has a valid default; the frontend logic is in
`lib/analytics/settingsForm.ts` (vitest).

### People away — what changed after real-video tests
On the user's meeting clip (`media/Test-video-Vacant-Seat-30fps.mp4`) the first version learned no seat in 100 s: it
required continuous stillness and seated people gesture (box centre jumps up to 0.4 box heights). Now: a seat is learned
when ≥ 75 % of the positions over `seat_learn_s` lie within half a box height of the median, with no net drift and a seated
posture (median box height/width ≤ 1.8 — measured: seated 95th pct 1.6, standing pedestrians 5th pct 1.89); occupancy no
longer requires stillness. Meeting clip (6 seated people, looped, 10 min, 2 fps, re-measured): nano 5 seats, yolox_s 5,
yolox_m 4 — the clearly visible people always, the overlapping group at the far end of the table varies by model —
0 false alerts with every model; plaza (nobody sits): 0 seats, 0 alerts.
Camera-motion compensation was tried and removed (it random-walked seats on fixed cameras).
End-to-end without a human: `tools/make_office_clip.py` (a real seated person pasted on an empty scene, present 90 s /
absent 90 s) as a file camera → seat learned, away timer, `people_away` created after x, ended on return (live run).
Known: static person-like objects (posts, statues) can be learned as an always-occupied seat — draw the office area.

## Remaining algorithms — phone use, inactivity, built-in fire/smoke
All six spec algorithms (plus animals and people-away) now run; none shows "Needs model". New plugin hook:
`infer_with_state(frame, cfg, state)` (default = `infer()`) runs in the inference thread with the camera's state, so a
plugin can look at pixels (crops, patches, previous frame) while `process()` stays deterministic.

**Mobile phone use (`phone_usage`, contract §D)** — two stages: persons (shared YOLOX) → ByteTrack; then each person's
upper body is cropped, upscaled to 416 px and searched for a COCO `cell phone` by `stage2_model` (default `yolox_tiny`).
Measured on `media/Mobile-Phone-usage-test-25fps.mp4`: on the 640-px frame no model sees the phone (0/16); on the crop
nano 11/32, tiny 31/32 (≈ 0.2 s per crop on the dev laptop), s 32/32 at 4× cost. Stage 2 is rate-limited per person
(`stage2_interval_s`) and per frame (`max_crops_per_frame`). Alert after ≥ 2 positive checks and ≥ 50 % of checks over
`min_persistence_s`. Results (real detectors, `tools/eval_people_algos.py`): phone clip → alert at 2.9 s; meeting, office
and plaza clips → no events. A visible phone is not proof of use.

**Inactivity / sleeping (`inactivity`, contract §E)** — no pose model, so: motion energy of a 24×24 grey patch per
tracked person (still median 4.2, phone user 7.8, meeting 15.5 → "still" < 9 − 6 × `motion_sensitivity`); lying =
box w/h ≥ 1.25; `post_unattended` for drawn post areas. `require_prior_motion` (default on) ignores person-shaped objects
that never moved (the plaza signpost alerted without it). Results: `media/office_still.mp4` (walks in, then sits still)
→ `inactivity_detected` at 40 s with a 30 s threshold at 1 fps, ended at 135 s when they left; plaza, meeting and phone clips →
none. Limit: someone already motionless when monitoring starts is caught only after they first move.

**Fire / smoke without a model (`app/inference/fire_smoke_classic.py`)** — used automatically while no
`models/fire_smoke.onnx` is installed (descriptor caveat says so; confidence capped at 0.8 so the full persistence rule
always applies). Fire = over-exposed core with an orange rim, compact, flickering more than its surroundings, changing
shape (not just moving) and present in consecutive frames. Smoke = bright, grey, smooth regions whose change persists
at the same place. Runs at 4 fps (median 18 ms, p95 49 ms per 640-px frame on the dev laptop); at 2 fps the flame flicker is not seen. Results
(`tools/eval_fire_smoke.py`): `media/fire-test-25fps.mp4` → one fire alert at 2.6 s (the large flame; the small match
flames are not caught); negatives (plaza with cones/tape, dog loop, meeting, office, phone clip) → no alerts.
**Limit:** the grey drone shot in `media/Smoke-test-25fps.mp4` is NOT detected (moving camera + colourless plume) — install
a trained model for real smoke detection.

## First-run profile — `GET/PUT /api/v1/profile`
`{admin_name, organization}` (trimmed, 1–60 chars, 422 `VALIDATION_ERROR` otherwise) stored in `data/settings.json`;
`GET` returns `configured: false` until set. The UI asks once on first open (not in mock mode), shows the name and
initials top right and the organization in the header/site selector; the user menu re-opens the dialog.

## Live monitor zoom view
Clicking a tile opens the camera (URL `?focus=CAM-…`, back button closes it): digital zoom by wheel, ± buttons or
double-click (up to 6×), drag to pan, reset; HD/SD stream; snapshot download; full screen; previous/next camera (← →);
Esc closes; tabs Details / Events (real events) / Analytics (running session and live status).

## Windows desktop app (MSI) — `desktop/`, `backend/app/desktop.py`, `.github/workflows/windows-desktop.yml`
The MSI installer (plus an optional NSIS setup executable) bundles the Tauri window
(`desktop/src-tauri`), the local service (PyInstaller onedir of this backend), MediaMTX, ffmpeg, the models and
standalone PPE project assets, the UI
(static export, served by the backend — one origin, no Node.js) and the notices (`legal/`, shown on the installer's
licence page and under Settings → About). Nothing to configure:
* free ports are chosen at each start (API, RTSP, WebRTC, MediaMTX API, ICE) and MediaMTX gets a generated config;
  every listener is on 127.0.0.1 (no firewall prompt, nothing reachable from the LAN);
* data in `%LOCALAPPDATA%\VisioIT Solutions\Visio-IT VMS` (never the install folder), logs in its `logs\`;
* the first start adds a demo camera (sample clip) and the laptop webcam (DirectShow) and runs the hardware benchmark
  (DirectML on any DX12 GPU, else CPU) + the self-test of every algorithm; the bundled nano model remains available
  on CPU while the benchmark runs, so opening the app does not wait for device selection;
* MediaMTX is restarted by a watchdog; the service is a single instance; closing or killing the window ends the
  service, MediaMTX and every ffmpeg (parent watch + Windows job object).
Webcams on Windows: device `video=<DirectShow name>` (`app/usb_dshow.py`), MJPEG preferred like on Linux.
CI (`windows-desktop.yml`): the Windows job fetches pinned tools/models (`tools/fetch_desktop_deps.py`,
SHA-256 checked), builds the UI and the service, runs `tools/smoke_desktop.py` on the packaged service, builds the
installer, then installs it silently, starts the real app, checks it and kills it (`desktop/smoke_installed.py`).
The installer is attached to a GitHub Release for `v*` tags (pull request runs build and test it, but keep no files).
Nothing is downloaded at install time: WebView2 (offline installer), all detector models including PPE, and the Visual C++ runtime are inside, and
`desktop/check_bundle.py` verifies the contents before and after installation. The same workflow runs the Flutter tests,
builds the APK and publishes the release only when every job passed. A site's WhatsApp credentials stay outside the
installer (`visio-whatsapp.env`). The Windows installer is unsigned unless a trusted code-signing certificate is
configured; Windows SmartScreen or endpoint protection may warn or block unsigned installers on other PCs.
Linux check of the same launcher: `python3 -m app.desktop` (+ `tools/smoke_desktop.py -- python3 -m app.desktop`).

### Trained fire/smoke model — evaluated, not shipped
The only openly licensed trained fire/smoke weights found (YOLOv8n, luminous0219/fire-and-smoke-detection-yolov8,
AGPL-3.0; exported to ONNX on an isolated CI runner) were measured on the user's clips with the same plugin logic
(`tools/eval_fire_smoke.py --model …`, 1 and 2 fps): fire clip — flames mostly at 0.07–0.21 confidence (one frame 0.67),
no alert; drone smoke ≤ 0.19; meeting clip (no fire) — "smoke" 0.10–0.39 on a window edge and "fire" 0.08–0.13. No
threshold separates real from false detections, so it is worse than the built-in detector (fire clip alert at 2.6 s, no
false alerts) and is not bundled. `fire_smoke_model.py` decodes YOLOX and YOLOv8 heads, so a better model can be
dropped in as `models/fire_smoke.onnx` (+ `.classes.json`) after the same evaluation.

### PPE & shop-floor safety model
`ppe_safety` is a regular VMS analytics option: it uses the shared camera ingest, person detector, scheduler, and event
pipeline rather than starting a second camera-reading process. The standalone PPE project is vendored at
`PPE_detection/`; its live demo, project metadata, class sidecar, and ONNX/PyTorch PPE and person models are included
in the Windows installer. Its virtual environment, Git history, and caches are not bundled. The VMS runtime uses its
shared inference pipeline and the matching `desktop/models/ppe.onnx` and `desktop/models/ppe.classes.json`; it does not
launch the standalone demo or a second camera reader. Both ONNX exports declare the AGPL-3.0 license in their model
metadata; check that license before deploying them.
For moving-person recall, the default person and PPE confidence thresholds are 0.30, and new tracks can start at the
configured person threshold. ByteTrack confirmation and the PPE event persistence checks still filter brief detections;
tune thresholds for the camera and lighting conditions.

## Security baseline — `app/security/`, `app/api_auth.py`
* **Sign-in and roles.** Users in `data/users.json` (PBKDF2-SHA256, 600 000 iterations). Roles viewer < operator <
  admin; one table (`security/access.py` `RULES`) maps method + path to the minimum role — anything not listed needs
  viewer to read and admin to change. First start: every call answers 401 `SETUP_REQUIRED` until the administrator is
  created with `POST /auth/setup`, accepted only from this computer (behind the dev proxy the first X-Forwarded-For is
  used). Sessions: HS256 JWTs in HttpOnly SameSite=Strict cookies — access 15 min (`vms_access`, every request incl.
  `<img>` snapshots and the WebSocket handshake), refresh 30 days (`vms_refresh`, only `/api/v1/auth`), rotated on
  refresh; bumping a user's `token_version` (sign out everywhere, password/role change, disable) ends their sessions.
  API clients may send `Authorization: Bearer`. Unsafe methods from another origin → 403 `CSRF_ORIGIN`.
* **Rate limits.** Sign-in: 20 attempts per address per 5 min; 5 failed attempts lock a username for 15 min (429 with
  Retry-After). Full-resolution snapshots 60/min and connection tests 10/min per user. WebSocket: 64 connections,
  8 per user, 64 KB messages, 20 detection subscriptions.
* **Camera passwords** are encrypted at rest (Fernet, `enc:v1:` prefix in `cameras.json`); files from older versions
  are encrypted on first load. Key material: `VMS_SECRET_KEY` (≥ 32 chars) or `data/secret.key` (generated, owner-only)
  — separate keys are derived for JWT signing and encryption.
* **Camera networks.** Any network is allowed for `rtsp://` and `rtsps://` cameras (LAN, port-forwarded, public IPv4/IPv6,
  CGNAT, link-local, DDNS names); other schemes and URLs with shell metacharacters are refused. An administrator can
  restrict this with `VMS_CAMERA_ALLOWED_NETS` (comma-separated CIDRs; every address a host name resolves to must be inside).
  Over the public internet use `rtsps://` or a VPN: plain RTSP is unencrypted.
* **Audit log** (`data/audit.log`, JSON lines, rotated at 5 MB): sign-in/out/setup (also failures and lockouts), every
  change request with actor, role, target, outcome and address; never passwords or camera URLs. `GET /audit`,
  `/audit/export.csv` (admin); Audit log page.
* **Video.** MediaMTX uses `authMethod: http` → `POST /internal/mediamtx-auth` (loopback only): this computer is
  allowed (publishers, ingest, snapshots, local browser); other computers may only read, with a 10-minute stream token
  (`POST /auth/stream-token`, sent by the player as `Authorization: Bearer`). The control API is excluded (127.0.0.1).
* **Desktop first run** seeds the demo/webcam cameras with a random per-process credential (`x-visio-internal`,
  loopback only, audited as `system`).
* Not done (deferred): HTTPS (localhost/LAN demo; required before exposing beyond the LAN), evidence clip retention.
`VMS_AUTH=off` disables sign-in (the feature test-suite only; `tests/test_security.py` runs with it on).

## Evidence clips and retention — `app/evidence.py`
* **Ring buffer = MediaMTX recording**, switched on (hot API patch — verified not to restart the stream) only for the
  stream analysed by an active session (the camera's tile path: sub-stream when it has one): 4 s fMP4 segments in
  `data/evidence/ring/<path>/`, deleted by MediaMTX after 90 s. A reconcile loop (5 s) keeps it in line with sessions.
* **Clip per event**: created → `clip_status: pending` (or `unavailable` when the camera was not recorded / `failed`
  when the disk is low) → once [t − clip_s, t + clip_s] has passed, MediaMTX's playback server
  (`/get?…&format=mp4`, 127.0.0.1 only) cuts it → `data/evidence/clips/<EVT>.mp4`, `clip_status: ready`,
  `clip_url`, `payload.clip {start, duration_s, event_offset_s}` and `payload.track_path` ([t, bbox] of the tracked
  object) → WebSocket `event_updated`. `GET /events/{id}/clip` (MP4, HTTP Range).
* **Retention** (every 15 min): clips older than `clips_days` (event kept, `clip_status: expired`), events older than
  `events_days` with snapshots and clips. **Disk guard**: free space < `min_free_gb` → recording stops, new clips fail
  with the reason, snapshots continue. Settings: `GET/PUT /settings/evidence` (Settings → Data & retention).
* **Timing is taken from the clip itself**: MediaMTX places frames at their true time from the requested start, so
  the first frame's timestamp says where recording really began; the clip is then remuxed (stream copy, faststart)
  to start at 0 and `event_offset_s` / `track_path` are relative to that first frame (negative offset = recording
  began after the alert; the player says so). Recording is switched on as soon as a session starts.
* **Measured** (demo clip, restricted-zone session, 5 fps): event 5.4 s after the session started → clip 14.9 s
  (recording began 0.6 s after start), `event_offset_s` 4.83 s; the clip frames best matching the alert snapshot
  are at 4.7–4.9 s; 53 `track_path` points; ready ~20 s after the session start (event + 10 s + 3 s margin);
  Range requests 206.
* **UI**: event snapshot → evidence dialog: clip with the tracked box replayed in sync, play/pause, ±0.1 s step, speed,
  jump to the alert, download; pending → snapshot + "preparing" until ready (polling; also `event_updated`).

## WhatsApp camera alerts — `app/whatsapp/`, `app/api_whatsapp.py`
Owner numbers, event types and Whatomate credentials are set in the UI (Settings → WhatsApp, admin only). Setup,
environment variables and send rules: [`app/whatsapp/README.md`](app/whatsapp/README.md).

## Camera status events — `app/camera_alerts.py`
A camera down for 120 s (`VMS_CAMERA_OFFLINE_ALERT_S`, 0 = off) raises one `camera_offline` event; up again for 30 s,
one `camera_online` event. Both carry a generated picture and flow to the event list, phone app, e-mail and WhatsApp
like any other event. Installs with saved WhatsApp settings must tick the two types under Settings → WhatsApp.

## Remote access for the phone app — `app/remote/`, `app/api_remote.py`
Nothing to configure: Settings → Remote access → **Connect a phone** switches it on and shows a QR code; the phone app
(`../mobile_flutter`) scans it and the user signs in.
* `cloudflared` (bundled on Windows) keeps a tunnel to a second listener on `127.0.0.1` that exposes only the routes in
  `remote/gateway.py`. Cameras are never exposed; remote camera lists carry no addresses.
* **auto** mode (default) uses a Cloudflare quick tunnel: no account or domain, a new `…trycloudflare.com` address at
  every start, no uptime guarantee (Cloudflare describes quick tunnels as for testing). Paired phones learn the new
  address from `remote/rendezvous.py`: an encrypted message on `ntfy.sh` (`VMS_NTFY_URL`), re-sent every 3 hours.
* **token** mode (Advanced) uses the site's own tunnel and domain: Cloudflare dashboard → Zero Trust → Networks →
  Tunnels → create; add a public hostname with service `http://localhost:8766` (`VMS_REMOTE_PORT`); paste the token and
  address in the app.
* A PC that is off or offline cannot be reached. `remote/push.py` (Expo push, `/api/v1/push/devices`) is kept for later
  use; the current phone app does not register for notifications.

## End-to-end demo test — `e2e/`, `.github/workflows/e2e.yml`
Playwright drives the pitch-round demo script (spec §5) against the REAL stack: `e2e/global-setup.ts` starts the
desktop launcher (`python3 -m app.desktop`: free ports, MediaMTX, the demo file camera, the exported UI) with a fresh
data folder; `e2e/demo.spec.ts` then runs, in one browser session: first-run administrator setup (name and company in
the header, "AI idle") → live wall with WebRTC video playing within the live budget and the realtime link up → add a
camera with Test connection → intrusion analysis from New analysis → event with snapshot → evidence clip becomes ready
and plays → jump to alert → acknowledge → stop (AI idle again, System page shows the detector) → counting session with
counts increasing → a viewer account sees no admin pages and gets 403 changing cameras.
Run locally: `VMS_STATIC_EXPORT=1 pnpm build && PW_CHANNEL=chrome pnpm e2e` (or install Playwright's Chromium).
Measured locally: 7 tests, 1.1 min (event + clip ready + acknowledged in 29 s). CI runs it on every pull request.
Not covered: the 100-camera wall (CI hosts a handful of file cameras), real RTSP cameras, Windows (the Windows workflow
runs its own packaged smoke tests).
