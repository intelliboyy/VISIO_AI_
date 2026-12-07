"""Events REST API (contract §4)."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

router = APIRouter(prefix="/api/v1")
EVENT_ID = re.compile(r"^EVT-\d{6,}$")
TIMELINE_MAX_DAYS = 400
TIMELINE_DEFAULT_DAYS = 30
MAX_PHOTO_BYTES = 12 * 1024 * 1024          # phone photos: generous, but bounded
MOBILE_CAMERA_ID = "MOBILE"
MOBILE_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
CAMERA_STATUSES = {"online", "offline", "degraded", "connecting"}
CAMERA_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{0,48}$")


def _store(request: Request):
    return request.app.state.events


def _visible(request: Request):
    """Department routing hook (set by main.py): `dict -> bool`, applied before paging / counting / exporting; None = everything."""
    hook = getattr(request.app.state, "event_visibility", None)
    return hook(request) if hook else None


def _scoped(request: Request, department: str | None):
    """`_visible` plus the admin-only `department=<id>` report filter (logical AND with the caller's own predicate)."""
    base = _visible(request)
    if department is None:
        return base
    from .security.access import auth_enabled
    from .security.routing import narrow, unrestricted
    user = getattr(request.state, "user", None)
    if auth_enabled(request.app) and not unrestricted(user):
        raise HTTPException(403, detail={"error": {"code": "FORBIDDEN", "message": "requires the admin role",
                                                    "details": {"required_role": "admin", "role": getattr(user, "role", None)}}})
    dept = request.app.state.departments.get(department)
    if not dept:
        raise _invalid("unknown department", department=f"unknown department {department}")
    return narrow(base, dept)


def _not_found(eid: str) -> HTTPException:
    return HTTPException(404, detail={"error": {"code": "NOT_FOUND", "message": f"Event {eid} not found", "details": {"event_id": eid}}})


def _visible_event(request: Request, eid: str) -> dict[str, Any]:
    """The event, or the normal 404 when it does not exist OR the caller may not see it."""
    e = _store(request).get(eid)
    vis = _visible(request)
    if not e or (vis is not None and not vis(e)):
        raise _not_found(eid)
    return e


def _invalid(message: str, **fields: str) -> HTTPException:
    return HTTPException(422, detail={"error": {"code": "VALIDATION_ERROR", "message": message, "details": {"fields": fields}}})


def _filters(camera_id: list[str] | None, severity: list[str] | None, status: list[str] | None, algorithm_id: str | None,
             since: str | None, until: str | None, q: str | None, types: list[str] | None = None) -> dict[str, Any]:
    return {"camera_ids": camera_id, "severities": severity, "statuses": status, "algorithm_id": algorithm_id, "since": since, "until": until,
            "q": q, "types": types}


@router.get("/events")
def list_events(request: Request, camera_id: list[str] | None = Query(None), severity: list[str] | None = Query(None),
                status: list[str] | None = Query(None), algorithm_id: str | None = None, type: list[str] | None = Query(None),  # noqa: A002
                since: str | None = Query(None, alias="from"), until: str | None = Query(None, alias="to"), q: str | None = None,
                cursor: str | None = None, limit: int = Query(50, ge=1, le=500),
                department: str | None = None) -> dict[str, Any]:
    from .event_export import ExportError, parse_instant
    try:
        since, until = parse_instant(since, "from"), parse_instant(until, "to")
    except ExportError as exc:
        raise _invalid(str(exc), **exc.fields) from None
    return _store(request).query(cursor=cursor, limit=limit, visible=_scoped(request, department),
                                 **_filters(camera_id, severity, status, algorithm_id, since, until, q, type))


@router.get("/events/stats")
def event_stats(request: Request, range: str = "24h") -> dict[str, Any]:  # noqa: A002 (contract name)
    m = re.fullmatch(r"(\d+)([hd])", range)
    seconds = (int(m.group(1)) * (3600 if m.group(2) == "h" else 86400)) if m else 86400
    return _store(request).stats(seconds, visible=_visible(request))


# ---------------------------------------------------------------- export (declared before /events/{event_id})
def _need_operator(request: Request) -> Any:
    from .security.users import RANK
    user = getattr(request.state, "user", None)
    if user is not None and RANK[user.role] < RANK["operator"]:
        raise HTTPException(403, detail={"error": {"code": "FORBIDDEN", "message": "requires the operator role",
                                                    "details": {"required_role": "operator", "role": user.role}}})
    return user


def _camera_name(request: Request):
    cams = getattr(getattr(request.app.state, "cameras", None), "cameras", None) or {}
    return lambda cid: getattr(cams.get(cid), "name", "") or ""


def _clip_path(request: Request):
    ev = getattr(request.app.state, "evidence", None)
    return ev.clip_path if ev else (lambda eid: None)


def _export_filters(camera_id: list[str] | None, severity: list[str] | None, type_: list[str] | None, status: list[str] | None) -> dict[str, Any]:
    return {"camera_ids": camera_id, "severities": severity, "types": type_, "statuses": status}


def _range(request: Request, from_: str | None, to: str | None, month: str | None):
    from .event_export import ExportError, parse_range
    zone, name = _store(request).zone()
    try:
        return parse_range(zone, name, from_, to, month)
    except ExportError as exc:
        raise _invalid(str(exc), **exc.fields) from None


def _checked_count(request: Request, filters: dict[str, Any], visible: Any) -> int:
    from .event_export import EXPORT_MAX_EVENTS
    n = _store(request).count(filters, visible, stop_at=EXPORT_MAX_EVENTS + 1)
    if n > EXPORT_MAX_EVENTS:
        raise HTTPException(422, detail={"error": {"code": "VALIDATION_ERROR", "details": {"limit": EXPORT_MAX_EVENTS},
                                                    "message": f"more than {EXPORT_MAX_EVENTS:,} events match: narrow the date range or add filters"}})
    return n


def _audit(request: Request, user: Any, fmt: str, from_: str | None, to: str | None, month: str | None, filters: dict[str, Any],
           include_clips: bool, count: int) -> None:
    from .security.access import client_ip
    audit = getattr(request.app.state, "audit", None)
    if audit is not None:
        audit.record("event.export", getattr(user, "username", None), role=getattr(user, "role", None), ip=client_ip(request),
                     details={"format": fmt, "from": from_, "to": to, "month": month, "include_clips": include_clips, "count": count,
                              "filters": {k: v for k, v in filters.items() if v}})


@router.get("/events/timeline")
def event_timeline(request: Request, camera_id: list[str] | None = Query(None), severity: list[str] | None = Query(None),
                   type: list[str] | None = Query(None), status: list[str] | None = Query(None),  # noqa: A002
                   since: str | None = Query(None, alias="from"), until: str | None = Query(None, alias="to"),
                   month: str | None = None, bucket: str = "auto", department: str | None = None) -> dict[str, Any]:
    """Event counts per local hour / day / week over a local date range (default: the last 30 days), zero-filled. Any role may read it;
    events hidden by the department hook are never counted."""
    from datetime import timedelta
    from .events import BUCKETS, MAX_BUCKETS, auto_bucket, local_stamp
    store = _store(request)
    visible = _scoped(request, department)
    zone, name = store.zone()
    if not (since or until or month):
        today = datetime.fromisoformat(local_stamp(time.time(), zone, name)["local_date"]).date()
        since, until = (today - timedelta(days=TIMELINE_DEFAULT_DAYS - 1)).isoformat(), today.isoformat()
    rng = _range(request, since, until, month)
    days = (rng.last - rng.first).days + 1
    if days > TIMELINE_MAX_DAYS:
        raise _invalid(f"range too long: at most {TIMELINE_MAX_DAYS} days", **{"from": f"more than {TIMELINE_MAX_DAYS} days"})
    if bucket != "auto" and bucket not in BUCKETS:
        raise _invalid("`bucket` must be auto, hour, day or week", bucket="expected auto|hour|day|week")
    kind = auto_bucket(days) if bucket == "auto" else bucket
    if kind == "hour" and days * 25 > MAX_BUCKETS or kind == "day" and days > MAX_BUCKETS:
        raise _invalid(f"too many buckets: hourly buckets cover at most {MAX_BUCKETS // 25} days", bucket="too many buckets for this range")
    buckets = store.timeline(rng.start, rng.end, zone, kind, _export_filters(camera_id, severity, type, status), visible)
    return {"tz": name, "bucket": kind, "from_utc": rng.since, "to_utc": rng.before, "from": rng.first.isoformat(), "to": rng.last.isoformat(),
            "total": sum(b["count"] for b in buckets), "buckets": buckets}


@router.get("/events/export.csv")
def export_csv(request: Request, camera_id: list[str] | None = Query(None), severity: list[str] | None = Query(None),
               status: list[str] | None = Query(None), algorithm_id: str | None = None, type: list[str] | None = Query(None),  # noqa: A002
               since: str | None = Query(None, alias="from"), until: str | None = Query(None, alias="to"),
               month: str | None = None, department: str | None = None) -> StreamingResponse:
    """CSV of the matching events. `from`/`to` as YYYY-MM-DD (or `month`) = local calendar days in the site zone; any other
    value keeps the old meaning (ISO timestamps, UTC)."""
    from .event_export import is_date_mode, stream_csv
    user = _need_operator(request)
    visible = _scoped(request, department)
    filters = _filters(camera_id, severity, status, algorithm_id, None, None, None, type)
    if is_date_mode(since, until, month):
        rng = _range(request, since, until, month)
        filters.update(since=rng.since, before=rng.before)
    else:
        from .event_export import ExportError, parse_instant
        try:
            filters.update(since=parse_instant(since, "from"), until=parse_instant(until, "to"))
        except ExportError as exc:
            raise _invalid(str(exc), **exc.fields) from None
    n = _checked_count(request, filters, visible)
    _audit(request, user, "csv", since, until, month, {**_export_filters(camera_id, severity, type, status), "algorithm_id": algorithm_id,
                                                         "department": department}, False, n)
    body = stream_csv(_store(request), filters, visible, _camera_name(request), getattr(request.app.state, "event_departments", None))
    return StreamingResponse(body, media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="events.csv"'})


@router.get("/events/export.zip")
def export_zip(request: Request, camera_id: list[str] | None = Query(None), severity: list[str] | None = Query(None),
               type: list[str] | None = Query(None), status: list[str] | None = Query(None),  # noqa: A002
               since: str | None = Query(None, alias="from"), until: str | None = Query(None, alias="to"),
               month: str | None = None, include_clips: bool = False, department: str | None = None) -> StreamingResponse:
    """events.csv + images/<id>.jpg (+ clips/<id>.mp4) for a local date range or month, streamed (never built in memory)."""
    from .event_export import stream_zip
    user = _need_operator(request)
    visible = _scoped(request, department)
    rng = _range(request, since, until, month)
    filters = _export_filters(camera_id, severity, type, status)
    n = _checked_count(request, {**filters, "since": rng.since, "before": rng.before}, visible)
    _audit(request, user, "zip", rng.first.isoformat(), rng.last.isoformat(), month, {**filters, "department": department}, include_clips, n)
    body = stream_zip(_store(request), rng, filters, visible, _clip_path(request), include_clips, _camera_name(request),
                      getattr(request.app.state, "event_departments", None))
    return StreamingResponse(body, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{rng.filename}"'})


@router.get("/events/export/preview")
def export_preview(request: Request, camera_id: list[str] | None = Query(None), severity: list[str] | None = Query(None),
                   type: list[str] | None = Query(None), status: list[str] | None = Query(None),  # noqa: A002
                   since: str | None = Query(None, alias="from"), until: str | None = Query(None, alias="to"),
                   month: str | None = None, include_clips: bool = False, department: str | None = None) -> dict[str, Any]:
    from .event_export import preview
    _need_operator(request)
    visible = _scoped(request, department)
    rng = _range(request, since, until, month)
    return preview(_store(request), rng, _export_filters(camera_id, severity, type, status), visible, _clip_path(request), include_clips)


@router.get("/counts")
def counts(request: Request, session_id: str | None = None, camera_id: list[str] | None = Query(None), range: str = "24h",  # noqa: A002
           bucket: int = Query(60, ge=60, le=86400)) -> dict[str, Any]:
    """Counting aggregates per line: totals over the range + series (bucket 60 = per minute, 3600 = hourly)."""
    import time
    m = re.fullmatch(r"(\d+)([hd])", range)
    seconds = (int(m.group(1)) * (3600 if m.group(2) == "h" else 86400)) if m else 86400
    return {"items": request.app.state.counts.query(session_id, camera_id, time.time() - seconds, bucket)}


def _captured_at(value: str | None) -> float:
    """Client capture time (ISO-8601 or epoch seconds); default now. Kept within a sane window so a phone with a
    broken clock cannot poison the timeline or the retention cutoff."""
    if not value:
        return time.time()
    try:
        if re.fullmatch(r"\d+(\.\d+)?", value.strip()):
            ts = float(value)
        else:
            d = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            ts = (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        raise _invalid("invalid capture time", captured_at="ISO-8601 timestamp or epoch seconds") from None
    now = time.time()
    if ts > now + 300:
        raise _invalid("capture time is in the future", captured_at="at most 5 minutes ahead of the server clock")
    if ts < now - 30 * 86400:
        raise _invalid("capture time is too old", captured_at="at most 30 days old")
    return ts


def _camera_status(raw: str | None) -> list[dict[str, str]]:
    """The phone's camera-health snapshot at capture time. Unknown shapes are ignored, never trusted blindly."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        raise _invalid("camera_status must be JSON", camera_status="expected a JSON array") from None
    if not isinstance(data, list):
        raise _invalid("camera_status must be a JSON array", camera_status="expected a JSON array")
    out: list[dict[str, str]] = []
    for item in data[:200]:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("camera_id") or item.get("id") or "").strip()[:64]
        if not cid:
            continue
        status = str(item.get("status") or "").strip().lower()
        out.append({"camera_id": cid, "name": str(item.get("name") or "").strip()[:80],
                    "status": status if status in CAMERA_STATUSES else "unknown",
                    "ts": str(item.get("ts") or "").strip()[:40]})
    return out


@router.post("/events", status_code=201)
async def create_event(request: Request, photo: UploadFile = File(...), camera_id: str = Form(MOBILE_CAMERA_ID),
                       type: str = Form("manual_event"),  # noqa: A002 (contract name)
                       severity: str = Form("medium"), note: str | None = Form(None),
                       captured_at: str | None = Form(None), camera_status: str | None = Form(None),
                       device: str | None = Form(None), latitude: float | None = Form(None),
                       longitude: float | None = Form(None)) -> dict[str, Any]:
    """Manual event from the Android app: multipart photo + fields. The photo is stored as the event snapshot
    (stamped with the site time), the camera-health snapshot rides along in `payload.camera_status`, and the event
    is announced through the normal WebSocket / e-mail / export paths."""
    from .events import SEVERITY_ORDER

    camera_id = (camera_id or MOBILE_CAMERA_ID).strip()
    if not CAMERA_ID_RE.match(camera_id):
        raise _invalid("invalid camera id", camera_id="1–64 letters, digits, _ or -")
    registry = getattr(request.app.state, "cameras", None)
    if camera_id != MOBILE_CAMERA_ID and registry is not None and camera_id not in registry.cameras:
        raise _invalid("unknown camera", camera_id=f"unknown camera {camera_id}")
    if not EVENT_TYPE_RE.match(type):
        raise _invalid("invalid event type", type="lowercase letters, digits and _ only")
    if severity not in SEVERITY_ORDER:
        raise _invalid("invalid severity", severity="|".join(SEVERITY_ORDER))
    note = (note or "").strip()[:1000] or None
    if latitude is not None and not -90 <= latitude <= 90:
        raise _invalid("invalid latitude", latitude="-90…90")
    if longitude is not None and not -180 <= longitude <= 180:
        raise _invalid("invalid longitude", longitude="-180…180")
    if photo.content_type and photo.content_type.lower() not in MOBILE_IMAGE_TYPES:
        raise _invalid("unsupported photo type", photo="JPEG, PNG or WebP")
    jpeg = await photo.read(MAX_PHOTO_BYTES + 1)
    if not jpeg:
        raise _invalid("photo is empty", photo="required")
    if len(jpeg) > MAX_PHOTO_BYTES:
        raise _invalid(f"photo is larger than {MAX_PHOTO_BYTES // (1024 * 1024)} MB", photo="too large")
    statuses = _camera_status(camera_status)
    summary = {s: sum(1 for c in statuses if c["status"] == s) for s in ("online", "degraded", "offline", "connecting", "unknown")}
    extra: dict[str, Any] = {"camera_status": statuses, "camera_status_summary": summary,
                             "device": (device or "").strip()[:120] or None,
                             "location": ({"lat": latitude, "lon": longitude} if latitude is not None and longitude is not None else None)}
    try:
        event = _store(request).create_upload(jpeg, camera_id=camera_id, event_type=type, severity=severity, note=note,
                                              captured_at=_captured_at(captured_at), extra=extra)
    except ValueError:
        raise _invalid("photo could not be decoded", photo="not a readable JPEG/PNG/WebP image") from None
    request.state.audit_target = event["id"]
    request.state.audit_details = {"camera_id": camera_id, "severity": severity, "bytes": len(jpeg),
                                   "camera_status": summary}
    return event


@router.get("/events/{event_id}")
def get_event(event_id: str, request: Request) -> dict[str, Any]:
    return _visible_event(request, event_id)


class EventPatch(BaseModel):
    status: str | None = None
    note: str | None = None


@router.patch("/events/{event_id}")
def patch_event(event_id: str, body: EventPatch, request: Request) -> dict[str, Any]:
    _visible_event(request, event_id)
    try:
        e = _store(request).patch(event_id, body.status, body.note)
    except ValueError as exc:
        raise _invalid(str(exc))
    if not e:
        raise _not_found(event_id)
    return e


@router.get("/events/{event_id}/snapshot")
def event_snapshot(event_id: str, request: Request) -> FileResponse:
    if not EVENT_ID.match(event_id):                       # no path traversal via the id
        raise _not_found(event_id)
    _visible_event(request, event_id)
    path = _store(request).snapshot_path(event_id)
    if not path:
        raise _not_found(event_id)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/events/{event_id}/clip")
def event_clip(event_id: str, request: Request) -> FileResponse:
    """Evidence clip (MP4, HTTP Range supported for seeking). 404 while pending / when unavailable."""
    if not EVENT_ID.match(event_id):                       # no path traversal via the id
        raise _not_found(event_id)
    e = _visible_event(request, event_id)
    path = request.app.state.evidence.clip_path(event_id)
    if not path:
        raise HTTPException(404, detail={"error": {"code": "CLIP_NOT_READY", "message": f"clip {e.get('clip_status')}",
                                                   "details": {"clip_status": e.get("clip_status"), "reason": e.get("clip_reason")}}})
    return FileResponse(path, media_type="video/mp4", filename=f"{event_id}.mp4", content_disposition_type="inline",
                        headers={"Cache-Control": "private, max-age=3600"})


class EvidenceSettingsIn(BaseModel):
    clip_s: float | None = None
    clips_days: float | None = None
    events_days: float | None = None
    min_free_gb: float | None = None


@router.get("/settings/evidence")
def get_evidence_settings(request: Request) -> dict[str, Any]:
    return request.app.state.evidence.status()


@router.put("/settings/evidence")
def put_evidence_settings(body: EvidenceSettingsIn, request: Request) -> dict[str, Any]:
    from .evidence import LIMITS, settings_of
    errors = {k: f"must be {lo:g}–{hi:g}" for k, (lo, hi) in LIMITS.items()
              if (v := getattr(body, k)) is not None and not lo <= v <= hi}
    if errors:
        raise HTTPException(422, detail={"error": {"code": "VALIDATION_ERROR", "message": "invalid evidence settings", "details": {"fields": errors}}})
    settings = request.app.state.metrics.settings
    current = settings_of(settings.load().get("evidence"))
    settings.update(evidence={**current, **{k: v for k, v in body.model_dump().items() if v is not None}})
    return request.app.state.evidence.status()


class SiteSettingsIn(BaseModel):
    timezone: str | None = None


def _site_status(request: Request) -> dict[str, Any]:
    from .events import local_stamp, site_zone, system_zone
    name = request.app.state.metrics.settings.load().get("site_timezone")
    zone, zname = site_zone(name if isinstance(name, str) else None)
    st = local_stamp(time.time(), zone, zname)
    return {"timezone": zname, "tz_abbr": st["tz_abbr"], "utc_offset": st["utc_offset"],
            "source": "setting" if zname == name else "system", "system_timezone": system_zone()[1]}


@router.get("/settings/site")
def get_site_settings(request: Request) -> dict[str, Any]:
    return _site_status(request)


@router.put("/settings/site")
def put_site_settings(body: SiteSettingsIn, request: Request) -> dict[str, Any]:
    from zoneinfo import ZoneInfo
    name = body.timezone.strip() if body.timezone else None
    if name:
        try:
            ZoneInfo(name)
        except Exception:  # noqa: BLE001
            raise HTTPException(422, detail={"error": {"code": "VALIDATION_ERROR", "message": "invalid site time zone", "details": {"fields": {"timezone": "unknown IANA time zone"}}}})
    request.app.state.metrics.settings.update(site_timezone=name)
    request.app.state.events._zone_cache = None
    return _site_status(request)
