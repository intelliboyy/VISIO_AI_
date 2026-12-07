"""Department routing: pure visibility rules and the event-type catalogue (checked against the plugin sources)."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.analytics.algorithms_fire_smoke import KINDS
from app.analytics.algorithms_proximity import LEVELS
from app.security.departments import DepartmentStore
from app.security.routing import EVENT_TYPE_IDS, EVENT_TYPES, SEVERITIES, departments_for, event_visible, Visibility

ANALYTICS = Path(__file__).resolve().parents[1] / "app" / "analytics"
JSON_SCHEMA_TYPES = {"object", "array", "number", "string", "boolean", "integer", "null"}


def emitted_types() -> set[str]:
    found: set[str] = set()
    for src in ANALYTICS.glob("*.py"):
        text = src.read_text()
        for m in re.finditer(r'"type": (f?)"([a-z_{}.]+)"', text):
            is_f, value = m.groups()
            if not is_f and value in JSON_SCHEMA_TYPES:
                continue
            if is_f:
                if value == "{r.kind}_detected":
                    found |= {f"{k}_detected" for k in KINDS}
                elif value == "proximity_{level}":
                    found |= {f"proximity_{lv}" for lv in LEVELS}
                else:
                    pytest.fail(f"{src.name}: unexpanded f-string event type {value!r}; teach emitted_types() about it")
            else:
                found.add(value)
        found |= set(re.findall(r'self\._created\(state, "([a-z_]+)"', text))
    return found


def test_catalogue_covers_every_plugin_event_type():
    emitted = emitted_types()
    assert {"restricted_zone_intrusion", "ppe_missing", "fire_detected", "proximity_danger", "count_increment"} <= emitted
    missing = emitted - EVENT_TYPE_IDS
    assert not missing, f"event types emitted by plugins but not in routing.EVENT_TYPES: {sorted(missing)}"
    assert len(EVENT_TYPE_IDS) == len(EVENT_TYPES)               # ids unique
    assert all(t["label"] and t["group"] for t in EVENT_TYPES)


@pytest.fixture()
def depts(tmp_path):
    return DepartmentStore(tmp_path / "departments.json").by_id()


def user(role="viewer", department=None):
    return SimpleNamespace(username="u", role=role, department=department)


def ev(type_, severity="high"):
    return {"id": "EVT-1", "type": type_, "severity": severity}


def test_seeds_exist(depts):
    assert set(depts) == {"plant-head", "maintenance-head", "safety-manager"}
    assert depts["plant-head"]["severity_floor"] == "high" and "ppe_missing" in depts["plant-head"]["event_types"]


@pytest.mark.parametrize("severity", SEVERITIES)
@pytest.mark.parametrize("type_", sorted(EVENT_TYPE_IDS))
def test_visibility_matrix(depts, type_, severity):
    e = ev(type_, severity)
    assert event_visible(user("admin"), e, depts)                                    # admin: everything
    assert event_visible(None, e, depts)                                             # auth off: no user
    assert not event_visible(user("viewer"), e, depts)                               # no department → nothing
    assert not event_visible(user("operator", "deleted-dept"), e, depts)             # deleted department → nothing
    for dept_id, d in depts.items():
        floor = d["severity_floor"]
        expected = type_ in d["event_types"] and (floor is None or SEVERITIES.index(severity) >= SEVERITIES.index(floor))
        assert event_visible(user("viewer", dept_id), e, depts) is expected, (dept_id, type_, severity)
        assert event_visible(user("operator", dept_id), e, depts) is expected         # role does not matter


def test_floor_boundary_and_unknown_severity(depts):
    plant = user("viewer", "plant-head")
    assert not event_visible(plant, ev("ppe_missing", "medium"), depts)
    assert event_visible(plant, ev("ppe_missing", "high"), depts)
    assert event_visible(plant, ev("ppe_missing", "critical"), depts)
    assert not event_visible(plant, {"type": "ppe_missing"}, depts)                  # no severity: below a floor
    assert event_visible(user("viewer", "safety-manager"), {"type": "ppe_missing"}, depts)   # no floor: shown


def test_departments_for_lists_names(depts):
    assert departments_for(ev("fire_detected", "high"), depts) == ["Plant head", "Maintenance head"]
    assert departments_for(ev("fire_detected", "low"), depts) == ["Maintenance head"]
    assert departments_for(ev("count_increment"), depts) == []


def test_visibility_predicate_object():
    p = Visibility(frozenset({"ppe_missing"}), "high")
    assert p(ev("ppe_missing", "critical")) and not p(ev("ppe_missing", "low")) and not p(ev("talking", "critical"))
    none = Visibility(frozenset(), None)
    assert not none(ev("ppe_missing")) and none.types == frozenset() and none.min_severity is None
