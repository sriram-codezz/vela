#!/usr/bin/env bash
# Prepare a standard Linux AppDir for Vela and build a portable .AppImage if
# appimagetool is available on PATH (no sudo required).
#
# Usage:
#   ./packaging/linux/build_appimage.sh
#   ./packaging/linux/build_appimage.sh --offline-full
#   ./packaging/linux/build_appimage.sh --offline-full --models-dir /path/to/models

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

OFFLINE_FULL=0
MODELS_SRC="${VELA_MODELS_DIR:-${HOME}/.local/share/vela/models}"
PYINSTALLER_DIR="${ROOT_DIR}/dist/vela"
APPDIR="${ROOT_DIR}/build/Vela.AppDir"
OUT_DIR="${ROOT_DIR}/dist"
VERSION=""

usage() {
    cat <<'EOF'
Usage: build_appimage.sh [options]

Options:
  --offline-full           Bundle pre-downloaded ONNX models into AppDir/usr/share/vela/models
  --models-dir PATH        Source models directory for --offline-full
                           (default: $VELA_MODELS_DIR or ~/.local/share/vela/models)
  --pyinstaller-dir PATH   Frozen PyInstaller bundle directory (default: dist/vela)
  --appdir PATH            Staging AppDir path (default: build/Vela.AppDir)
  --output-dir PATH        Output directory for the .AppImage (default: dist)
  --version VER            Override version (default: read from pyproject.toml)
  -h, --help               Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --offline-full)
            OFFLINE_FULL=1
            shift
            ;;
        --models-dir)
            MODELS_SRC="$2"
            shift 2
            ;;
        --pyinstaller-dir)
            PYINSTALLER_DIR="$2"
            shift 2
            ;;
        --appdir)
            APPDIR="$2"
            shift 2
            ;;
        --output-dir)
            OUT_DIR="$2"
            shift 2
            ;;
        --version)
            VERSION="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ -z "${VERSION}" ]]; then
    VERSION="$(sed -nE 's/^version[[:space:]]*=[[:space:]]*"([^"]+)"/\1/p' "${ROOT_DIR}/pyproject.toml" | head -n 1)"
    VERSION="${VERSION:-0.0.1}"
fi

if [[ "${OFFLINE_FULL}" -eq 1 ]]; then
    APPIMAGE_NAME="Vela-${VERSION}-offline-full-x86_64.AppImage"
else
    APPIMAGE_NAME="Vela-${VERSION}-x86_64.AppImage"
fi

mkdir -p "${OUT_DIR}"
OUT_APPIMAGE="${OUT_DIR}/${APPIMAGE_NAME}"

rm -rf "${APPDIR}"
mkdir -p \
    "${APPDIR}/usr/bin" \
    "${APPDIR}/usr/lib" \
    "${APPDIR}/usr/share/applications" \
    "${APPDIR}/usr/share/icons/hicolor/256x256/apps" \
    "${APPDIR}/usr/share/icons/hicolor/scalable/apps"

# Install frozen PyInstaller bundle if present; otherwise install a clean launcher wrapper.
if [[ -d "${PYINSTALLER_DIR}" && -x "${PYINSTALLER_DIR}/vela" ]]; then
    mkdir -p "${APPDIR}/opt/vela"
    cp -a "${PYINSTALLER_DIR}/." "${APPDIR}/opt/vela/"
    ln -sf ../../opt/vela/vela "${APPDIR}/usr/bin/vela"
    if [[ -x "${PYINSTALLER_DIR}/vela-service" ]]; then
        ln -sf ../../opt/vela/vela-service "${APPDIR}/usr/bin/vela-service"
    fi
else
    cat > "${APPDIR}/usr/bin/vela" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
for candidate in \
    "${VELA_VENV:-}" \
    "${XDG_DATA_HOME:-${HOME}/.local/share}/vela/venv"; do
    if [[ -n "${candidate}" && -x "${candidate}/bin/python" ]]; then
        exec "${candidate}/bin/python" -m vela "$@"
    fi
done
exec python3 -m vela "$@"
EOF
    chmod 0755 "${APPDIR}/usr/bin/vela"
fi

# Bundle libxcb-cursor.so.0 (required by Qt 6 xcb platform plugin on Linux X11) if present.
XCB_CURSOR_SRC=""
for lib_path in \
    "/usr/lib/x86_64-linux-gnu/libxcb-cursor.so.0" \
    "/usr/lib64/libxcb-cursor.so.0" \
    "/usr/lib/libxcb-cursor.so.0"; do
    if [[ -e "${lib_path}" ]]; then
        XCB_CURSOR_SRC="${lib_path}"
        break
    fi
done
if [[ -z "${XCB_CURSOR_SRC}" ]] && command -v ldconfig >/dev/null 2>&1; then
    XCB_CURSOR_SRC="$(ldconfig -p 2>/dev/null | awk '/libxcb-cursor\.so\.0/ {print $NF; exit}')"
fi
if [[ -n "${XCB_CURSOR_SRC}" && -e "${XCB_CURSOR_SRC}" ]]; then
    cp -L "${XCB_CURSOR_SRC}" "${APPDIR}/usr/lib/libxcb-cursor.so.0"
    echo "Bundled libxcb-cursor.so.0 from ${XCB_CURSOR_SRC}"
fi

# Optionally bundle pre-downloaded ONNX models for the offline-full AppImage.
if [[ "${OFFLINE_FULL}" -eq 1 ]]; then
    if [[ ! -d "${MODELS_SRC}" ]]; then
        echo "Error: --offline-full requires models directory at ${MODELS_SRC}" >&2
        echo "Run: python scripts/download_models.py --preset all" >&2
        exit 1
    fi
    mkdir -p "${APPDIR}/usr/share/vela/models"
    cp -a "${MODELS_SRC}/." "${APPDIR}/usr/share/vela/models/"
fi

# Desktop entry and icon files required at AppDir root and standard hicolor paths.
sed \
    -e 's|@VELA_EXEC@|vela|g' \
    -e 's|@VELA_ICON@|vela-icon|g' \
    "${SCRIPT_DIR}/vela.desktop.in" > "${APPDIR}/vela.desktop"
cp "${APPDIR}/vela.desktop" "${APPDIR}/usr/share/applications/vela.desktop"

cp "${ROOT_DIR}/packaging/assets/vela-icon.png" "${APPDIR}/vela-icon.png"
cp "${ROOT_DIR}/packaging/assets/vela-icon.png" "${APPDIR}/.DirIcon"
cp "${ROOT_DIR}/packaging/assets/vela-icon.png" "${APPDIR}/usr/share/icons/hicolor/256x256/apps/vela-icon.png"
cp "${ROOT_DIR}/packaging/assets/vela-icon.svg" "${APPDIR}/usr/share/icons/hicolor/scalable/apps/vela-icon.svg"

# Standard AppRun entrypoint.
cat > "${APPDIR}/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="${HERE}/usr/bin:${PATH}"
export LD_LIBRARY_PATH="${HERE}/usr/lib:${LD_LIBRARY_PATH:-}"
if [[ -z "${VELA_MODELS_DIR:-}" && -d "${HERE}/usr/share/vela/models" && ! -d "${XDG_DATA_HOME:-${HOME}/.local/share}/vela/models" ]]; then
    export VELA_MODELS_DIR="${HERE}/usr/share/vela/models"
fi
if [[ $# -eq 0 ]]; then
    exec "${HERE}/usr/bin/vela" start
fi
exec "${HERE}/usr/bin/vela" "$@"
EOF
chmod 0755 "${APPDIR}/AppRun"

APPIMAGETOOL=""
if command -v appimagetool >/dev/null 2>&1; then
    APPIMAGETOOL="appimagetool"
elif command -v appimagetool-x86_64.AppImage >/dev/null 2>&1; then
    APPIMAGETOOL="appimagetool-x86_64.AppImage"
fi

if [[ -n "${APPIMAGETOOL}" ]]; then
    ARCH=x86_64 "${APPIMAGETOOL}" "${APPDIR}" "${OUT_APPIMAGE}"
    echo "Built: ${OUT_APPIMAGE}"
else
    echo "Prepared AppDir: ${APPDIR}"
    echo "appimagetool not found on PATH. Finalize with:"
    echo "  ARCH=x86_64 appimagetool \"${APPDIR}\" \"${OUT_APPIMAGE}\""
fi
