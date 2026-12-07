"""RTSP link normaliser: real-world URL shapes from common camera brands and phone apps."""
import pytest

from app.rtsp_url import normalize_rtsp_url as n


@pytest.mark.parametrize("raw,want", [
    # Hikvision / Dahua / CP Plus / Uniview / Tapo / Axis / phone apps, typed in various sloppy ways
    ("rtsp://admin:12345@192.168.1.64:554/Streaming/Channels/101", "rtsp://admin:12345@192.168.1.64:554/Streaming/Channels/101"),
    ("  rtsp://192.168.1.64/Streaming/Channels/102  ", "rtsp://192.168.1.64:554/Streaming/Channels/102"),
    ("RTSP://admin:pw@192.168.1.108/cam/realmonitor?channel=1&subtype=0", "rtsp://admin:pw@192.168.1.108:554/cam/realmonitor?channel=1&subtype=0"),
    ("192.168.1.108/cam/realmonitor?channel=1&subtype=1", "rtsp://192.168.1.108:554/cam/realmonitor?channel=1&subtype=1"),
    ("admin:Admin@123@192.168.1.200:554/cam/realmonitor?channel=1&subtype=0", "rtsp://admin:Admin%40123@192.168.1.200:554/cam/realmonitor?channel=1&subtype=0"),
    ("rtsp://admin:p@ss#1@10.0.0.9/ch1", "rtsp://admin:p%40ss%231@10.0.0.9:554/ch1"),
    ("rtsp://user:p ss:/?%@10.0.0.9/x", "rtsp://user:p%20ss%3A%2F%3F%25@10.0.0.9:554/x"),
    ("rtsp://u:p%40ss@10.0.0.9/x", "rtsp://u:p%40ss@10.0.0.9:554/x"),                 # already encoded: not double-encoded
    ("rtsp://192.168.1.50/live/ch00_0", "rtsp://192.168.1.50:554/live/ch00_0"),         # CP Plus / Uniview style
    ("rtsp://192.168.1.60:554/unicast/c1/s0/live", "rtsp://192.168.1.60:554/unicast/c1/s0/live"),
    ("rtsp://tapo:secret@192.168.1.70/stream1", "rtsp://tapo:secret@192.168.1.70:554/stream1"),
    ("rtsp://192.168.1.80/axis-media/media.amp?videocodec=h264&resolution=640x480", "rtsp://192.168.1.80:554/axis-media/media.amp?videocodec=h264&resolution=640x480"),
    ("rtsp://192.168.1.90:8080/h264_ulaw.sdp", "rtsp://192.168.1.90:8080/h264_ulaw.sdp"),   # IP Webcam
    ("192.168.1.91:8554/live", "rtsp://192.168.1.91:8554/live"),                          # DroidCam RTSP / no scheme + port
    ("rtsp://192.168.1.92:4747/video", "rtsp://192.168.1.92:4747/video"),
    ("rtsps://cam.local/secure", "rtsps://cam.local:322/secure"),
    ("RtSpS://cam.local:7441/x", "rtsps://cam.local:7441/x"),
    ("rtsp://[fe80::1]/x", "rtsp://[fe80::1]:554/x"),
    ("rtsp://10.0.0.5", "rtsp://10.0.0.5:554"),
    ("rtsp://10.0.0.5/x#frag", "rtsp://10.0.0.5:554/x"),
    ("//10.0.0.5/x", "rtsp://10.0.0.5:554/x"),
    # '@' in the path or query is not a login separator (XMEye-style DVR paths, query parameters)
    ("rtsp://192.168.1.10:554/user=admin&password=p@ss&channel=1", "rtsp://192.168.1.10:554/user=admin&password=p@ss&channel=1"),
    ("192.168.1.5/live?user=a@b", "rtsp://192.168.1.5:554/live?user=a@b"),
    ("rtsp://admin:pw@10.0.0.9/live?tag=a@b", "rtsp://admin:pw@10.0.0.9:554/live?tag=a@b"),
])
def test_normalize(raw: str, want: str) -> None:
    assert n(raw) == want


@pytest.mark.parametrize("raw", ["", "   ", "http://10.0.0.5/x", "ftp://h/x", "mailto:a@b.c", "rtsp://", "rtsp:///x"])
def test_unusable_input_is_left_for_validation(raw: str) -> None:
    assert n(raw) == raw.strip()


def test_idempotent() -> None:
    for raw in ("admin:p@ss#1@10.0.0.9/ch1", "192.168.1.1/x?a=1", "rtsp://u:p%40@h:8554/x"):
        once = n(raw)
        assert n(once) == once


def test_default_port_optional() -> None:
    assert n("192.168.1.5/x", default_port=False) == "rtsp://192.168.1.5/x"


def test_masked_password_round_trips() -> None:
    assert n("rtsp://admin:****@10.0.0.5:554/main") == "rtsp://admin:****@10.0.0.5:554/main"


@pytest.mark.parametrize("uri,flag", [
    ("rtsp://8.8.8.8:554/x", True), ("rtsp://mycam.dyndns.org:8554/x", True), ("rtsp://[2001:4860::1]/x", True),
    ("rtsps://mycam.dyndns.org/x", False), ("rtsp://192.168.1.5/x", False), ("rtsp://10.1.1.1/x", False),
    ("rtsp://169.254.3.3/x", False), ("rtsp://100.64.1.1/x", False), ("rtsp://127.0.0.1/x", False),
    ("rtsp://cam1.local/x", False), ("rtsp://camera/x", False), ("rtsp://nvr.lan/x", False),
])
def test_public_internet_hint(uri: str, flag: bool) -> None:
    from app.rtsp_url import over_public_internet
    assert over_public_internet(uri) is flag
