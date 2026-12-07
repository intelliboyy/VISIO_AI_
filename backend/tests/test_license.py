"""Demo-edition trial licence: key checks, activation, expiry, tamper, clock rollback, permanent lock, request gate."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app.licensing import LicenseError, LicenseGuard
from app.licensing.state import FileStore, load_merged, seal, unseal
from app.licensing.verify import b64u_encode, parse_key

MID = "test-machine-1"
PRIV = Ed25519PrivateKey.generate()
PUB = b64u_encode(PRIV.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
T0 = 1_800_000_000.0


class Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_key(duration_s: int = 600, valid_until: float = T0 + 86400, edition: str = "demo", kid: str = "k1", priv: Ed25519PrivateKey = PRIV) -> str:
    body = json.dumps({"v": 1, "kid": kid, "site": "Acme", "edition": edition, "duration_s": duration_s, "valid_until": valid_until},
                      sort_keys=True, separators=(",", ":")).encode()
    return f"{b64u_encode(body)}.{b64u_encode(priv.sign(body))}"


def stores(tmp: Path) -> list[FileStore]:
    return [FileStore(tmp / n / "x.dat", n) for n in ("a", "b", "c")]


def guard(tmp: Path, clock: Clock, st=None) -> LicenseGuard:
    return LicenseGuard("demo", PUB, st or stores(tmp), clock=clock, mid=MID)


# ------------------------------------------------------------------ key
def test_valid_key_parses() -> None:
    k = parse_key(make_key(), PUB, "demo", T0)
    assert (k.kid, k.site, k.duration_s) == ("k1", "Acme", 600)


@pytest.mark.parametrize("token,code", [
    ("", "KEY_MALFORMED"), ("abc", "KEY_MALFORMED"), ("a.b.c", "KEY_MALFORMED"), ("!!!.???", "KEY_INVALID"),
])
def test_malformed_keys(token: str, code: str) -> None:
    with pytest.raises(LicenseError) as e:
        parse_key(token, PUB, "demo", T0)
    assert e.value.code == code


def test_bad_signature_wrong_edition_and_expired_window() -> None:
    other = Ed25519PrivateKey.generate()
    with pytest.raises(LicenseError) as e:
        parse_key(make_key(priv=other), PUB, "demo", T0)
    assert e.value.code == "KEY_INVALID"
    with pytest.raises(LicenseError) as e:
        parse_key(make_key(edition="standard"), PUB, "demo", T0)
    assert e.value.code == "KEY_EDITION"
    with pytest.raises(LicenseError) as e:
        parse_key(make_key(valid_until=T0 - 1), PUB, "demo", T0)
    assert e.value.code == "KEY_EXPIRED"
    tampered = make_key().split(".")
    with pytest.raises(LicenseError):
        parse_key(tampered[0][:-2] + "AA." + tampered[1], PUB, "demo", T0)


def test_key_with_whitespace_is_accepted() -> None:
    key = make_key()
    parse_key(f"  {key[:20]}\n{key[20:]} ", PUB, "demo", T0)


# ------------------------------------------------------------------ lifecycle
def test_unactivated_then_active_then_locked(tmp_path: Path) -> None:
    clock = Clock()
    g = guard(tmp_path, clock)
    assert g.state == "unactivated"
    st = g.activate(make_key(600))
    assert st["state"] == "active" and st["seconds_left"] == 600 and st["site"] == "Acme"
    clock.now += 599
    assert g.check() == "active"
    clock.now += 2
    assert g.check() == "locked"
    assert g.status()["reason"] == "expired"


def test_lock_is_written_to_every_copy_and_survives_restart(tmp_path: Path) -> None:
    clock = Clock()
    st = stores(tmp_path)
    g = guard(tmp_path, clock, st)
    g.activate(make_key(60))
    clock.now += 61
    g.tick()
    assert g.is_locked
    for s in st:
        assert unseal(s.read() or "", MID)["locked"] is True
    g2 = LicenseGuard("demo", PUB, st, clock=Clock(T0 - 10_000), mid=MID)     # new process, even with the clock far back
    assert g2.state == "locked"


def test_deleting_copies_does_not_reset_and_missing_copies_are_restored(tmp_path: Path) -> None:
    clock = Clock()
    st = stores(tmp_path)
    g = guard(tmp_path, clock, st)
    g.activate(make_key(600))
    st[0].path.unlink()
    st[1].path.unlink()                                 # only one copy left
    g2 = LicenseGuard("demo", PUB, st, clock=clock, mid=MID)
    assert g2.state == "active"
    assert all(s.read() is not None for s in st)         # restored from the survivor


def test_delete_all_and_reuse_key_is_capped_by_valid_until(tmp_path: Path) -> None:
    clock = Clock()
    st = stores(tmp_path)
    key = make_key(duration_s=7 * 86400, valid_until=T0 + 700)
    g = guard(tmp_path, clock, st)
    g.activate(key)
    for s in st:
        s.path.unlink()                                  # wipe everything, "start over" with the same key
    clock.now += 500
    g2 = LicenseGuard("demo", PUB, st, clock=clock, mid=MID)
    status = g2.activate(key)
    assert status["state"] == "active"
    assert status["seconds_left"] == 200                 # not 7 days: the key's own deadline still wins
    clock.now += 201
    assert g2.check() == "locked"


def test_locked_stays_locked_with_a_fresh_valid_key(tmp_path: Path) -> None:
    clock = Clock()
    g = guard(tmp_path, clock)
    g.activate(make_key(10, kid="a"))
    clock.now += 11
    assert g.check() == "locked"
    with pytest.raises(LicenseError) as e:
        g.activate(make_key(86400, kid="b", valid_until=T0 + 10 * 86400))
    assert e.value.code == "LOCKED"


def test_edited_copy_locks(tmp_path: Path) -> None:
    clock = Clock()
    st = stores(tmp_path)
    g = guard(tmp_path, clock, st)
    g.activate(make_key(600))
    outer = json.loads(st[0].read())
    rec = json.loads(outer["r"])
    rec["expires_at"] += 10**7                           # give myself more time
    st[0].write(json.dumps({"r": json.dumps(rec, sort_keys=True, separators=(",", ":")), "s": outer["s"]}))
    g2 = LicenseGuard("demo", PUB, st, clock=clock, mid=MID)
    assert g2.state == "locked" and g2.status()["reason"] == "tamper"


def test_copy_from_another_pc_fails_signature(tmp_path: Path) -> None:
    clock = Clock()
    other = [FileStore(tmp_path / "o" / "x.dat")]
    LicenseGuard("demo", PUB, other, clock=clock, mid="other-pc").activate(make_key(600))
    mine = [FileStore(tmp_path / "o" / "x.dat")]         # the same file seen from a different machine
    g = LicenseGuard("demo", PUB, mine, clock=clock, mid=MID)
    assert g.state == "locked"


def test_garbage_in_a_copy_locks(tmp_path: Path) -> None:
    clock = Clock()
    st = stores(tmp_path)
    g = guard(tmp_path, clock, st)
    g.activate(make_key(600))
    st[2].write("not json")
    assert LicenseGuard("demo", PUB, st, clock=clock, mid=MID).state == "locked"


def test_clock_set_back_locks(tmp_path: Path) -> None:
    clock = Clock()
    g = guard(tmp_path, clock)
    g.activate(make_key(3600))
    clock.now += 1000
    g.tick()                                             # persists last_seen
    clock.now -= 900                                      # roll the clock back 15 minutes
    assert g.check() == "locked"
    assert g.status()["reason"] == "clock"


def test_small_clock_correction_is_tolerated(tmp_path: Path) -> None:
    clock = Clock()
    g = guard(tmp_path, clock)
    g.activate(make_key(3600))
    clock.now += 100
    g.check()
    clock.now -= 60
    assert g.check() == "active"


def test_clock_back_after_restart_locks(tmp_path: Path) -> None:
    clock = Clock()
    st = stores(tmp_path)
    g = guard(tmp_path, clock, st)
    g.activate(make_key(3600))
    clock.now += 1200
    g.tick()
    g2 = LicenseGuard("demo", PUB, st, clock=Clock(T0 + 10), mid=MID)    # a new process sees an earlier clock
    assert g2.check() == "locked"


def test_hooks_run_once_when_locked(tmp_path: Path) -> None:
    clock = Clock()
    g = guard(tmp_path, clock)
    calls: list[int] = []
    g.add_lock_hook(lambda: calls.append(1))
    g.activate(make_key(30))
    g.tick()
    assert calls == []
    clock.now += 31
    g.tick()
    g.tick()
    assert calls == [1]


def test_standard_edition_is_never_gated(tmp_path: Path) -> None:
    g = LicenseGuard("standard", PUB, [], clock=Clock(), mid=MID)
    assert g.enabled is False and g.check() == "standard" and g.is_locked is False
    with pytest.raises(LicenseError):
        g.activate(make_key())


def test_seal_roundtrip_and_tamper() -> None:
    text = seal({"kid": "x", "locked": False, "kids": ["x"]}, MID)
    assert unseal(text, MID)["kid"] == "x"
    assert unseal(text, "another") is None
    assert load_merged([FileStore(Path("/nonexistent/none.dat"))], MID) == (None, False)


# ------------------------------------------------------------------ request gate
@pytest.fixture()
def demo_client(tmp_path: Path):
    from app.main import app
    clock = Clock(time.time())
    g = LicenseGuard("demo", PUB, stores(tmp_path), clock=clock, mid=MID)
    old = app.state.license
    app.state.license = g
    try:
        with TestClient(app) as client:
            yield client, g, clock
    finally:
        g.stop()
        app.state.license = old


def test_gate_requires_key_then_opens_then_locks(demo_client) -> None:
    client, g, clock = demo_client
    assert client.get("/api/v1/cameras").json()["error"]["code"] == "LICENSE_REQUIRED"
    assert client.get("/api/v1/license/status").json()["state"] == "unactivated"
    assert client.get("/api/v1/auth/status").json()["license"]["state"] == "unactivated"
    bad = client.post("/api/v1/license/activate", json={"key": "nonsense"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "KEY_MALFORMED"
    ok = client.post("/api/v1/license/activate", json={"key": make_key(600, valid_until=clock.now + 3600)})
    assert ok.status_code == 200 and ok.json()["state"] == "active"
    assert client.get("/api/v1/cameras").status_code == 200
    clock.now += 601
    locked = client.get("/api/v1/cameras")
    assert locked.status_code == 403 and locked.json()["error"]["code"] == "LICENSE_LOCKED"
    assert client.get("/api/v1/auth/status").json()["license"]["state"] == "locked"
    again = client.post("/api/v1/license/activate", json={"key": make_key(600, kid="n2", valid_until=clock.now + 3600)})
    assert again.status_code == 409 and again.json()["error"]["code"] == "LOCKED"


def test_gate_blocks_websocket_and_webhook_when_locked(demo_client) -> None:
    client, g, clock = demo_client
    g.activate(make_key(60, valid_until=clock.now + 3600))
    clock.now += 61
    assert g.check() == "locked"
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/v1"):
            pass
    r = client.post("/hooks/whatsapp", content=b"{}")
    assert r.status_code == 403


def test_standard_edition_app_is_not_gated() -> None:
    from app.main import app
    assert app.state.license.enabled is False
    with TestClient(app) as client:
        assert client.get("/api/v1/license/status").json()["state"] == "standard"
        assert client.get("/api/v1/system/health").status_code == 200


def test_gate_with_sign_in_on_activation_endpoints_are_public(demo_client) -> None:
    """Regression: with sign-in enabled, status/activate must work before any user exists."""
    client, g, clock = demo_client
    from app.main import app
    app.state.auth_enabled = True
    try:
        assert client.get("/api/v1/license/status").json()["state"] == "unactivated"
        assert client.get("/api/v1/auth/status").json()["license"]["state"] == "unactivated"
        assert client.get("/api/v1/cameras").json()["error"]["code"] == "LICENSE_REQUIRED"
        ok = client.post("/api/v1/license/activate", json={"key": make_key(600, valid_until=clock.now + 3600)})
        assert ok.status_code == 200
        assert client.get("/api/v1/cameras").json()["error"]["code"] == "SETUP_REQUIRED"      # licence fine, normal sign-in rules apply
        clock.now += 601
        assert client.get("/api/v1/license/status").json()["state"] == "locked"
        assert client.get("/api/v1/cameras").json()["error"]["code"] == "LICENSE_LOCKED"
    finally:
        app.state.auth_enabled = None


# ------------------------------------------------------------------ nothing runs without a licence
def test_services_start_only_after_activation(demo_client) -> None:
    client, g, clock = demo_client
    from app.main import app
    started: list[int] = []
    g.add_start_hook(lambda: started.append(1))
    assert app.state.services_ready is False and started == []
    ok = client.post("/api/v1/license/activate", json={"key": make_key(600, valid_until=clock.now + 3600)})
    assert ok.status_code == 200
    assert app.state.services_ready is True and started == [1]


def test_expired_while_closed_starts_nothing(tmp_path: Path) -> None:
    from app.main import app
    st = stores(tmp_path)
    clock = Clock(time.time())
    LicenseGuard("demo", PUB, st, clock=clock, mid=MID).activate(make_key(60, valid_until=clock.now + 3600))
    clock.now += 3000                                    # app was closed past the end of the trial
    g = LicenseGuard("demo", PUB, st, clock=clock, mid=MID)
    old, app.state.license = app.state.license, g
    try:
        with TestClient(app) as client:
            assert app.state.services_ready is False and g.is_locked
            assert client.get("/api/v1/cameras").json()["error"]["code"] == "LICENSE_LOCKED"
    finally:
        g.stop()
        app.state.license = old


def test_deleting_every_copy_while_running_does_not_reset(tmp_path: Path) -> None:
    st = stores(tmp_path)
    g = guard(tmp_path, Clock(), st)
    g.activate(make_key(600))
    for s in st:
        s.path.unlink()
    g.tick()
    assert g.state == "active" and all(s.read() is not None for s in st)
