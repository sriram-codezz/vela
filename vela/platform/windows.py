"""Windows implementation (Windows 10/11). PRIMARY TARGET.

OWNED BY THE WINDOWS DEVELOPMENT MACHINE. Every method below is a stub
that returns NOT_IMPLEMENTED; each maps to a GitHub issue labelled
`platform:windows`. Suggested approach per method is in its docstring.

Rules: no admin rights, no PowerShell windows flashing on screen
(use CREATE_NO_WINDOW), every external call through `self._run` so the
unit tests can inject a fake (same pattern as linux.py).
"""

from __future__ import annotations

from pathlib import Path

from .base import ActionResult, MediaKey, Platform, PowerAction, Priority

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"


def _todo() -> ActionResult:
    return ActionResult.fail(NOT_IMPLEMENTED)


class WindowsPlatform(Platform):
    name = "windows"

    # ---- apps -----------------------------------------------------------
    def open_app(self, app_id: str) -> ActionResult:
        """Start-menu .lnk lookup / App Paths registry / UWP AppsFolder."""
        return _todo()

    def close_app(self, app_id: str) -> ActionResult:
        """EnumWindows + WM_CLOSE to windows of the matching process."""
        return _todo()

    def list_installed_apps(self) -> dict[str, str]:
        """Start Menu .lnk files (user + common) and shell:AppsFolder."""
        return {}

    # ---- sound & screen -------------------------------------------------
    def get_volume(self) -> int | None:
        """pycaw IAudioEndpointVolume."""
        return None

    def set_volume(self, percent: int) -> ActionResult:
        return _todo()

    def set_mute(self, muted: bool) -> ActionResult:
        return _todo()

    def set_brightness(self, percent: int) -> ActionResult:
        """WMI WmiMonitorBrightnessMethods (laptops only)."""
        return _todo()

    # ---- media ----------------------------------------------------------
    def media_key(self, key: MediaKey) -> ActionResult:
        """keybd_event VK_MEDIA_* or GlobalSystemMediaTransportControls (winrt)."""
        return _todo()

    def pause_media_for_listening(self) -> list[str]:
        """GlobalSystemMediaTransportControlsSessionManager: pause Playing sessions."""
        return []

    def resume_media(self, handles: list[str]) -> None:
        return None

    # ---- files & web ----------------------------------------------------
    def open_path(self, path: Path) -> ActionResult:
        """os.startfile."""
        return _todo()

    def open_url(self, url: str) -> ActionResult:
        """os.startfile / webbrowser; only http(s) URLs."""
        return _todo()

    def move_to_trash(self, path: Path) -> ActionResult:
        """IFileOperation / SHFileOperationW with FOF_ALLOWUNDO (Recycle Bin)."""
        return _todo()

    def known_folders(self) -> dict[str, Path]:
        """SHGetKnownFolderPath (handles OneDrive-redirected folders)."""
        return {"home": Path.home()}

    # ---- power & session ------------------------------------------------
    def power(self, action: PowerAction) -> ActionResult:
        """LockWorkStation / SetSuspendState / shutdown /s /t 0 / shutdown /r."""
        return _todo()

    def is_screen_locked(self) -> bool:
        """WTS session notifications or OpenInputDesktop check."""
        return False

    # ---- process --------------------------------------------------------
    def set_self_priority(self, priority: Priority) -> None:
        """SetPriorityClass: BELOW_NORMAL when idle, ABOVE_NORMAL when active."""
        return None

    def notify(self, title: str, body: str) -> None:
        """Toast notification (winrt) or tray balloon."""
        return None
