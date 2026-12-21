"""Separate-process PySide6 application entry point (`python -m vela ui`).

Wires together `OrbOverlay`, `VelaTrayIcon`, `IpcBridge`, `SettingsDialog`,
`FirstRunWizard`, and a smooth `--demo` cycle so users can preview the monochrome
orb immediately without starting the voice service.
"""

from __future__ import annotations

import ctypes
import math
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from vela.service.state import AssistantState
from vela.ui.overlay import orb_visibility_action

PYSIDE6_INSTALL_HINT = 'PySide6 is not installed. Install UI extras with:\n  pip install -e ".[ui]"'
XCB_CURSOR_INSTALL_HINT = (
    "Missing system library libxcb-cursor0 required by Qt on X11. "
    "Install with: sudo apt install libxcb-cursor0"
)


def is_pyside6_available() -> bool:
    try:
        import PySide6  # noqa: F401

        return True
    except ImportError:
        return False


def _needs_linux_xcb_cursor_check(
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True when Qt on Linux will load the X11 `xcb` platform plugin."""
    plat = sys.platform if platform is None else platform
    if not plat.startswith("linux"):
        return False
    environ = os.environ if env is None else env
    qpa = environ.get("QT_QPA_PLATFORM", "").strip().lower()
    return qpa in ("", "xcb")


def is_xcb_cursor_available() -> bool:
    """Return True if `libxcb-cursor.so.0` is loadable via system linker or PySide6 Qt/lib."""
    try:
        ctypes.CDLL("libxcb-cursor.so.0")
        return True
    except OSError:
        pass

    try:
        import PySide6

        pyside_file = getattr(PySide6, "__file__", None)
        if pyside_file:
            bundled = Path(pyside_file).parent / "Qt" / "lib" / "libxcb-cursor.so.0"
            if bundled.exists():
                ctypes.CDLL(str(bundled))
                return True
    except (ImportError, OSError):
        pass

    return False


def _demo_phase_level(state: AssistantState, elapsed_s: float) -> float:
    """Return a smooth synthetic voice envelope in [0.0, 1.0] for demo mode."""
    if state == AssistantState.LISTENING:
        wave = 0.45 + 0.30 * math.sin(elapsed_s * 6.5) + 0.18 * math.sin(elapsed_s * 14.0)
        return max(0.05, min(1.0, wave))
    if state == AssistantState.SPEAKING:
        wave = 0.55 + 0.25 * math.sin(elapsed_s * 8.0) + 0.15 * math.cos(elapsed_s * 17.0)
        return max(0.10, min(1.0, wave))
    if state == AssistantState.CONFIRMING:
        wave = 0.28 + 0.22 * math.sin(elapsed_s * 4.5)
        return max(0.05, min(0.65, wave))
    return 0.0


class OrbLifecycleController:
    """Coordinates wake-show, IDLE dissolve auto-hide, and Esc/dismiss IPC."""

    def __init__(
        self,
        *,
        overlay: Any,
        tray: Any,
        bridge: Any | None = None,
        demo: bool = False,
        start_visible: bool = False,
    ) -> None:
        self._overlay = overlay
        self._tray = tray
        self._bridge = bridge
        self._demo = bool(demo)
        self._start_visible = bool(start_visible)
        self._awaiting_initial_wake: bool = bool(start_visible) and not bool(demo)
        self._initial_wake_sent: bool = False
        self.orb_visible: bool = False

    def set_bridge(self, bridge: Any | None) -> None:
        self._bridge = bridge

    def start(self) -> None:
        """Show orb immediately in `--demo` or manual launch; hide in tray when `--tray`."""
        if self._demo or self._start_visible:
            self.show_orb()
        else:
            self.orb_visible = False
            self._tray.set_orb_visible(False)

    def on_connected(self, connected: bool) -> None:
        """Forward IPC connection state and trigger initial wake on manual launch."""
        self._tray.set_connected(connected)
        if (
            connected
            and self._awaiting_initial_wake
            and not self._initial_wake_sent
            and self._bridge is not None
        ):
            self._initial_wake_sent = True
            self._bridge.trigger_wake()

    def on_initial_wake_timeout(self) -> None:
        """Auto-hide after 10 s if a manual launch never transitioned into an active state."""
        if not self._awaiting_initial_wake:
            return
        self._awaiting_initial_wake = False
        if self.orb_visible:
            self._overlay.dissolve_and_hide()

    def show_orb(self) -> None:
        self.orb_visible = True
        self._overlay.show_orb()
        self._tray.set_orb_visible(True)

    def hide_orb(self) -> None:
        self.orb_visible = False
        self._overlay.hide_orb()
        self._tray.set_orb_visible(False)

    def on_orb_hidden(self) -> None:
        self.orb_visible = False
        self._tray.set_orb_visible(False)

    def toggle_orb(self) -> None:
        if self.orb_visible:
            self.hide_orb()
        else:
            self.show_orb()

    def on_dismiss(self) -> None:
        """Handle Esc / close button: notify voice service (if connected) and hide to tray."""
        self._awaiting_initial_wake = False
        if self._bridge is not None and getattr(self._bridge, "is_connected", False):
            self._bridge.send_command({"cmd": "dismiss"})
        self.hide_orb()

    def on_state(self, state: AssistantState, follow_up: bool) -> None:
        """Sync overlay + tray with service state and auto-show / dissolve in normal mode."""
        self._overlay.set_state(state, follow_up=follow_up)
        self._tray.set_state(state, follow_up=follow_up)
        if self._awaiting_initial_wake:
            if state != AssistantState.IDLE:
                self._awaiting_initial_wake = False
            else:
                return
        action = orb_visibility_action(
            state,
            currently_visible=self.orb_visible,
            is_dissolving=bool(getattr(self._overlay, "is_dissolving", False)),
            demo=self._demo,
        )
        if action == "show":
            self.show_orb()
        elif action == "dissolve":
            self._overlay.dissolve_and_hide()


def run_ui(
    demo: bool = False,
    open_wizard: bool = False,
    open_settings: bool = False,
    *,
    start_in_tray: bool = False,
    connection_file: Path | None = None,
) -> int:
    """Launch the separate-process PySide6 tray + monochrome orb overlay app."""
    if not is_pyside6_available():
        print(PYSIDE6_INSTALL_HINT, file=sys.stderr)
        return 1

    if _needs_linux_xcb_cursor_check() and not is_xcb_cursor_available():
        print(XCB_CURSOR_INSTALL_HINT, file=sys.stderr)
        return 1

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon

    from .ipc_bridge import IpcBridge
    from .overlay import OrbOverlay
    from .settings import SettingsDialog
    from .theme import VELA_DARK_QSS
    from .tray import VelaTrayIcon
    from .wizard import FirstRunWizard

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1])
    assert isinstance(app, QApplication)
    app.setApplicationName("Vela")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(VELA_DARK_QSS)

    overlay = OrbOverlay()
    tray = VelaTrayIcon()

    start_visible = (not demo) and (not start_in_tray) and (not open_wizard) and (not open_settings)
    lifecycle = OrbLifecycleController(
        overlay=overlay,
        tray=tray,
        demo=demo,
        start_visible=start_visible,
    )
    active_dialogs: dict[str, Any] = {"settings": None, "wizard": None}

    def _open_settings() -> None:
        existing = active_dialogs["settings"]
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return
        dlg = SettingsDialog()
        active_dialogs["settings"] = dlg
        dlg.finished.connect(lambda _res: active_dialogs.__setitem__("settings", None))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _open_wizard() -> None:
        existing = active_dialogs["wizard"]
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return
        wiz = FirstRunWizard()
        active_dialogs["wizard"] = wiz

        def _on_wizard_finished(_res: int) -> None:
            active_dialogs["wizard"] = None
            if not demo:
                import threading

                from vela.service.launcher import ensure_service_running, needs_first_run_setup

                if not needs_first_run_setup():
                    threading.Thread(
                        target=ensure_service_running,
                        args=(connection_file,),
                        kwargs={"wait_s": 0.0},
                        name="vela-start-service",
                        daemon=True,
                    ).start()

        wiz.finished.connect(_on_wizard_finished)
        wiz.show()
        wiz.raise_()
        wiz.activateWindow()

    overlay.settings_requested.connect(_open_settings)
    overlay.dismiss_requested.connect(lifecycle.on_dismiss)
    overlay.orb_hidden.connect(lifecycle.on_orb_hidden)
    tray.toggle_orb_requested.connect(lifecycle.toggle_orb)
    tray.settings_requested.connect(_open_settings)
    tray.wizard_requested.connect(_open_wizard)

    bridge: IpcBridge | None = None
    demo_timer: QTimer | None = None

    if demo:
        # Scripted cycle: idle -> listening -> thinking -> speaking -> confirming -> idle.
        demo_steps: list[tuple[AssistantState, float]] = [
            (AssistantState.IDLE, 2.0),
            (AssistantState.LISTENING, 3.2),
            (AssistantState.THINKING, 1.8),
            (AssistantState.SPEAKING, 3.2),
            (AssistantState.CONFIRMING, 3.2),
        ]
        demo_state: dict[str, Any] = {
            "index": 0,
            "elapsed": 0.0,
            "entered": False,
            "transcript_sent": False,
        }

        def _apply_demo_step(step_idx: int) -> None:
            st, _ = demo_steps[step_idx]
            demo_state["index"] = step_idx
            demo_state["elapsed"] = 0.0
            demo_state["entered"] = True
            demo_state["transcript_sent"] = False
            overlay.set_state(st, follow_up=False)
            tray.set_state(st, follow_up=False)
            if st == AssistantState.SPEAKING:
                overlay.set_reply("Opening Firefox and turning the volume up.")
            elif st == AssistantState.CONFIRMING:
                overlay.set_confirmation("Say yes to move old_report.pdf to Trash.")
            elif st == AssistantState.IDLE:
                overlay.set_audio_level(0.0)

        def _tick_demo() -> None:
            if not demo_state["entered"]:
                _apply_demo_step(0)
                return
            step_idx = int(demo_state["index"])
            st, duration = demo_steps[step_idx]
            elapsed = float(demo_state["elapsed"]) + 0.05
            demo_state["elapsed"] = elapsed

            if (
                st == AssistantState.LISTENING
                and not demo_state["transcript_sent"]
                and elapsed >= 1.2
            ):
                demo_state["transcript_sent"] = True
                overlay.set_transcript(
                    "Open Firefox and turn volume up",
                    "பயர்பாக்ஸ் ஓபன் பண்ணு",
                )

            overlay.set_audio_level(_demo_phase_level(st, elapsed))

            if elapsed >= duration:
                _apply_demo_step((step_idx + 1) % len(demo_steps))

        tray.set_connected(True)
        tray.wake_requested.connect(lambda: (lifecycle.show_orb(), _apply_demo_step(1)))
        demo_timer = QTimer()
        demo_timer.setInterval(50)
        demo_timer.timeout.connect(_tick_demo)
        _apply_demo_step(0)
        demo_timer.start()
    else:
        bridge = IpcBridge(connection_file=connection_file)
        lifecycle.set_bridge(bridge)

        bridge.state_changed.connect(lifecycle.on_state)
        bridge.confirmation_requested.connect(overlay.set_confirmation)
        bridge.audio_level_changed.connect(overlay.set_audio_level)
        bridge.transcript_received.connect(overlay.set_transcript)
        bridge.reply_received.connect(overlay.set_reply)
        bridge.error_received.connect(overlay.set_error)
        bridge.connected_changed.connect(lifecycle.on_connected)

        def _on_wake() -> None:
            lifecycle.show_orb()
            if not bridge.trigger_wake():
                overlay.set_error(
                    "Voice service is not running yet. Open Setup Wizard from the tray."
                )

        tray.wake_requested.connect(_on_wake)
        bridge.start()

    def _quit_ui() -> None:
        # Decision Q13: Quit UI exits only this Qt process; background voice service keeps running.
        if demo_timer is not None:
            demo_timer.stop()
        if bridge is not None:
            bridge.stop()
        tray.hide()
        lifecycle.hide_orb()
        app.quit()

    tray.quit_ui_requested.connect(_quit_ui)

    if QSystemTrayIcon.isSystemTrayAvailable():
        tray.show()
    lifecycle.start()
    if start_visible:
        QTimer.singleShot(10_000, lifecycle.on_initial_wake_timeout)

    if open_wizard:
        QTimer.singleShot(0, _open_wizard)
    if open_settings:
        QTimer.singleShot(0, _open_settings)

    # Allow Ctrl+C from a terminal to exit the Qt event loop cleanly.
    sig_timer = QTimer()
    sig_timer.setInterval(200)
    sig_timer.timeout.connect(lambda: None)
    sig_timer.start()
    prev_sigint = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, lambda *_args: _quit_ui())

    try:
        return int(app.exec())
    finally:
        sig_timer.stop()
        if demo_timer is not None:
            demo_timer.stop()
        if bridge is not None:
            bridge.stop()
        tray.hide()
        signal.signal(signal.SIGINT, prev_sigint)
