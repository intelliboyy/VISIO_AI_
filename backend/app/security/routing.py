"""Which events a user may see (departments). Pure logic, no I/O.

Rules: role `admin` sees everything; any other user sees an event only if they have a department, the event `type` is
in that department's list and `severity >= severity_floor` (info < low < medium < high < critical). No department (or a
deleted one) → nothing. Sign-in disabled or the internal SYSTEM_USER → no filtering.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

SEVERITIES = ("info", "low", "medium", "high", "critical")
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}

# (id, label, group) — every `"type"` a plugin emits (tests/test_routing.py scans the plugin sources).
EVENT_TYPES: list[dict[str, str]] = [
    {"id": i, "label": label, "group": group} for i, label, group in (
        ("restricted_zone_intrusion", "Restricted zone intrusion", "Intrusion"),
        ("fire_detected", "Fire detected", "Fire and smoke"),
        ("smoke_detected", "Smoke detected", "Fire and smoke"),
        ("proximity_warning", "Proximity warning", "Proximity"),
        ("proximity_danger", "Proximity danger", "Proximity"),
        ("ppe_missing", "Protective equipment missing", "Safety and PPE"),
        ("sleeping", "Sleeping", "Safety and PPE"),
        ("posture_suspect_sleeping", "Suspected sleeping posture", "Safety and PPE"),
        ("inactivity_detected", "Inactivity", "Safety and PPE"),
        ("phone_usage", "Phone usage", "Attendance and behaviour"),
        ("phone_in_hand", "Phone in hand", "Attendance and behaviour"),
        ("talking", "Talking", "Attendance and behaviour"),
        ("people_away", "People away from seat", "Attendance and behaviour"),
        ("post_unattended", "Post unattended", "Attendance and behaviour"),
        ("animal_detected", "Animal detected", "Animals"),
        ("count_increment", "Count increment", "Counting"),
        ("manual_event", "Manual event (mobile)", "Manual"),
        ("camera_offline", "Camera offline", "Cameras"),
        ("camera_online", "Camera back online", "Cameras"),
    )
]
EVENT_TYPE_IDS = frozenset(t["id"] for t in EVENT_TYPES)


def _rank(severity: Any) -> int:
    return SEV_RANK.get(str(severity), -1)


def _dept_allows(dept: Mapping[str, Any], event: Mapping[str, Any]) -> bool:
    if event.get("type") not in dept.get("event_types", ()):
        return False
    floor = dept.get("severity_floor")
    return floor is None or _rank(event.get("severity")) >= SEV_RANK.get(floor, 0)


def unrestricted(user: Any) -> bool:
    return user is None or getattr(user, "role", None) == "admin"


def event_visible(user: Any, event: Mapping[str, Any], departments: Mapping[str, Mapping[str, Any]]) -> bool:
    if unrestricted(user):
        return True
    dept = departments.get(getattr(user, "department", None) or "")
    return bool(dept) and _dept_allows(dept, event)


def departments_for(event: Mapping[str, Any], departments: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Names of the departments that receive this event (export column)."""
    return [d["name"] for d in departments.values() if _dept_allows(d, event)]


class Visibility:
    """Callable predicate for one request; `types` / `min_severity` let a store push the filter into a query."""

    def __init__(self, types: frozenset[str], min_severity: str | None) -> None:
        self.types, self.min_severity = types, min_severity

    def __call__(self, event: Mapping[str, Any]) -> bool:
        if event.get("type") not in self.types:
            return False
        return self.min_severity is None or _rank(event.get("severity")) >= SEV_RANK[self.min_severity]


def visible_predicate(request: Any) -> Callable[[dict], bool] | None:
    """None = no filtering (admin, sign-in off, SYSTEM_USER); else a predicate for the caller's department."""
    from .access import SYSTEM_USER, auth_enabled
    app = request.app
    if not auth_enabled(app):
        return None
    user = getattr(request.state, "user", None)
    if user is None or user is SYSTEM_USER or unrestricted(user):
        return None
    dept = app.state.departments.by_id().get(user.department or "")
    if not dept:
        return Visibility(frozenset(), None)
    return Visibility(frozenset(dept["event_types"]), dept.get("severity_floor"))


def access_summary(user: Any, departments: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Fields added to /auth/me: department id/name, allowed_event_types (None = all) and severity_floor."""
    if unrestricted(user):
        return {"department": getattr(user, "department", None), "department_name": None,
                "allowed_event_types": None, "severity_floor": None}
    dept = departments.get(user.department or "")
    return {"department": user.department, "department_name": dept["name"] if dept else None,
            "allowed_event_types": list(dept["event_types"]) if dept else [],
            "severity_floor": dept.get("severity_floor") if dept else None}


class _Both:
    """AND of an existing predicate and a department Visibility; carries the department's push-down hints."""

    def __init__(self, base: Callable[[dict], bool], dept: Visibility) -> None:
        self.base, self.dept = base, dept
        self.types, self.min_severity = dept.types, dept.min_severity

    def __call__(self, event: Mapping[str, Any]) -> bool:
        return self.dept(event) and bool(self.base(event))    # type: ignore[arg-type]


def narrow(base: Callable[[dict], bool] | None, dept: Mapping[str, Any]) -> Callable[[dict], bool]:
    """`base` (the caller's own predicate, or None) AND the rules of `dept` (admin report filter by department)."""
    only = Visibility(frozenset(dept.get("event_types") or ()), dept.get("severity_floor"))
    if base is None:
        return only
    if isinstance(base, Visibility):
        floors = [f for f in (base.min_severity, only.min_severity) if f]
        return Visibility(base.types & only.types, max(floors, key=_rank) if floors else None)
    return _Both(base, only)
