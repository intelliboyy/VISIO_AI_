#!/usr/bin/env bash
# Local build of the Demo-edition MSI (licence key required, trial then permanent lock). Run from the repo root (Sentinel/):
#   bash desktop/build_demo.sh
# Needs: backend/.venv with requirements-windows.txt (+ pyinstaller), node_modules (pnpm install), Rust, and an earlier
# standard build in dist-desktop/resources (bin/, models/, media/, legal/, PPE_detection/, mediamtx.yml are reused).
# Output: desktop/src-tauri/target/release/bundle/msi/Visio-IT VMS Demo_*_x64_en-US.msi
set -euo pipefail
RES=dist-demo/resources
PY=backend/.venv/Scripts/python.exe

$PY backend/tools/set_edition.py demo                          # bakes EDITION="demo" into app/_edition.py ...
trap '$PY backend/tools/set_edition.py standard' EXIT         # ... and always puts the standard default back

mkdir -p "$RES"
for d in bin models media legal PPE_detection; do rm -rf "$RES/$d"; cp -r "dist-desktop/resources/$d" "$RES/$d"; done
cp backend/mediamtx.yml "$RES/"

echo "== user interface"
VMS_STATIC_EXPORT=1 node node_modules/next/dist/bin/next build
rm -rf "$RES/ui" && cp -r out "$RES/ui"

echo "== local service (PyInstaller)"
( cd backend && ../$PY -m PyInstaller packaging/visio-backend.spec --noconfirm --distpath ../dist-demo/pyinstaller --workpath ../dist-demo/build )
rm -rf "$RES/backend" && cp -r dist-demo/pyinstaller/visio-backend "$RES/backend"

echo "== bundle check"
$PY desktop/check_bundle.py "$RES" --add-runtime

echo "== installer"
( cd desktop && npx --yes @tauri-apps/cli@2.12.4 build --ci --config src-tauri/tauri.demo.conf.json )
ls -la desktop/src-tauri/target/release/bundle/msi/
