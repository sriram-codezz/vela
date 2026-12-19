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
import os
import shutil
import subprocess
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

from .base import ActionResult, MediaKey, Platform, PowerAction, Priority

Runner = Callable[[Sequence[str], float], subprocess.CompletedProcess | None]
Spawner = Callable[[Sequence[str]], bool]
AudioEndpointFactory = Callable[[], Any | None]
MediaBackendFactory = Callable[[], Any | None]
VkSender = Callable[[int], bool]
StartfileFn = Callable[[str], None]
AppPathLookup = Callable[[str], str | None]
StartMenuDirsFn = Callable[[], list[Path]]
AppsFolderFn = Callable[[], dict[str, str] | None]
WindowInfo = tuple[int, str, str]  # (hwnd, process_stem_lower, title)
EnumWindowsFn = Callable[[], list[WindowInfo]]
PostCloseFn = Callable[[int], bool]
TrashFn = Callable[[Path, int], bool]
KnownFolderFn = Callable[[str], Path | None]
BoolActionFn = Callable[[], bool]
DesktopNameFn = Callable[[], str | None]
BrightnessFn = Callable[[int], bool | None]
PriorityClassFn = Callable[[int], bool]
NotifierFn = Callable[[str, str], bool]

_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_FLAGS: int = _NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

_WM_CLOSE = 0x0010
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2

_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
_PRIORITY_CLASSES: dict[Priority, int] = {
    Priority.BACKGROUND: _BELOW_NORMAL_PRIORITY_CLASS,
    Priority.ACTIVE: _ABOVE_NORMAL_PRIORITY_CLASS,
}
_TOAST_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

_FO_DELETE = 0x0003
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400
_FOF_TRASH_FLAGS = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_NOERRORUI | _FOF_SILENT

_KNOWN_FOLDER_GUIDS: dict[str, str] = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}

_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "chrome": ("chrome", "google chrome"),
    "firefox": ("firefox", "mozilla firefox"),
    "calculator": ("calculator", "calc", "calculatorapp"),
    "notepad": ("notepad",),
}
_WELL_KNOWN_UWP: dict[str, str] = {
    "calculator": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
    "calc": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
    "notepad": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
}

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


def _default_startfile(target: str) -> None:
    os.startfile(target)  # type: ignore[attr-defined]


def _default_start_menu_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env_var in ("APPDATA", "PROGRAMDATA"):
        base = os.environ.get(env_var)
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


def _default_apps_folder() -> dict[str, str] | None:
    """Enumerate shell:AppsFolder via Shell.Application COM (faster than PowerShell)."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None
    try:
        try:
            pythoncom.CoInitialize()
        except Exception:
            pass
        shell = win32com.client.Dispatch("Shell.Application")
        ns = shell.NameSpace("shell:AppsFolder")
        if ns is None:
            return None
        out: dict[str, str] = {}
        for item in ns.Items():
            name = str(item.Name or "").strip()
            path = str(item.Path or "").strip()
            if not name or not path:
                continue
            launch = f"shell:AppsFolder\\{path}" if "!" in path else path
            out.setdefault(name, launch)
        return out
    except Exception:
        return None


def _default_app_path_lookup(app_name: str) -> str | None:
    """Look up an executable in Windows App Paths registry (HKCU then HKLM)."""
    try:
        import winreg
    except ImportError:
        return None
    exe = app_name if app_name.lower().endswith(".exe") else f"{app_name}.exe"
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, None)
                if isinstance(value, str):
                    cleaned = value.strip().strip('"')
                    if cleaned and Path(cleaned).exists():
                        return cleaned
        except OSError:
            continue
    return None


def _default_enum_windows() -> list[WindowInfo]:
    """Enumerate visible top-level windows as (hwnd, process_stem_lower, title)."""
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    except AttributeError:
        return []

    windows: list[WindowInfo] = []
    enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_stem = ""
        if pid.value:
            handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if handle:
                try:
                    size = ctypes.c_ulong(1024)
                    name_buf = ctypes.create_unicode_buffer(size.value)
                    if kernel32.QueryFullProcessImageNameW(handle, 0, name_buf, ctypes.byref(size)):
                        proc_stem = Path(name_buf.value).stem.lower()
                finally:
                    kernel32.CloseHandle(handle)
        if proc_stem or title:
            windows.append((int(hwnd), proc_stem, title))
        return True

    user32.EnumWindows(enum_proc_type(_cb), 0)
    return windows


def _default_post_close(hwnd: int) -> bool:
    """Ask a window to close gracefully via WM_CLOSE (never TerminateProcess)."""
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        return bool(user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0))
    except (AttributeError, OSError):
        return False


class _SHFILEOPSTRUCTW(ctypes.Structure):
    if ctypes.sizeof(ctypes.c_void_p) == 4:
        _pack_ = 1
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_void_p),
        ("pTo", ctypes.c_void_p),
        ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", ctypes.c_int),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_void_p),
    ]


def _default_move_to_trash(path: Path, flags: int) -> bool:
    """Move a file/folder to the Windows Recycle Bin via SHFileOperationW + FOF_ALLOWUNDO."""
    if not (flags & _FOF_ALLOWUNDO):
        raise ValueError("FOF_ALLOWUNDO is required so files are never permanently deleted")
    try:
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    except AttributeError:
        return False
    # SHFileOperationW requires a double-NUL-terminated string buffer.
    buf = ctypes.create_unicode_buffer(f"{path.resolve()}\0\0")
    op = _SHFILEOPSTRUCTW(
        hwnd=None,
        wFunc=_FO_DELETE,
        pFrom=ctypes.addressof(buf),
        pTo=None,
        fFlags=flags,
        fAnyOperationsAborted=0,
        hNameMappings=None,
        lpszProgressTitle=None,
    )
    ret = shell32.SHFileOperationW(ctypes.byref(op))
    return ret == 0 and not op.fAnyOperationsAborted


def _default_known_folder(guid_str: str) -> Path | None:
    """Resolve a Windows Known Folder GUID via SHGetKnownFolderPath (supports OneDrive)."""
    try:
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
    except AttributeError:
        return None
    guid_bytes = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid_str).bytes_le)
    path_ptr = ctypes.c_void_p()
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid_bytes), 0, None, ctypes.byref(path_ptr))
    if hr != 0 or not path_ptr.value:
        return None
    try:
        value = ctypes.wstring_at(path_ptr.value)
        return Path(value) if value else None
    finally:
        ole32.CoTaskMemFree(path_ptr)


def _default_lock_workstation() -> bool:
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        return bool(user32.LockWorkStation())
    except (AttributeError, OSError):
        return False


def _default_suspend() -> bool:
    """Put Windows to sleep (hibernate=False, force=False, disableWake=False)."""
    try:
        powrprof = ctypes.windll.powrprof  # type: ignore[attr-defined]
        return bool(powrprof.SetSuspendState(0, 0, 0))
    except (AttributeError, OSError):
        return False


def _default_input_desktop_name() -> str | None:
    """Return active input desktop name (e.g. 'Default'), or None if inaccessible/locked."""
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    except AttributeError:
        return "Default"
    user32.OpenInputDesktop.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    user32.CloseDesktop.restype = ctypes.c_bool
    handle = user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_ulong(0)
        ok = user32.GetUserObjectInformationW(
            ctypes.c_void_p(handle), _UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
        )
        return buf.value if ok else None
    finally:
        user32.CloseDesktop(ctypes.c_void_p(handle))


def _default_wmi_brightness(percent: int) -> bool | None:
    """Set built-in display brightness via WMI WmiMonitorBrightnessMethods.

    Returns True on success, False if unsupported (e.g. desktop monitor),
    or None if win32com isn't installed so the PowerShell WMI fallback can run.
    """
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None
    try:
        try:
            pythoncom.CoInitialize()
        except Exception:
            pass
        wmi = win32com.client.GetObject(r"winmgmts:\\.\root\WMI")
        methods = list(wmi.ExecQuery("SELECT * FROM WmiMonitorBrightnessMethods"))
        if not methods:
            return False
        for monitor in methods:
            monitor.WmiSetBrightness(1, int(percent))
        return True
    except Exception:
        return False


def _wmi_brightness_script(percent: int) -> str:
    return (
        "$ms = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods "
        "-ErrorAction Stop)\n"
        "if ($ms.Count -eq 0) { exit 1 }\n"
        "foreach ($m in $ms) {\n"
        f"    $null = Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
        f"-Arguments @{{ Timeout = 1; Brightness = {int(percent)} }} -ErrorAction Stop\n"
        "}\n"
        "Write-Output 'OK'\n"
    )


def _default_set_priority_class(priority_class: int) -> bool:
    """Set current process priority class (only BELOW_NORMAL or ABOVE_NORMAL allowed)."""
    if priority_class not in (_BELOW_NORMAL_PRIORITY_CLASS, _ABOVE_NORMAL_PRIORITY_CLASS):
        raise ValueError(f"Disallowed priority class: {priority_class:#x}")
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetPriorityClass.restype = ctypes.c_bool
        return bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), priority_class))
    except (AttributeError, OSError):
        return False


def _toast_xml(title: str, body: str) -> str:
    safe_title = _xml_escape(title)
    safe_body = _xml_escape(body)
    return (
        '<toast><visual><binding template="ToastGeneric">'
        f"<text>{safe_title}</text><text>{safe_body}</text>"
        "</binding></visual></toast>"
    )


def _default_winrt_notify(title: str, body: str) -> bool:
    """Show a Windows toast notification via Python winrt/winsdk if installed."""
    for prefix in ("winrt", "winsdk"):
        try:
            dom = __import__(f"{prefix}.windows.data.xml.dom", fromlist=["XmlDocument"])
            notif = __import__(
                f"{prefix}.windows.ui.notifications",
                fromlist=["ToastNotification", "ToastNotificationManager"],
            )
        except ImportError:
            continue
        try:
            xml_doc = dom.XmlDocument()
            xml_doc.load_xml(_toast_xml(title, body))
            toast = notif.ToastNotification(xml_doc)
            notifier = notif.ToastNotificationManager.create_toast_notifier(_TOAST_APP_ID)
            notifier.show(toast)
            return True
        except Exception:
            return False
    return False


def _toast_script(title: str, body: str) -> str:
    xml_b64 = base64.b64encode(_toast_xml(title, body).encode("utf-8")).decode("ascii")
    title_b64 = base64.b64encode(title.encode("utf-8")).decode("ascii")
    body_b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$xmlText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{xml_b64}'))\n"
        "try {\n"
        "    $null = [Windows.UI.Notifications.ToastNotificationManager, "
        "Windows.UI.Notifications, ContentType=WindowsRuntime]\n"
        "    $null = [Windows.Data.Xml.Dom.XmlDocument, "
        "Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]\n"
        "    $doc = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        "    $doc.LoadXml($xmlText)\n"
        "    $toast = [Windows.UI.Notifications.ToastNotification]::new($doc)\n"
        f"    $mgr = [Windows.UI.Notifications.ToastNotificationManager]"
        f"::CreateToastNotifier('{_TOAST_APP_ID}')\n"
        "    $mgr.Show($toast)\n"
        "} catch {\n"
        "    Add-Type -AssemblyName System.Windows.Forms\n"
        "    Add-Type -AssemblyName System.Drawing\n"
        f"    $t = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{title_b64}'))\n"
        f"    $b = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{body_b64}'))\n"
        "    $n = New-Object System.Windows.Forms.NotifyIcon\n"
        "    $n.Icon = [System.Drawing.SystemIcons]::Information\n"
        "    $n.Visible = $true\n"
        "    $n.ShowBalloonTip(4000, $t, $b, [System.Windows.Forms.ToolTipIcon]::Info)\n"
        "    Start-Sleep -Milliseconds 4200\n"
        "    $n.Dispose()\n"
        "}\n"
    )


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
        startfile: StartfileFn = _default_startfile,
        app_path_lookup: AppPathLookup = _default_app_path_lookup,
        start_menu_dirs: StartMenuDirsFn = _default_start_menu_dirs,
        apps_folder: AppsFolderFn = _default_apps_folder,
        enum_windows: EnumWindowsFn = _default_enum_windows,
        post_close: PostCloseFn = _default_post_close,
        trash_fn: TrashFn = _default_move_to_trash,
        known_folder_fn: KnownFolderFn = _default_known_folder,
        lock_fn: BoolActionFn = _default_lock_workstation,
        sleep_fn: BoolActionFn = _default_suspend,
        input_desktop_name: DesktopNameFn = _default_input_desktop_name,
        brightness_fn: BrightnessFn = _default_wmi_brightness,
        set_priority_class: PriorityClassFn = _default_set_priority_class,
        notifier: NotifierFn = _default_winrt_notify,
    ) -> None:
        self._run = runner
        self._spawn = spawner
        self._which = which
        self._audio_endpoint = audio_endpoint
        self._media_backend = media_backend
        self._send_vk = send_vk
        self._startfile = startfile
        self._app_path_lookup = app_path_lookup
        self._start_menu_dirs = start_menu_dirs
        self._apps_folder = apps_folder
        self._enum_windows = enum_windows
        self._post_close = post_close
        self._trash_fn = trash_fn
        self._known_folder_fn = known_folder_fn
        self._lock_fn = lock_fn
        self._sleep_fn = sleep_fn
        self._input_desktop_name = input_desktop_name
        self._brightness_fn = brightness_fn
        self._set_priority_class = set_priority_class
        self._notifier = notifier

    # ---- apps -----------------------------------------------------------
    def _candidate_tokens(self, app_id: str) -> tuple[str, ...]:
        key = app_id.strip().lower().removesuffix(".exe")
        aliases = _APP_ALIASES.get(key, ())
        tokens = [key, *aliases]
        return tuple(dict.fromkeys(t for t in tokens if t))

    def _find_start_menu_lnk(self, tokens: Sequence[str]) -> Path | None:
        exact: Path | None = None
        partial: Path | None = None
        for d in self._start_menu_dirs():
            if not d.is_dir():
                continue
            for lnk in sorted(d.rglob("*.lnk")):
                stem = lnk.stem.lower()
                if stem.startswith("uninstall"):
                    continue
                if stem in tokens:
                    exact = lnk
                    break
                if partial is None and any(tok in stem for tok in tokens):
                    partial = lnk
            if exact is not None:
                break
        return exact or partial

    def _start_apps_from_shell(self) -> dict[str, str]:
        com_apps = self._apps_folder()
        if com_apps is not None:
            return com_apps
        cp = self._run(_ps_encoded("Get-StartApps | ConvertTo-Json -Compress"), 10)
        if not _ok(cp) or cp is None or not cp.stdout.strip():
            return {}
        try:
            parsed = json.loads(cp.stdout)
        except json.JSONDecodeError:
            return {}
        items = [parsed] if isinstance(parsed, dict) else parsed
        if not isinstance(items, list):
            return {}
        out: dict[str, str] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or "").strip()
            app_id = str(item.get("AppID") or "").strip()
            if not name or not app_id:
                continue
            launch = f"shell:AppsFolder\\{app_id}" if "!" in app_id else app_id
            out.setdefault(name, launch)
        return out

    def open_app(self, app_id: str) -> ActionResult:
        """Launch app via shell:AppsFolder, App Paths registry, Start Menu .lnk, or PATH."""
        raw = app_id.strip()
        if not raw:
            return ActionResult.fail("No app name was given")

        if raw.lower().startswith("shell:appsfolder\\"):
            if self._spawn(["explorer.exe", raw]):
                return ActionResult.success(f"Opening {raw}")
            return ActionResult.fail(f"I couldn't open {raw}")

        direct = Path(raw)
        if direct.is_file():
            if direct.suffix.lower() == ".lnk":
                try:
                    self._startfile(str(direct))
                    return ActionResult.success(f"Opening {direct.stem}")
                except OSError:
                    return ActionResult.fail(f"I couldn't open {direct.stem}")
            if self._spawn([str(direct)]):
                return ActionResult.success(f"Opening {direct.stem}")
            return ActionResult.fail(f"I couldn't open {direct.stem}")

        tokens = self._candidate_tokens(raw)

        # 1. App Paths registry (handles chrome, firefox, etc.)
        for tok in tokens:
            reg_exe = self._app_path_lookup(tok)
            if reg_exe and self._spawn([reg_exe]):
                return ActionResult.success(f"Opening {raw}")

        # 2. Start Menu .lnk shortcuts
        lnk = self._find_start_menu_lnk(tokens)
        if lnk is not None:
            try:
                self._startfile(str(lnk))
                return ActionResult.success(f"Opening {raw}")
            except OSError:
                pass

        # 3. Executable on PATH (e.g. notepad, calc)
        for tok in tokens:
            found = self._which(tok)
            if found and self._spawn([found]):
                return ActionResult.success(f"Opening {raw}")

        # 4. Well-known UWP apps (fast path, avoids enumerating all Store apps)
        for tok in tokens:
            aumid = _WELL_KNOWN_UWP.get(tok)
            if aumid and self._spawn(["explorer.exe", f"shell:AppsFolder\\{aumid}"]):
                return ActionResult.success(f"Opening {raw}")

        # 5. Store / UWP apps via shell:AppsFolder
        shell_apps = self._start_apps_from_shell()
        for display, launch in shell_apps.items():
            low_name = display.lower()
            if low_name in tokens or any(tok in low_name for tok in tokens):
                if launch.lower().startswith("shell:appsfolder\\"):
                    if self._spawn(["explorer.exe", launch]):
                        return ActionResult.success(f"Opening {raw}")
                elif self._spawn([launch]):
                    return ActionResult.success(f"Opening {raw}")

        return ActionResult.fail(f"I couldn't find an app called {app_id}")

    def close_app(self, app_id: str) -> ActionResult:
        """Gracefully close matching windows via EnumWindows + WM_CLOSE (never TerminateProcess)."""
        tokens = self._candidate_tokens(app_id)
        if not tokens:
            return ActionResult.fail("No app name was given")

        matched: list[int] = []
        for hwnd, proc_stem, title in self._enum_windows():
            low_title = title.lower()
            if proc_stem == "applicationframehost":
                if any(tok in low_title for tok in tokens):
                    matched.append(hwnd)
            elif proc_stem and any(tok == proc_stem or tok in proc_stem for tok in tokens):
                matched.append(hwnd)

        if not matched:
            return ActionResult.fail(f"{app_id} isn't open")

        closed = sum(1 for hwnd in matched if self._post_close(hwnd))
        if closed == 0:
            return ActionResult.fail(f"I couldn't close {app_id}")
        return ActionResult.success(f"Closing {app_id}", windows=closed)

    def list_installed_apps(self) -> dict[str, str]:
        """Map display name -> launch id from Start Menu .lnk files and shell:AppsFolder."""
        apps: dict[str, str] = {}
        for d in self._start_menu_dirs():
            if not d.is_dir():
                continue
            for lnk in sorted(d.rglob("*.lnk")):
                if lnk.stem.lower().startswith("uninstall"):
                    continue
                apps.setdefault(lnk.stem, str(lnk))
        for name, launch in self._start_apps_from_shell().items():
            apps.setdefault(name, launch)
        return apps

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
        """Set built-in display brightness (1-100) via WMI WmiMonitorBrightnessMethods."""
        p = max(1, min(100, int(percent)))
        res = self._brightness_fn(p)
        if res is True:
            return ActionResult.success(f"Brightness {p} percent", brightness=p)
        if res is None:
            cp = self._run(_ps_encoded(_wmi_brightness_script(p)), 3)
            if _ok(cp) and cp is not None and "OK" in cp.stdout:
                return ActionResult.success(f"Brightness {p} percent", brightness=p)
        return ActionResult.fail("This screen's brightness can't be controlled")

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
        """Open a file or folder with the default app via os.startfile."""
        p = Path(path)
        if not p.exists():
            return ActionResult.fail(f"{p.name} doesn't exist")
        try:
            self._startfile(str(p))
            return ActionResult.success(f"Opening {p.name}")
        except OSError:
            return ActionResult.fail("I couldn't open it")

    def open_url(self, url: str) -> ActionResult:
        """Open an http(s) URL in the default browser via os.startfile."""
        if not url.lower().startswith(("http://", "https://")):
            return ActionResult.fail("Only web links can be opened")
        try:
            self._startfile(url)
            return ActionResult.success("Opening in your browser")
        except OSError:
            return ActionResult.fail("I couldn't open the browser")

    def move_to_trash(self, path: Path) -> ActionResult:
        """Move to the Recycle Bin via SHFileOperationW + FOF_ALLOWUNDO (never permanent delete)."""
        p = Path(path)
        if not p.exists():
            return ActionResult.fail(f"{p.name} doesn't exist")
        try:
            ok = self._trash_fn(p.resolve(), _FOF_TRASH_FLAGS)
        except OSError:
            ok = False
        if ok:
            return ActionResult.success(f"Moved {p.name} to Trash")
        return ActionResult.fail(f"I couldn't move {p.name} to Trash")

    def known_folders(self) -> dict[str, Path]:
        """Resolve canonical user folders via SHGetKnownFolderPath (incl. OneDrive redirection)."""
        home = Path.home()
        folders: dict[str, Path] = {"home": home}
        for key, guid in _KNOWN_FOLDER_GUIDS.items():
            resolved = self._known_folder_fn(guid)
            folders[key] = resolved if resolved is not None else home / key.title()
        return folders

    # ---- power & session ------------------------------------------------
    def power(self, action: PowerAction) -> ActionResult:
        """Run a Windows power/session action (Lock, Sleep, Shutdown, Restart, Logout)."""
        if action is PowerAction.LOCK:
            if self._lock_fn():
                return ActionResult.success(action.value)
            return ActionResult.fail("I couldn't lock")
        if action is PowerAction.SLEEP:
            if self._sleep_fn():
                return ActionResult.success(action.value)
            return ActionResult.fail("I couldn't sleep")
        commands: dict[PowerAction, list[str]] = {
            PowerAction.SHUTDOWN: ["shutdown", "/s", "/t", "0"],
            PowerAction.RESTART: ["shutdown", "/r", "/t", "0"],
            PowerAction.LOGOUT: ["shutdown", "/l"],
        }
        cmd = commands.get(action)
        if cmd is not None and _ok(self._run(cmd, 5)):
            return ActionResult.success(action.value)
        return ActionResult.fail(f"I couldn't {action.value}")

    def is_screen_locked(self) -> bool:
        """True when the Windows secure desktop / lock screen is active."""
        desktop = self._input_desktop_name()
        return desktop is None or desktop.lower() != "default"

    # ---- process --------------------------------------------------------
    def set_self_priority(self, priority: Priority) -> None:
        """Set process priority: BELOW_NORMAL when BACKGROUND, ABOVE_NORMAL when ACTIVE."""
        self._set_priority_class(_PRIORITY_CLASSES[priority])

    def notify(self, title: str, body: str) -> None:
        """Show a desktop toast (WinRT in-process or hidden PowerShell toast/balloon fallback)."""
        try:
            if self._notifier(title, body):
                return
        except Exception:
            pass
        self._spawn(_ps_encoded(_toast_script(title, body)))
