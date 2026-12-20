"""System tray icon with a dynamically painted 64x64 monochrome glowing orb.

Decision Q13: "Quit UI" exits only the Qt UI process; the background voice
service keeps running independently.
"""

from __future__ import annotations

from typing import Any

from vela.service.state import AssistantState

try:
    from PySide6.QtCore import QPointF, QRectF, Qt, Signal
    from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap, QRadialGradient
    from PySide6.QtWidgets import QMenu, QSystemTrayIcon

    HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover - exercised when PySide6 is absent in CI
    HAS_PYSIDE6 = False


_TrayStateStyle = tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...], float]

# (outer_glow_rgba, ring_rgba, core_rgba, ring_width_scale)
_STATE_STYLES: dict[AssistantState, _TrayStateStyle] = {
    AssistantState.IDLE: (
        (170, 175, 190, 95),
        (185, 190, 202, 190),
        (225, 228, 236, 150),
        1.0,
    ),
    AssistantState.LISTENING: (
        (255, 255, 255, 185),
        (255, 255, 255, 255),
        (255, 255, 255, 240),
        1.45,
    ),
    AssistantState.THINKING: (
        (215, 220, 235, 145),
        (235, 238, 246, 235),
        (190, 196, 212, 170),
        1.25,
    ),
    AssistantState.CONFIRMING: (
        (248, 226, 182, 175),
        (255, 238, 200, 250),
        (255, 245, 222, 220),
        1.4,
    ),
    AssistantState.SPEAKING: (
        (245, 247, 255, 210),
        (255, 255, 255, 250),
        (255, 255, 255, 255),
        1.6,
    ),
}


if HAS_PYSIDE6:

    def render_tray_orb_icon(
        state: AssistantState = AssistantState.IDLE,
        *,
        connected: bool = True,
        size: int = 64,
    ) -> QIcon:
        """Paint a crisp 64x64 monochrome luminous orb icon tinted by assistant state."""
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        center = QPointF(size / 2.0, size / 2.0)
        radius = size * 0.46

        # Pure-black circular base so the monochrome orb stays legible on light & dark panels.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(6, 6, 8, 245 if connected else 185))
        painter.drawEllipse(center, radius, radius)

        glow_rgba, ring_rgba, core_rgba, width_scale = _STATE_STYLES.get(
            state, _STATE_STYLES[AssistantState.IDLE]
        )
        alpha_scale = 1.0 if connected else 0.42

        def _col(rgba: tuple[int, ...], mult: float = 1.0) -> QColor:
            r, g, b, a = rgba
            return QColor(r, g, b, max(0, min(255, int(a * alpha_scale * mult))))

        # Soft monochrome outer aura.
        aura = QRadialGradient(center, radius * 0.96)
        aura.setColorAt(0.0, _col(core_rgba, 0.95))
        aura.setColorAt(0.32, _col(glow_rgba, 0.72))
        aura.setColorAt(0.72, _col(glow_rgba, 0.22))
        aura.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(aura)
        painter.drawEllipse(center, radius * 0.94, radius * 0.94)

        # Crisp orbital ring.
        ring_r = radius * 0.68
        pen = QPen(_col(ring_rgba))
        pen.setWidthF(max(1.5, (size / 24.0) * width_scale))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        ring_rect = QRectF(center.x() - ring_r, center.y() - ring_r, ring_r * 2, ring_r * 2)
        if state == AssistantState.THINKING:
            painter.drawArc(ring_rect, 35 * 16, 260 * 16)
        else:
            painter.drawEllipse(ring_rect)

        # Subtle inner luminous swirl highlight.
        inner_r = radius * 0.40
        inner_pen = QPen(_col(core_rgba, 0.85))
        inner_pen.setWidthF(max(1.0, size / 36.0))
        inner_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(inner_pen)
        inner_rect = QRectF(center.x() - inner_r, center.y() - inner_r, inner_r * 2, inner_r * 2)
        painter.drawArc(inner_rect, 200 * 16, 150 * 16)

        # Bright center pinpoint.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_col(core_rgba))
        painter.drawEllipse(center, radius * 0.16, radius * 0.16)

        painter.end()
        return QIcon(pixmap)

    class VelaTrayIcon(QSystemTrayIcon):
        """System tray icon + menu controlling the separate-process Vela Qt UI."""

        toggle_orb_requested = Signal()
        wake_requested = Signal()
        settings_requested = Signal()
        wizard_requested = Signal()
        quit_ui_requested = Signal()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._state = AssistantState.IDLE
            self._follow_up = False
            self._connected = False
            self._orb_visible = True

            self._menu = QMenu()
            self._toggle_action = QAction("Hide Orb", self._menu)
            self._toggle_action.triggered.connect(self.toggle_orb_requested.emit)
            self._menu.addAction(self._toggle_action)

            self._wake_action = QAction("Wake / Push-to-Talk", self._menu)
            self._wake_action.triggered.connect(self.wake_requested.emit)
            self._menu.addAction(self._wake_action)

            self._menu.addSeparator()

            self._settings_action = QAction("Settings…", self._menu)
            self._settings_action.triggered.connect(self.settings_requested.emit)
            self._menu.addAction(self._settings_action)

            self._wizard_action = QAction("First-Run Setup Wizard…", self._menu)
            self._wizard_action.triggered.connect(self.wizard_requested.emit)
            self._menu.addAction(self._wizard_action)

            self._menu.addSeparator()

            self._quit_action = QAction("Quit UI", self._menu)
            self._quit_action.setToolTip(
                "Close the desktop orb UI (the background voice service keeps running)."
            )
            self._quit_action.triggered.connect(self.quit_ui_requested.emit)
            self._menu.addAction(self._quit_action)

            self.setContextMenu(self._menu)
            self.activated.connect(self._on_activated)
            self._refresh_visuals()

        def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
            if reason == QSystemTrayIcon.ActivationReason.Trigger:
                self.toggle_orb_requested.emit()

        def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:
            self._state = state
            self._follow_up = follow_up
            self._refresh_visuals()

        def set_connected(self, connected: bool) -> None:
            self._connected = connected
            self._refresh_visuals()

        def set_orb_visible(self, visible: bool) -> None:
            self._orb_visible = visible
            self._toggle_action.setText("Hide Orb" if visible else "Show Orb")

        def _refresh_visuals(self) -> None:
            self.setIcon(render_tray_orb_icon(self._state, connected=self._connected))
            if not self._connected:
                status = "disconnected (waiting for service)"
            elif self._state == AssistantState.LISTENING and self._follow_up:
                status = "follow-up listening"
            else:
                status = self._state.value
            self.setToolTip(f"Vela — {status}")

else:

    class VelaTrayIcon:  # type: ignore[no-redef]
        """Placeholder when PySide6 is not installed."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ARG002
            raise ImportError(
                'PySide6 is required for VelaTrayIcon. Install with: pip install -e ".[ui]"'
            )
