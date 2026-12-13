#!/usr/bin/env bash
# Sign Maker - build a standalone Linux executable.  Usage: ./build_linux.sh
set -e
cd "$(dirname "$0")"
PY=""
for c in python3.12 python3.11 python3.13 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys;sys.exit(sys.version_info<(3,9))' 2>/dev/null; then PY="$c"; break; fi
done
[ -z "$PY" ] && { echo "Python 3.9+ not found. Install it (e.g. sudo apt install python3 python3-venv python3-pip) and run again."; exit 1; }
echo "==> Using $($PY --version) ($(uname -m))"
echo "==> Creating private build environment"
"$PY" -m venv build/venv || { echo "venv failed. On Debian/Ubuntu: sudo apt install python3-venv"; exit 1; }
V=build/venv/bin
$V/pip install -q --disable-pip-version-check --upgrade pip
echo "==> Installing libraries"
$V/pip install -q --disable-pip-version-check "shapely>=2.0" ezdxf fonttools pillow "pyinstaller>=6.0"
if [ -z "$(ls fonts/*.woff 2>/dev/null)" ]; then echo "==> Downloading fonts"; $V/python sign_maker.py --download-fonts fonts; fi
echo "==> Packing sign_maker"
$V/pyinstaller --noconfirm --clean --onefile --name sign_maker --distpath build/dist --workpath build/work --specpath build \
  --add-data "$PWD/fonts:fonts" --collect-all shapely --collect-data ezdxf --collect-submodules ezdxf \
  --hidden-import fontTools.ttLib.woff2 --collect-submodules fontTools.ttLib.tables \
  --exclude-module tkinter --exclude-module matplotlib --exclude-module PyQt5 --exclude-module pytest sign_maker.py >build/pyinstaller.log 2>&1 \
  || { echo "Build failed - see build/pyinstaller.log"; exit 1; }
echo "==> Testing"
rm -rf build/selftest
build/dist/sign_maker --name HAWLEY --letter H --decor flower --out build/selftest >/dev/null
ls build/selftest/*.dxf >/dev/null || { echo "Self-test failed."; exit 1; }
mkdir -p "Sign Maker"
cp build/dist/sign_maker "Sign Maker/"; cp "example names.csv" "Sign Maker/"
rm -rf build
echo
echo "Done: Sign Maker/sign_maker  - run it with:  ./\"Sign Maker\"/sign_maker"
echo "(The designer opens in Chrome/Chromium/Edge/Brave app mode. Files go to a 'signs' folder next to it.)"
