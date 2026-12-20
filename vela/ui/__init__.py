"""PySide6 desktop UI (Phase 4): tray icon, monochrome orb overlay, settings, wizard.

Runs in a separate process communicating with the background voice service over
local loopback IPC (`<user_config_dir>/service.json`). Pure-Python helpers inside
submodules remain importable without PySide6 so offline CI tests always pass.
"""

from __future__ import annotations

from .ipc_bridge import ServiceConnectionWorker, UiUpdate, parse_ipc_message

__all__ = [
    "ServiceConnectionWorker",
    "UiUpdate",
    "parse_ipc_message",
]
