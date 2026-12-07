"""Windows webcam discovery (DirectShow): parsing of real ffmpeg output formats (old and new)."""
from __future__ import annotations

import shlex

from app import usb_dshow

NEW_LIST = r'''[dshow @ 0000020a5f0f8c80] "Integrated Camera" (video)
[dshow @ 0000020a5f0f8c80]   Alternative name "@device_pnp_\\?\usb#vid_04f2&pid_b6d9&mi_00#6&2b2d9e5c&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
[dshow @ 0000020a5f0f8c80] "OBS Virtual Camera" (none)
[dshow @ 0000020a5f0f8c80] "USB2.0 HD UVC WebCam" (video)
[dshow @ 0000020a5f0f8c80] "Microphone Array (Realtek(R) Audio)" (audio)
[dshow @ 0000020a5f0f8c80]   Alternative name "@device_cm_{33D9A762-90C8-11D0-BD43-00A0C911CE86}\wave_{0D3B6C1A}"
dummy: Immediate exit requested
'''
OLD_LIST = r'''[dshow @ 000001] DirectShow video devices (some may be both video and audio devices)
[dshow @ 000001]  "Integrated Webcam"
[dshow @ 000001]     Alternative name "@device_pnp_\\?\usb#vid_0c45"
[dshow @ 000001] DirectShow audio devices
[dshow @ 000001]  "Microphone (Realtek High Definition Audio)"
dummy: Immediate exit requested
'''
OPTIONS = '''[dshow @ 000001] DirectShow video device options (from video devices)
[dshow @ 000001]  Pin "Capture" (alternative pin name "0")
[dshow @ 000001]   vcodec=mjpeg  min s=1280x720 fps=30 max s=1280x720 fps=30 (pc, bt470bg/bt709/unknown, center)
[dshow @ 000001]   vcodec=mjpeg  min s=640x480 fps=30 max s=640x480 fps=30
[dshow @ 000001]   pixel_format=yuyv422  min s=640x480 fps=30 max s=640x480 fps=30
[dshow @ 000001]   pixel_format=yuyv422  min s=1280x720 fps=10 max s=1280x720 fps=10 (tv, bt470bg/bt709/topleft)
[dshow @ 000001]   pixel_format=nv12  min s=320x240 fps=7.5 max s=320x240 fps=30.0003
video=Integrated Camera: Immediate exit requested
'''


def test_device_list_new_and_old_ffmpeg():
    assert usb_dshow.parse_devices(NEW_LIST) == ["Integrated Camera", "USB2.0 HD UVC WebCam"]   # audio / none skipped
    assert usb_dshow.parse_devices(OLD_LIST) == ["Integrated Webcam"]
    assert usb_dshow.parse_devices("") == []


def test_modes_largest_first_with_formats():
    modes = usb_dshow.parse_options(OPTIONS)
    assert [(m["w"], m["h"]) for m in modes] == [(1280, 720), (640, 480), (320, 240)]
    assert modes[0] == {"w": 1280, "h": 720, "fps": [30, 10], "pixel_formats": ["mjpeg", "yuyv422"]}
    assert modes[2]["fps"] == [30, 8]


def test_input_args_prefer_mjpeg(monkeypatch):
    monkeypatch.setattr(usb_dshow, "formats", lambda name: usb_dshow.parse_options(OPTIONS))
    assert usb_dshow.input_args("video=Integrated Camera", 1280, 720) == ["-vcodec", "mjpeg"]
    assert usb_dshow.input_args("video=Integrated Camera", 320, 240) == ["-pixel_format", "nv12"]
    assert usb_dshow.input_args("video=Integrated Camera", 999, 999) == []


def test_device_ids_and_quoting():
    assert usb_dshow.valid_device("video=Integrated Camera") and not usb_dshow.valid_device("/dev/video0")
    assert not usb_dshow.valid_device('video=a" & calc')
    # MediaMTX splits commands with POSIX rules on Windows too: the quoted name stays ONE argument
    assert shlex.split(f"ffmpeg -f dshow -i {shlex.quote('video=USB2.0 HD UVC WebCam')} -an") == \
        ["ffmpeg", "-f", "dshow", "-i", "video=USB2.0 HD UVC WebCam", "-an"]


def test_windows_publisher_command_and_validation(monkeypatch):
    from app import cameras
    monkeypatch.setattr(usb_dshow, "is_windows", lambda: True)
    monkeypatch.setattr(usb_dshow, "formats", lambda name: usb_dshow.parse_options(OPTIONS))
    monkeypatch.setattr(cameras, "hw_encode_available", lambda: False)
    src = cameras.validate_source("usb", None, None, {"device": "video=USB2.0 HD UVC WebCam", "width": 1280, "height": 720, "fps": 30}, None)
    cam = cameras.CameraRecord(id="CAM-900", name="Webcam", source_type="usb", **src)
    cmd = next(iter(cameras.path_configs(cam).values()))["runOnDemand"]
    argv = shlex.split(cmd)                                                   # how MediaMTX splits it on Windows
    assert argv[argv.index("-f") + 1] == "dshow" and argv[argv.index("-vcodec") + 1] == "mjpeg"
    assert argv[argv.index("-i") + 1] == "video=USB2.0 HD UVC WebCam" and "-video_size" in argv
    import pytest
    with pytest.raises(cameras.CameraError, match="video=<camera name>"):
        cameras.validate_source("usb", None, None, {"device": "/dev/video0"}, None)
