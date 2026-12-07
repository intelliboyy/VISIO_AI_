"""E-mail notifications for departments: SMTP settings, message building, the outbox and its sender thread.

Event path: `Notifier.on_event_created(event)` only INSERTs outbox rows (SQLite `<data>/notify.db`, WAL) and returns; it never
raises. A single background thread sends due rows, retries with backoff (1, 5, 15, 60, 180 min, then `failed`), collects
event floods into one digest per department and deletes rows older than 30 days. Standard library only.

Settings live in settings.json under `"notifications"`; the SMTP password is stored encrypted (security/crypto.py, purpose
`smtp-credentials`) and is never returned, logged or put into an error text.
"""
from __future__ import annotations

import html
import json
import logging
import smtplib
import sqlite3
import ssl
import threading
import time
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from .security import crypto
from .security.mailaddr import has_control_chars, normalize_email
from .security.routing import EVENT_TYPES, _dept_allows

log = logging.getLogger("notify")

SECURITY_MODES = ("starttls", "ssl", "none")
STATUSES = ("pending", "sent", "failed", "skipped")
DEFAULTS: dict[str, Any] = {"enabled": False, "host": "", "port": 587, "security": "starttls", "username": "", "password_enc": "",
                            "from_address": "", "from_name": "", "public_url": "", "attach_snapshot": True}
SUBJECT_PREFIX = "[Visio-IT VMS]"
SUBJECT_MAX = 200
SMTP_TIMEOUT_S = 15.0
BACKOFF_MIN = (1, 5, 15, 60, 180)            # delay after failed attempt 1..5; the 6th failure ends in `failed`
FLOOD_MAILS, FLOOD_WINDOW_S = 10, 600        # more than 10 mails in 10 minutes → one digest at the end of the window
RETENTION_S, PURGE_EVERY_S = 30 * 86400, 3600
SNAPSHOT_MAX_BYTES = 2 * 1024 * 1024
DIGEST_KEEP = 500                            # events listed in one digest (the count stays exact)
TYPE_LABEL = {t["id"]: t["label"] for t in EVENT_TYPES}


# ------------------------------------------------------------------ settings
class NotifyError(ValueError):
    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("invalid notification settings")
        self.fields = fields


def config(raw: Any) -> dict[str, Any]:
    """Stored settings merged over the defaults (unknown keys dropped)."""
    cfg = dict(DEFAULTS)
    if isinstance(raw, Mapping):
        cfg.update({k: raw[k] for k in DEFAULTS if k in raw})
    return cfg


def public(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """What GET returns: everything but the password, plus `password_set`."""
    out = {k: v for k, v in cfg.items() if k != "password_enc"}
    out["password_set"] = bool(cfg.get("password_enc"))
    return out


def configured(cfg: Mapping[str, Any]) -> str | None:
    """None when mail can be sent, else why not."""
    if not cfg.get("enabled"):
        return "e-mail notifications are disabled"
    if not cfg.get("host") or not cfg.get("from_address"):
        return "SMTP host or sender address not configured"
    return None


def _text(body: Mapping[str, Any], key: str, errors: dict[str, str], current: Mapping[str, Any], max_len: int) -> str:
    value = body.get(key, current.get(key, ""))
    if value is None:
        value = ""
    if not isinstance(value, str):
        errors[key] = "must be text"
        return ""
    if has_control_chars(value):
        errors[key] = "line breaks and control characters are not allowed"
    value = value.strip()
    if len(value) > max_len:
        errors.setdefault(key, f"at most {max_len} characters")
    return value


def validate_settings(body: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """The new stored settings from a PUT body (missing keys keep their value; `password`: null/absent = keep, "" = clear).
    Raises NotifyError(fields)."""
    errors: dict[str, str] = {}
    cur = config(current)
    out = dict(cur)
    enabled = body.get("enabled", cur["enabled"])
    if not isinstance(enabled, bool):
        errors["enabled"] = "must be true or false"
    attach = body.get("attach_snapshot", cur["attach_snapshot"])
    if not isinstance(attach, bool):
        errors["attach_snapshot"] = "must be true or false"
    host = _text(body, "host", errors, cur, 253)
    if "host" not in errors and host and not all(c.isalnum() or c in ".-_:[]" for c in host):
        errors["host"] = "not a valid host name or address"
    port = body.get("port", cur["port"])
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        errors["port"] = "must be a whole number from 1 to 65535"
    security = body.get("security", cur["security"])
    if security not in SECURITY_MODES:
        errors["security"] = f"must be one of {', '.join(SECURITY_MODES)}"
    username = _text(body, "username", errors, cur, 256)
    from_name = _text(body, "from_name", errors, cur, 100)
    from_address = _text(body, "from_address", errors, cur, 254)
    if "from_address" not in errors and from_address and normalize_email(from_address) is None:
        errors["from_address"] = "not a valid e-mail address"
    public_url = _text(body, "public_url", errors, cur, 300).rstrip("/")
    if "public_url" not in errors and public_url:
        parts = urlsplit(public_url)
        if parts.scheme not in ("http", "https") or not parts.netloc or any(c.isspace() for c in public_url):
            errors["public_url"] = "must be an http(s) address such as https://vms.example.com"
    if enabled is True and not host and "host" not in errors:
        errors["host"] = "required when notifications are enabled"
    if enabled is True and not from_address and "from_address" not in errors:
        errors["from_address"] = "required when notifications are enabled"
    password = body.get("password")
    if password is not None:
        if not isinstance(password, str):
            errors["password"] = "must be text"
        elif has_control_chars(password):
            errors["password"] = "line breaks and control characters are not allowed"
        elif len(password) > 256:
            errors["password"] = "at most 256 characters"
    if errors:
        raise NotifyError(errors)
    out.update(enabled=enabled, host=host, port=port, security=security, username=username, from_name=from_name,
               from_address=from_address.lower(), public_url=public_url, attach_snapshot=attach)
    if password is not None:
        out["password_enc"] = crypto.encrypt(password, crypto.SMTP) or ""
    return out


# ------------------------------------------------------------------ SMTP
def _scrub(text: str, secret: str | None) -> str:
    if secret:
        text = text.replace(secret, "***")
    return " ".join(text.split())[:300]


def smtp_error_text(exc: BaseException, password: str | None) -> str:
    """One line describing a failed delivery; the password never appears in it."""
    detail = exc.smtp_error.decode(errors="replace") if isinstance(getattr(exc, "smtp_error", None), bytes) else str(exc)
    code = getattr(exc, "smtp_code", None)
    return _scrub(f"{type(exc).__name__}{f' {code}' if code else ''}: {detail}", password)


def smtp_send(cfg: Mapping[str, Any], password: str | None, msg: EmailMessage, recipients: list[str],
              timeout: float = SMTP_TIMEOUT_S) -> None:
    """Deliver `msg` to `recipients`. TLS certificates are verified (ssl.create_default_context)."""
    host, port, mode = cfg["host"], int(cfg["port"]), cfg["security"]
    context = ssl.create_default_context() if mode in ("starttls", "ssl") else None
    client = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context) if mode == "ssl" else smtplib.SMTP(host, port, timeout=timeout)
    try:
        client.ehlo()
        if mode == "starttls":
            client.starttls(context=context)
            client.ehlo()
        if cfg.get("username"):
            client.login(cfg["username"], password or "")
        client.send_message(msg, from_addr=cfg["from_address"], to_addrs=recipients)
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001 — the connection may already be gone
            client.close()


def _password(cfg: Mapping[str, Any]) -> str | None:
    return crypto.decrypt(cfg.get("password_enc") or None, crypto.SMTP)


def send_test(cfg: Mapping[str, Any], to: str, sender: Callable[..., None] = smtp_send) -> dict[str, Any]:
    """Send one test mail now. Returns {ok, error}; the error never contains the password."""
    password = None
    try:
        password = _password(cfg)
        if why := configured({**cfg, "enabled": True}):
            return {"ok": False, "error": why}
        msg = new_message(cfg, [to], f"{SUBJECT_PREFIX} Test e-mail",
                          "This is a test message from Visio-IT VMS. If you can read it, e-mail notifications are working.")
        sender(cfg, password, msg, [to], SMTP_TIMEOUT_S)
        return {"ok": True, "error": None}
    except Exception as exc:  # noqa: BLE001 — every failure is reported to the admin, not raised
        return {"ok": False, "error": smtp_error_text(exc, password)}


# ------------------------------------------------------------------ messages
def one_line(value: Any, limit: int = 200) -> str:
    """Single-line text for headers and table cells: whitespace and control characters collapse to one space."""
    text = "".join(" " if c.isspace() or ord(c) < 32 or ord(c) == 127 else c for c in str(value if value is not None else ""))
    return " ".join(text.split())[:limit]


def new_message(cfg: Mapping[str, Any], recipients: list[str], subject: str, text: str, html_body: str | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = one_line(subject, SUBJECT_MAX)
    msg["From"] = formataddr((one_line(cfg.get("from_name"), 100), cfg["from_address"])) if cfg.get("from_name") else cfg["from_address"]
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=cfg["from_address"].rsplit("@", 1)[-1])
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    return msg


def event_summary(event: Mapping[str, Any], camera_name: str) -> dict[str, Any]:
    """The few event fields a mail needs (stored in the outbox row, so sending does not depend on the event store)."""
    payload = event.get("payload") or {}
    return {"id": event.get("id"), "type": event.get("type"), "severity": event.get("severity"),
            "camera_id": event.get("camera_id"), "camera_name": camera_name,
            "zone": payload.get("zone_name") or event.get("zone_id") or "",
            "local_date": event.get("local_date"), "local_time": event.get("local_time"),
            "tz": event.get("tz"), "tz_abbr": event.get("tz_abbr")}


def _stamp(s: Mapping[str, Any], seconds: bool = False) -> str:
    t = str(s.get("local_time") or "")
    return f"{s.get('local_date') or ''} {t if seconds else t[:5]} {s.get('tz_abbr') or ''}".strip()


def _label(s: Mapping[str, Any]) -> str:
    return TYPE_LABEL.get(s.get("type") or "", str(s.get("type") or "event"))


def event_subject(s: Mapping[str, Any]) -> str:
    return one_line(f"{SUBJECT_PREFIX} {str(s.get('severity') or '').upper()} · {_label(s)} · {one_line(s.get('camera_name') or s.get('camera_id'))}"
                    f" · {_stamp(s)}", SUBJECT_MAX)


def _link(cfg: Mapping[str, Any], event_id: Any) -> str | None:
    return f"{cfg['public_url']}/?event={event_id}" if cfg.get("public_url") and event_id else None


def build_event_message(cfg: Mapping[str, Any], recipients: list[str], s: Mapping[str, Any], dept_name: str,
                        snapshot: bytes | None) -> EmailMessage:
    link = _link(cfg, s.get("id"))
    rows = [("Severity", str(s.get("severity") or "").upper()), ("Event", _label(s)),
            ("Camera", f"{one_line(s.get('camera_name'))} ({one_line(s.get('camera_id'))})"), ("Zone", one_line(s.get("zone")) or "-"),
            ("Time", f"{_stamp(s, True)} ({one_line(s.get('tz'))})"), ("Event ID", one_line(s.get("id")))]
    if link:
        rows.append(("Link", link))
    because = f"You receive this because you are in {one_line(dept_name)}."
    text = "\n".join(f"{k}: {v}" for k, v in rows) + f"\n\n{because}\n"
    cells = "".join(f"<tr><th align=\"left\">{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in rows if k != "Link")
    if link:
        cells += f"<tr><th align=\"left\">Link</th><td><a href=\"{html.escape(link, quote=True)}\">{html.escape(link)}</a></td></tr>"
    page = f"<html><body><table cellpadding=\"4\">{cells}</table><p>{html.escape(because)}</p></body></html>"
    msg = new_message(cfg, recipients, event_subject(s), text, page)
    if snapshot:
        msg.add_attachment(snapshot, maintype="image", subtype="jpeg", filename=f"{one_line(s.get('id')) or 'event'}.jpg")
    return msg


def digest_subject(total: int, dept_name: str) -> str:
    return one_line(f"{SUBJECT_PREFIX} {total} more events · {dept_name}", SUBJECT_MAX)


def build_digest_message(cfg: Mapping[str, Any], recipients: list[str], payload: Mapping[str, Any]) -> EmailMessage:
    events, total, dept_name = payload.get("events") or [], int(payload.get("total") or 0), payload.get("department_name") or ""
    because = f"You receive this because you are in {one_line(dept_name)}. Further events in this period were collected into this message."
    lines, trs = [], []
    for s in events:
        cols = [_stamp(s, True), str(s.get("severity") or "").upper(), _label(s), one_line(s.get("camera_name") or s.get("camera_id")),
                one_line(s.get("zone")) or "-", one_line(s.get("id"))]
        lines.append(" | ".join(cols))
        link = _link(cfg, s.get("id"))
        last = f"<a href=\"{html.escape(link, quote=True)}\">{html.escape(cols[5])}</a>" if link else html.escape(cols[5])
        trs.append("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in cols[:5]) + f"<td>{last}</td></tr>")
    more = f"\n... and {total - len(events)} more not listed" if total > len(events) else ""
    text = f"{total} more events:\n\n" + "\n".join(lines) + more + f"\n\n{because}\n"
    head = "".join(f"<th align=\"left\">{h}</th>" for h in ("Time", "Severity", "Event", "Camera", "Zone", "ID"))
    page = (f"<html><body><p>{total} more events:</p><table cellpadding=\"4\"><tr>{head}</tr>{''.join(trs)}</table>"
            f"<p>{html.escape(because)}</p></body></html>")
    return new_message(cfg, recipients, digest_subject(total, dept_name), text, page)


# ------------------------------------------------------------------ outbox + sender
SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL, event_id TEXT, department_id TEXT NOT NULL,
  recipients TEXT NOT NULL, subject TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  next_try_at REAL, last_error TEXT, sent_at REAL, kind TEXT NOT NULL DEFAULT 'single', payload TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(status, next_try_at);
CREATE INDEX IF NOT EXISTS outbox_dept ON outbox(department_id, kind, created_at);
CREATE INDEX IF NOT EXISTS outbox_created ON outbox(created_at);
"""
COLUMNS = "id, created_at, event_id, department_id, recipients, subject, status, attempts, next_try_at, last_error, sent_at, kind, payload"


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else None


def _public_row(r: tuple) -> dict[str, Any]:
    return {"id": r[0], "created_at": _iso(r[1]), "event_id": r[2], "department_id": r[3], "recipients": json.loads(r[4]), "subject": r[5],
            "status": r[6], "attempts": r[7], "next_try_at": _iso(r[8]), "last_error": r[9], "sent_at": _iso(r[10]), "kind": r[11]}


class Notifier:
    def __init__(self, db_path: Path, get_settings: Callable[[], Any], get_departments: Callable[[], list[dict[str, Any]]],
                 camera_name: Callable[[str], str] = lambda cid: "", snapshot_path: Callable[[str], Path | None] = lambda eid: None,
                 clock: Callable[[], float] = time.time, sender: Callable[..., None] = smtp_send, poll_s: float = 5.0) -> None:
        self.get_settings, self.get_departments, self.camera_name, self.snapshot_path = get_settings, get_departments, camera_name, snapshot_path
        self.clock, self.sender, self.poll_s = clock, sender, poll_s
        self._lock = threading.Lock()
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._last_purge = 0.0
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None, timeout=30)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)

    # ---------- lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="notify-sender", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                log.warning("notification sender did not stop within %.0f s", timeout)
                return
        with self._lock:
            self._db.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 — the sender must outlive any single failure
                log.exception("notification sender iteration failed")
            self._wake.wait(self.poll_s)
            self._wake.clear()

    # ---------- event hook (cheap, never raises)
    def on_event_created(self, event: Mapping[str, Any]) -> None:
        try:
            cfg = config(self.get_settings())
            skip = configured(cfg)
            now, inserted = self.clock(), False
            summary: dict[str, Any] | None = None
            work: list[tuple[Mapping[str, Any], list[str], str | None]] = []
            for dept in self.get_departments():
                if not dept.get("email_enabled") or not _dept_allows(dept, event):
                    continue
                if summary is None:
                    summary = event_summary(event, self.camera_name(str(event.get("camera_id") or "")))
                recipients = list(dept.get("emails") or [])
                reason = skip or (None if recipients else "department has no recipients")
                work.append((dept, recipients, reason))
                inserted = inserted or reason is None
            if work:
                with self._lock:                  # one transaction = one commit for all departments
                    self._db.execute("BEGIN IMMEDIATE")
                    try:
                        for dept, recipients, reason in work:
                            self._enqueue(now, dept, recipients, summary, reason)
                    except BaseException:
                        self._db.execute("ROLLBACK")
                        raise
                    self._db.execute("COMMIT")
            if inserted:
                self._wake.set()
        except Exception:  # noqa: BLE001 — a notification problem must never reach the event store
            log.exception("could not queue e-mail notification")

    def _enqueue(self, now: float, dept: Mapping[str, Any], recipients: list[str], s: dict[str, Any], skip: str | None) -> None:
        dept_id, dept_name = dept["id"], dept.get("name") or dept["id"]
        rec = json.dumps(recipients)
        if skip:
            self._insert(now, s["id"], dept_id, rec, event_subject(s), "skipped", None, skip, "single", {"department_name": dept_name, "events": [s]})
            return
        n, oldest = self._db.execute("SELECT COUNT(*), MIN(created_at) FROM outbox WHERE department_id=? AND kind='single' "
                                     "AND status IN ('pending','sent','failed') AND created_at>?", (dept_id, now - FLOOD_WINDOW_S)).fetchone()
        if n < FLOOD_MAILS:
            self._insert(now, s["id"], dept_id, rec, event_subject(s), "pending", now, None, "single", {"department_name": dept_name, "events": [s]})
            return
        row = self._db.execute("SELECT id, payload FROM outbox WHERE department_id=? AND kind='digest' AND status='pending' AND next_try_at>? "
                               "ORDER BY id DESC LIMIT 1", (dept_id, now)).fetchone()
        if row:
            payload = json.loads(row[1])
            payload["total"] = int(payload.get("total") or 0) + 1
            if len(payload["events"]) < DIGEST_KEEP:
                payload["events"].append(s)
            self._db.execute("UPDATE outbox SET payload=?, subject=?, recipients=? WHERE id=?",
                             (json.dumps(payload), digest_subject(payload["total"], dept_name), rec, row[0]))
        else:
            self._insert(now, None, dept_id, rec, digest_subject(1, dept_name), "pending", oldest + FLOOD_WINDOW_S, None, "digest",
                         {"department_name": dept_name, "events": [s], "total": 1})

    def _insert(self, now: float, event_id: str | None, dept_id: str, rec: str, subject: str, status: str, next_try: float | None,
                error: str | None, kind: str, payload: dict[str, Any]) -> None:
        self._db.execute("INSERT INTO outbox(created_at, event_id, department_id, recipients, subject, status, next_try_at, last_error, kind, payload)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?)", (now, event_id, dept_id, rec, subject, status, next_try, error, kind, json.dumps(payload)))

    # ---------- sender
    def run_once(self) -> int:
        """Send every due row once; returns how many rows were handled. Also purges old rows (hourly)."""
        now = self.clock()
        if now - self._last_purge >= PURGE_EVERY_S:
            self._last_purge = now
            self.purge(now)
        with self._lock:
            due = self._db.execute(f"SELECT {COLUMNS} FROM outbox WHERE status='pending' AND next_try_at<=? ORDER BY next_try_at, id LIMIT 50",
                                   (now,)).fetchall()
        cfg = config(self.get_settings())
        handled = 0
        for row in due:
            if self._stop.is_set():
                break
            self._deliver(row, cfg)
            handled += 1
        return handled

    def _deliver(self, row: tuple, cfg: Mapping[str, Any]) -> None:
        rid, attempts = row[0], row[7]
        if why := configured(cfg):
            self._finish(rid, "skipped", None, why, attempts)
            return
        password = None
        try:
            password = _password(cfg)
            msg = self._message(row, cfg)
            self.sender(cfg, password, msg, json.loads(row[4]), SMTP_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            self._retry_or_fail(rid, attempts + 1, smtp_error_text(exc, password))
            return
        self._finish(rid, "sent", None, None, attempts + 1)

    def _message(self, row: tuple, cfg: Mapping[str, Any]) -> EmailMessage:
        payload, recipients = json.loads(row[12]), json.loads(row[4])
        if row[11] == "digest":
            return build_digest_message(cfg, recipients, payload)
        s = payload["events"][0]
        snap = None
        if cfg.get("attach_snapshot") and row[2]:
            path = self.snapshot_path(row[2])
            if path and path.is_file() and path.stat().st_size <= SNAPSHOT_MAX_BYTES:
                snap = path.read_bytes()
        return build_event_message(cfg, recipients, s, payload.get("department_name") or "", snap)

    def _retry_or_fail(self, rid: int, attempts: int, error: str) -> None:
        if attempts > len(BACKOFF_MIN):
            self._finish(rid, "failed", None, error, attempts)
            return
        with self._lock:
            self._db.execute("UPDATE outbox SET attempts=?, last_error=?, next_try_at=? WHERE id=?",
                             (attempts, error, self.clock() + BACKOFF_MIN[attempts - 1] * 60, rid))

    def _finish(self, rid: int, status: str, next_try: float | None, error: str | None, attempts: int) -> None:
        with self._lock:
            self._db.execute("UPDATE outbox SET status=?, next_try_at=?, last_error=?, attempts=?, sent_at=? WHERE id=?",
                             (status, next_try, error, attempts, self.clock() if status == "sent" else None, rid))

    def purge(self, now: float | None = None) -> int:
        cutoff = (self.clock() if now is None else now) - RETENTION_S
        with self._lock:
            return self._db.execute("DELETE FROM outbox WHERE created_at<?", (cutoff,)).rowcount

    # ---------- admin API
    def list_outbox(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        where, args = ("WHERE status=?", (status,)) if status else ("", ())
        with self._lock:
            rows = self._db.execute(f"SELECT {COLUMNS} FROM outbox {where} ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        return [_public_row(r) for r in rows]
