#!/usr/bin/env bash
# Build a Debian/Ubuntu/Linux Mint .deb package for Vela without requiring sudo.
#
# Usage:
#   ./packaging/linux/build_deb.sh
#   ./packaging/linux/build_deb.sh --offline-full
#   ./packaging/linux/build_deb.sh --offline-full --models-dir /path/to/models
#   ./packaging/linux/build_deb.sh --output-dir /tmp/out --pyinstaller-dir dist/vela

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

OFFLINE_FULL=0
MODELS_SRC="${VELA_MODELS_DIR:-${HOME}/.local/share/vela/models}"
PYINSTALLER_DIR="${ROOT_DIR}/dist/vela"
OUT_DIR="${ROOT_DIR}/dist"
VERSION=""

usage() {
    cat <<'EOF'
Usage: build_deb.sh [options]

Options:
  --offline-full           Bundle pre-downloaded ONNX models into /usr/share/vela/models
  --models-dir PATH        Source models directory for --offline-full
                           (default: $VELA_MODELS_DIR or ~/.local/share/vela/models)
  --pyinstaller-dir PATH   Frozen PyInstaller bundle directory (default: dist/vela)
  --output-dir PATH        Directory to write the .deb package (default: dist)
  --version VER            Override package version (default: read from pyproject.toml)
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

if ! command -v dpkg-deb >/dev/null 2>&1; then
    echo "Error: dpkg-deb is required (install the 'dpkg' package)." >&2
    exit 1
fi

if [[ -z "${VERSION}" ]]; then
    VERSION="$(sed -nE 's/^version[[:space:]]*=[[:space:]]*"([^"]+)"/\1/p' "${ROOT_DIR}/pyproject.toml" | head -n 1)"
    VERSION="${VERSION:-0.0.1}"
fi

ARCH="amd64"
if [[ "${OFFLINE_FULL}" -eq 1 ]]; then
    DEB_NAME="vela_${VERSION}_offline-full_${ARCH}.deb"
else
    DEB_NAME="vela_${VERSION}_${ARCH}.deb"
fi

mkdir -p "${OUT_DIR}"
OUT_DEB="${OUT_DIR}/${DEB_NAME}"

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR}"' EXIT
STAGE="${WORK_DIR}/pkg"

mkdir -p \
    "${STAGE}/DEBIAN" \
    "${STAGE}/usr/bin" \
    "${STAGE}/usr/share/applications" \
    "${STAGE}/etc/xdg/autostart" \
    "${STAGE}/usr/lib/systemd/user" \
    "${STAGE}/usr/share/icons/hicolor/scalable/apps" \
    "${STAGE}/usr/share/icons/hicolor/256x256/apps" \
    "${STAGE}/usr/share/pixmaps" \
    "${STAGE}/usr/share/doc/vela"

# Install either the frozen PyInstaller bundle (/opt/vela) or a venv-aware launcher.
if [[ -d "${PYINSTALLER_DIR}" && -x "${PYINSTALLER_DIR}/vela" ]]; then
    mkdir -p "${STAGE}/opt/vela"
    cp -a "${PYINSTALLER_DIR}/." "${STAGE}/opt/vela/"
    cat > "${STAGE}/usr/bin/vela" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [[ -z "${VELA_MODELS_DIR:-}" && -d "/usr/share/vela/models" && ! -d "${XDG_DATA_HOME:-${HOME}/.local/share}/vela/models" ]]; then
    export VELA_MODELS_DIR="/usr/share/vela/models"
fi
exec /opt/vela/vela "$@"
EOF
    cat > "${STAGE}/usr/bin/vela-service" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [[ -z "${VELA_MODELS_DIR:-}" && -d "/usr/share/vela/models" && ! -d "${XDG_DATA_HOME:-${HOME}/.local/share}/vela/models" ]]; then
    export VELA_MODELS_DIR="/usr/share/vela/models"
fi
if [[ -x "/opt/vela/vela-service" ]]; then
    exec /opt/vela/vela-service "$@"
fi
exec /opt/vela/vela run "$@"
EOF
else
    cat > "${STAGE}/usr/bin/vela" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [[ -z "${VELA_MODELS_DIR:-}" && -d "/usr/share/vela/models" && ! -d "${XDG_DATA_HOME:-${HOME}/.local/share}/vela/models" ]]; then
    export VELA_MODELS_DIR="/usr/share/vela/models"
fi
for candidate in \
    "${VELA_VENV:-}" \
    "${XDG_DATA_HOME:-${HOME}/.local/share}/vela/venv" \
    "/opt/vela/.venv"; do
    if [[ -n "${candidate}" && -x "${candidate}/bin/python" ]]; then
        exec "${candidate}/bin/python" -m vela "$@"
    fi
done
exec python3 -m vela "$@"
EOF
    cat > "${STAGE}/usr/bin/vela-service" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
exec /usr/bin/vela run "$@"
EOF
fi
chmod 0755 "${STAGE}/usr/bin/vela" "${STAGE}/usr/bin/vela-service"

# Render desktop, autostart, and systemd --user templates.
sed \
    -e 's|@VELA_EXEC@|/usr/bin/vela|g' \
    -e 's|@VELA_ICON@|vela|g' \
    "${SCRIPT_DIR}/vela.desktop.in" > "${STAGE}/usr/share/applications/vela.desktop"

sed \
    -e 's|@VELA_EXEC@|/usr/bin/vela|g' \
    -e 's|@VELA_ICON@|vela|g' \
    "${SCRIPT_DIR}/vela-ui-autostart.desktop.in" > "${STAGE}/etc/xdg/autostart/vela-ui-autostart.desktop"

sed \
    -e 's|@VELA_SERVICE_EXEC@|/usr/bin/vela-service|g' \
    "${SCRIPT_DIR}/vela.service.in" > "${STAGE}/usr/lib/systemd/user/vela.service"

chmod 0644 \
    "${STAGE}/usr/share/applications/vela.desktop" \
    "${STAGE}/etc/xdg/autostart/vela-ui-autostart.desktop" \
    "${STAGE}/usr/lib/systemd/user/vela.service"

# Install monochrome plasma orb icons (SVG + 256x256 PNG).
cp "${ROOT_DIR}/packaging/assets/vela-icon.svg" "${STAGE}/usr/share/icons/hicolor/scalable/apps/vela.svg"
cp "${ROOT_DIR}/packaging/assets/vela-icon.png" "${STAGE}/usr/share/icons/hicolor/256x256/apps/vela.png"
cp "${ROOT_DIR}/packaging/assets/vela-icon.png" "${STAGE}/usr/share/pixmaps/vela.png"
chmod 0644 \
    "${STAGE}/usr/share/icons/hicolor/scalable/apps/vela.svg" \
    "${STAGE}/usr/share/icons/hicolor/256x256/apps/vela.png" \
    "${STAGE}/usr/share/pixmaps/vela.png"

cp "${ROOT_DIR}/LICENSE" "${STAGE}/usr/share/doc/vela/copyright"
chmod 0644 "${STAGE}/usr/share/doc/vela/copyright"

# Optionally bundle pre-downloaded ONNX models for the offline-full package (Decision Q20).
DESC_VARIANT="Online installer (downloads ONNX models on first run)."
if [[ "${OFFLINE_FULL}" -eq 1 ]]; then
    if [[ ! -d "${MODELS_SRC}" ]]; then
        echo "Error: --offline-full requires models directory at ${MODELS_SRC}" >&2
        echo "Run: python scripts/download_models.py --preset all" >&2
        exit 1
    fi
    mkdir -p "${STAGE}/usr/share/vela/models"
    cp -a "${MODELS_SRC}/." "${STAGE}/usr/share/vela/models/"
    DESC_VARIANT="Offline-full bundle with pre-packaged ONNX models in /usr/share/vela/models."
fi

INSTALLED_KB="$(du -sk "${STAGE}" | awk '{print $1}')"

cat > "${STAGE}/DEBIAN/control" <<EOF
Package: vela
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_KB}
Depends: libxcb-cursor0
Maintainer: Vela Contributors <https://github.com/sriram-codezz/vela>
Homepage: https://github.com/sriram-codezz/vela
Description: Offline-first Tamil and English voice assistant
 Vela is a lightweight desktop voice assistant that understands English and
 Tanglish (mixed Tamil + English) and replies in English using ONNX models.
 ${DESC_VARIANT}
EOF
chmod 0644 "${STAGE}/DEBIAN/control"

# --root-owner-group avoids requiring sudo or fakeroot when building .deb archives.
if dpkg-deb --help 2>&1 | grep -q -- '--root-owner-group'; then
    dpkg-deb --root-owner-group --build "${STAGE}" "${OUT_DEB}"
else
    dpkg-deb --build "${STAGE}" "${OUT_DEB}"
fi

echo "Built: ${OUT_DEB}"
