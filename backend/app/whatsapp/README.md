# WhatsApp camera alerts (Whatomate)

Sends camera events to WhatsApp as a **free-form image** while the customer's 24-hour service window is open (no cost, no
template), and as the approved **UTILITY template** `camera_alert` with the snapshot as image header when it is closed.
Inbound webhooks handle STOP/START replies and asynchronous `131047` failures.

| File | What it does |
|---|---|
| `service.py` | `AlertService`: `send_alert(event)`, `resolve_contact(phone)`, `send_event_image(contact_id, file, caption)`, `send_event_template(phone, snapshot_url, params)`, `handle_inbound_webhook(raw_body, signature_header)`, `run_pending()` |
| `client.py` | Whatomate REST client: `X-API-Key`, envelope, 200 req/60 s limiter, retries (429/5xx, Retry-After, backoff + jitter, 3 attempts, 15 s timeout) |
| `store.py` | SQLite: consent/opt-out, dedupe and cooldown claims, cap counters, digests, delivery results, job queue |
| `webhook.py` | HMAC-SHA256 check on the raw body (constant time), STOP/START keywords |
| `router.py` | FastAPI route `POST /hooks/whatsapp` |
| `media.py` | JPEG/PNG and 5 MB check, signed header-image URLs |
| `config.py` | Settings from the environment (`.env.example`) |

Spec names map to Python names: `resolveContact` is `resolve_contact`, `sendEventImage` is `send_event_image`, and so on.

## Use

```python
from datetime import datetime, timezone
import threading
from app.whatsapp import AlertService, CameraEvent, build_webhook_router

wa = AlertService.from_env()                       # raises ConfigError naming any missing variable
app.include_router(build_webhook_router(wa))       # POST /hooks/whatsapp (must be reachable without a VMS login)
threading.Thread(target=wa.run_forever, args=(stop_event,), daemon=True).start()   # fallbacks, digests, purge

# Opt-in is required: record when and where it was given (sign-up form, signed paper, ...).
wa.record_consent("+919812345678", "signup-form", datetime.now(timezone.utc))

report = wa.send_alert(CameraEvent(
    event_id="evt-123", camera_id="cam-7", camera_name="Main Gate", event_type="intrusion",
    occurred_at=datetime.now(timezone.utc), recipients=("+919812345678",),
    snapshot=jpeg_bytes))                          # optional: snapshot_url="https://..." (pre-signed, for the template)
# report.status: processed | ignored | duplicate | cooldown
# report.recipients[i]: phone (masked), status sent|digested|skipped|failed, route media|text|template|template_fallback,
#                       message_id, meta_error_code, reason
```

`send_alert` blocks on network calls (up to 15 s per call, 3 attempts), so call it from a worker thread or queue, not
from an async request handler.

## Receiving replies in the VMS

Alerts work without this. STOP / START replies and later `131047` failures need it:

1. Put `WEBHOOK_SECRET` (at least 16 characters, e.g. `openssl rand -hex 32`) in the server credentials:
   `<data>/whatsapp.env`, the file named by `VMS_WHATSAPP_ENV`, or the environment. The API key can stay in
   Settings → WhatsApp. Without a secret every delivery is refused.
2. Make `https://<public host>/hooks/whatsapp` reach the backend, using a reverse proxy or tunnel that forwards **only
   that path**. The Windows desktop app listens on 127.0.0.1 alone, so nothing arrives there without one, and it picks
   another port when its usual one (8765) is taken.
3. Register that URL and the same secret with Whatomate (curl example 4 below).

## Rules this module enforces

- **Opt-in.** Nothing is sent to a number without a recorded consent (`consent_at`, `source`). A number without consent
  makes no API call at all.
- **Opt-out.** A reply of exactly `STOP`, `STOP ALL`, `UNSUBSCRIBE`, `OPT OUT` or `CANCEL` (any case, punctuation
  ignored) stops all alerts and sends one confirmation. `START` opts back in. An admin consent import never lifts a STOP.
- **Events.** By default only intrusion, person or vehicle detection, after-hours motion, and camera offline/online are
  sent. Plain `motion` counts only inside `ALERT_AFTER_HOURS`.
- **Dedupe and cooldown.** The same `camera_id + event_id` is ignored for 10 minutes. The same `camera_id + event_type`
  is held back for 5 minutes. On top of that, a `(event_id, phone)` that was already delivered is never sent again.
- **Caps.** Each contact gets at most 10 alerts per hour and 40 per day (rolling). Anything over the cap goes into one
  digest, sent by `run_pending()` once there is room: as text inside the window, otherwise through
  `CAMERA_DIGEST_TEMPLATE` if one is set. Digests older than 24 hours are dropped.
- **Window.** `service_window_open` from `GET /api/contacts/{id}` decides. When it is missing, `last_inbound_at` within
  24 hours (minus a 60-second safety margin) decides.
- **131047.** A free-form send rejected with 131047 is sent again as the template straight away. If the 131047 arrives
  later as a webhook delivery failure (`message.failed`, or a `status: failed` payload with `error_code` 131047), the
  template is queued for `run_pending()`.
- **Template header image.** First that applies: the event's `snapshot_url`; a signed URL when
  `MEDIA_URL_SIGNING_KEY` is set; the snapshot uploaded with the request (multipart `header_file`, so a PC behind a
  router needs no public address); `ALERT_FALLBACK_IMAGE_URL`. The upload needs a Whatomate version that accepts
  `header_file` on `/api/messages/template`.
- **Offline.** An alert that cannot be sent because Whatomate is unreachable (or answers 429 / 5xx) is stored as
  `retry_queued` and retried by `run_pending()`, at most every 15 minutes, for 6 hours. A timeout after the message
  left is not retried.
- **Retries.** 429 (Retry-After honoured) and 5xx are retried with exponential backoff and jitter, 3 attempts in total.
  Other 4xx errors are not retried. A timeout after a POST was sent is not retried either, because a retry could send
  the alert twice.
- **Security.**
  - Keys come from the environment and are hidden from `repr`.
  - Redirects are not followed, so the key never goes to another host.
  - The webhook HMAC is checked in constant time on the raw bytes, before the JSON is parsed.
  - Phone numbers appear in logs as `+91******5678`, including in the httpx request log.

## Sequence

```mermaid
sequenceDiagram
    autonumber
    participant Cam as Camera / NVR
    participant VMS as VMS backend (AlertService)
    participant DB as SQLite store
    participant WA as Whatomate API
    participant Meta as WhatsApp (Meta)
    participant User as Customer phone

    Cam->>VMS: event (camera_id, event_id, type, snapshot)
    VMS->>VMS: high-signal filter
    VMS->>DB: claim dedupe (camera+event, 10 min), cooldown (camera+type, 5 min)
    alt duplicate / cooldown / low signal
        VMS-->>Cam: ignored
    end
    loop each recipient
        VMS->>DB: consent recorded and not opted out? cap slot free?
        alt cap reached
            VMS->>DB: add to digest
        else
            VMS->>WA: GET /api/contacts?search=<phone> (exact match) / POST /api/contacts
            VMS->>WA: GET /api/contacts/{id} (service_window_open, last_inbound_at)
            alt window open
                VMS->>WA: POST /api/messages/media (multipart image + caption)
                WA->>Meta: free-form image
                alt Meta 131047
                    WA-->>VMS: error 131047
                    VMS->>WA: POST /api/messages/template (signed header_media_url)
                end
            else window closed
                VMS->>WA: POST /api/messages/template (camera_alert, header_media_url, params)
                WA->>Meta: template
                Meta->>VMS: GET signed snapshot URL (asynchronous, URL valid >= 30 min)
            end
            Meta->>User: alert
            VMS->>DB: result (message_id, status, meta error code)
        end
    end
    User->>Meta: reply ("hi" / "STOP" / "START")
    Meta->>WA: inbound message (refreshes last_inbound_at, window opens)
    WA->>VMS: POST /hooks/whatsapp + X-Webhook-Signature
    VMS->>VMS: verify HMAC on raw body
    VMS->>DB: opt-out / opt-in / queue 131047 template fallback
    VMS-->>WA: 200 within 2 s
    Note over VMS: run_pending(): queued fallbacks, opt-out confirmation, digests, purge
```

## curl

The examples keep the key in a shell variable: `export WHATOMATE_API_KEY=whm_...`. Never paste the key into a URL or a
frontend.

```bash
B=https://whatsapp.oppertunity.xyz
H="X-API-Key: $WHATOMATE_API_KEY"

# 1. Contact lookup (E.164 without +), then create if missing
curl -s -H "$H" "$B/api/contacts?search=919812345678"
curl -s -H "$H" -H 'Content-Type: application/json' -X POST "$B/api/contacts" \
  -d '{"phone_number":"919812345678","name":"Rahul"}'

# 2. Window check
curl -s -H "$H" "$B/api/contacts/<contact-uuid>" | jq '.data | {service_window_open, last_inbound_at}'

# 3a. Window OPEN: free-form image (multipart only), free of cost
curl -s -H "$H" -X POST "$B/api/messages/media" \
  -F contact_id=<contact-uuid> -F type=image -F whatsapp_account=ritam-bharat \
  --form-string 'caption=Intrusion: Main Gate
11:42 PM, 25 Nov (Asia/Kolkata)
Event evt-123' \
  -F 'file=@snapshot.jpg;type=image/jpeg'

# 3b. Window CLOSED: approved UTILITY template with the snapshot as IMAGE header
curl -s -H "$H" -H 'Content-Type: application/json' -X POST "$B/api/messages/template" -d '{
  "phone_number": "919812345678",
  "template_name": "camera_alert",
  "header_media_url": "https://cdn.example.com/events/evt-123.jpg?expires=1764100000&signature=<hex>",
  "template_params": {"1": "Main Gate", "2": "11:42 PM, 25 Nov", "3": "Intrusion"},
  "button_params": {"0": "https://app.example.com/events/evt-123"},
  "account_name": "ritam-bharat"
}'

# 4. Register the inbound webhook (secret = WEBHOOK_SECRET)
curl -s -H "$H" -H 'Content-Type: application/json' -X POST "$B/api/webhooks" -d '{
  "name": "Camera Alerts", "url": "https://camera.example.com/hooks/whatsapp",
  "events": ["message.incoming", "message.sent"], "headers": {"X-Tenant": "ritam"},
  "secret": "'"$WEBHOOK_SECRET"'"
}'

# 5. Send yourself a signed test delivery (same HMAC the platform computes)
BODY='{"event":"message.incoming","timestamp":"2026-10-22T05:00:00Z","data":{"message_id":"t1","contact_phone":"919812345678","message_type":"text","content":"hi","direction":"inbound"}}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$WEBHOOK_SECRET" -hex | sed 's/^.* //')
curl -s -X POST https://camera.example.com/hooks/whatsapp -H 'Content-Type: application/json' \
  -H "X-Webhook-Signature: sha256=$SIG" --data-binary "$BODY"
```

In Python, `wa.register_webhook("https://camera.example.com/hooks/whatsapp", headers={"X-Tenant": "ritam"})` does step 4.

## Trial flow (zero cost, no template)

1. Record consent for your test number: `wa.record_consent("+91...", "trial", datetime.now(timezone.utc))`.
2. From that phone, send "Hi" to the business number. The 24-hour window opens, and the platform sets `last_inbound_at`.
3. Trigger one camera event (or call `wa.send_alert(CameraEvent(...))`). The result should show `route="media"`, after a
   `POST /api/messages/media` with the snapshot and caption.
4. Check the platform inbox (`/chat`) and the phone.
5. After 24 hours, or with a second consented number that never wrote in, the same alert must show `route="template"`,
   using the approved `camera_alert` template. That needs the template approved first; the snapshot is uploaded
   with it unless signed URLs are configured.
6. Reply `STOP`. The next alert is skipped with `reason="opted_out"`, and one confirmation message arrives. Reply `START`
   to opt back in.

## Before going live

- **Template.** `camera_alert` must be an approved UTILITY template with an IMAGE header, body params {{1}}, {{2}} and
  {{3}}, and, if `PUBLIC_APP_BASE_URL` is set, a URL button with one dynamic parameter. The module passes the full event
  URL as `button_params["0"]`, as in the platform example. If the template's button has a fixed base URL, Meta expects
  only the suffix there, so adjust `_payload()` to match.
- **Header images.** Only for signed URLs: whatever serves `PUBLIC_MEDIA_BASE_URL` must publish `/events/<event_id>.<jpg|png>` and check the
  signature with `verify_media_signature()`. Alternatively, pass a CDN-presigned `snapshot_url` on each event, valid for
  at least 30 minutes.
- **Asynchronous 131047.** Detecting it depends on the platform sending a delivery-failure webhook. Subscribe to it if
  Whatomate offers one; the two events in the spec, `message.incoming` and `message.sent`, do not carry failures.
- **Webhook route.** The VMS serves `POST /hooks/whatsapp` without a sign-in. Its own HMAC is its authentication. See
  "Receiving replies in the VMS" below.

## Tests

```bash
cd backend && python3 -m pytest tests/test_whatsapp_client.py tests/test_whatsapp_alerts.py -q
```

The tests run against an in-memory fake Whatomate (`tests/whatsapp_fakes.py`) and need no network. They cover:
- the window-open and window-closed decision, and the `last_inbound_at` fallback;
- the 131047 fallback, both synchronous and through the webhook;
- HMAC verification;
- dedupe and cooldown;
- caps and the digest;
- consent and opt-out;
- retries;
- phone masking in logs.
