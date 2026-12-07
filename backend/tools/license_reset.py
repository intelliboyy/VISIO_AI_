#!/usr/bin/env python3
"""DEV ONLY, never shipped in the installer: clear the Demo trial state on THIS PC so a test can start again.

    python tools/license_reset.py [--edition demo] [--data-dir PATH]

Removes the three stored copies (registry value, ProgramData file, app-data file). Use it after testing a Demo build on
your own computer. On a customer's PC the lock is meant to be permanent, so this tool is not part of the product.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.licensing.state import FileStore, RegistryStore, default_stores  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--edition", default="demo")
    ap.add_argument("--data-dir", help="app data folder (default: the Demo edition's folder under %LOCALAPPDATA%)")
    a = ap.parse_args()
    if a.data_dir:
        data = Path(a.data_dir)
    else:
        from app import desktop
        data = Path(desktop.os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "VisioIT Solutions" / "Visio-IT VMS Demo"
    removed = 0
    for s in default_stores(a.edition, data):
        if isinstance(s, FileStore):
            if s.path.exists():
                s.path.unlink()
                print("removed", s.path)
                removed += 1
        elif isinstance(s, RegistryStore) and sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, s.key, 0, winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, s.value)
                print("removed registry value", s.key, s.value)
                removed += 1
            except FileNotFoundError:
                pass
    print(f"{removed} stored copies removed; the next start asks for a licence key again")
    return 0


if __name__ == "__main__":
    sys.exit(main())
