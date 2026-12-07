"""Analytics REST API (contract §2 algorithms, §3 sessions, §5 capacity)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .analytics.algorithms import REGISTRY
from .analytics.sessions import SessionError, SessionManager

router = APIRouter(prefix="/api/v1")


def _sessions(request: Request) -> SessionManager:
    return request.app.state.sessions


def _err(exc: SessionError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"error": {"code": exc.code, "message": exc.message, "details": exc.details}})


class SessionCameraIn(BaseModel):
    camera_id: str
    config: dict[str, Any] = Field(default_factory=dict)
    mode: str = "headless"
    priority: int = 3
    target_fps: float | None = None


class CreateSessionIn(BaseModel):
    algorithm_id: str
    name: str | None = None
    scheduler_policy: str = "even"
    cameras: list[SessionCameraIn]

    def dto(self) -> dict[str, Any]:
        return self.model_dump()


@router.get("/algorithms")
def list_algorithms() -> list[dict[str, Any]]:
    return [a.descriptor() for a in REGISTRY.values()]


@router.post("/analytics/validate")
def validate(body: CreateSessionIn, request: Request) -> dict[str, Any]:
    return _sessions(request).validate(body.dto())


@router.post("/analytics/sessions", status_code=201)
async def create_session(body: CreateSessionIn, request: Request) -> dict[str, Any]:
    mgr = _sessions(request)
    try:
        return mgr.to_api(await mgr.create(body.dto()))
    except SessionError as exc:
        raise _err(exc)


@router.get("/analytics/sessions")
def list_sessions(request: Request, include_stopped: bool = True) -> dict[str, Any]:
    mgr = _sessions(request)
    items = [mgr.to_api(s) for s in mgr.sessions.values() if include_stopped or s.active]
    items.sort(key=lambda s: s["created_at"], reverse=True)
    return {"items": items, "next_cursor": None}


@router.get("/analytics/sessions/{session_id}")
def get_session(session_id: str, request: Request) -> dict[str, Any]:
    mgr = _sessions(request)
    try:
        return mgr.to_api(mgr.get(session_id))
    except SessionError as exc:
        raise _err(exc)


@router.post("/analytics/sessions/{session_id}/{action}")
async def session_action(session_id: str, action: str, request: Request) -> dict[str, Any]:
    mgr = _sessions(request)
    handlers = {"pause": mgr.pause, "resume": mgr.resume, "stop": mgr.stop}
    if action not in handlers:
        raise HTTPException(404, detail={"error": {"code": "NOT_FOUND", "message": f"unknown action {action}", "details": {}}})
    try:
        return mgr.to_api(await handlers[action](session_id))
    except SessionError as exc:
        raise _err(exc)


class DisplaySetIn(BaseModel):
    camera_ids: list[str]


@router.put("/analytics/sessions/{session_id}/display-set")
async def put_display_set(session_id: str, body: DisplaySetIn, request: Request) -> dict[str, Any]:
    mgr = _sessions(request)
    try:
        return mgr.to_api(await mgr.set_display_set(session_id, body.camera_ids))
    except SessionError as exc:
        raise _err(exc)


class PriorityIn(BaseModel):
    priority: int


@router.put("/analytics/sessions/{session_id}/cameras/{camera_id}/priority")
async def put_priority(session_id: str, camera_id: str, body: PriorityIn, request: Request) -> dict[str, Any]:
    mgr = _sessions(request)
    try:
        return mgr.to_api(await mgr.set_priority(session_id, camera_id, body.priority))
    except SessionError as exc:
        raise _err(exc)


class ConfigIn(BaseModel):
    config: dict[str, Any]


@router.put("/analytics/sessions/{session_id}/cameras/{camera_id}/config")
async def put_config(session_id: str, camera_id: str, body: ConfigIn, request: Request) -> dict[str, str]:
    try:
        return await _sessions(request).update_camera_config(session_id, camera_id, body.config)
    except SessionError as exc:
        raise _err(exc)


class PatchCamerasIn(BaseModel):
    add: list[SessionCameraIn] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)


@router.patch("/analytics/sessions/{session_id}/cameras")
async def patch_cameras(session_id: str, body: PatchCamerasIn, request: Request) -> dict[str, Any]:
    mgr = _sessions(request)
    try:
        return mgr.to_api(await mgr.patch_cameras(session_id, [c.model_dump() for c in body.add], body.remove))
    except SessionError as exc:
        raise _err(exc)


@router.get("/system/capacity")
def capacity(request: Request) -> dict[str, Any]:
    return _sessions(request).capacity()
