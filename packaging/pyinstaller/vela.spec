# -*- mode: python ; coding: utf-8 -*-
"""Cross-platform PyInstaller spec for Vela (Windows & Linux).

Produces a single standalone directory bundle (`dist/vela/`) containing:
  - `vela` (windowed GUI entrypoint calling `vela start`)
  - `vela-service` (console/background voice service entrypoint calling `vela run`)

Hard Rule #2: NEVER bundle PyTorch or NeMo at runtime. All speech/wake/VAD/speaker
models execute exclusively via ONNX (`sherpa-onnx` / `onnxruntime`).
"""

from __future__ import annotations

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]  # noqa: F821
ENTRY_VELA = ROOT / "packaging" / "pyinstaller" / "entry_vela.py"
ENTRY_SERVICE = ROOT / "packaging" / "pyinstaller" / "entry_service.py"
ICON_PNG = ROOT / "packaging" / "assets" / "vela-icon.png"
ICON_SVG = ROOT / "packaging" / "assets" / "vela-icon.svg"
ICON_ICO = ROOT / "packaging" / "assets" / "vela-icon.ico"

# Hard Rule #2: explicitly exclude PyTorch / NeMo and dev-only tooling.
EXCLUDES = [
    "torch",
    "torchaudio",
    "torchvision",
    "nemo",
    "nemo_toolkit",
    "pytorch_lightning",
    "lightning",
    "pytest",
    "ruff",
    "tkinter",
    "matplotlib",
    "scipy.tests",
    "numpy.tests",
]

# Required static package data: default config, language packs, and app icons.
DATAS: list[tuple[str, str]] = [
    (str(ROOT / "vela" / "default_config.toml"), "vela"),
    (str(ICON_SVG), "packaging/assets"),
    (str(ICON_PNG), "packaging/assets"),
]
for lang_file in sorted((ROOT / "vela" / "lang").rglob("*")):
    if lang_file.is_file() and "__pycache__" not in lang_file.parts:
        rel_dir = lang_file.parent.relative_to(ROOT).as_posix()
        DATAS.append((str(lang_file), rel_dir))

# Dynamic native libraries for ONNX Runtime, sherpa-onnx, sounddevice, and piper.
BINARIES: list[tuple[str, str]] = []
for pkg in ("sherpa_onnx", "onnxruntime", "_sounddevice_data"):
    try:
        BINARIES.extend(collect_dynamic_libs(pkg))
    except Exception:
        pass

HIDDEN_IMPORTS: list[str] = [
    "vela",
    "vela.__main__",
    "vela.platform.linux" if sys.platform != "win32" else "vela.platform.windows",
    "sherpa_onnx",
    "onnxruntime",
    "sounddevice",
    "piper",
    "psutil",
]
for optional_pkg in ("PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"):
    HIDDEN_IMPORTS.append(optional_pkg)
if sys.platform == "win32":
    HIDDEN_IMPORTS.extend(["pycaw", "comtypes", "win32api", "win32gui", "win32process"])
try:
    HIDDEN_IMPORTS.extend(collect_submodules("vela.skills"))
except Exception:
    pass

# Pick platform-appropriate icon if available (Pillow enables PNG->ICO on Windows).
EXE_ICON: str | None = None
if ICON_ICO.is_file():
    EXE_ICON = str(ICON_ICO)
elif ICON_PNG.is_file():
    EXE_ICON = str(ICON_PNG)

a_vela = Analysis(  # noqa: F821
    [str(ENTRY_VELA)],
    pathex=[str(ROOT)],
    binaries=BINARIES,
    datas=DATAS,
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)

a_service = Analysis(  # noqa: F821
    [str(ENTRY_SERVICE)],
    pathex=[str(ROOT)],
    binaries=BINARIES,
    datas=DATAS,
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)

# On Linux, strip host core system libraries so PyInstaller never bundles
# newer runner glibc-bound libs (e.g. GLIBC 2.43) that fail on Mint / Ubuntu 22.04+.
LINUX_SYSTEM_LIB_PREFIXES = (
    "libglib-2.0.so",
    "libgobject-2.0.so",
    "libgio-2.0.so",
    "libgmodule-2.0.so",
    "libgthread-2.0.so",
    "liblcms2.so",
    "libtinfo.so",
    "libstdc++.so",
    "libgcc_s.so",
    "libfontconfig.so",
    "libfreetype.so",
)


def _strip_linux_system_libs(binaries):
    return [
        entry
        for entry in binaries
        if not Path(entry[0]).name.startswith(LINUX_SYSTEM_LIB_PREFIXES)
    ]


if sys.platform.startswith("linux"):
    a_vela.binaries[:] = _strip_linux_system_libs(a_vela.binaries)
    a_service.binaries[:] = _strip_linux_system_libs(a_service.binaries)

MERGE(  # noqa: F821
    (a_vela, "vela", "vela"),
    (a_service, "vela-service", "vela-service"),
)

pyz_vela = PYZ(a_vela.pure)  # noqa: F821
exe_vela = EXE(  # noqa: F821
    pyz_vela,
    a_vela.scripts,
    [],
    exclude_binaries=True,
    name="vela",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=EXE_ICON,
)

pyz_service = PYZ(a_service.pure)  # noqa: F821
exe_service = EXE(  # noqa: F821
    pyz_service,
    a_service.scripts,
    [],
    exclude_binaries=True,
    name="vela-service",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    icon=EXE_ICON,
)

coll = COLLECT(  # noqa: F821
    exe_vela,
    a_vela.binaries,
    a_vela.datas,
    exe_service,
    a_service.binaries,
    a_service.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="vela",
)
