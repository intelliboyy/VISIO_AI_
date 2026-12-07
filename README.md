# Visio-IT VMS — Industrial VMS & AI analytics

| Folder | What |
|---|---|
| `/` (Next.js 16) | Operator UI: dashboard, live wall (WebRTC), camera management, one-page analytics setup, live session view (overlays + events), system health |
| `mobile_flutter/` (Flutter) | Owner's Android app: camera status, dashboard, events, acknowledge. Pairs by QR code (Settings → Remote access) |
| `mobile/` (Expo) | Earlier field app with photo reports; superseded for owners by `mobile_flutter/` |
| `backend/` (FastAPI) | Camera registry, MediaMTX provisioning, host metrics, analytics engine (ingest → scheduler → sessions), WebSocket `/ws/v1` |

## Run
```bash
backend/scripts/setup.sh                       # once: MediaMTX binary (sha256-verified), demo video, Python deps
cd backend
bin/mediamtx mediamtx.yml                      # media server: RTSP :8554, WebRTC :8889
sim/run_sim.sh 4                               # optional: 4 simulated RTSP cameras
python3 -m uvicorn app.main:app --port 8000    # API + WebSocket
cd .. && cp .env.example .env.local && pnpm install && pnpm dev   # UI on http://localhost:3000
```

## Tests
```bash
cd backend && python3 -m pytest -q      # stream tests auto-skip when MediaMTX / simulator are not running
pnpm test                                # frontend unit tests (vitest)
pnpm typecheck
```

Details, measured numbers and design notes: [`backend/README.md`](backend/README.md).
Not committed: `backend/bin/` (downloaded), `backend/data/` (runtime state incl. camera credentials), `backend/media/` videos, `.env.local`.
