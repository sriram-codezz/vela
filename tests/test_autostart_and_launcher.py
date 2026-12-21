"""Offline CI-safe unit tests for cross-platform autostart, launcher, CLI, and settings toggle.

Never touches real `~/.config`, real systemd, real Windows Registry, or real processes.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import vela.__main__ as cli_mod
from vela.service.autostart import (
    APP_MENU_DESKTOP_NAME,
    AUTOSTART_DESKTOP_NAME,
    SYSTEMD_UNIT_NAME,
    WINDOWS_RUN_KEY,
    WINDOWS_RUN_VALUE,
    AutostartStatus,
    autostart_status,
    disable_autostart,
    enable_autostart,
    render_windows_run_command,
    resolve_pythonw,
)
from vela.service.ipc import IpcClient, IpcServer
from vela.service.launcher import (
    build_service_command,
    ensure_service_running,
    is_service_running,
    probe_service_status,
    start_app,
    trigger_service_wake,
)
from vela.ui import settings as settings_mod


class FakeRegistry:
    """In-memory stand-in for HKCU Windows Registry."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_value(self, key_path: str, name: str) -> str | None:
        return self.store.get((key_path, name))

    def set_value(self, key_path: str, name: str, value: str) -> None:
        self.store[(key_path, name)] = value

    def delete_value(self, key_path: str, name: str) -> bool:
        return self.store.pop((key_path, name), None) is not None


# ---------------------------------------------------------------------------
# Linux autostart tests (user-level, zero sudo, injectable paths & runner)
# ---------------------------------------------------------------------------


def test_linux_autostart_enable_status_disable(tmp_path: Path):
    calls: list[list[str]] = []

    def fake_runner(args: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:  # noqa: ARG001
        cmd = list(args)
        calls.append(cmd)
        if cmd == ["systemctl", "--user", "is-enabled", SYSTEMD_UNIT_NAME]:
            unit = tmp_path / ".config" / "systemd" / "user" / SYSTEMD_UNIT_NAME
            if unit.is_file():
                return subprocess.CompletedProcess(cmd, 0, stdout="enabled\n", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="disabled\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    py_exe = "/home/tester/vela/.venv/bin/python"
    icon_svg = "/home/tester/vela/packaging/assets/vela-icon.svg"

    st_before = autostart_status(platform="linux", home=tmp_path, runner=fake_runner)
    assert st_before.enabled is False
    assert st_before.platform == "linux"

    st_on = enable_autostart(
        platform="linux",
        python_exe=py_exe,
        home=tmp_path,
        runner=fake_runner,
        icon=icon_svg,
    )
    assert st_on.enabled is True
    assert st_on.platform == "linux"

    service_file = tmp_path / ".config" / "systemd" / "user" / SYSTEMD_UNIT_NAME
    autostart_file = tmp_path / ".config" / "autostart" / AUTOSTART_DESKTOP_NAME
    app_menu_file = tmp_path / ".local" / "share" / "applications" / APP_MENU_DESKTOP_NAME

    assert service_file.is_file()
    assert autostart_file.is_file()
    assert app_menu_file.is_file()

    unit_text = service_file.read_text(encoding="utf-8")
    assert f"ExecStart={py_exe} -m vela run" in unit_text
    assert "Restart=on-failure" in unit_text
    assert "RestartSec=3" in unit_text
    assert "CPUWeight=20" in unit_text
    assert "WantedBy=default.target" in unit_text

    ui_desktop = autostart_file.read_text(encoding="utf-8")
    assert f"Exec={py_exe} -m vela ui --tray" in ui_desktop
    assert "X-GNOME-Autostart-enabled=true" in ui_desktop
    assert "Terminal=false" in ui_desktop

    menu_desktop = app_menu_file.read_text(encoding="utf-8")
    assert "Name=Vela" in menu_desktop
    assert f"Exec={py_exe} -m vela start\n" in menu_desktop
    assert "--tray" not in menu_desktop
    assert f"Icon={icon_svg}" in menu_desktop

    assert ["systemctl", "--user", "daemon-reload"] in calls
    assert ["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT_NAME] in calls

    st_active = autostart_status(platform="linux", home=tmp_path, runner=fake_runner)
    assert st_active.enabled is True
    assert "systemd=enabled" in st_active.details

    st_off = disable_autostart(platform="linux", home=tmp_path, runner=fake_runner)
    assert st_off.enabled is False
    assert st_off.platform == "linux"
    assert ["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT_NAME] in calls
    assert not service_file.exists()
    assert not autostart_file.exists()
    # App menu entry stays intact so the user can still launch Vela manually.
    assert app_menu_file.is_file()

    st_after = autostart_status(platform="linux", home=tmp_path, runner=fake_runner)
    assert st_after.enabled is False


def test_linux_autostart_handles_missing_or_headless_systemd(tmp_path: Path):
    py_exe = "/home/tester/my venv/bin/python"

    # Case 1: systemctl binary missing (runner returns None)
    st_missing = enable_autostart(
        platform="linux",
        python_exe=py_exe,
        home=tmp_path,
        runner=lambda _args, _timeout: None,
    )
    assert st_missing.enabled is True
    assert "systemctl not found" in st_missing.details

    service_file = tmp_path / ".config" / "systemd" / "user" / SYSTEMD_UNIT_NAME
    assert f'ExecStart="{py_exe}" -m vela run' in service_file.read_text(encoding="utf-8")

    st_check = autostart_status(
        platform="linux",
        home=tmp_path,
        runner=lambda _args, _timeout: None,
    )
    assert st_check.enabled is True
    assert "systemd=unavailable" in st_check.details

    # Case 2: headless container where systemctl fails to connect to user D-Bus
    def bus_error_runner(args: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:  # noqa: ARG001
        return subprocess.CompletedProcess(
            list(args),
            1,
            stdout="",
            stderr="Failed to connect to bus: No medium found\n",
        )

    st_bus = enable_autostart(
        platform="linux",
        python_exe=py_exe,
        home=tmp_path,
        runner=bus_error_runner,
    )
    assert st_bus.enabled is True
    assert "Failed to connect to bus" in st_bus.details

    st_disabled = disable_autostart(
        platform="linux",
        home=tmp_path,
        runner=bus_error_runner,
    )
    assert st_disabled.enabled is False
    assert not service_file.exists()


# ---------------------------------------------------------------------------
# Windows autostart tests (user-level HKCU\...\Run, zero admin)
# ---------------------------------------------------------------------------


def test_windows_autostart_uses_pythonw_and_fake_registry(tmp_path: Path):
    reg = FakeRegistry()
    py_dir = tmp_path / "Python312"
    py_dir.mkdir()
    py_exe = py_dir / "python.exe"
    pyw_exe = py_dir / "pythonw.exe"
    py_exe.write_bytes(b"")
    pyw_exe.write_bytes(b"")

    assert resolve_pythonw(py_exe) == pyw_exe

    st0 = autostart_status(platform="win32", registry=reg)
    assert st0.enabled is False
    assert st0.platform == "windows"

    st_on = enable_autostart(platform="win32", python_exe=py_exe, registry=reg)
    assert st_on.enabled is True
    assert st_on.platform == "windows"

    val = reg.get_value(WINDOWS_RUN_KEY, WINDOWS_RUN_VALUE)
    assert val == f'"{pyw_exe}" -m vela start --tray'

    st_check = autostart_status(platform="win32", registry=reg)
    assert st_check.enabled is True
    assert str(pyw_exe) in st_check.details

    st_off = disable_autostart(platform="win32", registry=reg)
    assert st_off.enabled is False
    assert reg.get_value(WINDOWS_RUN_KEY, WINDOWS_RUN_VALUE) is None

    # Disabling again when already absent succeeds cleanly.
    st_off_again = disable_autostart(platform="win32", registry=reg)
    assert st_off_again.enabled is False
    assert autostart_status(platform="win32", registry=reg).enabled is False


def test_windows_autostart_falls_back_to_python_exe_when_pythonw_absent(tmp_path: Path):
    reg = FakeRegistry()
    py_dir = tmp_path / "PyOnly"
    py_dir.mkdir()
    py_exe = py_dir / "python.exe"
    py_exe.write_bytes(b"")

    assert resolve_pythonw(py_exe) == py_exe

    enable_autostart(platform="windows", python_exe=py_exe, registry=reg)
    assert reg.get_value(WINDOWS_RUN_KEY, WINDOWS_RUN_VALUE) == f'"{py_exe}" -m vela start --tray'


# ---------------------------------------------------------------------------
# Launcher tests (is_service_running, ensure_service_running, start_app)
# ---------------------------------------------------------------------------


def test_is_service_running_with_missing_stale_and_live_ipc_server(tmp_path: Path):
    conn_file = tmp_path / "service.json"
    assert is_service_running(conn_file) is False

    # Corrupt connection file -> False
    conn_file.write_text("{not json", encoding="utf-8")
    assert is_service_running(conn_file) is False

    # Stale connection file pointing to unreachable port -> False
    conn_file.write_text(
        json.dumps({"host": "127.0.0.1", "port": 1, "token": "dead"}),
        encoding="utf-8",
    )
    assert is_service_running(conn_file, timeout=0.2) is False

    # Live IpcServer handling {"cmd": "status"} -> True
    received: list[dict[str, Any]] = []

    def on_cmd(msg: dict[str, Any]) -> dict[str, Any]:
        received.append(msg)
        return {"type": "status", "ok": True, "state": "idle", "in_follow_up": False}

    server = IpcServer(conn_file, on_command=on_cmd)
    server.start()
    try:
        assert is_service_running(conn_file, timeout=0.5) is True
        assert received == [{"cmd": "status"}]
    finally:
        server.stop()

    assert is_service_running(conn_file) is False


def test_ensure_service_running_reuses_live_server_without_spawning(tmp_path: Path):
    conn_file = tmp_path / "service.json"
    server = IpcServer(conn_file)
    server.start()
    spawned: list[list[str]] = []
    try:
        ok = ensure_service_running(
            conn_file,
            spawner=lambda cmd: spawned.append(list(cmd)),
            wait_s=1.0,
        )
        assert ok is True
        assert spawned == []
    finally:
        server.stop()


def test_ensure_service_running_spawns_once_when_absent_and_waits(tmp_path: Path):
    conn_file = tmp_path / "service.json"
    spawned: list[list[str]] = []
    server_holder: list[IpcServer] = []

    def fake_spawner(cmd: Sequence[str]) -> None:
        spawned.append(list(cmd))

        def _boot() -> None:
            srv = IpcServer(
                conn_file,
                on_command=lambda _m: {"type": "status", "ok": True, "state": "idle"},
            )
            srv.start()
            server_holder.append(srv)

        threading.Thread(target=_boot, daemon=True).start()

    py_exe = tmp_path / "bin" / "python"
    try:
        ok = ensure_service_running(
            conn_file,
            python_exe=py_exe,
            spawner=fake_spawner,
            platform="linux",
            wait_s=2.0,
            poll_interval_s=0.05,
        )
        assert ok is True
        assert spawned == [[str(py_exe), "-m", "vela", "run"]]
    finally:
        for srv in server_holder:
            srv.stop()


def test_ensure_service_running_windows_prefers_pythonw_and_times_out_cleanly(tmp_path: Path):
    conn_file = tmp_path / "service.json"
    py_dir = tmp_path / "winpy"
    py_dir.mkdir()
    py_exe = py_dir / "python.exe"
    pyw_exe = py_dir / "pythonw.exe"
    py_exe.write_bytes(b"")
    pyw_exe.write_bytes(b"")

    spawned: list[list[str]] = []
    now = {"t": 0.0}

    def fake_clock() -> float:
        return now["t"]

    def fake_sleep(dt: float) -> None:
        now["t"] += dt

    ok = ensure_service_running(
        conn_file,
        python_exe=py_exe,
        spawner=lambda cmd: spawned.append(list(cmd)),
        platform="win32",
        wait_s=0.5,
        poll_interval_s=0.1,
        clock=fake_clock,
        sleeper=fake_sleep,
    )
    assert ok is False
    assert spawned == [[str(pyw_exe), "-m", "vela", "run"]]


def test_start_app_ensures_service_then_launches_ui(monkeypatch, tmp_path: Path):
    calls: list[tuple[Any, ...]] = []
    conn_file = tmp_path / "service.json"

    def fake_ensure(cf: Path | None = None, *, wait_s: float = 4.0, **_kw: Any) -> bool:
        calls.append(("ensure", cf, wait_s))
        return True

    def fake_run_ui(
        demo: bool = False,
        open_wizard: bool = False,
        open_settings: bool = False,
        *,
        start_in_tray: bool = False,
        connection_file: Path | None = None,
    ) -> int:
        calls.append(("run_ui", demo, open_wizard, open_settings, start_in_tray, connection_file))
        return 0

    import vela.service.launcher as launcher_mod
    import vela.ui.app as app_mod

    monkeypatch.setattr(launcher_mod, "ensure_service_running", fake_ensure)
    monkeypatch.setattr(app_mod, "run_ui", fake_run_ui)

    rc = start_app(open_wizard=True, open_settings=False, connection_file=conn_file, wait_s=1.5)
    assert rc == 0
    assert calls == [
        ("ensure", conn_file, 1.5),
        ("run_ui", False, True, False, False, conn_file),
    ]

    # Login autostart passes start_in_tray=True through to run_ui.
    calls.clear()
    rc_tray = start_app(start_in_tray=True, connection_file=conn_file, wait_s=1.0)
    assert rc_tray == 0
    assert calls == [
        ("ensure", conn_file, 1.0),
        ("run_ui", False, False, False, True, conn_file),
    ]


def test_start_app_wakes_already_running_ui_over_ipc_without_spawning_duplicate(
    monkeypatch, tmp_path: Path
):
    conn_file = tmp_path / "service.json"
    commands_seen: list[dict[str, Any]] = []

    def on_cmd(msg: dict[str, Any]) -> dict[str, Any]:
        commands_seen.append(msg)
        if msg.get("cmd") == "status":
            return {"type": "status", "ok": True, "state": "idle", "in_follow_up": False}
        if msg.get("cmd") == "trigger_wake":
            return {"type": "ack", "cmd": "trigger_wake", "ok": True, "queued": True}
        return {"type": "error", "ok": False, "error": "unknown"}

    server = IpcServer(conn_file, on_command=on_cmd)
    server.start()

    import vela.service.launcher as launcher_mod
    import vela.ui.app as app_mod

    ui_calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        app_mod,
        "run_ui",
        lambda **kw: ui_calls.append(("run_ui", kw)) or 0,
    )
    monkeypatch.setattr(
        launcher_mod,
        "ensure_service_running",
        lambda *_a, **_kw: True,
    )

    try:
        # Without an existing UI client, status reports clients == 1 -> launches UI visibly.
        st_alone = probe_service_status(conn_file, timeout=0.5)
        assert st_alone is not None
        assert st_alone["clients"] == 1
        assert start_app(start_in_tray=False, connection_file=conn_file) == 0
        assert len(ui_calls) == 1
        assert ui_calls[0][1]["start_in_tray"] is False

        # Connect a persistent UI client -> server now has an active UI (clients == 2 on probe).
        ui_client = IpcClient.from_connection_file(conn_file, timeout=1.0)
        try:
            _initial = ui_client.read_message()
            commands_seen.clear()
            ui_calls.clear()

            # Manual app-menu click (start_in_tray=False) triggers wake on existing UI & exits 0.
            assert start_app(start_in_tray=False, connection_file=conn_file) == 0
            assert ui_calls == []
            assert {"cmd": "trigger_wake"} in commands_seen

            # Redundant autostart (start_in_tray=True) exits 0 without waking or duplicating UI.
            commands_seen.clear()
            assert start_app(start_in_tray=True, connection_file=conn_file) == 0
            assert ui_calls == []
            assert {"cmd": "trigger_wake"} not in commands_seen

            # Direct trigger_service_wake helper returns True on ack ok=True.
            assert trigger_service_wake(conn_file, timeout=0.5) is True
        finally:
            ui_client.close()
    finally:
        server.stop()

    assert trigger_service_wake(conn_file, timeout=0.2) is False


# ---------------------------------------------------------------------------
# CLI subcommands (`vela start` and `vela autostart enable|disable|status`)
# ---------------------------------------------------------------------------


def test_cli_start_and_autostart_subcommands(monkeypatch, capsys):
    import vela.service.autostart as auto_mod
    import vela.service.launcher as launcher_mod

    start_calls: list[tuple[bool, bool, bool]] = []
    monkeypatch.setattr(
        launcher_mod,
        "start_app",
        lambda *, open_wizard=False, open_settings=False, start_in_tray=False: (
            start_calls.append((open_wizard, open_settings, start_in_tray)) or 0
        ),
    )

    assert cli_mod.main(["start"]) == 0
    assert cli_mod.main(["start", "--wizard", "--settings"]) == 0
    assert cli_mod.main(["start", "--tray"]) == 0
    assert cli_mod.main(["start", "--hidden"]) == 0
    assert start_calls == [
        (False, False, False),
        (True, True, False),
        (False, False, True),
        (False, False, True),
    ]

    auto_calls: list[str] = []
    monkeypatch.setattr(
        auto_mod,
        "enable_autostart",
        lambda: (
            auto_calls.append("enable") or AutostartStatus(True, "linux", "mock enabled details")
        ),
    )
    monkeypatch.setattr(
        auto_mod,
        "autostart_status",
        lambda: (
            auto_calls.append("status") or AutostartStatus(True, "linux", "mock status details")
        ),
    )
    monkeypatch.setattr(
        auto_mod,
        "disable_autostart",
        lambda: (
            auto_calls.append("disable") or AutostartStatus(False, "linux", "mock disabled details")
        ),
    )

    assert cli_mod.main(["autostart", "enable"]) == 0
    out_en = capsys.readouterr().out
    assert "enabled" in out_en and "mock enabled details" in out_en

    assert cli_mod.main(["autostart", "status"]) == 0
    out_st = capsys.readouterr().out
    assert "enabled" in out_st and "mock status details" in out_st

    assert cli_mod.main(["autostart", "disable"]) == 0
    out_dis = capsys.readouterr().out
    assert "disabled" in out_dis and "mock disabled details" in out_dis

    assert auto_calls == ["enable", "status", "disable"]


# ---------------------------------------------------------------------------
# Settings autostart toggle tests (pure-Python + optional offscreen Qt)
# ---------------------------------------------------------------------------


def test_settings_apply_autostart_toggle_pure_python():
    events: list[str] = []

    def fake_enable() -> AutostartStatus:
        events.append("enable")
        return AutostartStatus(True, "linux", "ok")

    def fake_disable() -> AutostartStatus:
        events.append("disable")
        return AutostartStatus(False, "linux", "ok")

    # No change -> no-op
    assert (
        settings_mod.apply_autostart_toggle(
            False, False, enable_fn=fake_enable, disable_fn=fake_disable
        )
        is None
    )
    assert (
        settings_mod.apply_autostart_toggle(
            True, True, enable_fn=fake_enable, disable_fn=fake_disable
        )
        is None
    )
    assert events == []

    # False -> True calls enable
    st1 = settings_mod.apply_autostart_toggle(
        False, True, enable_fn=fake_enable, disable_fn=fake_disable
    )
    assert st1 is not None and st1.enabled is True

    # True -> False calls disable
    st2 = settings_mod.apply_autostart_toggle(
        True, False, enable_fn=fake_enable, disable_fn=fake_disable
    )
    assert st2 is not None and st2.enabled is False
    assert events == ["enable", "disable"]


@pytest.mark.skipif(not settings_mod.HAS_PYSIDE6, reason="PySide6 not installed")
def test_settings_dialog_autostart_checkbox_toggles_on_save(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            pytest.skip("offscreen Qt not configured")
        app = QApplication([])

    state = {"enabled": False, "calls": []}

    def fake_status() -> AutostartStatus:
        return AutostartStatus(state["enabled"], "linux", "mock")

    def fake_enable() -> AutostartStatus:
        state["enabled"] = True
        state["calls"].append("enable")
        return AutostartStatus(True, "linux", "mock")

    def fake_disable() -> AutostartStatus:
        state["enabled"] = False
        state["calls"].append("disable")
        return AutostartStatus(False, "linux", "mock")

    cfg_path = tmp_path / "config.toml"
    dlg = settings_mod.SettingsDialog(
        config_path=cfg_path,
        models_dir=tmp_path / "models",
        voiceprint_path=tmp_path / "vp.json",
        autostart_status_fn=fake_status,
        enable_autostart_fn=fake_enable,
        disable_autostart_fn=fake_disable,
    )
    try:
        assert dlg._autostart_check.text() == "Start Vela automatically at login"
        assert dlg._autostart_check.isChecked() is False

        # Save without toggling -> neither enable nor disable called.
        dlg._on_save()
        assert state["calls"] == []
        assert cfg_path.is_file()

        # Toggle ON and save -> enable called.
        dlg._autostart_check.setChecked(True)
        dlg._on_save()
        assert state["calls"] == ["enable"]

        # Toggle OFF and save -> disable called.
        dlg._autostart_check.setChecked(False)
        dlg._on_save()
        assert state["calls"] == ["enable", "disable"]
    finally:
        dlg.close()


def test_frozen_windows_exe_autostart_and_service_commands(tmp_path: Path):
    install_dir = tmp_path / "Vela"
    install_dir.mkdir()
    vela_exe = install_dir / "vela.exe"
    service_exe = install_dir / "vela-service.exe"
    vela_exe.write_bytes(b"MZ")
    service_exe.write_bytes(b"MZ")

    # Frozen autostart registers `"<path>\vela.exe" start --tray`, never `-m vela start`
    reg_cmd = render_windows_run_command(vela_exe)
    assert reg_cmd == f'"{vela_exe}" start --tray'
    assert "-m vela" not in reg_cmd

    # Frozen launcher spawns sibling `vela-service.exe` directly
    svc_cmd = build_service_command(vela_exe, platform="win32")
    assert svc_cmd == [str(service_exe)]

    # Falls back to `[vela.exe, "run"]` if sibling service binary is absent
    service_exe.unlink()
    assert build_service_command(vela_exe, platform="win32") == [str(vela_exe), "run"]
