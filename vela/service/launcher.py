"""Single-command desktop app launcher (`python -m vela start`).

Ensures the background voice service (`python -m vela run`) is running via a
quick authenticated IPC status probe, spawns it detached if absent (using
`pythonw.exe` + `CREATE_NO_WINDOW | DETACHED_PROCESS` on Windows, and
`start_new_session=True` on POSIX), and then launches the PySide6 tray & orb UI.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from vela.config import user_config_dir

from .autostart import is_frozen_executable, resolve_pythonw
from .ipc import IpcClient

Spawner = Callable[[Sequence[str]], Any]


def build_service_command(
    python_exe: str | Path | None = None,
    *,
    platform: str | None = None,
    frozen: bool | None = None,
) -> list[str]:
    """Return the argv used to launch the background voice service.

    When running inside a PyInstaller bundle (`vela.exe` / `vela`), spawns the
    sibling `vela-service.exe` / `vela-service` binary directly instead of
    passing `-m vela run` to the frozen executable.
    """
    plat = (sys.platform if platform is None else platform).strip().lower()
    raw_exe = Path(python_exe) if python_exe is not None else Path(sys.executable)
    if is_frozen_executable(raw_exe, frozen=frozen):
        svc_name = "vela-service.exe" if plat in ("win32", "windows") else "vela-service"
        sibling = raw_exe.with_name(svc_name)
        if sibling.is_file():
            return [str(sibling)]
        return [str(raw_exe), "run"]

    if plat in ("win32", "windows"):
        exe = resolve_pythonw(raw_exe)
    else:
        exe = raw_exe
    return [str(exe), "-m", "vela", "run"]


def default_connection_file() -> Path:
    """Return the default per-user IPC connection file `<config_dir>/service.json`."""
    return user_config_dir() / "service.json"


def probe_service_status(
    conn_file: Path | None = None, *, timeout: float = 0.5
) -> dict[str, Any] | None:
    """Return the parsed IPC status payload if a live Vela voice service responds, else None."""
    target = Path(conn_file) if conn_file is not None else default_connection_file()
    if not target.is_file():
        return None

    client: IpcClient | None = None
    try:
        client = IpcClient.from_connection_file(target, timeout=timeout)
        first = client.read_message()
        if first.get("type") == "error":
            return None
        client.send_command({"cmd": "status"})
        for _ in range(8):
            resp = client.read_message()
            msg_type = resp.get("type")
            if msg_type == "error":
                return None
            if msg_type in ("status", "ack"):
                if not bool(resp.get("ok", True)):
                    return None
                return resp
        return None
    except (OSError, ValueError, KeyError, json.JSONDecodeError, ConnectionError):
        return None
    finally:
        if client is not None:
            try:
                client.close()
            except OSError:
                pass


def is_service_running(conn_file: Path | None = None, *, timeout: float = 0.5) -> bool:
    """Return True if a live Vela voice service responds cleanly to `{"cmd": "status"}`."""
    return probe_service_status(conn_file, timeout=timeout) is not None


def trigger_service_wake(conn_file: Path | None = None, *, timeout: float = 0.5) -> bool:
    """Send `{"cmd": "trigger_wake"}` to an already-running Vela voice service over IPC."""
    target = Path(conn_file) if conn_file is not None else default_connection_file()
    if not target.is_file():
        return False

    client: IpcClient | None = None
    try:
        client = IpcClient.from_connection_file(target, timeout=timeout)
        first = client.read_message()
        if first.get("type") == "error":
            return False
        client.send_command({"cmd": "trigger_wake"})
        for _ in range(8):
            resp = client.read_message()
            msg_type = resp.get("type")
            if msg_type == "error":
                return False
            if msg_type == "ack" and resp.get("cmd") in (None, "trigger_wake"):
                return bool(resp.get("ok", False))
        return False
    except (OSError, ValueError, KeyError, json.JSONDecodeError, ConnectionError):
        return False
    finally:
        if client is not None:
            try:
                client.close()
            except OSError:
                pass


def _spawn_detached(cmd: Sequence[str], *, platform: str | None = None) -> subprocess.Popen[bytes]:
    plat = (sys.platform if platform is None else platform).strip().lower()
    if plat in ("win32", "windows"):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        return subprocess.Popen(
            list(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
    return subprocess.Popen(
        list(cmd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def ensure_service_running(
    conn_file: Path | None = None,
    *,
    python_exe: str | Path | None = None,
    wait_s: float = 4.0,
    poll_interval_s: float = 0.1,
    timeout: float = 0.5,
    spawner: Spawner | None = None,
    platform: str | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> bool:
    """Ensure the background voice service is running; spawn detached if absent.

    Returns True once `is_service_running(conn_file)` succeeds within `wait_s`.
    """
    target = Path(conn_file) if conn_file is not None else default_connection_file()
    if is_service_running(target, timeout=timeout):
        return True

    plat = (sys.platform if platform is None else platform).strip().lower()
    cmd = build_service_command(python_exe=python_exe, platform=plat)
    try:
        if spawner is not None:
            spawner(cmd)
        else:
            _spawn_detached(cmd, platform=plat)
    except OSError:
        return False

    deadline = clock() + max(0.0, float(wait_s))
    if is_service_running(target, timeout=timeout):
        return True
    while clock() < deadline:
        remaining = deadline - clock()
        if remaining <= 0:
            break
        sleeper(min(poll_interval_s, remaining))
        if is_service_running(target, timeout=timeout):
            return True
    return False


def needs_first_run_setup(models_dir: Path | None = None) -> bool:
    """Return True when required core ONNX models have not been downloaded yet."""
    from vela.speech.models import MODELS, default_models_dir, is_model_installed

    target = models_dir if models_dir is not None else default_models_dir()
    return any(
        not is_model_installed(MODELS[mid], target)
        for mid in ("wake_hey_jarvis", "vad", "tts_en")
        if mid in MODELS
    )


def start_app(
    open_wizard: bool = False,
    open_settings: bool = False,
    *,
    start_in_tray: bool = False,
    connection_file: Path | None = None,
    wait_s: float = 4.0,
) -> int:
    """Ensure the voice service is running, then launch the tray + orb UI.

    When launched manually (`start_in_tray=False`) while the voice service and a
    UI client are already running, sends `{"cmd": "trigger_wake"}` over IPC so
    the existing orb visibly opens instead of spawning a duplicate tray instance.
    """
    if not open_wizard and not open_settings:
        status = probe_service_status(connection_file)
        if status is not None and int(status.get("clients", 0)) > 1:
            if not start_in_tray:
                trigger_service_wake(connection_file)
            return 0

    service_ok = ensure_service_running(connection_file, wait_s=wait_s)
    should_open_wizard = open_wizard or (not service_ok and needs_first_run_setup())
    from vela.ui.app import run_ui

    return run_ui(
        demo=False,
        open_wizard=should_open_wizard,
        open_settings=open_settings,
        start_in_tray=start_in_tray,
        connection_file=connection_file,
    )
