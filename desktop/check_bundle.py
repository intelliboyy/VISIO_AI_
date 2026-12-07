"""Is everything the Windows app needs inside it? Run on the assembled resources folder (CI, before the installer is
built) and on the installed copy (smoke_installed.py): nothing may be left to download or install afterwards.

usage: python desktop/check_bundle.py <resources dir> [--add-runtime]
--add-runtime copies the Microsoft Visual C++ runtime next to the service when the build did not collect it (allowed as
app-local files), so the app also starts on a PC that never had it installed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TOOLS = {"bin/mediamtx.exe": "--version", "bin/ffmpeg.exe": "-version", "bin/ffprobe.exe": "-version",
         "bin/cloudflared.exe": "--version"}
MODELS = [f"models/yolox_{size}.onnx" for size in ("nano", "tiny", "s", "m", "l")] + [
    "models/dog.jpg", "models/ppe.onnx", "models/ppe.classes.json",
]
PPE_PROJECT_FILES = [
    "PPE_detection/.gitignore", "PPE_detection/.python-version",
    "PPE_detection/best.classes.json", "PPE_detection/best.onnx", "PPE_detection/best.pt",
    "PPE_detection/live_ppe.py", "PPE_detection/pyproject.toml", "PPE_detection/README.md",
    "PPE_detection/src/anshuman_vms/__init__.py", "PPE_detection/uv.lock",
    "PPE_detection/yolov8n.onnx", "PPE_detection/yolov8n.pt",
]
FILES = [*TOOLS, *MODELS, "media/vtest.avi", "ui/index.html", "mediamtx.yml", "backend/visio-backend.exe",
         "legal/NOTICE.txt", "legal/LICENSE.txt", "legal/THIRD_PARTY_NOTICES.txt", "legal/SECURITY.md",
         *PPE_PROJECT_FILES]
VC_RUNTIME = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll")
RUNTIME_DIR = "backend/_internal"


def missing(res: Path) -> list[str]:
    """Required files that are absent or empty."""
    need = FILES + [f"{RUNTIME_DIR}/{dll}" for dll in VC_RUNTIME]
    return [name for name in need if not (res / name).is_file() or (res / name).stat().st_size == 0]


def add_runtime(res: Path, system: Path) -> list[str]:
    added = []
    for dll in VC_RUNTIME:
        target = res / RUNTIME_DIR / dll
        if not target.is_file() and (system / dll).is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(system / dll, target)
            added.append(dll)
    return added


def broken_tools(res: Path) -> list[str]:
    out = []
    for name, flag in TOOLS.items():
        try:
            subprocess.run([str(res / name), flag], capture_output=True, timeout=60, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            out.append(f"{name}: {type(exc).__name__}")
    return out


def check(res: Path) -> list[str]:
    gone = missing(res)
    return [f"missing: {name}" for name in gone] or [f"does not run: {item}" for item in broken_tools(res)]


def main() -> None:
    res = Path(sys.argv[1])
    if "--add-runtime" in sys.argv:
        added = add_runtime(res, Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")
        print("Visual C++ runtime files added:", ", ".join(added) or "none (already collected)")
    problems = check(res)
    if problems:
        raise SystemExit("BUNDLE CHEC K FAILED\n  " + "\n  ".join(problems))
    size = sum(f.stat().st_size for f in res.rglob("*") if f.is_file())
    print(f"BUNDLE CHECK OK: {len(FILES) + len(VC_RUNTIME)} required files, tools run, {size / 1048576:.0f} MB")


if __name__ == "__main__":
    main()
