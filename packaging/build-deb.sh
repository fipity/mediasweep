#!/bin/bash
# Build dist/mediasweep_<version>_<arch>.deb
#
# The package installs to /opt/mediasweep: the app and all its Python dependencies
# as wheels, plus a launcher, desktop entry and icon. Its postinst builds a private
# venv from those wheels (no network at install time).
#
# Build on the Ubuntu release you target, with its system python3: the wheels must
# match that Python version. Needs network access to PyPI while building.
#
#   packaging/build-deb.sh            # build
#   packaging/build-deb.sh --check    # build, then test an offline install into a temp dir
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-/usr/bin/python3}"
VERSION="$("$PY" -c "import re,sys; print(re.search(r'__version__ = \"(.+?)\"', open(sys.argv[1]).read())[1])" \
           "$ROOT/src/mediasweep/__init__.py")"
ARCH="$(dpkg --print-architecture)"
PYVER="$("$PY" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
# The bundled wheels (numpy, PySide6, blake3, ...) only fit this Python: say so, so apt refuses other releases.
PYNEXT="$("$PY" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1] + 1}")')"
OUT="$ROOT/dist"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/root"

echo "Building mediasweep $VERSION for $ARCH, Python $PYVER"

# 1. Wheels for the app and every dependency (binary wheels preferred).
"$PY" -m venv "$WORK/build-venv"
"$WORK/build-venv/bin/pip" install --quiet --upgrade pip wheel
mkdir -p "$STAGE/opt/mediasweep/wheels"
"$WORK/build-venv/bin/pip" wheel --quiet --prefer-binary --wheel-dir "$STAGE/opt/mediasweep/wheels" "$ROOT"

# 2. Launcher, desktop entry, icon, docs.
install -Dm755 "$ROOT/packaging/mediasweep.sh" "$STAGE/usr/bin/mediasweep"
install -Dm644 "$ROOT/packaging/mediasweep.desktop" "$STAGE/usr/share/applications/mediasweep.desktop"
install -Dm644 "$ROOT/src/mediasweep/resources/mediasweep.svg" \
               "$STAGE/usr/share/icons/hicolor/scalable/apps/mediasweep.svg"
install -Dm644 "$ROOT/packaging/debian/copyright" "$STAGE/usr/share/doc/mediasweep/copyright"
install -Dm644 "$ROOT/README.md" "$STAGE/usr/share/doc/mediasweep/README.md"

# Only root may change installed files, whatever the builder's umask.
chmod -R u=rwX,go=rX "$STAGE"
chmod 755 "$STAGE/usr/bin/mediasweep"

# 3. Control files.
mkdir -p "$STAGE/DEBIAN"
for s in postinst prerm postrm; do
    sed "s/@PYVER@/$PYVER/g" "$ROOT/packaging/debian/$s" > "$STAGE/DEBIAN/$s"
    chmod 755 "$STAGE/DEBIAN/$s"
done
SIZE="$(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)"
SIZE=$((SIZE * 3))   # the venv built on install roughly doubles what the wheels take
sed -e "s/@VERSION@/$VERSION/" -e "s/@ARCH@/$ARCH/" -e "s/@SIZE@/$SIZE/" \
    -e "s/@PYVER@/$PYVER/" -e "s/@PYNEXT@/$PYNEXT/" \
    "$ROOT/packaging/debian/control.in" > "$STAGE/DEBIAN/control"

mkdir -p "$OUT"
DEB="$OUT/mediasweep_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$DEB" >/dev/null
echo "Built $DEB ($(du -h "$DEB" | cut -f1))"

if [ "${1:-}" = "--check" ]; then
    # Install the same way postinst does, but into a temp folder, offline, and start the app headless.
    CHECK="$WORK/check"
    dpkg-deb -x "$DEB" "$CHECK"
    "$PY" -m venv "$CHECK/venv"
    "$CHECK/venv/bin/pip" install --quiet --no-index --no-cache-dir --find-links "$CHECK/opt/mediasweep/wheels" mediasweep
    HOME_TMP="$WORK/home"
    mkdir -p "$HOME_TMP"
    HOME="$HOME_TMP" XDG_CONFIG_HOME="$HOME_TMP/.config" XDG_CACHE_HOME="$HOME_TMP/.cache" \
    XDG_DATA_HOME="$HOME_TMP/.local/share" QT_QPA_PLATFORM=offscreen "$CHECK/venv/bin/python" - <<'PYEOF'
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
import mediasweep
from mediasweep.ui.main_window import MainWindow
app = QApplication([])
w = MainWindow()
w.show()
QTimer.singleShot(500, app.quit)
app.exec()
print(f"Offline install OK: mediasweep {mediasweep.__version__} starts ({w.stack.count()} pages)")
PYEOF
fi
