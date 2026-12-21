"""Cross-platform user-level login autostart integration (zero admin/sudo rights).

Supports:
- Linux: user systemd unit (`~/.config/systemd/user/vela.service` with `CPUWeight=20`),
  XDG desktop autostart (`~/.config/autostart/vela-ui.desktop`), and application menu
  entry (`~/.local/share/applications/vela.desktop`).
- Windows: per-user `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run` value
  `"Vela"` pointing to `"<pythonw.exe>" -m vela start --tray`.

All filesystem paths, subprocess runners, and registry access are injectable so unit
tests never mutate the real OS, systemd, `~/.config`, or Windows Registry.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

Runner = Callable[[Sequence[str], float], subprocess.CompletedProcess[str] | None]

SYSTEMD_UNIT_NAME = "vela.service"
AUTOSTART_DESKTOP_NAME = "vela-ui.desktop"
APP_MENU_DESKTOP_NAME = "vela.desktop"
WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS_RUN_VALUE = "Vela"


@dataclass(frozen=True)
class AutostartStatus:
    """Current user-level login autostart status."""

    enabled: bool
    platform: str
    details: str


class RegistryBackend(Protocol):
    """Minimal injectable HKCU registry interface for Windows autostart."""

    def get_value(self, key_path: str, name: str) -> str | None: ...

    def set_value(self, key_path: str, name: str, value: str) -> None: ...

    def delete_value(self, key_path: str, name: str) -> bool: ...


class _WinRegBackend:
    """Real `winreg` HKCU backend (imported lazily so non-Windows platforms never fail)."""

    def get_value(self, key_path: str, name: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, name)
                return str(value)
        except OSError:
            return None

    def set_value(self, key_path: str, name: str, value: str) -> None:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    def delete_value(self, key_path: str, name: str) -> bool:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return False


def _default_runner(args: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, PermissionError, OSError, subprocess.TimeoutExpired):
        return None


def _normalize_platform(platform: str | None) -> str:
    plat = (sys.platform if platform is None else platform).strip().lower()
    if plat.startswith("linux"):
        return "linux"
    if plat in ("win32", "windows"):
        return "windows"
    return plat or "unknown"


def resolve_pythonw(python_exe: str | Path | None = None) -> Path:
    """Return sibling `pythonw.exe` when present so Windows login launch shows no console."""
    exe = Path(python_exe) if python_exe is not None else Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return exe
    candidate = exe.with_name("pythonw.exe")
    if candidate.is_file():
        return candidate
    return exe


def default_icon_ref() -> str:
    """Return repo SVG icon path if present, else installed icon theme name `vela`."""
    repo_svg = Path(__file__).resolve().parents[2] / "packaging" / "assets" / "vela-icon.svg"
    if repo_svg.is_file():
        return str(repo_svg)
    return "vela"


def _format_posix_exec(python_exe: str | Path, *args: str) -> str:
    raw = str(python_exe)
    if any(ch.isspace() or ch in {'"', "\\"} for ch in raw):
        escaped = raw.replace("\\", "\\\\").replace('"', '\\"')
        exe_part = f'"{escaped}"'
    else:
        exe_part = raw
    return " ".join([exe_part, *args])


def render_systemd_unit(python_exe: str | Path) -> str:
    """Render `~/.config/systemd/user/vela.service` content."""
    exec_start = _format_posix_exec(python_exe, "-m", "vela", "run")
    return (
        "[Unit]\n"
        "Description=Vela offline voice assistant service\n"
        "After=default.target sound.target pipewire.service pulseaudio.service\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={exec_start}\n"
        "Restart=on-failure\n"
        "RestartSec=3\n"
        "CPUWeight=20\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def render_autostart_desktop(python_exe: str | Path, *, icon: str | Path | None = None) -> str:
    """Render `~/.config/autostart/vela-ui.desktop` content."""
    exec_cmd = _format_posix_exec(python_exe, "-m", "vela", "ui", "--tray")
    icon_val = str(icon) if icon is not None else default_icon_ref()
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=Vela UI\n"
        "Comment=Vela voice assistant tray and monochrome orb overlay\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon_val}\n"
        "Terminal=false\n"
        "StartupNotify=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def render_app_menu_desktop(python_exe: str | Path, *, icon: str | Path | None = None) -> str:
    """Render `~/.local/share/applications/vela.desktop` content."""
    exec_cmd = _format_posix_exec(python_exe, "-m", "vela", "start")
    icon_val = str(icon) if icon is not None else default_icon_ref()
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=Vela\n"
        "Comment=Offline Tamil + English voice assistant\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon_val}\n"
        "Terminal=false\n"
        "Categories=Utility;AudioVideo;\n"
        "StartupWMClass=vela\n"
    )


def is_frozen_executable(exe: str | Path | None = None, *, frozen: bool | None = None) -> bool:
    """Return True when launching a standalone frozen `vela` / `vela.exe` binary."""
    if frozen is not None:
        return bool(frozen)
    target = Path(exe) if exe is not None else Path(sys.executable)
    if target.name.lower() in ("vela.exe", "vela"):
        return True
    return bool(getattr(sys, "frozen", False)) and target == Path(sys.executable)


def render_windows_run_command(
    python_exe: str | Path | None = None,
    *,
    frozen: bool | None = None,
) -> str:
    """Render the `HKCU\\...\\Run\\Vela` command string for frozen `.exe` or `pythonw.exe`."""
    raw_exe = Path(python_exe) if python_exe is not None else Path(sys.executable)
    if is_frozen_executable(raw_exe, frozen=frozen):
        return f'"{raw_exe}" start --tray'
    exe = resolve_pythonw(raw_exe)
    return f'"{exe}" -m vela start --tray'


def _linux_paths(
    *,
    home: Path | None = None,
    config_home: Path | None = None,
    data_home: Path | None = None,
) -> tuple[Path, Path, Path]:
    if config_home is not None:
        cfg = Path(config_home)
    elif home is not None:
        cfg = Path(home) / ".config"
    else:
        cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))

    if data_home is not None:
        data = Path(data_home)
    elif home is not None:
        data = Path(home) / ".local" / "share"
    else:
        data = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))

    return (
        cfg / "systemd" / "user" / SYSTEMD_UNIT_NAME,
        cfg / "autostart" / AUTOSTART_DESKTOP_NAME,
        data / "applications" / APP_MENU_DESKTOP_NAME,
    )


def _ok(cp: subprocess.CompletedProcess[str] | None) -> bool:
    return cp is not None and cp.returncode == 0


def enable_autostart(
    *,
    platform: str | None = None,
    python_exe: str | Path | None = None,
    home: Path | None = None,
    config_home: Path | None = None,
    data_home: Path | None = None,
    runner: Runner | None = None,
    registry: RegistryBackend | None = None,
    icon: str | Path | None = None,
) -> AutostartStatus:
    """Enable user-level automatic startup at login (no admin/sudo required)."""
    plat = _normalize_platform(platform)
    exe: str | Path = python_exe if python_exe is not None else Path(sys.executable)

    if plat == "linux":
        run = runner or _default_runner
        service_file, autostart_file, app_menu_file = _linux_paths(
            home=home, config_home=config_home, data_home=data_home
        )
        service_file.parent.mkdir(parents=True, exist_ok=True)
        autostart_file.parent.mkdir(parents=True, exist_ok=True)
        app_menu_file.parent.mkdir(parents=True, exist_ok=True)

        service_file.write_text(render_systemd_unit(exe), encoding="utf-8")
        autostart_file.write_text(render_autostart_desktop(exe, icon=icon), encoding="utf-8")
        app_menu_file.write_text(render_app_menu_desktop(exe, icon=icon), encoding="utf-8")

        cp_reload = run(["systemctl", "--user", "daemon-reload"], 5.0)
        cp_enable = run(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT_NAME], 5.0)

        if _ok(cp_reload) and _ok(cp_enable):
            systemd_note = "systemd user service enabled and started"
        elif cp_reload is None or cp_enable is None:
            systemd_note = "systemctl not found (unit files written; enable when systemd is active)"
        else:
            err = (cp_enable.stderr or cp_reload.stderr or "").strip()
            systemd_note = (
                f"systemd user session unavailable ({err})"
                if err
                else "systemd user session unavailable (unit files written)"
            )

        return AutostartStatus(
            enabled=True,
            platform="linux",
            details=(
                f"Installed {service_file}, {autostart_file}, and {app_menu_file}; {systemd_note}."
            ),
        )

    if plat == "windows":
        reg = registry or _WinRegBackend()
        cmd = render_windows_run_command(exe)
        reg.set_value(WINDOWS_RUN_KEY, WINDOWS_RUN_VALUE, cmd)
        return AutostartStatus(
            enabled=True,
            platform="windows",
            details=f"Registered HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_RUN_VALUE} = {cmd}",
        )

    return AutostartStatus(
        enabled=False,
        platform=plat,
        details=f"Autostart is not supported on platform '{plat}'.",
    )


def disable_autostart(
    *,
    platform: str | None = None,
    home: Path | None = None,
    config_home: Path | None = None,
    data_home: Path | None = None,
    runner: Runner | None = None,
    registry: RegistryBackend | None = None,
) -> AutostartStatus:
    """Disable user-level automatic startup at login."""
    plat = _normalize_platform(platform)

    if plat == "linux":
        run = runner or _default_runner
        service_file, autostart_file, _app_menu_file = _linux_paths(
            home=home, config_home=config_home, data_home=data_home
        )
        cp_disable = run(["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT_NAME], 5.0)
        service_file.unlink(missing_ok=True)
        autostart_file.unlink(missing_ok=True)
        if cp_disable is not None:
            run(["systemctl", "--user", "daemon-reload"], 5.0)

        if _ok(cp_disable):
            systemd_note = "systemd user service disabled and stopped"
        elif cp_disable is None:
            systemd_note = "systemctl not found"
        else:
            systemd_note = "systemd user session unavailable"

        return AutostartStatus(
            enabled=False,
            platform="linux",
            details=f"Removed {service_file} and {autostart_file}; {systemd_note}.",
        )

    if plat == "windows":
        reg = registry or _WinRegBackend()
        removed = reg.delete_value(WINDOWS_RUN_KEY, WINDOWS_RUN_VALUE)
        detail = (
            f"Removed HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_RUN_VALUE}."
            if removed
            else f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_RUN_VALUE} was not set."
        )
        return AutostartStatus(enabled=False, platform="windows", details=detail)

    return AutostartStatus(
        enabled=False,
        platform=plat,
        details=f"Autostart is not supported on platform '{plat}'.",
    )


def autostart_status(
    *,
    platform: str | None = None,
    home: Path | None = None,
    config_home: Path | None = None,
    data_home: Path | None = None,
    runner: Runner | None = None,
    registry: RegistryBackend | None = None,
) -> AutostartStatus:
    """Inspect whether user-level login autostart is currently enabled."""
    plat = _normalize_platform(platform)

    if plat == "linux":
        run = runner or _default_runner
        service_file, autostart_file, app_menu_file = _linux_paths(
            home=home, config_home=config_home, data_home=data_home
        )
        unit_exists = service_file.is_file()
        ui_exists = autostart_file.is_file()
        menu_exists = app_menu_file.is_file()

        cp = run(["systemctl", "--user", "is-enabled", SYSTEMD_UNIT_NAME], 5.0)
        if _ok(cp):
            assert cp is not None
            systemd_state = (cp.stdout or "enabled").strip() or "enabled"
        elif cp is not None and (cp.stdout or "").strip().lower() in {
            "disabled",
            "masked",
            "static",
        }:
            systemd_state = cp.stdout.strip().lower()
        else:
            systemd_state = "unavailable"

        enabled = unit_exists and ui_exists and systemd_state not in {"disabled", "masked"}
        parts = [
            f"unit={'present' if unit_exists else 'missing'}",
            f"ui-autostart={'present' if ui_exists else 'missing'}",
            f"app-menu={'present' if menu_exists else 'missing'}",
            f"systemd={systemd_state}",
        ]
        return AutostartStatus(enabled=enabled, platform="linux", details=", ".join(parts))

    if plat == "windows":
        reg = registry or _WinRegBackend()
        val = reg.get_value(WINDOWS_RUN_KEY, WINDOWS_RUN_VALUE)
        enabled = bool(val and val.strip())
        detail = (
            f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_RUN_VALUE} = {val}"
            if enabled
            else f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_RUN_VALUE} not set"
        )
        return AutostartStatus(enabled=enabled, platform="windows", details=detail)

    return AutostartStatus(
        enabled=False,
        platform=plat,
        details=f"Autostart is not supported on platform '{plat}'.",
    )
