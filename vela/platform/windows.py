"""Windows implementation (Windows 10/11). PRIMARY TARGET.

OWNED BY THE WINDOWS DEVELOPMENT MACHINE. Every external call goes through
injectable helpers (`self._run`, `self._spawn`, `self._which`) so unit tests
can inject fakes without touching real OS state (same pattern as linux.py).

Rules: no admin rights, no console windows flashing on screen
(CREATE_NO_WINDOW), never block for more than ~2 s.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .base import ActionResult, MediaKey, Platform, PowerAction, Priority

Runner = Callable[[Sequence[str], float], subprocess.CompletedProcess | None]
Spawner = Callable[[Sequence[str]], bool]
AudioEndpointFactory = Callable[[], Any | None]
MediaBackendFactory = Callable[[], Any | None]
VkSender = Callable[[int], bool]

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"

_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_FLAGS: int = _NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

_VK_MEDIA: dict[MediaKey, int] = {
    MediaKey.PLAY_PAUSE: 0xB3,
    MediaKey.NEXT: 0xB0,
    MediaKey.PREVIOUS: 0xB1,
    MediaKey.STOP: 0xB2,
}
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_FALLBACK_MEDIA_HANDLE = "__vk_media_play_pause__"

_GSMTC_TYPE = "Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager"
_GSMTC_PREAMBLE = (
    "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
    "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {\n"
    "    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and\n"
    "    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'\n"
    "})[0]\n"
    "function Await-WinRt($op, $resultType) {\n"
    "    $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))"
    ".GetAwaiter().GetResult()\n"
    "}\n"
    f"$t = [{_GSMTC_TYPE}, Windows.Media.Control, ContentType=WindowsRuntime]\n"
    f"$mgr = Await-WinRt ([{_GSMTC_TYPE}]::RequestAsync()) $t\n"
)

_GSMTC_PAUSE_SCRIPT = (
    _GSMTC_PREAMBLE
    + """\
foreach ($s in $mgr.GetSessions()) {
    if ($s.GetPlaybackInfo().PlaybackStatus.ToString() -eq 'Playing') {
        $paused = Await-WinRt ($s.TryPauseAsync()) ([bool])
        if ($paused) {
            Write-Output $s.SourceAppUserModelId
        }
    }
}
"""
)


def _ps_encoded(script: str) -> list[str]:
    full = "$ProgressPreference = 'SilentlyContinue'\n" + script
    encoded = base64.b64encode(full.encode("utf-16-le")).decode("ascii")
    return ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]


def _gsmtc_resume_script(handles: Sequence[str]) -> str:
    payload = base64.b64encode(json.dumps(list(handles)).encode("utf-8")).decode("ascii")
    return (
        _GSMTC_PREAMBLE
        + f"$raw = [Convert]::FromBase64String('{payload}')\n"
        + "$targets = [System.Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json\n"
        + "foreach ($s in $mgr.GetSessions()) {\n"
        + "    if ($targets -contains $s.SourceAppUserModelId) {\n"
        + "        $null = Await-WinRt ($s.TryPlayAsync()) ([bool])\n"
        + "    }\n"
        + "}\n"
    )


def _default_send_vk(vk: int) -> bool:
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)
        return True
    except (AttributeError, OSError):
        return False


class _WinRtMediaBackend:
    """In-process WinRT GSMTC adapter used when `winrt-Windows.Media.Control` is installed."""

    def __init__(self, control_mod: Any) -> None:
        self._mod = control_mod

    def _run_coro(self, coro: Any) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def media_key(self, key: MediaKey) -> bool:
        async def _send() -> bool:
            mgr = await self._mod.GlobalSystemMediaTransportControlsSessionManager.request_async()
            session = mgr.get_current_session()
            if session is None:
                return False
            methods = {
                MediaKey.PLAY_PAUSE: session.try_toggle_play_pause_async,
                MediaKey.NEXT: session.try_skip_next_async,
                MediaKey.PREVIOUS: session.try_skip_previous_async,
                MediaKey.STOP: session.try_stop_async,
            }
            return bool(await methods[key]())

        try:
            return bool(self._run_coro(_send()))
        except Exception:
            return False

    def pause_playing(self) -> list[str]:
        async def _pause() -> list[str]:
            mgr = await self._mod.GlobalSystemMediaTransportControlsSessionManager.request_async()
            playing_status = (
                self._mod.GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING
            )
            paused: list[str] = []
            for session in mgr.get_sessions():
                info = session.get_playback_info()
                if info and info.playback_status == playing_status:
                    if await session.try_pause_async():
                        paused.append(str(session.source_app_user_model_id))
            return paused

        return list(self._run_coro(_pause()))

    def resume(self, handles: Sequence[str]) -> None:
        targets = set(handles)

        async def _resume() -> None:
            mgr = await self._mod.GlobalSystemMediaTransportControlsSessionManager.request_async()
            for session in mgr.get_sessions():
                if str(session.source_app_user_model_id) in targets:
                    await session.try_play_async()

        self._run_coro(_resume())


def _default_media_backend() -> Any | None:
    for mod_name in ("winrt.windows.media.control", "winsdk.windows.media.control"):
        try:
            mod = __import__(
                mod_name, fromlist=["GlobalSystemMediaTransportControlsSessionManager"]
            )
            return _WinRtMediaBackend(mod)
        except ImportError:
            continue
    return None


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
        media_backend: MediaBackendFactory = _default_media_backend,
        send_vk: VkSender = _default_send_vk,
    ) -> None:
        self._run = runner
        self._spawn = spawner
        self._which = which
        self._audio_endpoint = audio_endpoint
        self._media_backend = media_backend
        self._send_vk = send_vk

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
        """Send media key via WinRT GSMTC when available, falling back to VK_MEDIA_*."""
        backend = self._media_backend()
        if backend is not None:
            try:
                if backend.media_key(key):
                    return ActionResult.success("")
            except Exception:
                pass
        if self._send_vk(_VK_MEDIA[key]):
            return ActionResult.success("")
        return ActionResult.fail("I couldn't send the media key")

    def pause_media_for_listening(self) -> list[str]:
        """Pause Playing GSMTC sessions and return handles; fall back to VK_MEDIA_PLAY_PAUSE."""
        backend = self._media_backend()
        if backend is not None:
            try:
                return list(backend.pause_playing())
            except Exception:
                pass
        cp = self._run(_ps_encoded(_GSMTC_PAUSE_SCRIPT), 3)
        if _ok(cp) and cp is not None:
            return [line.strip() for line in cp.stdout.splitlines() if line.strip()]
        if self._send_vk(_VK_MEDIA[MediaKey.PLAY_PAUSE]):
            return [_FALLBACK_MEDIA_HANDLE]
        return []

    def resume_media(self, handles: list[str]) -> None:
        """Resume only the media sessions previously paused by pause_media_for_listening."""
        if not handles:
            return
        real_handles = [h for h in handles if h != _FALLBACK_MEDIA_HANDLE]
        if _FALLBACK_MEDIA_HANDLE in handles:
            self._send_vk(_VK_MEDIA[MediaKey.PLAY_PAUSE])
        if not real_handles:
            return
        backend = self._media_backend()
        if backend is not None:
            try:
                backend.resume(real_handles)
                return
            except Exception:
                pass
        self._run(_ps_encoded(_gsmtc_resume_script(real_handles)), 3)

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
