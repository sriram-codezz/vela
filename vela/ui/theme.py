"""Monochrome obsidian theme constants and shared Qt stylesheet for Vela UI.

Pure Python — safe to import without PySide6 installed.
"""

from __future__ import annotations

# Core monochrome obsidian palette
BG_VOID = "#000000"
BG_SURFACE = "#0D0D10"
BG_ELEVATED = "#141419"
BG_INPUT = "#101014"
BG_HOVER = "#1C1C23"
BG_PRESSED = "#25252E"

BORDER_HAIRLINE = "#26262C"
BORDER_SUBTLE = "#1E1E24"
BORDER_FOCUS = "#71717A"

TEXT_PRIMARY = "#F5F5F7"
TEXT_SECONDARY = "#A1A1AA"
TEXT_MUTED = "#71717A"
TEXT_DISABLED = "#52525B"

ACCENT_WHITE = "#FFFFFF"
ACCENT_SILVER = "#E4E4E7"
ACCENT_SILVER_DIM = "#D4D4D8"
ACCENT_AMBER = "#F59E0B"
ACCENT_AMBER_BG = "rgba(245, 158, 11, 0.14)"
ACCENT_AMBER_BORDER = "rgba(245, 158, 11, 0.55)"
ACCENT_ERROR = "#F87171"
ACCENT_ERROR_BG = "rgba(248, 113, 113, 0.12)"
ACCENT_SUCCESS = "#4ADE80"

# RGB tuples for QPainter rendering
WHITE_RGB: tuple[int, int, int] = (255, 255, 255)
SILVER_RGB: tuple[int, int, int] = (228, 228, 231)
AMBER_RGB: tuple[int, int, int] = (245, 158, 11)
ERROR_RGB: tuple[int, int, int] = (248, 113, 113)

FONT_FAMILY_UI = (
    '"Inter", "Segoe UI", "Ubuntu", "SF Pro Text", "Noto Sans", "Helvetica Neue", sans-serif'
)

VELA_DARK_QSS = f"""
/* Global monochrome obsidian surfaces */
QWidget {{
    background-color: {BG_VOID};
    color: {TEXT_PRIMARY};
    font-family: {FONT_FAMILY_UI};
    font-size: 13px;
    selection-background-color: #3F3F46;
    selection-color: {ACCENT_WHITE};
}}

QDialog, QWizard, QMainWindow {{
    background-color: {BG_VOID};
    color: {TEXT_PRIMARY};
}}

QWizardPage {{
    background-color: {BG_VOID};
    color: {TEXT_PRIMARY};
}}

QFrame[card="true"], QGroupBox {{
    background-color: {BG_SURFACE};
    border: 1px solid {BORDER_HAIRLINE};
    border-radius: 12px;
}}

QGroupBox {{
    margin-top: 14px;
    padding: 14px 14px 12px 14px;
    font-weight: 600;
    color: {ACCENT_SILVER};
}}

QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 6px;
    color: {TEXT_SECONDARY};
    font-size: 11px;
    letter-spacing: 0.8px;
    text-transform: uppercase;
}}

QLabel {{
    background: transparent;
    color: {TEXT_PRIMARY};
}}

QLabel[role="muted"] {{
    color: {TEXT_SECONDARY};
    font-size: 12px;
}}

QLabel[role="heading"] {{
    color: {ACCENT_WHITE};
    font-size: 18px;
    font-weight: 600;
}}

QLabel[role="warning"] {{
    color: {ACCENT_AMBER};
}}

/* Buttons */
QPushButton {{
    background-color: {BG_ELEVATED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_HAIRLINE};
    border-radius: 8px;
    padding: 7px 16px;
    font-weight: 500;
    min-height: 20px;
}}

QPushButton:hover {{
    background-color: {BG_HOVER};
    border-color: {BORDER_FOCUS};
}}

QPushButton:pressed {{
    background-color: {BG_PRESSED};
}}

QPushButton:disabled {{
    background-color: {BG_SURFACE};
    color: {TEXT_DISABLED};
    border-color: {BORDER_SUBTLE};
}}

QPushButton[primary="true"] {{
    background-color: {TEXT_PRIMARY};
    color: {BG_VOID};
    border: 1px solid {ACCENT_WHITE};
    font-weight: 600;
}}

QPushButton[primary="true"]:hover {{
    background-color: {ACCENT_WHITE};
}}

QPushButton[primary="true"]:pressed {{
    background-color: {ACCENT_SILVER_DIM};
}}

/* Inputs & selectors */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: {BG_SURFACE};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_HAIRLINE};
    border-radius: 8px;
    padding: 6px 10px;
    min-height: 20px;
}}

QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {ACCENT_SILVER};
}}

QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

QComboBox QAbstractItemView {{
    background-color: {BG_SURFACE};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_HAIRLINE};
    selection-background-color: {BG_HOVER};
    selection-color: {ACCENT_WHITE};
    outline: none;
}}

/* Sliders */
QSlider::groove:horizontal {{
    height: 4px;
    background: {BORDER_HAIRLINE};
    border-radius: 2px;
}}

QSlider::sub-page:horizontal {{
    background: {ACCENT_SILVER};
    border-radius: 2px;
}}

QSlider::handle:horizontal {{
    background: {ACCENT_WHITE};
    border: 1px solid {BORDER_HAIRLINE};
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}

QSlider::handle:horizontal:hover {{
    background: {ACCENT_WHITE};
    border-color: {ACCENT_SILVER};
}}

/* Checkboxes */
QCheckBox {{
    spacing: 8px;
    background: transparent;
    color: {TEXT_PRIMARY};
}}

QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {BORDER_HAIRLINE};
    background-color: {BG_SURFACE};
}}

QCheckBox::indicator:hover {{
    border-color: {BORDER_FOCUS};
}}

QCheckBox::indicator:checked {{
    background-color: {ACCENT_WHITE};
    border-color: {ACCENT_WHITE};
}}

/* Progress bar */
QProgressBar {{
    background-color: {BG_SURFACE};
    border: 1px solid {BORDER_HAIRLINE};
    border-radius: 6px;
    text-align: center;
    color: {TEXT_PRIMARY};
    min-height: 14px;
    font-size: 11px;
}}

QProgressBar::chunk {{
    background-color: {ACCENT_SILVER};
    border-radius: 5px;
}}

/* Lists, scrollbars & menus */
QListWidget, QScrollArea {{
    background-color: {BG_SURFACE};
    border: 1px solid {BORDER_HAIRLINE};
    border-radius: 8px;
}}

QListWidget::item {{
    padding: 6px 10px;
    border-radius: 6px;
}}

QListWidget::item:selected {{
    background-color: {BG_HOVER};
    color: {ACCENT_WHITE};
}}

QMenu {{
    background-color: {BG_SURFACE};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_HAIRLINE};
    border-radius: 10px;
    padding: 5px;
}}

QMenu::item {{
    padding: 6px 18px;
    border-radius: 6px;
}}

QMenu::item:selected {{
    background-color: {BG_HOVER};
    color: {ACCENT_WHITE};
}}

QMenu::separator {{
    height: 1px;
    background: {BORDER_HAIRLINE};
    margin: 4px 8px;
}}

QScrollBar:vertical {{
    background: {BG_VOID};
    width: 8px;
    margin: 0;
}}

QScrollBar::handle:vertical {{
    background: {BORDER_HAIRLINE};
    min-height: 24px;
    border-radius: 4px;
}}

QScrollBar::handle:vertical:hover {{
    background: {BORDER_FOCUS};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
"""
