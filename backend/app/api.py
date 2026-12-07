from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/v1")


def _error(status: int, code: str, message: str, **details: Any) -> HTTPException:
    """Contract error envelope: {"error": {"code", "message", "details"}}."""
    return HTTPException(status_code=status, detail={"error": {"code": code, "message": message, "details": details}})


@router.get("/system/health")
def system_health(request: Request) -> dict[str, Any]:
    return build_health(request.app)


def build_health(app: Any) -> dict[str, Any]:
    """`/system/health` per the contract, filled from the latest host sample.

    `gpu` is the device chosen with the GPU picker (contract shape: util_pct, mem_pct, + extras);
    `gpus` lists every detected device. mediamtx/ingest/inference are filled by later tasks.
    """
    metrics = app.state.metrics
    sample = metrics.latest
    return {
        "cpu_pct": sample["cpu_pct"],
        "cpu_avg_pct": sample["cpu_avg_pct"],
        "ram_pct": sample["ram_pct"],
        "gpu": metrics.selected_gpu(),
        "gpus": sample["gpus"],
        "gpu_selected_id": metrics.selected_gpu_id,
        "inference": _inference(app),
        "ingest": app.state.engine.ingest.stats(),
        "mediamtx": app.state.mediamtx.stats(),
        "cameras": app.state.cameras.stats(),
        "disk": sample["disk"],
        "evidence": _evidence_brief(app),
        "ws_clients": app.state.gateway.client_count,
        "capacity": app.state.sessions.capacity(),
        "host": sample["host"],
        "ts": sample["ts"],
    }


def _evidence_brief(app: Any) -> dict[str, Any] | None:
    ev = getattr(app.state, "evidence", None)
    if ev is None:
        return None
    return {"recording_cameras": len(ev.recording), "disk_low": ev.disk_low, "clip_s": ev.settings()["clip_s"]}


def _inference(app: Any) -> dict[str, Any]:
    sched = app.state.engine.scheduler
    from .inference.yolox import loaded_detectors
    return {**sched.latency_ms(), "throughput_fps": round(sched.throughput, 2) if sched.measured else 0.0,
            "measured": sched.measured, "worker_busy_pct": app.state.engine.utilisation_pct(), "models": loaded_detectors(),
            "runtime": _runtime_brief(app)}


def _runtime_brief(app: Any) -> dict[str, Any] | None:
    sel = getattr(app.state, "runtime", None)
    if sel is None:
        return None
    st = sel.status()
    return {k: st.get(k) for k in ("state", "model", "device", "ep", "latency_ms", "target_fps", "meets_target")}


@router.get("/system/gpus")
def list_gpus(request: Request) -> dict[str, Any]:
    metrics = request.app.state.metrics
    return {"items": metrics.latest["gpus"], "selected_id": metrics.selected_gpu_id}


class SelectGpu(BaseModel):
    device_id: str


@router.put("/system/gpus/selected")
def select_gpu(body: SelectGpu, request: Request) -> dict[str, Any]:
    metrics = request.app.state.metrics
    try:
        metrics.select_gpu(body.device_id)
    except KeyError:
        raise _error(404, "NOT_FOUND", f"GPU device {body.device_id} not found", device_id=body.device_id)
    return {"selected_id": metrics.selected_gpu_id, "gpu": metrics.selected_gpu()}


# ====================================================================== cameras (contract §1)
from fastapi import Response  # noqa: E402
from pydantic import Field  # noqa: E402

from .cameras import CameraError, list_media_files, validate_source, webrtc_base  # noqa: E402
from .remote.gateway import REMOTE_SCOPE, remote_camera  # noqa: E402
from .rtsp_url import RecentLinkError, merge_recent_link, normalize_rtsp_url  # noqa: E402
from .probe import VENDOR_PATHS, mask_uri, list_usb_devices, probe_file, probe_rtsp, probe_usb, with_credentials  # noqa: E402


class UsbSource(BaseModel):
    device: str
    width: int | None = None
    height: int | None = None
    fps: int | None = None


class FileSource(BaseModel):
    path: str
    loop: bool = True


class CameraIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=2, max_length=120)
    source_type: str
    source_uri: str | None = None
    sub_uri: str | None = None
    username: str | None = None       # optional: merged into the RTSP URL server-side
    password: str | None = None
    usb: UsbSource | None = None
    file: FileSource | None = None
    group: str | None = None
    area: str | None = None
    tags: list[str] | None = None
    enabled: bool = True
    accept_self_signed: bool = False  # rtsps only: trust this camera's own certificate (pinned on first connect)
    recent_id: str | None = None      # fill the source from the Recent list (the stored link never leaves the server)
    transport: str | None = None      # "tcp" | "udp"; normally decided by the server's own check

    def to_data(self) -> dict[str, Any]:
        data = self.model_dump(exclude={"username", "password", "recent_id"})
        if self.source_type == "rtsp" and self.source_uri:
            data["source_uri"] = with_credentials(normalize_rtsp_url(self.source_uri), self.username, self.password)
            if self.sub_uri:
                data["sub_uri"] = with_credentials(normalize_rtsp_url(self.sub_uri), self.username, self.password)
        return data


class CameraPatch(BaseModel):
    accept_self_signed: bool | None = None
    new_id: str | None = None
    name: str | None = Field(default=None, min_length=2, max_length=120)
    source_type: str | None = None
    source_uri: str | None = None
    sub_uri: str | None = None
    username: str | None = None
    password: str | None = None
    usb: UsbSource | None = None
    file: FileSource | None = None
    group: str | None = None
    area: str | None = None
    tags: list[str] | None = None
    enabled: bool | None = None

    def to_data(self) -> dict[str, Any]:
        data = self.model_dump(exclude_unset=True, exclude={"username", "password"})
        for key in ("source_uri", "sub_uri"):
            if data.get(key):
                data[key] = with_credentials(normalize_rtsp_url(data[key]), self.username, self.password)
        return data


def _registry(request: Request):
    return request.app.state.cameras


def _public(request: Request) -> str:
    return webrtc_base(request.headers.get("x-forwarded-host") or request.headers.get("host"))


def _camera_error(exc: CameraError) -> HTTPException:
    return _error(exc.status, exc.code, exc.message, **exc.details)


@router.get("/cameras")
def list_cameras(request: Request, search: str | None = None, status: str | None = None, source_type: str | None = None,
                 group: str | None = None, limit: int = 100) -> dict[str, Any]:
    reg, base = _registry(request), _public(request)
    items = [reg.to_api(c, base) for c in reg.cameras.values()]
    if search:
        q = search.lower()
        items = [c for c in items if q in f"{c['id']} {c['name']} {c['group']} {c['area']} {' '.join(c['tags'])}".lower()]
    if status:
        items = [c for c in items if c["status"] == status]
    if source_type:
        items = [c for c in items if c["source_type"] == source_type]
    if group:
        items = [c for c in items if c["group"] == group]
    items.sort(key=lambda c: c["id"])
    out = {"items": items[: max(1, min(limit, 500))], "total": len(items), "next_cursor": None}
    if request.scope.get(REMOTE_SCOPE):                      # asked from outside: no addresses of the site's network
        return {**out, "items": [remote_camera(c) for c in out["items"]]}      # (the stats quote error texts: left out)
    return {**out, "stats": reg.stats()}


def _fill_from_recent(body: CameraIn, request: Request) -> dict[str, Any]:
    data = body.to_data()
    if not body.recent_id:
        return data
    entry = request.app.state.recent_sources.resolve(body.recent_id)
    if not entry or entry["kind"] != body.source_type:
        raise _error(404, "NOT_FOUND", "That recent source no longer exists", recent_id=body.recent_id)
    if entry["kind"] == "rtsp":
        # The editor sends the (possibly edited) masked link; the stored login fills in **** only for the same camera.
        sent = body.model_fields_set
        try:
            main = merge_recent_link(body.source_uri if "source_uri" in sent else None, entry["source_uri"], body.username, body.password)
            if "sub_uri" not in sent:
                sub = merge_recent_link(None, entry["sub_uri"], body.username, body.password)
            else:
                sub = merge_recent_link(body.sub_uri, entry["sub_uri"] or entry["source_uri"], body.username, body.password) if body.sub_uri else None
        except RecentLinkError as exc:
            raise _error(422, "VALIDATION_ERROR", str(exc), field="source_uri")
        data |= {"source_uri": main, "sub_uri": sub, "transport": entry["transport"] if main == entry["source_uri"] else "tcp"}
    else:
        data["usb"] = body.usb.model_dump() if body.usb else entry["usb"]
    return data


@router.get("/cameras/recent-sources")
def recent_sources(request: Request) -> dict[str, Any]:
    """Remembered RTSP links and USB devices, masked (admin: the role that can add cameras)."""
    return request.app.state.recent_sources.list_masked()


@router.delete("/cameras/recent-sources/{entry_id}", status_code=204)
def delete_recent_source(entry_id: str, request: Request) -> Response:
    if not request.app.state.recent_sources.remove(entry_id):
        raise _error(404, "NOT_FOUND", "Recent source not found", recent_id=entry_id)
    return Response(status_code=204)


class NormalizeIn(BaseModel):
    uri: str
    username: str | None = None
    password: str | None = None


@router.post("/cameras/normalize-url")
def normalize_url(body: NormalizeIn) -> dict[str, Any]:
    """What the server will actually connect to (masked), for the editor's live preview; same helper as saving uses."""
    from .rtsp_url import over_public_internet
    full = with_credentials(normalize_rtsp_url(body.uri), body.username, body.password)
    return {"uri": mask_uri(full), "valid": bool(re.match(r"^rtsps?://[^\s/]+", full, re.I)), "public_internet": over_public_internet(full),
            "secure": full.lower().startswith("rtsps://")}


@router.get("/cameras/rtsp-help")
def rtsp_help() -> dict[str, Any]:
    """Vendor path hints for the editor's "wrong stream path" help."""
    return {"vendors": VENDOR_PATHS}


@router.post("/cameras", status_code=201)
async def create_camera(body: CameraIn, request: Request) -> dict[str, Any]:
    try:
        cam = await _registry(request).create(_fill_from_recent(body, request))
    except CameraError as exc:
        raise _camera_error(exc)
    request.state.audit_target = cam.id
    return _registry(request).to_api(cam, _public(request))


class BulkIn(BaseModel):
    rows: list[dict[str, Any]]


@router.post("/cameras/bulk")
async def bulk_create(body: BulkIn, request: Request) -> dict[str, Any]:
    created, failed = [], []
    for index, row in enumerate(body.rows):
        try:
            cam = await _registry(request).create(CameraIn(**row).to_data())
            created.append(_registry(request).to_api(cam, _public(request)))
        except CameraError as exc:
            failed.append({"row": index, "error": {"code": exc.code, "message": exc.message}})
        except ValueError as exc:  # pydantic validation
            failed.append({"row": index, "error": {"code": "VALIDATION_ERROR", "message": str(exc).splitlines()[0]}})
    return {"created": created, "failed": failed}


@router.get("/cameras/{camera_id}")
def get_camera(camera_id: str, request: Request) -> dict[str, Any]:
    try:
        return _registry(request).to_api(_registry(request).get(camera_id), _public(request))
    except CameraError as exc:
        raise _camera_error(exc)


@router.patch("/cameras/{camera_id}")
async def update_camera(camera_id: str, body: CameraPatch, request: Request) -> dict[str, Any]:
    try:
        cam = await _registry(request).update(camera_id, body.to_data())
    except CameraError as exc:
        raise _camera_error(exc)
    return _registry(request).to_api(cam, _public(request))


@router.delete("/cameras/{camera_id}", status_code=204)
async def delete_camera(camera_id: str, request: Request) -> Response:
    try:
        cam = _registry(request).get(camera_id)
        await request.app.state.snapshots.drop(cam.id)
        await _registry(request).delete(camera_id)
    except CameraError as exc:
        raise _camera_error(exc)
    return Response(status_code=204)


class TestConnectionIn(BaseModel):
    camera_id: str | None = None      # re-test a registered camera (uses its stored credentials)
    source_type: str = "rtsp"
    source_uri: str | None = None
    sub_uri: str | None = None
    username: str | None = None
    password: str | None = None
    usb: UsbSource | None = None
    file: FileSource | None = None
    accept_self_signed: bool = False


@router.post("/cameras/test-connection")
async def test_connection(body: TestConnectionIn, request: Request) -> dict[str, Any]:
    """Probe a source directly: {ok, resolution, fps, codec, latency_ms, error?, warnings, sub?}."""
    data = body.model_dump()
    if body.camera_id:
        try:
            cam = _registry(request).get(body.camera_id)
        except CameraError as exc:
            raise _camera_error(exc)
        data |= {"source_type": cam.source_type, "usb": cam.usb, "file": cam.file}
        uri, sub = body.source_uri, body.sub_uri
        data["source_uri"] = cam.source_uri if not uri or ":****@" in uri else uri
        data["sub_uri"] = cam.sub_uri if not sub or ":****@" in sub else sub
    if data["source_type"] == "rtsp" and data.get("source_uri"):
        data["source_uri"] = with_credentials(normalize_rtsp_url(data["source_uri"]), body.username, body.password)
        if data.get("sub_uri"):
            data["sub_uri"] = with_credentials(normalize_rtsp_url(data["sub_uri"]), body.username, body.password)
    try:
        source = validate_source(data["source_type"], data.get("source_uri"), data.get("sub_uri"), data.get("usb"), data.get("file"))
    except CameraError as exc:
        return {"ok": False, "error_code": exc.code, "error": exc.message, "resolution": None, "fps": None, "codec": None, "latency_ms": None, "warnings": []}
    if data["source_type"] == "rtsp":
        # In-process RTSP client: the camera password never reaches a command line (ffprobe would show it in `ps`).
        from .source_check import check_rtsp
        res = await check_rtsp(source["source_uri"], source["sub_uri"], accept_self_signed=bool(data.get("accept_self_signed")))
        main = res.main
        result = {"ok": res.ok, "resolution": None, "fps": None, "codec": main.codec if main and main.ok else None,
                  "latency_ms": main.elapsed_ms if main else None, "error": res.error, "error_code": res.error_code,
                  "transport": res.transport, "warnings": []}
        if res.ok and res.transcode_main:
            result["warnings"].append(f"{(main.codec or 'unknown').upper()} cannot be played in browsers; the live wall gets a transcoded H.264 copy.")
        if res.error_code == "STREAM_NOT_FOUND":
            result["vendor_paths"] = VENDOR_PATHS
        if res.ok and source["sub_uri"] and res.sub is None:
            result["warnings"].append("Sub-stream failed; the main stream will be used for tiles.")
        return result
    if data["source_type"] == "usb":
        usb = source["usb"]
        in_use = any(c.source_type == "usb" and c.usb and c.usb["device"] == usb["device"] and c.id != body.camera_id
                     for c in _registry(request).cameras.values())
        result = (await probe_usb(usb["device"], usb["width"], usb["height"], usb["fps"])).to_dict()
        if in_use:
            result["warnings"].append("This device is already registered as another camera; a USB device can only be opened once.")
        return result
    return (await probe_file(source["file"]["path"])).to_dict()


async def _none() -> None:
    return None


@router.get("/cameras/{camera_id}/tile")
async def camera_tile(camera_id: str, request: Request) -> Response:
    return await _jpeg(request, camera_id, tile=True)


@router.get("/cameras/{camera_id}/thumb")
async def camera_thumb(camera_id: str, request: Request) -> Response:
    """Picker thumbnail: cached, cheap, NEVER wakes an on-demand source (USB/file publishers, on-demand main paths).
    Refreshed (≤ once a minute) only from always-on RTSP paths that are already flowing."""
    from .mediamtx import RTSP_URL
    try:
        cam = _registry(request).get(camera_id)
    except CameraError as exc:
        raise _camera_error(exc)
    running = request.app.state.mediamtx.runtime.get(cam.tile_path, {})
    always_on = cam.source_type == "rtsp"                    # tile path of RTSP cameras is always-on (see cameras.py)
    # Capture only from a stream that is ALREADY flowing (always-on RTSP, or an on-demand source someone is watching):
    # reading a ready path starts nothing. Idle on-demand sources (USB/file) get the cached frame only.
    url = f"{RTSP_URL}/{cam.tile_path}" if running.get("ready") and cam.enabled else None
    item = await request.app.state.snapshots.thumb(cam.id, url)
    if item is None:
        raise _error(404, "NO_PREVIEW", f"No preview for {cam.id} yet" + ("" if always_on else " (shown once the camera has been viewed)"))
    ts, jpeg = item
    import time as _time
    return Response(content=jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=30", "X-Thumb-Age": str(int(_time.time() - ts))})


@router.get("/cameras/{camera_id}/snapshot")
async def camera_snapshot(camera_id: str, request: Request) -> Response:
    return await _jpeg(request, camera_id, tile=False)


async def _jpeg(request: Request, camera_id: str, tile: bool) -> Response:
    from .mediamtx import RTSP_URL
    try:
        cam = _registry(request).get(camera_id)
    except CameraError as exc:
        raise _camera_error(exc)
    if not cam.enabled:
        raise _error(409, "CAMERA_DISABLED", f"Camera {cam.id} is disabled")
    service = request.app.state.snapshots
    image = await (service.tile(cam.id, f"{RTSP_URL}/{cam.tile_path}") if tile else service.full(cam.id, f"{RTSP_URL}/{cam.path}"))
    if image is None:
        raise _error(503, "SNAPSHOT_UNAVAILABLE", f"No frame from {cam.id} yet ({cam.status_reason or cam.status})", camera_id=cam.id)
    headers = {"Cache-Control": "no-store"}
    if tile and (age := service.tile_age_s(cam.id)) is not None:
        headers["X-Frame-Age"] = str(age)
    return Response(content=image, media_type="image/jpeg", headers=headers)


@router.get("/usb-devices")
async def usb_devices() -> list[dict[str, Any]]:
    return await asyncio.to_thread(list_usb_devices)


@router.get("/media-files")
def media_files() -> list[dict[str, Any]]:
    return list_media_files()


# ------------------------------------------------------------------ profile (first-run: admin name + organization)
class ProfileIn(BaseModel):
    admin_name: str
    organization: str


def _profile(settings: dict[str, Any]) -> dict[str, Any]:
    p = settings.get("profile") or {}
    name, org = p.get("admin_name"), p.get("organization")
    return {"configured": bool(name and org), "admin_name": name, "organization": org}


@router.get("/profile")
def get_profile(request: Request) -> dict[str, Any]:
    """Shown in the header (organization) and the user menu (admin name). Server-stored: every browser sees it."""
    return _profile(request.app.state.metrics.settings.load())


@router.put("/profile")
def put_profile(body: ProfileIn, request: Request) -> dict[str, Any]:
    name, org = " ".join(body.admin_name.split()), " ".join(body.organization.split())   # trim, collapse spaces
    errors = {k: "required, 1–60 characters" for k, v in (("admin_name", name), ("organization", org)) if not 1 <= len(v) <= 60}
    if errors:
        raise _error(422, "VALIDATION_ERROR", "invalid profile", fields=errors)
    return _profile(request.app.state.metrics.settings.update(profile={"admin_name": name, "organization": org}))


# ------------------------------------------------------------------ detector runtime (automatic hardware + model choice)
class BenchmarkIn(BaseModel):
    target_fps: float | None = None


def _runtime(app: Any) -> dict[str, Any]:
    import onnxruntime as ort
    from .inference.autoselect import DEFAULT_TARGET_FPS, MAX_TARGET, MIN_TARGET
    from .inference.runtime import available_providers
    sel = app.state.runtime
    return {**sel.status(), "configured_target_fps": sel.target_fps(), "default_target_fps": DEFAULT_TARGET_FPS,
            "target_range": [MIN_TARGET, MAX_TARGET], "onnxruntime": ort.__version__, "providers": available_providers()}


@router.get("/system/runtime")
def get_runtime(request: Request) -> dict[str, Any]:
    """Which device and model the detector runs on, and the benchmark behind the choice."""
    return _runtime(request.app)


@router.post("/system/runtime/benchmark", status_code=202)
def rerun_benchmark(body: BenchmarkIn, request: Request) -> dict[str, Any]:
    """Benchmark again (optionally with a new target, which is saved). Analyses keep running on the current detector
    and switch when the new choice is ready. Timings measured while analyses run are lower than on an idle machine."""
    from .inference.autoselect import MAX_TARGET, MIN_TARGET
    app = request.app
    if body.target_fps is not None:
        if not MIN_TARGET <= body.target_fps <= MAX_TARGET:
            raise _error(422, "VALIDATION_ERROR", "invalid target", fields={"target_fps": f"must be {MIN_TARGET:g}..{MAX_TARGET:g}"})
        app.state.metrics.settings.update(detector_target_fps=body.target_fps)
    if not app.state.runtime.start(force=True, target=body.target_fps):
        raise _error(409, "BENCHMARK_RUNNING", "a benchmark is already running")
    return _runtime(app)
