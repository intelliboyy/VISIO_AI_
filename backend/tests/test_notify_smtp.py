"""SMTP settings API (admin only), password handling, test mail against a fake SMTP server."""
from __future__ import annotations

import json
import ssl

import pytest

from app import notify
from app.security import crypto
from tests import fake_smtp
from tests.test_security import ADMIN, fast_hashes, login, secured, setup_admin  # noqa: F401  (fixtures)

PW = "long enough 1"
SMTP_PASSWORD = "s3cret-smtp-pw"
BASE = {"enabled": True, "host": "127.0.0.1", "port": 2525, "security": "none", "username": "", "password": None,
        "from_address": "vms@example.com", "from_name": "VMS", "public_url": "https://vms.example.com/", "attach_snapshot": True}


@pytest.fixture(autouse=True)
def fresh_limit():
    from app.security.access import notify_test_limit
    notify_test_limit._hits.clear()


def put(client, **over):
    return client.put("/api/v1/settings/notifications", json={**BASE, **over})


def stored(app):
    return json.loads(app.state.metrics.settings.path.read_text())["notifications"]


# ------------------------------------------------------------------ settings
def test_defaults_roundtrip_and_password_never_returned(secured):
    app, client = secured
    setup_admin(client)
    first = client.get("/api/v1/settings/notifications").json()
    assert first["enabled"] is False and first["password_set"] is False and "password_enc" not in first
    r = put(client, password=SMTP_PASSWORD, username="mailer")
    assert r.status_code == 200 and r.json()["password_set"] is True
    assert r.json()["public_url"] == "https://vms.example.com"                         # trailing slash dropped
    for body in (r.text, client.get("/api/v1/settings/notifications").text):
        assert SMTP_PASSWORD not in body and "password_enc" not in body
    raw = app.state.metrics.settings.path.read_text()
    assert SMTP_PASSWORD not in raw and stored(app)["password_enc"].startswith("enc:v1:")
    assert crypto.decrypt(stored(app)["password_enc"], crypto.SMTP) == SMTP_PASSWORD
    with pytest.raises(ValueError):                                                      # the camera key does not open it
        crypto.decrypt(stored(app)["password_enc"], crypto.CAMERA)
    put(client, password=None)                                                           # null = keep
    assert client.get("/api/v1/settings/notifications").json()["password_set"] is True
    put(client, password="")                                                             # "" = clear
    assert client.get("/api/v1/settings/notifications").json()["password_set"] is False
    audit = [a for a in client.get("/api/v1/audit", params={"action": "settings.update"}).json()["items"]]
    assert audit and SMTP_PASSWORD not in json.dumps(audit)


@pytest.mark.parametrize("over, field", [
    ({"host": ""}, "host"), ({"port": 0}, "port"), ({"port": 70000}, "port"), ({"port": "25"}, "port"), ({"port": True}, "port"),
    ({"security": "tls"}, "security"), ({"from_address": "nope"}, "from_address"), ({"from_address": "a@b"}, "from_address"),
    ({"from_address": "Name <a@b.example>"}, "from_address"), ({"from_address": ""}, "from_address"),
    ({"from_name": "A\r\nBcc: x@example.com"}, "from_name"), ({"host": "h\nx"}, "host"), ({"username": "u\r"}, "username"),
    ({"password": "p\nq"}, "password"), ({"public_url": "ftp://x.example"}, "public_url"), ({"public_url": "javascript:alert(1)"}, "public_url"),
    ({"public_url": "https://a b.example"}, "public_url"), ({"enabled": "yes"}, "enabled"), ({"attach_snapshot": 1}, "attach_snapshot"),
])
def test_validation_rejects(secured, over, field):
    _, client = secured
    setup_admin(client)
    r = put(client, **over)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR" and field in r.json()["error"]["details"]["fields"], r.text


def test_disabled_settings_may_be_incomplete(secured):
    _, client = secured
    setup_admin(client)
    assert put(client, enabled=False, host="", from_address="").status_code == 200


def test_admin_only(secured):
    _, client = secured
    setup_admin(client)
    client.post("/api/v1/users", json={"username": "op1", "name": "op1", "role": "operator", "password": PW})
    login(client, "op1", PW)
    for method, path, body in (("GET", "/api/v1/settings/notifications", None), ("PUT", "/api/v1/settings/notifications", BASE),
                               ("POST", "/api/v1/settings/notifications/test", {"to": "a@example.com"}),
                               ("GET", "/api/v1/notifications/outbox", None)):
        r = client.request(method, path, json=body)
        assert r.status_code == 403, (method, path)


# ------------------------------------------------------------------ test mail
def configure(client, server, **over):
    assert put(client, port=server.port, **over).status_code == 200


def test_send_test_mail_plain(secured):
    app, client = secured
    setup_admin(client)
    with fake_smtp.FakeSMTP() as server:
        configure(client, server)
        r = client.post("/api/v1/settings/notifications/test", json={"to": "Ops@Example.com"})
    assert r.json() == {"ok": True, "error": None}
    got = server.messages[0]
    assert got["to"] == ["ops@example.com"] and got["from"] == "vms@example.com" and got["tls"] is False
    assert "Test e-mail" in got["msg"]["Subject"]
    rows = client.get("/api/v1/audit", params={"action": "notify.test"}).json()["items"]
    assert rows and rows[0]["details"] == {"recipient_domain": "example.com"} and "ops" not in json.dumps(rows[0])


def test_auth_failure_and_success_without_leaking_password(secured):
    _, client = secured
    setup_admin(client)
    with fake_smtp.FakeSMTP(credentials=("mailer", SMTP_PASSWORD)) as server:
        configure(client, server, username="mailer", password="wrong-password-123")
        bad = client.post("/api/v1/settings/notifications/test", json={"to": "ops@example.com"}).json()
        assert bad["ok"] is False and "535" in bad["error"] and "wrong-password-123" not in bad["error"]
        configure(client, server, username="mailer", password=SMTP_PASSWORD)
        assert client.post("/api/v1/settings/notifications/test", json={"to": "ops@example.com"}).json()["ok"] is True
    assert server.messages


def test_connection_refused_reports_error(secured):
    _, client = secured
    setup_admin(client)
    with fake_smtp.FakeSMTP() as server:
        port = server.port
    put(client, port=port)
    r = client.post("/api/v1/settings/notifications/test", json={"to": "ops@example.com"}).json()
    assert r["ok"] is False and r["error"]


def test_test_endpoint_validates_and_rate_limits(secured):
    _, client = secured
    setup_admin(client)
    assert client.post("/api/v1/settings/notifications/test", json={"to": "x\r\nBcc: a@example.com"}).status_code == 422
    assert client.post("/api/v1/settings/notifications/test", json={}).status_code == 422
    codes = [client.post("/api/v1/settings/notifications/test", json={"to": "ops@example.com"}).status_code for _ in range(6)]
    assert codes == [200] * 3 + [429] * 3                       # the two rejected requests above count towards the 5 per minute


# ------------------------------------------------------------------ TLS (certificate verification stays ON)
@pytest.fixture()
def certs(tmp_path):
    return fake_smtp.make_cert(tmp_path)


def cfg_for(server, security, **over):
    return {**notify.DEFAULTS, "enabled": True, "host": "127.0.0.1", "port": server.port, "security": security,
            "from_address": "vms@example.com", **over}


def test_starttls_untrusted_certificate_is_refused(certs):
    with fake_smtp.FakeSMTP(ssl_context=fake_smtp.server_context(*certs)) as server:
        r = notify.send_test(cfg_for(server, "starttls"), "ops@example.com")
    assert r["ok"] is False and "CERTIFICATE_VERIFY_FAILED" in r["error"] and not server.messages


def test_starttls_trusted_certificate_delivers_over_tls(certs, monkeypatch):
    monkeypatch.setattr(notify.ssl, "create_default_context", lambda: fake_smtp.trusting_context(certs[0]))
    with fake_smtp.FakeSMTP(ssl_context=fake_smtp.server_context(*certs), credentials=("u", "p")) as server:
        cfg = cfg_for(server, "starttls", username="u", password_enc=crypto.encrypt("p", crypto.SMTP))
        assert notify.send_test(cfg, "ops@example.com") == {"ok": True, "error": None}
    assert server.messages[0]["tls"] is True and "STARTTLS" in server.commands


def test_implicit_ssl(certs, monkeypatch):
    monkeypatch.setattr(notify.ssl, "create_default_context", lambda: fake_smtp.trusting_context(certs[0]))
    with fake_smtp.FakeSMTP(ssl_context=fake_smtp.server_context(*certs), implicit_tls=True) as server:
        assert notify.send_test(cfg_for(server, "ssl"), "ops@example.com")["ok"] is True
    assert server.messages


def test_default_context_verifies_certificates():
    ctx = ssl.create_default_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
