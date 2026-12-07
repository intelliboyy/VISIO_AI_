"""Recent sources store: encryption at rest, masking, limits, ordering, removal, owner-only file."""
import json
import os
from pathlib import Path

import pytest

from app.recent_sources import MAX_RTSP, MAX_USB, RecentSources

SECRET = "Sup3rS3cret"


def _store(tmp_path: Path) -> RecentSources:
    return RecentSources(tmp_path / "recent_sources.json")


def test_rtsp_entry_is_encrypted_masked_and_resolvable(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.record_rtsp(f"rtsp://admin:{SECRET}@192.168.1.20:554/Streaming/Channels/101", f"rtsp://admin:{SECRET}@192.168.1.20:554/Streaming/Channels/102",
                  "udp", "hevc", {"w": 1920, "h": 1080}, "Gate", "2026-01-01T00:00:00Z")
    assert SECRET not in (tmp_path / "recent_sources.json").read_text()          # encrypted at rest
    listed = s.list_masked()["rtsp"]
    assert len(listed) == 1 and SECRET not in json.dumps(listed)
    assert listed[0]["source_uri"] == "rtsp://admin:****@192.168.1.20:554/Streaming/Channels/101"
    assert listed[0]["label"] == "192.168.1.20 · /Streaming/Channels/101"
    full = s.resolve(listed[0]["id"])
    assert full and SECRET in full["source_uri"] and full["sub_uri"].endswith("/102") and full["transport"] == "udp"
    if os.name == "posix":
        assert oct((tmp_path / "recent_sources.json").stat().st_mode & 0o777) == "0o600"


def test_same_link_is_one_entry_newest_first_and_limited(tmp_path: Path) -> None:
    s = _store(tmp_path)
    for i in range(MAX_RTSP + 3):
        s.record_rtsp(f"rtsp://10.0.0.{i}/x", None, "tcp", "h264", None, f"c{i}", f"t{i}")
    s.record_rtsp("rtsp://10.0.0.5/x", None, "tcp", "h264", None, "again", "later")
    rows = s.list_masked()["rtsp"]
    assert len(rows) == MAX_RTSP and rows[0]["camera_name"] == "again"
    assert len({r["id"] for r in rows}) == MAX_RTSP


def test_usb_limit_and_resolve(tmp_path: Path) -> None:
    s = _store(tmp_path)
    for i in range(MAX_USB + 2):
        s.record_usb(f"/dev/video{i}", {"width": 1280, "height": 720, "fps": 30}, "cam", f"t{i}")
    rows = s.list_masked()["usb"]
    assert len(rows) == MAX_USB and rows[0]["device"] == f"/dev/video{MAX_USB + 1}"
    assert s.resolve(rows[0]["id"])["usb"] == {"device": rows[0]["device"], "width": 1280, "height": 720, "fps": 30}


def test_remove_and_unknown_ids(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.record_rtsp("rtsp://10.0.0.1/x", None, "tcp", None, None, "c", "t")
    eid = s.list_masked()["rtsp"][0]["id"]
    assert s.remove("nope") is False and s.resolve("nope") is None
    assert s.remove(eid) is True and s.list_masked() == {"rtsp": [], "usb": []}


def test_missing_or_corrupt_file_is_empty(tmp_path: Path) -> None:
    s = _store(tmp_path)
    assert s.list_masked() == {"rtsp": [], "usb": []}
    (tmp_path / "recent_sources.json").write_text("{not json")
    assert s.list_masked() == {"rtsp": [], "usb": []}


def test_entry_id_is_keyed_so_it_cannot_confirm_a_guessed_password(tmp_path: Path, monkeypatch) -> None:
    """The id is shown to admins and written to the audit log; with the masked link known, an unkeyed hash of the full
    link would let anyone test password guesses offline. Keyed with the server secret, the id is stable per link but
    useless without that secret."""
    import hashlib
    from app.security import keys
    uri = f"rtsp://admin:{SECRET}@192.168.1.20:554/Streaming/Channels/101"

    def entry_id(secret: str) -> str:
        monkeypatch.setenv("VMS_SECRET_KEY", secret)
        keys.reset_cache()
        s = RecentSources(tmp_path / f"{secret[0]}.json")
        s.record_rtsp(uri, None, "tcp", "h264", None, "Gate", "t")
        s.record_rtsp(uri, None, "tcp", "h264", None, "Gate", "t2")                  # same link: same entry
        rows = s.list_masked()["rtsp"]
        assert len(rows) == 1
        return rows[0]["id"]

    try:
        a, b = entry_id("a" * 32), entry_id("b" * 32)
    finally:
        keys.reset_cache()
    assert a != b
    assert a != hashlib.sha256(f"rtsp:{uri}".encode()).hexdigest()[:16]
