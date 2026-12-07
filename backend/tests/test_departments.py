"""Departments admin API, user assignment, /auth/me fields, audit entries (sign-in ON)."""
from __future__ import annotations

import json
import os

import pytest

from tests.test_security import ADMIN, fast_hashes, login, secured, setup_admin  # noqa: F401  (fixtures)

PW = "long enough 1"


def add_user(client, username, role="viewer", **extra):
    return client.post("/api/v1/users", json={"username": username, "name": username, "role": role, "password": PW, **extra})


def audit_rows(client, action):
    return [r for r in client.get("/api/v1/audit", params={"action": action}).json()["items"]]


def test_store_seeds_once_and_survives_restart(tmp_path):
    from app.security.departments import DepartmentStore
    path = tmp_path / "departments.json"
    store = DepartmentStore(path)
    assert [d["name"] for d in store.list()] == ["Plant head", "Maintenance head", "Safety manager"]
    if os.name == "posix":                    # Windows: no owner-only mode bits (%LOCALAPPDATA% is per-user anyway)
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    for d in store.list():
        store.delete(d["id"])
    assert DepartmentStore(path).list() == []                     # deleting seeds sticks: no re-seeding


def test_crud_validation_and_in_use(secured):
    app, client = secured
    setup_admin(client)
    r = client.get("/api/v1/departments").json()
    assert len(r["items"]) == 3 and any(t["id"] == "ppe_missing" for t in r["event_types"])
    made = client.post("/api/v1/departments", json={"name": "Dept A", "event_types": ["ppe_missing", "talking"], "severity_floor": "medium"})
    assert made.status_code == 201 and made.json()["id"] == "dept-a"
    assert client.post("/api/v1/departments", json={"name": "dept a", "event_types": []}).json()["error"]["code"] == "DEPARTMENT_NAME_TAKEN"
    for bad in ({"name": "", "event_types": []}, {"name": "x" * 41, "event_types": []},
                {"name": "Dept B", "event_types": ["nope"]}, {"name": "Dept B", "event_types": [], "severity_floor": "huge"}):
        resp = client.post("/api/v1/departments", json=bad)
        assert resp.status_code == 422 and resp.json()["error"]["details"]["fields"], bad
    patched = client.patch("/api/v1/departments/dept-a", json={"name": "Dept A2", "severity_floor": None, "event_types": ["sleeping"]})
    assert patched.status_code == 200 and patched.json()["name"] == "Dept A2" and patched.json()["severity_floor"] is None
    assert patched.json()["id"] == "dept-a"                       # id is stable across renames
    assert client.patch("/api/v1/departments/nope", json={"name": "Z"}).status_code == 404
    assert add_user(client, "viewer1", department="dept-a").status_code == 201
    inuse = client.delete("/api/v1/departments/dept-a")
    assert inuse.status_code == 409 and inuse.json()["error"]["code"] == "DEPARTMENT_IN_USE" and inuse.json()["error"]["details"]["users"] == 1
    assert client.patch("/api/v1/users/viewer1", json={"department": None}).json()["department"] is None
    assert client.delete("/api/v1/departments/dept-a").status_code == 204
    assert client.delete("/api/v1/departments/dept-a").status_code == 404
    stored = json.loads((app.state.departments.path).read_text())
    assert "dept-a" not in [d["id"] for d in stored]


def test_user_department_assignment_validation(secured):
    _, client = secured
    setup_admin(client)
    assert add_user(client, "viewer1", department="missing").status_code == 422
    assert add_user(client, "viewer1").json()["department"] is None
    assert client.patch("/api/v1/users/viewer1", json={"department": "missing"}).status_code == 422
    assert client.patch("/api/v1/users/viewer1", json={"department": "safety-manager"}).json()["department"] == "safety-manager"
    assert client.patch("/api/v1/users/viewer1", json={"name": "Renamed"}).json()["department"] == "safety-manager"   # untouched when absent
    assert [u["department"] for u in client.get("/api/v1/users").json()["items"]] == [None, "safety-manager"]


def test_departments_admin_only(secured):
    _, client = secured
    setup_admin(client)
    add_user(client, "viewer1")
    add_user(client, "oper1", "operator")
    for who in ("viewer1", "oper1"):
        assert login(client, who, PW).status_code == 200
        assert client.get("/api/v1/departments").status_code == 403
        assert client.post("/api/v1/departments", json={"name": "Dept A", "event_types": []}).status_code == 403
        assert client.patch("/api/v1/departments/plant-head", json={"name": "X"}).status_code == 403
        assert client.delete("/api/v1/departments/plant-head").status_code == 403


def test_me_fields(secured):
    _, client = secured
    setup_admin(client)
    me = client.get("/api/v1/auth/me").json()
    assert me["allowed_event_types"] is None and me["severity_floor"] is None and me["department"] is None
    add_user(client, "viewer1", department="plant-head")
    add_user(client, "viewer2")
    login(client, "viewer1", PW)
    me = client.get("/api/v1/auth/me").json()
    assert me["department"] == "plant-head" and me["department_name"] == "Plant head" and me["severity_floor"] == "high"
    assert "ppe_missing" in me["allowed_event_types"]
    assert client.get("/api/v1/auth/status").json()["user"]["department_name"] == "Plant head"
    login(client, "viewer2", PW)
    me = client.get("/api/v1/auth/me").json()
    assert me["department"] is None and me["allowed_event_types"] == [] and me["department_name"] is None


def test_audit_entries(secured):
    _, client = secured
    setup_admin(client)
    client.post("/api/v1/departments", json={"name": "Dept A", "event_types": ["talking"]})
    client.patch("/api/v1/departments/dept-a", json={"event_types": ["talking", "sleeping"], "severity_floor": "low"})
    add_user(client, "viewer1")
    client.patch("/api/v1/users/viewer1", json={"department": "dept-a"})
    client.patch("/api/v1/users/viewer1", json={"department": "plant-head"})
    client.delete("/api/v1/departments/dept-a")
    actions = {r["action"] for r in audit_rows(client, "department.")}
    assert actions == {"department.create", "department.update", "department.delete"}
    upd = [r for r in audit_rows(client, "department.update")][0]
    assert upd["target"] == "dept-a" and upd["details"]["severity_floor"] == {"from": None, "to": "low"}
    users = [r for r in audit_rows(client, "user.update")]
    assert users[0]["details"]["department"] == {"from": "dept-a", "to": "plant-head"}
    assert users[1]["details"]["department"] == {"from": None, "to": "dept-a"}


def test_old_users_json_loads_unchanged(tmp_path):
    from app.security.users import UserStore
    p = tmp_path / "users.json"
    p.write_text(json.dumps([{"username": "old", "name": "Old", "role": "viewer", "password_hash": "x", "enabled": True,
                              "token_version": 1, "created_at": 1.0, "last_login_at": None}]))
    assert UserStore(p).get("old").department is None


def test_corrupt_file_is_kept_not_overwritten(tmp_path):
    from app.security.departments import DepartmentStore
    path = tmp_path / "departments.json"
    path.write_text("[{broken json")
    store = DepartmentStore(path)
    assert store.list() == []                                      # nothing re-seeded
    kept = list(tmp_path.glob("departments.json.corrupt*"))
    assert len(kept) == 1 and kept[0].read_text() == "[{broken json"
    store.create("Dept A", ["talking"])                            # a later save writes a new file; the bad one stays
    assert kept[0].read_text() == "[{broken json"
    assert [d["name"] for d in DepartmentStore(path).list()] == ["Dept A"]
    path.write_text('{"not": "a list"}')                           # valid JSON, wrong shape: also kept aside
    DepartmentStore(path)
    assert len(list(tmp_path.glob("departments.json.corrupt*"))) == 2


def test_returned_dicts_are_copies(tmp_path):
    from app.security.departments import DepartmentStore
    store = DepartmentStore(tmp_path / "departments.json")
    dept_id = store.list()[0]["id"]
    store.by_id()[dept_id]["name"] = "Hacked"
    got = store.get(dept_id)
    got.update(name="Hacked")
    got["event_types"].append("talking")
    store.by_id()[dept_id]["event_types"].clear()
    assert store.get(dept_id)["name"] != "Hacked" and "talking" not in store.get(dept_id)["event_types"]
    assert store.get(dept_id)["event_types"]
    updated = store.update(dept_id, {"name": "Renamed"})
    updated["name"] = "Mutated"
    assert store.get(dept_id)["name"] == "Renamed"


def test_email_fields_validation_defaults_and_old_files(secured, tmp_path):
    app, client = secured
    setup_admin(client)
    made = client.post("/api/v1/departments", json={"name": "Dept M", "event_types": ["talking"], "emails": ["Ops@Example.com", "ops@example.com", " b@example.com "],
                                                    "email_enabled": True})
    assert made.status_code == 201 and made.json()["emails"] == ["ops@example.com", "b@example.com"] and made.json()["email_enabled"] is True
    plain = client.post("/api/v1/departments", json={"name": "Dept N", "event_types": []}).json()
    assert plain["emails"] == [] and plain["email_enabled"] is False
    for bad in (["nope"], ["a@b"], ["x@example.com\r\nBcc: y@example.com"], ["Name <a@example.com>"], [f"u{i}@example.com" for i in range(21)]):
        r = client.post("/api/v1/departments", json={"name": "Dept B", "event_types": [], "emails": bad})
        assert r.status_code == 422 and "emails" in r.json()["error"]["details"]["fields"], bad
    ok = client.patch("/api/v1/departments/dept-n", json={"emails": ["z@example.com"], "email_enabled": True}).json()
    assert ok["emails"] == ["z@example.com"] and ok["email_enabled"] is True
    assert client.patch("/api/v1/departments/dept-n", json={"name": "Dept N2"}).json()["emails"] == ["z@example.com"]    # untouched
    assert client.patch("/api/v1/departments/dept-n", json={"emails": ["bad"]}).status_code == 422
    assert len(client.patch("/api/v1/departments/dept-n", json={"emails": [f"u{i}@example.com" for i in range(20)]}).json()["emails"]) == 20
    from app.security.departments import DepartmentStore
    old = tmp_path / "old.json"
    old.write_text(json.dumps([{"id": "legacy", "name": "Legacy", "event_types": ["talking"], "severity_floor": None, "created_at": 1}]))
    legacy = DepartmentStore(old).get("legacy")
    assert legacy["emails"] == [] and legacy["email_enabled"] is False
