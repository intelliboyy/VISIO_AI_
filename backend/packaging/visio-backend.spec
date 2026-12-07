# PyInstaller spec for the Visio-IT VMS backend (onedir: fast start, fewer antivirus false positives than onefile).
# Build from backend/:  pyinstaller packaging/visio-backend.spec --noconfirm --distpath ../dist-desktop/pyinstaller
# Tools, models, UI and notices are NOT inside this folder: the Tauri app installs them next to it and passes
# VMS_RESOURCES (see app/desktop.py).
import os

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

BACKEND = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 — SPECPATH is defined by PyInstaller

hidden = (collect_submodules("app") + collect_submodules("uvicorn") + collect_submodules("scipy._lib") + collect_submodules("scipy.optimize")
          + collect_submodules("scipy.linalg") + collect_submodules("scipy.sparse") + ["websockets", "httpx", "psutil"])
a = Analysis(
    [os.path.join(BACKEND, "desktop_main.py")],
    pathex=[BACKEND],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=[(os.path.join(BACKEND, "app", "inference", "golden_dog.json"), "app/inference")] + collect_data_files("tzdata"),
    hiddenimports=hidden,
    excludes=["tkinter", "matplotlib", "torch", "torchvision", "pytest", "PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "zmq",
              "IPython", "jupyter_client", "notebook", "nbformat", "jedi", "pandas", "sklearn", "tensorflow", "keras",
              "jax", "jaxlib", "googleapiclient", "grpc", "onnxruntime.transformers", "onnxruntime.tools", "onnx", "tf2onnx"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="visio-backend", console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="visio-backend", upx=False)
