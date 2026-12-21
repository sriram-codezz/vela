"""Offline unit tests for desktop packaging assets and build scripts."""

from __future__ import annotations

import ast
import os
import shutil
import stat
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGING_DIR = REPO_ROOT / "packaging"
ASSETS_DIR = PACKAGING_DIR / "assets"
LINUX_DIR = PACKAGING_DIR / "linux"
WINDOWS_DIR = PACKAGING_DIR / "windows"
PYINSTALLER_DIR = PACKAGING_DIR / "pyinstaller"


def test_svg_icon_exists_and_is_valid() -> None:
    svg_path = ASSETS_DIR / "vela-icon.svg"
    assert svg_path.is_file()
    assert 0 < svg_path.stat().st_size < 25 * 1024

    root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
    assert root.tag.endswith("svg")
    assert root.attrib.get("width") == "256"
    assert root.attrib.get("height") == "256"
    assert root.attrib.get("viewBox") == "0 0 256 256"


def test_png_icon_exists_is_valid_256x256_and_compact() -> None:
    png_path = ASSETS_DIR / "vela-icon.png"
    assert png_path.is_file()
    raw = png_path.read_bytes()
    assert 0 < len(raw) < 25 * 1024
    # Standard PNG signature + IHDR chunk header
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert raw[12:16] == b"IHDR"
    width, height = struct.unpack(">II", raw[16:24])
    assert (width, height) == (256, 256)


def test_pyinstaller_spec_excludes_torch_and_bundles_required_assets() -> None:
    spec_path = PYINSTALLER_DIR / "vela.spec"
    assert spec_path.is_file()
    source = spec_path.read_text(encoding="utf-8")

    # Must be valid Python syntax
    tree = ast.parse(source, filename=str(spec_path))

    # Extract EXCLUDES list literals to verify Hard Rule #2
    excludes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "EXCLUDES":
                    if isinstance(node.value, (ast.List, ast.Tuple)):
                        for elt in node.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                excludes.add(elt.value)

    for forbidden in ("torch", "torchaudio", "torchvision", "nemo"):
        assert forbidden in excludes, f"vela.spec must exclude {forbidden} (Hard Rule #2)"

    assert "default_config.toml" in source
    assert '"lang"' in source or "'lang'" in source
    assert "vela-icon" in source
    assert 'name="vela"' in source
    assert 'name="vela-service"' in source


def test_release_workflow_pins_linux_build_to_ubuntu_22_04() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
    assert wf_path.is_file()
    lines = wf_path.read_text(encoding="utf-8").splitlines()

    in_build_linux = False
    linux_runs_on: str | None = None
    for line in lines:
        stripped = line.strip()
        if line.startswith("  ") and not line.startswith("    ") and stripped.endswith(":"):
            in_build_linux = stripped == "build-linux:"
            continue
        if in_build_linux and stripped.startswith("runs-on:"):
            linux_runs_on = stripped.split(":", 1)[1].strip()
            break

    assert linux_runs_on == "ubuntu-22.04", (
        f"release.yml build-linux must pin runs-on to ubuntu-22.04 (got {linux_runs_on!r})"
    )


def test_pyinstaller_spec_strips_linux_host_system_libs() -> None:
    spec_path = PYINSTALLER_DIR / "vela.spec"
    source = spec_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(spec_path))

    stripped_prefixes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "LINUX_SYSTEM_LIB_PREFIXES":
                    if isinstance(node.value, (ast.List, ast.Tuple)):
                        for elt in node.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                stripped_prefixes.add(elt.value)

    for required_lib in (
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
    ):
        assert required_lib in stripped_prefixes, (
            f"vela.spec must strip Linux host system library {required_lib!r}"
        )

    assert 'sys.platform.startswith("linux")' in source
    assert "a_vela.binaries" in source
    assert "a_service.binaries" in source


def test_pyinstaller_entrypoints_exist_and_parse() -> None:
    for filename, expected_cmd in (
        ("entry_vela.py", "start"),
        ("entry_service.py", "run"),
    ):
        path = PYINSTALLER_DIR / filename
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        ast.parse(text, filename=str(path))
        assert f'"{expected_cmd}"' in text


def test_windows_inno_setup_script_rules_and_offline_full() -> None:
    iss_path = WINDOWS_DIR / "vela.iss"
    assert iss_path.is_file()
    text = iss_path.read_text(encoding="utf-8")

    # Hard Rule #7: per-user install without admin privileges
    assert "PrivilegesRequired=lowest" in text
    assert "DefaultDirName={autopf}\\Vela" in text
    assert "Start Vela at Windows login" in text
    assert r'Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"' in text
    assert "Root: HKCU;" in text
    reg_run_lines = [
        line
        for line in text.splitlines()
        if r'Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"' in line
    ]
    assert reg_run_lines and "start --tray" in reg_run_lines[0]
    # Autostart task must be enabled by default (not unchecked)
    autostart_lines = [line for line in text.splitlines() if 'Name: "autostart"' in line]
    assert autostart_lines and "unchecked" not in autostart_lines[0]
    # Launches after install and supports offline-full bundling (Decision Q20)
    assert "[Run]" in text
    assert "postinstall" in text
    assert "#ifdef OFFLINE_FULL" in text
    assert "{localappdata}\\vela\\models" in text
    # Future-proof in-place upgrades: clean stale _internal and stop running Vela
    assert "[InstallDelete]" in text
    assert "{app}\\_internal" in text
    assert "PrepareToInstall" in text
    assert "VersionInfoVersion=" in text
    assert (ASSETS_DIR / "vela-icon.ico").is_file()
    assert (WINDOWS_DIR / "build_installer.ps1").is_file()
    assert (REPO_ROOT / ".github" / "workflows" / "release.yml").is_file()


def test_linux_systemd_service_template_keys() -> None:
    service_path = LINUX_DIR / "vela.service.in"
    assert service_path.is_file()
    text = service_path.read_text(encoding="utf-8")

    for required in (
        "[Unit]",
        "[Service]",
        "[Install]",
        "ExecStart=",
        "CPUWeight=20",
        "Restart=on-failure",
        "WantedBy=",
    ):
        assert required in text


def test_linux_desktop_and_autostart_templates() -> None:
    for filename in ("vela.desktop.in", "vela-ui-autostart.desktop.in"):
        path = LINUX_DIR / filename
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        for required in (
            "[Desktop Entry]",
            "Type=Application",
            "Name=Vela",
            "Exec=",
            "Icon=",
            "StartupWMClass=vela",
            "Categories=Utility;AudioVideo;",
        ):
            assert required in text, f"{filename} missing {required}"

    app_text = (LINUX_DIR / "vela.desktop.in").read_text(encoding="utf-8")
    assert "Exec=@VELA_EXEC@ start\n" in app_text
    assert "--tray" not in app_text

    autostart_text = (LINUX_DIR / "vela-ui-autostart.desktop.in").read_text(encoding="utf-8")
    assert "Exec=@VELA_EXEC@ start --tray" in autostart_text
    assert "X-GNOME-Autostart-enabled=true" in autostart_text


def test_linux_build_scripts_contents_and_permissions() -> None:
    deb_script = LINUX_DIR / "build_deb.sh"
    appimage_script = LINUX_DIR / "build_appimage.sh"
    assert deb_script.is_file()
    assert appimage_script.is_file()

    if os.name == "posix":
        assert bool(deb_script.stat().st_mode & stat.S_IXUSR)
        assert bool(appimage_script.stat().st_mode & stat.S_IXUSR)

    deb_text = deb_script.read_text(encoding="utf-8")
    deb_code_lines = [line for line in deb_text.splitlines() if not line.lstrip().startswith("#")]
    assert "Depends: libxcb-cursor0" in deb_text
    assert "dpkg-deb" in deb_text
    assert "--offline-full" in deb_text
    assert "/usr/share/vela/models" in deb_text
    assert not any("sudo " in line for line in deb_code_lines)

    app_text = appimage_script.read_text(encoding="utf-8")
    assert "AppRun" in app_text
    assert "vela.desktop" in app_text
    assert "vela-icon.png" in app_text
    assert "libxcb-cursor.so.0" in app_text
    assert "appimagetool" in app_text
    assert "--offline-full" in app_text


def test_publish_docs_cover_required_workflows() -> None:
    doc_path = REPO_ROOT / "docs" / "PUBLISH.md"
    assert doc_path.is_file()
    text = doc_path.read_text(encoding="utf-8")

    for expected in (
        "vela autostart enable",
        "vela start",
        "build_deb.sh",
        "build_appimage.sh",
        "--offline-full",
        "/DOFFLINE_FULL",
        "vela.iss",
        "hey_jarvis",
        "CC BY-NC-SA",
        "hey_vela",
    ):
        assert expected in text, f"docs/PUBLISH.md missing {expected!r}"


@pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("dpkg-deb") is None,
    reason="Linux dpkg-deb smoke test",
)
def test_build_deb_and_appdir_smoke_in_temp_dir(tmp_path: Path) -> None:
    # Standard online .deb
    out_dir = tmp_path / "dist"
    res = subprocess.run(
        [str(LINUX_DIR / "build_deb.sh"), "--output-dir", str(out_dir), "--version", "0.0.1"],
        check=True,
        capture_output=True,
        text=True,
    )
    deb_file = out_dir / "vela_0.0.1_amd64.deb"
    assert deb_file.is_file(), res.stdout + res.stderr

    info = subprocess.run(
        ["dpkg-deb", "--info", str(deb_file)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "Package: vela" in info
    assert "Depends: libxcb-cursor0" in info

    contents = subprocess.run(
        ["dpkg-deb", "--contents", str(deb_file)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for expected_path in (
        "./usr/bin/vela",
        "./usr/share/applications/vela.desktop",
        "./etc/xdg/autostart/vela-ui-autostart.desktop",
        "./usr/lib/systemd/user/vela.service",
        "./usr/share/icons/hicolor/256x256/apps/vela.png",
        "./usr/share/icons/hicolor/scalable/apps/vela.svg",
    ):
        assert expected_path in contents

    # Offline-full .deb with fake model directory
    fake_models = tmp_path / "fake_models"
    (fake_models / "vad").mkdir(parents=True)
    (fake_models / "vad" / "silero_vad.onnx").write_bytes(b"fake-onnx")
    subprocess.run(
        [
            str(LINUX_DIR / "build_deb.sh"),
            "--offline-full",
            "--models-dir",
            str(fake_models),
            "--output-dir",
            str(out_dir),
            "--version",
            "0.0.1",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    offline_deb = out_dir / "vela_0.0.1_offline-full_amd64.deb"
    assert offline_deb.is_file()
    offline_contents = subprocess.run(
        ["dpkg-deb", "--contents", str(offline_deb)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "./usr/share/vela/models/vad/silero_vad.onnx" in offline_contents

    # AppImage AppDir preparation
    appdir = tmp_path / "Vela.AppDir"
    subprocess.run(
        [
            str(LINUX_DIR / "build_appimage.sh"),
            "--appdir",
            str(appdir),
            "--output-dir",
            str(out_dir),
            "--version",
            "0.0.1",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert (appdir / "AppRun").is_file()
    assert bool((appdir / "AppRun").stat().st_mode & stat.S_IXUSR)
    assert (appdir / "vela.desktop").is_file()
    assert (appdir / "vela-icon.png").is_file()
