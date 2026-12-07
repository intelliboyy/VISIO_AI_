#!/usr/bin/env python3
"""Build step: bake the edition into the backend (app/_edition.py) before PyInstaller runs.

    python tools/set_edition.py demo       # Demo build: licence key required, 7-day (or whatever the key says) trial
    python tools/set_edition.py standard   # back to the default
"""
import sys
from pathlib import Path

if len(sys.argv) != 2 or sys.argv[1] not in ("demo", "standard"):
    sys.exit("usage: set_edition.py demo|standard")
(Path(__file__).resolve().parents[1] / "app" / "_edition.py").write_text(
    '"""Which edition this build is. Rewritten by tools/set_edition.py during the Demo build; the checked-in default is `standard`."""\n'
    f'EDITION = "{sys.argv[1]}"\n', encoding="utf-8")
print("edition set to", sys.argv[1])
