"""Tests for Vela Phase 4 orb simulation, obsidian theme, and Qt overlay.

Pure-Python simulation tests run unconditionally in CI (no PySide6 required).
Widget rendering tests use `pytest.importorskip("PySide6")` offscreen.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from vela.service.state import AssistantState
from vela.ui.app import OrbLifecycleController
from vela.ui.orb import OrbFrame, OrbSimulation
from vela.ui.overlay import DISSOLVE_DURATION_MS, orb_visibility_action, status_label_for_state
from vela.ui.theme import (
    AMBER_RGB,
    BG_SURFACE,
    BG_VOID,
    BORDER_HAIRLINE,
    TEXT_PRIMARY,
    VELA_DARK_QSS,
    WHITE_RGB,
)

# ---------------------------------------------------------------------------
# Pure-Python tests (must pass without PySide6)
# ---------------------------------------------------------------------------


def test_theme_constants_and_qss() -> None:
    assert BG_VOID == "#000000"
    assert BG_SURFACE == "#0D0D10"
    assert TEXT_PRIMARY == "#F5F5F7"
    assert BORDER_HAIRLINE == "#26262C"
    assert AMBER_RGB == (245, 158, 11)
    assert isinstance(VELA_DARK_QSS, str) and len(VELA_DARK_QSS) > 200
    assert BG_VOID in VELA_DARK_QSS
    assert BG_SURFACE in VELA_DARK_QSS
    assert TEXT_PRIMARY in VELA_DARK_QSS
    assert BORDER_HAIRLINE in VELA_DARK_QSS


def test_status_labels_all_states_and_follow_up() -> None:
    assert status_label_for_state(AssistantState.IDLE) == "IDLE"
    assert status_label_for_state(AssistantState.IDLE, follow_up=True) == "FOLLOW-UP"
    assert status_label_for_state(AssistantState.LISTENING) == "LISTENING"
    assert status_label_for_state(AssistantState.LISTENING, follow_up=True) == "FOLLOW-UP"
    assert status_label_for_state(AssistantState.THINKING) == "THINKING"
    assert status_label_for_state(AssistantState.SPEAKING) == "SPEAKING"
    assert status_label_for_state(AssistantState.CONFIRMING) == "CONFIRM — SAY YES OR NO"


def test_simulation_all_five_states_produce_valid_frames() -> None:
    for state in AssistantState:
        sim = OrbSimulation(state=state, presence=1.0, target_presence=1.0)
        sim.set_audio_level(0.5)
        frame = sim.step(1.0 / 30.0)
        assert isinstance(frame, OrbFrame)
        assert frame.state == state
        assert 0.0 <= frame.presence <= 1.0
        assert frame.core_radius > 0.0
        assert frame.glow_intensity > 0.0
        assert len(frame.lobes) == 3
        for lobe in frame.lobes:
            assert 0.0 <= lobe.opacity <= 1.0
            assert lobe.rx > 0.0 and lobe.ry > 0.0


def test_audio_level_smoothing_and_core_expansion() -> None:
    sim = OrbSimulation(state=AssistantState.SPEAKING, presence=1.0, target_presence=1.0)
    quiet = sim.step(1.0 / 30.0)

    # Target clamping
    sim.set_audio_level(2.5)
    assert sim.target_level == 1.0
    sim.set_audio_level(-0.4)
    assert sim.target_level == 0.0

    # Smooth rise toward 0.9
    sim.set_audio_level(0.9)
    prev_level = sim.smooth_level
    for _ in range(12):
        loud = sim.step(1.0 / 30.0)
        assert prev_level <= sim.smooth_level <= 0.9
        prev_level = sim.smooth_level

    assert sim.smooth_level > 0.7
    assert loud.core_radius > quiet.core_radius
    assert loud.glow_intensity > quiet.glow_intensity

    # Smooth decay back toward 0.0
    sim.set_audio_level(0.0)
    before_decay = sim.smooth_level
    for _ in range(15):
        sim.step(1.0 / 30.0)
    assert 0.0 <= sim.smooth_level < before_decay


def test_thinking_rotates_faster_than_idle_and_listening() -> None:
    idle = OrbSimulation(state=AssistantState.IDLE, presence=1.0, target_presence=1.0)
    listening = OrbSimulation(state=AssistantState.LISTENING, presence=1.0, target_presence=1.0)
    thinking = OrbSimulation(state=AssistantState.THINKING, presence=1.0, target_presence=1.0)

    for _ in range(30):
        idle.step(1.0 / 30.0)
        listening.step(1.0 / 30.0)
        thinking.step(1.0 / 30.0)

    assert thinking.phase > listening.phase > idle.phase


def test_follow_up_increases_idle_vitality() -> None:
    calm = OrbSimulation(
        state=AssistantState.IDLE, follow_up=False, presence=1.0, target_presence=1.0
    )
    follow = OrbSimulation(
        state=AssistantState.IDLE, follow_up=True, presence=1.0, target_presence=1.0
    )
    f_calm = calm.step(0.1)
    f_follow = follow.step(0.1)
    assert f_follow.follow_up is True
    assert follow.phase > calm.phase
    assert f_follow.core_radius > f_calm.core_radius
    assert f_follow.glow_intensity > f_calm.glow_intensity


def test_presence_entrance_and_exit_clamping() -> None:
    sim = OrbSimulation(state=AssistantState.LISTENING, presence=0.0, target_presence=1.0)
    zero_frame = sim.compute_frame()
    assert zero_frame.presence == 0.0
    assert zero_frame.core_radius == 0.0
    assert all(lobe.opacity == 0.0 for lobe in zero_frame.lobes)

    # Entrance bloom 0.0 -> 1.0
    prev = 0.0
    for _ in range(30):
        frame = sim.step(1.0 / 30.0)
        assert prev <= frame.presence <= 1.0
        prev = frame.presence
    assert sim.presence == 1.0

    # Exit dissolve 1.0 -> 0.0
    sim.begin_exit()
    prev = 1.0
    for _ in range(30):
        frame = sim.step(1.0 / 30.0)
        assert 0.0 <= frame.presence <= prev
        prev = frame.presence
    assert sim.presence == 0.0

    # Negative dt does not break clamping
    frame = sim.step(-1.0)
    assert frame.presence == 0.0


def test_confirming_state_amber_accent_ring() -> None:
    sim = OrbSimulation(state=AssistantState.LISTENING, presence=1.0, target_presence=1.0)
    f_listen = sim.step(0.05)
    assert f_listen.accent_rgb == WHITE_RGB
    assert f_listen.accent_ring_opacity == 0.0

    sim.set_state(AssistantState.CONFIRMING)
    f_confirm = sim.step(0.05)
    assert f_confirm.accent_rgb == AMBER_RGB
    assert f_confirm.accent_ring_opacity > 0.5

    sim.set_state(AssistantState.IDLE)
    f_idle = sim.step(0.05)
    assert f_idle.accent_rgb == WHITE_RGB
    assert f_idle.accent_ring_opacity == 0.0


def test_modules_importable_without_pyside6() -> None:
    """Verify CI safety: theme, orb, and overlay import cleanly without PySide6."""
    code = (
        "import sys\n"
        "class _BlockQt:\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        if name == 'PySide6' or name.startswith('PySide6.'):\n"
        "            raise ImportError('PySide6 blocked for test')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockQt())\n"
        "from vela.service.state import AssistantState\n"
        "from vela.ui.theme import VELA_DARK_QSS\n"
        "from vela.ui.orb import OrbSimulation\n"
        "from vela.ui.overlay import orb_visibility_action, status_label_for_state\n"
        "from vela.ui.app import OrbLifecycleController\n"
        "sim = OrbSimulation(state=AssistantState.SPEAKING, presence=1.0)\n"
        "frame = sim.step(0.033)\n"
        "assert frame.core_radius > 0 and len(VELA_DARK_QSS) > 100\n"
        "assert status_label_for_state(AssistantState.CONFIRMING) == 'CONFIRM — SAY YES OR NO'\n"
        "assert orb_visibility_action(\n"
        "    AssistantState.LISTENING, currently_visible=False\n"
        ") == 'show'\n"
        "assert orb_visibility_action(\n"
        "    AssistantState.IDLE, currently_visible=True\n"
        ") == 'dissolve'\n"
        "assert OrbLifecycleController is not None\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_orb_visibility_action_normal_vs_demo_and_mid_dissolve() -> None:
    assert DISSOLVE_DURATION_MS == 350

    # Normal mode: hidden in IDLE stays hidden; active states show; visible IDLE dissolves.
    assert orb_visibility_action(AssistantState.IDLE, currently_visible=False) == "none"
    for active in (
        AssistantState.LISTENING,
        AssistantState.THINKING,
        AssistantState.CONFIRMING,
        AssistantState.SPEAKING,
    ):
        assert orb_visibility_action(active, currently_visible=False) == "show"
        assert orb_visibility_action(active, currently_visible=True) == "none"
        # Re-waking mid-dissolve cancels dissolve and re-shows with spark bloom.
        assert orb_visibility_action(active, currently_visible=True, is_dissolving=True) == "show"

    assert orb_visibility_action(AssistantState.IDLE, currently_visible=True) == "dissolve"
    assert (
        orb_visibility_action(AssistantState.IDLE, currently_visible=True, is_dissolving=True)
        == "none"
    )

    # Demo mode: never auto-hides or auto-shows on state transitions.
    for st in AssistantState:
        assert orb_visibility_action(st, currently_visible=True, demo=True) == "none"
        assert orb_visibility_action(st, currently_visible=False, demo=True) == "none"


def test_orb_lifecycle_controller_normal_and_demo_modes() -> None:
    class _FakeOverlay:
        def __init__(self) -> None:
            self.visible = False
            self.is_dissolving = False
            self.states: list[tuple[AssistantState, bool]] = []
            self.show_calls = 0
            self.hide_calls = 0
            self.dissolve_calls = 0

        def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:
            self.states.append((state, follow_up))

        def show_orb(self) -> None:
            self.show_calls += 1
            self.is_dissolving = False
            self.visible = True

        def dissolve_and_hide(self) -> None:
            self.dissolve_calls += 1
            self.is_dissolving = True

        def hide_orb(self) -> None:
            self.hide_calls += 1
            self.is_dissolving = False
            self.visible = False

    class _FakeTray:
        def __init__(self) -> None:
            self.orb_visible: bool | None = None
            self.states: list[tuple[AssistantState, bool]] = []

        def set_orb_visible(self, visible: bool) -> None:
            self.orb_visible = visible

        def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:
            self.states.append((state, follow_up))

    class _FakeBridge:
        def __init__(self, connected: bool = True) -> None:
            self.is_connected = connected
            self.commands: list[dict] = []

        def send_command(self, cmd: dict) -> bool:
            self.commands.append(cmd)
            return True

    # 1. Normal mode: starts hidden in tray -> auto-shows on wake -> dissolves on IDLE.
    ov = _FakeOverlay()
    tray = _FakeTray()
    bridge = _FakeBridge(connected=True)
    ctrl = OrbLifecycleController(overlay=ov, tray=tray, bridge=bridge, demo=False)
    ctrl.start()
    assert ctrl.orb_visible is False
    assert ov.show_calls == 0
    assert tray.orb_visible is False

    # Initial IDLE from service keeps orb hidden.
    ctrl.on_state(AssistantState.IDLE, False)
    assert ov.show_calls == 0
    assert ov.dissolve_calls == 0

    # Wake ("Hey Jarvis") -> automatically shows orb!
    ctrl.on_state(AssistantState.LISTENING, False)
    assert ctrl.orb_visible is True
    assert ov.show_calls == 1
    assert tray.orb_visible is True

    # Intermediate active states keep orb open without re-showing or dissolving.
    ctrl.on_state(AssistantState.THINKING, False)
    ctrl.on_state(AssistantState.SPEAKING, False)
    ctrl.on_state(AssistantState.LISTENING, True)
    assert ov.show_calls == 1
    assert ov.dissolve_calls == 0

    # Return to IDLE (10s silence / stop / cancel / bye) -> starts smooth dissolve.
    ctrl.on_state(AssistantState.IDLE, False)
    assert ov.dissolve_calls == 1
    assert ov.is_dissolving is True

    # Re-wake mid-dissolve -> cancels dissolve and shows orb again!
    ctrl.on_state(AssistantState.LISTENING, False)
    assert ov.show_calls == 2
    assert ov.is_dissolving is False

    # Dissolve finishes -> overlay emits orb_hidden -> controller + tray sync to hidden.
    ctrl.on_state(AssistantState.IDLE, False)
    assert ov.dissolve_calls == 2
    ov.hide_orb()
    ctrl.on_orb_hidden()
    assert ctrl.orb_visible is False
    assert tray.orb_visible is False

    # Esc / close button sends {"cmd": "dismiss"} when connected and hides back to tray.
    ctrl.on_state(AssistantState.LISTENING, False)
    ctrl.on_dismiss()
    assert bridge.commands == [{"cmd": "dismiss"}]
    assert ctrl.orb_visible is False
    assert tray.orb_visible is False

    # When disconnected, Esc / close still hides cleanly without sending IPC.
    bridge.is_connected = False
    ctrl.show_orb()
    ctrl.on_dismiss()
    assert bridge.commands == [{"cmd": "dismiss"}]
    assert ctrl.orb_visible is False

    # 2. Demo mode: starts visibly open and never auto-dissolves on IDLE.
    ov_demo = _FakeOverlay()
    tray_demo = _FakeTray()
    ctrl_demo = OrbLifecycleController(overlay=ov_demo, tray=tray_demo, demo=True)
    ctrl_demo.start()
    assert ctrl_demo.orb_visible is True
    assert ov_demo.show_calls == 1
    ctrl_demo.on_state(AssistantState.IDLE, False)
    assert ov_demo.dissolve_calls == 0
    assert ctrl_demo.orb_visible is True


# ---------------------------------------------------------------------------
# Optional PySide6 offscreen widget render tests
# ---------------------------------------------------------------------------


def _count_luminous_and_amber_pixels(qimage) -> tuple[int, int]:
    """Count bright monochrome pixels and warm-amber pixels in a rendered QImage."""
    luminous = 0
    amber = 0
    # Sample every 2nd pixel for speed while covering the entire widget.
    for y in range(0, qimage.height(), 2):
        for x in range(0, qimage.width(), 2):
            c = qimage.pixelColor(x, y)
            if c.alpha() < 20:
                continue
            r, g, b = c.red(), c.green(), c.blue()
            if r > 120 or g > 120 or b > 120:
                luminous += 1
            if r > 140 and g > 70 and (r - b) > 70:
                amber += 1
    return luminous, amber


def test_orb_overlay_offscreen_render_and_timer_discipline() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from vela.ui.overlay import OrbOverlay

    app = QApplication.instance() or QApplication([])

    overlay = OrbOverlay()
    assert not overlay.orb_widget.is_animating

    # Show orb -> timer starts for 30 fps animation
    overlay.show_orb()
    assert overlay.orb_widget.is_animating

    # Render across all 5 states and verify non-blank luminous pixels
    orb_amber_counts: dict[AssistantState, int] = {}
    for state in AssistantState:
        overlay.orb_widget.simulation.set_presence(1.0)
        overlay.set_state(state)
        overlay.set_audio_level(0.8 if state == AssistantState.SPEAKING else 0.35)
        if state == AssistantState.LISTENING:
            overlay.set_transcript("Open browser", "உலாவி திற")
        elif state == AssistantState.SPEAKING:
            overlay.set_reply("Opening browser now.")
        elif state == AssistantState.CONFIRMING:
            overlay.set_confirmation("Move 'draft.txt' to Trash?")
        overlay.orb_widget.step_simulation(0.1)
        app.processEvents()

        full_img = overlay.grab().toImage()
        luminous, _ = _count_luminous_and_amber_pixels(full_img)
        assert luminous > 200, f"Expected luminous overlay pixels in {state}, got {luminous}"

        orb_img = overlay.orb_widget.grab().toImage()
        orb_luminous, orb_amber = _count_luminous_and_amber_pixels(orb_img)
        assert orb_luminous > 150, f"Expected luminous orb pixels in {state}, got {orb_luminous}"
        orb_amber_counts[state] = orb_amber

    assert orb_amber_counts[AssistantState.CONFIRMING] > 80
    assert orb_amber_counts[AssistantState.LISTENING] == 0

    # Subtitle stylesheet must reset from amber back to muted after confirmation
    overlay.set_confirmation("Move 'draft.txt' to Trash?")
    assert "245, 158, 11" in overlay._sub_label.styleSheet()
    overlay.set_state(AssistantState.LISTENING)
    overlay.set_transcript("Hello", "வணக்கம்")
    assert "245, 158, 11" not in overlay._sub_label.styleSheet()
    assert overlay._sub_label.isVisible()

    # Error display should not crash and stays renderable
    overlay.set_error("Microphone disconnected")
    app.processEvents()

    # Hide orb -> timer MUST stop completely (0% CPU when hidden)
    overlay.hide_orb()
    assert not overlay.orb_widget.is_animating
    assert not overlay.isVisible()


def test_orb_overlay_dissolve_auto_hide_stops_timer_and_supports_rewake() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from vela.ui.overlay import OrbOverlay

    app = QApplication.instance() or QApplication([])

    overlay = OrbOverlay()
    hidden_events: list[bool] = []
    dismiss_events: list[bool] = []
    overlay.orb_hidden.connect(lambda: hidden_events.append(True))
    overlay.dismiss_requested.connect(lambda: dismiss_events.append(True))

    # Starts hidden with 0% CPU (timer inactive).
    assert not overlay.isVisible()
    assert not overlay.orb_widget.is_animating
    assert not overlay.is_dissolving

    # Show on wake -> timer starts.
    overlay.show_orb()
    overlay.orb_widget.simulation.set_presence(1.0)
    app.processEvents()
    assert overlay.isVisible()
    assert overlay.orb_widget.is_animating
    assert not overlay.is_dissolving

    # Begin dissolve on return to IDLE -> presence & opacity smoothly decay.
    overlay.set_state(AssistantState.IDLE)
    overlay.dissolve_and_hide(duration_ms=350)
    assert overlay.is_dissolving
    assert overlay.orb_widget.simulation.target_presence == 0.0

    # Partial dissolve steps keep overlay visible while reducing presence.
    assert overlay.step_dissolve(100) is False
    assert overlay.isVisible()
    assert overlay.is_dissolving
    assert 0.0 < overlay.orb_widget.simulation.presence < 1.0

    # Re-waking mid-dissolve cancels dissolve and restores full opacity + animation!
    overlay.set_state(AssistantState.LISTENING)
    overlay.show_orb()
    assert not overlay.is_dissolving
    assert not overlay._dissolve_timer.isActive()
    assert overlay.isVisible()
    assert overlay.orb_widget.is_animating
    assert overlay.windowOpacity() == pytest.approx(1.0)

    # Full dissolve to IDLE hides overlay, stops both timers (0% CPU), and emits orb_hidden.
    overlay.orb_widget.simulation.set_presence(1.0)
    overlay.set_state(AssistantState.IDLE)
    overlay.dissolve_and_hide(duration_ms=350)
    finished = False
    for _ in range(12):
        if overlay.step_dissolve(33):
            finished = True
            break
    app.processEvents()
    assert finished is True
    assert not overlay.is_dissolving
    assert not overlay.isVisible()
    assert not overlay.orb_widget.is_animating
    assert not overlay._dissolve_timer.isActive()
    assert overlay.orb_widget.simulation.presence == pytest.approx(0.0)
    assert len(hidden_events) >= 1

    # Esc / close dismiss emits dismiss_requested and hides back to tray with 0% CPU.
    overlay.show_orb()
    assert overlay.isVisible() and overlay.orb_widget.is_animating
    overlay._on_dismiss_clicked()
    app.processEvents()
    assert len(dismiss_events) == 1
    assert not overlay.isVisible()
    assert not overlay.orb_widget.is_animating
