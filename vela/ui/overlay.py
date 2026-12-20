"""Frameless floating monochrome HUD overlay hosting the Vela plasma orb."""

from __future__ import annotations

from vela.service.state import AssistantState
from vela.ui.theme import (
    ACCENT_AMBER,
    ACCENT_AMBER_BG,
    ACCENT_AMBER_BORDER,
    ACCENT_ERROR,
    ACCENT_ERROR_BG,
    ACCENT_SILVER,
    BG_VOID,
    BORDER_HAIRLINE,
    FONT_FAMILY_UI,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)

DISSOLVE_DURATION_MS = 350


def status_label_for_state(state: AssistantState, *, follow_up: bool = False) -> str:
    """Return the canonical uppercase status pill text for an assistant state."""
    if state == AssistantState.CONFIRMING:
        return "CONFIRM — SAY YES OR NO"
    if follow_up and state in (AssistantState.IDLE, AssistantState.LISTENING):
        return "FOLLOW-UP"
    if state == AssistantState.LISTENING:
        return "LISTENING"
    if state == AssistantState.THINKING:
        return "THINKING"
    if state == AssistantState.SPEAKING:
        return "SPEAKING"
    return "IDLE"


def orb_visibility_action(
    state: AssistantState,
    *,
    currently_visible: bool,
    is_dissolving: bool = False,
    demo: bool = False,
) -> str:
    """Return the orb visibility transition ('show', 'dissolve', or 'none') for a state update.

    Pure Python (zero Qt dependency) so lifecycle rules are testable in headless CI:
    - In ``--demo`` mode, visibility stays user-controlled (``"none"``).
    - Any active state (``LISTENING``, ``THINKING``, ``CONFIRMING``, ``SPEAKING``) shows
      the orb if hidden or mid-dissolve.
    - Returning to ``IDLE`` while visible triggers a smooth dissolve back to the tray.
    """
    if demo:
        return "none"
    if state != AssistantState.IDLE:
        if not currently_visible or is_dissolving:
            return "show"
        return "none"
    if currently_visible and not is_dissolving:
        return "dissolve"
    return "none"


try:
    from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import (
        QColor,
        QContextMenuEvent,
        QGuiApplication,
        QKeyEvent,
        QMouseEvent,
        QPainter,
        QPainterPath,
        QPen,
        QRadialGradient,
    )
    from PySide6.QtWidgets import (
        QHBoxLayout,
        QLabel,
        QMenu,
        QPushButton,
        QSizePolicy,
        QVBoxLayout,
        QWidget,
    )

    from vela.ui.orb import OrbWidget

    _HAS_QT = True
except ImportError:  # pragma: no cover - exercised in no-PySide6 CI environments
    _HAS_QT = False


if _HAS_QT:

    class OrbOverlay(QWidget):
        """Frameless pure-black floating HUD card containing the Vela AI orb."""

        settings_requested = Signal()
        dismiss_requested = Signal()
        orb_hidden = Signal()

        CARD_WIDTH = 312
        CARD_MIN_HEIGHT = 352
        CARD_RADIUS = 28
        OUTER_MARGIN = 12
        SCREEN_MARGIN = 28

        def __init__(self, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self._state: AssistantState = AssistantState.IDLE
            self._follow_up: bool = False
            self._drag_offset: QPoint | None = None
            self._has_user_moved: bool = False
            self._is_error: bool = False
            self._positioned_once: bool = False
            self._dissolving: bool = False
            self._dissolve_elapsed_ms: int = 0
            self._dissolve_duration_ms: int = DISSOLVE_DURATION_MS
            self._dissolve_timer = QTimer(self)
            self._dissolve_timer.setInterval(33)
            self._dissolve_timer.timeout.connect(self._on_dissolve_tick)

            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setWindowTitle("Vela")
            self.setFixedWidth(self.CARD_WIDTH + self.OUTER_MARGIN * 2)
            self.setMinimumHeight(self.CARD_MIN_HEIGHT + self.OUTER_MARGIN * 2)

            self._build_ui()
            self._apply_state_chrome()
            self._position_bottom_right()

        @property
        def orb_widget(self) -> OrbWidget:
            return self._orb

        @property
        def current_state(self) -> AssistantState:
            return self._state

        @property
        def is_dissolving(self) -> bool:
            return self._dissolving

        def _build_ui(self) -> None:
            root = QVBoxLayout(self)
            root.setContentsMargins(
                self.OUTER_MARGIN + 18,
                self.OUTER_MARGIN + 14,
                self.OUTER_MARGIN + 18,
                self.OUTER_MARGIN + 22,
            )
            root.setSpacing(6)

            # Ultra-subtle minimal top bar (brand mark left, subtle icon buttons right)
            top_row = QHBoxLayout()
            top_row.setContentsMargins(2, 0, 0, 0)
            top_row.setSpacing(4)

            self._brand_label = QLabel("VELA")
            self._brand_label.setStyleSheet(
                f"color: rgba(245, 245, 247, 0.30); font-family: {FONT_FAMILY_UI}; "
                "font-size: 10px; font-weight: 600; letter-spacing: 3.0px; "
                "background: transparent;"
            )
            top_row.addWidget(self._brand_label)
            top_row.addStretch(1)

            icon_btn_qss = (
                "QPushButton {"
                "  background: transparent;"
                "  color: rgba(245, 245, 247, 0.34);"
                "  border: none;"
                "  border-radius: 11px;"
                "  font-size: 13px;"
                "  padding: 0px;"
                "}"
                "QPushButton:hover {"
                "  background: rgba(255, 255, 255, 0.08);"
                "  color: rgba(255, 255, 255, 0.92);"
                "}"
                "QPushButton:pressed {"
                "  background: rgba(255, 255, 255, 0.14);"
                "}"
            )

            self._settings_btn = QPushButton("⚙")
            self._settings_btn.setToolTip("Settings")
            self._settings_btn.setFixedSize(22, 22)
            self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._settings_btn.setStyleSheet(icon_btn_qss)
            self._settings_btn.clicked.connect(self.settings_requested.emit)
            top_row.addWidget(self._settings_btn)

            self._close_btn = QPushButton("×")
            self._close_btn.setToolTip("Hide Vela")
            self._close_btn.setFixedSize(22, 22)
            self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._close_btn.setStyleSheet(icon_btn_qss)
            self._close_btn.clicked.connect(self._on_dismiss_clicked)
            top_row.addWidget(self._close_btn)

            root.addLayout(top_row)

            # Centered luminous monochrome plasma orb
            self._orb = OrbWidget(self, orb_size=214)
            root.addWidget(self._orb, alignment=Qt.AlignmentFlag.AlignHCenter)
            root.addSpacing(2)

            # Subtle uppercase status pill
            self._status_pill = QLabel("IDLE")
            self._status_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._status_pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            root.addWidget(self._status_pill, alignment=Qt.AlignmentFlag.AlignHCenter)
            root.addSpacing(6)

            # Primary message line (transcript / reply / confirmation / error)
            self._message_label = QLabel("")
            self._message_label.setAlignment(
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
            )
            self._message_label.setWordWrap(True)
            self._message_label.setMinimumHeight(22)
            self._message_label.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
            self._message_label.setStyleSheet(
                f"color: {TEXT_PRIMARY}; font-family: {FONT_FAMILY_UI}; "
                "font-size: 13px; font-weight: 400; line-height: 1.35; "
                "background: transparent; padding: 2px 6px 0px 6px;"
            )
            root.addWidget(self._message_label)

            # Optional secondary line (e.g. original Tamil transcript or hint)
            self._sub_label = QLabel("")
            self._sub_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self._sub_label.setWordWrap(True)
            self._sub_label.setVisible(False)
            self._sub_label.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
            self._sub_label.setStyleSheet(
                f"color: {TEXT_MUTED}; font-family: {FONT_FAMILY_UI}; "
                "font-size: 11px; background: transparent; padding: 0 8px 2px 8px;"
            )
            root.addWidget(self._sub_label)
            root.addStretch(1)

        def _on_dismiss_clicked(self) -> None:
            self.dismiss_requested.emit()
            if self.isVisible() or self._dissolving:
                self.hide_orb()

        def _cancel_dissolve(self) -> None:
            if self._dissolve_timer.isActive():
                self._dissolve_timer.stop()
            self._dissolving = False
            self._dissolve_elapsed_ms = 0
            self.setWindowOpacity(1.0)

        def _apply_state_chrome(self) -> None:
            label = status_label_for_state(self._state, follow_up=self._follow_up)
            self._status_pill.setText(label)

            if self._is_error:
                self._status_pill.setStyleSheet(
                    f"color: {ACCENT_ERROR}; background-color: {ACCENT_ERROR_BG}; "
                    f"border: 1px solid rgba(248, 113, 113, 0.45); "
                    f"border-radius: 10px; padding: 3px 11px; "
                    f"font-family: {FONT_FAMILY_UI}; font-size: 10px; "
                    "font-weight: 600; letter-spacing: 1.4px;"
                )
            elif self._state == AssistantState.CONFIRMING:
                self._status_pill.setStyleSheet(
                    f"color: {ACCENT_AMBER}; background-color: {ACCENT_AMBER_BG}; "
                    f"border: 1px solid {ACCENT_AMBER_BORDER}; "
                    f"border-radius: 10px; padding: 3px 11px; "
                    f"font-family: {FONT_FAMILY_UI}; font-size: 10px; "
                    "font-weight: 700; letter-spacing: 1.3px;"
                )
            elif self._state in (AssistantState.SPEAKING, AssistantState.LISTENING):
                self._status_pill.setStyleSheet(
                    f"color: {TEXT_PRIMARY}; background-color: rgba(255, 255, 255, 0.08); "
                    "border: 1px solid rgba(255, 255, 255, 0.18); "
                    f"border-radius: 10px; padding: 3px 12px; "
                    f"font-family: {FONT_FAMILY_UI}; font-size: 10px; "
                    "font-weight: 600; letter-spacing: 1.5px;"
                )
            elif self._state == AssistantState.THINKING:
                self._status_pill.setStyleSheet(
                    f"color: {ACCENT_SILVER}; background-color: rgba(255, 255, 255, 0.06); "
                    "border: 1px solid rgba(255, 255, 255, 0.14); "
                    f"border-radius: 10px; padding: 3px 12px; "
                    f"font-family: {FONT_FAMILY_UI}; font-size: 10px; "
                    "font-weight: 600; letter-spacing: 1.5px;"
                )
            else:
                self._status_pill.setStyleSheet(
                    f"color: {TEXT_SECONDARY}; background-color: rgba(255, 255, 255, 0.04); "
                    f"border: 1px solid {BORDER_HAIRLINE}; "
                    f"border-radius: 10px; padding: 3px 12px; "
                    f"font-family: {FONT_FAMILY_UI}; font-size: 10px; "
                    "font-weight: 600; letter-spacing: 1.5px;"
                )
            self.update()

        def _position_bottom_right(self) -> None:
            if self._has_user_moved:
                return
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            x = avail.right() - self.width() - self.SCREEN_MARGIN
            y = avail.bottom() - self.height() - self.SCREEN_MARGIN
            self.move(max(avail.left(), x), max(avail.top(), y))
            self._positioned_once = True

        # --- Public contract methods ---

        def set_state(self, state: AssistantState, *, follow_up: bool = False) -> None:
            self._state = state
            self._follow_up = bool(follow_up)
            self._is_error = False
            self._orb.set_state(state, follow_up=follow_up)
            self._apply_state_chrome()

        def set_audio_level(self, level: float) -> None:
            self._orb.set_audio_level(level)

        def set_transcript(self, en: str, ta: str = "") -> None:
            self._is_error = False
            en_clean = en.strip()
            ta_clean = ta.strip()
            self._message_label.setStyleSheet(
                f"color: {TEXT_PRIMARY}; font-family: {FONT_FAMILY_UI}; "
                "font-size: 13px; font-weight: 400; background: transparent; padding: 0 6px;"
            )
            self._sub_label.setStyleSheet(
                f"color: {TEXT_MUTED}; font-family: {FONT_FAMILY_UI}; "
                "font-size: 11px; background: transparent; padding: 0 8px 2px 8px;"
            )
            self._message_label.setText(en_clean or ta_clean)
            if ta_clean and ta_clean != en_clean:
                self._sub_label.setText(ta_clean)
                self._sub_label.setVisible(True)
            else:
                self._sub_label.setText("")
                self._sub_label.setVisible(False)
            self._apply_state_chrome()

        def set_reply(self, text: str) -> None:
            self._is_error = False
            self._message_label.setStyleSheet(
                f"color: {TEXT_PRIMARY}; font-family: {FONT_FAMILY_UI}; "
                "font-size: 13px; font-weight: 500; background: transparent; padding: 0 6px;"
            )
            self._message_label.setText(text.strip())
            self._sub_label.setText("")
            self._sub_label.setVisible(False)
            self._apply_state_chrome()

        def set_confirmation(self, prompt: str) -> None:
            self._is_error = False
            self._state = AssistantState.CONFIRMING
            self._follow_up = False
            self._orb.set_state(AssistantState.CONFIRMING, follow_up=False)
            self._message_label.setStyleSheet(
                f"color: #FEF3C7; font-family: {FONT_FAMILY_UI}; "
                "font-size: 13px; font-weight: 500; background: transparent; padding: 0 6px;"
            )
            self._message_label.setText(prompt.strip())
            self._sub_label.setText("Voiceprint check active — say yes to confirm")
            self._sub_label.setStyleSheet(
                f"color: rgba(245, 158, 11, 0.80); font-family: {FONT_FAMILY_UI}; "
                "font-size: 11px; background: transparent; padding: 0 8px;"
            )
            self._sub_label.setVisible(True)
            self._apply_state_chrome()

        def set_error(self, message: str) -> None:
            self._is_error = True
            self._message_label.setStyleSheet(
                f"color: {ACCENT_ERROR}; font-family: {FONT_FAMILY_UI}; "
                "font-size: 12.5px; font-weight: 500; background: transparent; padding: 0 6px;"
            )
            self._message_label.setText(message.strip())
            self._sub_label.setText("")
            self._sub_label.setVisible(False)
            self._apply_state_chrome()

        def show_orb(self) -> None:
            was_hidden = (not self.isVisible()) or self._dissolving
            self._cancel_dissolve()
            if not self._positioned_once and not self._has_user_moved:
                self._position_bottom_right()
            self._orb.start_animation(entrance=was_hidden)
            self.show()
            self.raise_()

        def dissolve_and_hide(self, duration_ms: int = DISSOLVE_DURATION_MS) -> None:
            """Smoothly dissolve presence (1.0 -> 0.0) over ~350 ms, then hide to tray."""
            if not self.isVisible():
                self.hide_orb()
                return
            self._dissolving = True
            self._dissolve_elapsed_ms = 0
            self._dissolve_duration_ms = max(1, int(duration_ms))
            if not self._orb.is_animating:
                self._orb.start_animation(entrance=False)
            self._orb.simulation.begin_exit()
            if not self._dissolve_timer.isActive():
                self._dissolve_timer.start()

        def step_dissolve(self, dt_ms: int = 33) -> bool:
            """Advance an active dissolve by `dt_ms` ms; returns True once hidden."""
            if not self._dissolving:
                return not self.isVisible()
            self._dissolve_elapsed_ms += max(1, int(dt_ms))
            remaining = max(0.0, 1.0 - (self._dissolve_elapsed_ms / self._dissolve_duration_ms))
            sim = self._orb.simulation
            if sim.presence > remaining:
                sim.presence = remaining
            sim.target_presence = 0.0
            self.setWindowOpacity(remaining)
            self._orb.update()
            if self._dissolve_elapsed_ms >= self._dissolve_duration_ms:
                self.hide_orb()
                return True
            return False

        def _on_dissolve_tick(self) -> None:
            self.step_dissolve(self._dissolve_timer.interval())

        def hide_orb(self) -> None:
            self._cancel_dissolve()
            self._orb.stop_animation()
            self._orb.simulation.set_presence(0.0)
            self.hide()
            self.orb_hidden.emit()

        # --- Painting & interaction ---

        def paintEvent(self, event) -> None:  # type: ignore[override]
            del event
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            m = float(self.OUTER_MARGIN)
            card_rect = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)

            # Silky multi-pass ambient shadow behind the floating obsidian card
            for step in range(8, 0, -1):
                inflate = step * 1.25
                shadow_path = QPainterPath()
                shadow_path.addRoundedRect(
                    card_rect.adjusted(-inflate, -inflate + 1.5, inflate, inflate + 2.0),
                    self.CARD_RADIUS + inflate * 0.45,
                    self.CARD_RADIUS + inflate * 0.45,
                )
                p.setPen(Qt.PenStyle.NoPen)
                alpha = int(4 + (9 - step) * 2.2)
                p.setBrush(QColor(0, 0, 0, alpha))
                p.drawPath(shadow_path)

            # Pure pitch-black obsidian HUD card
            card_path = QPainterPath()
            card_path.addRoundedRect(card_rect, self.CARD_RADIUS, self.CARD_RADIUS)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(BG_VOID))
            p.drawPath(card_path)

            # Very faint top radial sheen inside the card (keeps it obsidian, not flat gray)
            sheen = QRadialGradient(
                card_rect.center().x(),
                card_rect.top() + card_rect.height() * 0.34,
                card_rect.width() * 0.65,
            )
            sheen.setColorAt(0.0, QColor(255, 255, 255, 10))
            sheen.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(sheen)
            p.drawPath(card_path)

            # Crisp 1px hairline border (warm amber tint during CONFIRMING)
            if self._state == AssistantState.CONFIRMING:
                border_color = QColor(245, 158, 11, 145)
            elif self._is_error:
                border_color = QColor(248, 113, 113, 130)
            else:
                border_color = QColor(38, 38, 44, 225)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(border_color, 1.1))
            p.drawRoundedRect(
                card_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                self.CARD_RADIUS,
                self.CARD_RADIUS,
            )
            p.end()

        def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = (
                    event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                )
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
            if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                self._has_user_moved = True
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = None
                event.accept()
                return
            super().mouseReleaseEvent(event)

        def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
            if event.key() == Qt.Key.Key_Escape:
                self._on_dismiss_clicked()
                event.accept()
                return
            super().keyPressEvent(event)

        def closeEvent(self, event) -> None:  # type: ignore[override]
            event.ignore()
            self._on_dismiss_clicked()

        def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # type: ignore[override]
            menu = QMenu(self)
            settings_action = menu.addAction("Settings…")
            hide_action = menu.addAction("Hide Orb")
            chosen = menu.exec(event.globalPos())
            if chosen == settings_action:
                self.settings_requested.emit()
            elif chosen == hide_action:
                self._on_dismiss_clicked()
