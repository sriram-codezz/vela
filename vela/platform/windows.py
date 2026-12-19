"""Windows implementation (Windows 10/11). PRIMARY TARGET.

OWNED BY THE WINDOWS DEVELOPMENT MACHINE. Every external call goes through
injectable helpers (`self._run`, `self._spawn`, `self._which`) so unit tests
can inject fakes without touching real OS state (same pattern as linux.py).

Rules: no admin rights, no console windows flashing on screen
(CREATE_NO_WINDOW), never block for more than ~2 s.
"""

from __future__ import annotations

import ctypes
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .base import ActionResult, MediaKey, Platform, PowerAction, Priority

Runner = Callable[[Sequence[str], float], subprocess.CompletedProcess | None]
Spawner = Callable[[Sequence[str]], bool]
AudioEndpointFactory = Callable[[], Any | None]

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"

_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_FLAGS: int = _NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def _todo() -> ActionResult:
    return ActionResult.fail(NOT_IMPLEMENTED)


def _default_audio_endpoint() -> Any | None:
    """Return pycaw's master IAudioEndpointVolume interface, or None if unavailable."""
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    except ImportError:
        return None
    try:
        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        speakers = AudioUtilities.GetSpeakers()
        if speakers is None:
            return None
        endpoint = getattr(speakers, "EndpointVolume", None)
        if endpoint is not None:
            return endpoint
        interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return ctypes.cast(interface, ctypes.POINTER(IAudioEndpointVolume))
    except Exception:
        return None


def _default_runner(args: Sequence[str], timeout: float) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None


def _default_spawner(args: Sequence[str]) -> bool:
    try:
        subprocess.Popen(
            list(args),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_DETACHED_FLAGS,
            close_fds=True,
        )
        return True
    except (FileNotFoundError, PermissionError, OSError):
        return False


def _ok(cp: subprocess.CompletedProcess | None) -> bool:
    return cp is not None and cp.returncode == 0


class WindowsPlatform(Platform):
    name = "windows"

    def __init__(
        self,
        runner: Runner = _default_runner,
        spawner: Spawner = _default_spawner,
        which: Callable[[str], str | None] = shutil.which,
        audio_endpoint: AudioEndpointFactory = _default_audio_endpoint,
    ) -> None:
        self._run = runner
        self._spawn = spawner
        self._which = which
        self._audio_endpoint = audio_endpoint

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
        """Read master output volume (0-100) via pycaw IAudioEndpointVolume."""
        ep = self._audio_endpoint()
        if ep is None:
            return None
        try:
            scalar = float(ep.GetMasterVolumeLevelScalar())
        except Exception:
            return None
        return max(0, min(100, round(scalar * 100)))

    def set_volume(self, percent: int) -> ActionResult:
        """Set master output volume (clamped 0-100) via pycaw IAudioEndpointVolume."""
        p = max(0, min(100, int(percent)))
        ep = self._audio_endpoint()
        if ep is None:
            return ActionResult.fail("I couldn't change the volume")
        try:
            ep.SetMasterVolumeLevelScalar(p / 100.0, None)
        except Exception:
            return ActionResult.fail("I couldn't change the volume")
        return ActionResult.success(f"Volume {p} percent", volume=p)

    def set_mute(self, muted: bool) -> ActionResult:
        """Mute or unmute master output via pycaw IAudioEndpointVolume."""
        ep = self._audio_endpoint()
        if ep is None:
            return ActionResult.fail("I couldn't change mute")
        try:
            ep.SetMute(1 if muted else 0, None)
        except Exception:
            return ActionResult.fail("I couldn't change mute")
        return ActionResult.success("Muted" if muted else "Unmuted")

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
