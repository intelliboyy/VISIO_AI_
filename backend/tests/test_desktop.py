"""Desktop launcher: free-port choice, localhost-only MediaMTX config, supervised restart, data locations."""
from __future__ import annotations

import importlib.util
import io
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from pathlib import Path

import pytest

from app import desktop

TEMPLATE = (Path(__file__).resolve().parents[1] / "mediamtx.yml").read_text()


def test_preferred_ports_when_free_else_distinct_free_ones():
    assert desktop.pick_ports({"a": 1111, "b": 2222}, is_free=lambda p: True) == {"a": 1111, "b": 2222}
    got = desktop.pick_ports({"a": 1111, "b": 1111, "c": 3333}, is_free=lambda p: p not in (3333,))
    assert got["a"] == 1111 and got["b"] != 1111 and got["c"] != 3333 and len(set(got.values())) == 3


def test_busy_port_is_detected():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        busy = s.getsockname()[1]
        assert not desktop.port_free(busy)
        assert desktop.pick_ports({"api": busy})["api"] != busy


def test_mediamtx_config_is_localhost_only_with_chosen_ports():
    ports = {"api": 1, "rtsp": 18554, "webrtc": 18889, "mtx_api": 19997, "ice": 18189, "playback": 19996}
    cfg = desktop.mediamtx_config(TEMPLATE, ports)
    lines = cfg.splitlines()                                 # exact lines: a trailing "# comment" glued to the value breaks YAML
    for want in ("apiAddress: 127.0.0.1:19997", "rtspAddress: 127.0.0.1:18554", "webrtcAddress: 127.0.0.1:18889",
                 "webrtcLocalUDPAddress: 127.0.0.1:18189", "webrtcLocalTCPAddress: 127.0.0.1:18189",
                 "playbackAddress: 127.0.0.1:19996", "logLevel: warn"):
        assert want in lines, want
    assert "webrtcIPsFromInterfaces: false\nwebrtcAdditionalHosts: [127.0.0.1]" in cfg
    assert "authHTTPAddress: http://127.0.0.1:1/api/v1/internal/mediamtx-auth" in lines        # stream checks → our port
    import re
    for line in cfg.splitlines():                            # nothing listens on all interfaces
        if re.match(r"^\w+Address:", line):
            assert "127.0.0.1:" in line, line
    with pytest.raises(ValueError, match="rtspAddress"):
        desktop.mediamtx_config(TEMPLATE.replace("rtspAddress:", "# rtspAddress:"), ports)


def test_supervised_process_is_restarted(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "RESTART_BACKOFF_S", (0.1,))
    sup = desktop.Supervised("t", [sys.executable, "-c", "print('run')"], tmp_path / "t.log").start()
    deadline = time.time() + 10
    while sup.restarts < 2 and time.time() < deadline:
        time.sleep(0.05)
    sup.stop()
    assert sup.restarts >= 2 and (tmp_path / "t.log").read_text().count("run") >= 2


def test_supervised_retries_when_executable_cannot_start(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "RESTART_BACKOFF_S", (0.05,))
    sup = desktop.Supervised("missing", [str(tmp_path / "does-not-exist")], tmp_path / "missing.log").start()
    deadline = time.time() + 5
    while sup.restarts < 2 and time.time() < deadline:
        time.sleep(0.02)
    sup.stop()
    assert sup.restarts >= 2


def test_hung_process_is_killed_and_restarted(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "RESTART_BACKOFF_S", (0.1,))
    hang = [sys.executable, "-c", "import time; print('up', flush=True); time.sleep(600)"]
    sup = desktop.Supervised("h", hang, tmp_path / "h.log", health=lambda: False, unhealthy_after_s=0.3, health_every_s=0.1, start_grace_s=0.2).start()
    deadline = time.time() + 60
    while (sup.hang_kills < 2 or sup.restarts < 2) and time.time() < deadline:      # restarts is counted after the kill
        time.sleep(0.05)
    sup.stop()
    assert sup.hang_kills >= 2 and sup.restarts >= 2


def test_supervised_log_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop.Supervised, "LOG_BYTES", 20_000)
    chatty = [sys.executable, "-c", "[print('x' * 100, flush=True) for _ in range(2000)]"]
    sup = desktop.Supervised("c", chatty, tmp_path / "c.log").start()
    time.sleep(1.5)
    sup.stop()
    total = sum(f.stat().st_size for f in tmp_path.glob("c.log*"))
    assert total <= 20_000 * (desktop.Supervised.LOG_BACKUPS + 1) + 200 and (tmp_path / "c.log.1").exists()


def test_supervised_leaves_no_threads_or_children_behind(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "RESTART_BACKOFF_S", (0.05,))
    before = threading.active_count()
    sup = desktop.Supervised("t", [sys.executable, "-c", "print('run')"], tmp_path / "t.log").start()
    deadline = time.time() + 10
    while sup.restarts < 8 and time.time() < deadline:
        time.sleep(0.05)
    sup.stop()
    time.sleep(0.5)
    assert threading.active_count() <= before + 2                       # 8 restarts did not leave 8 pump threads behind
    assert sup.proc is not None and sup.proc.poll() is not None


def test_data_dir_and_resources(monkeypatch, tmp_path):
    monkeypatch.setenv("VMS_DATA_DIR", str(tmp_path))
    assert desktop.data_dir() == tmp_path
    monkeypatch.delenv("VMS_DATA_DIR")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert desktop.data_dir() == tmp_path / "VisioIT Solutions" / "Visio-IT VMS"
    assert (desktop.resource_dir() / "mediamtx.yml").is_file()        # source checkout → backend/


def test_instance_lock_excludes_a_second_launcher(tmp_path):
    first = desktop.try_instance_lock(tmp_path)
    try:
        assert first is not None
        assert desktop.try_instance_lock(tmp_path) is None
    finally:
        if first:
            first.close()
    second = desktop.try_instance_lock(tmp_path)
    assert second is not None
    second.close()


def test_stdin_shutdown_message_requests_graceful_exit(monkeypatch):
    server = SimpleNamespace(should_exit=False)
    monkeypatch.setattr(desktop.sys, "stdin", io.StringIO("SHUTDOWN\n"))
    desktop.watch_stdin_shutdown(server)
    assert server.should_exit


def test_validate_desktop_resources_fails_before_startup_when_ui_is_missing(tmp_path):
    ui_dir = tmp_path / "ui"
    ui_dir.mkdir()
    monkeypatch_env = {"VMS_UI_DIR": str(ui_dir)}
    with pytest.raises(FileNotFoundError, match="index.html"):
        desktop.validate_desktop_resources(tmp_path, monkeypatch_env)


@pytest.mark.parametrize(("ui_status", "expected"), [(200, None), (404, "UI not served")])
def test_wait_ready_checks_api_and_ui(ui_status, expected):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/v1/auth/status":
                status, content_type, body = 200, "application/json", b"{}"
            else:
                status, content_type, body = ui_status, "text/html", b"<html>VMS</html>"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        server = SimpleNamespace(should_exit=False)
        result = desktop.wait_ready(f"http://127.0.0.1:{httpd.server_port}", server, timeout=2)
        if expected is None:
            assert result is None
        else:
            assert result is not None and expected in result
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_static_cache_policy_revalidates_html_but_caches_hashed_assets():
    assert desktop.static_cache_control("/") == "no-cache, must-revalidate"
    assert desktop.static_cache_control("/cameras/") == "no-cache, must-revalidate"
    assert desktop.static_cache_control("/analytics/new/") == "no-cache, must-revalidate"
    assert desktop.static_cache_control("/reports/summary.txt") == "no-cache, must-revalidate"
    assert desktop.static_cache_control("/_next/static/chunks/app-a1b2.js") == "public, max-age=31536000, immutable"
    assert desktop.static_cache_control("/_next/static/chunks/missing.js", 404) == "no-store"
    assert desktop.static_cache_control("/missing-page/", 404) == "no-store"
    assert desktop.static_cache_control("/api/v1/cameras") is None
    assert desktop.static_cache_control("/api/v1/cameras/missing", 404) is None


def test_first_run_seed_retries_after_demo_camera_creation_fails(tmp_path, monkeypatch):
    import httpx

    media = tmp_path / "media"
    media.mkdir()
    (media / "vtest.avi").write_bytes(b"sample")
    responses = [503, 201]

    class Response:
        def __init__(self, status_code, body):
            self.status_code, self.body = status_code, body
            self.text = "camera API error"

        def json(self):
            return self.body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("request failed", request=httpx.Request("GET", "http://local"), response=httpx.Response(self.status_code))

    class Client:
        def __init__(self, **_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, url, **_):
            return Response(200, {"items": []} if url.endswith("/cameras") else [])

        def post(self, *_args, **_):
            status = responses.pop(0)
            return Response(status, {"id": "demo-camera"})

    monkeypatch.setattr(httpx, "Client", Client)
    data = tmp_path / "data"
    data.mkdir()

    assert desktop.seed_first_run("http://local", data, media) == []
    assert not (data / ".first-run-done").exists()
    assert desktop.seed_first_run("http://local", data, media) == ["demo-camera"]
    assert (data / ".first-run-done").is_file()


# ------------------------------------------------------------------ ready announcement (no window sent to a dead address)
class _Resp:
    def __init__(self, code: int) -> None:
        self.status_code = code


def test_wait_until_ready_returns_once_the_service_answers(monkeypatch) -> None:
    import httpx
    from app import desktop
    answers = iter([ConnectionError("refused"), _Resp(503), _Resp(200)])

    def fake_get(url, timeout):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(httpx, "get", fake_get)
    assert desktop.wait_until_ready("http://127.0.0.1:1", sleep=lambda _: None) is True


def test_wait_until_ready_gives_up_instead_of_announcing_a_dead_address(monkeypatch) -> None:
    import httpx
    from app import desktop
    monkeypatch.setattr(httpx, "get", lambda url, timeout: (_ for _ in ()).throw(ConnectionError("refused")))
    t = [0.0]

    def tick(s: float) -> None:
        t[0] += 60
    assert desktop.wait_until_ready("http://127.0.0.1:1", timeout_s=300, sleep=tick, clock=lambda: t[0]) is False
    assert desktop.wait_until_ready("http://127.0.0.1:1", alive=lambda: False, sleep=tick) is False


def test_installer_picks_up_the_sites_whatsapp_file_into_the_data_folder():
    from app.whatsapp.vms import CREDENTIAL_KEYS
    desktop_dir = Path(__file__).resolve().parents[2] / "desktop"
    conf = json.loads((desktop_dir / "src-tauri" / "tauri.conf.json").read_text())
    hook = (desktop_dir / "src-tauri" / conf["bundle"]["windows"]["nsis"]["installerHooks"]).read_text()
    assert "!macro NSIS_HOOK_POSTINSTALL" in hook and "$EXEDIR\\visio-whatsapp.env" in hook
    # the same folder app/desktop.py uses as the data folder, under the name load_credentials reads
    assert f'$LOCALAPPDATA\\VisioIT Solutions\\{desktop.APP_NAME}\\whatsapp.env' in hook
    keys = [line.split("=")[0] for line in (desktop_dir / "visio-whatsapp.env.example").read_text().splitlines()
            if "=" in line and not line.startswith("#")]
    assert keys and set(keys) <= set(CREDENTIAL_KEYS)


def test_installer_license_is_ascii_compatible_with_msi_codepage(tmp_path):
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("make_installer_license", root / "desktop" / "make_installer_license.py")
    license_builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(license_builder)
    license_builder.ROOT = tmp_path
    license_builder.LEGAL = tmp_path / "legal"
    license_builder.LEGAL.mkdir()
    for name in ("NOTICE.txt", "SECURITY.md", "LICENSE.txt", "THIRD_PARTY_NOTICES.txt"):
        (license_builder.LEGAL / name).write_text("Use local events — monitor PPE → report · review.", encoding="utf-8")

    license_builder.main()
    contents = (tmp_path / "dist-desktop" / "INSTALLER_LICENSE.txt").read_bytes()
    assert contents.isascii()
    assert b"monitor PPE -> report - review" in contents


def test_the_installer_bundle_check_covers_every_download_and_the_runtime(tmp_path):
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("check_bundle", root / "desktop" / "check_bundle.py")
    bundle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle)
    fetch = (root / "backend" / "tools" / "fetch_desktop_deps.py").read_text(encoding="utf-8")
    for name in bundle.TOOLS:                                   # every bundled tool and model is really fetched
        assert name.split("/")[1] in fetch, name
    for name in bundle.MODELS + ["media/vtest.avi"]:
        if name in ("models/ppe.onnx", "models/ppe.classes.json"):
            continue
        assert name.split("/")[1] in fetch, name
    windows_workflow = (root / ".github" / "workflows" / "windows-desktop.yml").read_text(encoding="utf-8")
    for name in ("ppe.onnx", "ppe.classes.json"):
        assert (root / "desktop" / "models" / name).is_file()
        assert name in windows_workflow
    assert "PPE_detection" in windows_workflow
    for name in bundle.PPE_PROJECT_FILES:
        assert (root / name).is_file(), name
    assert "msvcp140.dll" in " ".join(bundle.missing(tmp_path))
    system = tmp_path / "system32"
    system.mkdir()
    for dll in bundle.VC_RUNTIME:
        (system / dll).write_bytes(b"MZ")
    res = tmp_path / "res"
    assert sorted(bundle.add_runtime(res, system)) == sorted(bundle.VC_RUNTIME)
    assert bundle.add_runtime(res, system) == []                # already there
    for name in bundle.FILES:
        (res / name).parent.mkdir(parents=True, exist_ok=True)
        (res / name).write_bytes(b"x")
    assert bundle.missing(res) == []
    conf = json.loads((root / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert "msi" in conf["bundle"]["targets"]
    assert conf["bundle"]["windows"]["webviewInstallMode"]["type"] == "offlineInstaller"     # no download at install
